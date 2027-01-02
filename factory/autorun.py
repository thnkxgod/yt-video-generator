"""Command line for unattended runs (GitHub Actions, see .github/workflows/auto-news.yml).

    python -m factory.autorun setup          settings and YouTube sign-in from the GitHub secrets
    python -m factory.autorun slot 05:00     one news video, uploaded at 05:00 India time
    python -m factory.autorun slot 05:00 test    the same, but the video is only made, not uploaded
    python -m factory.autorun daily [now]    the day's report mail, once a day (or again with now)
    python -m factory.autorun status [now]   the status mail, when it is due (or now)
    python -m factory.autorun prune          removes run records older than AUTO_NEWS_KEEP_DAYS (default 3)
    python -m factory.autorun cleanup        the same, plus GitHub runs, logs and test videos that old
    python -m factory.autorun rescue ID      uploads now a finished video whose run died before its time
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
    neeraj = os.environ.get("YOUTUBE_TOKEN_NEERAJ_B64", "").strip()  # Neeraj's channel (the Neeraj tab)
    if neeraj:
        (config.DATA / "youtube_token_neeraj.json").write_bytes(base64.b64decode(neeraj))
    english = os.environ.get("YOUTUBE_TOKEN_EN_B64", "").strip()  # the English channel (Curious With Why Global)
    if english:
        (config.DATA / "youtube_token_en.json").write_bytes(base64.b64decode(english))
    config.write(data)
    has_hf = bool(keys.first("huggingface").get("CLOUD_HF_URL"))
    changes = {"render_mode": "huggingface" if has_hf else "local",  # the GitHub machine renders when no Space is set
               "motion": "off", "with_short": "off", "publish_mode": "review", "daily_auto_videos": 0}
    for env, key in (("NOTIFY_EMAIL", "notify_email"), ("AUTO_NEWS_TOPIC", "auto_news_topic"),
                     ("AUTO_NEWS_TIMES", "auto_news_times"), ("AUTO_CONTENT_CATEGORIES", "auto_content_categories")):
        if os.environ.get(env, "").strip():
            changes[key] = os.environ[env].strip()
    changes["auto_mode"] = "content" if os.environ.get("AUTO_NEWS_MODE", "").strip() == "content" else "news"
    try:  # video length chosen on the dashboard, 30 s to 2 min
        seconds = int(os.environ.get("AUTO_VIDEO_SECONDS", "") or 0)
        if 30 <= seconds <= 180:
            changes["duration_sec"] = seconds
    except ValueError:
        pass
    changes["make_mode"] = "video" if (config.video_mode_on() and os.environ.get("AUTO_VISUAL_MODE", "").strip() == "video") else "photo"
    changes["video_model"] = os.environ.get("AUTO_VIDEO_MODEL", "").strip() or "ltx"
    changes["video_gpu"] = "kaggle" if os.environ.get("AUTO_VIDEO_GPU", "").strip() == "kaggle" else "modal"
    try:
        changes["video_per_day"] = min(4, max(1, int(os.environ.get("AUTO_VIDEO_PER_DAY") or 1)))
    except ValueError:
        changes["video_per_day"] = 1
    changes["slot_formats"] = os.environ.get("AUTO_SLOT_FORMATS", "").strip()  # shape and length of each time
    changes["neeraj_categories"] = os.environ.get("NEERAJ_CATEGORIES", "").strip()
    changes["neeraj_email"] = os.environ.get("NEERAJ_EMAIL", "").strip()
    changes["neeraj_kind"] = "content" if os.environ.get("NEERAJ_KIND", "").strip() == "content" else "news"
    when = os.environ.get("AUTO_NEWS_WHEN", "").strip()
    changes["news_window"] = when if when in ("today", "upcoming") else "upcoming"  # only current news
    config.save_settings(changes)
    print("Settings ready. Render:", changes["render_mode"], "| email to:", "set" if mailer.recipient() else "NOT SET")


def cleanup_github(days: float) -> None:
    """Deletes this repo's finished Actions runs (with their logs) and artifacts older than `days`.
    Uploaded videos on YouTube, Facebook and Instagram are never touched."""
    import requests

    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not (token and repo):
        print("No GITHUB_TOKEN: GitHub runs and artifacts are left as they are.")
        return
    api = f"https://api.github.com/repos/{repo}"
    head = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    cutoff = time.time() - days * 86400
    when = lambda text: time.mktime(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    gone = {"runs": 0, "artifacts": 0}
    for page in range(1, 11):
        res = requests.get(f"{api}/actions/artifacts", headers=head, params={"per_page": 100, "page": page}, timeout=30)
        items = res.json().get("artifacts", []) if res.ok else []
        for item in items:
            if when(item["created_at"]) < cutoff and requests.delete(f"{api}/actions/artifacts/{item['id']}",
                                                                   headers=head, timeout=30).ok:
                gone["artifacts"] += 1
        if len(items) < 100:
            break
    for page in range(1, 11):
        res = requests.get(f"{api}/actions/runs", headers=head, params={"per_page": 100, "page": page,
                                                                        "status": "completed"}, timeout=30)
        items = res.json().get("workflow_runs", []) if res.ok else []
        old = [r for r in items if when(r["created_at"]) < cutoff]
        for run in old:
            if requests.delete(f"{api}/actions/runs/{run['id']}", headers=head, timeout=30).ok:
                gone["runs"] += 1
        if len(items) < 100:
            break
    print(f"Removed from GitHub (older than {days:g} days): {gone['runs']} runs with their logs, "
          f"{gone['artifacts']} test videos.")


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
            ok = record.get("status") in ("uploaded", "scheduled", "made (test, not uploaded)") and not record.get("error")
            return 0 if ok else 1
        if command == "status":
            if mailer.ready():
                mailer.send_status(force=len(args) > 1)
                print("Status mail checked.")
            else:
                print("Email is not set up; no status mail.")
            return 0
        if command == "custom":
            from . import autopilot
            spec = json.loads(os.environ.get("CUSTOM_JOB") or "{}")
            record = autopilot.run_custom(args[1], spec)
            print(json.dumps({k: record.get(k) for k in ("slot", "status", "title", "links", "error")}, ensure_ascii=False, indent=1))
            return 0 if record.get("status") in ("uploaded", "scheduled", "made") else 1
        if command == "remove":
            from . import autopilot
            record = autopilot.remove(args[1])
            print(json.dumps({k: record.get(k) for k in ("slot", "status", "stage", "links")}, ensure_ascii=False, indent=1))
            return 0
        if command == "rescue":
            from . import autopilot
            record = autopilot.rescue(args[1])
            print(json.dumps({k: record.get(k) for k in ("slot", "status", "title", "links", "error")}, ensure_ascii=False, indent=1))
            return 0 if record.get("status") == "uploaded" else 1
        if command == "daily":
            if mailer.ready():
                print("Daily report sent." if mailer.send_daily(force=len(args) > 1) else "Already sent today.")
            else:
                print("Email is not set up; no daily report.")
            return 0
        if command in ("prune", "cleanup"):
            from . import autopilot
            print("Old run records removed:", autopilot.prune())
            if command == "cleanup":
                cleanup_github(autopilot.keep_days())
                from . import backup
                print("Old backup copies removed:", backup.prune(autopilot.keep_days()))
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
