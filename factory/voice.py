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
                            timeout=45 if len(text) < 600 else 180,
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


# How the whole script is read in one go: one storyteller, one flow. Gemini's own prompt format: the notes are
# followed, and only the part under "#### TRANSCRIPT" is spoken (a plain direction before the text was read aloud).
DIRECTION = {
    "hi": """# AUDIO PROFILE: A gripping Hindi documentary storyteller
## THE SCENE: Telling one story to a friend for a popular Indian YouTube Short.
### DIRECTOR'S NOTES
Style: one continuous story in one flow, {feel}, suspense rising, stress on the key words.
Pacing: natural short pauses only between sentences; never restart the tone on a new line.
#### TRANSCRIPT
""",
    "en": """# AUDIO PROFILE: A gripping documentary storyteller
## THE SCENE: Telling one story to a friend for a popular YouTube Short.
### DIRECTOR'S NOTES
Style: one continuous story in one flow, {feel}, suspense rising, stress on the key words.
Pacing: natural short pauses only between sentences; never restart the tone on a new line.
#### TRANSCRIPT
""",
}
NEWS_DIRECTION = {  # news videos: a TV news anchor, not a storyteller
    "hi": """# AUDIO PROFILE: A sharp Hindi TV news anchor reading breaking news
## THE SCENE: A fast Indian news bulletin for YouTube Shorts.
### DIRECTOR'S NOTES
Style: confident, urgent and clear, like breaking news on TV; punch the names and numbers.
Pacing: brisk and steady, short crisp pauses between sentences, never dramatic or slow.
#### TRANSCRIPT
""",
    "en": """# AUDIO PROFILE: A sharp TV news anchor reading breaking news
## THE SCENE: A fast news bulletin for YouTube Shorts.
### DIRECTOR'S NOTES
Style: confident, urgent and clear, like breaking news on TV; punch the names and numbers.
Pacing: brisk and steady, short crisp pauses between sentences, never dramatic or slow.
#### TRANSCRIPT
""",
}
FEEL = {"mystery": "mysterious and dramatic", "sad": "emotional and heartfelt", "energetic": "excited and energetic",
        "calm": "warm and calm", "devotional": "reverent and awe-struck", "facts": "curious and surprising"}


def polish(audio: np.ndarray) -> np.ndarray:
    """Studio finish for the narration: low rumble removed, and a soft, slow room tail that is held down while the voice
    speaks and blooms gently at the end of a sentence (like a documentary voice-over), never a loud echo."""
    if len(audio) < SR:
        return audio
    n = len(audio)
    size = 1 << (n + 2 * SR).bit_length()
    freqs = np.fft.rfftfreq(size, 1 / SR)
    spec = np.fft.rfft(audio, size)
    dry = np.fft.irfft(spec * np.clip((freqs - 50) / 40, 0, 1), size)[:n]  # cut rumble under ~70 Hz
    rt = int(1.6 * SR)  # a slow tail: about 1.5 s to fade away
    ir = np.random.default_rng(21).standard_normal(rt) * np.exp(-np.arange(rt) / SR * 4.2)
    ir[: int(0.02 * SR)] = 0  # a short gap before the room answers, so words stay clear
    ir_spec = np.fft.rfft(ir / np.sqrt(np.sum(ir ** 2)), size)
    warm = 1 / (1 + (freqs / 3500) ** 2)  # a warm tail: no hiss on "s" sounds
    wet = np.fft.irfft(np.fft.rfft(dry, size) * ir_spec * warm, size)[:n]
    # how loud the voice is right now (smoothed): the tail is held down under speech and comes up in the pauses
    hop = SR // 100
    frames = n // hop + 1
    level = np.sqrt(np.convolve(np.pad(dry ** 2, (0, frames * hop - n)).reshape(frames, hop).mean(axis=1),
                                np.ones(8) / 8, "same"))
    level = level / (np.percentile(level, 95) or 1)
    duck = np.repeat(1 - 0.75 * np.clip(level * 1.6, 0, 1), hop)[:n]
    out = dry + wet * 0.16 * duck
    return (out / (np.max(np.abs(out)) or 1) * 0.92).astype(np.float32)


