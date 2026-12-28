"""Which India time a GitHub run is for, and whether another run already took it. Standard library only, so it
can run before anything is installed.

    python -m factory.claim 05:00                  prints "go" and writes the claim, or prints "skip"
    python -m factory.claim next "05:00,17:00"     first a finished video whose run died before its time:
                                                   prints "rescue ID" (factory.autorun rescue uploads it);
                                                   else the next time that is due and free: "go HH:MM", or "skip"

A small check runs every 15 minutes. A time is due from lead_min() minutes before it until LATE_MIN after it (GitHub
sometimes starts runs late). The first check that finds it free claims it in the run history and makes its video;
later checks see the claim and stop at once.
"""
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))  # India has no summer time, so a fixed offset is exact
CLAIM_HOURS = 8  # a claim older than this is from a run that died: the time is free again
# How early the video is made and then held: from the repo variable AUTO_NEWS_LEAD_HOURS (1 to 5, default 2).
# GitHub stops a run after 6 hours, so 5 hours of holding plus about 25 minutes of making is the most it allows.
# Early making also means a late GitHub start no longer makes the video late. The news is then a few hours old.
MAX_LEAD_MIN = 300


def video_mode() -> bool:
    if os.environ.get("VIDEO_MODE_FEATURE", "").strip().lower() != "on":  # the feature is switched off for now
        return False
    return os.environ.get("AUTO_VISUAL_MODE", "").strip() == "video"


def video_per_day() -> int:
    try:
        return min(4, max(1, int(os.environ.get("AUTO_VIDEO_PER_DAY") or 1)))
    except ValueError:
        return 1


def lead_min() -> int:
    try:
        hours = float(os.environ.get("AUTO_NEWS_LEAD_HOURS") or 2)
    except ValueError:
        hours = 2
    if video_mode():  # AI clips on Kaggle take about an hour more
        hours = max(hours, 3.5)
    return int(min(MAX_LEAD_MIN, max(60, hours * 60)))
LATE_MIN = 120   # a time missed by more than this is skipped (the next one comes soon)


def nearest(hhmm: str, now: float = None) -> float:
    """The moment of this IST time nearest to now: yesterday's, today's or tomorrow's. A run that starts early
    belongs to the coming time; one that GitHub started hours late still belongs to the time just passed, and so
    uploads at once instead of waiting a whole day."""
    now = now or time.time()
    hour, minute = (int(x) for x in hhmm.split(":"))
    today = datetime.fromtimestamp(now, IST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return min(((today + timedelta(days=d)).timestamp() for d in (-1, 0, 1)), key=lambda t: abs(t - now))


ACTIVE = ("claimed", "making", "made", "waiting", "rescuing")


def _alive(run_id) -> bool:
    """Whether the GitHub run that holds a video is still going. Unknown counts as alive (never take a video twice)."""
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not (run_id and token and repo):
        return True
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}",
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.loads(res.read()).get("status") != "completed"
    except urllib.error.HTTPError as exc:
        return exc.code != 404  # a deleted run is gone for sure
    except (OSError, ValueError):
        return True


