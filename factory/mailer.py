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
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "").strip()  # repo variable: the Render dashboard's address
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


def send(subject: str, body: str, account: dict = None, html: str = "", to: str = "") -> None:
    """Raises RuntimeError with a plain reason when the mail could not be sent. `to` defaults to the owner."""
    account = account or keys.first("email")
    sender, password = account.get("SMTP_EMAIL", "").strip(), account.get("SMTP_APP_PASSWORD", "").replace(" ", "")
    to = to or recipient()
    if not (sender and password):
        raise RuntimeError("Add a Gmail address and its app password under Settings -> API keys -> Gmail.")
    if not to:
        raise RuntimeError("Type the email address for alerts under Settings.")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, f"YT Video Generator <{sender}>", to
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")  # mail apps show this; the plain text is the fallback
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

    runs = _day_runs(day)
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
        if r.get("description"):
            lines.append("   Description: " + r["description"].replace("\n", " ")[:400])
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


def _day_runs(day: datetime) -> list:
    from . import autopilot
    start, end = day.timestamp(), (day + timedelta(days=1)).timestamp()
    return sorted((r for r in autopilot.history() if start <= r.get("slot_at", 0) < end and not r.get("test")
                   and (str(r.get("id", "")).isdigit() or str(r.get("id", "")).startswith("custom-"))),
                  key=lambda r: r["slot_at"])  # a skipped time stays in: it is not "missed"


