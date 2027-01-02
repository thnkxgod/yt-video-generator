"""Copies this PC's app settings, keys and YouTube sign-in into the GitHub repo's secrets, for the auto news videos.

Run it yourself on your PC, from the project folder, after signing in to GitHub's command line (`gh auth login`):

    python tools/github_secrets.py you@example.com

The address gets the error alerts and status reports. Run it again whenever you change a key or reconnect YouTube,
Facebook or Instagram in the app. GitHub keeps secrets encrypted; nobody can read them back, not even on a public repo.
"""
import base64
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def repo() -> str:
    url = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    found = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
    if not found:
        sys.exit("This folder's git remote is not a GitHub repository.")
    return found[1]


def put(name: str, value: str, where: str) -> None:
    done = subprocess.run(["gh", "secret", "set", name, "--repo", where], input=value, text=True, capture_output=True)
    if done.returncode:
        sys.exit(f"Could not save {name}: {done.stderr.strip()}\nIs `gh` installed and signed in (gh auth login)?")
    print(f"  saved {name}")


def main() -> None:
    if len(sys.argv) < 2 or "@" not in sys.argv[1]:
        sys.exit(__doc__)
    settings = DATA / "settings.json"
    if not settings.is_file():
        sys.exit("data/settings.json is missing: open the app once and add your keys first.")
    data = json.loads(settings.read_text(encoding="utf-8"))
    if not data.get("keys", {}).get("email"):
        print("Note: no Gmail key in the app yet (Settings -> API keys -> Gmail). Without it no mails are sent.")
    where = repo()
    print(f"Saving secrets to {where}:")
    put("FACTORY_SETTINGS_B64", base64.b64encode(json.dumps(data).encode()).decode(), where)
    token = DATA / "youtube_token.json"
    if token.is_file():
        put("YOUTUBE_TOKEN_B64", base64.b64encode(token.read_bytes()).decode(), where)
    else:
        print("  YouTube is not connected in the app, so videos will not go to YouTube.")
    for extra in sorted(DATA.glob("youtube_token_*.json")):  # the other channels: _en (Global), _neeraj, ...
        name = extra.stem.split("youtube_token_", 1)[1].upper()
        put(f"YOUTUBE_TOKEN_{name}_B64", base64.b64encode(extra.read_bytes()).decode(), where)
    put("NOTIFY_EMAIL", sys.argv[1].strip(), where)
    print("Done. Test it on GitHub: Actions -> Auto news videos -> Run workflow (mode: test).")


if __name__ == "__main__":
    main()
