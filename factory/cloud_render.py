"""Cloud Remotion rendering on a Hugging Face Space worker."""
import json
import os
import tempfile
import time
import zipfile
from pathlib import Path

import requests

from . import config, keys, logs

SKIP_ASSETS = {"props.json", "video.mp4", "video.new.mp4", "thumb.jpg", "speedtest.mp4"}
# Pinned compatible versions for the Hugging Face Space worker (avoids broken @types/react-dom@^18.3.12 on npm).
WORKER_PACKAGE_JSON = {
    "name": "yt-video-generator-worker",
    "version": "1.0.0",
    "dependencies": {
        "@remotion/cli": "^4.0.0",
        "@remotion/media-utils": "^4.0.0",
        "react": "^18.3.1",
        "react-dom": "^18.3.1",
        "remotion": "^4.0.0",
        "@remotion/three": "^4.0.0",
        "@react-three/fiber": "^8.17.10",
        "three": "^0.169.0",
    },
    "devDependencies": {
        "@types/react": "^18.3.1",
        "@types/react-dom": "^18.3.1",
        "@types/three": "^0.169.0",
        "typescript": "^5.6.3",
    },
}


def credentials() -> tuple[str, str]:
    account = keys.first("huggingface")
    url = str(account.get("CLOUD_HF_URL", "")).strip().rstrip("/")
    token = str(account.get("CLOUD_HF_TOKEN", "")).strip()
    if not url:
        raise RuntimeError("Hugging Face Space URL is not configured. Add it under Settings → API keys.")
    if not url.startswith(("http://", "https://")):
        raise RuntimeError("Hugging Face Space URL must start with http:// or https://.")
    return url, token


