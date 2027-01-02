"""Read-only dashboard for the auto news videos, made to run on Render's free plan (see render.yaml).

It stores nothing: every page is built from the GitHub repo (the run records in the autopilot-data branch and the
Actions runs), kept in memory for a minute or two only. Password protected with DASHBOARD_PASSWORD.
"""
from datetime import datetime, timedelta, timezone
import base64
import hashlib
import hmac
import json
import os
import platform
import re
from pathlib import Path
import threading
import time
from urllib.parse import urlparse

import requests
from flask import Flask, Response, jsonify, redirect, render_template_string, request, session

REPO = os.environ.get("GITHUB_REPO", "").strip()  # owner/name of the repo that makes the videos (set on Render)
TOKEN = os.environ.get("GITHUB_TOKEN", "")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
# Neeraj's own login (set NEERAJ_PASSWORD on Render): he sees only his channel's videos, Waiting, Create and his times
NEERAJ_PASSWORD = os.environ.get("NEERAJ_PASSWORD", "")
NEERAJ_PATHS = re.compile(r"/(mine|mine/videos|waiting|create|neeraj|neeraj/request|logout|media/\d+|waiting/[\w-]+/\w+)?")


def _is_neeraj() -> bool:
    return session.get("who") == "neeraj"


def _mine(record: dict) -> bool:
    """A record of Neeraj's channel (older records without a channel are the owner's)."""
    return (record or {}).get("channel") == "neeraj"
DEFAULT_TIMES = os.environ.get("AUTO_NEWS_TIMES", "05:00,06:00,17:00,18:00,18:35")
MAX_TIMES = 24
WORKFLOW = "auto-news.yml"
TTL = 180  # GitHub allows 60 reads an hour without a token
IST = timezone(timedelta(hours=5, minutes=30))
STARTED = time.time()
PLATFORMS = {"youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024  # a song upload on the Music page
_lock = threading.Lock()
_cache = {"at": 0.0, "data": None, "files": {}}  # files: path -> (sha, record); only the current files are kept


def _gh(url: str, **kw) -> requests.Response:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "yt-news-dashboard"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return requests.get(url, headers=headers, timeout=20, **kw)


_why = {"text": ""}  # why the last variable read failed, in plain words


_vars = {"at": 0.0, "values": {}}  # every repo variable, read in one GitHub call and kept 30 seconds
_vars_lock = threading.Lock()


def _all_variables() -> dict | None:
    """{name: value} of every repo variable, from one GitHub call every 30 seconds (a page reads about 30 of them;
    one call each made the first page load take half a minute, and a second person's page then timed out)."""
    with _vars_lock:
        if time.time() - _vars["at"] < 30:
            return _vars["values"]
        try:
            res = _gh(f"https://api.github.com/repos/{REPO}/actions/variables", params={"per_page": 30})
            if not res.ok:
                return None
            body = res.json()
            values = {v["name"]: v.get("value", "") for v in body.get("variables", [])}
            page = 2
            while len(values) < int(body.get("total_count") or 0) and page < 6:
                more = _gh(f"https://api.github.com/repos/{REPO}/actions/variables", params={"per_page": 30, "page": page})
                if not more.ok:
                    return None
                values.update({v["name"]: v.get("value", "") for v in more.json().get("variables", [])})
                page += 1
        except (requests.RequestException, ValueError, KeyError):
            return None
        _vars.update(at=time.time(), values=values)
        return values


def _variable(name: str) -> str | None:
    """A repo variable (needs GITHUB_TOKEN). None when it cannot be read; _why then says why."""
    if not TOKEN:
        _why["text"] = "GITHUB_TOKEN is not set on Render (or the service has not redeployed since it was added)."
        return None
    known = _all_variables()
    if known is not None:
        _why["text"] = ""
        return known.get(name, "")
    try:
        res = _gh(f"https://api.github.com/repos/{REPO}/actions/variables/{name}")
    except requests.RequestException as exc:
        _why["text"] = f"GitHub could not be reached: {exc}"
        return None
    if res.status_code == 404:
        _why["text"] = ""
        return ""
    if res.ok:
        _why["text"] = ""
        return res.json().get("value", "")
    try:
        said = res.json().get("message", "")
    except ValueError:
        said = res.text[:200]
    hint = {401: "The token is wrong or expired: make a new one and paste it again.",
            403: f"The token may not read variables: give it access to {REPO} with 'Variables: Read and write'.",
            404: f"The token cannot see {REPO}: choose that repository under 'Repository access'."}.get(res.status_code, "")
    _why["text"] = f"GitHub answered {res.status_code} ({said}). {hint}".strip()
    return None


def _set_variable(name: str, value: str) -> None:
    """Creates or updates a repo variable. GitHub refuses empty values, so an empty one is deleted instead.
    Right after a variable is made GitHub can still say "not found" (404) and then "already exists" (409) for a
    few seconds, so both are tried again."""
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}", "User-Agent": "yt-news-dashboard"}
    url = f"https://api.github.com/repos/{REPO}/actions/variables"
    with _vars_lock:
        _vars["values"] = {**_vars["values"], name: value}  # the pages see the new value at once
    res = None
    for attempt in range(4):
        if not value:
            res = requests.delete(f"{url}/{name}", headers=headers, timeout=20)
            if res.status_code in (204, 404):
                return
        else:
            res = requests.patch(f"{url}/{name}", headers=headers, json={"name": name, "value": value}, timeout=20)
            if res.status_code == 404:
                res = requests.post(url, headers=headers, json={"name": name, "value": value}, timeout=20)
            if res.ok:
                return
        if res.status_code not in (404, 409, 500, 502, 503):
            break
        time.sleep(1.5 * (attempt + 1))
    try:
        said = res.json().get("message", "")
    except ValueError:
        said = res.text[:200]
    hint = (" The GITHUB_TOKEN needs the repository permission 'Variables: Read and write'."
            if res.status_code in (401, 403) else " Press Save again in a moment.")
    raise RuntimeError(f"GitHub did not save {name} ({res.status_code} {said}).{hint}")


def parse_times(text: str) -> list:
    out = []
    for part in re.split(r"[,\s]+", str(text or "")):
        found = re.fullmatch(r"(\d{1,2})[:.](\d{2})", part.strip())
        if found and int(found[1]) < 24 and int(found[2]) < 60:
            out.append(f"{int(found[1]):02d}:{found[2]}")
    return sorted(set(out))


def settings() -> dict:
    """The schedule as the GitHub runs see it."""
    times = _variable("AUTO_NEWS_TIMES")
    why = _why["text"]
    topic = _variable("AUTO_NEWS_TOPIC") or ""
    mode = _variable("AUTO_NEWS_MODE") or ("categories" if topic else "random")
    cats = _variable("AUTO_NEWS_CATEGORIES") or topic
    content = _variable("AUTO_CONTENT_CATEGORIES") or "mythology, amazing facts, science, technology, AI"
    return {"content": content,"times": parse_times(times) if times else parse_times(DEFAULT_TIMES), "topic": topic, "mode": mode,
            "categories": cats, "lead": _number(_variable("AUTO_NEWS_LEAD_HOURS"), 2, 1, 5),
            "keep": _number(_variable("AUTO_NEWS_KEEP_DAYS"), 3, 1, 7),
            "length": _number(_variable("AUTO_VIDEO_SECONDS"), DEFAULT_LENGTH, 30, 180),
            "formats": parse_formats(_variable("AUTO_SLOT_FORMATS")),
            "posts": parse_post_times(_variable("AUTO_POST_TIMES")),
            "breaking": _variable("AUTO_BREAKING") == "on",
            "news_per_day": _number(_variable("AUTO_NEWS_PER_DAY"), 0, 0, 8),
            "when": (_variable("AUTO_NEWS_WHEN") or "upcoming") if (_variable("AUTO_NEWS_WHEN") or "upcoming") in NEWS_WHEN else "upcoming",
            "make": "video" if _variable("AUTO_VISUAL_MODE") == "video" else "photo",
            "model": _variable("AUTO_VIDEO_MODEL") if _variable("AUTO_VIDEO_MODEL") in VIDEO_MODELS else "ltx",
            "per_day": _number(_variable("AUTO_VIDEO_PER_DAY"), 1, 1, 4),
            "gpu": "kaggle" if _variable("AUTO_VIDEO_GPU") == "kaggle" else "modal",
            "editable": bool(TOKEN), "read_ok": times is not None, "why": why,
            "sets": {"all": {"name": "all", "times": parse_times(times) if times else parse_times(DEFAULT_TIMES),
                             "formats": parse_formats(_variable("AUTO_SLOT_FORMATS")),
                             "posts": parse_post_times(_variable("AUTO_POST_TIMES"))}}}


def _mode_sets(mode: str, times: list, formats: dict, posts: list) -> dict:
    """The times of each mode: News mode and Facts & stories mode keep their own video and post times. The chosen
    mode's times are the live variables the runs read; the other mode's are kept in AUTO_MODE_SETS."""
    live = "content" if mode == "content" else "news"
    try:
        kept = json.loads(_variable("AUTO_MODE_SETS") or "{}")
    except ValueError:
        kept = {}
    out = {}
    for name in ("news", "content"):
        if name == live:
            out[name] = {"name": name, "times": times, "formats": formats, "posts": posts}
        else:
            other = kept.get(name) or {}
            out[name] = {"name": name, "times": parse_times(other.get("times", "")) if other else list(times),
                         "formats": parse_formats(other.get("formats", "")) if other else dict(formats),
                         "posts": parse_post_times(other.get("posts", "")) if other else []}
    return out


def _number(text, default: int, low: int, high: int) -> int:
    try:
        return int(min(high, max(low, int(float(text)))))
    except (TypeError, ValueError):
        return default


MAX_CATEGORIES = 20
LENGTHS = [30, 40, 50, 60, 75, 90, 105, 120, 150, 180]  # seconds, up to 3 minutes
SHAPES = {"9:16": "Portrait (9:16)", "16:9": "Landscape (16:9)"}
POST_KINDS = {"fact": "Unknown fact", "latest": "Latest & upcoming"}
LANGS = {"hi": "Hindi", "en": "English"}
CHANNELS = {"main": "Curious With Why: Facts", "global": "Curious Updater: BGMI News", "neeraj": "Neeraj: BGMI News"}


CHANNEL_SHORT = {"main": "Curious With Why", "global": "BGMI News (Curious Updater)", "neeraj": "Neeraj BGMI News"}


def _record_channel(record: dict) -> str:
    """The channel a video went to (older English videos went to the Global channel; older ones to the main one)."""
    return record.get("channel") or ("global" if record.get("lang") == "en" else "main")


def format_text(formats: dict) -> str:
    """AUTO_SLOT_FORMATS from {"17:00": (shape, seconds, lang, channel)}."""
    flag = {"global": "/news", "neeraj": "/neeraj"}
    return ",".join(f"{t}={a}/{n}" + ("/en" if g == "en" else "") + flag.get(c, "") for t, (a, n, g, c) in sorted(formats.items()))


def _other_channel(formats_text: str, keep: str) -> dict:
    """The times of one channel only, from the live AUTO_SLOT_FORMATS (so one page never drops another's times)."""
    return {t: f for t, f in parse_formats(formats_text).items() if (f[3] == keep) == True}


def parse_post_times(text: str) -> list:
    """[("07:00", "fact")] from the AUTO_POST_TIMES variable ("07:00=fact,08:30=latest")."""
    out = {}
    for part in re.split(r"[,\s]+", str(text or "")):
        found = re.fullmatch(r"(\d{1,2})[:.](\d{2})=(fact|latest)", part.strip())
        if found and int(found[1]) < 24 and int(found[2]) < 60:
            out[f"{int(found[1]):02d}:{found[2]}"] = found[3]
    return sorted(out.items())


def parse_formats(text: str) -> dict:
    """{"05:00": ("9:16", 60, "hi", "main")} from "05:00=9:16/60,17:00=16:9/90/news" (AUTO_SLOT_FORMATS): each time's
    shape, length, language and channel ("main": Facts & stories, "global": BGMI News on the Global channel)."""
    out = {}
    for part in str(text or "").split(","):
        found = re.fullmatch(r"\s*(\d{1,2}):(\d{2})=(9:16|16:9)/(\d{2,3})((?:/(?:hi|en|news|neeraj))*)\s*", part)
        if found:
            flags = found[5].split("/")
            chan = "neeraj" if "neeraj" in flags else ("global" if "news" in flags else "main")
            out[f"{int(found[1]):02d}:{found[2]}"] = (found[3], _number(found[4], DEFAULT_LENGTH, 30, 180),
                                                       "en" if "en" in flags else "hi", chan)
    return out
# Video mode is built but switched off for now: its options show only with VIDEO_MODE_FEATURE=on (on Render)
VIDEO_ON = os.environ.get("VIDEO_MODE_FEATURE", "").strip().lower() == "on"
# Video mode: AI video clips made on Kaggle's free GPU (about 30 hours a week, about an hour per video)
VIDEO_MODELS = {"ltx": ("LTX-Video", "Fast. Good for most stories."),
                "wan": ("Wan 2.1", "Smoother, more natural motion, but slower.")}
VIDEO_GPUS = {"modal": ("Modal", "Fast H100 GPU, about 5 minutes a video, from Modal's free monthly credits."),
              "kaggle": ("Kaggle", "Free T4 GPU, about 40 minutes a video plus a queue.")}
DEFAULT_LENGTH = 35


def length_label(sec: int) -> str:
    return f"{sec} seconds" if sec < 60 else (f"{sec // 60} min" + (f" {sec % 60} s" if sec % 60 else ""))


NEWS_WHEN = {"upcoming": ("Today + what is coming", "The latest news (the last 36 hours) and news about upcoming matches, launches and events (default)."),
             "today": ("Only today", "Only news from the last 24 hours.")}


def clean_categories(text: str) -> str:
    """Comma list without blanks or repeats; whole categories only, never cut in the middle."""
    seen, out = set(), []
    for part in str(text or "").split(","):
        cat = " ".join(part.split())[:60]
        if cat and cat.lower() not in seen:
            seen.add(cat.lower())
            out.append(cat)
    return ", ".join(out[:MAX_CATEGORIES])


def _records(problems: list) -> list:
    res = _gh(f"https://api.github.com/repos/{REPO}/git/trees/autopilot-data?recursive=1")
    if res.status_code == 404:
        problems.append("No run history yet (the autopilot-data branch appears after the first run).")
        return []
    if not res.ok:
        problems.append(f"GitHub history could not be read ({res.status_code}). " +
                        ("Add a GITHUB_TOKEN on Render to raise GitHub's limit." if res.status_code in (403, 429) else ""))
        return [rec for _, rec in _cache["files"].values()]
    wanted = {i["path"]: i["sha"] for i in res.json().get("tree", [])
              if i["path"].startswith("runs/") and i["path"].endswith(".json")}
    kept = {}
    for path, sha in wanted.items():
        old = _cache["files"].get(path)
        if old and old[0] == sha:
            kept[path] = old
            continue
        raw = _gh(f"https://api.github.com/repos/{REPO}/git/blobs/{sha}")  # by its hash: never a stale copy
        if raw.ok:
            try:
                kept[path] = (sha, json.loads(base64.b64decode(raw.json()["content"])))
            except (ValueError, KeyError):
                pass
    _cache["files"] = kept  # files that are gone from the branch leave memory too
    return [rec for _, rec in kept.values()]


def _actions(problems: list) -> list:
    res = _gh(f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW}/runs", params={"per_page": 25})
    if not res.ok:
        problems.append(f"GitHub Actions runs could not be read ({res.status_code}).")
        return []
    out = []
    for r in res.json().get("workflow_runs", []):
        began = _iso(r.get("run_started_at") or r.get("created_at"))
        ended = _iso(r.get("updated_at")) if r.get("status") == "completed" else time.time()
        out.append({"id": r["id"], "event": r.get("event"), "status": r.get("status"), "conclusion": r.get("conclusion"),
                    "started": began, "minutes": round((ended - began) / 60, 1) if began else None,
                    "url": _safe(r.get("html_url")), "title": r.get("display_title", "")})
    return out


