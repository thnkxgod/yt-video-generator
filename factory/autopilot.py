"""Auto news videos: at every time in auto_news_times (India time) one video about a fresh news story goes online
on every connected platform (YouTube, Facebook, Instagram).

Runs in two ways:
  * GitHub Actions starts `python -m factory.autorun slot HH:MM` about an hour before each time (free, no PC needed).
  * The app on an always-on PC, with Settings -> Auto news videos on. Never use both: each would upload its own video.
Each video is made first, then held back and uploaded at its exact time.
"""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import threading
import time
import traceback
from pathlib import Path

from . import config, logs, news, pipeline, store

IST = timezone(timedelta(hours=5, minutes=30))  # India has no summer time, so a fixed offset is exact
KEEP_DAYS = 30
_lock = threading.Lock()


def times() -> list:
    """[(hour, minute)] from the setting, in order; badly typed entries are skipped."""
    out = []
    for part in re.split(r"[,\s]+", str(config.settings().get("auto_news_times") or "")):
        found = re.fullmatch(r"(\d{1,2})[:.](\d{2})", part.strip())
        if found and int(found[1]) < 24 and int(found[2]) < 60:
            out.append((int(found[1]), int(found[2])))
    return sorted(set(out))


def slot_at(hhmm: str, now: float = None) -> float:
    """The moment of the given IST time that this run is for: today's, or tomorrow's when today's is long past.
    A run that starts late (GitHub sometimes starts scheduled runs late) still belongs to today's time."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    now = now or time.time()
    day = datetime.fromtimestamp(now, IST)
    at = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if at.timestamp() < now - 3 * 3600:
        at += timedelta(days=1)
    return at.timestamp()


def next_slot(now: float = None) -> float:
    now = now or time.time()
    found = [slot_at(f"{h:02d}:{m:02d}", now) for h, m in times()]
    upcoming = [t if t >= now else t + 86400 for t in found]
    return min(upcoming) if upcoming else 0.0


# ---- history: which stories were used, and how each video went -----------------------------------------------

def _history_dir() -> Path:
    """One small file per video, so runs at the same time (GitHub) never clash when they save."""
    return Path(os.environ.get("AUTOPILOT_DIR") or config.DATA / "autopilot")


def history() -> list:
    out = []
    for path in sorted(_history_dir().glob("*.json")):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    return out


def _save(record: dict) -> None:
    with _lock:
        folder = _history_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{record['id']}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        for path in folder.glob("*.json"):  # old records are dropped
            if path.stat().st_mtime < time.time() - KEEP_DAYS * 86400:
                path.unlink(missing_ok=True)


def _key(title: str) -> set:
    return {w for w in re.findall(r"\w{3,}", title.lower())}


def pick_story() -> dict:
    """The most important story of the moment that no recent auto video was about."""
    topic = str(config.settings().get("auto_news_topic") or "").strip()
    stories = news.top(topic, count=20)
    used = [_key(r.get("story", "")) for r in history() if r.get("slot_at", 0) > time.time() - 4 * 86400]

    def fresh(story) -> bool:
        words = _key(story["title"])
        # the same event is often told with other words: half the words shared means the same story
        return all(len(words & old) < 0.5 * max(1, min(len(words), len(old))) for old in used)

    choices = [s for s in stories if fresh(s)]
    if not choices:
        raise RuntimeError("Every news story found was already used by a recent auto video.")
    # a story with a direct link can be read in full and has photos; Google-only headlines come after
    choices.sort(key=lambda s: bool(s.get("headline_only")))
    return choices[0]


# ---- one video -------------------------------------------------------------------------------------------------

def run(at: float, hold: bool = True, upload: bool = True) -> dict:
    """Makes one news video and uploads it at `at` (or at once when that time has passed). Returns its record.
    With upload=False it is a test: the video is made but goes nowhere, and the story stays free for real use."""
    s = config.settings()
    record = {"id": f"{int(at)}", "slot_at": at, "slot": datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST"),
              "started": time.time(), "status": "making"}
    if not upload:
        record["id"] = f"test-{int(time.time())}"
    save = _save if upload else (lambda r: None)
    done = next((r for r in history() if r.get("id") == record["id"] and r.get("status") == "uploaded"), None)
    if done:
        return done  # a repeated start of the same time never uploads twice
    job_id = ""
    try:
        story = pick_story()
        record.update(story=story["title"], story_url=story.get("url", ""), source=story.get("source", ""))
        save(record)
        job_id = store.create_job(story["title"])["id"]
        record["job"] = job_id
        store.update_job(job_id, instructions="", aspect=s["aspect"], duration=s["duration_sec"], with_short=False,
                         motion=False, news=True, news_pick=story, auto=True, auto_slot_at=at)
        store.update_job(job_id, started=time.time())
        pipeline.build(job_id)
        job = store.get_job(job_id)
        record.update(title=job.get("title", ""), seconds=job.get("seconds"), made=time.time())
        record["video"] = str(config.JOBS / job_id / "video.mp4")
        if not upload:
            record["status"] = "made (test, not uploaded)"
            save(record)
            return record
        wait = at - 30 - time.time()
        if hold and wait > 0:
            record["status"] = "waiting"
            save(record)
            logs.add("autopilot", f"Video ready; uploading at {record['slot']}", level="info", job=job_id)
            time.sleep(wait)
        targets = [p for p, ok in pipeline.connected().items() if ok]
        if not targets:
            raise RuntimeError("No platform is connected, so the video could not be uploaded.")
        store.update_job(job_id, privacy=s.get("auto_news_privacy") or "public", publish_to=targets, publish_at=0.0)
        pipeline.publish(job_id)
        posts = pipeline.posts(store.get_job(job_id))
        record["links"] = {p: r["url"] for p, r in posts.items() if r.get("url")}
        failed = {p: r["error"] for p, r in posts.items() if r.get("error") and not r.get("url")}
        record["status"] = "uploaded" if record["links"] else "failed"
        if failed:
            record["error"] = "; ".join(f"{pipeline.PLATFORMS[p]}: {e}" for p, e in failed.items())
            logs.add("autopilot", f"Upload failed on {', '.join(pipeline.PLATFORMS[p] for p in failed)}",
                     record["error"], job=job_id)
    except Exception as exc:
        record.update(status="failed", error=str(exc)[:600])
        failed_job = store.get_job(job_id) if job_id else None
        step = f"Step: {failed_job.get('message')} ({failed_job.get('progress')}%)\n" if failed_job else ""
        logs.add("autopilot", f"Auto news video for {record['slot']} failed: {exc}",
                 f"Story: {record.get('story', '(none picked)')}\n{step}{traceback.format_exc()}", job=job_id)
        if job_id:
            store.update_job(job_id, status="failed", message=str(exc)[:600], error=str(exc)[:600])
    record["finished"] = time.time()
    save(record)
    return record


# ---- on an always-on PC ----------------------------------------------------------------------------------------

_running: set = set()


def tick() -> None:
    """Called every minute by the app. Starts each time's video `auto_news_lead_min` minutes ahead."""
    s = config.settings()
    if s.get("auto_news") != "on" or os.environ.get("AUTOPILOT_DIR"):
        return
    lead = max(15, int(s.get("auto_news_lead_min") or 60)) * 60
    now = time.time()
    tried = {r["id"] for r in history()}
    for hour, minute in times():
        at = slot_at(f"{hour:02d}:{minute:02d}", now)
        key = f"{int(at)}"
        if at - lead <= now <= at + 1800 and key not in tried and key not in _running:
            _running.add(key)

            def go(at=at, key=key):
                try:
                    run(at)
                finally:
                    _running.discard(key)

            threading.Thread(target=go, daemon=True).start()