def _record(folder: Path, record_id: str) -> dict:
    try:
        return json.loads((folder / f"{record_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _dead(record: dict) -> bool:
    """The run that had this video ended (or is far too old) without putting it online."""
    if time.time() - record.get("started", 0) > CLAIM_HOURS * 3600:
        return True
    run = record.get("rescue_run") if record.get("status") == "rescuing" else record.get("run")
    if not run and time.time() > float(record.get("upload_at") or record.get("slot_at", 0)) + 45 * 60:
        return True  # no run number to ask (older records): 45 minutes past its time and still not online
    return not _alive(run)


def taken(folder: Path, at: float) -> bool:
    """True when this time needs no new video: it is online, or a live run has it, or a backup will be rescued."""
    record = _record(folder, str(int(at)))
    if not record or record.get("status") == "failed":
        return False
    if record.get("status") == "uploaded" or record.get("status") not in ACTIVE:
        return True
    if not _dead(record):
        return True
    # the run died: a finished video with a backup copy is rescued (see stuck); anything else is made again
    return bool(record.get("backup")) and record.get("status") in ("made", "waiting", "rescuing")


def stuck(folder: Path, now: float = None) -> str:
    """A finished video whose time has come but whose run died before uploading it, or ""."""
    now = now or time.time()
    for path in sorted(folder.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        due = float(record.get("upload_at") or record.get("slot_at", 0))
        rid = str(record.get("id", ""))
        if not ((rid.isdigit() or rid.startswith("custom-")) and record.get("backup") and now - 86400 < due):
            continue
        if (not record.get("links") and record.get("status") in ("made", "waiting", "rescuing")
                and due <= now and _dead(record)):
            return record["id"]  # its run died before uploading it
        if record.get("status") == "scheduled" and record.get("later") and due <= now + 16 * 60 and _dead(record):
            return record["id"]  # Instagram's turn: taken a little early, then posted at its exact time
    return ""


def times(text: str) -> list:
    out = []
    for part in str(text or "").replace(" ", ",").split(","):
        bits = part.strip().split(":")
        if len(bits) == 2 and bits[0].isdigit() and bits[1].isdigit() and int(bits[0]) < 24 and int(bits[1]) < 60:
            out.append(f"{int(bits[0]):02d}:{int(bits[1]):02d}")
    out = sorted(set(out))
    # video mode makes fewer videos (each takes about an hour of Kaggle's free GPU): the first ones of the day only
    return out[:video_per_day()] if video_mode() else out


def due(folder: Path, text: str, now: float = None) -> str:
    """The earliest time in the list that is due now and not yet claimed, or ""."""
    now = now or time.time()
    found = []
    for hhmm in times(text):
        at = nearest(hhmm, now)
        if at - lead_min() * 60 <= now <= at + LATE_MIN * 60 and not taken(folder, at):
            found.append((at, hhmm))
    return min(found)[1] if found else ""


def main(args: list) -> int:
    folder = Path(os.environ.get("AUTOPILOT_DIR") or "autopilot-data/runs")
    if args and args[0] == "custom":  # "Create" on the dashboard: in place of a scheduled time, or extra
        rid = args[1]
        record = _record(folder, rid)
        if record and (record.get("status") in ("uploaded", "scheduled") or (record.get("status") in ACTIVE and not _dead(record))):
            print("skip")
            return 0
        at = float(rid) if rid.isdigit() else time.time()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{rid}.json").write_text(json.dumps({
            "id": rid, "slot_at": at, "slot": datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST"),
            "started": time.time(), "status": "claimed", "kind": "custom", "run": os.environ.get("GITHUB_RUN_ID", "")},
            indent=1), encoding="utf-8")
        print(f"go {rid}")
        return 0
    if args and args[0] == "remove":  # "Delete" on the dashboard for a video already scheduled online
        record = _record(folder, args[1])
        print(f"remove {args[1]}" if record and record.get("status") != "deleted" else "skip")
        return 0
    if args and args[0] == "take":  # "Upload now" on the dashboard: this run uploads the finished video at once
        record = _record(folder, args[1])
        if not record or record.get("status") in ("uploaded", "deleted") or not record.get("backup"):
            print("skip")
            return 0
        record.update(status="rescuing", rescue_run=os.environ.get("GITHUB_RUN_ID", ""), started=time.time(),
                      early=time.time() < record.get("slot_at", 0))
        (folder / f"{args[1]}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"rescue {args[1]}")
        return 0
    if args and args[0] == "next":
        late = stuck(folder)
        if late:  # takes it over, so the next check does not rescue it again
            record = _record(folder, late)
            record.update(status="rescuing", rescue_run=os.environ.get("GITHUB_RUN_ID", ""), started=time.time())
            (folder / f"{late}.json").write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"rescue {late}")
            return 0
        hhmm = due(folder, args[1] if len(args) > 1 else "")
        if not hhmm:
            print("skip")
            return 0
        args = [hhmm]
    at = nearest(args[0])
    if taken(folder, at):
        print("skip")
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    when = datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST")
    before = _record(folder, str(int(at)))
    (folder / f"{int(at)}.json").write_text(json.dumps({
        "id": f"{int(at)}", "slot_at": at, "slot": when, "started": time.time(), "status": "claimed",
        "run": os.environ.get("GITHUB_RUN_ID", ""),
        **({"remade": True} if before.get("status") in ACTIVE else {})}, indent=1), encoding="utf-8")
    print(f"go {args[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
