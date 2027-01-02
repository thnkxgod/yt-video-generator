"""YouTube Data API v3: sign-in, resumable upload, thumbnail, trends and view counts."""
import json
import secrets
import time
import urllib.parse
from pathlib import Path

import requests

from . import config, keys, logs, store

REDIRECT = "http://127.0.0.1:5050/oauth/callback"
TOKEN_FILE = config.DATA / "youtube_token.json"
CLIENT = "youtube"  # the key whose OAuth client signs in (another channel may bring its own, e.g. youtube_neeraj)
# youtube: also lets the dashboard delete a scheduled video you did not like (needs Connect YouTube once more)
SCOPES = ("https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly "
          "https://www.googleapis.com/auth/youtube")
API = "https://www.googleapis.com/youtube/v3"
_states = set()


def connected() -> bool:
    return TOKEN_FILE.is_file()


def auth_url() -> str:
    client_id = keys.first(CLIENT).get("YOUTUBE_CLIENT_ID")
    if not client_id:
        raise RuntimeError("Add your YouTube Client ID and Secret in Settings first.")
    state = secrets.token_urlsafe(24)
    _states.add(state)
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code",
        "scope": SCOPES, "access_type": "offline", "prompt": "consent", "state": state})


def _token_call(data: dict) -> dict:
    client = keys.first(CLIENT)
    res = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": client.get("YOUTUBE_CLIENT_ID"),
        "client_secret": client.get("YOUTUBE_CLIENT_SECRET"), **data}, timeout=30)
    if res.status_code != 200:
        raise RuntimeError(f"Google sign-in failed: {res.json().get('error_description') or res.status_code}")
    return res.json()


def finish_auth(code: str, state: str) -> None:
    if state not in _states:
        raise RuntimeError("Sign-in link expired. Press Connect again.")
    _states.discard(state)
    token = _token_call({"code": code, "redirect_uri": REDIRECT, "grant_type": "authorization_code"})
    token["expires_at"] = time.time() + token["expires_in"] - 60
    TOKEN_FILE.write_text(json.dumps(token), encoding="utf-8")


