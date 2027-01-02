"""API keys: several per service, with automatic switch-over when one fails.

Stored in data/settings.json (git-ignored) as
    {"keys": {"groq": [{"GROQ_API_KEY": "..."}, ...], "cloudflare": [{"..ID": "..", "..TOKEN": ".."}]}}
The full value is never sent back to the browser.
"""
import hashlib
import json
import os
import sqlite3
import time

import requests

from . import config, logs

SERVICES = {
    "groq": ("Groq (script)", ["GROQ_API_KEY"]),
    "gemini": ("Gemini (script, backup)", ["GEMINI_API_KEY"]),
    "cloudflare": ("Cloudflare (photo, free)", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"]),
    "pexels": ("Pexels (stock video, free)", ["PEXELS_API_KEY"]),
    "fal": ("fal.ai (photo, paid)", ["FAL_API_KEY"]),
    "elevenlabs": ("ElevenLabs (voice)", ["ELEVENLABS_API_KEY"]),
    "youtube": ("YouTube (upload)", ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET"]),
    "huggingface": ("Hugging Face (cloud render)", ["CLOUD_HF_URL", "CLOUD_HF_TOKEN"]),
    "facebook": ("Facebook Page (upload)", ["FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"]),
    "instagram": ("Instagram (upload)", ["INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"]),
    "facebook_en": ("English Facebook Page (upload)", ["FACEBOOK_PAGE_ID", "FACEBOOK_PAGE_TOKEN"]),
    "youtube_neeraj": ("Neeraj's YouTube OAuth client (optional)", ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET"]),
    "instagram_en": ("English Instagram (upload)", ["INSTAGRAM_ACCOUNT_ID", "INSTAGRAM_ACCESS_TOKEN"]),
    "email": ("Gmail (sends error and status mails)", ["SMTP_EMAIL", "SMTP_APP_PASSWORD"]),
}
SINGLE = {"youtube", "facebook", "instagram", "facebook_en", "instagram_en", "youtube_neeraj", "huggingface", "email"}  # videos go to one channel, one Page and one Instagram account
OPTIONAL = {"CLOUD_HF_TOKEN"}
REST_SEC = 15 * 60
KEY_ERRORS = (401, 402, 403, 429)  # wrong, unpaid, blocked or out of quota

_status: dict = {}  # account id -> (time, reason); empty reason means it worked


def _id(account: dict) -> str:
    # "note" is only the user's reminder of which account the key belongs to, not part of the key
    return hashlib.sha256("|".join(account[f] for f in sorted(account) if f != "note").encode()).hexdigest()[:10]


def _valid(account: dict, fields: list) -> bool:
    required = [f for f in fields if f not in OPTIONAL]
    values = [str(account.get(f, "")).strip() for f in required]
    return all(values) and not any(v.lower().startswith("your_") for v in values)


def _saved() -> dict:
    """Keys stored by this app, including ones saved in the earlier one-key format."""
    stored = config.stored()
    lists = {s: list(stored.get("keys", {}).get(s, [])) for s in SERVICES}
    for service, (_, fields) in SERVICES.items():
        flat = {f: stored.get(f, "") for f in fields}
        if _valid(flat, fields) and _id(flat) not in map(_id, lists[service]):
            lists[service].append(flat)
    return lists


def _write(lists: dict) -> None:
    stored = config.stored()
    for _, fields in SERVICES.values():
        for field in fields:
            stored.pop(field, None)
    stored["keys"] = {s: v for s, v in lists.items() if v}
    config.write(stored)


def _old_app() -> dict:
    """Keys saved in the earlier ai-workflow-yt app (read only)."""
    found = {s: [] for s in SERVICES}
    if not config.OLD_APP_DB.is_file():
        return found
    try:
        con = sqlite3.connect(f"file:{config.OLD_APP_DB.as_posix()}?mode=ro", uri=True)
        try:
            rows = dict(con.execute("SELECT key, value FROM credentials").fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return found
    for service, (_, fields) in SERVICES.items():
        for suffix in ("", "_2"):
            account = {f: str(rows.get(f + suffix, "")).strip() for f in fields}
            if _valid(account, fields):
                found[service].append(account)
    return found


def accounts(service: str) -> list:
    """[(account, source)] in the order they are tried."""
    saved = _saved()[service]
    if saved:
        return [(a, "saved") for a in saved]
    fields = SERVICES[service][1]
    env = {f: os.getenv(f, "") for f in fields}
    if _valid(env, fields):
        return [(env, "environment")]
    return [(a, "old app") for a in _old_app()[service]]


def first(service: str) -> dict:
    found = accounts(service)
    return found[0][0] if found else {}


def add(service: str, values: dict) -> None:
    if service not in SERVICES:
        raise RuntimeError("Unknown service.")
    fields = SERVICES[service][1]
    account = {f: str(values.get(f, "")).strip() for f in fields}
    if not _valid(account, fields):
        raise RuntimeError("Fill in every box for this key.")
    note = str(values.get("note", "")).strip()[:100]
    with config.lock:
        lists = _saved()
        if not lists[service]:
            # Keep the key that was already working as the first one in the list.
            lists[service] = [a for a, _ in accounts(service)]
        if service in SINGLE:
            lists[service] = []
        same = next((a for a in lists[service] if _id(a) == _id(account)), None)
        if same is None:
            lists[service].append(account)
            same = account
        if note:
            same["note"] = note
        _write(lists)


def remove(service: str, account_id: str) -> None:
    with config.lock:
        lists = _saved()
        if service in lists:
            lists[service] = [a for a in lists[service] if _id(a) != account_id]
            _write(lists)


def set_note(service: str, account_id: str, note: str) -> None:
    if service not in SERVICES:
        raise RuntimeError("Unknown service.")
    with config.lock:
        lists = _saved()
        if not lists[service]:
            lists[service] = [a for a, _ in accounts(service)]
        for account in lists[service]:
            if _id(account) == account_id:
                account["note"] = note.strip()[:100]
                _write(lists)
                return
    raise RuntimeError("That key is no longer there.")


def import_old_app() -> int:
    with config.lock:
        lists, added = _saved(), 0
        for service, found in _old_app().items():
            for account in found:
                if _id(account) not in map(_id, lists[service]) and not (service in SINGLE and lists[service]):
                    lists[service].append(account)
                    added += 1
        _write(lists)
    return added


def _mask(value: str) -> str:
    return f"{value[:4]}…{value[-4:]}" if len(value) > 10 else "••••"


def overview() -> list:
    """What the Settings screen shows. Only masked values."""
    out = []
    for service, (label, fields) in SERVICES.items():
        rows = []
        for account, source in accounts(service):
            account_id = _id(account)
            when, reason = _status.get(account_id, (0, None))
            state = "" if reason is None else "ok" if not reason else reason
            rows.append({"id": account_id, "text": "  ".join(_mask(account[f]) for f in fields if account.get(f)),
                         "source": source, "state": state, "note": account.get("note", "")})
        out.append({"service": service, "label": label, "fields": fields, "single": service in SINGLE, "keys": rows})
    return out


def rotate(service: str, call):
    """Run `call(account)` -> requests.Response with each key until one works.

    Returns the successful response, or the last failed one, or None if there is no key
    (or the network failed every time). Keys that recently failed are tried last.
    """
    ordered = [a for a, _ in accounts(service)]
    now = time.time()
    ordered.sort(key=lambda a: bool(_status.get(_id(a), (0, ""))[1]) and now - _status[_id(a)][0] < REST_SEC)
    response = None
    for account in ordered:
        try:
            response = call(account)
        except requests.RequestException:
            continue  # network trouble is not the key's fault
        if response is None:
            return None  # the caller decided not to make the call (budget)
        if response.ok:
            _status[_id(account)] = (time.time(), "")
            return response
        bad_key = (response.status_code in KEY_ERRORS or "API key not valid" in response.text or "invalid_api_key" in response.text
                   or (service == "cloudflare" and response.status_code in (400, 404) and '"code":700' in response.text.replace(" ", "")))
        if bad_key:
            _status[_id(account)] = (time.time(), f"failed ({response.status_code})")
            print(f"[keys] {service}: one key failed with {response.status_code}, trying the next", flush=True)
            logs.add(service, f"One key failed with {response.status_code}; trying the next one",
                     response.text[:600], level="warning")
        elif response.status_code < 500:
            return response  # the request itself was rejected; another key will not help
    return response


def _ask(service: str, account: dict) -> requests.Response:
    """A request that proves the key works without making anything or spending quota."""
    if service == "groq":
        return requests.get("https://api.groq.com/openai/v1/models",
                            headers={"Authorization": f"Bearer {account['GROQ_API_KEY']}"}, timeout=20)
    if service == "gemini":
        return requests.get("https://generativelanguage.googleapis.com/v1beta/models",
                            headers={"x-goog-api-key": account["GEMINI_API_KEY"]}, timeout=20)
    if service == "cloudflare":
        return requests.get(
            f"https://api.cloudflare.com/client/v4/accounts/{account['CLOUDFLARE_ACCOUNT_ID']}/ai/models/search?per_page=1",
            headers={"Authorization": f"Bearer {account['CLOUDFLARE_API_TOKEN']}"}, timeout=20)
    if service == "pexels":
        return requests.get("https://api.pexels.com/v1/search?query=sky&per_page=1",
                            headers={"Authorization": account["PEXELS_API_KEY"]}, timeout=20)
    if service == "elevenlabs":
        return requests.get("https://api.elevenlabs.io/v1/voices",
                            headers={"xi-api-key": account["ELEVENLABS_API_KEY"]}, timeout=20)
    if service == "fal":  # an empty request is refused before any picture is made or charged
        return requests.post("https://fal.run/fal-ai/flux/schnell",
                             headers={"Authorization": f"Key {account['FAL_API_KEY']}"}, json={}, timeout=20)
    if service in ("facebook", "instagram"):  # only reads the account's own ID
        target, token = ((account["FACEBOOK_PAGE_ID"], account["FACEBOOK_PAGE_TOKEN"]) if service == "facebook"
                         else (account["INSTAGRAM_ACCOUNT_ID"], account["INSTAGRAM_ACCESS_TOKEN"]))
        return requests.get(f"https://graph.facebook.com/{target}?fields=id",
                            headers={"Authorization": f"Bearer {token}"}, timeout=20)
    if service == "huggingface":
        url = account["CLOUD_HF_URL"].strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ValueError("Worker URL must start with http:// or https://")
        headers = {"Bypass-Tunnel-Reminder": "true", "User-Agent": "YT-Video-Generator/1.0"}
        token = account.get("CLOUD_HF_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return requests.get(f"{url}/health", headers=headers, timeout=20)
    # YouTube: a made-up sign-in token shows whether Google accepts the client ID and secret
    return requests.post("https://oauth2.googleapis.com/token", timeout=20, data={
        "client_id": account["YOUTUBE_CLIENT_ID"], "client_secret": account["YOUTUBE_CLIENT_SECRET"],
        "grant_type": "refresh_token", "refresh_token": "test"})


def _verdict(service: str, status: int, body: str) -> tuple:
    """(works, what to tell the user)"""
    if service == "youtube":
        if "invalid_grant" in body:
            return True, "Client ID and secret are right. Upload still needs Connect YouTube."
        if "invalid_client" in body:
            return False, "Google does not accept this Client ID or secret."
    elif service == "huggingface" and status == 200:
        try:
            info = json.loads(body)
            return True, f"Connected ({info.get('cpu_count', '?')} CPUs, {info.get('gpu', 'CPU')})."
        except ValueError:
            return True, "Connected, worker ready."
    elif status == 200:
        return True, "Connected, key works."
    elif status == 422 and service == "fal":
        return True, "Key accepted. Balance is not checked."
    elif "missing_permissions" in body:
        return True, "Key is right, but it has limited permissions. Allow Text to Speech and Voices."
    if status == 429:
        return False, "Key is right, but its limit is used up right now. Try later."
    if service == "cloudflare" and status in (400, 404):
        return False, "Account ID looks wrong."
    if service == "cloudflare" and status in (401, 403):
        return False, "Token is wrong, or it has no Workers AI permission."
    if status in (400, 401, 403):
        return False, f"Wrong or blocked key (error {status})."
    if status == 402:
        return False, "No balance left on this account."
    return False, f"Service answered with error {status}. Try again."


def test(service: str, account_id: str) -> dict:
    if service not in SERVICES:
        raise RuntimeError("Unknown service.")
    account = next((a for a, _ in accounts(service) if _id(a) == account_id), None)
    if account is None:
        raise RuntimeError("That key is no longer there.")
    if service == "email":  # a real test mail is the only sure test of a mail login
        from . import mailer
        result = mailer.test(account)
        _status[account_id] = (time.time(), "" if result["ok"] else "failed")
        return result
    try:
        res = _ask(service, account)
    except (requests.RequestException, UnicodeError, ValueError):
        return {"ok": False, "message": "Could not reach the service. Check your internet and the key."}
    works, message = _verdict(service, res.status_code, res.text)
    _status[account_id] = (time.time(), "" if works else f"failed ({res.status_code})")
    if not works:
        logs.add(service, f"Key test failed: {message}", res.text[:600], level="warning")
    return {"ok": works, "message": message}
