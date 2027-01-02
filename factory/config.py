"""Paths, settings and API keys. Keys live only in data/settings.json (git-ignored)."""
import contextlib
import json
import os
import threading
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# On a server these point to its lasting disk (see render.yaml); on this PC they stay inside the project folder.
DATA = Path(os.environ.get("FACTORY_DATA") or ROOT / "data")
JOBS = DATA / "jobs"
SAVED = Path(os.environ.get("FACTORY_SAVED") or ROOT / "saved")  # videos the user chose to keep
VOICES = Path(os.environ.get("FACTORY_VOICES") or ROOT / "voices")
MUSIC = Path(os.environ.get("FACTORY_MUSIC") or ROOT / "music")
SERVER = bool(os.environ.get("FACTORY_SERVER"))  # running unattended on a server, not on the user's PC
SETTINGS_FILE = DATA / "settings.json"
# Keys already saved in the older app are reused, so nothing has to be typed twice.
OLD_APP_DB = ROOT.parent / "ai-workflow-yt" / "output" / "app.db"

FRAMES = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080), "4:5": (1080, 1350)}

DEFAULTS = {
    "aspect": "9:16",                   # one of FRAMES
    "render_mode": "local",             # local | fast | huggingface
    "animations": "on",                 # on | off
    "motion": "off",                    # on: pictures move with depth (made on this PC, takes longer)
    "music": "auto",                    # auto | devotional | mystery | energetic | calm | sad | off
    "make_mode": "photo",               # photo: made pictures with motion | video: AI video clips (Kaggle GPU)
                                        # video mode is switched off unless VIDEO_MODE_FEATURE=on (see video_mode_on)
    "video_model": "ltx",               # video mode's model: ltx (fast) | wan (better motion, slower)
    "video_gpu": "modal",               # video mode's GPU: modal (fast H100, free monthly credits) | kaggle (free T4)
    "video_per_day": 1,                 # video mode makes only the first 1-4 times of the day
    "thumb_picture": "made",            # made: a sharp picture made for the thumbnail | video: the video's own picture
    "language": "hi",
    "with_short": "off",                # on: after each video also make a short about it, with the same pictures
    "short_sec": 45,
    "duration_sec": 35,
    "channel_prompt": "",
    "voice_engine": "supertonic",       # supertonic (free) | gemini (free tier) | elevenlabs
    "supertonic_voice": "M1",           # M1-M5 male, F1-F5 female
    "gemini_voice": "Kore",             # prebuilt Gemini TTS voice
    "voice_speed": 1.12,                # 0.8 (slow) to 1.4 (fast), for every voice engine
    "speed_mode": "manual",             # manual: voice_speed | auto: chosen for each video from its topic
    "elevenlabs_voice": "JBFqnCBsd6RMkjVDRZzb",
    "visual_mode": "free",              # free: cloudflare -> pexels -> fal | best: fal -> cloudflare -> pexels
    "publish_mode": "review",           # review | auto
    "privacy": "private",               # private | unlisted | public
    "auto_news": "off",                 # on: news videos are made and uploaded by themselves at auto_news_times
    "auto_news_times": "05:00,06:00,17:00,18:00,18:35",
    "neeraj_categories": "",
    "neeraj_kind": "news",              # Neeraj's channel: "news" (BGMI News, like the Global channel) or "content"
    "neeraj_email": "",                 # Neeraj gets his own 9 PM report of his channel's videos            # Neeraj's channel: the subjects of its Facts & stories videos
    "slot_formats": "",                 # per time: "05:00=9:16/60,17:00=16:9/90" (shape/seconds); missing times use aspect + duration_sec  # India time (IST), when each video goes online
    "auto_news_topic": "",              # empty: the day's top news; else news on this topic
    "auto_mode": "news",                # news: latest news videos | content: fresh topics from the channel's niche
    "auto_content_categories": "mythology, amazing facts, science, technology, AI",
    "auto_news_lead_min": 60,           # making starts this many minutes before its time
    "auto_news_privacy": "public",      # visibility of auto news videos
    "notify_email": "",                 # where error alerts and status mails go
    "notify_errors": "on",              # on: mail every error, with its log
    "status_every_days": 2,             # 0 = no status mail
    "daily_auto_videos": 0,             # 0 = scheduler off
    "daily_auto_hour": 18,
    "budget_inr": 500,
    "budget_period": "total",           # total | month
    "usd_inr": 90,
    "llm_provider": "groq",
    "groq_model": "openai/gpt-oss-120b",
    "gemini_model": "gemini-flash-latest",
}

lock = threading.RLock()
_local = threading.local()


@contextlib.contextmanager
def override(**values):
    """Settings that hold only for the work done inside this block, on this thread (one video's own speed)."""
    before = getattr(_local, "values", {})
    _local.values = {**before, **values}
    try:
        yield
    finally:
        _local.values = before


def stored() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write(data: dict) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    temp = SETTINGS_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temp.replace(SETTINGS_FILE)  # never leave a half-written key file


def settings() -> dict:
    data = stored()
    out = {k: data.get(k, v) for k, v in DEFAULTS.items()}
    if out["voice_engine"] not in ("supertonic", "gemini", "elevenlabs"):  # a voice engine that has been removed
        out["voice_engine"] = DEFAULTS["voice_engine"]
    out.update(getattr(_local, "values", {}))
    return out


def video_mode_on() -> bool:
    """Video mode (AI video clips) is built but switched off for now; VIDEO_MODE_FEATURE=on brings it back."""
    return os.environ.get("VIDEO_MODE_FEATURE", "").strip().lower() == "on"


def save_settings(changes: dict) -> None:
    with lock:
        data = stored()
        for key, value in changes.items():
            if key == "aspect" and value not in FRAMES:
                continue
            if key == "render_mode" and value not in ("local", "fast", "huggingface"):
                continue
            if key == "voice_engine" and value not in ("supertonic", "gemini", "elevenlabs"):
                continue
            if key in DEFAULTS:
                value = type(DEFAULTS[key])(value)
                data[key] = min(1.4, max(0.8, value)) if key == "voice_speed" else value
        write(data)


def instruction_presets() -> list:
    return list(stored().get("instruction_presets") or [])


def save_instruction_preset(name: str, text: str, preset_id: str = "") -> list:
    clean_name = " ".join(str(name or "").split())[:80]
    clean_text = str(text or "").strip()[:6000]
    if not clean_name:
        raise RuntimeError("Enter a name for this instruction preset.")
    if not clean_text:
        raise RuntimeError("Type some script instructions first.")
    with lock:
        data = stored()
        presets = list(data.get("instruction_presets") or [])
        existing = next((p for p in presets if p.get("id") == preset_id), None) if preset_id else None
        if existing is not None:
            existing["name"] = clean_name
            existing["text"] = clean_text
        else:
            same_name = next((p for p in presets if p.get("name", "").lower() == clean_name.lower()), None)
            if same_name is not None:
                same_name["name"] = clean_name
                same_name["text"] = clean_text
            else:
                presets.append({"id": uuid.uuid4().hex[:8], "name": clean_name, "text": clean_text})
        data["instruction_presets"] = presets
        write(data)
    return presets


def delete_instruction_preset(preset_id: str) -> list:
    with lock:
        data = stored()
        presets = [p for p in (data.get("instruction_presets") or []) if p.get("id") != preset_id]
        data["instruction_presets"] = presets
        write(data)
    return presets