def _iso(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _safe(url) -> str:
    """Only plain web links are ever put into a page."""
    return url if isinstance(url, str) and re.match(r"https?://", url) else ""


def _when(stamp) -> str:
    return datetime.fromtimestamp(stamp, IST).strftime("%d %b, %I:%M %p") if stamp else "-"


def explain(rec: dict, now: float, at: float = 0, lead_h: float = 2) -> dict:
    """Plain-words status of one video: label, colour (tone) and a detail line."""
    hhmm = lambda t: datetime.fromtimestamp(t, IST).strftime("%H:%M")
    if not rec:
        if at and now < at - lead_h * 3600:
            return {"label": "Scheduled", "tone": "grey", "detail": f"making starts about {hhmm(at - lead_h * 3600)}"}
        if at and now < at + 1800:
            return {"label": "Pending", "tone": "yellow", "detail": "starts at the next 15-minute check"}
        return {"label": "Missed", "tone": "red", "detail": "no run took this time"}
    status, stage = rec.get("status", ""), rec.get("stage", "")
    at = rec.get("slot_at", at)
    if rec.get("test"):
        return {"label": "Test video", "tone": "grey", "detail": "made only, never uploaded"}
    if status == "uploaded":
        late = (rec.get("uploaded_at", at) - at) / 60
        where = ", ".join(PLATFORMS.get(p, p) for p in (rec.get("links") or {}))
        if late > 10:
            return {"label": f"Online, {late:.0f} min late", "tone": "yellow",
                    "detail": ("rescued from its backup · " if rec.get("rescued") else "") + where}
        return {"label": "Online", "tone": "green", "detail": f"at {hhmm(rec.get('uploaded_at', at))} on {where}"}
    if status == "failed":
        return {"label": "Failed", "tone": "red", "detail": (stage + " · " if stage else "") + (rec.get("error") or "")[:200]}
    if status == "skipped":
        return {"label": "Skipped", "tone": "grey", "detail": stage or "skipped by you"}
    if status == "scheduled":
        return {"label": "Scheduled", "tone": "blue", "detail": stage or f"goes public at {hhmm(at)} IST"}
    labels = {"claimed": ("Starting", "picking the news story"), "made": ("Render complete", "video ready"),
              "waiting": ("Ready, waiting", f"uploads at {hhmm(at)} IST"), "uploading": ("Uploading", stage or "uploading"),
              "rescuing": ("Uploading late", stage or "uploading the backup copy")}
    label, detail = labels.get(status, ("Making", stage or "working"))
    if status == "making" and "Rendering" in stage:
        label = "Rendering"
    if status == "making" and stage:
        detail = stage
    quiet = (now - rec.get("stage_at", rec.get("started", now))) / 60
    if status not in ("waiting",) and quiet > 40:
        detail += f" · no update for {quiet:.0f} min"
    return {"label": label, "tone": "blue", "detail": detail}


STEPS = [("Picking", 8), ("Searching", 8), ("Writing", 22), ("music", 32), ("photos", 40), ("voice", 50),
         ("motion", 62), ("Rendering", 72), ("thumbnail", 86), ("Video ready", 90), ("Uploading", 94)]
ACTIVE = ("claimed", "making", "made", "uploading", "rescuing")


def progress(rec: dict) -> int:
    """How far a video is, 0-100, from the step its run last reported."""
    if rec.get("status") in ("uploaded", "scheduled", "waiting"):
        return 100
    if rec.get("status") == "claimed":
        return 4
    stage = str(rec.get("stage") or "")
    return max([pct for word, pct in STEPS if word.lower() in stage.lower()] or [6])


def _slots_today(records: list, now: float, times: list, lead_h: float = 2) -> list:
    today = datetime.fromtimestamp(now, IST).date()
    out = []
    for part in times:
        found = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", part)
        if not found:
            continue
        at = datetime(today.year, today.month, today.day, int(found[1]), int(found[2]), tzinfo=IST).timestamp()
        rec = next((r for r in records if r.get("id") == str(int(at))), None)
        info = explain(rec, now, at, lead_h)
        state = info["label"]
        if not rec and state == "Missed" and not any(not r.get("test") and r.get("slot_at", 0) <= at for r in records):
            state, info = "Before the first run", {"label": "Before the first run", "tone": "grey", "detail": ""}
        out.append({"time": f"{int(found[1]):02d}:{found[2]}", "at": at, "state": state, "rec": rec, "info": info})
    return out


def _own_machine() -> dict:
    """The dashboard's own Render instance."""
    info = {"python": platform.python_version(), "cpu_count": os.cpu_count(), "uptime_min": round((time.time() - STARTED) / 60)}
    try:
        status = dict(line.split(":", 1) for line in open("/proc/self/status", encoding="ascii"))
        info["rss_mb"] = round(int(status["VmRSS"].split()[0]) / 1024)
        mem = dict(line.split(":", 1) for line in open("/proc/meminfo", encoding="ascii"))
        info["ram_total_mb"] = round(int(mem["MemTotal"].split()[0]) / 1024)
        info["ram_free_mb"] = round(int(mem["MemAvailable"].split()[0]) / 1024)
        try:  # the container's own limit (Render's plan size), when cgroups show it
            limit = int(open("/sys/fs/cgroup/memory.max", encoding="ascii").read().strip())
            info["limit_mb"] = round(limit / 1048576)
        except (OSError, ValueError):
            pass
    except (OSError, KeyError, ValueError):
        pass
    return info


_started: list = []  # Create requests sent to GitHub, until their run shows up


def data() -> dict:
    with _lock:
        busy = _cache["data"] and (_cache["data"].get("making") or _cache["data"].get("started"))
        if _cache["data"] and time.time() - _cache["at"] < (30 if busy else TTL):
            return _cache["data"]
        problems: list = []
        now = time.time()
        try:
            records = [r for r in _records(problems)  # videos only, not the mail notes
                       if str(r.get("id", "")).isdigit() or str(r.get("id", "")).startswith(("test-", "custom-"))]
        except requests.RequestException as exc:
            problems.append(f"GitHub could not be reached: {exc}")
            records = []
        try:
            runs = [r for r in _actions(problems)
                    if not (r["conclusion"] == "success" and (r["minutes"] or 0) < 2.5)]  # quick checks: nothing due
        except requests.RequestException:
            runs = []
        records.sort(key=lambda r: r.get("slot_at", 0), reverse=True)
        real = [r for r in records if not r.get("test")]
        week = [r for r in real if r.get("slot_at", 0) > now - 7 * 86400 and r.get("slot_at", 0) <= now + 7200]
        made = [r for r in week if r.get("made")]
        platform_ok = {p: sum(1 for r in week if (r.get("links") or {}).get(p)) for p in PLATFORMS}
        errors = [dict(e, run=r.get("slot"), story=r.get("story", "")) for r in records
                  for e in (r.get("logs") or []) if e.get("level") == "error" and e.get("time", 0) > now - 7 * 86400]
        errors.sort(key=lambda e: e.get("time", 0), reverse=True)
        conf = settings()
        slots = _slots_today(records, now, conf["times"], conf["lead"])
        for r in records:
            r["info"] = explain(r, now, r.get("slot_at", 0), conf["lead"])
            r["chan"] = CHANNEL_SHORT.get(_record_channel(r), "")
        for sl in slots:  # a planned time's channel: its video's, else the one set in Settings
            sl["chan"] = (sl["rec"] or {}).get("chan") or CHANNEL_SHORT.get((conf["formats"].get(sl["time"]) or ("", 0, "", "main"))[3], "")
            r["pct"] = progress(r)
        # videos being made now (auto and your own), plus Create requests GitHub has not started yet
        making = [r for r in records if r.get("status") in ACTIVE and not r.get("test")
                  and now - r.get("stage_at", r.get("started", now)) < 3 * 3600]
        started = [x for x in _started if now - x["at"] < 900
                   and not any(str(r.get("id", "")).startswith("custom-") and r.get("started", 0) >= x["at"] - 120 for r in records)]
        by_run = {}
        for r in records:
            for key in ("run", "rescue_run"):
                if r.get(key):
                    by_run[str(r[key])] = r
        for run in runs:
            rec = by_run.get(str(run["id"]))
            if rec:
                run["doing"] = f"{rec.get('slot', '')}: {rec['info']['label']}" + (f" · {rec['info']['detail']}" if rec["info"]["detail"] else "")
            elif run["status"] != "completed":
                run["doing"] = "Checking what is due"
            else:
                run["doing"] = "Report and clean-up" if run["event"] == "schedule" else ""
        recent = [r for r in real if r.get("slot_at", 0) <= now][:3]
        missed = [s for s in slots if s["state"] == "Missed"]
        if (recent and recent[0].get("status") == "failed") or missed:
            health, why = "red", "The last video failed or a time was missed."
        elif any(r.get("error") for r in recent) or any(r["conclusion"] == "failure" for r in runs[:3]):
            health, why = "yellow", "Recent problems: see the errors below."
        elif not real:
            health, why = "grey", "No video has run yet."
        else:
            health, why = "green", "Recent videos were made and uploaded."
        upcoming = [s["at"] for s in slots if s["at"] > now] or [s["at"] + 86400 for s in slots]
        result = {
            "health": health, "why": why, "problems": problems, "now": now, "next": min(upcoming) if upcoming else 0,
            "slots": slots, "records": records[:40], "runs": runs, "errors": errors[:30], "making": making, "started": started,
            "week": {"total": len(week), "uploaded": sum(r.get("status") == "uploaded" for r in week),
                     "failed": sum(r.get("status") == "failed" for r in week),
                     "avg_make_min": round(sum(r["made"] - r["started"] for r in made) / len(made) / 60, 1) if made else None,
                     "platforms": platform_ok},
            "latest": next((r for r in records if r.get("metrics")), None),
            "settings": conf,
            "own": _own_machine(),
        }
        _cache.update(at=time.time(), data=result)
        return result


app.secret_key = hashlib.sha256(f"yt-news-dashboard|{PASSWORD}".encode()).hexdigest()  # new password: everyone logs in again
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=True,
                  PERMANENT_SESSION_LIFETIME=timedelta(days=14))
_tries: dict = {}  # address -> [failed login times], to slow down password guessing


@app.before_request
def guard():
    if request.path in ("/healthz", "/login", "/manifest.webmanifest", "/sw.js", "/offline", "/ui/hi", "/ui/en") or request.path.startswith("/static/"):
        return None  # the app files a phone needs to install the dashboard; they hold no data
    if not PASSWORD:
        return Response("Set DASHBOARD_PASSWORD in Render's environment settings to open the dashboard.", 503)
    if not REPO:
        return Response("Set GITHUB_REPO (your-github-name/your-repo) in Render's environment settings.", 503)
    if session.get("ok"):
        if _is_neeraj():
            if request.path == "/":
                return redirect("/mine", 303)
            if not NEERAJ_PATHS.fullmatch(request.path):
                return Response("This page is not part of Neeraj's dashboard.", 403)
        return None
    if request.method == "GET":
        return redirect("/login?next=" + requests.utils.quote(request.full_path.rstrip("?")), 303)
    return Response("Please log in again.", 401)


@app.route("/login", methods=["GET", "POST"])
def login():
    if not PASSWORD:
        return Response("Set DASHBOARD_PASSWORD in Render's environment settings to open the dashboard.", 503)
    error = ""
    addr = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
    if request.method == "POST":
        recent = [t for t in _tries.get(addr, []) if t > time.time() - 600]
        if len(recent) >= 5:
            error = "Too many wrong passwords. Wait 10 minutes and try again."
        elif _same_site() and (hmac.compare_digest(str(request.form.get("password") or ""), PASSWORD) or (
                NEERAJ_PASSWORD and hmac.compare_digest(str(request.form.get("password") or ""), NEERAJ_PASSWORD))):
            neeraj = not hmac.compare_digest(str(request.form.get("password") or ""), PASSWORD)
            _tries.pop(addr, None)
            ui = session.get("ui")
            session.clear()
            if ui:
                session["ui"] = ui
            session.permanent = request.form.get("remember") == "on"
            session["ok"] = True
            if neeraj:
                session["who"] = "neeraj"
            nxt = "/mine" if neeraj else str(request.args.get("next") or "/")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", 303)
        else:
            _tries[addr] = recent + [time.time()]
            time.sleep(1)  # slows guessing down
            error = "Wrong password."
    return render_template_string(LOGIN_PAGE, error=error)


@app.get("/ui/<lang>")
def ui_language(lang: str):
    """The dashboard's language: English, or easy Hindi (kept in the login cookie, also before logging in)."""
    session["ui"] = "hi" if lang == "hi" else "en"
    back = urlparse(request.headers.get("Referer") or "")
    path = back.path if back.netloc == request.host and back.path.startswith("/") else "/"
    return redirect(path + (f"?{back.query}" if back.query and back.netloc == request.host else ""), 303)


@app.after_request
def hindi_pages(res):
    if session.get("ui") == "hi" and res.mimetype == "text/html" and not res.direct_passthrough:
        from dashboard import hindi
        res.set_data(hindi.translate(res.get_data(as_text=True)))
    return res


@app.post("/logout")
def logout():
    ui = session.get("ui")
    session.clear()
    if ui:
        session["ui"] = ui
    return redirect("/login", 303)


@app.get("/settings")
def settings_page():
    return _page("settings", SETTINGS_BODY, "Settings", s=settings(), saved=request.args.get("saved"), error="",
                 nreq=neeraj_request(), nmax=neeraj_max(), nmsg=request.args.get("nmsg", ""),
                 max_times=MAX_TIMES, cleaned=request.args.get("cleaned", ""))


@app.post("/settings")
def save_settings():
    # the form must come from this dashboard, not from another site in the same browser
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if urlparse(origin).netloc != request.host:
        return Response("Refused: the request did not come from this dashboard.", 403)
    def read_set(prefix: str):
        f = request.form
        langs = f.getlist(prefix + "lang")
        rows = zip(f.getlist(prefix + "time"), f.getlist(prefix + "shape"), f.getlist(prefix + "length"),
                   langs + ["hi"] * (len(f.getlist(prefix + "time")) - len(langs)))
        chans = f.getlist(prefix + "chan")
        formats = {}
        for (t, shape, sec, lang), chan in zip(rows, chans + ["main"] * 50):
            for hhmm in parse_times(t):
                formats[hhmm] = (shape if shape in SHAPES else "9:16", _number(sec, DEFAULT_LENGTH, 30, 180),
                                 "en" if lang == "en" else "hi", chan if chan in CHANNELS else "main")
        posts = {}
        for t, kind in zip(f.getlist(prefix + "post_time"), f.getlist(prefix + "post_kind")):
            for hhmm in parse_times(t):
                posts[hhmm] = kind if kind in POST_KINDS else "fact"
        return formats, sorted(posts.items())[:6]

    def as_text(formats, posts):
        return {"times": ",".join(sorted(formats)), "formats": format_text(formats),
                "posts": ",".join(f"{t}={k}" for t, k in posts)}

    formats, post_times = read_set("")
    times = sorted(formats)
    live = "news"  # both channels run together: the news settings apply to the Global channel's times
    mode = request.form.get("mode") if request.form.get("mode") in ("categories", "content") else "random"
    mode = "categories" if mode == "categories" else "random"
    cats = clean_categories(request.form.get("categories"))
    content = clean_categories(request.form.get("content"))
    topic = cats if mode == "categories" else ""  # what the GitHub runs read
    lead = _number(request.form.get("lead"), 2, 1, 5)
    keep = _number(request.form.get("keep"), 3, 1, 7)
    when = request.form.get("when") if request.form.get("when") in NEWS_WHEN else "upcoming"
    length = formats[times[0]][1] if times else DEFAULT_LENGTH  # for anything without its own length
    make = "video" if request.form.get("make") == "video" else "photo"
    model = request.form.get("model") if request.form.get("model") in VIDEO_MODELS else "ltx"
    per_day = _number(request.form.get("per_day"), 1, 1, 4)
    gpu = "kaggle" if request.form.get("gpu") == "kaggle" else "modal"
    error = ""
    if not TOKEN:
        error = "Add a GITHUB_TOKEN on Render (see the note below) so the dashboard can save."
    elif not times:
        error = "Keep at least one time."
    elif mode == "categories" and not cats:
        error = "Type at least one category, or choose Random."
    elif mode == "content" and not content:
        error = "Type at least one niche category for content videos."
    elif len([c for c in str(request.form.get("categories") or "").split(",") if c.strip()]) > MAX_CATEGORIES:
        error = f"At most {MAX_CATEGORIES} categories."
    elif len(times) > MAX_TIMES:
        error = f"At most {MAX_TIMES} videos a day."
    else:
        try:
            _set_variable("AUTO_NEWS_TIMES", ",".join(times))  # every channel's times are on this page
            _set_variable("AUTO_NEWS_MODE", mode)
            _set_variable("AUTO_NEWS_CATEGORIES", cats)  # kept while Random is chosen
            _set_variable("AUTO_CONTENT_CATEGORIES", content)
            _set_variable("AUTO_NEWS_TOPIC", topic)
            _set_variable("AUTO_NEWS_LEAD_HOURS", str(lead))
            _set_variable("AUTO_NEWS_KEEP_DAYS", str(keep))
            _set_variable("AUTO_NEWS_WHEN", when)
            _set_variable("AUTO_VIDEO_SECONDS", str(length))
            _set_variable("AUTO_POST_TIMES", ",".join(f"{t}={k}" for t, k in post_times))
            news_per_day = _number(request.form.get("news_per_day"), 0, 0, 8)
            _set_variable("AUTO_NEWS_PER_DAY", str(news_per_day))
            _set_variable("AUTO_BREAKING", "on" if news_per_day else "off")
            _set_variable("AUTO_SLOT_FORMATS", format_text(formats))
            _set_variable("NEERAJ_MAX", str(sum(1 for f in formats.values() if f[3] == "neeraj")))
            if VIDEO_ON:  # video mode is switched off: its variables are left alone
                _set_variable("AUTO_VISUAL_MODE", make)
                _set_variable("AUTO_VIDEO_MODEL", model)
                _set_variable("AUTO_VIDEO_PER_DAY", str(per_day))
                _set_variable("AUTO_VIDEO_GPU", gpu)
            with _lock:
                _cache["at"] = 0  # the next page shows the new schedule
            return redirect("/settings?saved=1", 303)
        except (RuntimeError, requests.RequestException) as exc:
            error = str(exc)
    return _page("settings", SETTINGS_BODY, "Settings", s={"times": times, "formats": formats, "posts": post_times, "news_per_day": _number(request.form.get("news_per_day"), 0, 0, 8),
                 "sets": {"all": {"name": "all", "times": times, "formats": formats, "posts": post_times}}, "topic": topic, "mode": mode, "categories": cats, "content": content, "when": when, "length": length, "make": make, "model": model, "per_day": per_day, "gpu": gpu,
                 "lead": lead, "keep": keep, "editable": bool(TOKEN), "read_ok": True},
                 saved="", error=error, max_times=MAX_TIMES, cleaned=""), 400


@app.post("/cleanup")
def cleanup_now():
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if urlparse(origin).netloc != request.host:
        return Response("Refused: the request did not come from this dashboard.", 403)
    if not TOKEN:
        return redirect("/settings?cleaned=notoken", 303)
    res = requests.post(f"https://api.github.com/repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches", timeout=20,
                        headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}"},
                        json={"ref": "main", "inputs": {"slot": "00:00", "mode": "cleanup"}})
    return redirect(f"/settings?cleaned={'1' if res.status_code == 204 else res.status_code}", 303)


PWA_HEAD = """<link rel="manifest" href="/manifest.webmanifest"><meta name="theme-color" content="#6d4aff">
<link rel="icon" type="image/png" sizes="96x96" href="/static/logo.png"><link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<meta name="apple-mobile-web-app-capable" content="yes"><meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="News videos"><meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<script>if('serviceWorker' in navigator)addEventListener('load',function(){navigator.serviceWorker.register('/sw.js')})</script>"""


