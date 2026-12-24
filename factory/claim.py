"""Which India time a GitHub run is for, and whether another run already took it. Standard library only, so it
can run before anything is installed.

    python -m factory.claim 05:00      prints "go" and writes the claim, or prints "skip"

GitHub starts scheduled runs late, sometimes by hours, so every time has two runs (about 3 hours and 1 hour early).
The first one to start claims the time in the run history; the other one sees the claim and stops.
"""
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import time
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))  # India has no summer time, so a fixed offset is exact
CLAIM_HOURS = 8  # a claim older than this is from a run that died: the time is free again


def nearest(hhmm: str, now: float = None) -> float:
    """The moment of this IST time nearest to now: yesterday's, today's or tomorrow's. A run that starts early
    belongs to the coming time; one that GitHub started hours late still belongs to the time just passed, and so
    uploads at once instead of waiting a whole day."""
    now = now or time.time()
    hour, minute = (int(x) for x in hhmm.split(":"))
    today = datetime.fromtimestamp(now, IST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return min(((today + timedelta(days=d)).timestamp() for d in (-1, 0, 1)), key=lambda t: abs(t - now))


def taken(folder: Path, at: float) -> bool:
    path = folder / f"{int(at)}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if record.get("status") == "uploaded":
        return True
    return time.time() - record.get("started", 0) < CLAIM_HOURS * 3600 and record.get("status") != "failed"


def main(args: list) -> int:
    folder = Path(os.environ.get("AUTOPILOT_DIR") or "autopilot-data/runs")
    at = nearest(args[0])
    if taken(folder, at):
        print("skip")
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    when = datetime.fromtimestamp(at, IST).strftime("%d %b %H:%M IST")
    (folder / f"{int(at)}.json").write_text(json.dumps({
        "id": f"{int(at)}", "slot_at": at, "slot": when, "started": time.time(), "status": "claimed",
        "run": os.environ.get("GITHUB_RUN_ID", "")}, indent=1), encoding="utf-8")
    print("go")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
