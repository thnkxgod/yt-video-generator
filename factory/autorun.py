"""Command line for unattended runs (GitHub Actions, see .github/workflows/auto-news.yml).

    python -m factory.autorun setup          settings and YouTube sign-in from the GitHub secrets
    python -m factory.autorun slot 05:00     one news video, uploaded at 05:00 India time
    python -m factory.autorun slot 05:00 test    the same, but the video is only made, not uploaded
    python -m factory.autorun daily [now]    the day's report mail, once a day (or again with now)
    python -m factory.autorun status [now]   the status mail, when it is due (or now)
    python -m factory.autorun prune          removes run records older than 30 days
    python -m factory.autorun broken URL     mail that a GitHub run failed before the app could report it
"""
import base64
import json
import os
import sys
import time

from . import config, keys, logs, mailer


def setup() -> None:
    """Writes data/settings.json and data/youtube_token.json from the secrets, with the settings a server needs."""
    config.DATA.mkdir(parents=True, exist_ok=True)
    raw = os.environ.get("FACTORY_SETTINGS_B64", "").strip()
    if not raw:
        raise SystemExit("The FACTORY_SETTINGS_B64 secret is missing. Run tools/github_secrets.py on your PC.")
    data = json.loads(base64.b64decode(raw))
    token = os.environ.get("YOUTUBE_TOKEN_B64", "").strip()
    if token:
        (config.DATA / "youtube_token.json").write_bytes(base64.b64decode(token))
    config.write(data)
    has_hf = bool(keys.first("huggingface").get("CLOUD_HF_URL"))
    changes = {"render_mode": "huggingface" if has_hf else "local",  # the GitHub machine renders when no Space is set
               "motion": "off", "with_short": "off", "publish_mode": "review", "daily_auto_videos": 0}
    for env, key in (("NOTIFY_EMAIL", "notify_email"), ("AUTO_NEWS_TOPIC", "auto_news_topic"),
                     ("AUTO_NEWS_TIMES", "auto_news_times")):
        if os.environ.get(env, "").strip():
            changes[key] = os.environ[env].strip()
    config.save_settings(changes)
    print("Settings ready. Render:", changes["render_mode"], "| email to:", "set" if mailer.recipient() else "NOT SET")


def main(args: list) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if not args:
        print(__doc__)
        return 2
    command = args[0]
    if command == "setup":
        setup()
        return 0
    logs.on_error = mailer.on_error  # errors are mailed at the end of this run
    try:
        if command == "slot":
            from . import autopilot
            at = autopilot.slot_at(args[1])
            record = autopilot.run(at, upload="test" not in args[2:])
            print(json.dumps(record, ensure_ascii=False, indent=1))
            ok = record.get("status") in ("uploaded", "made (test, not uploaded)") and not record.get("error")
            return 0 if ok else 1
        if command == "status":
            if mailer.ready():
                mailer.send_status(force=len(args) > 1)
                print("Status mail checked.")
            else:
                print("Email is not set up; no status mail.")
            return 0
        if command == "daily":
            if mailer.ready():
                print("Daily report sent." if mailer.send_daily(force=len(args) > 1) else "Already sent today.")
            else:
                print("Email is not set up; no daily report.")
            return 0
        if command == "prune":
            from . import autopilot
            print("Old records removed:", autopilot.prune())
            return 0
        if command == "broken":
            url = args[1] if len(args) > 1 else ""
            mailer.send("[Video server] Error, please fix it: the GitHub run failed",
                        "Something went wrong on the video server. Please fix it.\n\n"
                        "The GitHub run stopped before the app could make the video (for example while installing).\n"
                        f"Open the run to see the error log: {url}\n\nTime: {time.strftime('%d %b %Y %H:%M UTC', time.gmtime())}\n")
            return 0
        print(__doc__)
        return 2
    finally:
        mailer.flush()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
