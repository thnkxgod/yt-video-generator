"""Signs in the English YouTube channel (Curious With Why Global) and saves its sign-in as the GitHub secret
YOUTUBE_TOKEN_EN_B64, so English videos upload there. Run it on your PC, from the project folder:

    python tools/connect_english_channel.py

A Google page opens: choose your Google account, then the channel "Curious With Why Global", and allow. The page can
then be closed. The sign-in is kept in data/youtube_token_en.json (never committed) and in the GitHub secret.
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

from factory import config, youtube  # noqa: E402

TOKEN = config.DATA / "youtube_token_en.json"
got = {}


class Callback(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        got.update({k: v[0] for k, v in query.items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write("<h2>Done. You can close this page.</h2>".encode())

    def log_message(self, *args):
        pass


def main() -> None:
    url = youtube.auth_url().replace("prompt=consent", "prompt=consent+select_account")
    state = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["state"][0]
    print("Opening Google. Choose your account, then the channel 'Curious With Why Global', then Allow.")
    print("If no page opens, copy this link into Chrome:\n" + url + "\n")
    webbrowser.open(url)
    server = http.server.HTTPServer(("127.0.0.1", 5050), Callback)
    server.timeout = 600
    while "code" not in got and "error" not in got:
        server.handle_request()
    if "error" in got:
        sys.exit(f"Google said: {got['error']}")
    token = youtube._token_call({"code": got["code"], "redirect_uri": youtube.REDIRECT, "grant_type": "authorization_code"})
    if got.get("state") != state:
        sys.exit("The sign-in did not match. Run it again.")
    token["expires_at"] = time.time() + token["expires_in"] - 60
    TOKEN.write_text(json.dumps(token), encoding="utf-8")
    youtube.TOKEN_FILE = TOKEN
    import requests
    me = requests.get("https://www.googleapis.com/youtube/v3/channels", params={"part": "snippet", "mine": "true"},
                      headers=youtube._headers(), timeout=30).json().get("items") or []
    name = me[0]["snippet"]["title"] if me else "unknown"
    print(f"Signed in channel: {name}")
    if "global" not in name.lower():
        print("This is not the Global channel. Run it again and choose 'Curious With Why Global'.")
        TOKEN.unlink()
        sys.exit(1)
    done = subprocess.run(["gh", "secret", "set", "YOUTUBE_TOKEN_EN_B64"], cwd=ROOT, text=True, capture_output=True,
                          input=base64.b64encode(TOKEN.read_bytes()).decode())
    print("Saved in GitHub as YOUTUBE_TOKEN_EN_B64." if done.returncode == 0 else f"GitHub did not save it: {done.stderr.strip()}")


if __name__ == "__main__":
    main()