@app.get("/manifest.webmanifest")
def manifest():
    data = {"name": "News videos", "short_name": "News videos", "start_url": "/", "scope": "/", "display": "standalone",
            "background_color": "#ffffff", "theme_color": "#6d4aff", "description": "Your automatic video channel",
            "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}
    return Response(json.dumps(data), mimetype="application/manifest+json")


SW_JS = """const C='nv-2';
self.addEventListener('install',e=>{e.waitUntil(caches.open(C).then(c=>c.addAll(['/offline','/static/logo.png'])));self.skipWaiting()});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x!==C).map(x=>caches.delete(x)))));self.clients.claim()});
self.addEventListener('fetch',e=>{if(e.request.mode==='navigate')e.respondWith(fetch(e.request).catch(()=>caches.match('/offline')))});"""


@app.get("/sw.js")
def service_worker():  # pages always come fresh from the server; only the "no internet" page is kept
    return Response(SW_JS, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/offline")
def offline():
    return Response("""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>No internet</title><body style="margin:0;display:grid;place-items:center;min-height:100vh;background:#0e1016;color:#eceef4;font:16px system-ui;text-align:center">
<div><img src="/static/logo.png" width="72" alt="" style="border-radius:18px"><h2>No internet</h2>
<p style="color:#9aa1b2">Your videos keep going online by themselves.<br>Connect to the internet to see them.</p>
<button onclick="location.reload()" style="background:#6d4aff;color:#fff;border:0;border-radius:12px;padding:12px 20px;font:600 15px system-ui">Try again</button></div>""",
                    mimetype="text/html")


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/api/data")
def api_data():
    return jsonify(data())


def _page(tab: str, body: str, title: str, **ctx):
    """Every page: one layout with the navigation bar and the light/dark theme."""
    d = ctx.pop("d", None) or data()
    waiting = ctx.pop("waiting_count", None)
    if not _is_neeraj() and TOKEN:
        ctx.setdefault("bell", {"slot": bool(neeraj_request()), "videos": len(video_requests())})
    if waiting is None:
        waiting = len(_visible_pending()) if TOKEN else 0
    return render_template_string(LAYOUT.replace("%%BODY%%", body), tab=tab, title=title, d=d, when=_when, safe=_safe,
                                  PLATFORMS=PLATFORMS, NEWS_WHEN=NEWS_WHEN, LENGTHS=LENGTHS, SHAPES=SHAPES, POST_KINDS=POST_KINDS, LANGS=LANGS, CHANNELS=CHANNELS, VIDEO_MODELS=VIDEO_MODELS, VIDEO_GPUS=VIDEO_GPUS, VIDEO_ON=VIDEO_ON, length_label=length_label, repo=REPO, waiting_count=waiting, **ctx)


@app.get("/")
def home():
    return _page("overview", OVERVIEW, "Overview", refresh=True, msg=request.args.get("msg", ""))


@app.get("/videos")
def videos_page():
    return _page("videos", VIDEOS, "Videos", refresh=True)


@app.get("/errors")
def errors_page():
    return _page("errors", ERRORS, "Errors", refresh=True)


@app.get("/system")
def system_page():
    return _page("system", SYSTEM, "System", refresh=True)


# ---- videos waiting to go online (their backup copies in the private draft release) -------------------------

_pending_cache = {"at": 0.0, "items": [], "jobs": {}}


def _api(method: str, path: str, **kw) -> requests.Response:
    headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {TOKEN}", "User-Agent": "yt-news-dashboard"}
    headers.update(kw.pop("headers", {}))
    return requests.request(method, f"https://api.github.com/repos/{REPO}{path}", headers=headers, timeout=30, **kw)


def pending(fresh: bool = False) -> list:
    """Finished videos not online yet: [{id, video, thumb, title, description, record}], soonest first."""
    if not fresh and time.time() - _pending_cache["at"] < 60:
        return _pending_cache["items"]
    items = []
    try:
        rels = _api("GET", "/releases", params={"per_page": 100})
        rel = next((r for r in (rels.json() if rels.ok else []) if r.get("tag_name") == "pending-videos" and r.get("draft")), None)
        assets = _api("GET", f"/releases/{rel['id']}/assets", params={"per_page": 100}).json() if rel else []
        groups = {}
        for a in assets if isinstance(assets, list) else []:
            rid, _, ext = a["name"].rpartition(".")
            groups.setdefault(rid, {})[ext] = a
        records = {str(r.get("id")): r for r in (data().get("records") or [])}
        for rid, g in groups.items():
            if "mp4" not in g:
                continue
            job = _pending_cache["jobs"].get(g.get("json", {}).get("id"))
            if job is None and "json" in g:
                res = _api("GET", f"/releases/assets/{g['json']['id']}", headers={"Accept": "application/octet-stream"})
                job = res.json() if res.ok else {}
                _pending_cache["jobs"][g["json"]["id"]] = job
            rec = records.get(rid, {})
            if rec.get("status") in ("uploaded", "deleted"):
                continue
            items.append({"id": rid, "video": g["mp4"]["id"], "thumb": g.get("jpg", {}).get("id"),
                          "size_mb": round(g["mp4"]["size"] / 1e6, 1), "title": (job or {}).get("title") or rec.get("title") or rec.get("story", ""),
                          "description": (job or {}).get("description") or rec.get("description", ""), "record": rec,
                          "info": rec.get("info") or explain(rec, time.time())})
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return _pending_cache["items"]
    items.sort(key=lambda i: float(i["record"].get("upload_at") or i["record"].get("slot_at") or 0))
    _pending_cache.update(at=time.time(), items=items)
    return items


def _same_site() -> bool:
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    return urlparse(origin).netloc == request.host


def _update_record(rid: str, **changes) -> bool:
    """Changes one run record in the autopilot-data branch (the runs and the checker read it)."""
    import base64 as b64
    for _ in range(3):
        res = _api("GET", f"/contents/runs/{rid}.json", params={"ref": "autopilot-data"})
        if not res.ok:
            return False
        meta = res.json()
        rec = json.loads(b64.b64decode(meta["content"]))
        rec.update(changes)
        put = _api("PUT", f"/contents/runs/{rid}.json", json={
            "message": f"Dashboard: {changes.get('stage', 'change')}", "sha": meta["sha"], "branch": "autopilot-data",
            "content": b64.b64encode(json.dumps(rec, ensure_ascii=False, indent=1).encode()).decode()})
        if put.ok:
            with _lock:
                _cache["at"] = 0
            return True
        if put.status_code != 409:
            return False
    return False


def _visible_pending(fresh: bool = False) -> list:
    """The waiting videos this login may see: Neeraj only his channel's."""
    items = pending(fresh)
    return [i for i in items if _mine(i.get("record"))] if _is_neeraj() else items


def _known(rid: str) -> dict:
    return next((i for i in _visible_pending() if i["id"] == rid), {})


# ---- background music: songs in the private draft release "music-library", one file each ---------------------

MUSIC_TAG = "music-library"
MUSIC_CATS = {"mystery": "Mystery / suspense", "facts": "Facts / curious", "energetic": "Energetic / sports",
              "calm": "Calm / inspiring", "sad": "Sad / emotional", "devotional": "Devotional / mythology",
              "news": "News (used by every news video)",
              "sfx-news": "News transition sounds (one plays on every cut of a news video)"}


def _music_release() -> dict:
    rels = _api("GET", "/releases", params={"per_page": 100})
    rel = next((r for r in (rels.json() if rels.ok else []) if r.get("tag_name") == MUSIC_TAG), None)
    if rel:
        return rel
    res = _api("POST", "/releases", json={"tag_name": MUSIC_TAG, "name": "Background music library (private draft)",
                                          "draft": True, "body": "Songs used under the videos, managed on the dashboard."})
    return res.json() if res.ok else {}


def _music_assets(rel: dict) -> list:
    res = _api("GET", f"/releases/{rel['id']}/assets", params={"per_page": 100}) if rel else None
    return res.json() if res is not None and res.ok else []


def _music_notes(assets: list) -> dict:
    a = next((a for a in assets if a["name"] == "notes.json"), None)
    if not a:
        return {"tracks": {}, "credits": {}}
    res = _api("GET", f"/releases/assets/{a['id']}", headers={"Accept": "application/octet-stream"})
    try:
        return res.json()
    except ValueError:
        return {"tracks": {}, "credits": {}}


def _save_music_notes(rel: dict, assets: list, notes: dict) -> None:
    for a in assets:
        if a["name"] == "notes.json":
            _api("DELETE", f"/releases/assets/{a['id']}")
    requests.post(f"https://uploads.github.com/repos/{REPO}/releases/{rel['id']}/assets", params={"name": "notes.json"},
                  headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}, timeout=60,
                  data=json.dumps(notes, ensure_ascii=False).encode("utf-8"))


@app.get("/music")
def music_page():
    songs, error = {}, ""
    if not TOKEN:
        error = "Add a GITHUB_TOKEN on Render so the dashboard can show the music."
    else:
        try:
            rel = _music_release()
            assets = _music_assets(rel)
            notes = _music_notes(assets).get("tracks", {})
            for a in assets:
                if "__" not in a["name"]:
                    continue
                cat, file = a["name"].split("__", 1)
                songs.setdefault(cat, []).append({"id": a["id"], "file": file, "note": notes.get(cat, {}).get(file, ""),
                                                  "mb": round(a["size"] / 1e6, 1)})
        except requests.RequestException as exc:
            error = f"GitHub did not answer: {exc}"
    return _page("music", MUSIC, "Music", songs=songs, cats=MUSIC_CATS, error=error, msg=request.args.get("msg", ""))


@app.get("/music/play/<int:aid>")
def music_play(aid: int):
    """Streams one song from the private release, so it can be heard on the dashboard."""
    res = requests.get(f"https://api.github.com/repos/{REPO}/releases/assets/{aid}", stream=True, timeout=60,
                       headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/octet-stream"})
    if not res.ok:
        return Response("Not found", 404)
    return Response(res.iter_content(1 << 16), mimetype="audio/mpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.post("/music/add")
def music_add():
    if not _same_site():
        return Response("Refused: the request did not come from this dashboard.", 403)
    f = request.files.get("song")
    cat = request.form.get("category") if request.form.get("category") in MUSIC_CATS else "mystery"
    note = " ".join(str(request.form.get("note") or "").split())[:160]
    if not f or not f.filename:
        return redirect("/music?msg=Choose a song file first.", 303)
    ext = Path(f.filename).suffix.lower()
    if ext not in (".mp3", ".m4a", ".wav", ".ogg"):
        return redirect("/music?msg=Use an mp3, m4a, wav or ogg file.", 303)
    data = f.read()
    if len(data) > 25_000_000:
        return redirect("/music?msg=That file is over 25 MB. Use a shorter or smaller song.", 303)
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(f.filename).stem).strip("._-")[:70] or "song"
    file = f"{name}{ext}"
    rel = _music_release()
    assets = _music_assets(rel)
    if any(a["name"] == f"{cat}__{file}" for a in assets):
        return redirect("/music?msg=A song with this name is already in that category.", 303)
    res = requests.post(f"https://uploads.github.com/repos/{REPO}/releases/{rel['id']}/assets",
                        params={"name": f"{cat}__{file}"}, data=data, timeout=300,
                        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": f.mimetype or "audio/mpeg"})
    if not res.ok:
        return redirect(f"/music?msg={requests.utils.quote(f'GitHub did not take it ({res.status_code}).')}", 303)
    notes = _music_notes(assets)
    notes.setdefault("tracks", {}).setdefault(cat, {})[file] = note or MUSIC_CATS[cat]
    _save_music_notes(rel, _music_assets(rel), notes)
    return redirect("/music?msg=" + requests.utils.quote(f"Added: {file}. The next videos can use it."), 303)


@app.post("/music/delete/<int:aid>")
def music_delete(aid: int):
    if not _same_site():
        return Response("Refused.", 403)
    rel = _music_release()
    assets = _music_assets(rel)
    a = next((a for a in assets if a["id"] == aid), None)
    if not a:
        return redirect("/music?msg=That song is not there any more.", 303)
    _api("DELETE", f"/releases/assets/{aid}")
    if "__" in a["name"]:
        cat, file = a["name"].split("__", 1)
        notes = _music_notes(assets)
        notes.get("tracks", {}).get(cat, {}).pop(file, None)
        _save_music_notes(rel, _music_assets(rel), notes)
    return redirect("/music?msg=" + requests.utils.quote(f"Removed: {a['name'].split('__', 1)[-1]}"), 303)


# ---- photo posts (factory/posts.py): made by the "post" job of the workflow ------------------------------------

POST_TAG = "pending-posts"


def _post_records(limit: int = 12) -> list:
    res = _api("GET", "/contents/posts", params={"ref": "autopilot-data"})
    files = sorted((f for f in (res.json() if res.ok else []) if f.get("name", "").endswith(".json")),
                   key=lambda f: f["name"].replace("custom-", ""), reverse=True)[:limit]
    out = []
    for f in files:
        r = requests.get(f["download_url"], headers={"Authorization": f"Bearer {TOKEN}"}, timeout=20)
        try:
            out.append(r.json())
        except ValueError:
            pass
    return sorted(out, key=lambda r: r.get("posted") or r.get("made") or r.get("at") or 0, reverse=True)


def _waiting_posts() -> list:
    rels = _api("GET", "/releases", params={"per_page": 100})
    rel = next((r for r in (rels.json() if rels.ok else []) if r.get("tag_name") == POST_TAG), None)
    assets = _api("GET", f"/releases/{rel['id']}/assets", params={"per_page": 100}).json() if rel else []
    by = {}
    for a in assets if isinstance(assets, list) else []:
        rid, _, ext = a["name"].rpartition(".")
        by.setdefault(rid, {})[ext] = a
    out = []
    for rid, g in by.items():
        if "jpg" in g and "json" in g:
            meta = _api("GET", f"/releases/assets/{g['json']['id']}", headers={"Accept": "application/octet-stream"})
            try:
                info = meta.json()
            except ValueError:
                info = {}
            out.append({"id": rid, "image": g["jpg"]["id"], "assets": [g["jpg"]["id"], g["json"]["id"]],
                        "topic": info.get("topic", ""), "caption": info.get("caption", ""), "kind": info.get("kind", "")})
    return sorted(out, key=lambda w: w["id"], reverse=True)


def _upcoming_posts(records: list) -> list:
    from datetime import timedelta as _td
    now = time.time()
    status = {str(r.get("id")): r.get("status") for r in records}
    out = []
    for hhmm, kind in parse_post_times(_variable("AUTO_POST_TIMES")):
        hour, minute = (int(x) for x in hhmm.split(":"))
        day = datetime.fromtimestamp(now, IST).replace(hour=hour, minute=minute, second=0, microsecond=0)
        for d in (0, 1):
            at = (day + _td(days=d)).timestamp()
            if now - 600 < at < now + 86400 + 600:
                rid = str(int(at))
                out.append({"id": rid, "at": at, "kind": kind, "status": status.get(rid, "")})
    return sorted(out, key=lambda u: u["at"])[:6]


@app.get("/posts")
def posts_page():
    records, waiting, upcoming, error = [], [], [], ""
    if not TOKEN:
        error = "Add a GITHUB_TOKEN on Render so the dashboard can show the posts."
    else:
        try:
            records = _post_records()
            waiting = _waiting_posts()
            upcoming = _upcoming_posts(records)
        except requests.RequestException as exc:
            error = f"GitHub did not answer: {exc}"
    return _page("posts", POSTS, "Posts", records=records, waiting=waiting, upcoming=upcoming, error=error,
                 msg=request.args.get("msg", ""), kinds=POST_KINDS)


@app.post("/posts/create")
def posts_create():
    if not _same_site():
        return Response("Refused: the request did not come from this dashboard.", 403)
    job = {"topic": " ".join(str(request.form.get("topic") or "").split())[:200],
           "kind": request.form.get("kind") if request.form.get("kind") in POST_KINDS else "fact",
           "publish": "now" if request.form.get("publish") == "now" else "keep"}
    rid = f"custom-{int(time.time())}"
    res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"slot": f"post:custom:{rid}", "mode": "upload", "job": json.dumps(job, ensure_ascii=False)}})
    if res.status_code != 204:
        return redirect(f"/posts?msg={requests.utils.quote(f'GitHub did not start it ({res.status_code}).')}", 303)
    msg = ("Started: the post goes on Facebook and Instagram in about 5 minutes." if job["publish"] == "now"
           else "Started: the post appears below under Waiting in about 5 minutes. Look at it, then press Post.")
    return redirect("/posts?msg=" + requests.utils.quote(msg), 303)


@app.post("/posts/publish/<rid>")
def posts_publish(rid: str):
    if not _same_site() or not re.fullmatch(r"[\w-]{1,40}", rid):
        return Response("Refused.", 403)
    res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"slot": f"post:publish:{rid}", "mode": "upload", "job": ""}})
    msg = "Posting: it is on Facebook and Instagram in about 3 minutes." if res.status_code == 204 else f"GitHub did not start it ({res.status_code})."
    return redirect("/posts?msg=" + requests.utils.quote(msg), 303)


@app.post("/posts/delete/<rid>")
def posts_delete(rid: str):
    if not _same_site():
        return Response("Refused.", 403)
    for w in _waiting_posts():
        if w["id"] == rid:
            for aid in w["assets"]:
                _api("DELETE", f"/releases/assets/{aid}")
    return redirect("/posts?msg=" + requests.utils.quote("Deleted that waiting post."), 303)


@app.get("/posts/image/<int:aid>")
def posts_image(aid: int):
    res = requests.get(f"https://api.github.com/repos/{REPO}/releases/assets/{aid}", timeout=60,
                       headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/octet-stream"})
    if not res.ok:
        return Response("Not found", 404)
    return Response(res.content, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/posts/skip/<rid>")
def posts_skip(rid: str):
    """Skips (or brings back) one coming post time."""
    if not _same_site() or not rid.isdigit():
        return Response("Refused.", 403)
    import base64 as b64
    path = f"/contents/posts/{rid}.json"
    cur = _api("GET", path, params={"ref": "autopilot-data"})
    if cur.ok:
        meta = cur.json()
        rec = json.loads(b64.b64decode(meta["content"]))
        if rec.get("status") == "skipped":
            _api("DELETE", path, json={"message": "Dashboard: post unskipped", "sha": meta["sha"], "branch": "autopilot-data"})
    else:
        at = float(rid)
        rec = {"id": rid, "at": at, "status": "skipped", "slot": datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST")}
        _api("PUT", path, json={"message": "Dashboard: post skipped", "branch": "autopilot-data",
                                "content": b64.b64encode(json.dumps(rec, indent=1).encode()).decode()})
    return redirect("/posts", 303)


# ---- the news mail's "Make this video" links (factory/breaking.py): behind the dashboard login ---------------

NEWS_MAKE = """
<div class="card" style="max-width:620px">
  <p style="color:#e11d2e;font-weight:800;letter-spacing:1px;margin:0">{{ 'BREAKING NEWS' if item.level == 'breaking' else 'NEWS' }} · {{ item.subject }}</p>
  <h1 style="margin:8px 0">{{ item.title }}</h1>
  <p class="mute">{{ item.source }}{% if item.url %} · <a href="{{ item.url }}" rel="noreferrer" target="_blank">story</a>{% endif %}</p>
  {% if msg %}<div class="note">{{ msg }}</div>{% elif item.made %}<p class="ok">This video was already started.</p>
  {% else %}<form method="post"><input type="hidden" name="key" value="{{ key }}">
  {% if item.sensitive %}<p style="color:#b45309;font-weight:700">This story is about someone's personal life or a controversy, so it was not made by itself.</p>{% endif %}
  <button style="background:{{ '#b45309' if item.sensitive else '#e11d2e' }};width:100%;padding:14px;font-size:17px">{{ 'Approve: make this video and put it online' if item.sensitive else 'Make this video and put it online' }}</button></form>
  <p class="mute" style="font-size:13px">A News mode video on the Global channel (Curious Updater): real photos, breaking-news style. Online in about 25 minutes.</p>{% endif %}
</div>
"""


def _news_item(did: str, n: int, key: str):
    """(digest, sha, item) for a news mail's story link, when its key matches, else (None, None, None)."""
    import hmac
    if not re.fullmatch(r"d\d{6,12}", did):
        return None, None, None
    digest, sha = _alert(did)
    if not digest or not hmac.compare_digest(str(digest.get("key", "")), str(key or "")):
        return None, None, None
    items = digest.get("items") or []
    return (digest, sha, items[n]) if 0 <= n < len(items) else (None, None, None)


@app.get("/news/<did>/<int:n>")
def news_make_page(did: str, n: int):
    key = request.args.get("key", "")
    _, _, item = _news_item(did, n, key)
    if not item:
        return Response("This link is not valid (or it is old).", 404)
    return _page("overview", NEWS_MAKE, "Make this video", item=item, key=key, msg="")


@app.post("/news/<did>/<int:n>")
def news_make(did: str, n: int):
    if not _same_site():
        return Response("Refused.", 403)
    key = request.form.get("key", "")
    digest, sha, item = _news_item(did, n, key)
    if not item:
        return Response("This link is not valid (or it is old).", 404)
    if item.get("made"):
        return _page("overview", NEWS_MAKE, "Make this video", item=item, key=key, msg="This video was already started.")
    job = {"topic": item["title"][:300], "kind": "news", "upload_at": 0, "duration": 60, "aspect": "9:16", "lang": "hi",
           "instructions": f"{'BREAKING NEWS. ' if item.get('level') == 'breaking' else ''}The video is about this one story: "
                           f"{item['title']} ({item.get('source', '')})."}
    res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"slot": f"custom:custom-{int(time.time())}", "mode": "upload",
                                               "job": json.dumps(job, ensure_ascii=False)}})
    if res.status_code != 204:
        return _page("overview", NEWS_MAKE, "Make this video", item=item, key=key, msg=f"GitHub did not start it ({res.status_code}). Try again.")
    item["made"] = time.time()
    _save_alert(did, digest, sha, "News video started from the mail")
    return _page("overview", NEWS_MAKE, "Make this video", item=item, key=key,
                 msg="Started: the video is being made and goes online in about 25 minutes on the Global channel.")