def daily_html(day: datetime) -> str:
    """The same report as daily_text, laid out for a mail app. Every text from news or AI is escaped."""
    from html import escape
    from . import pipeline

    runs = _day_runs(day)
    planned = [t.strip() for t in str(config.settings().get("auto_news_times") or "").split(",") if t.strip()]
    now = datetime.now(IST)
    done = {datetime.fromtimestamp(r["slot_at"], IST).strftime("%H:%M") for r in runs}
    missed = [t for t in planned if t not in done and (day.date() < now.date() or t < now.strftime("%H:%M"))]
    up = sum(r.get("status") == "uploaded" for r in runs)
    bad = [r for r in runs if r.get("status") == "failed" or r.get("error")]
    counts = {p: sum(1 for r in runs if (r.get("links") or {}).get(p)) for p in pipeline.PLATFORMS}
    colour = {"uploaded": "#1f9d55", "failed": "#d64545"}
    ok = not bad and not missed and bool(runs)
    safe = lambda u: escape(u) if isinstance(u, str) and u.startswith(("https://", "http://")) else ""

    def tile(label, value, tint="#111827"):
        return (f'<td style="padding:10px 14px;background:#f3f4f6;border-radius:10px;text-align:center">'
                f'<div style="font-size:22px;font-weight:700;color:{tint}">{value}</div>'
                f'<div style="font-size:12px;color:#6b7280">{label}</div></td>')

    cards = []
    for r in runs:
        when = datetime.fromtimestamp(r["slot_at"], IST).strftime("%I:%M %p")
        status = r.get("status", "?")
        links = " &nbsp;·&nbsp; ".join(
            f'<a href="{safe(u)}" style="color:#2563eb;text-decoration:none;font-weight:600">{escape(pipeline.PLATFORMS.get(p, p))}</a>'
            for p, u in (r.get("links") or {}).items() if safe(u))
        desc = escape(r.get("description") or "").replace("\n", "<br>")
        cards.append(f"""
<div style="border:1px solid #e5e7eb;border-radius:12px;padding:14px 16px;margin:0 0 12px">
  <div style="font-size:13px;color:#6b7280">{when} IST
    <span style="float:right;color:{colour.get(status, '#b7791f')};font-weight:700;text-transform:uppercase">{escape(status)}</span></div>
  <div style="font-size:16px;font-weight:700;margin:6px 0;color:#111827">{escape(r.get('title') or r.get('story') or '(no story picked)')}</div>
  {f'<div style="font-size:12px;margin-bottom:6px"><span style="background:#eef2ff;color:#4338ca;padding:2px 8px;border-radius:999px">{escape(r["category"])}</span></div>' if r.get('category') else ''}
  {f'<div style="font-size:14px;color:#374151;margin:6px 0">{desc}</div>' if desc else ''}
  {f'<div style="font-size:12px;color:#6b7280;margin:6px 0">News story: {escape(r["story"])}</div>' if r.get('story') and r.get('story') != r.get('title') else ''}
  {f'<div style="font-size:12px;color:#6b7280;margin:6px 0">Why this story: {escape(r["why"])}</div>' if r.get('why') else ''}
  {f'<div style="margin-top:6px;font-size:13px;color:#b45309;font-weight:600">Uploaded late at {datetime.fromtimestamp(r["uploaded_at"], IST).strftime("%I:%M %p")} ({(r["uploaded_at"] - r["slot_at"]) / 60:.0f} min late{", rescued from its backup" if r.get("rescued") else ""})</div>' if r.get("uploaded_at") and r.get("links") and r["uploaded_at"] - r["slot_at"] > LATE_MIN * 60 else ''}
  <div style="margin-top:8px;font-size:14px">{links or '<span style="color:#6b7280">Not online</span>'}</div>
  {f'<div style="margin-top:8px;padding:8px 10px;background:#fef2f2;color:#b91c1c;border-radius:8px;font-size:13px">Problem: {escape(r["error"][:500])}</div>' if r.get('error') else ''}
</div>""")
    errors = [e for r in runs for e in (r.get("logs") or []) if e.get("level") == "error"]
    error_rows = "".join(
        f'<div style="margin:0 0 10px"><div style="font-size:13px;color:#b91c1c;font-weight:600">'
        f'{escape(datetime.fromtimestamp(e.get("time", 0), IST).strftime("%I:%M %p"))} · {escape(e.get("area", ""))}: '
        f'{escape(e.get("message", ""))}</div>'
        f'<pre style="white-space:pre-wrap;font-size:11px;background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;'
        f'padding:8px;margin:4px 0 0;color:#374151">{escape((e.get("detail") or "")[-1200:])}</pre></div>'
        for e in errors[:10])
    banner = ('<div style="background:#ecfdf5;color:#065f46;padding:10px 14px;border-radius:10px;font-weight:600">'
              'Everything worked today.</div>' if ok else
              '<div style="background:#fef2f2;color:#991b1b;padding:10px 14px;border-radius:10px;font-weight:600">'
              'Something needs attention: please fix the problems below.</div>')
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;background:#f3f4f6;font-family:Segoe UI,Arial,'Nirmala UI',sans-serif">
<div style="max-width:640px;margin:0 auto;padding:20px">
 <div style="background:#ffffff;border-radius:14px;padding:20px 22px">
  <div style="font-size:12px;color:#6b7280;letter-spacing:.5px;text-transform:uppercase">Daily report · India time</div>
  <div style="font-size:22px;font-weight:700;color:#111827;margin:4px 0 14px">{escape(day.strftime('%A, %d %B %Y'))}</div>
  {banner}
  <table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px;margin:12px 0">
   <tr>{tile('Planned', len(planned))}{tile('Made', sum(1 for r in runs if r.get('made')))}</tr>
   <tr>{tile('Uploaded', up, '#1f9d55')}{tile('Problems', len(bad), '#d64545' if bad else '#111827')}</tr></table>
  <div style="font-size:13px;color:#374151;margin-bottom:16px">
   {' &nbsp;·&nbsp; '.join(f'{escape(pipeline.PLATFORMS[p])}: <b>{n}</b>' for p, n in counts.items())}</div>
  <div style="font-size:15px;font-weight:700;color:#111827;margin:0 0 10px">Videos</div>
  {''.join(cards) or '<div style="color:#6b7280;margin-bottom:12px">No video was made today. Please check the dashboard and GitHub Actions.</div>'}
  {f'<div style="padding:10px 14px;background:#fffbeb;color:#92400e;border-radius:10px;font-size:13px;margin-bottom:12px">No video ran for: {escape(", ".join(missed))} (GitHub did not start the run in time).</div>' if missed else ''}
  {f'<div style="font-size:15px;font-weight:700;color:#111827;margin:16px 0 10px">Errors and logs</div>{error_rows}' if error_rows else ''}
  <div style="font-size:13px;color:#6b7280;margin-top:16px;border-top:1px solid #e5e7eb;padding-top:12px">
   Tomorrow's upload times (IST): <b>{escape(', '.join(planned))}</b><br>
   {f'Dashboard: <a href="{escape(DASHBOARD_URL)}" style="color:#2563eb">{escape(DASHBOARD_URL.split("//")[-1])}</a>' if DASHBOARD_URL.startswith("https://") else ''}</div>
 </div></div></body></html>"""


LATE_MIN = 10  # an upload this much after its time counts as late


def late_runs(day: datetime) -> list:
    """Videos that went online later than planned (a time you set on the dashboard counts as the plan)."""
    def late(r):
        planned = float(r.get("upload_at") or r["slot_at"])
        return r.get("uploaded_at") and r["uploaded_at"] - planned > LATE_MIN * 60
    return [r for r in _day_runs(day) if (r.get("remade") or late(r)) and not r.get("early")]


def late_mail(day: datetime) -> tuple:
    """(text, html) of the day's late uploads: planned time, real upload time, how late, and why."""
    from html import escape
    from . import pipeline

    rows_t, rows_h = [], []
    for r in late_runs(day):
        planned = datetime.fromtimestamp(r["slot_at"], IST).strftime("%I:%M %p")
        if r.get("uploaded_at") and r.get("links"):
            real = datetime.fromtimestamp(r["uploaded_at"], IST).strftime("%I:%M %p")
            late = f"{(r['uploaded_at'] - r['slot_at']) / 60:.0f} min late"
        else:
            real, late = "not online", "missed"
        why = ("its run stopped before the upload; the backup copy was uploaded by the checker" if r.get("rescued")
               else "its first run stopped; the video was made again" if r.get("remade")
               else "GitHub started the run late")
        if r.get("error"):
            why += f". Problem: {r['error'][:300]}"
        title = r.get("title") or r.get("story") or "(no title)"
        links = {pipeline.PLATFORMS.get(p, p): u for p, u in (r.get("links") or {}).items()}
        rows_t.append(f"- {title}\n  Planned {planned} -> uploaded {real} ({late})\n  Why: {why}\n"
                      + "".join(f"  {k}: {u}\n" for k, u in links.items()))
        link_html = " · ".join(f'<a href="{escape(u)}" style="color:#2563eb">{escape(k)}</a>' for k, u in links.items()
                               if u.startswith("https://"))
        rows_h.append(f"""<div style="border:1px solid #fde68a;background:#fffbeb;border-radius:12px;padding:12px 14px;margin:0 0 10px">
 <div style="font-weight:700;color:#111827">{escape(title)}</div>
 <div style="font-size:14px;margin:4px 0">Planned <b>{planned}</b> &rarr; uploaded <b>{escape(real)}</b>
  <span style="color:#b45309;font-weight:700">({escape(late)})</span></div>
 <div style="font-size:13px;color:#6b7280">Why: {escape(why)}</div>
 <div style="font-size:14px;margin-top:6px">{link_html}</div></div>""")
    head = f"Late uploads on {day.strftime('%A, %d %B %Y')} (India time)"
    text = head + "\n\n" + "\n".join(rows_t)
    html = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;background:#f3f4f6;font-family:Segoe UI,Arial,'Nirmala UI',sans-serif"><div style="max-width:640px;margin:0 auto;padding:20px">
