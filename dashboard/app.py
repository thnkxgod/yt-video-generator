"""Read-only dashboard for the auto news videos, made to run on Render's free plan (see render.yaml).

It stores nothing: every page is built from the GitHub repo (the run records in the autopilot-data branch and the
Actions runs), kept in memory for a minute or two only. Password protected with DASHBOARD_PASSWORD.
"""
from datetime import datetime, timedelta, timezone
import base64
import hmac
import json
import os
import platform
import re
import threading
import time
from urllib.parse import urlparse

import requests
from flask import Flask, Response, jsonify, redirect, render_template_string, request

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
    return {"times": parse_times(times) if times else parse_times(DEFAULT_TIMES), "topic": topic, "mode": mode,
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
                       if str(r.get("id", "")).isdigit() or str(r.get("id", "")).startswith("test-")]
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


@app.before_request
def guard():
    if request.path == "/healthz":
        return None
    if not PASSWORD:
        return Response("Set DASHBOARD_PASSWORD in Render's environment settings to open the dashboard.", 503)
    auth = request.authorization
    if not (auth and hmac.compare_digest(str(auth.password or ""), PASSWORD)):
        return Response("Password needed.", 401, {"WWW-Authenticate": 'Basic realm="News videos dashboard"'})
    return None


@app.get("/settings")
def settings_page():
    return render_template_string(SETTINGS_PAGE, s=settings(), saved=request.args.get("saved"), error="", repo=REPO,
                                  max_times=MAX_TIMES, cleaned=request.args.get("cleaned", ""))


@app.post("/settings")
def save_settings():
    # the form must come from this dashboard, not from another site in the same browser
    origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
    if urlparse(origin).netloc != request.host:
        return Response("Refused: the request did not come from this dashboard.", 403)
    times = parse_times(" ".join(request.form.getlist("time")))
    mode = "categories" if request.form.get("mode") == "categories" else "random"
    cats = clean_categories(request.form.get("categories"))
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
    elif len([c for c in str(request.form.get("categories") or "").split(",") if c.strip()]) > MAX_CATEGORIES:
        error = f"At most {MAX_CATEGORIES} categories."
    elif len(times) > MAX_TIMES:
        error = f"At most {MAX_TIMES} videos a day."
    else:
        try:
            _set_variable("AUTO_NEWS_TIMES", ",".join(times))
            _set_variable("AUTO_NEWS_MODE", mode)
            _set_variable("AUTO_NEWS_CATEGORIES", cats)  # kept while Random is chosen
            _set_variable("AUTO_NEWS_TOPIC", topic)
            _set_variable("AUTO_NEWS_LEAD_HOURS", str(lead))
            _set_variable("AUTO_NEWS_KEEP_DAYS", str(keep))
            with _lock:
                _cache["at"] = 0  # the next page shows the new schedule
            return redirect("/settings?saved=1", 303)
        except (RuntimeError, requests.RequestException) as exc:
            error = str(exc)
    return render_template_string(SETTINGS_PAGE, s={"times": times, "topic": topic, "mode": mode, "categories": cats,
                                                    "lead": lead, "keep": keep, "editable": bool(TOKEN), "read_ok": True},
                                  saved="", error=error, repo=REPO, max_times=MAX_TIMES), 400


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


@app.get("/")
def home():
    d = data()
    return render_template_string(PAGE, d=d, when=_when, safe=_safe, PLATFORMS=PLATFORMS, repo=REPO, json=json)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="120"><title>News videos · {{ d.health }}</title>