# ---- breaking news alerts (factory/breaking.py): the email's link opens this page ------------------------------

def _alert(rid: str):
    import base64 as b64
    res = _api("GET", f"/contents/breaking/{rid}.json", params={"ref": "autopilot-data"})
    if not res.ok:
        return None, None
    meta = res.json()
    return json.loads(b64.b64decode(meta["content"])), meta["sha"]


def _save_alert(rid: str, record: dict, sha: str, message: str) -> None:
    import base64 as b64
    _api("PUT", f"/contents/breaking/{rid}.json", json={"message": message, "branch": "autopilot-data", "sha": sha,
         "content": b64.b64encode(json.dumps(record, ensure_ascii=False, indent=1).encode("utf-8")).decode()})


@app.get("/breaking/<rid>")
def breaking_page(rid: str):
    if not re.fullmatch(r"b\d{6,12}", rid):
        return Response("Not found", 404)
    record, _ = _alert(rid)
    if not record:
        return _page("overview", "<h1>Breaking news</h1><p class='bad'>This alert was not found.</p>", "Breaking news")
    return _page("overview", BREAKING, "Breaking news", a=record, msg=request.args.get("msg", ""))


@app.post("/breaking/<rid>")
def breaking_answer(rid: str):
    if not _same_site() or not re.fullmatch(r"b\d{6,12}", rid):
        return Response("Refused.", 403)
    record, sha = _alert(rid)
    if not record:
        return Response("Not found", 404)
    if record.get("status") != "waiting":
        return redirect(f"/breaking/{rid}?msg=" + requests.utils.quote("This alert was already answered."), 303)
    if request.form.get("answer") == "approve":
        job = {"topic": record["title"][:300], "kind": "news", "upload_at": 0, "duration": 60, "aspect": "9:16", "lang": "hi",
               "instructions": f"BREAKING NEWS. The video is about this one story: {record['title']} ({record.get('source', '')})."}
        res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                   json={"ref": "main", "inputs": {"slot": f"custom:custom-{int(time.time())}", "mode": "upload",
                                                   "job": json.dumps(job, ensure_ascii=False)}})
        if res.status_code != 204:
            return redirect(f"/breaking/{rid}?msg=" + requests.utils.quote(f"GitHub did not start it ({res.status_code}). Try again."), 303)
        record.update(status="approved", answered=time.time())
        msg = "Approved: the video is being made and goes online in about 25 minutes."
    else:
        record.update(status="ignored", answered=time.time())
        msg = "Ignored: no video is made."
    _save_alert(rid, record, sha, f"Breaking news {record['status']}")
    with _lock:
        _cache["at"] = 0
    return redirect("/?msg=" + requests.utils.quote(msg), 303)


# ---- Neeraj's channel: its own YouTube channel, times and subjects (the videos are made with this setup) -------

NEERAJ = """
<h1>{% if session.get('who') == 'neeraj' %}Settings{% else %}Neeraj's channel{% endif %}</h1>
<p class="mute" style="margin:0">Videos made with this setup, uploaded only to Neeraj's YouTube channel.</p>
{% if saved %}<p class="ok">Saved. The new times start within 15 minutes.</p>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
{% set nj = session.get('who') == 'neeraj' %}
{% if not nj %}<div class="card" style="max-width:760px"><h2>YouTube channel</h2>
  {% if connected %}<p class="ok">Connected.</p>{% elif connected is none %}<p class="mute">Could not check the connection (the token may not read secrets).</p>
  {% else %}<p class="bad">Not connected yet. Neeraj signs in once on the PC (tools/connect_channel.py neeraj); until then his times are skipped with an error mail.</p>{% endif %}
</div>{% endif %}
<div class="card" style="max-width:760px" id="askcard"><h2>Your limit: {{ limit }} videos a day</h2>
  <p class="mute" style="margin-top:0">You may use up to {{ limit }} times a day (fewer is fine). For more, ask below:
  when it is approved, your limit goes up by one.</p>
  {% if asked %}<p class="ok">Sent. You will see the new limit here once it is approved.</p>{% endif %}
  {% if myreq %}<p class="mute">Your request for one more video a day{% if myreq.time %} at {{ myreq.time }}{% endif %} is waiting for approval.</p>
  {% elif session.get('who') == 'neeraj' %}<form method="post" action="/neeraj/request" class="row">
    <label>At <input type="time" name="time" required></label>
    <input name="note" maxlength="200" placeholder="Why (optional)" style="flex:1"><button>Ask for this extra time</button></form>{% endif %}
</div>
<form method="post" class="card" style="max-width:760px">
  <h2>Videos a day: {{ times|length }} of {{ limit }}</h2>
  <p class="mute">At each time one video goes online on Neeraj's channel (India time). These times are part of the day's
  videos made by this setup: keep 20 minutes or more from the other times.</p>
  <div id="ntimes">{% for t in times %}{% set f = formats.get(t) %}<div class="row slotrow"><input type="time" name="time" value="{{ t }}" required>
  <select name="shape">{% for k, v in SHAPES.items() %}<option value="{{ k }}" {% if f[0] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <select name="length">{% for sec in LENGTHS %}<option value="{{ sec }}" {% if sec == f[1] %}selected{% endif %}>{{ length_label(sec) }}</option>{% endfor %}</select>
  <select name="lang">{% for k, v in LANGS.items() %}<option value="{{ k }}" {% if f[2] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="this.parentNode.remove()">Remove</button></div>{% endfor %}</div>
  <template id="nrow"><div class="row slotrow"><input type="time" name="time" required>
  <select name="shape">{% for k, v in SHAPES.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
  <select name="length">{% for sec in LENGTHS %}<option value="{{ sec }}" {% if sec == 60 %}selected{% endif %}>{{ length_label(sec) }}</option>{% endfor %}</select>
  <select name="lang">{% for k, v in LANGS.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="this.parentNode.remove()">Remove</button></div></template>
  <button type="button" class="alt" id="naddbtn" onclick="if(document.querySelectorAll('#ntimes .slotrow').length>={{ limit }}){var c=document.getElementById('askcard');c.scrollIntoView({behavior:'smooth'});var t=c.querySelector('input[type=time]');if(t)t.focus();return}var r=document.getElementById('nrow').content.firstElementChild.cloneNode(true);document.getElementById('ntimes').appendChild(r);r.querySelector('input').focus()" style="margin-top:6px">+ Add a time</button>
  {% if not nj %}
  <h2 style="margin-top:18px">What his videos are</h2>
  <label class="opt"><input type="radio" name="kind" value="news" {% if kind != 'content' %}checked{% endif %}><span><b>BGMI News</b><br>
    <span class="mute">The same news videos as the Global channel, on the news subjects in Settings (never the same story twice).</span></span></label>
  <label class="opt"><input type="radio" name="kind" value="content" {% if kind == 'content' %}checked{% endif %}><span><b>Facts &amp; stories</b><br>
    <span class="mute">Facts and stories on his own subjects below.</span></span></label>
  <h2 style="margin-top:18px">Neeraj's subjects <span class="mute" style="font-size:14px">(Facts &amp; stories only)</span></h2>
  <p class="mute">What his videos are about, with commas in between. A topic is never used twice.</p>
  <input name="categories" value="{{ categories }}" maxlength="1300" placeholder="e.g. cricket facts, history mysteries, motivation" style="width:100%">
  {% endif %}
  <p><button>Save</button></p>
</form>
"""


def neeraj_max() -> int:
    """Neeraj's videos a day at most: set by the owner (his rows in Settings, plus each approved request)."""
    saved = _variable("NEERAJ_MAX")
    return _number(saved, 0, 0, 12) if saved not in (None, "") else len(_other_channel(_variable("AUTO_SLOT_FORMATS"), "neeraj"))


def video_requests() -> list:
    """Videos Neeraj asked to make, waiting for the owner's OK: [{id, at, rid, when, job}]."""
    try:
        reqs = json.loads(_variable("NEERAJ_VIDEO_REQUESTS") or "[]")
        return [r for r in reqs if isinstance(r, dict) and r.get("job")] if isinstance(reqs, list) else []
    except ValueError:
        return []


def neeraj_request() -> dict:
    """Neeraj's open request for one more video a day: {"at": time, "note": text} or {}."""
    try:
        req = json.loads(_variable("NEERAJ_REQUEST") or "{}")
        return req if isinstance(req, dict) and req.get("at") else {}
    except ValueError:
        return {}


def _neeraj_state() -> dict:
    text = _variable("AUTO_SLOT_FORMATS") or ""
    formats = _other_channel(text, "neeraj")
    connected = None
    if TOKEN:
        res = _api("GET", "/actions/secrets/YOUTUBE_TOKEN_NEERAJ_B64")
        connected = True if res.ok else (False if res.status_code == 404 else None)
    return {"times": sorted(formats), "formats": formats, "categories": _variable("NEERAJ_CATEGORIES") or "", "connected": connected,
            "kind": "content" if _variable("NEERAJ_KIND") == "content" else "news", "limit": neeraj_max(),
            "myreq": neeraj_request(), "asked": request.args.get("asked")}


@app.get("/neeraj")
def neeraj_page():
    return _page("neeraj", NEERAJ, "Neeraj", **_neeraj_state(), saved=request.args.get("saved"), error="")


@app.post("/neeraj")
def neeraj_save():
    if not _same_site():
        return Response("Refused: the request did not come from this dashboard.", 403)
    f = request.form
    mine = {}
    for t, shape, sec, lang in zip(f.getlist("time"), f.getlist("shape"), f.getlist("length"), f.getlist("lang")):
        for hhmm in parse_times(t):
            mine[hhmm] = (shape if shape in SHAPES else "9:16", _number(sec, 60, 30, 180), "en" if lang == "en" else "hi", "neeraj")
    cats = clean_categories(f.get("categories"))
    kind = "content" if f.get("kind") == "content" else "news"
    if _is_neeraj():  # only the owner sets what his videos are
        cats, kind = _variable("NEERAJ_CATEGORIES") or "", "content" if _variable("NEERAJ_KIND") == "content" else "news"
    text = _variable("AUTO_SLOT_FORMATS") or ""
    others = {t: v for t, v in parse_formats(text).items() if v[3] != "neeraj"}
    other_times = [t for t in parse_times(_variable("AUTO_NEWS_TIMES") or "") if t not in _other_channel(text, "neeraj")]
    clash = sorted(set(mine) & set(other_times))
    error = ""
    if not TOKEN:
        error = "Add a GITHUB_TOKEN on Render so the dashboard can save."
    elif clash:
        error = f"{', '.join(clash)} is already a time of {'the other channels' if _is_neeraj() else 'your own channels'}. Choose another time."
    elif len(mine) > neeraj_max():
        error = (f"At most {neeraj_max()} videos a day. Remove a time, or ask for one more below."
                 if _is_neeraj() else f"Neeraj's limit is {neeraj_max()} a day: change it in Settings (the channel of each time).")
    elif mine and not cats and kind == "content":
        error = "Type at least one subject for Neeraj's Facts & stories videos."
    if error:
        st = {**_neeraj_state(), "times": sorted(mine), "formats": mine, "categories": cats,
              "kind": "content" if f.get("kind") == "content" else "news"}
        return _page("neeraj", NEERAJ, "Neeraj", **st, saved="", error=error), 400
    try:
        _set_variable("AUTO_NEWS_TIMES", ",".join(sorted(set(other_times) | set(mine))))
        _set_variable("AUTO_SLOT_FORMATS", format_text({**others, **mine}))
        _set_variable("NEERAJ_CATEGORIES", cats)
        _set_variable("NEERAJ_KIND", kind)
    except (RuntimeError, requests.RequestException) as exc:
        return _page("neeraj", NEERAJ, "Neeraj", **_neeraj_state(), saved="", error=str(exc)), 400
    with _lock:
        _cache["at"] = 0
    return redirect("/neeraj?saved=1", 303)


@app.post("/neeraj/request")
def neeraj_ask():
    """Neeraj asks the owner for one more video a day; the owner sees it in Settings and answers there."""
    if not _same_site() or not _is_neeraj():
        return Response("Refused.", 403)
    note = " ".join(str(request.form.get("note") or "").split())[:200]
    wanted = (parse_times(str(request.form.get("time") or "")) or [""])[0]
    if not wanted:
        return redirect("/neeraj", 303)
    _set_variable("NEERAJ_REQUEST", json.dumps({"at": time.time(), "note": note, "time": wanted}, ensure_ascii=False))
    try:
        from factory import mailer as _m  # a short mail to the owner, when mail is set up here
        if _m.ready():
            _m.send(f"Neeraj asks for one more video a day at {wanted}", f"Neeraj asks for one more video a day on his channel, at {wanted}.\n"
                    f"Note: {note or '-'}\nAnswer it in the dashboard: Settings (top).")
    except Exception:  # the request is saved either way; the mail is only a nudge
        pass
    return redirect("/neeraj?asked=1", 303)


@app.post("/neeraj/answer")
def neeraj_answer():
    """The owner approves (one of his own planned times becomes Neeraj's, so the day's total stays) or declines."""
    if not _same_site() or _is_neeraj():
        return Response("Refused.", 403)
    if not neeraj_request():
        return redirect("/settings", 303)
    msg = "Declined."
    if request.form.get("answer") == "yes":
        req = neeraj_request()
        formats = parse_formats(_variable("AUTO_SLOT_FORMATS"))
        wanted = req.get("time") or ""
        mine = sorted(t for t, f in formats.items() if f[3] == "main")
        if wanted and formats.get(wanted, ("", 0, "", ""))[3] == "main":
            a, n, g, _c = formats[wanted]  # he asked for one of the owner's own times: that video becomes his
            formats[wanted] = (a, n, g, "neeraj")
            msg = f"Approved: your {wanted} video now goes to Neeraj's channel."
        elif wanted and wanted not in formats:
            formats[wanted] = ("9:16", 60, "hi", "neeraj")
            gone = ""
            if mine:  # the owner gives up his last time of the day, so the day's total stays the same
                gone = mine[-1]
                formats.pop(gone)
            msg = f"Approved: Neeraj gets {wanted}." + (f" Your {gone} video is removed so the day's total stays the same." if gone else "")
        elif mine:  # no time given (older request): the owner's last time moves to him
            t = mine[-1]
            a, n, g, _c = formats[t]
            formats[t] = (a, n, g, "neeraj")
            msg = f"Approved: your {t} video now goes to Neeraj's channel (he can change its time)."
        else:
            msg = "Approved: Neeraj may add one more time."
        _set_variable("AUTO_SLOT_FORMATS", format_text(formats))
        _set_variable("AUTO_NEWS_TIMES", ",".join(sorted(formats)))
        _set_variable("NEERAJ_MAX", str(neeraj_max() + 1))
    _set_variable("NEERAJ_REQUEST", "")
    with _lock:
        _cache["at"] = 0
    return redirect(f"/requests?msg={requests.utils.quote(msg)}", 303)


REQUESTS = """
<h1>🔔 Requests</h1>
<p class="mute" style="margin:0">What Neeraj asked for. Nothing happens until you approve it.</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% if slot %}<div class="card"><h2>One more video a day{% if slot.time %} at {{ slot.time }}{% endif %}</h2>
  <p class="mute" style="margin-top:0">Now {{ nmax }} a day on his channel.{% if slot.note %} His note: “{{ slot.note }}”{% endif %}
  If you approve, he gets that time and your last planned time of the day is removed, so the day's total stays the same.</p>
  <form method="post" action="/neeraj/answer" class="row"><button name="answer" value="yes">Approve</button>
  <button name="answer" value="no" class="alt">Decline</button></form></div>{% endif %}
{% for v in videos %}<div class="card"><h2>Video: {{ v.job.topic }}</h2>
  <p class="mute" style="margin-top:0">{{ 'News' if v.job.kind == 'news' else 'Facts & stories' }} · {{ 'Hindi' if v.job.lang != 'en' else 'English' }}
  · {{ v.job.aspect }} · {{ length_label(v.job.duration) }} · asked {{ when(v.at) }} IST
  {% if v.job.instructions %}<br>His note: “{{ v.job.instructions[:300] }}”{% endif %}</p>
  <form method="post" action="/requests/video/{{ v.id }}" class="row"><button name="answer" value="yes">Approve: make it</button>
  <button name="answer" value="no" class="alt">Decline</button></form></div>{% endfor %}
{% if not slot and not videos %}<div class="card"><p class="mute">No requests.</p></div>{% endif %}
"""


@app.get("/requests")
def requests_page():
    return _page("requests", REQUESTS, "Requests", slot=neeraj_request(), videos=video_requests(), nmax=neeraj_max(),
                 msg=request.args.get("msg", ""))


@app.post("/requests/video/<vid>")
def request_video_answer(vid: str):
    if not _same_site() or _is_neeraj():
        return Response("Refused.", 403)
    reqs = video_requests()
    item = next((r for r in reqs if r.get("id") == vid), None)
    if not item:
        return redirect("/requests?msg=" + requests.utils.quote("That request is gone."), 303)
    msg = "Declined."
    if request.form.get("answer") == "yes":
        job = {**item["job"], "channel": "neeraj", "platforms": ["youtube"]}
        rid = item.get("rid") or f"custom-{int(time.time())}"
        if rid.isdigit() and float(rid) < time.time() + 25 * 60:  # its planned time has passed: make it now instead
            rid, job["upload_at"] = f"custom-{int(time.time())}", 0
        res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                   json={"ref": "main", "inputs": {"slot": f"custom:{rid}", "mode": "upload", "job": json.dumps(job, ensure_ascii=False)}})
        if res.status_code != 204:
            return redirect("/requests?msg=" + requests.utils.quote(f"GitHub did not start it ({res.status_code})."), 303)
        with _lock:
            _started.append({"topic": job.get("topic", ""), "at": time.time()})
            _cache["at"] = 0
        msg = "Approved: the video is being made for Neeraj's channel (about 25 minutes)."
    _set_variable("NEERAJ_VIDEO_REQUESTS", json.dumps([r for r in reqs if r.get("id") != vid], ensure_ascii=False) if len(reqs) > 1 else "")
    return redirect("/requests?msg=" + requests.utils.quote(msg), 303)