def _headers(token: str) -> dict:
    headers = {"Bypass-Tunnel-Reminder": "true", "User-Agent": "YT-Video-Generator/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _pack_bundle(job_dir: Path, zip_path: Path) -> None:
    """Pack Remotion source, props.json, and job assets into the layout expected by the HF Space worker."""
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("package.json", json.dumps(WORKER_PACKAGE_JSON, indent=2))
        tsconfig = config.ROOT / "tsconfig.json"
        if tsconfig.is_file():
            try:
                tc = json.loads(tsconfig.read_text(encoding="utf-8"))
                tc["include"] = ["src"]
                zf.writestr("tsconfig.json", json.dumps(tc, indent=2))
            except ValueError:
                zf.write(tsconfig, "tsconfig.json")

        src_root = config.ROOT / "video" / "src"
        for fp in src_root.rglob("*"):
            if fp.is_file():
                zf.write(fp, (Path("src") / fp.relative_to(src_root)).as_posix())

        zf.write(job_dir / "props.json", "props.json")

        for fp in job_dir.rglob("*"):
            if not fp.is_file():
                continue
            rel = fp.relative_to(job_dir)
            if rel.parts[0] in SKIP_ASSETS or fp.suffix in (".tmp", ".downloading", ".zip"):
                continue
            zf.write(fp, (Path("public") / rel).as_posix())


def _download_stream(resp: requests.Response, out_path: Path) -> None:
    tmp_out = out_path.with_name(out_path.name + ".downloading")
    try:
        with open(tmp_out, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)
        os.replace(tmp_out, out_path)
    finally:
        if tmp_out.is_file():
            tmp_out.unlink(missing_ok=True)


def render_huggingface(
    job_id: str,
    job_dir: Path,
    out_path: Path,
    on_progress=None,
    composition: str = "Reel",
    concurrency: str = "2",
) -> None:
    """Upload the job bundle to the configured Hugging Face Space worker, stream progress, and download the MP4."""
    url, token = credentials()
    headers = _headers(token)
    fd, tmp_zip = tempfile.mkstemp(suffix=".zip", prefix=f"hf_bundle_{job_id}_")
    os.close(fd)
    zip_path = Path(tmp_zip)

    def report(pct: int, msg: str, log: bool = False) -> None:
        if on_progress:
            on_progress(pct, msg, log)

    try:
        report(31, "Packing bundle for Hugging Face", True)
        _pack_bundle(job_dir, zip_path)

        report(32, "Uploading bundle to Hugging Face Space", True)
        with open(zip_path, "rb") as bf:
            start_resp = requests.post(
                f"{url}/render/start",
                headers=headers,
                files={"bundle": ("bundle.zip", bf, "application/zip")},
                data={"composition": composition, "concurrency": concurrency, "gl": "angle"},
                timeout=300,
            )

        if start_resp.status_code in (404, 405):
            report(50, "Rendering on Hugging Face Space (sync)", True)
            with open(zip_path, "rb") as bf:
                resp = requests.post(
                    f"{url}/render",
                    headers=headers,
                    files={"bundle": ("bundle.zip", bf, "application/zip")},
                    data={"composition": composition, "concurrency": concurrency, "gl": "angle"},
                    timeout=900,
                    stream=True,
                )
            if resp.status_code >= 400:
                raise RuntimeError(f"Hugging Face render failed [{resp.status_code}]: {resp.text[:400]}")
            _download_stream(resp, out_path)
            report(96, "Downloaded video from Hugging Face", True)
            return

        if start_resp.status_code >= 400:
            raise RuntimeError(f"Hugging Face render failed [{start_resp.status_code}]: {start_resp.text[:400]}")

        rid = (start_resp.json() or {}).get("render_id")
        if not rid:
            raise RuntimeError("Hugging Face worker did not return a render_id.")

        report(34, f"Hugging Face queued ({rid})", True)

        seen_logs = 0
        last_bucket = -1
        poll_errors = 0
        deadline = time.time() + 2700

        while True:
            if time.time() > deadline:
                raise RuntimeError("Hugging Face render timed out after 45 minutes.")
            time.sleep(2.5)
            try:
                st_resp = requests.get(f"{url}/render/{rid}/status", headers=headers, timeout=20)
                if st_resp.status_code == 404:
                    raise RuntimeError(f"Hugging Face lost job {rid} (worker restarted or ran out of RAM).")
                if st_resp.status_code >= 500:
                    poll_errors += 1
                    if poll_errors > 12:
                        raise RuntimeError(f"Hugging Face status HTTP {st_resp.status_code}: {st_resp.text[:300]}")
                    continue
                if st_resp.status_code >= 400:
                    raise RuntimeError(f"Hugging Face status failed [{st_resp.status_code}]: {st_resp.text[:300]}")
                st = st_resp.json() or {}
                poll_errors = 0
            except requests.RequestException as exc:
                poll_errors += 1
                if poll_errors > 12:
                    raise RuntimeError(f"Hugging Face status unreachable: {exc}") from exc
                continue

            remote_logs = st.get("logs") or []
            if len(remote_logs) > seen_logs:
                for line in remote_logs[seen_logs:]:
                    logs.add("cloud-render", f"[HF] {line}", level="info", job=job_id)
                seen_logs = len(remote_logs)

            remote_pct = max(0.0, min(100.0, float(st.get("progress") or 0.0)))
            remote_msg = (st.get("message") or "Rendering...").strip()
            mapped_pct = 34 + int(60 * remote_pct / 100.0)
            bucket = int(remote_pct // 10)
            should_log = bucket > last_bucket and remote_pct > 0
            if should_log:
                last_bucket = bucket
            report(mapped_pct, f"Hugging Face ({int(remote_pct)}%): {remote_msg[:80]}", should_log)

            status = st.get("status")
            if status == "error":
                raise RuntimeError(f"Hugging Face render error: {st.get('error') or remote_msg}")
            if status == "done":
                break

        report(95, "Downloading rendered video from Hugging Face", True)
        dl_resp = requests.get(f"{url}/render/{rid}/download", headers=headers, timeout=300, stream=True)
        if dl_resp.status_code >= 400:
            raise RuntimeError(f"Hugging Face download failed [{dl_resp.status_code}]: {dl_resp.text[:400]}")
        _download_stream(dl_resp, out_path)
        report(96, "Hugging Face render complete", True)
    finally:
        zip_path.unlink(missing_ok=True)
