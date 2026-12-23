"""Narration, word timings and a soft music bed."""
import base64
import functools
import io
import re
import subprocess
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np
import requests

from . import config, device, keys, logs, models

SR = 44100


def _write(path, audio: np.ndarray) -> None:
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16)
    with wave.open(path if hasattr(path, "write") else str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(pcm.tobytes())


def _resample(audio: np.ndarray, sr: int) -> np.ndarray:
    if sr == SR:
        return audio
    n = int(len(audio) * SR / sr)
    return np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)


# delivery hints: acted out by ElevenLabs v3, turned into pace and breathing for the local voices
TONES = ("curious", "excited", "serious", "mysterious", "calm", "sad", "whispers")

PACE = {"excited": 1.06, "serious": 0.95, "mysterious": 0.93, "calm": 0.95, "sad": 0.92, "whispers": 0.93}
BREATHS = {"serious": "<breath> ", "mysterious": "<breath> ", "sad": "<sigh> "}  # sounds Supertonic can make
SAMPLES = {"hi": "आप हर बार हाँ क्यों कह देते हैं? सच तो ये है… कि आप ना कहने से डरते हैं।",
           "en": "Why do you keep saying yes? The truth is… you are afraid to say no."}


def _eleven_speaker(s: dict):
    if not keys.accounts("elevenlabs"):
        raise RuntimeError("ElevenLabs key missing. Add it in Settings or switch the voice.")

    def speak(text: str, tone: str = "") -> np.ndarray:
        model = models.active("elevenlabs")
        if tone in TONES and "v3" in model:  # older models would read the tag aloud
            text = f"[{tone}] {text}"
        body = {"text": text, "model_id": model}
        if s["voice_speed"] != 1.0:
            body["voice_settings"] = {"speed": min(1.2, max(0.7, s["voice_speed"]))}
        res = keys.rotate("elevenlabs", lambda a: requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{s['elevenlabs_voice']}?output_format=pcm_22050",
            headers={"xi-api-key": a["ELEVENLABS_API_KEY"]},
            json=body,
            timeout=120,
        ))
        if res is None or not res.ok:
            raise RuntimeError("ElevenLabs failed on every key: "
                               + ("network error" if res is None else f"{res.status_code} {res.text[:200]}"))
        return _resample(np.frombuffer(res.content, dtype=np.int16).astype(np.float32) / 32768, 22050)

    return speak


@functools.lru_cache(maxsize=1)
def _supertonic_model():
    from supertonic import TTS, loader  # local model; downloaded once into voices/ on first use

    def build(providers):
        loader.DEFAULT_ONNX_PROVIDERS[:] = providers
        return TTS(model_dir=config.VOICES / "supertonic-3", auto_download=True)

    def trial(tts):
        tts.synthesize("This line is only here to time the voice.", voice_style=tts.get_voice_style("M1"), lang="en",
                       total_steps=12)

    return device.load("Supertonic voice", build, trial)


def _supertonic_speaker(s: dict):
    tts = _supertonic_model()
    style = tts.get_voice_style(s["supertonic_voice"])

    def speak(text: str, tone: str = "") -> np.ndarray:
        pace = s["voice_speed"] * PACE.get(tone, 1.0)
        if s["speed_mode"] == "auto":
            pace = min(1.25, max(1.00, pace))  # keep auto narration brisk without running away
        wav, _ = tts.synthesize(BREATHS.get(tone, "") + text.replace("।", "."), voice_style=style,
                                lang=s["language"], total_steps=12,
                                speed=1.12 * pace)
        return _resample(np.ravel(wav).astype(np.float32), tts.sample_rate)

    return speak


GEMINI_VOICES = (
    "Kore", "Aoede", "Zephyr", "Leda", "Sulafat", "Gacrux",
    "Puck", "Charon", "Fenrir", "Orus", "Achird", "Schedar",
)
GEMINI_TTS_FALLBACKS = (
    "gemini-3.8-flash-tts",
    "gemini-3.8-flash-lite-tts",
    "gemini-2.5-flash-preview-tts",
    "gemini-3.1-flash-tts-preview",
)