<div style="background:#fff;border-radius:14px;padding:20px 22px">
<div style="font-size:12px;color:#6b7280;text-transform:uppercase">Late uploads · India time</div>
<div style="font-size:20px;font-weight:700;color:#111827;margin:4px 0 14px">{escape(day.strftime('%A, %d %B %Y'))}</div>
<div style="font-size:14px;color:#374151;margin-bottom:12px">These videos did not go online at their time. The checker found them and put them online later:</div>
{''.join(rows_h)}</div></div></body></html>"""
    return text, html


def send_channel_report(channel: str, day: datetime) -> bool:
    """A channel owner's own 9 PM mail (e.g. Neeraj's): each of the day's videos for that channel, planned time, status,
    link and any error. Sent to the address in the setting <channel>_email; nothing when it is empty."""
    from html import escape
    from . import autopilot
    to = str(config.settings().get(f"{channel}_email") or "").strip()
    if not to:
        return False
    runs = [r for r in _day_runs(day) if autopilot.channel_of(r) == channel]
    planned = sorted(t for t, f in _slot_channels().items() if f == channel)
    done = {datetime.fromtimestamp(r["slot_at"], IST).strftime("%H:%M") for r in runs}
    now = datetime.now(IST)
    missed = [t for t in planned if t not in done and (day.date() < now.date() or t < now.strftime("%H:%M"))]
    up = [r for r in runs if (r.get("links") or {}).get("youtube")]
    rows, lines = [], []
    for r in runs:
        when = datetime.fromtimestamp(r["slot_at"], IST).strftime("%I:%M %p")
        link = (r.get("links") or {}).get("youtube", "")
        state = "Online" if link else ("Failed" if r.get("status") == "failed" else str(r.get("status") or "?").capitalize())
        title = r.get("title") or r.get("story") or "(topic not picked yet)"
        color = "#0a7d2c" if link else ("#c00" if state == "Failed" else "#b45309")
        rows.append(f'<tr><td style="padding:8px;border-bottom:1px solid #eee;white-space:nowrap">{when}</td>'
                    f'<td style="padding:8px;border-bottom:1px solid #eee"><b>{escape(title)}</b>'
                    + (f'<br><a href="{escape(link)}">{escape(link)}</a>' if link else "")
                    + (f'<br><span style="color:#c00">{escape(str(r.get("error"))[:300])}</span>' if r.get("error") else "")
                    + f'</td><td style="padding:8px;border-bottom:1px solid #eee;color:{color};font-weight:700">{state}</td></tr>')
        lines.append(f"{when} | {state} | {title}" + (f"\n   {link}" if link else "") + (f"\n   Error: {r['error']}" if r.get("error") else ""))
    for t in missed:
        rows.append(f'<tr><td style="padding:8px;border-bottom:1px solid #eee">{t}</td><td style="padding:8px;border-bottom:1px solid #eee">'
                    f'Planned, but no video was made</td><td style="padding:8px;border-bottom:1px solid #eee;color:#c00;font-weight:700">Missed</td></tr>')
        lines.append(f"{t} | Missed | planned, but no video was made")
    head = f"{len(up)} of {max(len(planned), len(runs))} videos online today"
    html = f"""<div style="font-family:Segoe UI,Arial,sans-serif;max-width:640px">
