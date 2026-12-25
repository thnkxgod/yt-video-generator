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
import threading
import time
from urllib.parse import urlparse

import requests
from flask import Flask, Response, jsonify, redirect, render_template_string, request, session

REPO = os.environ.get("GITHUB_REPO", "thnkxgod/yt-video-generator")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
DEFAULT_TIMES = os.environ.get("AUTO_NEWS_TIMES", "05:00,06:00,17:00,18:00,18:35")
MAX_TIMES = 24
WORKFLOW = "auto-news.yml"
TTL = 180  # GitHub allows 60 reads an hour without a token
IST = timezone(timedelta(hours=5, minutes=30))
STARTED = time.time()
PLATFORMS = {"youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram"}

app = Flask(__name__)
_lock = threading.Lock()
_cache = {"at": 0.0, "data": None, "files": {}}  # files: path -> (sha, record); only the current files are kept


def _gh(url: str, **kw) -> requests.Response:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "yt-news-dashboard"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    return requests.get(url, headers=headers, timeout=20, **kw)


_why = {"text": ""}  # why the last variable read failed, in plain words


def _variable(name: str) -> str | None:
    """A repo variable (needs GITHUB_TOKEN). None when it cannot be read; _why then says why."""
    if not TOKEN:
        _why["text"] = "GITHUB_TOKEN is not set on Render (or the service has not redeployed since it was added)."
        return None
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
            "editable": bool(TOKEN), "read_ok": times is not None, "why": why}


def _number(text, default: int, low: int, high: int) -> int:
    try:
        return int(min(high, max(low, int(float(text)))))
    except (TypeError, ValueError):
        return default


MAX_CATEGORIES = 20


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


def data() -> dict:
    with _lock:
        if _cache["data"] and time.time() - _cache["at"] < TTL:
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
            "slots": slots, "records": records[:40], "runs": runs, "errors": errors[:30],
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
    if request.path in ("/healthz", "/login"):
        return None
    if not PASSWORD:
        return Response("Set DASHBOARD_PASSWORD in Render's environment settings to open the dashboard.", 503)
    if session.get("ok"):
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
        elif _same_site() and hmac.compare_digest(str(request.form.get("password") or ""), PASSWORD):
            _tries.pop(addr, None)
            session.clear()
            session.permanent = request.form.get("remember") == "on"
            session["ok"] = True
            nxt = str(request.args.get("next") or "/")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/", 303)
        else:
            _tries[addr] = recent + [time.time()]
            time.sleep(1)  # slows guessing down
            error = "Wrong password."
    return render_template_string(LOGIN_PAGE, error=error)


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login", 303)


@app.get("/settings")
def settings_page():
    return _page("settings", SETTINGS_BODY, "Settings", s=settings(), saved=request.args.get("saved"), error="",
                 max_times=MAX_TIMES, cleaned=request.args.get("cleaned", ""))


