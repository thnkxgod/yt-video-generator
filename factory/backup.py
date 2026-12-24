"""A copy of each finished video, kept until it is online, so a run that dies while waiting does not lose it.

GitHub's machines are wiped when a run ends. The copy goes to a draft release of the repo ("pending-videos"):
draft releases are private to the repo's owner, even on a public repo. The 15-minute check (factory/claim.py)
finds a video whose time has passed and whose run is gone, and `python -m factory.autorun rescue ID` uploads
it at once from this copy. Copies are deleted once the video is online, and by the nightly clean-up.
"""
import json
import os
import time
from pathlib import Path

import requests

TAG = "pending-videos"


def _repo() -> tuple:
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    return token, repo


def available() -> bool:
    return all(_repo())


def _head(token: str, **extra) -> dict:
    return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", **extra}


def _release(create: bool = True) -> dict:
    token, repo = _repo()
    api = f"https://api.github.com/repos/{repo}/releases"
    res = requests.get(api, headers=_head(token), params={"per_page": 100}, timeout=30)
    res.raise_for_status()
    found = next((r for r in res.json() if r.get("tag_name") == TAG and r.get("draft")), None)
    if found or not create:
        return found or {}
    res = requests.post(api, headers=_head(token), timeout=30, json={
        "tag_name": TAG, "name": "Videos waiting to go online (automatic, private draft)", "draft": True,
        "body": "Copies of finished videos until they are uploaded. Managed by the auto news workflow."})
    res.raise_for_status()
    return res.json()


def _assets(release: dict) -> list:
    token, repo = _repo()
    res = requests.get(f"https://api.github.com/repos/{repo}/releases/{release['id']}/assets",
                       headers=_head(token), params={"per_page": 100}, timeout=30)
    return res.json() if res.ok else []


def save(record_id: str, job: dict, job_dir: Path) -> bool:
    """Uploads the video, its thumbnail and its job data. False when it could not."""
    token, repo = _repo()
    release = _release()
    names = {f"{record_id}.mp4": job_dir / "video.mp4", f"{record_id}.jpg": job_dir / "thumb.jpg"}
    data = {k: v for k, v in job.items() if k not in ("script", "draft")}
    old = {a["name"]: a["id"] for a in _assets(release)}
    for name in list(names) + [f"{record_id}.json"]:
        if name in old:  # a retry replaces its own earlier copy
            requests.delete(f"https://api.github.com/repos/{repo}/releases/assets/{old[name]}", headers=_head(token), timeout=30)
    upload = release["upload_url"].split("{")[0]
    for name, path in names.items():
        if not path.is_file():
            continue
        with path.open("rb") as fh:
            res = requests.post(upload, params={"name": name}, data=fh, timeout=600,
                                headers=_head(token, **{"Content-Type": "application/octet-stream"}))
        if not res.ok:
            return False
    res = requests.post(upload, params={"name": f"{record_id}.json"}, timeout=60,
                        data=json.dumps(data, ensure_ascii=False).encode("utf-8"),
                        headers=_head(token, **{"Content-Type": "application/json"}))
    return res.ok


def load(record_id: str, into: Path) -> dict:
    """Downloads the copy into `into` (video.mp4, thumb.jpg). Returns the job data, or {} when there is no copy."""
    token, repo = _repo()
    release = _release(create=False)
    if not release:
        return {}
    found = {a["name"]: a for a in _assets(release)}
    if f"{record_id}.mp4" not in found or f"{record_id}.json" not in found:
        return {}
    into.mkdir(parents=True, exist_ok=True)
    for name, target in ((f"{record_id}.mp4", "video.mp4"), (f"{record_id}.jpg", "thumb.jpg"), (f"{record_id}.json", "job.json")):
        if name not in found:
            continue
        with requests.get(f"https://api.github.com/repos/{repo}/releases/assets/{found[name]['id']}", stream=True,
                          headers=_head(token, Accept="application/octet-stream"), timeout=600) as res:
            res.raise_for_status()
            with (into / target).open("wb") as fh:
                for chunk in res.iter_content(1 << 20):
                    fh.write(chunk)
    return json.loads((into / "job.json").read_text(encoding="utf-8"))


def drop(record_id: str) -> None:
    """Deletes the copy of one video (it is online now)."""
    if not available():
        return
    token, repo = _repo()
    try:
        release = _release(create=False)
        for a in _assets(release) if release else []:
            if a["name"].split(".")[0] == record_id:
                requests.delete(f"https://api.github.com/repos/{repo}/releases/assets/{a['id']}", headers=_head(token), timeout=30)
    except requests.RequestException:
        pass


def prune(days: float) -> int:
    """Deletes copies older than `days` (videos that never went online and are too old to matter)."""
    if not available():
        return 0
    token, repo = _repo()
    release = _release(create=False)
    gone = 0
    for a in _assets(release) if release else []:
        made = time.mktime(time.strptime(a["created_at"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        if made < time.time() - days * 86400:
            if requests.delete(f"https://api.github.com/repos/{repo}/releases/assets/{a['id']}", headers=_head(token), timeout=30).ok:
                gone += 1
    return gone