def _headers() -> dict:
    if not connected():
        raise RuntimeError("YouTube is not connected. Open Settings and press Connect YouTube.")
    token = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    if time.time() > token["expires_at"]:
        fresh = _token_call({"refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
        token.update(fresh, expires_at=time.time() + fresh["expires_in"] - 60)
        TOKEN_FILE.write_text(json.dumps(token), encoding="utf-8")
    return {"Authorization": f"Bearer {token['access_token']}"}


def delete(video_id: str) -> None:
    """Removes one of the channel's videos (a scheduled one the owner did not like)."""
    res = requests.delete("https://www.googleapis.com/youtube/v3/videos", params={"id": video_id},
                          headers=_headers(), timeout=60)
    if res.status_code == 404:
        return  # already gone
    if res.status_code == 403:
        raise RuntimeError("YouTube did not allow deleting it: connect YouTube once more (Settings -> Connect YouTube) "
                           "so the app may delete videos, or delete it in YouTube Studio.")
    if not res.ok:
        raise RuntimeError(f"YouTube did not delete it ({res.status_code}).")


class UploadCancelled(RuntimeError):
    """Raised when the user stops an in-progress upload."""


class _AbortFile:
    """Wraps a binary file handle so streaming uploads abort immediately when cancelled."""

    def __init__(self, fh, cancel_check=None):
        self._fh = fh
        self._cancel = cancel_check

    def read(self, size: int = -1) -> bytes:
        if self._cancel and self._cancel():
            raise UploadCancelled("Upload cancelled.")
        return self._fh.read(size)

    def __len__(self) -> int:
        pos = self._fh.tell()
        self._fh.seek(0, 2)
        end = self._fh.tell()
        self._fh.seek(pos)
        return max(0, end - pos)

    def __getattr__(self, name):
        return getattr(self._fh, name)


def upload(video: Path, thumbnail: Path, meta: dict, publish_at: float = 0.0, cancel_check=None) -> str:
    if cancel_check and cancel_check():
        raise UploadCancelled("Upload cancelled.")
    status = {
        "privacyStatus": "private" if publish_at else meta["privacy"],
        "selfDeclaredMadeForKids": False,
        "containsSyntheticMedia": True,  # AI voice / visuals are disclosed
    }
    if publish_at:
        status["publishAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(publish_at))
    body = {
        "snippet": {"title": meta["title"][:100], "description": meta["description"][:4800] + "\n\nVoice and visuals in this video are AI generated.",
                    "tags": meta.get("tags", [])[:15], "categoryId": "22"},
        "status": status,
    }
    start = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        headers={**_headers(), "X-Upload-Content-Type": "video/mp4",
                 "X-Upload-Content-Length": str(video.stat().st_size)},
        json=body, timeout=60)
    if start.status_code != 200:
        raise RuntimeError(f"YouTube refused the upload: {start.text[:300]}")
    with video.open("rb") as fh:
        done = requests.put(start.headers["Location"], headers={**_headers(), "Content-Type": "video/mp4"},
                            data=_AbortFile(fh, cancel_check), timeout=900)
    if done.status_code not in (200, 201):
        raise RuntimeError(f"Upload failed: {done.text[:300]}")
    video_id = done.json()["id"]
    if thumbnail.is_file():  # needs a phone-verified channel; failure is not fatal
        set_thumbnail(video_id, thumbnail)
    return video_id


def set_thumbnail(video_id: str, thumbnail: Path, wait: float = 600) -> bool:
    """Sets the designed thumbnail. For Shorts YouTube asks to do it only once the video has finished processing
    (set earlier, it is kept only for some places while Shorts show a frame of the video), so it waits for that."""
    start = time.time()
    while time.time() - start < wait:
        try:
            item = (requests.get("https://www.googleapis.com/youtube/v3/videos", headers=_headers(), timeout=30,
                                 params={"part": "processingDetails", "id": video_id}).json().get("items") or [{}])[0]
            state = (item.get("processingDetails") or {}).get("processingStatus")
        except (requests.RequestException, ValueError):
            state = None
        if state in ("succeeded", "failed", "terminated"):
            break
        time.sleep(20)
    for attempt in range(2):
        try:
            res = requests.post(f"https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId={video_id}",
                                headers={**_headers(), "Content-Type": "image/jpeg"}, data=thumbnail.read_bytes(), timeout=60)
            if res.ok:
                return True
            logs.add("upload youtube", f"YouTube did not take the thumbnail ({res.status_code})", res.text[:400],
                     level="warning")
        except requests.RequestException as exc:
            logs.add("upload youtube", f"The thumbnail could not be sent: {exc}", level="warning")
        time.sleep(30)
    return False


def trending(niche: str) -> list:
    """Most viewed recent Shorts for the niche (search costs 100 quota units)."""
    if not connected() or not niche:
        return []
    after = time.strftime("%Y-%m-%dT00:00:00Z", time.gmtime(time.time() - 14 * 86400))
    res = requests.get(f"{API}/search", headers=_headers(), timeout=30, params={
        "part": "snippet", "q": niche, "type": "video", "videoDuration": "short",
        "order": "viewCount", "publishedAfter": after, "maxResults": 10})
    ids = [i["id"]["videoId"] for i in res.json().get("items", [])] if res.ok else []
    return [f"- {title} ({views} views)" for title, views in _stats(ids).values()]


def _stats(ids: list) -> dict:
    if not ids:
        return {}
    res = requests.get(f"{API}/videos", headers=_headers(), timeout=30,
                       params={"part": "snippet,statistics", "id": ",".join(ids[:50])})
    return {i["id"]: (i["snippet"]["title"], int(i["statistics"].get("viewCount", 0)))
            for i in res.json().get("items", [])} if res.ok else {}


def refresh_views() -> int:
    jobs = [j for j in store.list_jobs(100) if j.get("youtube_id")]
    stats = _stats([j["youtube_id"] for j in jobs])
    for job in jobs:
        if job["youtube_id"] in stats:
            store.update_job(job["id"], views=stats[job["youtube_id"]][1])
    return len(stats)