def _decode_gemini_audio(part: dict) -> np.ndarray:
    """Decode inlineData WAV or raw PCM from Gemini TTS into float32 mono audio at SR."""
    inline = part.get("inlineData") or {}
    raw = base64.b64decode(inline["data"])
    mime = str(inline.get("mimeType") or "").lower()
    if "wav" in mime:
        with wave.open(io.BytesIO(raw), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            pcm = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
        return _resample(pcm, sr)
    match = re.search(r"rate=(\d+)", mime)
    sr = int(match.group(1)) if match else 24000
    return _resample(np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768, sr)


def _tempo(audio: np.ndarray, speed: float) -> np.ndarray:
    """Adjust speaking speed without altering pitch when FFmpeg atempo is available."""
    if abs(speed - 1.0) < 0.03 or not len(audio):
        return audio
    try:
        from . import motion
        src = io.BytesIO()
        _write(src, audio)
        res = subprocess.run(
            [motion._ffmpeg(), "-v", "error", "-f", "wav", "-i", "pipe:0",
             "-filter:a", f"atempo={min(1.5, max(0.7, speed)):.3f}", "-f", "wav", "pipe:1"],
            input=src.getvalue(),
            capture_output=True,
            timeout=30,
            check=True,
        )
        with wave.open(io.BytesIO(res.stdout), "rb") as wf:
            n = wf.getnframes()
            frames = wf.readframes(n if 0 < n < 10_000_000 else 10_000_000)
        out = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768
        return out if len(out) else audio
    except (OSError, RuntimeError, subprocess.SubprocessError, wave.Error):
        return audio


def _gemini_speaker(s: dict):
    accounts = [a for a, _ in keys.accounts("gemini")]
    if not accounts:
        raise RuntimeError("Gemini key missing. Add it in Settings or switch the voice.")
    tts_models = list(dict.fromkeys([models.active("gemini_tts"), *GEMINI_TTS_FALLBACKS]))
    voice_name = s["gemini_voice"]
    cursor = [0]

    def speak(text: str, tone: str = "") -> np.ndarray:
        pace = s["voice_speed"] * PACE.get(tone, 1.0)
        if s["speed_mode"] == "auto":
            pace = min(1.25, max(1.00, pace))
        last_err = "no response"
        for pause_sec in (0, 12, 20):
            if pause_sec:
                time.sleep(pause_sec)
            saw_rate_limit = False
            for m_offset in range(len(tts_models)):
                model_name = tts_models[m_offset]
                for k_offset in range(len(accounts)):
                    account = accounts[(cursor[0] + k_offset) % len(accounts)]
                    try:
                        res = requests.post(
                            f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
                            params={"key": account["GEMINI_API_KEY"]},
                            json={
                                "contents": [{"role": "user", "parts": [{"text": text}]}],
                                "generationConfig": {
                                    "responseModalities": ["AUDIO"],
                                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice_name}}},
                                },
                            },
                            timeout=45,
                        )
                    except requests.RequestException as exc:
                        last_err = f"network error ({type(exc).__name__})"
                        continue
                    if res.ok:
                        cand = ((res.json().get("candidates") or [{}])[0])
                        parts = (cand.get("content") or {}).get("parts") or []
                        audio_part = next((p for p in parts if isinstance(p, dict) and p.get("inlineData", {}).get("data")), None)
                        if audio_part is not None:
                            cursor[0] = (cursor[0] + k_offset + 1) % len(accounts)
                            return _tempo(_decode_gemini_audio(audio_part), pace)
                        last_err = f"{model_name} returned no audio ({cand.get('finishReason') or 'empty'})"
                        continue
                    last_err = f"{model_name} {res.status_code}: {res.text[:160]}"
                    if res.status_code == 429:
                        saw_rate_limit = True
                    elif res.status_code in (400, 404):
                        break  # model/voice argument rejected; move to next fallback model
            if not saw_rate_limit:
                break
        logs.add("gemini tts", f"Gemini TTS failed: {last_err}", level="error")
        raise RuntimeError(f"Gemini TTS failed: {last_err}")

    return speak


def _speaker(s: dict):
    return {
        "supertonic": _supertonic_speaker,
        "gemini": _gemini_speaker,
        "elevenlabs": _eleven_speaker,
    }[s["voice_engine"]](s)


