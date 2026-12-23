"""The next good times to upload a finished video. Only shows times: it never uploads or schedules anything.

The times themselves are in upload_times.json, next to run.py.

python -m factory.upload_times          -> both formats
python -m factory.upload_times short    -> Short / Reel
python -m factory.upload_times long     -> long video
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

FILE = Path(__file__).resolve().parent.parent / "upload_times.json"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
LAST_CALL = timedelta(minutes=15)  # a window about to close leaves no time to upload
WINDOW = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")
OFFSET = re.compile(r"([+-])(0\d|1[0-4]):([0-5]\d)")


def load() -> dict:
    """The schedule file, checked, so that a typing mistake is named instead of giving a wrong time."""
    try:
        plan = json.loads(FILE.read_text(encoding="utf-8-sig"))  # Notepad may add a byte order mark
    except OSError:
        raise RuntimeError(f"{FILE.name} is missing.")
    except ValueError as exc:
        raise RuntimeError(f"{FILE.name} has a typing mistake: {exc}")
    try:
        if not OFFSET.fullmatch(plan["timezone"]["utc_offset"]):
            raise RuntimeError(f'{FILE.name}: utc_offset must look like "+05:30".')
        plan["timezone"]["name"], plan["short_max_seconds"] + 0
        for row in plan["schedule"]:
            row["platform"], row["name"]
            if row["format"] not in ("short", "long", "both"):
                raise RuntimeError(f'{FILE.name}: format of {row["name"]} must be "short", "long" or "both".')
            for day, windows in row["windows"].items():
                if day not in DAYS:
                    raise RuntimeError(f"{FILE.name}: '{day}' is not a day. Use {', '.join(DAYS)}.")
                for text in windows if isinstance(windows, list) else [windows]:
                    if not (isinstance(windows, list) and WINDOW.fullmatch(str(text))):
                        raise RuntimeError(f'{FILE.name}: {row["name"]}, {day}: "{text}" must look like ["18:00-21:00"].')
    except (KeyError, TypeError, AttributeError) as exc:
        raise RuntimeError(f"{FILE.name}: something is missing or in the wrong place ({exc}).")
    return plan


def format_of(aspect: str, seconds: float, limit: float = 180) -> str:
    """YouTube's rule: up to three minutes and not wider than tall is a Short; everything else is a long video."""
    width, height = (int(n) for n in (aspect or "9:16").split(":"))
    return "short" if width <= height and (seconds or 0) <= limit else "long"


def _zone(plan: dict) -> timezone:
    sign, hours, minutes = OFFSET.fullmatch(plan["timezone"]["utc_offset"]).groups()
    shift = timedelta(hours=int(hours), minutes=int(minutes))
    return timezone(-shift if sign == "-" else shift)


def _windows(row: dict, now: datetime) -> list:
    """(start, end) of every window still open or to come, soonest first."""
    found = []
    for ahead in range(-1, 15):  # from yesterday, whose window may run past midnight
        date = now.date() + timedelta(days=ahead)
        for text in row["windows"].get(DAYS[date.weekday()], []):
            a, b, c, d = (int(n) for n in WINDOW.fullmatch(text).groups())
            start = datetime(date.year, date.month, date.day, a, b, tzinfo=now.tzinfo)
            end = start.replace(hour=c, minute=d)
            if end <= start:
                end += timedelta(days=1)
            if end - now >= LAST_CALL:
                found.append((start, end))
    return sorted(found)


def _clock(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def _say(start: datetime, end: datetime, now: datetime) -> str:
    if start <= now:
        return f"Now, until {_clock(end)}"
    days = (start.date() - now.date()).days
    day = {0: "Today, ", 1: "Tomorrow, "}.get(days, "") + f"{DAYS[start.weekday()]} {start.day} {start:%b}"
    return f"{day}, {_clock(start)} - {_clock(end)}"


def best(kind: str, now: datetime = None, plan: dict = None) -> list:
    """For each platform that suits this format: the next window, and the one after it."""
    plan = plan or load()
    now = (now or datetime.now(timezone.utc)).astimezone(_zone(plan))
    out = []
    for row in plan["schedule"]:
        if row["format"] in (kind, "both"):
            windows = _windows(row, now)[:2]
            if windows:
                out.append({"platform": row["platform"], "name": row["name"], "now": windows[0][0] <= now,
                            "next": _say(*windows[0], now), "then": _say(*windows[1], now) if windows[1:] else "",
                            "start": windows[0][0].isoformat()})
    return out


def overview() -> dict:
    """What the web page needs. A broken schedule file becomes a message, never an error on the page."""
    try:
        plan = load()
        return {"zone": plan["timezone"]["name"], "checked": plan.get("date_checked", ""),
                "limit": plan["short_max_seconds"], "short": best("short", plan=plan), "long": best("long", plan=plan)}
    except RuntimeError as exc:
        return {"error": str(exc)}


def text(kind: str, now: datetime = None) -> str:
    """The times as plain lines, for the terminal. Never raises: the video matters more than this."""
    try:
        plan = load()
        rows = best(kind, now, plan)
        wide = max((len(r["name"]) for r in rows), default=0)
        wide_next = max((len(r["next"]) for r in rows), default=0)
        lines = [f"Best time to upload this {'Short' if kind == 'short' else 'long video'} - {plan['timezone']['name']} time"]
        lines += [f"  {r['name']:<{wide}}  {r['next']:<{wide_next}}" + (f"  (or {r['then']})" if r["then"] else "") for r in rows]
        if not rows:
            lines.append(f"  No times are set for this format in {FILE.name}.")
        return "\n".join(lines + [f"  General research checked {plan.get('date_checked', '?')}. Change times in {FILE}"])
    except Exception as exc:
        return f"Upload times could not be shown: {exc}"


def text_for(aspect: str, seconds: float) -> str:
    try:
        return text(format_of(aspect, seconds, load()["short_max_seconds"]))
    except Exception as exc:
        return f"Upload times could not be shown: {exc}"


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    asked = [a.lower() for a in sys.argv[1:]] or ["short", "long"]
    if set(asked) - {"short", "long"}:
        sys.exit("Use: python -m factory.upload_times [short|long]")
    try:
        load()
    except RuntimeError as exc:
        sys.exit(str(exc))
    print("\n\n".join(text(kind) for kind in asked))