<style>
:root{--bg:#0f1117;--card:#181b24;--line:#2a2f3d;--text:#e6e8ee;--mute:#9aa1b2;--green:#2fbf71;--yellow:#e6b422;--red:#e5484d;--grey:#6b7280;--accent:#7aa2ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,'Nirmala UI',sans-serif}
main{max-width:1180px;margin:auto;padding:20px}h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 10px}
.grid{display:grid;gap:14px;grid-template-columns:repeat(auto-fit,minmax(260px,1fr))}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-top:14px}
.mute{color:var(--mute)}.dot{display:inline-block;width:12px;height:12px;border-radius:50%;margin-right:8px;vertical-align:-1px}
.green{background:var(--green)}.yellow{background:var(--yellow)}.red{background:var(--red)}.grey{background:var(--grey)}
.big{font-size:26px;font-weight:700}table{width:100%;border-collapse:collapse}td,th{padding:7px 6px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
th{color:var(--mute);font-weight:500}a{color:var(--accent)}.pill{padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line);white-space:nowrap}
.tag{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;border:1px solid}
.t-green{color:var(--green);border-color:var(--green)}.t-blue{color:var(--accent);border-color:var(--accent)}
.t-yellow{color:var(--yellow);border-color:var(--yellow)}.t-red{color:var(--red);border-color:var(--red)}.t-grey{color:var(--mute);border-color:var(--line)}
.s-uploaded,.s-success{color:var(--green)}.s-failed,.s-failure,.s-MISSED{color:var(--red)}.s-waiting,.s-making,.s-in_progress,.s-queued{color:var(--yellow)}
.bar{display:flex;height:18px;border-radius:6px;overflow:hidden;background:#222}.bar span{display:block;height:100%}
pre{white-space:pre-wrap;word-break:break-word;background:#0b0d12;border:1px solid var(--line);padding:8px;border-radius:8px;max-height:280px;overflow:auto;font-size:12px}
details summary{cursor:pointer}.kv td:first-child{color:var(--mute);width:48%}
</style></head><body><main>
<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
  <h1><span class="dot {{ d.health }}"></span>Auto news videos</h1>
  <span class="mute">{{ when(d.now) }} IST · refreshes every 2 min · <a href="/settings">Settings</a> · <a href="https://github.com/{{ repo }}/actions" rel="noreferrer">GitHub Actions</a></span>
</div>
<p class="mute" style="margin:6px 0 0">{{ d.why }}{% if d.next %} Next video goes online {{ when(d.next) }} IST.{% endif %}</p>
{% for p in d.problems %}<p class="s-failed">{{ p }}</p>{% endfor %}

<div class="grid">
  <div class="card"><h2>Last 7 days</h2><div class="big">{{ d.week.uploaded }} / {{ d.week.total }}</div>
    <div class="mute">uploaded · {{ d.week.failed }} failed{% if d.week.avg_make_min %} · {{ d.week.avg_make_min }} min to make on average{% endif %}</div>
    <div style="margin-top:8px">{% for p, n in d.week.platforms.items() %}<span class="pill">{{ PLATFORMS[p] }} {{ n }}</span> {% endfor %}</div></div>
  <div class="card"><h2>Today (IST) · {{ d.settings.times | length }} videos a day <a href="/settings" style="font-size:12px;font-weight:400">change</a></h2><table>{% for s in d.slots %}<tr><td>{{ s.time }}</td>
    <td><span class="tag t-{{ s.info.tone }}">{{ s.info.label }}</span>{% if s.info.detail %}<div class="mute" style="font-size:12px">{{ s.info.detail }}</div>{% endif %}</td><td>{% if s.rec %}{% for p, u in (s.rec.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a> {% endif %}{% endfor %}{% endif %}</td></tr>{% endfor %}</table></div>
  {% set m = d.latest.metrics if d.latest else None %}
  <div class="card"><h2>Last run's machine (GitHub)</h2>{% if m %}<table class="kv">
    <tr><td>Machine</td><td>{{ m.machine }} · {{ m.cpu_count }} CPUs</td></tr>
    <tr><td>CPU used</td><td>avg {{ m.cpu_avg_pct }}% · peak {{ m.cpu_peak_pct }}%</td></tr>
    <tr><td>Memory</td><td>peak {{ m.ram_peak_used_gb }} GB of {{ m.ram_total_gb }} GB</td></tr>
    <tr><td>App / tools peak</td><td>{{ m.app_peak_gb }} GB / {{ m.tools_peak_gb }} GB</td></tr>
    <tr><td>GPU</td><td>{{ m.gpu }}</td></tr><tr><td>Disk free</td><td>{{ m.disk_free_gb }} GB</td></tr>
    <tr><td>Run took</td><td>{{ (m.seconds / 60) | round(1) }} min ({{ d.latest.slot }})</td></tr></table>{% else %}<p class="mute">No run yet.</p>{% endif %}</div>
  {% set w = d.latest.render_worker if d.latest else None %}
  <div class="card"><h2>Render worker (Hugging Face)</h2>{% if w and w.used %}<table class="kv">
    <tr><td>Status</td><td class="{{ 's-success' if w.ok else 's-failed' }}">{{ 'ready' if w.ok else 'not ready' }}{% if w.error %}: {{ w.error }}{% endif %}</td></tr>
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
  <table style="margin-top:8px">{% for s in m.steps %}<tr><td><span class="dot" style="background:hsl({{ loop.index * 47 % 360 }},55%,52%)"></span>{{ s.name }}</td><td>{{ (s.seconds / 60) | round(1) }} min</td></tr>{% endfor %}</table></div>{% endif %}

<div class="card"><h2>Videos</h2><table><tr><th>Time (IST)</th><th>Video</th><th>Status</th><th>Links</th></tr>
{% for r in d.records %}<tr><td>{{ r.slot }}{% if r.test %} <span class="pill">test</span>{% endif %}</td>
<td>{{ r.title or r.story or '-' }}{% if r.why %}<div class="mute">Why this story: {{ r.why }}</div>{% endif %}
{% if safe(r.story_url) %}<div class="mute"><a href="{{ safe(r.story_url) }}" rel="noreferrer">{{ r.source or 'news source' }}</a></div>{% endif %}
{% if r.error %}<div class="s-failed">{{ r.error }}</div>{% endif %}</td>
<td><span class="tag t-{{ r.info.tone }}">{{ r.info.label }}</span><div class="mute" style="font-size:12px">{{ r.info.detail }}</div>{% if r.made and r.started %}<div class="mute">made in {{ ((r.made - r.started) / 60) | round(1) }} min</div>{% endif %}</td>
<td>{% for p, u in (r.links or {}).items() %}{% if safe(u) %}<a href="{{ safe(u) }}" rel="noreferrer">{{ PLATFORMS.get(p, p) }}</a><br>{% endif %}{% endfor %}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No videos yet.</td></tr>{% endfor %}</table></div>

<div class="card"><h2>Errors (last 7 days)</h2>{% for e in d.errors %}<details><summary><span class="s-failed">{{ when(e.time) }}</span> · {{ e.area }} · {{ e.message }}</summary>
<p class="mute">Video: {{ e.run }} · {{ e.story }}</p>{% if e.detail %}<pre>{{ e.detail }}</pre>{% endif %}</details>{% else %}<p class="mute">No errors.</p>{% endfor %}</div>

<div class="card"><h2>GitHub runs</h2><table><tr><th>Started (IST)</th><th>What it is doing</th><th>Result</th><th>Minutes</th></tr>
{% for r in d.runs %}<tr><td>{{ when(r.started) }}</td><td>{{ r.doing or r.event }}</td>
<td class="s-{{ r.conclusion or r.status }}">{% if r.url %}<a href="{{ r.url }}" rel="noreferrer">{{ r.conclusion or r.status }}</a>{% else %}{{ r.conclusion or r.status }}{% endif %}</td><td>{{ r.minutes }}</td></tr>
{% else %}<tr><td colspan="4" class="mute">No runs yet.</td></tr>{% endfor %}</table></div>
</main></body></html>"""

SETTINGS_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Settings · News videos</title>
<style>
:root{--bg:#0f1117;--card:#181b24;--line:#2a2f3d;--text:#e6e8ee;--mute:#9aa1b2;--green:#2fbf71;--red:#e5484d;--accent:#7aa2ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,'Nirmala UI',sans-serif}
main{max-width:640px;margin:auto;padding:20px}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-top:14px}
h1{font-size:20px;margin:0}h2{font-size:15px;margin:0 0 10px}.mute{color:var(--mute)}a{color:var(--accent)}
input{background:#0b0d12;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit}
input[type=time]{width:140px}select{background:#0b0d12;color:var(--text);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font:inherit}.opt{display:flex;gap:10px;align-items:flex-start;margin:10px 0;cursor:pointer}
.opt input{margin-top:5px}.chip{padding:4px 10px;font-size:13px;margin:0 4px 6px 0;border-radius:999px}.row{display:flex;gap:8px;align-items:center;margin:6px 0}
button{background:var(--accent);color:#0b0d12;border:0;border-radius:8px;padding:9px 16px;font:600 14px system-ui;cursor:pointer}
button.alt{background:transparent;color:var(--text);border:1px solid var(--line);font-weight:400}.ok{color:var(--green)}.bad{color:var(--red)}
</style></head><body><main>
<div style="display:flex;justify-content:space-between;align-items:center"><h1>Settings</h1><a href="/">Back to dashboard</a></div>
{% if saved %}<p class="ok">Saved. GitHub uses the new settings from its next check (within 15 minutes).</p>{% endif %}
{% if cleaned == '1' %}<p class="ok">Clean-up started on GitHub: old data is gone in about 2 minutes.</p>
{% elif cleaned %}<p class="bad">The clean-up could not be started ({{ cleaned }}). The GITHUB_TOKEN needs "Actions: Read and write".</p>{% endif %}
{% if error %}<p class="bad">{{ error }}</p>{% endif %}
{% if not s.read_ok %}<p class="bad">The saved schedule could not be read from GitHub; showing the default.
{% if s.why %}<br>Reason: {{ s.why }}{% endif %}</p>{% endif %}
<form method="post" class="card">
  <h2>Videos a day: <span id="count">{{ s.times | length }}</span></h2>
  <p class="mute">One video goes online at each time, India time (IST), on YouTube, Facebook and Instagram.
  Making starts up to 90 minutes before, so leave at least 20 minutes between two times.</p>
  <div id="times">{% for t in s.times %}<div class="row"><input type="time" name="time" value="{{ t }}" required>
  <button type="button" class="alt" onclick="drop(this)" aria-label="Remove {{ t }}">Remove</button></div>{% endfor %}</div>
  <button type="button" class="alt" onclick="add()" style="margin-top:6px">+ Add a time</button>
  <h2 style="margin-top:18px">Which news</h2>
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
 document.getElementById('cats').style.opacity=on?1:.6}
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
</main></body></html>"""

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 8090)))
