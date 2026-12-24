"""Mails to the owner: every error (with its log), and a status report every few days.

Sent through a Gmail account with an app password (Settings -> API keys -> Gmail). A mail that cannot be sent is
only noted in the log as a warning, so a mail problem never stops video making and never mails about itself.
"""
from datetime import datetime, timedelta, timezone
import os
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage

from . import config, keys, logs, store

IST = timezone(timedelta(hours=5, minutes=30))
GAP_SEC = 10 * 60          # errors that come close together go out in one mail
_pending: list = []
_lock = threading.Lock()
_wake = threading.Event()


def _when(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, IST).strftime("%d %b %Y, %I:%M %p IST")


def recipient() -> str:
    return (config.settings().get("notify_email") or os.environ.get("NOTIFY_EMAIL") or
            keys.first("email").get("SMTP_EMAIL", "")).strip()


def ready() -> bool:
    account = keys.first("email")
    return bool(account.get("SMTP_EMAIL") and account.get("SMTP_APP_PASSWORD") and recipient())


def send(subject: str, body: str, account: dict = None) -> None:
    """Raises RuntimeError with a plain reason when the mail could not be sent."""
    account = account or keys.first("email")
    sender, password = account.get("SMTP_EMAIL", "").strip(), account.get("SMTP_APP_PASSWORD", "").replace(" ", "")
    to = recipient()
    if not (sender and password):
        raise RuntimeError("Add a Gmail address and its app password under Settings -> API keys -> Gmail.")
    if not to:
        raise RuntimeError("Type the email address for alerts under Settings.")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, f"YT Video Generator <{sender}>", to
    msg.set_content(body)
    errors = []
    for port in (465, 587):  # some hosts close one of the two
        try:
            if port == 465:
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as smtp:
                    smtp.login(sender, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.login(sender, password)
                    smtp.send_message(msg)
            return
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError("Gmail refused the login. Use an app password (Google Account -> Security -> "
                               "App passwords), not your normal password.")
        except (OSError, smtplib.SMTPException) as exc:
            errors.append(f"port {port}: {exc}")
    raise RuntimeError("Could not reach Gmail: " + "; ".join(errors))


def test(account: dict) -> dict:
    try:
        send("Test mail from YT Video Generator",
             "This is a test. Error alerts and status reports will come to this address.", account)
        return {"ok": True, "message": f"Test mail sent to {recipient()}."}
    except RuntimeError as exc:
        return {"ok": False, "message": str(exc)}


# ---- error alerts -------------------------------------------------------------------------------------------

def on_error(entry: dict) -> None:
    """Called by logs.add for every error. Only queues: the mail goes out from the mail thread."""
    if config.settings().get("notify_errors") != "on":
        return
    with _lock:
        _pending.append(entry)
    _wake.set()


def _job_text(job_id: str) -> str:
    job = store.get_job(job_id) if job_id else None
    if not job:
        return ""
    return (f"Video: {job.get('title') or job.get('topic')}\nVideo id: {job_id}\n"
            f"Stopped at: {job.get('progress', 0)}% - {job.get('message', '')}\n"
            + (f"Planned upload time: {_when(job['auto_slot_at'])}\n" if job.get("auto_slot_at") else ""))


def _send_errors() -> None:
    with _lock:
        batch = _pending[:20]
        del _pending[:]
    if not batch or not ready():
        return
    parts = []
    for n, e in enumerate(batch, 1):
        parts.append(f"--- Error {n} of {len(batch)} ---\nTime: {_when(e['time'])}\nWhere: {e['area']}\n"
                     f"What happened: {e['message']}\n{_job_text(e.get('job', ''))}"
                     + (f"\nError log:\n{e['detail']}\n" if e.get("detail") else ""))
    first = batch[0]["message"][:80]
    body = (f"Something went wrong on the video server. Please fix it.\n\n"
            f"Error: {first}\n\n"
            "Below is what happened, with the error log. You can paste this whole mail into Claude to get it fixed.\n"
            "The server keeps running and tries the next video at its time.\n\n"
            + "\n".join(parts) + f"\n--- Server ---\n{logs.context()}\n")
    try:
        send(f"[Video server] Error, please fix it: {first}", body)
    except RuntimeError as exc:
        logs.add("email", f"Error alert could not be sent: {exc}", level="warning")


# ---- status report ------------------------------------------------------------------------------------------

def status_text(since: float) -> str:
    from . import autopilot, pipeline  # both import this module

    runs = sorted((r for r in autopilot.history() if r.get("slot_at", 0) >= since and str(r.get("id", "")).isdigit()
                   and not r.get("test")),
                  key=lambda r: r["slot_at"])
    up = [r for r in runs if r.get("status") == "uploaded"]
    bad = [r for r in runs if r.get("status") == "failed" or r.get("error")]
    lines = [f"Status report: {_when(since)} to {_when(time.time())}\n",
             f"Auto news videos: {len(runs)}   Uploaded: {len(up)}   With problems: {len(bad)}\n"]
    for r in runs:
        links = "\n    ".join(f"{pipeline.PLATFORMS.get(p, p)}: {url}" for p, url in (r.get("links") or {}).items())
        lines.append(f"- {r.get('slot')} | {r.get('status')} | {r.get('title') or r.get('story') or '(no story)'}"
                     + (f"\n    {links}" if links else "") + (f"\n    Problem: {r['error'][:300]}" if r.get("error") else ""))
    if not runs:
        lines.append("No auto news video ran in this time. If auto videos are meant to be on, please check the server.")
    s = config.settings()
    lines.append(f"\nTimes (IST): {s['auto_news_times']}" + (f", topic: {s['auto_news_topic']}" if s["auto_news_topic"] else ", top news"))
    nxt = autopilot.next_slot()
    if nxt:
        lines.append(f"Next video goes online: {_when(nxt)}")
    lines.append("Uploads connected: " + ", ".join(f"{pipeline.PLATFORMS[p]} {'yes' if ok else 'NO'}"
                                                   for p, ok in pipeline.connected().items()))
    lines.append("\nSomething needs attention: please fix the problems above." if bad or not runs
                 else "\nEverything is working.")
    return "\n".join(lines)


def status_due() -> float:
    """The start of the period to report on, or 0 when no report is due yet."""
    every = float(config.settings().get("status_every_days") or 0)
    if every <= 0:
        return 0.0
    from . import autopilot
    last = max([0.0] + [r.get("status_at", 0.0) for r in autopilot.history() if r.get("id") == "status"])
    if not last:
        return time.time() - every * 86400
    return last if time.time() - last >= every * 86400 - 1800 else 0.0


def send_status(force: bool = False) -> None:
    """Sends the report when it is due (or now with force), and remembers when it went."""
    from . import autopilot
    since = status_due() or (time.time() - 2 * 86400 if force else 0)
    if not since:
        return
    send(f"[Video server] Status report, {datetime.now(IST).strftime('%d %b %Y')}", status_text(since))
    autopilot._save({"id": "status", "status_at": time.time(), "slot_at": time.time()})


def report_day(now: float = None) -> datetime:
    """The India day a daily report is about: today, or yesterday when GitHub started the report after midnight."""
    now = datetime.fromtimestamp(now or time.time(), IST)
    if now.hour < 12:
        now -= timedelta(days=1)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def daily_text(day: datetime) -> str:
    """The day's report: every video, its topic, where it went online, and what went wrong."""
    from . import autopilot, pipeline  # both import this module

    start, end = day.timestamp(), (day + timedelta(days=1)).timestamp()
    runs = sorted((r for r in autopilot.history() if start <= r.get("slot_at", 0) < end and not r.get("test")
                   and str(r.get("id", "")).isdigit()), key=lambda r: r["slot_at"])
    planned = [t for t in str(config.settings().get("auto_news_times") or "").split(",") if t.strip()]
    made = [r for r in runs if r.get("made")]
    up = [r for r in runs if r.get("status") == "uploaded"]
    counts = {p: sum(1 for r in runs if (r.get("links") or {}).get(p)) for p in pipeline.PLATFORMS}
    lines = [f"Daily report for {day.strftime('%A, %d %B %Y')} (India time)", "",
             f"Planned: {len(planned)}   Made: {len(made)}   Uploaded: {len(up)}   Problems: "
             f"{sum(1 for r in runs if r.get('status') == 'failed' or r.get('error'))}",
             "Uploads: " + ", ".join(f"{pipeline.PLATFORMS[p]} {n}" for p, n in counts.items()), ""]
    done_slots = {datetime.fromtimestamp(r["slot_at"], IST).strftime("%H:%M") for r in runs}
    for n, r in enumerate(runs, 1):
        when = datetime.fromtimestamp(r["slot_at"], IST).strftime("%I:%M %p")
        lines.append(f"{n}. {when} | {r.get('status', '?')} | {r.get('title') or r.get('story') or '(no story picked)'}")
        if r.get("category"):
            lines.append(f"   Category: {r['category']}")
        if r.get("story") and r.get("story") != r.get("title"):
            lines.append(f"   News story: {r['story']}")
        for p, url in (r.get("links") or {}).items():
            lines.append(f"   {pipeline.PLATFORMS.get(p, p)}: {url}")
        if r.get("error"):
            lines.append(f"   Problem: {r['error'][:400]}")
        lines.append("")
    now = datetime.now(IST)
    # a time counts as missed once it is over (the report normally runs at 21:00, after the last one)
    missed = [t.strip() for t in planned if t.strip() not in done_slots
              and (day.date() < now.date() or t.strip() < now.strftime("%H:%M"))]
    if missed:
        lines.append("No video ran for: " + ", ".join(missed) + " (GitHub did not start the run in time).")
    if not runs:
        lines.append("No video was made today. Please check the dashboard and the GitHub Actions page.")
    lines += ["", "Tomorrow's times (IST): " + ", ".join(t.strip() for t in planned)]
    bad = [r for r in runs if r.get("status") == "failed" or r.get("error")]
    lines.append("\nSomething needs attention: please fix the problems above." if bad or not runs or missed
                 else "\nEverything worked today.")
    return "\n".join(lines)


def send_daily(force: bool = False) -> bool:
    """Sends the day's report once (a second start of the same report does nothing)."""
    from . import autopilot
    day = report_day()
    key = f"daily-{day.strftime('%Y-%m-%d')}"
    if not force and any(r.get("id") == key for r in autopilot.history()):
        return False
    text = daily_text(day)
    send(f"[Video server] Daily report {day.strftime('%d %b')}: "
         f"{text.split('Uploaded: ')[1].split()[0]} uploaded", text)
    autopilot._save({"id": key, "slot_at": time.time(), "status_at": time.time()})
    return True


def flush() -> None:
    """Sends waiting error alerts now (a GitHub run ends right after, so it cannot wait for the mail thread)."""
    _send_errors()


def _send_status() -> None:
    if ready():
        try:
            send_status()
        except RuntimeError as exc:
            logs.add("email", f"Status report could not be sent: {exc}", level="warning")


def _loop() -> None:
    while True:
        _wake.wait(timeout=300)
        if _wake.is_set():
            _wake.clear()
            time.sleep(GAP_SEC if not config.SERVER else 60)  # let the errors of one failure arrive together
        try:
            _send_errors()
            _send_status()
        except Exception as exc:  # the mail thread must never die
            logs.add("email", f"Mail thread problem: {exc}", level="warning")


def start() -> None:
    logs.on_error = on_error
    threading.Thread(target=_loop, daemon=True).start()
