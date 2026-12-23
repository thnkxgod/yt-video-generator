"""Background music by category/mood.

Your own royalty-free songs in music/<category>/ are used first (multiple tracks per category, chosen by AI
from the video title/category). Otherwise a built-in generated track is used.
"""
import random
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from . import config, logs, motion
from .voice import SR, _write

FOLDER = config.MUSIC
AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac")
# chords as semitones above A2 (110 Hz), seconds per chord, notes per chord, drum beat, loudness of the pad
STYLES = {
    "devotional": ([(3, 10, 15), (3, 10, 15), (8, 15, 20), (3, 10, 15)], 4.0, 8, False, 0.9),
    "mystery": ([(0, 3, 7), (-4, 0, 3), (-2, 2, 5), (-5, -1, 2)], 4.0, 3, False, 0.8),
    "energetic": ([(0, 7, 12), (-4, 3, 8), (-9, -2, 3), (-2, 5, 10)], 2.0, 8, True, 0.5),
    "calm": ([(3, 7, 10), (-2, 2, 7), (0, 3, 7), (-4, 0, 3)], 3.2, 4, False, 1.0),
    "sad": ([(0, 3, 7), (-5, -2, 2), (-4, 0, 3), (-7, -4, 0)], 4.8, 2, False, 1.0),
}


def _hz(semitone: float) -> float:
    return 110.0 * 2 ** (semitone / 12)


def _loop(mood: str) -> np.ndarray:
    """One round of the chord progression; it is repeated to fill the video."""
    chords, seconds, notes, beat, pad_level = STYLES[mood]
    n = int(seconds * SR)
    t = np.arange(n) / SR
    env = np.minimum(1, t / 0.5) * np.clip((seconds - t) / 0.7, 0, 1)
    out = []
    for chord in chords:
        pad = sum(np.sin(2 * np.pi * _hz(s) * t) + 0.3 * np.sin(2 * np.pi * _hz(s) * 1.003 * t) for s in chord)
        part = pad / len(chord) * env * pad_level
        step = seconds / notes
        for i in range(notes):  # soft plucked or bell notes on top
            a = int(i * step * SR)
            local = t[: n - a]
            freq = _hz(chord[i % len(chord)] + 12)
            ring = 4.5 if mood == "devotional" else 7.0
            tone = np.sin(2 * np.pi * freq * local) + 0.4 * np.sin(2 * np.pi * freq * 2.01 * local)
            part[a:] += 0.35 * tone * np.exp(-local * ring) * np.minimum(1, local / 0.005)
        if beat:
            for i in range(int(seconds / 0.5)):
                a = int(i * 0.5 * SR)
                local = t[: int(0.18 * SR)]
                part[a: a + len(local)] += 1.1 * np.sin(2 * np.pi * (50 + 90 * np.exp(-local * 30)) * local) * np.exp(-local * 18)
        out.append(part)
    loop = np.concatenate(out)
    return (loop / np.max(np.abs(loop)) * 0.3).astype(np.float32)


def slug(name: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "-", str(name or "").strip().lower()).strip("-_")[:40]
    if not clean or clean in ("auto", "off", ".", ".."):
        raise RuntimeError("Enter a valid category name (letters or numbers).")
    return clean


def tracks_in(category: str) -> list[Path]:
    folder = FOLDER / category
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTS)


def categories() -> list[dict]:
    FOLDER.mkdir(parents=True, exist_ok=True)
    names = list(STYLES.keys())
    custom = sorted(p.name for p in FOLDER.iterdir() if p.is_dir() and p.name not in STYLES)
    out = []
    for name in names + custom:
        (FOLDER / name).mkdir(exist_ok=True)
        tracks = [{"name": p.name, "size": p.stat().st_size} for p in tracks_in(name)]
        out.append({"name": name, "builtin": name in STYLES, "tracks": tracks})
    return out


def category_names() -> list[str]:
    return [c["name"] for c in categories()]


def create_category(name: str) -> str:
    cat = slug(name)
    (FOLDER / cat).mkdir(parents=True, exist_ok=True)
    return cat


def delete_category(name: str) -> None:
    cat = slug(name)
    if cat in STYLES:
        raise RuntimeError("Built-in categories cannot be deleted.")
    folder = (FOLDER / cat).resolve()
    if folder.parent != FOLDER.resolve() or not folder.is_dir():
        raise RuntimeError("Category not found.")
    shutil.rmtree(folder)
    if config.settings().get("music") == cat:
        config.save_settings({"music": "auto"})