@app.post("/settings")
def save_settings():
    # the form must come from this dashboard, not from another site in the same browser
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if urlparse(origin).netloc != request.host:
        return Response("Refused: the request did not come from this dashboard.", 403)
    times = parse_times(" ".join(request.form.getlist("time")))
    mode = request.form.get("mode") if request.form.get("mode") in ("categories", "content") else "random"
    cats = clean_categories(request.form.get("categories"))
    content = clean_categories(request.form.get("content"))
    topic = cats if mode == "categories" else ""  # what the GitHub runs read
    lead = _number(request.form.get("lead"), 2, 1, 5)
    keep = _number(request.form.get("keep"), 3, 1, 7)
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
            _set_variable("AUTO_NEWS_TIMES", ",".join(times))
            _set_variable("AUTO_NEWS_MODE", mode)
            _set_variable("AUTO_NEWS_CATEGORIES", cats)  # kept while Random is chosen
            _set_variable("AUTO_CONTENT_CATEGORIES", content)
            _set_variable("AUTO_NEWS_TOPIC", topic)
            _set_variable("AUTO_NEWS_LEAD_HOURS", str(lead))
            _set_variable("AUTO_NEWS_KEEP_DAYS", str(keep))
            with _lock:
                _cache["at"] = 0  # the next page shows the new schedule
            return redirect("/settings?saved=1", 303)
        except (RuntimeError, requests.RequestException) as exc:
            error = str(exc)
    return _page("settings", SETTINGS_BODY, "Settings", s={"times": times, "topic": topic, "mode": mode, "categories": cats, "content": content,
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
    if waiting is None:
        waiting = len(pending()) if TOKEN else 0
    return render_template_string(LAYOUT.replace("%%BODY%%", body), tab=tab, title=title, d=d, when=_when, safe=_safe,
                                  PLATFORMS=PLATFORMS, repo=REPO, waiting_count=waiting, **ctx)


@app.get("/")
def home():
    return _page("overview", OVERVIEW, "Overview", refresh=True)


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


def _known(rid: str) -> dict:
    return next((i for i in pending() if i["id"] == rid), {})


@app.get("/waiting")
def waiting_page():
    items = pending(fresh=request.args.get("fresh") == "1")
    return _page("waiting", WAITING, "Waiting", items=items, waiting_count=len(items), msg=request.args.get("msg", ""))


@app.get("/media/<int:asset>")
def media(asset: int):
    """The video or thumbnail of a waiting video: a short-lived link from GitHub (only for our own copies)."""
    if not any(asset in (i["video"], i["thumb"]) for i in pending()):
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
        for t in conf["times"]:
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
           "instructions": str(request.form.get("instructions") or "")[:3000], "upload_at": upload_at}
    res = _api("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
               json={"ref": "main", "inputs": {"slot": f"custom:{rid}", "mode": "upload", "job": json.dumps(job, ensure_ascii=False)}})
    if res.status_code != 204:
        return redirect(f"/create?msg={requests.utils.quote(f'GitHub did not start it ({res.status_code}).')}", 303)
    with _lock:
        _cache["at"] = 0
    msg = {"slot": "Started: it replaces that scheduled video and goes online at its time.",
           "at": "Started: it goes online at the time you chose.", "keep": "Started: it appears in the Waiting tab in about 25 minutes.",
           }.get(when, "Started: it goes online in about 25 minutes.")
    return redirect(f"/create?msg={requests.utils.quote(msg)}", 303)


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
<title>Log in · News videos</title>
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
</style></head><body>
<button class="theme" type="button" onclick="var t=document.documentElement.dataset.theme==='light'?'dark':'light';document.documentElement.dataset.theme=t;localStorage.setItem('theme',t)">◐ Theme</button>
<form class="box" method="post">
 <div class="logo">▶</div>
 <h1>Auto news videos</h1><p class="mute">Admin dashboard. Enter the dashboard password to continue.</p>
 {% if error %}<div class="err" role="alert">{{ error }}</div>{% endif %}
 <label for="pw">Password</label>
 <div class="pw"><input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
  <button type="button" onclick="var i=document.getElementById('pw');i.type=i.type==='password'?'text':'password';this.textContent=i.type==='password'?'Show':'Hide'">Show</button></div>
 <label class="remember"><input type="checkbox" name="remember" checked> Keep me logged in for 14 days</label>
 <button class="go">Log in</button>
</form></body></html>"""


SETTINGS_BODY = """
<h1>Settings</h1>
{% if saved %}<p class="ok">Saved. GitHub uses the new settings from its next check (within 15 minutes).</p>{% endif %}
{% if cleaned == '1' %}<p class="ok">Clean-up started on GitHub: old data is gone in about 2 minutes.</p>
{% elif cleaned %}<p class="bad">The clean-up could not be started ({{ cleaned }}). The GITHUB_TOKEN needs "Actions: Read and write".</p>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
{% if not s.read_ok %}<p class="bad">The saved schedule could not be read from GitHub; showing the default.
{% if s.why %}<br>Reason: {{ s.why }}{% endif %}</p>{% endif %}
<form method="post" class="card">
  <h2>Videos a day: <span id="count">{{ s.times | length }}</span></h2>
  <p class="mute">One video goes online at each time, India time (IST), on YouTube, Facebook and Instagram.
  Each video is made a little before its time (see below), so leave at least 20 minutes between two times. YouTube allows about 6 uploads a day.</p>
  <div id="times">{% for t in s.times %}<div class="row"><input type="time" name="time" value="{{ t }}" required>
  <button type="button" class="alt" onclick="drop(this)" aria-label="Remove {{ t }}">Remove</button></div>{% endfor %}</div>
  <button type="button" class="alt" onclick="add()" style="margin-top:6px">+ Add a time</button>
  <h2 style="margin-top:18px">Which videos</h2>
  <label class="opt"><input type="radio" name="mode" value="random" {% if s.mode != 'categories' %}checked{% endif %} onchange="mode()">
    <span><b>Random</b><br><span class="mute">The latest top news of India, whatever it is about.</span></span></label>
  <label class="opt"><input type="radio" name="mode" value="categories" {% if s.mode == 'categories' %}checked{% endif %} onchange="mode()">
    <span><b>From my categories</b><br><span class="mute">For each video the latest news of every category below is fetched,
    and the video is about the category with the most hyped story right now. Each video can be about a different one,
    and the next video prefers another category than the one before. Up to 20 categories, separated by commas.</span></span></label>
  <div id="cats" style="margin:8px 0 0 28px">
    <input name="categories" id="catbox" value="{{ s.categories }}" maxlength="1300" placeholder="cricket, technology, space, human behavior" style="width:100%">
    <div style="margin-top:8px">{% for c in ['cricket', 'technology', 'space', 'human behavior', 'business', 'Bollywood', 'health', 'science', 'world news', 'mysteries'] %}
      <button type="button" class="alt chip" onclick="addCat('{{ c }}')">+ {{ c }}</button>{% endfor %}</div>
  </div>
  <label class="opt"><input type="radio" name="mode" value="content" {% if s.mode == 'content' %}checked{% endif %} onchange="mode()">
    <span><b>Content from my niche</b> (not news)<br><span class="mute">For each video a fresh, specific topic is found in your
    niche categories below, taking them in turn: a surprising fact, a story, a mystery, a new discovery. Every topic ever
    used is remembered, so no topic is ever repeated. Mythology is told as respectful storytelling.</span></span></label>
  <div style="margin:8px 0 0 28px">
    <input name="content" id="contentbox" value="{{ s.content }}" maxlength="1300" placeholder="mythology, amazing facts, science, technology, AI" style="width:100%"
      oninput="document.querySelector('input[name=mode][value=content]').checked=true;mode()">
  </div>
  <h2 style="margin-top:18px">Make each video early</h2>
  <p class="mute">Making starts this long before its upload time; the finished video waits and goes online exactly on time.
  Earlier is safer when GitHub starts late; later means fresher news. GitHub allows at most 5 hours.</p>
  <select name="lead">{% for h in range(1, 6) %}<option value="{{ h }}" {% if h == s.lead %}selected{% endif %}>{{ h }} hour{{ 's' if h > 1 }} before</option>{% endfor %}</select>
  <h2 style="margin-top:18px">Keep old data for</h2>
  <p class="mute">Every night, run records, GitHub run logs and test videos older than this are deleted.
  Videos on YouTube, Facebook and Instagram are never deleted.</p>
  <select name="keep">{% for d in range(1, 8) %}<option value="{{ d }}" {% if d == s.keep %}selected{% endif %}>{{ d }} day{{ 's' if d > 1 }}</option>{% endfor %}</select>
  <p style="margin-top:16px"><button {% if not s.editable %}disabled title="Needs GITHUB_TOKEN"{% endif %}>Save</button></p>
  {% if not s.editable %}<p class="mute">To save from here, add <b>GITHUB_TOKEN</b> in Render → this service → Environment: a GitHub
  fine-grained token for {{ repo }} with the repository permission <b>Variables: Read and write</b>.</p>{% endif %}
</form>
<form method="post" action="/cleanup" class="card" onsubmit="return confirm('Delete run records, GitHub logs and test videos older than {{ s.keep }} day(s) now? Uploaded videos stay.')">
  <h2>Clear old data now</h2>
  <p class="mute">Deletes, right now, everything older than {{ s.keep }} day{{ 's' if s.keep > 1 }} (the setting above): run records,
  GitHub run logs and test videos. It also happens by itself every night after the daily report.</p>
  <button class="alt" {% if not s.editable %}disabled{% endif %}>Clear old data now</button>
</form>
<script>
function useCats(){document.querySelector('input[name=mode][value=categories]').checked=true;mode()}
function mode(){const on=document.querySelector('input[name=mode][value=categories]').checked;
 document.getElementById('cats').style.opacity=on?1:.6;
 const c=document.querySelector('input[name=mode][value=content]').checked;
 document.getElementById('contentbox').parentNode.style.opacity=c?1:.6}
function addCat(c){const b=document.getElementById('catbox');useCats();
 const have=b.value.split(',').map(x=>x.trim().toLowerCase()).filter(Boolean);
 if(!have.includes(c.toLowerCase()))b.value=(b.value.trim()?b.value.trim().replace(/,$/,'')+', ':'')+c;b.focus()}
document.addEventListener('DOMContentLoaded',()=>{mode();document.getElementById('catbox').addEventListener('input',useCats)});
function count(){document.getElementById('count').textContent=document.querySelectorAll('#times input').length}
function drop(b){if(document.querySelectorAll('#times input').length>1){b.parentNode.remove();count()}}
function add(){if(document.querySelectorAll('#times input').length>={{ max_times }})return;
 const r=document.createElement('div');r.className='row';
 r.innerHTML='<input type="time" name="time" required><button type="button" class="alt" onclick="drop(this)">Remove</button>';
 document.getElementById('times').appendChild(r);count();r.querySelector('input').focus()}
</script>
"""


LAYOUT = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
{% if refresh %}<meta http-equiv="refresh" content="120">{% endif %}<title>{{ title }} · News videos</title>
<script>(function(){var t=localStorage.getItem('theme')||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');document.documentElement.dataset.theme=t})()</script>
<style>
:root,[data-theme=dark]{--bg:#0f1117;--card:#181b24;--line:#2a2f3d;--text:#e6e8ee;--mute:#9aa1b2;--soft:#0b0d12;--nav:#141720;
 --green:#2fbf71;--yellow:#e6b422;--red:#e5484d;--grey:#6b7280;--accent:#7aa2ff;--on-accent:#0b0d12}
[data-theme=light]{--bg:#f4f6fa;--card:#ffffff;--line:#e2e6ee;--text:#151a26;--mute:#5d6678;--soft:#f6f8fb;--nav:#ffffff;
 --green:#16884d;--yellow:#a86f00;--red:#cc2f35;--grey:#7b8494;--accent:#2f5fe0;--on-accent:#ffffff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,'Nirmala UI',sans-serif}
nav{position:sticky;top:0;z-index:5;background:var(--nav);border-bottom:1px solid var(--line)}
.navin{max-width:1180px;margin:auto;padding:0 16px;display:flex;align-items:center;gap:4px;overflow-x:auto}
.brand{font-weight:700;margin-right:14px;white-space:nowrap;padding:14px 0}.brand .dot{margin-right:6px}
nav a.tab{color:var(--mute);text-decoration:none;padding:15px 12px;border-bottom:2px solid transparent;white-space:nowrap}
nav a.tab:hover{color:var(--text)}nav a.tab.on{color:var(--text);border-bottom-color:var(--accent);font-weight:600}
.badge{background:var(--accent);color:var(--on-accent);border-radius:999px;font-size:11px;padding:1px 7px;margin-left:4px}
.badge.red{background:var(--red);color:#fff}.spacer{flex:1}
.theme{background:transparent;border:1px solid var(--line);color:var(--text);border-radius:999px;padding:5px 11px;cursor:pointer;font:13px system-ui;white-space:nowrap}
main{max-width:1180px;margin:auto;padding:18px 16px}h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0 0 10px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-top:14px}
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
button,.btn{background:var(--accent);color:var(--on-accent);border:0;border-radius:8px;padding:8px 14px;font:600 13px system-ui;cursor:pointer;text-decoration:none;display:inline-block}
button.alt,.btn.alt{background:transparent;color:var(--text);border:1px solid var(--line);font-weight:500}button.danger{background:transparent;color:var(--red);border:1px solid var(--red)}
button:disabled{opacity:.45;cursor:default}input[type=time]{width:140px}
.opt{display:flex;gap:10px;align-items:flex-start;margin:10px 0;cursor:pointer}.opt input{margin-top:5px}
.chip{padding:4px 10px;font-size:13px;margin:0 4px 6px 0;border-radius:999px}.row{display:flex;gap:8px;align-items:center;margin:6px 0}.ok{color:var(--green)}.bad{color:var(--red)}.note{padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--soft);margin-top:12px}
</style></head><body>
<nav><div class="navin">
 <span class="brand"><span class="dot {{ d.health }}"></span>News videos</span>
 <a class="tab {{ 'on' if tab == 'overview' }}" href="/">Overview</a>
 <a class="tab {{ 'on' if tab == 'create' }}" href="/create">Create</a>
 <a class="tab {{ 'on' if tab == 'videos' }}" href="/videos">Videos</a>
 <a class="tab {{ 'on' if tab == 'waiting' }}" href="/waiting">Waiting{% if waiting_count %}<span class="badge">{{ waiting_count }}</span>{% endif %}</a>
 <a class="tab {{ 'on' if tab == 'errors' }}" href="/errors">Errors{% if d.errors %}<span class="badge red">{{ d.errors | length }}</span>{% endif %}</a>
 <a class="tab {{ 'on' if tab == 'system' }}" href="/system">System</a>
 <a class="tab {{ 'on' if tab == 'settings' }}" href="/settings">Settings</a>
 <span class="spacer"></span>
 <form method="post" action="/logout" style="margin:0 6px 0 0"><button class="theme" type="submit">Log out</button></form>
 <button class="theme" type="button" onclick="var t=document.documentElement.dataset.theme==='light'?'dark':'light';document.documentElement.dataset.theme=t;localStorage.setItem('theme',t)" aria-label="Switch light or dark theme">◐ Theme</button>
</div></nav>
<main>
{% for p in d.problems %}<p class="bad">{{ p }}</p>{% endfor %}
%%BODY%%
<p class="mute" style="margin-top:18px;font-size:12px">{{ when(d.now) }} IST{% if refresh %} · refreshes every 2 min{% endif %} ·
 <a href="https://github.com/{{ repo }}/actions" rel="noreferrer">GitHub Actions</a></p>
</main></body></html>"""

CREATE = """
<h1>Create a video</h1>
<p class="mute" style="margin:0">Your own topic, made and uploaded by the same system (about 25 minutes to make).</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
<form method="post" class="card" style="max-width:760px">
  <h2>Topic</h2>
  <input name="topic" required maxlength="300" placeholder="e.g. Why Saturn's rings are disappearing" style="width:100%">
  <h2 style="margin-top:16px">Kind of video</h2>
  <label class="opt"><input type="radio" name="kind" value="content" checked><span><b>Content</b><br><span class="mute">Facts, a story or an explanation about the topic.</span></span></label>
  <label class="opt"><input type="radio" name="kind" value="news"><span><b>Latest news</b><br><span class="mute">What the news of the last days says about the topic, with the news photos.</span></span></label>
  <h2 style="margin-top:16px">Your instructions (optional)</h2>
  <textarea name="instructions" rows="3" maxlength="3000" placeholder="Points to include, an ending, a tone... or your own full script" style="width:100%;background:var(--soft);color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit"></textarea>
  <h2 style="margin-top:16px">When it goes online</h2>
  {% if slots %}<label class="opt"><input type="radio" name="when" value="slot"><span><b>In place of a scheduled video</b>
    <select name="slot" style="margin-left:6px" onclick="this.closest('label').querySelector('input').checked=true">{% for i, label in slots %}<option value="{{ i }}">{{ label }}</option>{% endfor %}</select><br>
    <span class="mute">The auto video of that time is skipped. YouTube's daily limit stays safe.</span></span></label>{% endif %}
  <label class="opt"><input type="radio" name="when" value="now" checked><span><b>Now</b> (extra video, online in about 25 minutes)</span></label>
  <label class="opt"><input type="radio" name="when" value="at"><span><b>At a time</b> (extra video)
    <input type="datetime-local" name="at" style="margin-left:6px" onclick="this.closest('label').querySelector('input').checked=true"></span></label>
  <label class="opt"><input type="radio" name="when" value="keep"><span><b>Keep it in Waiting</b><br><span class="mute">I watch it first and upload or schedule it from the Waiting tab.</span></span></label>
  <p class="mute" style="font-size:12px">Extra videos count toward YouTube's limit of about 6 uploads a day, which the 5 scheduled videos already use most of.
  Times are India time (IST).</p>
  <p><button>Create video</button></p>
</form>
"""

OVERVIEW = """
<h1>Overview</h1>
<p class="mute" style="margin:0">{{ d.why }}{% if d.next %} Next video goes online {{ when(d.next) }} IST.{% endif %}</p>
<div class="grid">
  <div class="card"><h2>Last 7 days</h2><div class="big">{{ d.week.uploaded }} / {{ d.week.total }}</div>
    <div class="mute">uploaded · {{ d.week.failed }} failed{% if d.week.avg_make_min %} · {{ d.week.avg_make_min }} min to make on average{% endif %}</div>
    <div style="margin-top:8px">{% for p, n in d.week.platforms.items() %}<span class="pill">{{ PLATFORMS[p] }} {{ n }}</span> {% endfor %}</div></div>
  <div class="card" style="grid-column:span 2;min-width:0"><h2>Today (IST) · {{ d.settings.times | length }} videos a day <a href="/settings" style="font-size:12px;font-weight:400">change</a></h2>
   <table>{% for s in d.slots %}<tr><td style="width:60px"><b>{{ s.time }}</b></td>
    <td><span class="tag t-{{ s.info.tone }}">{{ s.info.label }}</span>{% if s.info.detail %}<div class="mute" style="font-size:12px">{{ s.info.detail }}</div>{% endif %}</td>
    <td>{% if s.rec %}{{ s.rec.title or s.rec.story or '' }}{% endif %}</td>
    <td style="white-space:nowrap">{% if s.rec %}{% for p, u in (s.rec.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a> {% endif %}{% endfor %}{% endif %}
     {% if (not s.rec and s.at > d.now + 1500) or (s.rec and s.rec.status == 'skipped') %}<form method="post" action="/skip/{{ s.at | int }}" style="display:inline">
      <button class="alt" style="padding:3px 10px;font-size:12px">{{ 'Unskip' if s.rec else 'Skip' }}</button></form>{% endif %}</td></tr>{% endfor %}</table></div>
</div>
{% if waiting_count %}<div class="note">{{ waiting_count }} finished video{{ 's' if waiting_count > 1 }} waiting to go online. <a href="/waiting">See them</a></div>{% endif %}
"""

VIDEOS = """
<h1>Videos</h1><p class="mute" style="margin:0">Every video of the last days, newest first.</p>
<div class="card"><table><tr><th>Time (IST)</th><th>Video</th><th>Status</th><th>Links</th></tr>
{% for r in d.records %}<tr><td style="white-space:nowrap">{{ r.slot }}{% if r.test %} <span class="pill">test</span>{% endif %}</td>
<td><b>{{ r.title or r.story or '-' }}</b>{% if r.category %} <span class="pill">{{ r.category }}</span>{% endif %}
{% if r.description %}<div style="margin-top:4px">{{ r.description[:300] }}</div>{% endif %}
{% if r.why %}<div class="mute" style="font-size:12px">Why this story: {{ r.why }}</div>{% endif %}
{% if safe(r.story_url) %}<div class="mute" style="font-size:12px"><a href="{{ safe(r.story_url) }}" rel="noreferrer">{{ r.source or 'news source' }}</a></div>{% endif %}</td>
<td><span class="tag t-{{ r.info.tone }}">{{ r.info.label }}</span><div class="mute" style="font-size:12px">{{ r.info.detail }}</div>
{% if r.made and r.started %}<div class="mute" style="font-size:12px">made in {{ ((r.made - r.started) / 60) | round(1) }} min</div>{% endif %}</td>
<td style="white-space:nowrap">{% for p, u in (r.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a><br>{% endif %}{% endfor %}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No videos yet.</td></tr>{% endfor %}</table></div>
"""

WAITING = """
<h1>Waiting to go online</h1>
<p class="mute" style="margin:0">Finished videos that are not online yet. Each goes online by itself at its time; you can watch it,
upload it now, give it another time, or delete it.</p>
{% if msg %}<div class="note">{{ msg }}</div>{% endif %}
{% for v in items %}<div class="card" style="display:flex;gap:16px;flex-wrap:wrap">
 <div style="flex:0 0 180px">{% if v.thumb %}<img src="/media/{{ v.thumb }}" alt="" style="width:180px;border-radius:10px;border:1px solid var(--line)">{% endif %}
  <a class="btn alt" href="/media/{{ v.video }}" target="_blank" rel="noreferrer" style="margin-top:8px;width:180px;text-align:center">▶ Watch ({{ v.size_mb }} MB)</a></div>
 <div style="flex:1;min-width:260px">
  <div class="mute" style="font-size:12px">{{ v.record.slot or v.id }}{% if v.record.category %} · {{ v.record.category }}{% endif %}</div>
  <div style="font-size:16px;font-weight:700;margin:2px 0 6px">{{ v.title }}</div>
  <span class="tag t-{{ v.info.tone }}">{{ v.info.label }}</span> <span class="mute" style="font-size:12px">{{ v.info.detail }}</span>
  {% if v.description %}<div style="margin:8px 0;white-space:pre-wrap">{{ v.description[:600] }}</div>{% endif %}
  <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:10px">
   <form method="post" action="/waiting/{{ v.id }}/upload" onsubmit="return confirm('Upload this video now to YouTube, Instagram and Facebook?')"><button>⬆ Upload now</button></form>
   <form method="post" action="/waiting/{{ v.id }}/reschedule" style="display:flex;gap:6px;align-items:center">
    <input type="datetime-local" name="when" required aria-label="New upload time (IST)"><button class="alt">Reschedule</button></form>
   <form method="post" action="/waiting/{{ v.id }}/delete" onsubmit="return confirm('Delete this video? It will never be uploaded.')"><button class="danger">🗑 Delete</button></form>
  </div>
  <div class="mute" style="font-size:12px;margin-top:6px">Times are India time (IST).</div>
 </div></div>
{% else %}<div class="card mute">No finished video is waiting. Videos appear here from the moment they are made until they are online.</div>{% endfor %}
"""

ERRORS = """
<h1>Errors</h1><p class="mute" style="margin:0">Errors of the last 7 days, with their logs. Each one was also mailed to you.</p>
<div class="card">{% for e in d.errors %}<details style="padding:6px 0;border-bottom:1px solid var(--line)"><summary><span class="bad">{{ when(e.time) }}</span> · {{ e.area }} · {{ e.message }}</summary>
<p class="mute">Video: {{ e.run }} · {{ e.story }}</p>{% if e.detail %}<pre>{{ e.detail }}</pre>{% endif %}</details>{% else %}<p class="mute">No errors.</p>{% endfor %}</div>
"""

SYSTEM = """
<h1>System</h1><p class="mute" style="margin:0">The machines that make the videos, and what they used.</p>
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
<div class="card"><h2>GitHub runs</h2><table><tr><th>Started (IST)</th><th>What it is doing</th><th>Result</th><th>Minutes</th></tr>
{% for r in d.runs %}<tr><td style="white-space:nowrap">{{ when(r.started) }}</td><td>{{ r.doing or r.event }}</td>
<td class="s-{{ r.conclusion or r.status }}">{% if r.url %}<a href="{{ r.url }}" rel="noreferrer">{{ r.conclusion or r.status }}</a>{% else %}{{ r.conclusion or r.status }}{% endif %}</td><td>{{ r.minutes }}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No runs yet.</td></tr>{% endfor %}</table></div>
"""

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 8090)))
