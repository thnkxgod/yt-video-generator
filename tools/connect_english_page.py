"""Connects the English Facebook Page (and its Instagram account, when one is linked to it) for English videos.

1. In Meta's Graph API Explorer (app "Curious With Why Uploader") press Generate Access Token and allow the Pages,
   including "Curious With Why Global".
2. In the Access Token Debugger press "Extend Access Token" and copy the long-lived token.
3. Run, from the project folder:  python tools/connect_english_page.py

The token is read from the clipboard (and the clipboard is cleared), never printed. The Page token made from a
long-lived user token does not expire. The keys are saved in data/settings.json; then run tools/github_secrets.py.
"""
import subprocess
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from factory import keys  # noqa: E402

GRAPH = "https://graph.facebook.com"


def clipboard() -> str:
    text = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True).stdout
    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ' '"], capture_output=True)
    return text.strip()


def main() -> None:
    token = clipboard()
    if not token.startswith("EA"):
        sys.exit("The clipboard does not hold a Meta token. Copy the long-lived token, then run this again.")
    res = requests.get(f"{GRAPH}/me/accounts", params={"fields": "name,id,access_token,instagram_business_account{id,username}",
                                                       "access_token": token, "limit": 100}, timeout=30).json()
    if "error" in res:
        sys.exit(f"Meta said: {res['error'].get('message', 'error')}")
    pages = res.get("data") or []
    print("Pages this token can post to:", ", ".join(p["name"] for p in pages) or "none")
    page = next((p for p in pages if "global" in p["name"].lower()), None)
    if not page:
        sys.exit("The English Page is not among them. Generate the token again and tick 'Curious With Why Global'.")
    keys.add("facebook_en", {"FACEBOOK_PAGE_ID": page["id"], "FACEBOOK_PAGE_TOKEN": page["access_token"],
                             "note": page["name"]})
    print(f"English Facebook Page connected: {page['name']} ({page['id']})")
    ig = page.get("instagram_business_account")
    if ig:
        keys.add("instagram_en", {"INSTAGRAM_ACCOUNT_ID": ig["id"], "INSTAGRAM_ACCESS_TOKEN": page["access_token"],
                                  "note": ig.get("username", "")})
        print(f"English Instagram connected: @{ig.get('username', '')} ({ig['id']})")
    else:
        print("No Instagram account is linked to this Page yet: link it, then run this again.")


if __name__ == "__main__":
    main()