@app.get("/waiting")
def waiting_page():
    items = _visible_pending(fresh=request.args.get("fresh") == "1")
    return _page("waiting", WAITING, "Waiting", items=items, waiting_count=len(items), msg=request.args.get("msg", ""))


@app.get("/media/<int:asset>")
def media(asset: int):
    """The video or thumbnail of a waiting video: a short-lived link from GitHub (only for our own copies)."""
    if not any(asset in (i["video"], i["thumb"]) for i in _visible_pending()):
        return Response("Not found.", 404)
    res = _api("GET", f"/releases/assets/{asset}", headers={"Accept": "application/octet-stream"}, allow_redirects=False)
    if res.status_code in (301, 302, 303, 307) and res.headers.get("Location", "").startswith("https://"):
        return redirect(res.headers["Location"], 302)
    return Response("GitHub did not give the file.", 502)


@app.post("/waiting/<rid>/<action>")
def waiting_action(rid: str, action: str):
    if not _same_site():
        return Response("Refused: the request did not come from this dashboard.", 403)
    item = _known(rid)
    if not item:
        return redirect("/waiting?fresh=1&msg=That video is not waiting any more.", 303)
    if action == "upload":
        res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                   json={"ref": "main", "inputs": {"slot": f"rescue:{rid}", "mode": "upload"}})
        msg = ("Upload started: it is online in about 3 minutes." if res.status_code == 204
               else f"GitHub did not start the upload ({res.status_code}).")
    elif action == "delete" and (item.get("record") or {}).get("links"):
        # already scheduled on YouTube / Facebook: a GitHub run takes it off there (it holds the logins)
        res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                   json={"ref": "main", "inputs": {"slot": f"remove:{rid}", "mode": "upload"}})
        for key in ("video", "thumb"):
            if item.get(key) and res.status_code == 204:
                _api("DELETE", f"/releases/assets/{item[key]}")
        msg = ("Deleting it from YouTube and Facebook (about 1 minute). It will not be posted on Instagram."
               if res.status_code == 204 else f"GitHub did not start the delete ({res.status_code}).")
    elif action == "delete":
        ok = _update_record(rid, status="deleted", stage="Deleted from the dashboard, never uploaded")
        for key in ("video", "thumb"):
            if item.get(key):
                _api("DELETE", f"/releases/assets/{item[key]}")
        msg = "Deleted. It will not be uploaded." if ok else "Could not mark it deleted (the token needs Contents: Read and write)."
    elif action == "reschedule":
        try:
            when = datetime.strptime(str(request.form.get("when") or ""), "%Y-%m-%dT%H:%M").replace(tzinfo=IST)
        except ValueError:
            return redirect("/waiting?msg=Choose a date and time.", 303)
        if when.timestamp() < time.time() + 60:
            return redirect("/waiting?msg=Choose a time in the future (or press Upload now).", 303)
        ok = _update_record(rid, upload_at=when.timestamp(), rescheduled=True,
                            stage=f"Rescheduled by you to {when.strftime('%d %b %H:%M')} IST")
        msg = (f"Rescheduled to {when.strftime('%d %b, %H:%M')} IST." if ok
               else "Could not reschedule (the token needs Contents: Read and write).")
    else:
        return Response("Unknown action.", 404)
    with _lock:
        _pending_cache["at"] = 0
    return redirect(f"/waiting?fresh=1&msg={requests.utils.quote(msg)}", 303)


def _free_slots(now: float) -> list:
    """Scheduled times of today and tomorrow that no video has taken yet: [(id, label)]."""
    conf = settings()
    taken = {str(r.get("id")) for r in (data().get("records") or [])}
    out = []
    for day in (0, 1):
        base = datetime.fromtimestamp(now, IST).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=day)
        chans = {t: f[3] for t, f in conf["formats"].items()}
        for t in conf["times"]:
            if (chans.get(t) == "neeraj") != _is_neeraj():
                continue  # Neeraj replaces only his own planned videos, the owner only his
            h, m = (int(x) for x in t.split(":"))
            at = (base + timedelta(hours=h, minutes=m)).timestamp()
            if at > now + 25 * 60 and str(int(at)) not in taken:
                out.append((str(int(at)), ("Today " if day == 0 else "Tomorrow ") + t))
    return out


@app.get("/create")
def create_page():
    return _page("create", CREATE, "Create", slots=_free_slots(time.time()), msg=request.args.get("msg", ""))


@app.post("/create")
def create_video():
    if not _same_site():
        return Response("Refused: the request did not come from this dashboard.", 403)
    topic = " ".join(str(request.form.get("topic") or "").split())[:300]
    if not topic:
        return redirect("/create?msg=Type a topic first.", 303)
    when = request.form.get("when", "now")
    upload_at, rid = 0.0, f"custom-{int(time.time())}"
    if when == "slot":
        rid = str(request.form.get("slot") or "")
        if rid not in {i for i, _ in _free_slots(time.time())}:
            return redirect("/create?msg=That time is not free any more. Choose another.", 303)
        upload_at = float(rid)
    elif when == "at":
        try:
            upload_at = datetime.strptime(str(request.form.get("at") or ""), "%Y-%m-%dT%H:%M").replace(tzinfo=IST).timestamp()
        except ValueError:
            return redirect("/create?msg=Choose a date and time.", 303)
        if upload_at < time.time() + 60:
            return redirect("/create?msg=Choose a time in the future, or Upload now.", 303)
    elif when == "keep":
        upload_at = -1
    job = {"topic": topic, "kind": "news" if request.form.get("kind") == "news" else "content",
           "instructions": str(request.form.get("instructions") or "")[:3000], "upload_at": upload_at,
           "duration": _number(request.form.get("length"), 60, 30, 180),
           "aspect": request.form.get("shape") if request.form.get("shape") in SHAPES else "9:16",
           "lang": "en" if request.form.get("lang") == "en" else "hi",
           "visual": "video" if VIDEO_ON and request.form.get("visual") == "video" else "photo",
           "video_model": request.form.get("video_model") if request.form.get("video_model") in VIDEO_MODELS else "ltx",
           "video_gpu": "kaggle" if request.form.get("video_gpu") == "kaggle" else "modal"}
    if request.form.get("where") == "private":
        job.update(privacy="private", platforms=["youtube"])
    if _is_neeraj():  # everything Neeraj makes goes only to his own YouTube channel, after the owner's OK
        job.update(channel="neeraj", platforms=["youtube"])
        reqs = video_requests()
        if len(reqs) >= 10:
            return redirect("/create?msg=" + requests.utils.quote("You already have 10 videos waiting for approval."), 303)
        reqs.append({"id": f"v{int(time.time())}", "at": time.time(), "rid": rid, "when": when, "job": job})
        _set_variable("NEERAJ_VIDEO_REQUESTS", json.dumps(reqs, ensure_ascii=False))
        try:
            from factory import mailer as _m
            if _m.ready():
                _m.send(f"Neeraj asks to make a video: {topic[:60]}", f"Neeraj asks to make a video on his channel.\n"
                        f"Topic: {topic}\nApprove or decline it in the dashboard (the bell at the top).")
        except Exception:  # the request is saved either way
            pass
        return redirect("/mine?msg=" + requests.utils.quote("Sent for approval. It is made as soon as it is approved."), 303)
    res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"slot": f"custom:{rid}", "mode": "upload", "job": json.dumps(job, ensure_ascii=False)}})
    if res.status_code != 204:
        return redirect(f"/create?msg={requests.utils.quote(f'GitHub did not start it ({res.status_code}).')}", 303)
    with _lock:
        _started.append({"topic": topic, "at": time.time()})
        _cache["at"] = 0
    msg = {"slot": "Started: it replaces that scheduled video and goes online at its time.",
           "at": "Started: it goes online at the time you chose.", "keep": "Started: it appears in the Waiting tab in about 25 minutes.",
           }.get(when, "Started: it goes online in about 25 minutes.")
    return redirect(f"/{'mine' if _is_neeraj() else ''}?msg={requests.utils.quote(msg)}", 303)


# ---- Neeraj's own page: his channel's videos, their times and status ----------------------------------------------

MINE = """
<h1>{{ 'Today' if today else 'Your videos' }}</h1>
<p class="mute" style="margin:0">{{ "Today's news videos on your channel: planned, being made, online, and any problem (India time)." if today
  else "All your channel's videos of the last 14 days (India time)." }}</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% if today and asked %}<div class="card"><h2>Waiting for approval</h2>
  {% for v in asked %}<div style="padding:4px 0">{{ v.job.topic }} <span class="mute" style="font-size:13px">· asked {{ when(v.at) }}</span></div>{% endfor %}</div>{% endif %}
{% if today %}<div class="card"><h2>Planned today</h2>
  {% if planned %}{% for t in planned %}<span class="chip" style="display:inline-block;margin:2px 6px 2px 0;padding:4px 10px;border:1px solid var(--line);border-radius:14px">{{ t }}</span>{% endfor %}
  {% else %}<p class="mute">No planned times. Add them under Settings.</p>{% endif %}</div>{% endif %}
<div class="card"><h2>{{ "Today's videos" if today else 'Videos' }}</h2>
{% if rows %}<table style="width:100%;border-collapse:collapse">
<tr style="text-align:left;color:var(--mute)"><th style="padding:6px">When</th><th style="padding:6px">Video</th><th style="padding:6px">Status</th></tr>
{% for r in rows %}<tr style="border-top:1px solid var(--line)"><td style="padding:8px;white-space:nowrap">{{ r.when }}</td>
<td style="padding:8px"><b>{{ r.title }}</b>{% if r.link %}<br><a href="{{ r.link }}" target="_blank" rel="noopener">{{ r.link }}</a>{% endif %}
{% if r.stage %}<br><span class="mute" style="font-size:13px">{{ r.stage }}</span>{% endif %}
{% if r.error %}<br><span class="bad" style="font-size:13px">{{ r.error }}</span>{% endif %}</td>
<td style="padding:8px;font-weight:700;color:{{ r.color }}">{{ r.state }}</td></tr>{% endfor %}</table>
{% else %}<p class="mute">No videos yet.</p>{% endif %}</div>
"""


@app.get("/mine")
@app.get("/mine/videos")
def mine_page():
    d = data()
    now = time.time()
    today = request.path == "/mine"
    start = datetime.fromtimestamp(now, IST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = []
    for r in d.get("records") or []:
        if not _mine(r) or r.get("test") or r.get("slot_at", 0) < (start if today else now - 14 * 86400):
            continue
        if today and r.get("slot_at", 0) >= start + 86400:
            continue
        link = (r.get("links") or {}).get("youtube", "")
        status = str(r.get("status") or "")
        state, color = (("Online", "#0a7d2c") if link and status == "uploaded" else ("Scheduled", "#2563eb") if link
                        else ("Failed", "#c00") if status == "failed" else ("Being made", "#b45309") if status in ("making", "claimed", "uploading")
                        else (status.capitalize() or "?", "var(--mute)"))
        rows.append({"when": datetime.fromtimestamp(r.get("upload_at") or r.get("slot_at", 0), IST).strftime("%d %b, %I:%M %p"),
                     "title": r.get("title") or r.get("story") or "(topic not picked yet)", "link": link, "state": state,
                     "color": color, "stage": "" if state == "Online" else r.get("stage", ""),
                     "error": str(r.get("error") or "")[:300]})
    planned = sorted(t for t, f in settings()["formats"].items() if f[3] == "neeraj")
    return _page("mine" if today else "myvideos", MINE, "Today" if today else "Your videos", d=d, rows=rows, planned=planned,
                 today=today, asked=video_requests() if today else [], msg=request.args.get("msg", ""))


@app.post("/skip/<rid>")
def skip_slot(rid: str):
    """Skips (or brings back) one scheduled time: its auto video is not made."""
    if not _same_site() or not rid.isdigit():
        return Response("Refused.", 403)
    import base64 as b64
    path = f"/contents/runs/{rid}.json"
    cur = _api("GET", path, params={"ref": "autopilot-data"})
    if cur.ok:  # bring it back, only if it is still just skipped
        meta = cur.json()
        rec = json.loads(b64.b64decode(meta["content"]))
        if rec.get("status") == "skipped":
            _api("DELETE", path, json={"message": "Dashboard: unskip", "sha": meta["sha"], "branch": "autopilot-data"})
    else:
        at = float(rid)
        rec = {"id": rid, "slot_at": at, "slot": datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST"),
               "status": "skipped", "stage": "Skipped by you on the dashboard", "started": time.time()}
        _api("PUT", path, json={"message": "Dashboard: skip", "branch": "autopilot-data",
                                "content": b64.b64encode(json.dumps(rec, indent=1).encode()).decode()})
    with _lock:
        _cache["at"] = 0
    return redirect("/", 303)


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Log in · News videos</title>%%PWA%%
<script>(function(){var t=localStorage.getItem('theme')||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');document.documentElement.dataset.theme=t})()</script>
<style>
:root,[data-theme=dark]{--bg:#0f1117;--card:#181b24;--line:#2a2f3d;--text:#e6e8ee;--mute:#9aa1b2;--soft:#0b0d12;--red:#e5484d;--accent:#7aa2ff;--on-accent:#0b0d12}
[data-theme=light]{--bg:#f4f6fa;--card:#ffffff;--line:#e2e6ee;--text:#151a26;--mute:#5d6678;--soft:#f6f8fb;--red:#cc2f35;--accent:#2f5fe0;--on-accent:#fff}
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);
 font:15px/1.5 system-ui,'Nirmala UI',sans-serif;padding:20px}
.box{width:100%;max-width:380px;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:28px 26px;box-shadow:0 10px 40px rgba(0,0,0,.18)}
.logo{width:44px;height:44px;border-radius:12px;background:var(--accent);color:var(--on-accent);display:grid;place-items:center;font-size:20px;font-weight:800}
h1{font-size:20px;margin:16px 0 4px}.mute{color:var(--mute);font-size:14px;margin:0 0 18px}
label{display:block;font-size:13px;color:var(--mute);margin-bottom:6px}
.pw{display:flex;border:1px solid var(--line);border-radius:10px;background:var(--soft);overflow:hidden}
.pw input{flex:1;border:0;background:transparent;color:var(--text);padding:11px 12px;font:inherit;outline:none}
.pw button{border:0;background:transparent;color:var(--mute);padding:0 12px;cursor:pointer;font:13px system-ui}
.pw:focus-within{border-color:var(--accent)}.remember{display:flex;gap:8px;align-items:center;font-size:14px;margin:14px 0 18px;color:var(--text)}
.go{width:100%;background:var(--accent);color:var(--on-accent);border:0;border-radius:10px;padding:11px;font:600 15px system-ui;cursor:pointer}
.err{border:1px solid var(--red);color:var(--red);border-radius:10px;padding:9px 12px;font-size:14px;margin-bottom:14px}
.theme{position:fixed;top:14px;right:14px;background:transparent;border:1px solid var(--line);color:var(--text);border-radius:999px;padding:5px 11px;cursor:pointer;font:13px system-ui}
#load{position:fixed;inset:0;z-index:50;display:flex;align-items:center;justify-content:center;background:rgba(12,8,30,.45);
 -webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);opacity:0;visibility:hidden;transition:opacity .18s ease,visibility .18s}
#load.on{opacity:1;visibility:visible}
#load .box{background:var(--card,#171a23);color:var(--text,#eee);border:1px solid var(--line,#333);border-radius:22px;padding:26px 34px;
 display:flex;flex-direction:column;gap:14px;align-items:center;font:700 16px system-ui;box-shadow:0 18px 50px rgba(30,10,80,.35);transform:scale(.94);transition:transform .18s ease}
#load.on .box{transform:scale(1)}
.spin{width:46px;height:46px;border-radius:50%;background:conic-gradient(from 0deg,transparent 0 25%,#6d4aff 55%,#e8457f);
 -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 6px),#000 calc(100% - 5px));mask:radial-gradient(farthest-side,transparent calc(100% - 6px),#000 calc(100% - 5px));animation:sp .9s linear infinite}
#bar{position:fixed;top:0;left:0;height:3px;width:0;z-index:51;background:linear-gradient(90deg,#6d4aff,#e8457f);transition:width 8s cubic-bezier(.1,.7,.3,1)}#bar.on{width:85%}
button.busy{opacity:.8;pointer-events:none}button.busy::after{content:"";display:inline-block;width:13px;height:13px;margin-left:8px;vertical-align:-2px;border-radius:50%;border:2px solid currentColor;border-top-color:transparent;animation:sp .8s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}
</style></head><body>
<a class="theme" href="/ui/{{ 'en' if session.get('ui') == 'hi' else 'hi' }}" style="text-decoration:none" aria-label="Language">{{ 'English' if session.get('ui') == 'hi' else 'हिंदी' }}</a>
<button class="theme" type="button" onclick="var t=document.documentElement.dataset.theme==='light'?'dark':'light';document.documentElement.dataset.theme=t;localStorage.setItem('theme',t)"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg> Theme</button>
<form class="box" method="post">
 <div class="logo"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 3 20 12 6 21 6 3"/></svg></div>
 <img src="/static/logo.png" alt="" width="64" height="64" style="border-radius:16px;display:block;margin:0 auto 10px">
 <h1>Auto news videos</h1><p class="mute">Admin dashboard. Enter the dashboard password to continue.</p>
 {% if error %}<div class="err" role="alert">{{ error }}</div>{% endif %}
 <label for="pw">Password</label>
 <div class="pw"><input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="button" onclick="var i=document.getElementById('pw');i.type=i.type==='password'?'text':'password';this.textContent=i.type==='password'?'Show':'Hide'">Show</button></div>
 <label class="remember"><input type="checkbox" name="remember" checked> Keep me logged in for 14 days</label>
 <button class="go">Log in</button>
</form><div id="bar"></div><div id="load" role="status" aria-live="polite"><div class="box"><span class="spin"></span><span id="loadtext">Loading…</span></div></div>
<script>(function(){var bar=document.getElementById('bar'),box=document.getElementById('load'),txt=document.getElementById('loadtext'),t;
function show(msg){txt.textContent=msg||'Loading…';bar.classList.add('on');clearTimeout(t);t=setTimeout(function(){box.classList.add('on')},60)}
function hide(){clearTimeout(t);bar.classList.remove('on');box.classList.remove('on');document.querySelectorAll('button.busy').forEach(function(b){b.classList.remove('busy')})}
addEventListener('pageshow',hide);
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[href]');if(!a||e.defaultPrevented||e.ctrlKey||e.metaKey||e.shiftKey)return;
 var u=new URL(a.href,location.href);if(a.target==='_blank'||u.origin!==location.origin||u.pathname.indexOf('/media/')===0||(u.hash&&u.pathname===location.pathname))return;show()});
document.addEventListener('submit',function(e){if(e.defaultPrevented)return;var b=e.submitter||e.target.querySelector('button:not([type=button])');
 if(b)b.classList.add('busy');var m=(b&&b.textContent||'').toLowerCase();
 show(/post|upload/.test(m)?'Posting…':/delete/.test(m)?'Deleting…':/save/.test(m)?'Saving…':/make|create/.test(m)?'Starting…':/log in/.test(m)?'Logging in…':'Please wait…')});
})()</script>
</body></html>"""


SETTINGS_BODY = """
<h1>Settings</h1>
{% if saved %}<p class="ok"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></svg> Saved. The new settings start within 15 minutes.</p>{% endif %}
{% if cleaned == '1' %}<p class="ok"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/></svg> Cleaning started. Old data is gone in about 2 minutes.</p>
{% elif cleaned %}<p class="bad">The clean-up could not be started ({{ cleaned }}). The GITHUB_TOKEN needs "Actions: Read and write".</p>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
{% if nmsg %}<p class="ok">{{ nmsg }}</p>{% endif %}
{% if nreq %}<div class="card" style="border-color:#b45309"><h2>Neeraj asks for one more video a day</h2>
  <p class="mute" style="margin-top:0">Now {{ nmax }} a day on his channel.{% if nreq.time %} He asks for <b>{{ nreq.time }}</b>.{% endif %}
  {% if nreq.note %} His note: “{{ nreq.note }}”{% endif %}
  If you approve, he gets that time and your last planned time of the day is removed, so the day's total stays the same.</p>
  <form method="post" action="/neeraj/answer" class="row"><button name="answer" value="yes">Approve</button>
  <button name="answer" value="no" class="alt">Decline</button></form></div>{% endif %}
{% if not s.read_ok %}<p class="bad">The saved schedule could not be read from GitHub; showing the default.
{% if s.why %}<br>Reason: {{ s.why }}{% endif %}</p>{% endif %}
<div class="card" id="appcard"><h2><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/></svg> Use it like an app</h2>
  <p class="mute" style="margin:0">Android (Chrome): tap <b>Install app</b> at the top, or menu ⋮ → <b>Add to Home screen</b>.<br>
  iPhone (Safari): tap Share <b><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/></svg></b> → <b>Add to Home Screen</b>.</p></div>