def _trim(clip: np.ndarray) -> np.ndarray:
    """Cut the dead air around a sentence, keeping soft word endings, so that the pauses are ours."""
    loud = np.flatnonzero(np.abs(clip) > 0.012 * (np.max(np.abs(clip)) or 1))
    if not len(loud):
        return clip
    return clip[max(0, loud[0] - int(0.06 * SR)): loud[-1] + int(0.14 * SR)]


def _pause_after(line: dict) -> float:
    """Silence after a sentence: longer after a question or before something heavy is allowed to sink in."""
    if str(line.get("say", "")).rstrip().endswith(("?", "…")):
        return 0.45
    return 0.4 if line.get("tone") in ("serious", "mysterious", "sad") else 0.26


def preview(choices: dict) -> bytes:
    """A WAV of the typed text (or a short sample), with the voice choices on screen (saved or not)."""
    s = config.settings()
    for key in ("voice_engine", "supertonic_voice", "gemini_voice", "elevenlabs_voice", "language"):
        s[key] = str(choices.get(key) or s[key])
    try:
        s["voice_speed"] = min(1.4, max(0.8, float(choices.get("voice_speed") or s["voice_speed"])))
    except (TypeError, ValueError):
        raise RuntimeError("Voice speed is not a number.")
    s["speed_mode"] = str(choices.get("speed_mode") or s["speed_mode"])
    if s["speed_mode"] == "auto":
        s["voice_speed"] = 1.12  # there is no video topic to judge here, so a test is heard at default auto speed
    if s["voice_engine"] not in ("supertonic", "gemini", "elevenlabs"):
        raise RuntimeError("Unknown voice engine.")
    if s["supertonic_voice"] not in [f"{g}{n}" for g in "MF" for n in range(1, 6)]:
        raise RuntimeError("Unknown Supertonic voice.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", s["gemini_voice"]):
        raise RuntimeError("Unknown Gemini voice.")
    if not re.fullmatch(r"\w+", s["elevenlabs_voice"]):
        raise RuntimeError("Unknown ElevenLabs voice ID.")
    text = str(choices.get("text") or "").strip()[:1000]  # the cap keeps ElevenLabs credits safe
    if re.search(r"[\u0900-\u097F]", text):
        s["language"] = "hi"  # Devanagari is read as Hindi whatever the video language is
    clip = _speaker(s)(text or SAMPLES.get(s["language"], SAMPLES["en"]))
    out = io.BytesIO()
    _write(out, clip / (np.max(np.abs(clip)) or 1) * 0.92)
    return out.getvalue()


def _weight(word: str) -> float:
    cats = [unicodedata.category(c)[0] for c in word]
    return sum(1.0 if c in "LN" else 0.35 if c == "M" else 0.0 for c in cats) + 0.6


def _align(clip: np.ndarray, offset: float, text: str) -> list:
    """Spread words over the voiced parts of the sentence, so pauses stay pauses."""
    words = text.split()
    hop = SR // 100
    n = len(clip) // hop
    rms = np.sqrt(np.mean(clip[: n * hop].reshape(n, hop) ** 2, axis=1))
    voiced = rms > max(0.012, 0.09 * float(np.percentile(rms, 95)))
    idx = np.flatnonzero(voiced)
    for a, b in zip(idx[:-1], idx[1:]):
        if b - a <= 9:
            voiced[a:b] = True
    idx = np.flatnonzero(voiced)
    if len(idx) < 3:
        idx = np.arange(n)
    bounds = np.concatenate([[0], np.cumsum([_weight(w) for w in words])])
    bounds = bounds / bounds[-1] * (len(idx) - 1)
    return [{"text": w,
             "start": offset + idx[int(bounds[i])] / 100,
             "end": offset + idx[max(int(bounds[i]), int(bounds[i + 1]) - 1)] / 100 + 0.01}
            for i, w in enumerate(words)]


def narrate(lines: list, job_dir: Path):
    """Returns (total_seconds, per-line timing) and writes narration.wav."""
    speak = _speaker(config.settings())
    chunks = [np.zeros(int(0.15 * SR), np.float32)]  # tiny lead-in: the hook must start at once
    cursor = 0.15
    timings = []
    for line in lines:
        clip = _trim(speak(line["say"], str(line.get("tone") or "")))
        clip = (clip / (np.max(np.abs(clip)) or 1) * 0.92).astype(np.float32)
        words = _align(clip, cursor, line["say"])
        timings.append({"start": cursor, "end": cursor + len(clip) / SR, "words": words})
        pause = _pause_after(line)
        chunks += [clip, np.zeros(int(pause * SR), np.float32)]
        cursor += len(clip) / SR + pause
    chunks.append(np.zeros(int(0.5 * SR), np.float32))
    audio = np.concatenate(chunks)
    _write(job_dir / "narration.wav", audio)
    total = len(audio) / SR

    return total, timings


