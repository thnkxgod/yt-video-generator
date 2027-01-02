"""Instagram Reels and Facebook Page video upload (Meta Graph API)."""
import contextlib
import http.server
import io
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import requests

from . import keys, logs, motion
from .youtube import UploadCancelled, _AbortFile

# No version in the address: Meta then uses the version the user's own app was made with.
GRAPH = "https://graph.facebook.com"
IG_MAX_BYTES = 300 * 1024 * 1024
GRAPH_VIDEO = "https://graph-video.facebook.com"
AI_NOTE = "Voice and visuals in this video are AI generated."
IG_CHUNK_BYTES = IG_MAX_BYTES  # the whole file in one request, as Meta documents; a broken send resumes from Meta's offset
IG_CHUNK_RETRIES = 4
POLL_SEC, POLL_TRIES = 5, 90  # Instagram is given 7.5 minutes to pull and process a video
FIELDS = {"facebook": ("FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"),
          "instagram": ("INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN")}


SUFFIX = ""  # "_en": this run's video is English, so it goes to the English Page and Instagram account


def connected(platform: str) -> bool:
    if platform + SUFFIX not in keys.SERVICES:  # a channel with no Facebook Page or Instagram (e.g. Neeraj's)
        return False
    return bool(keys.first(platform + SUFFIX).get(FIELDS[platform][0]))


def _account(platform: str) -> tuple:
    """(id, token) of the Page or Instagram account to post to."""
    account = keys.first(platform + SUFFIX)
    target, token = (account.get(f, "").strip() for f in FIELDS[platform])
    if not (target and token):
        raise RuntimeError(f"{platform.title()} is not connected. Add its ID and token in Settings, under API keys.")
    return target, token


def delete_facebook(video_id: str) -> None:
    """Removes a (scheduled) video from the Page."""
    _page, token = _account("facebook")
    _send("DELETE", f"{GRAPH}/{video_id}", "Facebook did not delete the video", headers={"Authorization": f"Bearer {token}"})


def _send(method: str, url: str, what: str, **options) -> dict:
    try:
        res = requests.request(method, url, timeout=options.pop("timeout", 60), **options)
    except requests.RequestException as exc:  # its text can hold the full address, so only the kind is shown
        raise RuntimeError(f"{what}: network problem ({type(exc).__name__}).")
    try:
        data = res.json()
    except ValueError:
        data = {}
    if not res.ok:
        error = data.get("error") if isinstance(data.get("error"), dict) else data.get("debug_info") or {}
        detail = error.get("error_user_msg") or error.get("message") or str(res.status_code)
        if error.get("error_subcode") == 5258005 or "API access blocked" in str(detail):
            raise RuntimeError(
                f"{what}: Meta temporarily blocked API access on your account (subcode 5258005). "
                "Check your Facebook notifications / Meta Account Quality for any security checkpoint, then retry."
            )
        raise RuntimeError(f"{what}: {detail}")
    return data


def caption(title: str, description: str) -> str:
    return f"{title}\n\n{description}".strip()[:2100] + f"\n\n{AI_NOTE}"


def upload_facebook(video: Path, title: str, description: str, publish_at: float = 0.0, cancel_check=None,
                    thumbnail: Path = None) -> str:
    """Posts the video on the Page (or schedules it when publish_at is set). Returns its address."""
    if cancel_check and cancel_check():
        raise UploadCancelled("Upload cancelled.")
    page, token = _account("facebook")
    payload = {"title": title[:100], "description": caption(title, description)}
    if publish_at:
        delta = publish_at - time.time()
        if delta < 600:
            raise RuntimeError("Facebook scheduled time must be at least 10 minutes in the future.")
        if delta > 30 * 86400:
            raise RuntimeError("Facebook scheduled time cannot be more than 30 days in the future.")
        payload["published"] = "false"
        payload["scheduled_publish_time"] = str(int(publish_at))
    def send(with_thumb: bool) -> dict:
        with video.open("rb") as fh:
            files = {"source": (video.name, _AbortFile(fh, cancel_check), "video/mp4")}
            if with_thumb:
                files["thumb"] = ("thumb.jpg", thumbnail.read_bytes(), "image/jpeg")  # the video's designed cover
            return _send("POST", f"{GRAPH_VIDEO}/{page}/videos", "Facebook refused the upload", timeout=900,
                         headers={"Authorization": f"Bearer {token}"}, data=payload, files=files)

    use_thumb = bool(thumbnail and Path(thumbnail).is_file())
    try:
        data = send(use_thumb)
    except UploadCancelled:
        raise
    except RuntimeError as exc:
        if not use_thumb:
            raise
        logs.add("upload facebook", f"Facebook did not take the cover picture; sending the video without it: {exc}",
                 level="warning")
        data = send(False)
    return f"https://www.facebook.com/{page}/videos/{data['id']}"