def add_tracks(category: str, files: list) -> list[str]:
    cat = slug(category)
    folder = FOLDER / cat
    folder.mkdir(parents=True, exist_ok=True)
    saved = []
    for storage in files:
        raw_name = Path(getattr(storage, "filename", "") or "").name
        if not raw_name:
            continue
        ext = Path(raw_name).suffix.lower()
        if ext not in AUDIO_EXTS:
            raise RuntimeError(f"Unsupported audio file '{raw_name}'. Use mp3, wav, m4a, ogg, aac or flac.")
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(raw_name).stem).strip("._-") or "track"
        safe_name = f"{stem[:80]}{ext}"
        storage.save(folder / safe_name)
        saved.append(safe_name)
    if not saved:
        raise RuntimeError("Choose one or more audio files first.")
    return saved


def track_path(category: str, filename: str) -> Path:
    cat = slug(category)
    folder = (FOLDER / cat).resolve()
    target = (folder / Path(filename).name).resolve()
    if target.parent != folder or not target.is_file() or target.suffix.lower() not in AUDIO_EXTS:
        raise RuntimeError("Audio file not found.")
    return target


def delete_track(category: str, filename: str) -> None:
    track_path(category, filename).unlink()


def move_track(from_category: str, to_category: str, filename: str) -> str:
    """Move a custom audio track from one category folder to another."""
    src_cat = slug(from_category)
    dst_cat = slug(to_category)
    if src_cat == dst_cat:
        raise RuntimeError("Choose a different destination category.")
    src = track_path(src_cat, filename)
    dst_dir = FOLDER / dst_cat
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / src.name
    if dst.exists():
        i = 2
        while (dst_dir / f"{src.stem}_{i}{src.suffix}").exists():
            i += 1
        dst = dst_dir / f"{src.stem}_{i}{src.suffix}"
    src.replace(dst)
    return dst.name


def _low_cut(audio: np.ndarray, low_hz: float = 150.0, high_hz: float = 260.0) -> np.ndarray:
    """Zero-phase high-pass filter so sub-bass and low mids never muddy the voice."""
    if len(audio) < 64:
        return audio
    freqs = np.fft.rfftfreq(len(audio), d=1.0 / SR)
    gain = np.clip((freqs - low_hz) / max(1.0, high_hz - low_hz), 0.0, 1.0)
    gain = (gain * gain * (3.0 - 2.0 * gain)).astype(np.float32)  # smooth raised-cosine roll-off
    return np.fft.irfft(np.fft.rfft(audio.astype(np.float32)) * gain, n=len(audio)).astype(np.float32)


def _bed_mix(audio: np.ndarray, seconds: float, target_rms: float = 0.08) -> np.ndarray:
    """Loop/trim to `seconds`, apply low-cut filter, soft RMS normalization, and gentle fade-in/out."""
    total = max(1, int(seconds * SR) + 1)
    if len(audio) < total:
        audio = np.tile(audio, total // max(1, len(audio)) + 1)
    audio = audio[:total].astype(np.float32)
    audio = _low_cut(audio)
    active = audio[np.abs(audio) > 0.002]
    rms = float(np.sqrt(np.mean(active ** 2))) if len(active) else 0.0
    if rms > 1e-6:
        audio = audio * (target_rms / rms)
    peak = float(np.max(np.abs(audio)))
    if peak > 0.7:
        audio = audio * (0.7 / peak)
    t = np.arange(total, dtype=np.float32) / SR
    fade_in = np.clip(t / 0.35, 0.0, 1.0)
    fade_out = np.clip((seconds - t) / 1.5, 0.0, 1.0)
    return (audio * fade_in * fade_out).astype(np.float32)


def _load_audio(path: Path) -> np.ndarray:
    """Decode any supported audio file to mono float32 at SR Hz using ffmpeg."""
    with tempfile.TemporaryDirectory(prefix="music_dec_") as td:
        wav_path = Path(td) / "decoded.wav"
        subprocess.run(
            [motion._ffmpeg(), "-y", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "wav", str(wav_path)],
            check=True, capture_output=True,
        )
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.readframes(wf.getnframes())
    return (np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0).copy()


def make(mood: str, seconds: float, job_dir: Path, track_name: str = "") -> str:
    """Returns the file (inside job_dir) to play under the voice, or "" for no music."""
    chosen = config.settings()["music"]
    mood = mood if chosen == "auto" else chosen
    if mood == "off":
        return ""
    own = tracks_in(mood)
    if own:
        song = next((p for p in own if p.name == track_name), None) or random.choice(own)
        try:
            bed = _bed_mix(_load_audio(song), seconds)
            if len(bed):
                _write(job_dir / "music_own.wav", bed)
                return "music_own.wav"
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            logs.add("music", f"Could not filter '{song.name}', using original file ({exc})", level="warning")
        target = job_dir / f"music_own{song.suffix.lower()}"
        shutil.copyfile(song, target)
        return target.name
    if mood not in STYLES:
        logs.add("music", f"Category '{mood}' has no music files yet; using calm music", level="warning")
        mood = "calm"
    _write(job_dir / "music.wav", _bed_mix(_loop(mood), seconds))
    return "music.wav"