# played in turn on picture changes, so that two cuts in a row never sound the same
CUTS = ("whoosh", "swish", "shimmer", "thump")
# Effects support the voice and must never tire the viewer: all are played soft, and never on top of each other.
SOFTNESS = {"whoosh": 0.55, "swish": 0.45, "shimmer": 0.6, "thump": 0.35, "tick": 0.5, "pop": 0.45, "ding": 0.55, "boom": 0.4}
MIN_GAP = 0.8  # seconds between two effects


def _effect(kind: str) -> np.ndarray:
    t = np.arange(int(0.45 * SR)) / SR
    if kind == "tick":  # a number counting up
        out = np.zeros(int(1.2 * SR), np.float32)
        click = np.sin(2 * np.pi * 2200 * t[:600]) * np.exp(-t[:600] * 300) * 0.35
        for n in range(14):
            a = int((n / 14) ** 1.6 * 1.05 * SR)
            out[a: a + len(click)] += click.astype(np.float32)
        return out
    if kind == "pop":  # an item appearing
        return (np.sin(2 * np.pi * (500 * t + 900 * t * t)) * np.exp(-t * 22) * 0.45).astype(np.float32)
    if kind == "ding":  # a question
        return ((np.sin(2 * np.pi * 1320 * t) + 0.5 * np.sin(2 * np.pi * 1980 * t)) * np.exp(-t * 7) * 0.3).astype(np.float32)
    if kind == "boom":  # two sides colliding
        return (np.sin(2 * np.pi * (90 * t - 60 * t * t)) * np.exp(-t * 8) * 0.8).astype(np.float32)
    if kind == "swish":  # quick, bright and rising
        t = t[: int(0.26 * SR)]
        hiss = np.diff(np.random.default_rng(7).standard_normal(len(t) + 1))
        return (np.convolve(hiss, np.ones(4) / 4, "same") * (t / 0.26) ** 2 * np.clip((0.26 - t) / 0.05, 0, 1) * 0.45).astype(np.float32)
    if kind == "shimmer":  # three soft bells going up
        out = np.zeros(int(0.6 * SR), np.float32)
        for n, hz in enumerate((1568, 2093, 2637)):
            a = int(n * 0.06 * SR)
            tone = np.sin(2 * np.pi * hz * t) * np.exp(-t * 11) * np.minimum(1, t / 0.008) * 0.13
            out[a: a + len(tone)] += tone[: len(out) - a].astype(np.float32)
        return out
    if kind == "thump":  # short low hit
        return (np.sin(2 * np.pi * (130 * t - 140 * t * t)) * np.exp(-t * 14) * np.minimum(1, t / 0.004) * 0.6).astype(np.float32)
    t = t[: int(0.35 * SR)]  # whoosh
    noise = np.random.default_rng(3).standard_normal(len(t))
    return (np.convolve(noise, np.ones(20) / 20, "same") * np.sin(np.pi * t / 0.35) ** 3 * 0.5).astype(np.float32)


def effects_track(path: Path, total: float, events: list) -> None:
    """events: [(seconds, kind)], a sound on picture changes and a matching one for animations.

    Sounds that fall too close together are dropped; an animation's own sound wins over the cut sound.
    """
    kept = []
    for when, kind in sorted(events, key=lambda e: (e[1] in CUTS, e[0])):
        if all(abs(when - other) >= MIN_GAP for other, _ in kept):
            kept.append((when, kind))
    track = np.zeros(int(total * SR) + 1, np.float32)
    for when, kind in kept:
        sound = _effect(kind) * SOFTNESS[kind]
        lead = {"whoosh": 0.17, "swish": 0.2}.get(kind, 0)  # these build up before the cut
        a = max(0, int((when - lead) * SR))
        b = min(len(track), a + len(sound))
        if b > a:
            track[a:b] += sound[: b - a]
    _write(path, track)