def _sentence_cuts(clip: np.ndarray, lines: list) -> list:
    """Where each sentence starts in one long recording: the quiet gaps nearest to where the text says they should be.
    Returns len(lines)+1 sample positions, or [] when the gaps do not fit the sentences."""
    hop = SR // 100
    n = len(clip) // hop
    if n < 50 or len(lines) < 2:
        return [0, len(clip)] if len(lines) == 1 else []
    rms = np.sqrt(np.mean(clip[: n * hop].reshape(n, hop) ** 2, axis=1))
    quiet = rms < max(0.006, 0.06 * float(np.percentile(rms, 95)))
    gaps, start = [], None  # (middle frame, length) of every quiet stretch of at least 90 ms
    for i, q in enumerate(np.append(quiet, False)):
        if q and start is None:
            start = i
        elif not q and start is not None:
            if i - start >= 9:
                gaps.append(((start + i) // 2, i - start))
            start = None
    weights = np.array([sum(_weight(w) for w in str(ln["say"]).split()) for ln in lines], float)
    expected = np.cumsum(weights)[:-1] / weights.sum() * n
    cuts, last = [0], 0
    for want in expected:
        # the nearest gap after the previous cut, preferring longer gaps (a sentence end) over short ones
        near = [(abs(m - want) - 4 * length, m) for m, length in gaps if m > last + 30 and abs(m - want) < 0.35 * n / len(lines) + 60]
        if not near:
            return []
        last = min(near)[1]
        cuts.append(last)
    return [c * hop for c in cuts] + [len(clip)]


def _norm(word: str) -> str:
    """A word as it can be compared with what the speech recognizer heard: no punctuation, case, nukta or moon dot."""
    word = unicodedata.normalize("NFC", word.lower()).replace("\u093c", "").replace("\u0901", "\u0902")
    return re.sub(r"[^\w\u0900-\u097f]", "", word)


def _heard(clip: np.ndarray, lang: str) -> list:
    """What was really said, word by word with its time (Whisper on Groq): [{"word", "start", "end"}], or []."""
    small, rate = clip[::2], SR // 2  # half the rate is plenty for speech recognition, and half the upload
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes((np.clip(small, -1, 1) * 32767).astype(np.int16).tobytes())
    data = buf.getvalue()
    res = keys.rotate("groq", lambda a: requests.post(
        "https://api.groq.com/openai/v1/audio/transcriptions", headers={"Authorization": f"Bearer {a['GROQ_API_KEY']}"},
        files={"file": ("voice.wav", data, "audio/wav")}, timeout=120,
        data={"model": "whisper-large-v3", "response_format": "verbose_json", "language": lang,
              "timestamp_granularities[]": "word"}))
    if res is None or not res.ok:
        logs.add("voice", f"Word timing by speech recognition failed: {getattr(res, 'status_code', 'no answer')}", level="warning")
        return []
    try:
        return [w for w in res.json().get("words") or [] if str(w.get("word", "")).strip()]
    except ValueError:
        return []


def _heard_timings(lines: list, heard: list, lead: float, total: float) -> list:
    """Each sentence and each subtitle word at the moment it is really spoken: the script's words are matched to the
    words Whisper heard, and the few it did not match are placed between their matched neighbours."""
    import difflib
    words = [(i, w) for i, ln in enumerate(lines) for w in str(ln["say"]).split()]
    mine = [_norm(w) for _, w in words]
    theirs = [_norm(str(h["word"])) for h in heard]
    start, end = [None] * len(words), [None] * len(words)
    for block in difflib.SequenceMatcher(None, mine, theirs, autojunk=False).get_matching_blocks():
        for k in range(block.size):
            h = heard[block.b + k]
            start[block.a + k], end[block.a + k] = float(h["start"]), float(h["end"])
    matched = sum(x is not None for x in start)
    if not words or matched < 0.55 * len(words):
        logs.add("voice", f"Speech recognition matched only {matched} of {len(words)} words: timing by pauses instead",
                 level="warning")
        return []
    known = [k for k in range(len(words)) if start[k] is not None]
    for k in range(len(words)):  # unmatched words: spread between the nearest matched ones
        if start[k] is None:
            before = max((j for j in known if j < k), default=None)
            after = min((j for j in known if j > k), default=None)
            a = end[before] if before is not None else 0.0
            b = start[after] if after is not None else total
            lo = before if before is not None else -1
            hi = after if after is not None else len(words)
            step = (b - a) / (hi - lo)
            start[k], end[k] = a + step * (k - lo - 1), a + step * (k - lo) - 0.02
    timings = []
    for i in range(len(lines)):
        idx = [k for k, (li, _) in enumerate(words) if li == i]
        if not idx:
            return []
        first, last = idx[0], idx[-1]
        nxt = start[last + 1] if last + 1 < len(words) else total
        timings.append({"start": lead + max(0.0, start[first] - 0.08), "end": lead + max(end[last], nxt - 0.08),
                        "words": [{"text": words[k][1], "start": lead + start[k], "end": lead + max(end[k], start[k] + 0.05)}
                                  for k in idx]})
    for a, b in zip(timings, timings[1:]):  # sentences follow each other without overlap
        a["end"] = min(a["end"], b["start"])
    return timings


def _narrate_whole(lines: list, job_dir: Path, s: dict, mood: str = ""):
    """Gemini reads the whole script in one go, so it sounds like one story told in one breath, not separate lines."""
    speak = _gemini_speaker({**s, "voice_speed": s["voice_speed"]})
    lang = "hi" if any(re.search(r"[\u0900-\u097F]", str(ln["say"])) for ln in lines) else "en"
    script = "\n".join(str(ln["say"]).strip() for ln in lines)
    notes = NEWS_DIRECTION[lang] if mood == "news" else DIRECTION[lang].format(feel=FEEL.get(mood, "curious and dramatic"))
    clip = _trim(speak(notes + script, ""))
    clip = (clip / (np.max(np.abs(clip)) or 1) * 0.92).astype(np.float32)
    lead = 0.15
    timings = _heard_timings(lines, _heard(clip, lang), lead, len(clip) / SR)  # the real moment of every word
    if timings:
        audio = np.concatenate([np.zeros(int(lead * SR), np.float32), clip, np.zeros(int(0.5 * SR), np.float32)])
        _write(job_dir / "narration.wav", polish(audio))
        logs.add("voice", "Subtitles timed by speech recognition", level="info")
        return len(audio) / SR, timings
    cuts = _sentence_cuts(clip, lines)
    if not cuts:
        raise RuntimeError("the sentences could not be found in the one-go recording")
    timings = []
    for i, line in enumerate(lines):
        a, b = cuts[i], cuts[i + 1]
        part = clip[a:b]
        words = _align(part, lead + a / SR, line["say"])
        timings.append({"start": lead + a / SR, "end": lead + b / SR, "words": words})
    audio = np.concatenate([np.zeros(int(lead * SR), np.float32), clip, np.zeros(int(0.5 * SR), np.float32)])
    _write(job_dir / "narration.wav", polish(audio))
    return len(audio) / SR, timings


def fit_length(job_dir: Path, total: float, timings: list, low: float, high: float):
    """Keeps a video between low and high seconds: the narration is made a little faster or slower (pitch kept) and
    every timing moves with it. At most 15 % either way, so it still sounds natural."""
    if low <= total <= high:
        return total, timings
    target = high - 0.5 if total > high else low + 0.5
    factor = min(1.15, max(0.87, total / target))  # >1 makes it shorter
    path = job_dir / "narration.wav"
    tmp = job_dir / "narration_fit.wav"
    subprocess.run([_ffmpeg(), "-y", "-v", "error", "-i", str(path), "-filter:a", f"atempo={factor:.4f}", str(tmp)],
                   check=True)
    tmp.replace(path)
    scale = 1 / factor
    for t in timings:
        t["start"], t["end"] = t["start"] * scale, t["end"] * scale
        for w in t["words"]:
            w["start"], w["end"] = w["start"] * scale, w["end"] * scale
    logs.add("voice", f"Video length {total:.0f} s kept within {low:.0f}-{high:.0f} s (voice x{factor:.2f})", level="info")
    return total * scale, timings


def narrate(lines: list, job_dir: Path, mood: str = ""):
    """Returns (total_seconds, per-line timing) and writes narration.wav."""
    s = config.settings()
    if s["voice_engine"] == "gemini" and s.get("voice_flow", "story") == "story":
        try:
            return _narrate_whole(lines, job_dir, s, mood)
        except RuntimeError as exc:  # sentence by sentence still makes a good video
            logs.add("voice", f"One-go narration did not work, reading sentence by sentence: {exc}", level="warning")
    speak = _speaker(s)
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
    _write(job_dir / "narration.wav", polish(audio))
    total = len(audio) / SR

    return total, timings


# played in turn on picture changes, so that two cuts in a row never sound the same
CUTS = ("whoosh", "swish", "shimmer", "thump")
# Effects support the voice and must never tire the viewer: all are played soft, and never on top of each other.
SOFTNESS = {"whoosh": 0.55, "swish": 0.45, "shimmer": 0.6, "thump": 0.35, "tick": 0.5, "pop": 0.45, "ding": 0.55, "boom": 0.4,
            "impact": 0.55, "riser": 0.42, "zap": 0.55, "slam": 0.6, "news": 0.7}
SFX_FOLDER = config.ROOT / "sfx"  # optional real sound files: sfx/<kind>/*.wav|mp3 are used instead of the made ones


def _fftconv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    size = len(x) + len(h) - 1
    n = 1 << (size - 1).bit_length()
    return np.fft.irfft(np.fft.rfft(x, n) * np.fft.rfft(h, n), n)[:size]


def _reverb(x: np.ndarray, seconds: float = 0.7, mix: float = 0.28) -> np.ndarray:
    """A soft room tail, so a sound does not stop dead (a clean convolution reverb)."""
    n = int(seconds * SR)
    tail = np.random.default_rng(11).standard_normal(n) * np.exp(-np.arange(n) / SR * 6.5)
    wet = _fftconv(x, tail / np.sqrt(np.sum(tail ** 2)))[: len(x) + n]
    wet = np.pad(wet, (0, len(x) + n - len(wet)))
    out = np.concatenate([x, np.zeros(n, np.float32)]) * (1 - mix) + wet * mix
    return (out / (np.max(np.abs(out)) or 1) * np.max(np.abs(x))).astype(np.float32)


def _sweep_noise(seconds: float, lo: float, hi: float, seed: int) -> np.ndarray:
    """Noise whose brightness glides from lo to hi Hz: the body of a whoosh or a riser (short-time FFT filter)."""
    size, hop = 1024, 512
    n = int(seconds * SR)
    noise = np.random.default_rng(seed).standard_normal(n + size)
    win = np.hanning(size)
    freqs = np.fft.rfftfreq(size, 1 / SR)
    frames = (n + hop - 1) // hop
    cut = np.geomspace(lo, hi, frames)
    out = np.zeros(n + size)
    for k in range(frames):
        seg = noise[k * hop: k * hop + size] * win
        gain = 1 / (1 + (freqs / cut[k]) ** 4)
        out[k * hop: k * hop + size] += np.fft.irfft(np.fft.rfft(seg) * gain, size) * win
    out = out[:n]
    return out / (np.max(np.abs(out)) or 1)


@functools.lru_cache(maxsize=None)
def _real(kind: str) -> tuple:
    """Real sound files for an effect, decoded once (empty when there are none)."""
    folder = SFX_FOLDER / kind
    if not folder.is_dir():
        return ()
    found = []
    for f in sorted(folder.iterdir()):
        if f.suffix.lower() in (".wav", ".mp3", ".ogg", ".m4a"):
            try:
                raw = subprocess.run([_ffmpeg(), "-v", "error", "-i", str(f), "-t", "4", "-ac", "1", "-ar", str(SR),
                                      "-f", "s16le", "-"], capture_output=True, check=True).stdout
                clip = np.frombuffer(raw, np.int16).astype(np.float32) / 32768
                if len(clip):
                    found.append(clip / (np.max(np.abs(clip)) or 1) * 0.6)
            except (OSError, subprocess.SubprocessError):
                pass
    return tuple(found)


def _ffmpeg() -> str:
    from . import motion
    return motion._ffmpeg()
MIN_GAP = 0.8  # seconds between two effects


@functools.lru_cache(maxsize=64)
def _effect(kind: str, n: int = 0) -> np.ndarray:
    real = _real(kind)
    if real:
        return real[n % len(real)]
    if kind == "whoosh":  # air rushing past: brightness up then down, with a room tail
        sec = 0.55
        body = np.concatenate([_sweep_noise(sec * 0.6, 300, 6000, 3 + n), _sweep_noise(sec * 0.4, 6000, 500, 5 + n)])
        t = np.arange(len(body)) / SR
        return _reverb((body * np.sin(np.pi * t / sec) ** 2 * 0.5).astype(np.float32), 0.5, 0.22)
    if kind == "zap":  # news / esports transition: a fast digital swipe with a falling synth blip
        sec = 0.24
        t = np.arange(int(sec * SR)) / SR
        air = _sweep_noise(sec, 900, 14000, 17 + n) * np.sin(np.pi * t / sec) ** 1.5
        f = 2400 * np.exp(-t * 9) + 180
        blip = np.sign(np.sin(2 * np.pi * np.cumsum(f) / SR)) * np.exp(-t * 14) * 0.35
        crushed = np.round((air * 0.7 + blip) * 12) / 12  # a little bit-crush: the digital edge of esports graphics
        return _reverb((crushed * 0.55).astype(np.float32), 0.35, 0.15)
    if kind == "slam":  # news / esports hit: a punchy sub drop, a hard transient and a short metallic ring
        t = np.arange(int(0.7 * SR)) / SR
        sub = np.sin(2 * np.pi * (70 * t - 40 * t * t)) * np.exp(-t * 7)
        click = np.random.default_rng(23).standard_normal(len(t)) * np.exp(-t * 90)
        ring = (np.sin(2 * np.pi * 2480 * t) + 0.6 * np.sin(2 * np.pi * 3720 * t)) * np.exp(-t * 16) * 0.18
        hit = np.tanh((sub * 1.2 + click * 0.5 + ring) * 1.8) * np.minimum(1, t / 0.002)
        return _reverb((hit * 0.6).astype(np.float32), 0.6, 0.2)
    if kind == "impact":  # a cinematic hit: deep body, a crack on top, a long tail
        t = np.arange(int(1.2 * SR)) / SR
        sub = np.sin(2 * np.pi * (58 * t - 18 * t * t)) * np.exp(-t * 3.2)
        crack = _sweep_noise(1.2, 4000, 300, 9) * np.exp(-t * 22)
        return _reverb(((sub * 0.9 + crack * 0.5) * np.minimum(1, t / 0.003) * 0.7).astype(np.float32), 1.2, 0.3)
    if kind == "riser":  # tension building before a reveal: rising tone and air, getting louder, then cut
        sec = 1.6
        t = np.arange(int(sec * SR)) / SR
        tone = np.sin(2 * np.pi * (180 * t + (900 - 180) / (2 * sec) * t * t))
        air = _sweep_noise(sec, 400, 9000, 13)
        return (((tone * 0.35 + air * 0.65) * (t / sec) ** 2.2) * 0.55).astype(np.float32)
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
    for when, kind in sorted(events, key=lambda e: (e[1] in CUTS + ("news", "zap", "slam"), e[0])):
        if all(abs(when - other) >= MIN_GAP for other, _ in kept):
            kept.append((when, kind))
    track = np.zeros(int(total * SR) + 3 * SR, np.float32)
    for n, (when, kind) in enumerate(kept):
        sound = _effect(kind, n % 4) * SOFTNESS[kind]
        lead = {"whoosh": 0.3, "swish": 0.2, "riser": 1.55, "zap": 0.12, "news": 0.15}.get(kind, 0)  # these build up before the moment
        a = max(0, int((when - lead) * SR))
        b = min(len(track), a + len(sound))
        if b > a:
            track[a:b] += sound[: b - a]
    _write(path, track[: int(total * SR) + 1])