<h2 style="margin:0 0 4px">Your channel today ({escape(day.strftime('%d %b %Y'))})</h2>
<p style="color:#555;margin:0 0 10px">{head}. Planned times: {escape(', '.join(planned) or 'none')} (India time).</p>
<table style="width:100%;border-collapse:collapse"><tr style="text-align:left;color:#666"><th style="padding:8px">Time</th>
<th style="padding:8px">Video</th><th style="padding:8px">Status</th></tr>{''.join(rows) or '<tr><td colspan=3 style="padding:8px">No video today.</td></tr>'}</table></div>"""
    send(f"Your YouTube videos today ({day.strftime('%d %b')}): {head}", head + "\n\n" + "\n".join(lines), html=html, to=to)
    return True


def _slot_channels() -> dict:
    """{"13:00": "neeraj", "17:00": "main", ...} from the slot_formats setting."""
    import re
    out = {}
    for part in str(config.settings().get("slot_formats") or "").split(","):
        found = re.fullmatch(r"\s*(\d{1,2}):(\d{2})=[^,]*", part)
        if found:
            out[f"{int(found[1]):02d}:{found[2]}"] = "neeraj" if "/neeraj" in part else ("global" if "/news" in part else "main")
    return out


def send_daily(force: bool = False) -> bool:
    """Sends the day's report once (a second start of the same report does nothing)."""
    from . import autopilot
    day = report_day()
    key = f"daily-{day.strftime('%Y-%m-%d')}"
    if not force and any(r.get("id") == key for r in autopilot.history()):
        return False
    text = daily_text(day)
    send(f"[Video server] Daily report {day.strftime('%d %b')}: "
         f"{text.split('Uploaded: ')[1].split()[0]} uploaded", text, html=daily_html(day))
    autopilot._save({"id": key, "slot_at": time.time(), "status_at": time.time()})
    try:
        send_channel_report("neeraj", day)
    except RuntimeError as exc:
        logs.add("mail", f"Neeraj's daily report could not be sent: {exc}", level="warning")
    if late_runs(day):  # a second mail, only on days with late uploads
        text, html = late_mail(day)
        send(f"[Video server] Late uploads {day.strftime('%d %b')}: {len(late_runs(day))} video(s)", text, html=html)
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
