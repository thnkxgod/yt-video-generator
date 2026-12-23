"""Error log shown in the Logs tab. It is meant to be pasted into an AI chat, so secrets are removed."""
import json
import platform
import re
import threading
import time
from pathlib import Path

from . import config

KEEP = 600
_lock = threading.Lock()
on_error = None  # set by mailer: called with every error entry, so it can be mailed
# Shapes of common keys, in case one shows up that is not (or no longer) in the settings.
_SECRETS = re.compile(
    r"gsk_[A-Za-z0-9]{8,}|sk[-_][A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|cfut_[A-Za-z0-9_-]{8,}|GOCSPX-[A-Za-z0-9_-]+"
    r"|ya29\.[A-Za-z0-9._-]+|(?<=Bearer )[A-Za-z0-9._-]{12,}|(?<=key=)[A-Za-z0-9._-]{12,}"
    r"|(?<=accounts/)[0-9a-f]{32}|EAA[A-Za-z0-9]{30,}|(?<=OAuth )[A-Za-z0-9._-]{12,}"
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _file() -> Path:
    return config.DATA / "logs.jsonl"


def _known_secrets() -> list:
    data = config.stored()
    values = [v for entries in data.get("keys", {}).values() for account in entries
              for name, v in account.items() if name != "note"]
    values += [v for k, v in data.items() if isinstance(v, str) and re.search("KEY|TOKEN|SECRET|refresh|access", k)]
    return [v for v in values if len(str(v)) >= 8]


def clean(text: str) -> str:
    text = str(text or "")
    for value in _known_secrets():
        text = text.replace(value, "[secret]")
    text = _SECRETS.sub("[secret]", text)
    text = _EMAIL.sub("[email]", text)
    home = str(Path.home())
    for variant in (home, home.replace("\\", "/"), home.replace("\\", "\\\\")):
        text = text.replace(variant, "~")  # the Windows user name is private too
    return text


def read() -> list:
    """Newest first."""
    try:
        lines = _file().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


def add(area: str, message: str, detail: str = "", level: str = "error", job: str = "") -> None:
    """Never raises: a logging problem must not break video making."""
    entry = None
    try:
        entry = {"time": time.time(), "level": level, "area": area, "job": job,
                 "message": clean(message)[:600], "detail": clean(detail)[-4000:]}
        with _lock:
            old = read()[: KEEP - 1]
            config.DATA.mkdir(parents=True, exist_ok=True)
            _file().write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in [*reversed(old), entry]),
                               encoding="utf-8")
    except OSError as exc:
        print("could not write the log:", exc, flush=True)
    if level == "error" and on_error and entry:
        try:
            on_error(entry)
        except Exception as exc:  # a mail problem must not break video making
            print("could not queue the error mail:", exc, flush=True)


def clear() -> None:
    with _lock:
        _file().unlink(missing_ok=True)


def context() -> str:
    """A few facts an AI needs to debug a problem. No keys."""
    s = config.settings()
    facts = {k: s[k] for k in ("language", "duration_sec", "voice_engine", "visual_mode", "llm_provider", "publish_mode")}
    return (f"App: YT Video Generator (Python Flask + Remotion, folder shorts-factory on disk). "
            f"OS: {platform.system()} {platform.release()}, Python {platform.python_version()}.\n"
            f"Settings: {json.dumps(facts)}")
