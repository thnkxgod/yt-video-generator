"""Signs in one more YouTube channel (e.g. Neeraj's) and saves its sign-in as the GitHub secret YOUTUBE_TOKEN_<NAME>_B64.
The videos are made with this setup; only the upload goes to that channel. Run it on the PC, from the project folder:

    python tools/connect_channel.py neeraj

A Google page opens: the channel's owner chooses their Google account and channel, and allows. When a channel brings
its own OAuth client (key youtube_<name> in data/settings.json) it is used; otherwise this setup's client is.
"""
import base64
import http.server
import json
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factory import config, keys, youtube  # noqa: E402

got = {}


class Callback(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        got.update({k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write("<h2>Done. You can close this page.</h2>".encode())

    def log_message(self, *args):
        pass


def main() -> None:
    if len(sys.argv) < 2 or not sys.argv[1].isalnum():
        sys.exit(__doc__)
    name = sys.argv[1].lower()
    if keys.first(f"youtube_{name}").get("YOUTUBE_CLIENT_ID") if f"youtube_{name}" in keys.SERVICES else False:
        youtube.CLIENT = f"youtube_{name}"
    token_file = config.DATA / f"youtube_token_{name}.json"
    url = youtube.auth_url().replace("prompt=consent", "prompt=consent+select_account")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    print(f"Opening Google for the {name} channel: choose the account and channel, then Allow.")
    print("If no page opens, copy this link into Chrome:\n" + url + "\n")
    webbrowser.open(url)
    server = http.server.HTTPServer(("127.0.0.1", 5050), Callback)
    server.timeout = 900
    while "code" not in got and "error" not in got:
        server.handle_request()
    if "error" in got or got.get("state") != state:
        sys.exit(f"The sign-in did not finish: {got.get('error', 'state mismatch')}")
    token = youtube._token_call({"code": got["code"], "redirect_uri": youtube.REDIRECT, "grant_type": "authorization_code"})
    token["expires_at"] = time.time() + token["expires_in"] - 60
    token_file.write_text(json.dumps(token), encoding="utf-8")
    youtube.TOKEN_FILE = token_file
    import requests
    me = requests.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                      headers=youtube._headers(), timeout=30).json().get("items") or []
    print("Signed in channel:", me[0]["snippet"]["title"] if me else "unknown")
    secret = f"YOUTUBE_TOKEN_{name.upper()}_B64"
    done = subprocess.run(["gh", "secret", "set", secret], cwd=ROOT, text=True, capture_output=True,
                          input=base64.b64encode(token_file.read_bytes()).decode())
    print(f"Saved in GitHub as {secret}." if done.returncode == 0 else f"GitHub did not save it: {done.stderr.strip()}")


if __name__ == "__main__":
    main()