def upload_facebook_photo(image: Path, text: str) -> dict:
    """Posts a photo with its text on the Page. Returns {"url", "image_url"}: the post's address and a public address
    of the photo itself (Instagram fetches the same picture from there)."""
    page, token = _account("facebook")
    with Path(image).open("rb") as fh:
        data = _send("POST", f"{GRAPH}/{page}/photos", "Facebook refused the photo", timeout=180,
                     headers={"Authorization": f"Bearer {token}"}, data={"message": text[:6000], "published": "true"},
                     files={"source": ("post.jpg", fh, "image/jpeg")})
    url = f"https://www.facebook.com/{data.get('post_id') or data['id']}"
    image_url = ""
    try:
        images = _send("GET", f"{GRAPH}/{data['id']}", "Facebook did not show the photo",
                       headers={"Authorization": f"Bearer {token}"}, params={"fields": "images"}).get("images") or []
        image_url = max(images, key=lambda i: i.get("width", 0)).get("source", "") if images else ""
    except RuntimeError as exc:
        logs.add("upload facebook", f"The photo's address could not be read: {exc}", level="warning")
    return {"url": url, "image_url": image_url}


def upload_instagram_photo(image_url: str, text: str) -> str:
    """Posts a photo (fetched by Instagram from a public address) with its caption. Returns the post's address."""
    user, token = _account("instagram")
    auth = {"Authorization": f"Bearer {token}"}
    box = _send("POST", f"{GRAPH}/{user}/media", "Instagram refused the photo", headers=auth,
                data={"image_url": image_url, "caption": text[:2200]})
    for _ in range(20):  # a photo is ready in seconds
        state = _send("GET", f"{GRAPH}/{box['id']}", "Instagram did not answer", headers=auth,
                      params={"fields": "status_code"}).get("status_code")
        if state in ("FINISHED", None):
            break
        if state == "ERROR":
            raise RuntimeError("Instagram could not process the photo.")
        time.sleep(3)
    posted = _send("POST", f"{GRAPH}/{user}/media_publish", "Instagram did not publish the photo", headers=auth,
                   data={"creation_id": box["id"]})
    try:
        return _send("GET", f"{GRAPH}/{posted['id']}", "Instagram did not give the link", headers=auth,
                     params={"fields": "permalink"})["permalink"]
    except (RuntimeError, KeyError):
        return f"https://www.instagram.com/ (post {posted['id']})"


def _encode_1080p(video: Path, out: Path, crf: int = 18, max_kbps: int = 4500, audio_kbps: int = 192) -> Path:
    """Re-encode to Instagram's exact 1080p High-profile yuv420p +faststart spec while preserving crisp quality."""
    ffmpeg = motion._ffmpeg()
    subprocess.run([
        ffmpeg, "-y", "-v", "error", "-i", str(video),
        "-vf", "scale='if(gt(iw,ih),-2,min(1080,iw))':'if(gt(iw,ih),min(1080,ih),-2)'",
        "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", str(crf),
        "-maxrate", f"{max_kbps}k", "-bufsize", f"{max_kbps * 2}k",
        "-pix_fmt", "yuv420p", "-r", "30", "-g", "60",
        "-c:a", "aac", "-b:a", f"{audio_kbps}k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", str(out),
    ], check=True)
    return out


