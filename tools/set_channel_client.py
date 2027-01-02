"""Saves another channel's own Google OAuth client (e.g. Neeraj's) from the JSON file Google Cloud lets you download,
so its uploads use its own YouTube quota. The secret is read from the file and never printed. Run on the PC:

    python tools/set_channel_client.py neeraj            (uses the newest client_secret_*.json in Downloads)
    python tools/set_channel_client.py neeraj PATH.json

Then sign the channel in: python tools/connect_channel.py neeraj, and send the keys to GitHub:
python tools/github_secrets.py <alert email>.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factory import keys  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2 or not sys.argv[1].isalnum():
        sys.exit(__doc__)
    name = sys.argv[1].lower()
    if f"youtube_{name}" not in keys.SERVICES:
        sys.exit(f"No channel called {name} in factory/keys.py.")
    if len(sys.argv) > 2:
        path = Path(sys.argv[2])
    else:
        found = sorted((Path.home() / "Downloads").glob("client_secret_*.json"), key=lambda p: p.stat().st_mtime)
        if not found:
            sys.exit("No client_secret_*.json in Downloads. Download the OAuth client's JSON from Google Cloud first.")
        path = found[-1]
    data = json.loads(path.read_text(encoding="utf-8"))
    client = data.get("installed") or data.get("web") or {}
    if not (client.get("client_id") and client.get("client_secret")):
        sys.exit(f"{path.name} does not hold an OAuth client id and secret.")
    keys.add(f"youtube_{name}", {"YOUTUBE_CLIENT_ID": client["client_id"], "YOUTUBE_CLIENT_SECRET": client["client_secret"],
                                 "note": f"{name}'s own OAuth client"})
    print(f"Saved {name}'s OAuth client (project {client.get('project_id', '?')}) from {path.name}.")


if __name__ == "__main__":
    main()