<script>if(matchMedia('(display-mode: standalone)').matches)document.getElementById('appcard').hidden=true</script>
<form method="post" class="card">
{% macro timeset(p, m) %}
  <div class="modeset">
  <h2 style="margin-top:18px"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Videos a day: <span class="count">{{ m.times | length }}</span></h2>
  <p class="mute">At each time one video goes online on the channel chosen in its row (India time).
  <b>Curious With Why</b>: Facts &amp; stories on YouTube, Facebook and Instagram. <b>Neeraj</b>: BGMI News on his YouTube
  channel (movies south), never a story another channel already used. <b>Curious Updater</b>: a BGMI News video at that time; its other
  news videos come by themselves as the news comes in (set below). Keep 20 minutes or more between two times.
  Your channels share about 6 YouTube uploads a day; Neeraj's channel has its own 6.</p>
  <p class="mute chancount" style="margin-top:0"></p>
  <div class="times">{% for t in m.times %}{% set f = (m.formats or {}).get(t) or ('9:16', s.length, 'hi', 'main') %}<div class="row slotrow"><input type="time" name="{{ p }}time" value="{{ t }}" required>
  <select name="{{ p }}shape" aria-label="Shape">{% for k, v in SHAPES.items() %}<option value="{{ k }}" {% if f[0] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <select name="{{ p }}length" aria-label="Length">{% for sec in LENGTHS %}<option value="{{ sec }}" {% if sec == f[1] %}selected{% endif %}>{{ length_label(sec) }}</option>{% endfor %}{% if f[1] not in LENGTHS %}<option value="{{ f[1] }}" selected>{{ length_label(f[1]) }}</option>{% endif %}</select>
  <select name="{{ p }}lang" aria-label="Language">{% for k, v in LANGS.items() %}<option value="{{ k }}" {% if f[2] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <select name="{{ p }}chan" aria-label="Channel" onchange="count(this.closest('.modeset'))">{% for k, v in CHANNELS.items() %}<option value="{{ k }}" {% if f[3] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="drop(this)" aria-label="Remove {{ t }}">Remove</button></div>{% endfor %}</div>
  <template class="slotrow">{% set t = '' %}{% set f = ('9:16', s.length, 'hi', 'main') %}<div class="row slotrow"><input type="time" name="{{ p }}time" value="{{ t }}" required>
  <select name="{{ p }}shape" aria-label="Shape">{% for k, v in SHAPES.items() %}<option value="{{ k }}" {% if f[0] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <select name="{{ p }}length" aria-label="Length">{% for sec in LENGTHS %}<option value="{{ sec }}" {% if sec == f[1] %}selected{% endif %}>{{ length_label(sec) }}</option>{% endfor %}{% if f[1] not in LENGTHS %}<option value="{{ f[1] }}" selected>{{ length_label(f[1]) }}</option>{% endif %}</select>
  <select name="{{ p }}lang" aria-label="Language">{% for k, v in LANGS.items() %}<option value="{{ k }}" {% if f[2] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <select name="{{ p }}chan" aria-label="Channel" onchange="count(this.closest('.modeset'))">{% for k, v in CHANNELS.items() %}<option value="{{ k }}" {% if f[3] == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="drop(this)" aria-label="Remove {{ t }}">Remove</button></div></template>
  <button type="button" class="alt" onclick="add(this)" style="margin-top:6px">+ Add a time</button>
  <h2 style="margin-top:18px"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg> Photo posts a day: {{ (m.posts or []) | length }}</h2>
  <p class="mute" style="margin-top:0">At each time one photo post (a real photo with a few Hindi lines and your logo) goes on
  Facebook and Instagram. <b>Unknown fact</b>: a surprising fact few people know. <b>Latest &amp; upcoming</b>: what is new
  or coming soon. Posts go on the main channel's Facebook and Instagram. Remove every time to stop the posts.</p>
  <div class="posttimes">{% for t, kind in (m.posts or []) %}<div class="row slotrow"><input type="time" name="{{ p }}post_time" value="{{ t }}" required>
  <select name="{{ p }}post_kind" aria-label="Kind of post">{% for k, v in POST_KINDS.items() %}<option value="{{ k }}" {% if kind == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="this.parentNode.remove()" aria-label="Remove post at {{ t }}">Remove</button></div>{% endfor %}</div>
  <template class="postrow">{% set t = '' %}{% set kind = 'latest' if m.name == 'news' else 'fact' %}<div class="row slotrow"><input type="time" name="{{ p }}post_time" value="{{ t }}" required>
  <select name="{{ p }}post_kind" aria-label="Kind of post">{% for k, v in POST_KINDS.items() %}<option value="{{ k }}" {% if kind == k %}selected{% endif %}>{{ v }}</option>{% endfor %}</select>
  <button type="button" class="alt" onclick="this.parentNode.remove()" aria-label="Remove post at {{ t }}">Remove</button></div></template>
  <button type="button" class="alt" onclick="addPost(this)" style="margin-top:6px">+ Add a post time</button>
  </div>
{% endmacro %}
  {{ timeset('', s.sets.all) }}
  {% if VIDEO_ON %}
  <h2 style="margin-top:18px"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/><rect x="2" y="6" width="14" height="12" rx="2"/></svg> How the videos are made</h2>
  <label class="opt"><input type="radio" name="make" value="photo" {% if s.make != 'video' %}checked{% endif %}>
    <span><b>Photo mode</b><br><span class="mute">AI pictures with smooth motion. Fast, all your times every day.</span></span></label>
  <label class="opt"><input type="radio" name="make" value="video" {% if s.make == 'video' %}checked{% endif %}>
    <span><b>Video mode</b><br><span class="mute">Real AI video clips for every line (1:00 to 1:10 long), made on a cloud GPU.
    Only a few a day: the first times of the day are used, the others are skipped.</span></span></label>
  <div style="margin:8px 0 0 28px;display:grid;gap:8px">
    <label>Made on <select name="gpu">{% for k, v in VIDEO_GPUS.items() %}<option value="{{ k }}" {% if s.gpu == k %}selected{% endif %}>{{ v[0] }}: {{ v[1] }}</option>{% endfor %}</select></label>
    <label>Video model <select name="model">{% for k, v in VIDEO_MODELS.items() %}<option value="{{ k }}" {% if s.model == k %}selected{% endif %}>{{ v[0] }}: {{ v[1] }}</option>{% endfor %}</select></label>
    <label>Videos a day in video mode <select name="per_day">{% for n in [1, 2, 3] %}<option value="{{ n }}" {% if s.per_day == n %}selected{% endif %}>{{ n }}</option>{% endfor %}</select></label>
  </div>
  {% endif %}
  <h2 style="margin-top:18px"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg> What the videos are about</h2>
  <div id="newsopts" class="sub">
    <b>Global channel (Curious Updater): BGMI News</b>
    <b style="margin-top:6px">Which news</b>
    <label class="opt"><input type="radio" name="mode" value="random" {% if s.mode != 'categories' %}checked{% endif %} onchange="mode()">
      <span><b>Any top news</b><br><span class="mute">The biggest news in India right now, on any subject.</span></span></label>
    <label class="opt"><input type="radio" name="mode" value="categories" {% if s.mode == 'categories' %}checked{% endif %} onchange="mode()">
      <span><b>News on my subjects</b><br><span class="mute">Each video picks the hottest news from your subjects below.
      Videos take turns between subjects. Write them with commas in between.</span></span></label>
    <div id="cats" style="margin:8px 0 0 28px">
      <input name="categories" id="catbox" value="{{ s.categories }}" maxlength="1300" placeholder="cricket, technology, space, human behavior" style="width:100%">
      <div style="margin-top:8px">{% for c in ['cricket', 'IPL', 'esports', 'BGMI', 'football', 'Free Fire', 'Valorant', 'chess', 'technology', 'Bollywood', 'science', 'world news'] %}
        <button type="button" class="alt chip" onclick="addCat('{{ c }}')">+ {{ c }}</button>{% endfor %}</div>
    </div>
    <label style="margin-top:10px;display:block"><b>News videos a day (at most)</b>
      <select name="news_per_day">{% for n in range(0, 9) %}<option value="{{ n }}" {% if n == s.news_per_day %}selected{% endif %}>{{ n if n else 'Off' }}</option>{% endfor %}</select></label>
    <span class="mute" style="font-size:13px">No fixed times: every 30 minutes the news on your subjects is checked and a video is
    made as soon as there is a good story, on the Global channel (Curious Updater) and its Facebook Page. Breaking news
    goes at once; other stories are spread over the day (none at night). You get an email for each video.</span>
    <div style="margin-top:12px"><b>News from</b>
     <div style="display:grid;gap:6px;margin-top:6px">{% for k, v in NEWS_WHEN.items() %}<label class="opt" style="margin:0">
      <input type="radio" name="when" value="{{ k }}" {% if s.when == k %}checked{% endif %}><span><b>{{ v[0] }}</b><br><span class="mute">{{ v[1] }}</span></span></label>{% endfor %}</div></div>
  </div>
  <div id="contentopts" class="sub">
    <b>Main channel: Facts &amp; stories</b> <span class="mute">(the times above)</span>
    <b style="margin-top:6px">Your subjects</b> <span class="mute">A topic is never used twice.</span>
    <input name="content" id="contentbox" value="{{ s.content }}" maxlength="1300" placeholder="mythology, amazing facts, science, technology, AI" style="width:100%;margin-top:6px">
  </div>
  <details style="margin-top:18px"><summary><b>More settings</b> <span class="mute">(you can leave these as they are)</span></summary>
  <h2 style="margin-top:14px">How early to make each video</h2>
  <p class="mute">The video is made this long before its time and goes online exactly on time. 2 hours is good.</p>
  <select name="lead">{% for h in range(1, 6) %}<option value="{{ h }}" {% if h == s.lead %}selected{% endif %}>{{ h }} hour{{ 's' if h > 1 }} before</option>{% endfor %}</select>
  <h2 style="margin-top:18px">Delete old records after</h2>
  <p class="mute">Old records are cleaned every night. Your videos on YouTube, Facebook and Instagram are never deleted.</p>
  <select name="keep">{% for d in range(1, 8) %}<option value="{{ d }}" {% if d == s.keep %}selected{% endif %}>{{ d }} day{{ 's' if d > 1 }}</option>{% endfor %}</select></details>
  <p style="margin-top:16px"><button style="min-width:160px" {% if not s.editable %}disabled title="Needs GITHUB_TOKEN"{% endif %}><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/></svg> Save</button></p>
  {% if not s.editable %}<p class="mute">To save from here, add <b>GITHUB_TOKEN</b> in Render → this service → Environment: a GitHub
  fine-grained token for {{ repo }} with the repository permission <b>Variables: Read and write</b>.</p>{% endif %}
</form>
<details class="card"><summary><b>Clean up now</b> <span class="mute">(not needed, it happens by itself)</span></summary>
<form method="post" action="/cleanup" onsubmit="return confirm('Delete run records, GitHub logs and test videos older than {{ s.keep }} day(s) now? Uploaded videos stay.')">
  <p class="mute">Deletes records older than {{ s.keep }} day{{ 's' if s.keep > 1 }} right now. Uploaded videos stay.</p>
  <button class="alt" {% if not s.editable %}disabled{% endif %}>Clean up now</button>
</form></details>
<script>
function useCats(){document.querySelector('input[name=mode][value=categories]').checked=true;mode()}
function mode(){document.getElementById('cats').style.opacity=document.querySelector('input[name=mode][value=categories]').checked?1:.6}
function addCat(c){const b=document.getElementById('catbox');useCats();
 const have=b.value.split(',').map(x=>x.trim().toLowerCase()).filter(Boolean);
 if(!have.includes(c.toLowerCase()))b.value=(b.value.trim()?b.value.trim().replace(/,$/,'')+', ':'')+c;b.focus()}
document.addEventListener('DOMContentLoaded',()=>{mode();document.getElementById('catbox').addEventListener('input',useCats)});
const CHAN_NAMES={{ CHANNELS | tojson }};
function count(set){set.querySelector('.count').textContent=set.querySelectorAll('.times input').length;
 const n={};set.querySelectorAll('.times select[name$="chan"]').forEach(x=>{n[x.value]=(n[x.value]||0)+1});
 const out=Object.keys(CHAN_NAMES).filter(k=>n[k]).map(k=>CHAN_NAMES[k]+': '+n[k]);
 const box=set.querySelector('.chancount');if(box)box.textContent=out.length?'Per channel: '+out.join(' · '):''}
document.addEventListener('DOMContentLoaded',()=>document.querySelectorAll('.modeset').forEach(count));
function drop(b){const set=b.closest('.modeset');b.parentNode.remove();count(set)}
function add(b){const set=b.closest('.modeset');if(set.querySelectorAll('.times input').length>={{ max_times }})return;
 const r=set.querySelector('template.slotrow').content.firstElementChild.cloneNode(true);
 set.querySelector('.times').appendChild(r);count(set);r.querySelector('input').focus()}
function addPost(b){const set=b.closest('.modeset');const r=set.querySelector('template.postrow').content.firstElementChild.cloneNode(true);
 set.querySelector('.posttimes').appendChild(r);r.querySelector('input').focus()}
</script>
"""


LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{% if refresh %}<meta http-equiv="refresh" content="{{ 30 if (d.making or d.started) else 120 }}">{% endif %}<title>{{ title }} · News videos</title>%%PWA%%
<script>(function(){var t=localStorage.getItem('theme')||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');document.documentElement.dataset.theme=t})()</script>
<style>
:root,[data-theme=dark]{--bg:#0e1016;--card:#171a23;--line:#272c3a;--text:#eceef4;--mute:#9aa1b2;--soft:#0b0d12;--nav:#13161e;
 --green:#34d399;--yellow:#fbbf24;--red:#f87171;--grey:#6b7280;--accent:#8b7bff;--accent2:#ff6fa8;--on-accent:#ffffff}
[data-theme=light]{--bg:#f5f3ff;--card:#ffffff;--line:#e6e2f3;--text:#1b1730;--mute:#625d78;--soft:#f8f7fd;--nav:#ffffff;
 --green:#059669;--yellow:#b45309;--red:#dc2626;--grey:#7b8494;--accent:#6d4aff;--accent2:#e8457f;--on-accent:#ffffff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,'Nirmala UI',sans-serif}
nav{position:sticky;top:0;z-index:5;background:var(--nav);border-bottom:1px solid var(--line)}
.navin{max-width:1180px;margin:auto;padding:0 16px;display:flex;align-items:center;gap:4px;overflow-x:auto}
.brand{font-weight:800;margin-right:14px;white-space:nowrap;padding:14px 0;background:linear-gradient(135deg,var(--accent),var(--accent2));-webkit-background-clip:text;background-clip:text;color:transparent}.brand .dot{-webkit-text-fill-color:initial}.brand .dot{margin-right:6px}
nav a.tab{color:var(--mute);text-decoration:none;padding:15px 12px;border-bottom:2px solid transparent;white-space:nowrap}
nav a.tab:hover{color:var(--text)}nav a.tab.on{color:var(--text);border-bottom-color:var(--accent);font-weight:600}
.badge{background:var(--accent);color:var(--on-accent);border-radius:999px;font-size:11px;padding:1px 7px;margin-left:4px}
.badge.red{background:var(--red);color:#fff}.spacer{flex:1}
.theme{background:transparent;border:1px solid var(--line);color:var(--text);border-radius:999px;padding:5px 11px;cursor:pointer;font:13px system-ui;white-space:nowrap}
main{max-width:1180px;margin:auto;padding:18px 16px}h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0 0 10px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-top:14px;box-shadow:0 1px 3px rgba(20,10,60,.06)}
.ico{display:none}.bnav{display:none}.mlinks{display:none}
.mute{color:var(--mute)}.dot{display:inline-block;width:11px;height:11px;border-radius:50%;vertical-align:-1px}
.green{background:var(--green)}.yellow{background:var(--yellow)}.red{background:var(--red)}.grey{background:var(--grey)}
.big{font-size:26px;font-weight:700}table{width:100%;border-collapse:collapse}
td,th{padding:8px 6px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{color:var(--mute);font-weight:500}
a{color:var(--accent)}.pill{padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line);white-space:nowrap}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid;white-space:nowrap}
.t-green{color:var(--green);border-color:var(--green)}.t-blue{color:var(--accent);border-color:var(--accent)}
.t-yellow{color:var(--yellow);border-color:var(--yellow)}.t-red{color:var(--red);border-color:var(--red)}.t-grey{color:var(--mute);border-color:var(--line)}
.s-success{color:var(--green)}.s-failed,.s-failure{color:var(--red)}.s-in_progress,.s-queued{color:var(--yellow)}
.bar{display:flex;height:18px;border-radius:6px;overflow:hidden;background:var(--soft)}.bar span{display:block;height:100%}
pre{white-space:pre-wrap;word-break:break-word;background:var(--soft);border:1px solid var(--line);padding:8px;border-radius:8px;max-height:280px;overflow:auto;font-size:12px}
details summary{cursor:pointer}.kv td:first-child{color:var(--mute);width:48%}
input,select{background:var(--soft);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit}
button,.btn{background:linear-gradient(135deg,var(--accent),var(--accent2));color:var(--on-accent);border:0;border-radius:8px;padding:8px 14px;font:600 13px system-ui;cursor:pointer;text-decoration:none;display:inline-block}
button.alt,.btn.alt{background:transparent;color:var(--text);border:1px solid var(--line);font-weight:500}button.danger{background:transparent;color:var(--red);border:1px solid var(--red)}
button:disabled{opacity:.45;cursor:default}input[type=time]{width:140px}
.opt{display:flex;gap:10px;align-items:flex-start;margin:10px 0;cursor:pointer}.opt input{margin-top:5px}
.chip{padding:4px 10px;font-size:13px;margin:0 4px 6px 0;border-radius:999px}.row{display:flex;gap:8px;align-items:center;margin:6px 0}.sub{margin:6px 0 4px 28px;padding:10px 12px;border-left:3px solid var(--line);display:grid;gap:4px}.sub[hidden]{display:none}.modeset[hidden]{display:none}.row.slotrow{flex-wrap:wrap}.ok{color:var(--green)}.bad{color:var(--red)}.note{padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--soft);margin-top:12px}
@media (max-width:720px){
 body{font-size:15px;padding-bottom:76px}main{padding:12px 12px}h1{font-size:22px}
 nav a.tab{display:none}.navin{padding:0 12px}.brand{font-size:16px}
 .mlinks{display:flex;gap:6px;margin-left:auto}.mlinks a{color:var(--text);text-decoration:none;border:1px solid var(--line);border-radius:999px;padding:6px 10px;font-size:13px;white-space:nowrap}
 .mlinks a.on{border-color:var(--accent);color:var(--accent)}.spacer{display:none}
 .theme{padding:6px 10px}.tlabel{display:none}
 .bnav{display:flex;position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--nav);border-top:1px solid var(--line);padding:6px 4px calc(6px + env(safe-area-inset-bottom))}
 .bnav a{flex:1;display:flex;flex-direction:column;align-items:center;gap:2px;color:var(--mute);text-decoration:none;font-size:11px;padding:4px 0;border-radius:12px;position:relative}
 .bnav a .i{font-size:21px;line-height:1}.bnav a.on{color:var(--accent);background:var(--soft);font-weight:700}
 .bnav .badge{position:absolute;top:0;right:18%;margin:0}
 .grid{grid-template-columns:1fr}.card{border-radius:18px;padding:14px}[style*="grid-column:span 2"]{grid-column:auto!important}
 table.stack,table.stack tbody,table.stack tr,table.stack td{display:block;width:100%!important}
 table.stack tr:first-child:has(th){display:none}
 table.stack tr{border:1px solid var(--line);border-radius:14px;padding:10px 12px;margin:0 0 10px;background:var(--soft)}
 table.stack td{border:0;padding:3px 0;white-space:normal!important}
 button,.btn{min-height:44px;padding:11px 16px;font-size:15px;border-radius:12px}
 input,select,textarea{font-size:16px!important;min-height:44px;width:100%}input[type=radio],input[type=checkbox]{width:auto;min-height:0}
 .row{flex-wrap:nowrap}.row input{flex:1;width:auto}.row button{flex:0 0 auto}
 .row.slotrow{display:grid;grid-template-columns:1fr 1fr;flex-wrap:wrap}.row.slotrow>*{width:100%;min-width:0}
 form[style*="display:flex"]{flex-wrap:wrap;width:100%}form[style*="display:flex"] input{flex:1 1 180px}
 .wthumb,.wthumb img,.wthumb .btn{flex:1 1 100%!important;width:100%!important}
}
#load{position:fixed;inset:0;z-index:50;display:flex;align-items:center;justify-content:center;background:rgba(12,8,30,.45);
 -webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);opacity:0;visibility:hidden;transition:opacity .18s ease,visibility .18s}
#load.on{opacity:1;visibility:visible}
#load .box{background:var(--card,#171a23);color:var(--text,#eee);border:1px solid var(--line,#333);border-radius:22px;padding:26px 34px;
 display:flex;flex-direction:column;gap:14px;align-items:center;font:700 16px system-ui;box-shadow:0 18px 50px rgba(30,10,80,.35);transform:scale(.94);transition:transform .18s ease}
#load.on .box{transform:scale(1)}
.spin{width:46px;height:46px;border-radius:50%;background:conic-gradient(from 0deg,transparent 0 25%,#6d4aff 55%,#e8457f);
 -webkit-mask:radial-gradient(farthest-side,transparent calc(100% - 6px),#000 calc(100% - 5px));mask:radial-gradient(farthest-side,transparent calc(100% - 6px),#000 calc(100% - 5px));animation:sp .9s linear infinite}
#bar{position:fixed;top:0;left:0;height:3px;width:0;z-index:51;background:linear-gradient(90deg,#6d4aff,#e8457f);transition:width 8s cubic-bezier(.1,.7,.3,1)}#bar.on{width:85%}
button.busy{opacity:.8;pointer-events:none}button.busy::after{content:"";display:inline-block;width:13px;height:13px;margin-left:8px;vertical-align:-2px;border-radius:50%;border:2px solid currentColor;border-top-color:transparent;animation:sp .8s linear infinite}
@keyframes sp{to{transform:rotate(360deg)}}
.ic{width:1.15em;height:1.15em;vertical-align:-.2em;flex:none}h1 .ic{color:var(--accent);width:1em;height:1em}h2 .ic{color:var(--accent)}button .ic,.btn .ic{vertical-align:-.22em}.bnav a .i .ic{width:22px;height:22px}nav a.tab .ic{opacity:.85}.mlinks a .ic{width:17px;height:17px}
.mk{padding:10px 0;border-top:1px solid var(--line)}.mk:first-of-type{border-top:0}.mk-top{display:flex;gap:8px;justify-content:space-between;align-items:flex-start}
.pbar{height:9px;border-radius:99px;background:var(--soft);border:1px solid var(--line);overflow:hidden;margin:8px 0 4px}
.pbar span{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#6d4aff,#e8457f);transition:width .6s ease}
</style></head><body>
<nav><div class="navin">
 <a href="/" style="display:flex;align-items:center;margin-right:8px"><img src="/static/logo.png" alt="" width="32" height="32" style="border-radius:9px;display:block"></a>
 <span class="brand"><span class="dot {{ d.health }}"></span>News videos</span>
{% if session.get('who') == 'neeraj' %}
 <a class="tab {{ 'on' if tab == 'mine' }}" href="/mine"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg> Today</a>
 <a class="tab {{ 'on' if tab == 'myvideos' }}" href="/mine/videos"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg> Videos</a>
 <a class="tab {{ 'on' if tab == 'create' }}" href="/create"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg> Create</a>
 <a class="tab {{ 'on' if tab == 'waiting' }}" href="/waiting"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Waiting{% if waiting_count %}<span class="badge">{{ waiting_count }}</span>{% endif %}</a>
 <a class="tab {{ 'on' if tab == 'neeraj' }}" href="/neeraj"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg> Settings</a>
{% else %}
 <a class="tab {{ 'on' if tab == 'overview' }}" href="/"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg> Today</a>
 <a class="tab {{ 'on' if tab == 'create' }}" href="/create"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg> Create</a>
 <a class="tab {{ 'on' if tab == 'videos' }}" href="/videos"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg> Videos</a>
 <a class="tab {{ 'on' if tab == 'waiting' }}" href="/waiting"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Waiting{% if waiting_count %}<span class="badge">{{ waiting_count }}</span>{% endif %}</a>
 <a class="tab {{ 'on' if tab == 'posts' }}" href="/posts"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg> Posts</a>
 <a class="tab {{ 'on' if tab == 'music' }}" href="/music"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg> Music</a>
 <a class="tab {{ 'on' if tab == 'settings' }}" href="/settings"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg> Settings</a>
 <a class="tab {{ 'on' if tab == 'errors' }}" href="/errors" style="margin-left:10px;font-size:13px">Problems{% if d.errors %}<span class="badge red">{{ d.errors | length }}</span>{% endif %}</a>
 <a class="tab {{ 'on' if tab == 'system' }}" href="/system" style="font-size:13px">Technical</a>
{% endif %}
 <span class="spacer"></span>
 <span class="mlinks"><a class="{{ 'on' if tab == 'errors' }}" href="/errors"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>{% if d.errors %} {{ d.errors | length }}{% endif %}</a><a class="{{ 'on' if tab == 'system' }}" href="/system"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg></a></span>
 <a class="theme" href="/ui/{{ 'en' if session.get('ui') == 'hi' else 'hi' }}" style="text-decoration:none" aria-label="Language">{{ 'English' if session.get('ui') == 'hi' else 'हिंदी' }}</a>
 <form method="post" action="/logout" style="margin:0 6px 0 6px"><button class="theme" type="submit" aria-label="Log out"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/></svg><span class="tlabel"> Log out</span></button></form>
 <button class="theme" id="install" type="button" hidden aria-label="Install the app"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg><span class="tlabel"> Install app</span></button>
 <button class="theme" type="button" onclick="var t=document.documentElement.dataset.theme==='light'?'dark':'light';document.documentElement.dataset.theme=t;localStorage.setItem('theme',t)" aria-label="Switch light or dark theme"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/></svg><span class="tlabel"> Theme</span></button>
</div></nav>
<div class="bnav" role="navigation" aria-label="Main">
{% if session.get('who') == 'neeraj' %}
 <a class="{{ 'on' if tab == 'mine' }}" href="/mine"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>Today</a>
 <a class="{{ 'on' if tab == 'myvideos' }}" href="/mine/videos"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg></span>Videos</a>
 <a class="{{ 'on' if tab == 'create' }}" href="/create"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg></span>Create</a>
 <a class="{{ 'on' if tab == 'waiting' }}" href="/waiting"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg></span>Waiting{% if waiting_count %}<span class="badge">{{ waiting_count }}</span>{% endif %}</a>
 <a class="{{ 'on' if tab == 'neeraj' }}" href="/neeraj"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg></span>Settings</a>
{% else %}
 <a class="{{ 'on' if tab == 'overview' }}" href="/"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg></span>Today</a>
 <a class="{{ 'on' if tab == 'create' }}" href="/create"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg></span>Create</a>
 <a class="{{ 'on' if tab == 'videos' }}" href="/videos"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg></span>Videos</a>
 <a class="{{ 'on' if tab == 'waiting' }}" href="/waiting"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg></span>Waiting{% if waiting_count %}<span class="badge">{{ waiting_count }}</span>{% endif %}</a>
 <a class="{{ 'on' if tab == 'posts' }}" href="/posts"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg></span>Posts</a>
 <a class="{{ 'on' if tab == 'music' }}" href="/music"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></span>Music</a>
 <a class="{{ 'on' if tab == 'settings' }}" href="/settings"><span class="i"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 7h-9"/><path d="M14 17H5"/><circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/></svg></span>Settings</a>
{% endif %}
</div>
<main>
{% for p in d.problems %}<p class="bad">{{ p }}</p>{% endfor %}
{% if bell and (bell.slot or bell.videos) and tab != 'requests' %}<a href="/requests" class="note" style="display:block;text-decoration:none;border-color:#b45309">🔔 <b>Neeraj is waiting for you:</b>
{% if bell.slot %}1 extra time{% endif %}{% if bell.slot and bell.videos %} · {% endif %}{% if bell.videos %}{{ bell.videos }} video{{ 's' if bell.videos > 1 }} to approve{% endif %} → See</a>{% endif %}
%%BODY%%
<p class="mute" style="margin-top:18px;font-size:12px">{{ when(d.now) }} IST{% if refresh %} · refreshes every {{ '30 seconds' if (d.making or d.started) else '2 min' }}{% endif %} ·
 <a href="https://github.com/{{ repo }}/actions" rel="noreferrer">GitHub Actions</a></p>
</main>
<script>let ask;addEventListener('beforeinstallprompt',e=>{e.preventDefault();ask=e;document.getElementById('install').hidden=false});
document.getElementById('install').onclick=()=>{if(ask){ask.prompt();ask=null;document.getElementById('install').hidden=true}};</script>
<div id="bar"></div><div id="load" role="status" aria-live="polite"><div class="box"><span class="spin"></span><span id="loadtext">Loading…</span></div></div>
<script>(function(){var bar=document.getElementById('bar'),box=document.getElementById('load'),txt=document.getElementById('loadtext'),t;
function show(msg){txt.textContent=msg||'Loading…';bar.classList.add('on');clearTimeout(t);t=setTimeout(function(){box.classList.add('on')},60)}
function hide(){clearTimeout(t);bar.classList.remove('on');box.classList.remove('on');document.querySelectorAll('button.busy').forEach(function(b){b.classList.remove('busy')})}
addEventListener('pageshow',hide);
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('a[href]');if(!a||e.defaultPrevented||e.ctrlKey||e.metaKey||e.shiftKey)return;
 var u=new URL(a.href,location.href);if(a.target==='_blank'||u.origin!==location.origin||u.pathname.indexOf('/media/')===0||(u.hash&&u.pathname===location.pathname))return;show()});
document.addEventListener('submit',function(e){if(e.defaultPrevented)return;var b=e.submitter||e.target.querySelector('button:not([type=button])');
 if(b)b.classList.add('busy');var m=(b&&b.textContent||'').toLowerCase();
 show(/post|upload/.test(m)?'Posting…':/delete/.test(m)?'Deleting…':/save/.test(m)?'Saving…':/make|create/.test(m)?'Starting…':/log in/.test(m)?'Logging in…':'Please wait…')});
})()</script>
</body></html>"""

CREATE = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M8 12h8"/><path d="M12 8v8"/></svg> Make your own video</h1>
<p class="mute" style="margin:0">Type a topic. The video is made for you in about 25 minutes.
  {% if session.get('who') != 'neeraj' %}Want a photo post instead? <a href="/posts">Create a post</a>.{% endif %}</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
<form method="post" class="card" style="max-width:760px">
  <h2>What is it about?</h2>
  <input name="topic" required maxlength="300" placeholder="e.g. Virat Kohli's best match ever" style="width:100%">
  <h2 style="margin-top:16px">Mode</h2>
  {% set nj = session.get('who') == 'neeraj' %}
  <label class="opt"><input type="radio" name="kind" value="content" {% if not nj %}checked{% endif %}><span><b>Facts &amp; stories mode</b><br><span class="mute">Interesting facts or a story about it, told like a story with AI pictures. {% if nj %}Goes to your channel.{% else %}Goes to the main channel.{% endif %}</span></span></label>
  <label class="opt"><input type="radio" name="kind" value="news" {% if nj %}checked{% endif %}><span><b>News mode</b><br><span class="mute">The latest news on it: facts from news sites, real photos only, breaking-news style and sound. {% if nj %}Goes to your channel.{% else %}Goes to the Global channel.{% endif %}</span></span></label>
  <h2 style="margin-top:16px">Language</h2>
  <label class="opt"><input type="radio" name="lang" value="hi" checked><span><b>Hindi</b><br><span class="mute">The video is spoken and written in Hindi.</span></span></label>
  <label class="opt"><input type="radio" name="lang" value="en"><span><b>English</b><br><span class="mute">Everything in English: script, voice, captions, title and thumbnail.</span></span></label>
  <h2 style="margin-top:16px">Shape</h2>
  <label class="opt"><input type="radio" name="shape" value="9:16" checked><span><b>Portrait (9:16)</b><br><span class="mute">Standing video: YouTube Short, Instagram and Facebook Reel.</span></span></label>
  <label class="opt"><input type="radio" name="shape" value="16:9"><span><b>Landscape (16:9)</b><br><span class="mute">Wide video: a normal YouTube video (Instagram shows it with bars).</span></span></label>
  <h2 style="margin-top:16px">How long?</h2>
  <select name="length">{% for sec in LENGTHS %}<option value="{{ sec }}" {% if sec == 60 %}selected{% endif %}>{{ length_label(sec) }}</option>{% endfor %}</select>
  {% if VIDEO_ON %}
  <h2 style="margin-top:16px">Made with</h2>
  <label class="opt"><input type="radio" name="visual" value="photo" checked><span><b>Photo mode</b><br><span class="mute">AI pictures with motion (about 25 minutes).</span></span></label>
  <label class="opt"><input type="radio" name="visual" value="video"><span><b>Video mode</b> <select name="video_model" style="margin-left:6px">{% for k, v in VIDEO_MODELS.items() %}<option value="{{ k }}">{{ v[0] }}</option>{% endfor %}</select> on <select name="video_gpu">{% for k, v in VIDEO_GPUS.items() %}<option value="{{ k }}">{{ v[0] }}</option>{% endfor %}</select><br><span class="mute">Real AI video clips: about 15 minutes on Modal, 1 to 1.5 hours on Kaggle. 1:00 to 1:10 long.</span></span></label>
  {% endif %}
  <h2 style="margin-top:16px">Where?</h2>
  <label class="opt"><input type="radio" name="where" value="all" checked><span><b>{% if nj %}Your YouTube channel{% else %}YouTube, Facebook and Instagram{% endif %}</b>, public</span></label>
  <label class="opt"><input type="radio" name="where" value="private"><span><b>Only YouTube, private</b><br><span class="mute">To watch it yourself first in YouTube Studio.</span></span></label>
  <h2 style="margin-top:16px">Anything to add? (optional)</h2>
  <textarea name="instructions" rows="3" maxlength="3000" placeholder="Points to say, how to end it... or your own full script" style="width:100%;background:var(--soft);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit"></textarea>
  <h2 style="margin-top:16px">When should it go online?</h2>
  {% if slots %}<label class="opt"><input type="radio" name="when" value="slot"><span><b>Instead of a planned video</b>
    <select name="slot" style="margin-left:6px" onclick="this.closest('label').querySelector('input').checked=true">{% for i, label in slots %}<option value="{{ i }}">{{ label }}</option>{% endfor %}</select><br>
    <span class="mute">Your video takes that time; the planned one is not made.</span></span></label>{% endif %}
  <label class="opt"><input type="radio" name="when" value="now" checked><span><b>As soon as it is ready</b> (about 25 minutes)</span></label>
  <label class="opt"><input type="radio" name="when" value="at"><span><b>At a time I choose</b>
    <input type="datetime-local" name="at" style="margin-left:6px" onclick="this.closest('label').querySelector('input').checked=true"></span></label>
  <label class="opt"><input type="radio" name="when" value="keep"><span><b>Let me watch it first</b><br><span class="mute">It waits in the Waiting tab until you post it.</span></span></label>
  <p class="mute" style="font-size:12px">Tip: YouTube takes about 6 videos a day, and the planned videos use most of them. Times are India time.</p>
  <p><button style="min-width:180px"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg> Make video</button></p>
</form>
"""

MUSIC = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg> Background music</h1>
<p class="mute">The songs played under the videos. The AI picks the one whose category and feel fit each video. Add your own
royalty-free songs here (for example from Pixabay), listen to them, or remove the ones that do not fit.</p>
<p class="mute">For <b>News transition sounds</b> add short sounds (under 2 seconds) made for news and esports cuts, for
example from Pixabay's free sound effects (search "news transition", "broadcast swoosh" or "news sting"). Without
them, news videos use the built-in sounds.</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
<form method="post" action="/music/add" enctype="multipart/form-data" class="card" style="max-width:760px">
  <h2>Add a song</h2>
  <input type="file" name="song" accept=".mp3,.m4a,.wav,.ogg,audio/*" required>
  <div style="display:grid;gap:8px;margin-top:10px">
    <label>Category <select name="category">{% for k, v in cats.items() %}<option value="{{ k }}">{{ v }}</option>{% endfor %}</select></label>
    <label>How it feels (optional) <input name="note" maxlength="160" placeholder="e.g. slow dark suspense, ghost stories" style="width:100%"></label>
  </div>
  <p><button>Upload</button> <span class="mute" style="font-size:12px">Up to 25 MB. Only the first 2 minutes are used.</span></p>
</form>
{% for k, v in cats.items() %}{% set list = songs.get(k, []) %}
<div class="card" style="max-width:760px"><h2>{{ v }} <span class="mute" style="font-size:14px">({{ list|length }})</span></h2>
{% if not list %}<p class="mute">No song yet: videos in this mood use another category's songs.</p>{% endif %}
{% for t in list %}<div style="display:grid;grid-template-columns:1fr auto;gap:6px 10px;align-items:center;padding:8px 0;border-top:1px solid var(--line)">
  <div><b>{{ t.file }}</b><br><span class="mute" style="font-size:13px">{{ t.note }} · {{ t.mb }} MB</span></div>
  <form method="post" action="/music/delete/{{ t.id }}" onsubmit="return confirm('Remove this song?')"><button class="alt" style="color:#e5484d">Remove</button></form>
  <audio controls preload="none" src="/music/play/{{ t.id }}" style="grid-column:1/-1;width:100%;height:34px"></audio>
</div>{% endfor %}</div>{% endfor %}
"""

BREAKING = """
<h1 style="color:#e11d2e">🔴 Breaking news</h1>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
<div class="card" style="max-width:720px">
  <p class="mute" style="margin:0">{{ a.subject }} · {{ a.source }} · {{ when(a.at) }} IST</p>
  <h2 style="margin:8px 0">{{ a.title }}</h2>
  {% if a.why %}<p>{{ a.why }}</p>{% endif %}
  {% if a.url %}<p><a href="{{ a.url }}" rel="noreferrer" target="_blank">Read the story</a></p>{% endif %}
  {% if a.status == 'waiting' %}
  <form method="post" style="display:flex;gap:10px;flex-wrap:wrap">
    <button name="answer" value="approve" style="background:#e11d2e">Approve: make the video and put it online</button>
    <button name="answer" value="ignore" class="alt">Ignore</button>
  </form>
  <p class="mute" style="font-size:13px">News mode video: real photos, breaking-news style, on YouTube, Facebook and Instagram.</p>
  {% else %}<p><b>{{ 'Approved' if a.status == 'approved' else 'Ignored' }}</b>{% if a.answered %} at {{ when(a.answered) }} IST{% endif %}.</p>{% endif %}
</div>
"""

POSTS = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/></svg> Photo posts</h1>
<p class="mute" style="margin:0">A real photo with a few Hindi lines and your logo, on Facebook and Instagram. The times are in Settings.</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
<form method="post" action="/posts/create" class="card" style="max-width:760px">
  <h2>Create a post</h2>
  <input name="topic" maxlength="200" placeholder="Topic (optional), e.g. black holes, ISRO, octopus" style="width:100%">
  <div style="margin-top:10px">{% for k, v in kinds.items() %}<label class="opt"><input type="radio" name="kind" value="{{ k }}" {% if loop.first %}checked{% endif %}><span><b>{{ v }}</b></span></label>{% endfor %}</div>
  <label class="opt"><input type="radio" name="publish" value="keep" checked><span><b>Show it to me first</b><br><span class="mute">It waits below; press Post when you like it.</span></span></label>
  <label class="opt"><input type="radio" name="publish" value="now"><span><b>Post it at once</b></span></label>
  <p><button>Make the post</button> <span class="mute" style="font-size:12px">About 5 minutes.</span></p>
</form>
{% if waiting %}<div class="card" style="max-width:760px"><h2>Waiting for you ({{ waiting|length }})</h2>
{% for w in waiting %}<div style="border-top:1px solid var(--line);padding:10px 0">
  <img src="/posts/image/{{ w.image }}" alt="" style="width:100%;max-width:420px;border-radius:10px;display:block">
  <p style="margin:8px 0 4px"><b>{{ w.topic }}</b> <span class="mute">· {{ kinds.get(w.kind, '') }}</span></p>
  <p class="mute" style="white-space:pre-line;font-size:13px;margin:0 0 8px">{{ w.caption }}</p>
  <form method="post" action="/posts/publish/{{ w.id }}" style="display:inline"><button>Post on Facebook + Instagram</button></form>
  <form method="post" action="/posts/delete/{{ w.id }}" style="display:inline" onsubmit="return confirm('Delete this post?')"><button class="alt" style="color:#e5484d">Delete</button></form>
</div>{% endfor %}</div>{% endif %}
<div class="card" style="max-width:760px"><h2>Coming</h2>
{% if not upcoming %}<p class="mute">No post times. Add them in <a href="/settings">Settings</a>.</p>{% endif %}
{% for u in upcoming %}<div class="row" style="justify-content:space-between;border-top:1px solid var(--line);padding-top:6px">
  <span>{{ when(u.at) }} · {{ kinds.get(u.kind, u.kind) }}{% if u.status == 'skipped' %} · <b class="bad">skipped</b>{% elif u.status %} · {{ u.status }}{% endif %}</span>
  {% if u.status in ('', 'skipped') %}<form method="post" action="/posts/skip/{{ u.id }}"><button class="alt">{{ 'Bring back' if u.status == 'skipped' else 'Skip' }}</button></form>{% endif %}
</div>{% endfor %}</div>
<div class="card" style="max-width:760px"><h2>Recent posts</h2>
{% set done = records | selectattr('topic') | list %}
{% if not done %}<p class="mute">None yet.</p>{% endif %}
{% for r in done %}<div style="border-top:1px solid var(--line);padding:8px 0">
  <b>{{ r.topic }}</b> <span class="mute">· {{ kinds.get(r.kind, '') }} · {{ r.status }}</span><br>
  {% for k, v in (r.links or {}).items() %}{% if v.startswith('http') %}<a href="{{ v }}" rel="noreferrer" target="_blank">{{ k|title }}</a> {% endif %}{% endfor %}
  {% if r.error %}<span class="bad" style="font-size:13px">{{ r.error }}</span>{% endif %}
  {% if (r.links or {}).get('instagram_error') %}<span class="bad" style="font-size:13px">Instagram: {{ r.links.instagram_error }}</span>{% endif %}
</div>{% endfor %}</div>
"""

OVERVIEW = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"/><path d="M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg> Today</h1>
<p class="mute" style="margin:0">{{ d.why }}{% if d.next %} Next video goes online {{ when(d.next) }} IST.{% endif %}</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% if d.making or d.started %}<div class="card"><h2><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/></svg> Making now</h2>
 {% for x in d.started %}<div class="mk"><div class="mk-top"><b>{{ x.topic }}</b><span class="tag t-blue">Starting</span></div>
  <div class="pbar"><span style="width:3%"></span></div><div class="mute" style="font-size:12px">Waiting for GitHub to start it (about 1 minute)…</div></div>{% endfor %}
 {% for r in d.making %}<div class="mk"><div class="mk-top"><b>{{ r.title or r.story or 'Choosing the story…' }}</b><span class="tag t-{{ r.info.tone }}">{{ r.info.label }}</span></div>
  <div class="pbar"><span style="width:{{ r.pct }}%"></span></div>
  <div class="mute" style="font-size:12px">{{ r.pct }}% · {{ r.info.detail }}{% if r.kind == 'custom' %} · your video{% else %} · for {{ r.slot }}{% endif %}{% if r.chan %} · 📺 {{ r.chan }}{% endif %}</div></div>{% endfor %}
</div>{% endif %}
<div class="grid">
  <div class="card"><h2><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/><polyline points="16 7 22 7 22 13"/></svg> Last 7 days</h2><div class="big">{{ d.week.uploaded }} / {{ d.week.total }}</div>
    <div class="mute">videos posted · {{ d.week.failed }} failed</div>
    <div style="margin-top:8px">{% for p, n in d.week.platforms.items() %}<span class="pill">{{ PLATFORMS[p] }} {{ n }}</span> {% endfor %}</div></div>
  <div class="card" style="grid-column:span 2;min-width:0"><h2><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M16 2v4"/><path d="M8 2v4"/><path d="M3 10h18"/></svg> Today's videos <a href="/settings" style="font-size:12px;font-weight:400">change times</a></h2>
   <table class="stack">{% for s in d.slots %}<tr><td style="width:60px"><b>{{ s.time }}</b></td>
    <td><span class="tag t-{{ s.info.tone }}">{{ s.info.label }}</span>{% if s.info.detail %}<div class="mute" style="font-size:12px">{{ s.info.detail }}</div>{% endif %}</td>
    <td>{% if s.rec %}{{ s.rec.title or s.rec.story or '' }}{% endif %}{% if s.chan %} <span class="pill" title="Channel">📺 {{ s.chan }}</span>{% endif %}</td>
    <td style="white-space:nowrap">{% if s.rec %}{% for p, u in (s.rec.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a> {% endif %}{% endfor %}{% endif %}
     {% if (not s.rec and s.at > d.now + 1500) or (s.rec and s.rec.status == 'skipped') %}<form method="post" action="/skip/{{ s.at | int }}" style="display:inline">
      <button class="alt" style="padding:3px 10px;font-size:12px">{{ 'Unskip' if s.rec else 'Skip' }}</button></form>{% endif %}</td></tr>{% endfor %}</table></div>
</div>
{% if waiting_count %}<div class="note"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> {{ waiting_count }} ready video{{ 's' if waiting_count > 1 }} waiting to go online. <a href="/waiting">See</a></div>{% endif %}
"""

VIDEOS = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M7 3v18"/><path d="M3 7.5h4"/><path d="M3 12h18"/><path d="M3 16.5h4"/><path d="M17 3v18"/><path d="M17 7.5h4"/><path d="M17 16.5h4"/></svg> My videos</h1><p class="mute" style="margin:0">Newest first.</p>
<div class="card"><table class="stack"><tr><th>Time</th><th>Video</th><th>Status</th><th>Watch</th></tr>
{% for r in d.records %}<tr><td style="white-space:nowrap">{{ r.slot }}{% if r.test %} <span class="pill">test</span>{% endif %}</td>
<td><b>{{ r.title or r.story or '-' }}</b>{% if r.chan %} <span class="pill" title="Channel">📺 {{ r.chan }}</span>{% endif %}{% if r.category %} <span class="pill">{{ r.category }}</span>{% endif %}
{% if r.description %}<div style="margin-top:4px">{{ r.description[:300] }}</div>{% endif %}

{% if safe(r.story_url) %}<div class="mute" style="font-size:12px"><a href="{{ safe(r.story_url) }}" rel="noreferrer">{{ r.source or 'news source' }}</a></div>{% endif %}</td>
<td><span class="tag t-{{ r.info.tone }}">{{ r.info.label }}</span><div class="mute" style="font-size:12px">{{ r.info.detail }}</div>
</td>
<td style="white-space:nowrap">{% for p, u in (r.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a><br>{% endif %}{% endfor %}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No videos yet.</td></tr>{% endfor %}</table></div>
"""

WAITING = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Ready, not posted yet</h1>
<p class="mute" style="margin:0">These go online by themselves at their time. You can also post now, change the time, or delete.</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% for v in items %}<div class="card" style="display:flex;gap:16px;flex-wrap:wrap">
 <div class="wthumb" style="flex:0 0 180px">{% if v.thumb %}<img src="/media/{{ v.thumb }}" alt="" style="width:180px;border-radius:10px;border:1px solid var(--line)">{% endif %}
  <a class="btn alt" href="/media/{{ v.video }}" target="_blank" rel="noreferrer" style="margin-top:8px;width:180px;text-align:center"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="6 3 20 12 6 21 6 3"/></svg> Watch ({{ v.size_mb }} MB)</a></div>
 <div style="flex:1;min-width:260px">
  <div class="mute" style="font-size:12px">{{ v.record.slot or v.id }}{% if v.record.category %} · {{ v.record.category }}{% endif %}</div>
  <div style="font-size:16px;font-weight:700;margin:2px 0 6px">{{ v.title }}</div>
  <span class="tag t-{{ v.info.tone }}">{{ v.info.label }}</span> <span class="mute" style="font-size:12px">{{ v.info.detail }}</span>
  {% if v.description %}<div style="margin:8px 0;white-space:pre-wrap">{{ v.description[:600] }}</div>{% endif %}
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:10px">
   <form method="post" action="/waiting/{{ v.id }}/upload" onsubmit="return confirm('Upload this video now to YouTube, Instagram and Facebook?')"><button><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" x2="12" y1="3" y2="15"/></svg> Post now</button></form>
   <form method="post" action="/waiting/{{ v.id }}/reschedule" style="display:flex;gap:6px;align-items:center">
    <input type="datetime-local" name="when" required aria-label="New upload time (IST)"><button class="alt"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Change time</button></form>
   <form method="post" action="/waiting/{{ v.id }}/delete" onsubmit="return confirm('Delete this video? It is also removed from YouTube and Facebook if it is already scheduled there, and it is never posted.')"><button class="danger"><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg> Delete</button></form>
  </div>
  <div class="mute" style="font-size:12px;margin-top:6px">Times are India time (IST).</div>
 </div></div>
{% else %}<div class="card mute">Nothing waiting.</div>{% endfor %}
"""

ERRORS = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg> Problems</h1><p class="mute" style="margin:0">Problems of the last 7 days. Each one was also sent to your email.</p>
<div class="card">{% for e in d.errors %}<details style="padding:6px 0;border-bottom:1px solid var(--line)"><summary><span class="bad">{{ when(e.time) }}</span> · {{ e.area }} · {{ e.message }}</summary>
<p class="mute">Video: {{ e.run }} · {{ e.story }}</p>{% if e.detail %}<pre>{{ e.detail }}</pre>{% endif %}</details>{% else %}<p class="mute">No problems.</p>{% endfor %}</div>
"""

SYSTEM = """
<h1><svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg> Technical details</h1><p class="mute" style="margin:0">For checking problems. You do not need this page day to day.</p>
{% set m = d.latest.metrics if d.latest else None %}{% set w = d.latest.render_worker if d.latest else None %}
<div class="grid">
  <div class="card"><h2>Last run's machine (GitHub)</h2>{% if m %}<table class="kv">
    <tr><td>Machine</td><td>{{ m.machine }} · {{ m.cpu_count }} CPUs</td></tr>
    <tr><td>CPU used</td><td>avg {{ m.cpu_avg_pct }}% · peak {{ m.cpu_peak_pct }}%</td></tr>
    <tr><td>Memory</td><td>peak {{ m.ram_peak_used_gb }} GB of {{ m.ram_total_gb }} GB</td></tr>
    <tr><td>App / tools peak</td><td>{{ m.app_peak_gb }} GB / {{ m.tools_peak_gb }} GB</td></tr>
    <tr><td>GPU</td><td>{{ m.gpu }}</td></tr><tr><td>Disk free</td><td>{{ m.disk_free_gb }} GB</td></tr>
    <tr><td>Run took</td><td>{{ (m.seconds / 60) | round(1) }} min ({{ d.latest.slot }})</td></tr></table>{% else %}<p class="mute">No run yet.</p>{% endif %}</div>
  <div class="card"><h2>Render worker (Hugging Face)</h2>{% if w and w.used %}<table class="kv">
    <tr><td>Status</td><td class="{{ 'ok' if w.ok else 'bad' }}">{{ 'ready' if w.ok else 'not ready' }}{% if w.error %}: {{ w.error }}{% endif %}</td></tr>
    <tr><td>CPUs</td><td>{{ w.cpu_count }}</td></tr><tr><td>GPU</td><td>{{ w.gpu }}</td></tr><tr><td>Disk free</td><td>{{ w.free_disk_gb }} GB</td></tr>
    <tr><td>Type</td><td>{{ w.sdk }}</td></tr></table><p class="mute">As seen at the last run.</p>{% else %}<p class="mute">Not used in the last run (rendered on GitHub).</p>{% endif %}</div>
  <div class="card"><h2>This dashboard (Render)</h2><table class="kv">
    <tr><td>Memory used</td><td>{{ d.own.rss_mb }} MB{% if d.own.limit_mb %} of {{ d.own.limit_mb }} MB{% endif %}</td></tr>
    <tr><td>Machine RAM free</td><td>{{ d.own.ram_free_mb }} / {{ d.own.ram_total_mb }} MB</td></tr>
    <tr><td>CPUs</td><td>{{ d.own.cpu_count }}</td></tr><tr><td>Up for</td><td>{{ d.own.uptime_min }} min</td></tr></table>
    <p class="mute">Stores nothing; all data comes from GitHub.</p></div>
</div>
{% if m and m.steps %}<div class="card"><h2>Where the last run's time went</h2>
  {% set total = m.steps | sum(attribute='seconds') %}
  <div class="bar">{% for s in m.steps %}<span title="{{ s.name }}: {{ s.seconds }} s" style="width:{{ (100 * s.seconds / (total or 1)) | round(2) }}%;background:hsl({{ loop.index * 47 % 360 }},55%,52%)"></span>{% endfor %}</div>
  <table style="margin-top:8px">{% for s in m.steps %}<tr><td><span class="dot" style="background:hsl({{ loop.index * 47 % 360 }},55%,52%)"></span> {{ s.name }}</td><td>{{ (s.seconds / 60) | round(1) }} min</td></tr>{% endfor %}</table></div>{% endif %}
<div class="card"><h2>GitHub runs</h2><table class="stack"><tr><th>Started (IST)</th><th>What it is doing</th><th>Result</th><th>Minutes</th></tr>
{% for r in d.runs %}<tr><td style="white-space:nowrap">{{ when(r.started) }}</td><td>{{ r.doing or r.event }}</td>
<td class="s-{{ r.conclusion or r.status }}">{% if r.url %}<a href="{{ r.url }}" rel="noreferrer">{{ r.conclusion or r.status }}</a>{% else %}{{ r.conclusion or r.status }}{% endif %}</td><td>{{ r.minutes }}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No runs yet.</td></tr>{% endfor %}</table></div>
"""

LAYOUT, LOGIN_PAGE = LAYOUT.replace("%%PWA%%", PWA_HEAD), LOGIN_PAGE.replace("%%PWA%%", PWA_HEAD)

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 8090)))