def _is_transient_ig_error(msg: str) -> bool:
    if "5258005" in msg or "API access blocked" in msg:
        return False
    return ("Request processing failed" in msg or "not in the status to upload" in msg
            or "network problem" in msg or "PartialRequestError" in msg
            or msg.endswith(("500", "502", "503", "504")))


def _rupload_offset(uri: str, token: str):
    """Ask Meta rupload how many bytes have already landed on its server."""
    try:
        res = requests.get(uri, headers={"Authorization": f"OAuth {token}"}, timeout=15)
        data = res.json() if res.ok else {}
        if "offset" in data:
            return int(data["offset"])
    except (requests.RequestException, ValueError, TypeError):
        pass
    return None


def _cloudflared_bin() -> str:
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in (
        r"C:\Program Files (x86)\cloudflared\cloudflared.exe",
        r"C:\Program Files\cloudflared\cloudflared.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    return ""


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        # Ignore client disconnects (e.g. Meta opening a new Range request) without noisy tracebacks.
        pass


def _open_ssh_tunnel(port: int, cancel_check=None):
    """Open an ephemeral HTTPS tunnel via Windows OpenSSH + serveo.net in ~3 seconds."""
    ssh = shutil.which("ssh") or r"C:\Windows\System32\OpenSSH\ssh.exe"
    if not Path(ssh).is_file() and not shutil.which("ssh"):
        return None, ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [ssh, "-o", "StrictHostKeyChecking=no", "-o", "ExitOnForwardFailure=yes",
         "-o", "ServerAliveInterval=15", "-o", "ConnectTimeout=10",
         "-R", f"80:127.0.0.1:{port}", "serveo.net"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=flags,
    )
    found = {"url": ""}
    ready = threading.Event()

    def _read() -> None:
        if proc.stdout is None:
            ready.set()
            return
        for line in proc.stdout:
            if not found["url"]:
                match = re.search(r"https://[A-Za-z0-9.-]+\.serveousercontent\.com", line)
                if match:
                    found["url"] = match.group(0)
                    ready.set()
        ready.set()

    threading.Thread(target=_read, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline and not ready.is_set():
        if cancel_check and cancel_check():
            proc.terminate()
            raise UploadCancelled("Upload cancelled.")
        ready.wait(0.5)
    if found["url"]:
        return proc, found["url"]
    proc.terminate()
    return None, ""


def _open_cf_tunnel(port: int, cancel_check=None):
    """Backup ephemeral HTTPS tunnel via cloudflared (only used if Registered tunnel connection completes)."""
    cf = _cloudflared_bin()
    if not cf:
        return None, ""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [cf, "tunnel", "--protocol", "http2", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=flags,
    )
    found = {"url": ""}
    ready = threading.Event()

    def _read() -> None:
        if proc.stdout is None:
            ready.set()
            return
        for line in proc.stdout:
            if not found["url"]:
                match = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if match:
                    found["url"] = match.group(0)
            if found["url"] and "Registered tunnel connection" in line:
                ready.set()
        ready.set()

    threading.Thread(target=_read, daemon=True).start()
    deadline = time.time() + 22
    while time.time() < deadline and not ready.is_set():
        if cancel_check and cancel_check():
            proc.terminate()
            raise UploadCancelled("Upload cancelled.")
        ready.wait(0.5)
    if found["url"] and ready.is_set():
        return proc, found["url"]
    proc.terminate()
    return None, ""


@contextlib.contextmanager
def _video_tunnel(video: Path, on_progress=None, cancel_check=None):
    """Temporarily expose a single video over an ephemeral HTTPS URL so Meta pulls original quality."""
    size = video.stat().st_size
    secret = secrets.token_urlsafe(24)
    route = f"/{secret}/video.mp4"
    lock = threading.Lock()
    state = {"max_end": 0, "pct_reported": -1, "hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_HEAD(self) -> None:
            self._serve(head=True)

        def do_GET(self) -> None:
            self._serve(head=False)

        def _serve(self, head: bool) -> None:
            if self.path.split("?", 1)[0] != route:
                self.send_error(404)
                return
            if not head and not self.headers.get("User-Agent", "").startswith("python-requests"):
                with lock:
                    state["hits"] += 1
            start, end = 0, size - 1
            status = 200
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                spec = rng[6:].split(",", 1)[0].strip()
                a, _, b = spec.partition("-")
                if a:
                    start = max(0, int(a))
                    end = min(size - 1, int(b)) if b else size - 1
                elif b:
                    suffix = int(b)
                    start = max(0, size - suffix)
                if start >= size or end < start:
                    self.send_error(416)
                    return
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if head:
                return
            try:
                with video.open("rb") as fh:
                    fh.seek(start)
                    rem = length
                    pos = start
                    while rem > 0:
                        if cancel_check and cancel_check():
                            return
                        buf = fh.read(min(65536, rem))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        pos += len(buf)
                        rem -= len(buf)
                        if on_progress and size > 0:
                            with lock:
                                if pos > state["max_end"]:
                                    state["max_end"] = pos
                                    pct = min(99, pos * 100 // size)
                                    if pct >= state["pct_reported"] + 5 or pct >= 99:
                                        state["pct_reported"] = pct
                                        on_progress(min(0.95, pos / size), f"Instagram downloading video ({pct}%)")
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    srv = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    proc = None
    try:
        for opener in (_open_ssh_tunnel, _open_cf_tunnel):
            proc, public_url = opener(port, cancel_check=cancel_check)
            if public_url:
                yield f"{public_url}{route}", (lambda: state["hits"])
                return
        yield "", (lambda: 0)
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass
        srv.shutdown()
        srv.server_close()


def _upload_ig_chunks(uri: str, token: str, video: Path, cancel_check=None, on_progress=None) -> None:
    """Upload a video in 2 MB resumable chunks when direct tunnel pull is unavailable."""
    size = video.stat().st_size
    offset = 0
    retries = 0
    with video.open("rb") as fh:
        while offset < size:
            if cancel_check and cancel_check():
                raise UploadCancelled("Upload cancelled.")
            fh.seek(offset)
            chunk = fh.read(IG_CHUNK_BYTES)
            if not chunk:
                break
            try:
                _send("POST", uri, "Instagram did not receive the video", timeout=900,
                      data=_AbortFile(io.BytesIO(chunk), cancel_check),
                      headers={"Authorization": f"OAuth {token}", "offset": str(offset), "file_size": str(size)})
                offset += len(chunk)
                retries = 0
                if on_progress:
                    on_progress(offset / size, f"Uploading to Instagram ({offset * 100 // size}%)")
            except UploadCancelled:
                raise
            except RuntimeError as exc:
                if retries >= IG_CHUNK_RETRIES or not _is_transient_ig_error(str(exc)):
                    raise
                srv_offset = _rupload_offset(uri, token)
                # If Meta discarded all progress back to 0, retrying the dead container only loops 97% -> 0%.
                if offset > 0 and srv_offset == 0:
                    raise
                retries += 1
                time.sleep(2)
                if srv_offset is not None and 0 <= srv_offset <= size:
                    offset = srv_offset


def _poll_ig_container(auth: dict, box_id: str, cancel_check=None) -> str:
    for _ in range(POLL_TRIES):
        if cancel_check and cancel_check():
            raise UploadCancelled("Upload cancelled.")
        state = _send("GET", f"{GRAPH}/{box_id}", "Instagram could not be asked about the video",
                      headers=auth, params={"fields": "status_code,status"})
        if state.get("status_code") == "FINISHED":
            return box_id
        if state.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram could not process the video: {state.get('status', '')}")
        for _ in range(POLL_SEC):
            if cancel_check and cancel_check():
                raise UploadCancelled("Upload cancelled.")
            time.sleep(1)
    raise RuntimeError("Instagram is still processing the video after seven minutes. Try again later.")


def _create_and_poll_ig(user: str, token: str, video: Path, text: str, cancel_check=None, on_progress=None) -> str:
    if cancel_check and cancel_check():
        raise UploadCancelled("Upload cancelled.")
    auth = {"Authorization": f"Bearer {token}"}
    with _video_tunnel(video, on_progress=on_progress, cancel_check=cancel_check) as (video_url, hits):
        if video_url:
            for attempt in range(2):
                try:
                    if on_progress:
                        on_progress(0.05, "Connecting Instagram to download original video")
                    box = _send("POST", f"{GRAPH}/{user}/media", "Instagram refused the upload", headers=auth,
                                data={"media_type": "REELS", "video_url": video_url, "caption": text})
                    return _poll_ig_container(auth, box["id"], cancel_check=cancel_check)
                except UploadCancelled:
                    raise
                except RuntimeError as exc:
                    if not (_is_transient_ig_error(str(exc)) or "could not process the video" in str(exc)):
                        raise
                    if attempt == 0 and hits() == 0:
                        time.sleep(10)  # trycloudflare DNS had not propagated to Meta yet; retry once
                        continue
                    logs.add("upload instagram", f"Direct URL pull failed, trying resumable upload: {exc}", level="warning")
                    break

    if on_progress:
        on_progress(0.0, "Uploading to Instagram")
    box = _send("POST", f"{GRAPH}/{user}/media", "Instagram refused the upload", headers=auth,
                data={"media_type": "REELS", "upload_type": "resumable", "caption": text})
    _upload_ig_chunks(box["uri"], token, video, cancel_check=cancel_check, on_progress=on_progress)
    if on_progress:
        on_progress(1.0, "Waiting for Instagram to process video")
    return _poll_ig_container(auth, box["id"], cancel_check=cancel_check)


def _video_seconds(path: Path) -> float:
    out = subprocess.run([motion._ffmpeg(), "-i", str(path)], capture_output=True, text=True, errors="replace").stderr
    found = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    return int(found[1]) * 3600 + int(found[2]) * 60 + float(found[3]) if found else 0.0


def _check_ig_length(media_id: str, token: str, expected: float) -> None:
    """Instagram once kept only the first 11-15 seconds of each Reel (its download through a tunnel broke off).
    After posting, its own copy is measured; a short one is reported at once (the API cannot delete it)."""
    try:
        info = _send("GET", f"{GRAPH}/{media_id}", "Instagram media", headers={"Authorization": f"Bearer {token}"},
                     params={"fields": "media_url"})
        with tempfile.TemporaryDirectory(prefix="ig_check_") as td:
            copy = Path(td) / "ig.mp4"
            copy.write_bytes(requests.get(info["media_url"], timeout=180).content)
            got = _video_seconds(copy)
    except (RuntimeError, KeyError, requests.RequestException, OSError):
        return  # could not check; the upload itself worked
    if expected and got and got < expected * 0.9:
        logs.add("upload instagram", f"Instagram kept only {got:.0f} of {expected:.0f} seconds of the Reel",
                 "Please delete this Reel on Instagram and post the video again (the API cannot delete it).")


COVER_SECONDS = 0.15  # the designed thumbnail at the start of the Instagram copy: its cover (API Reels use a frame)


def _encode_with_cover(video: Path, thumb: Path, out: Path) -> Path:
    """Instagram's copy: the thumbnail for a blink, then the video, in Instagram's format (1080p H.264, AAC)."""
    probe = subprocess.run([motion._ffmpeg(), "-i", str(video)], capture_output=True, text=True, errors="replace").stderr
    size = re.search(r"Video:.*?(\d{3,5})x(\d{3,5})", probe)
    w, h = (int(size[1]), int(size[2])) if size else (1080, 1920)
    if max(w, h) > 1920:  # Instagram's limit; keeps the shape
        w, h = (1080, round(1080 * h / w / 2) * 2) if w < h else (round(1080 * w / h / 2) * 2, 1080)
    graph = (f"[0:v]scale={w}:{h},format=yuv420p[c];anullsrc=r=48000:cl=stereo,atrim=0:{COVER_SECONDS}[s];"
             f"[1:v]scale={w}:{h},format=yuv420p[v];[1:a]aformat=sample_rates=48000:channel_layouts=stereo[a];"
             f"[c][s][v][a]concat=n=2:v=1:a=1[ov][oa]")
    subprocess.run([motion._ffmpeg(), "-y", "-v", "error", "-loop", "1", "-framerate", "30", "-t", str(COVER_SECONDS),
                    "-i", str(thumb), "-i", str(video), "-filter_complex", graph, "-map", "[ov]", "-map", "[oa]",
                    "-c:v", "libx264", "-profile:v", "high", "-preset", "veryfast", "-crf", "18", "-maxrate", "6000k",
                    "-bufsize", "12000k", "-pix_fmt", "yuv420p", "-r", "30", "-g", "60", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", str(out)], check=True)
    return out


def upload_instagram(video: Path, title: str, description: str, cancel_check=None, on_progress=None,
                     thumbnail: Path = None) -> str:
    """Publishes the video as a Reel. It is first made into Instagram's own format, then sent straight to Instagram's
    upload server (resumable). The tunnel way, where Instagram downloads the file itself, lost the end of videos."""
    user, token = _account("instagram")
    if video.stat().st_size > IG_MAX_BYTES:
        raise RuntimeError(f"This video is {video.stat().st_size // 2 ** 20} MB; Instagram takes at most 300 MB.")
    auth = {"Authorization": f"Bearer {token}"}
    text = caption(title, description)
    expected = _video_seconds(video)
    with tempfile.TemporaryDirectory(prefix="ig_upload_") as td:
        if on_progress:
            on_progress(0.0, "Preparing the video for Instagram (1080p)")
        ready, cover = None, False
        if thumbnail and Path(thumbnail).is_file():
            try:
                ready, cover = _encode_with_cover(video, Path(thumbnail), Path(td) / "reel_cover.mp4"), True
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                logs.add("upload instagram", f"Could not put the thumbnail first; the first frame is the cover: {exc}",
                         level="warning")
        if ready is None:
            try:
                ready = _encode_1080p(video, Path(td) / "reel_1080p.mp4", crf=18, max_kbps=6000, audio_kbps=192)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                logs.add("upload instagram", f"Could not prepare the video, sending it as it is: {exc}", level="warning")
                ready = video
        box_id = ""
        for attempt in range(3):  # each try is a new container: a failed one cannot be reused
            try:
                box = _send("POST", f"{GRAPH}/{user}/media", "Instagram refused the upload", headers=auth,
                            data={"media_type": "REELS", "upload_type": "resumable", "caption": text,
                                  # the cover is the frame this many milliseconds in: the thumbnail when it was added
                                  "thumb_offset": str(int(COVER_SECONDS * 500)) if cover else "0"})
                _upload_ig_chunks(box["uri"], token, ready, cancel_check=cancel_check, on_progress=on_progress)
                if on_progress:
                    on_progress(1.0, "Waiting for Instagram to process the video")
                box_id = _poll_ig_container(auth, box["id"], cancel_check=cancel_check)
                break
            except UploadCancelled:
                raise
            except RuntimeError as exc:
                if attempt == 2 or not (_is_transient_ig_error(str(exc)) or "could not process the video" in str(exc)):
                    raise
                logs.add("upload instagram", f"Upload try {attempt + 1} failed, trying again: {exc}", level="warning")
                time.sleep(10)
    posted = _send("POST", f"{GRAPH}/{user}/media_publish", "Instagram did not publish the video", headers=auth,
                   data={"creation_id": box_id})
    _check_ig_length(posted["id"], token, expected)
    try:
        return _send("GET", f"{GRAPH}/{posted['id']}", "Instagram link", headers=auth,
                     params={"fields": "permalink"})["permalink"]
    except (RuntimeError, KeyError):  # it is published; only the link is missing
        return "https://www.instagram.com/"
