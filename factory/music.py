"""Background music by category/mood.

Your own royalty-free songs in music/<category>/ are used first (multiple tracks per category, chosen by AI
from the video title/category). Otherwise a built-in generated track is used.
"""
import json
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


def _news_loop() -> np.ndarray:
    """An intense breaking-news bed made here (no licence needed), 128 beats a minute in D minor: a kick on every
    beat, a clap on 2 and 4, a ticking clock, a driving sixteenth-note bass, hard synth stabs, a low tension drone and
    a rising swell into each loop. 7.5 seconds, repeated to fill the video."""
    beat, bars = 60 / 128, 4
    n = int(beat * 4 * bars * SR)
    out = np.zeros(n, np.float32)
    rng = np.random.default_rng(7)

    def put(at, sound):
        a = int(at * SR)
        if a < n:
            out[a: a + len(sound)] += sound[: n - a]

    def saw(freq, secs, bright=9):
        t = np.arange(int(secs * SR)) / SR
        return sum(np.sin(2 * np.pi * freq * k * t) / k for k in range(1, bright)) * 0.6

    tick_t = np.arange(int(0.025 * SR)) / SR
    tick = rng.standard_normal(len(tick_t)) * np.exp(-tick_t * 200)
    kick_t = np.arange(int(0.25 * SR)) / SR
    kick = np.tanh(np.sin(2 * np.pi * (45 + 130 * np.exp(-kick_t * 40)) * kick_t) * np.exp(-kick_t * 12) * 2.2)
    clap_t = np.arange(int(0.18 * SR)) / SR
    clap = rng.standard_normal(len(clap_t)) * (np.exp(-clap_t * 30) + 0.5 * np.exp(-np.abs(clap_t - 0.012) * 400))
    roots = [2, 2, -2, 0]  # Dm, Dm, Bb, C
    for bar in range(bars):
        root = roots[bar]
        for step in range(16):
            at = (bar * 4 + step / 4) * beat
            put(at, tick * (0.5 if step % 2 == 0 else 0.22))
            secs = beat / 4 * 0.85  # the driving sixteenth-note bass
            t = np.arange(int(secs * SR)) / SR
            put(at, saw(_hz(root - 12 + (12 if step % 8 == 7 else 0)), secs, 7) * np.exp(-t * 9) * 0.42)
            if step % 4 == 0:
                put(at, kick * 1.3)
            if step % 8 == 4:
                put(at, clap * 0.5)
        stab_secs = 0.3
        t = np.arange(int(stab_secs * SR)) / SR
        for hit in (0, 2.5):  # two hard stabs a bar
            put((bar * 4 + hit) * beat, sum(saw(_hz(c), stab_secs) for c in (root + 12, root + 15, root + 19)) / 3
                * np.exp(-t * 8) * 0.55)
    t = np.arange(n) / SR
    out += (np.sin(2 * np.pi * _hz(-10) * t) + 0.5 * np.sin(2 * np.pi * _hz(-10) * 1.005 * t)) * 0.08  # tension drone
    swell = int(4 * beat * SR)
    st = np.arange(swell) / SR
    out[n - swell:] += (rng.standard_normal(swell) * 0.1 + np.sin(2 * np.pi * (300 + 900 * st / st[-1]) * st) * 0.05) \
        * (st / st[-1]) ** 2.5
    return (out / np.max(np.abs(out)) * 0.32).astype(np.float32)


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


def library() -> dict:
    """music/library.json: {"tracks": {category: {file: "what it feels like / what it suits"}}, "credits": {file: line}}.
    The notes let the AI match a track to the video's title; a credit line goes into the description when a track's
    licence asks for it (Kevin MacLeod, CC BY 4.0)."""
    try:
        return json.loads((FOLDER / "library.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def note(category: str, filename: str) -> str:
    return str(library().get("tracks", {}).get(category, {}).get(filename, ""))


def credit(filename: str) -> str:
    return str(library().get("credits", {}).get(Path(filename).name, ""))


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
        tracks = [{"name": p.name, "size": p.stat().st_size, "note": note(name, p.name)} for p in tracks_in(name)]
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
    """Returns the file (inside job_dir) to play under the voice, or "" for no music. The song used is written to
    job_dir/music_used.txt, so its credit line can go into the description."""
    (job_dir / "music_used.txt").unlink(missing_ok=True)
    chosen = config.settings()["music"]
    mood = mood if chosen == "auto" else chosen
    if mood == "off":
        return ""
    own = tracks_in(mood)
    if own:
        song = next((p for p in own if p.name == track_name), None) or random.choice(own)
        (job_dir / "music_used.txt").write_text(song.name, encoding="utf-8")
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
    if mood == "news":  # no news songs added on the dashboard: the news bed made here
        _write(job_dir / "music.wav", _bed_mix(_news_loop(), seconds))
        return "music.wav"
    if mood not in STYLES:
        logs.add("music", f"Category '{mood}' has no music files yet; using calm music", level="warning")
        mood = "calm"
    _write(job_dir / "music.wav", _bed_mix(_loop(mood), seconds))
    return "music.wav"


LIBRARY_TAG = "music-library"


def download_library() -> int:
    """On GitHub's machine: the background music, from the private draft release "music-library". Each song is its
    own file there, named "<category>__<file>.mp3" (added and removed on the dashboard's Music page), and
    notes.json holds what each song feels like. The songs are not in the repository: the repo is public and some
    song licences do not allow sharing the files. Returns the number of songs, 0 when there is none (generated music)."""
    import os
    import requests
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not (token and repo):
        return 0
    head = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    try:
        rels = requests.get(f"https://api.github.com/repos/{repo}/releases", headers=head, params={"per_page": 100},
                            timeout=30).json()
        rel = next((r for r in rels if r.get("tag_name") == LIBRARY_TAG), None)
        if not rel:
            return 0
        assets = requests.get(f"https://api.github.com/repos/{repo}/releases/{rel['id']}/assets", headers=head,
                              params={"per_page": 100}, timeout=30).json()
        got = 0
        for asset in assets:
            name = asset["name"]
            if name != "notes.json" and not ("__" in name and Path(name).suffix.lower() in AUDIO_EXTS):
                continue
            with requests.get(asset["url"], headers={**head, "Accept": "application/octet-stream"}, stream=True,
                              timeout=300) as res:
                res.raise_for_status()
                if name == "notes.json":
                    FOLDER.mkdir(parents=True, exist_ok=True)
                    (FOLDER / "library.json").write_bytes(res.content)
                    continue
                cat, file = name.split("__", 1)
                # "sfx-<kind>" holds sound effects (e.g. sfx-news: the news transition sounds), the rest is music
                where = config.ROOT / "sfx" / cat[4:] if cat.startswith("sfx-") else FOLDER / slug(cat)
                where.mkdir(parents=True, exist_ok=True)
                with open(where / Path(file).name, "wb") as out:
                    for chunk in res.iter_content(1 << 20):
                        out.write(chunk)
                got += 1
        return got
    except (requests.RequestException, OSError, ValueError, RuntimeError) as exc:
        logs.add("music", f"The music library could not be downloaded ({exc}); generated music is used", level="warning")
        return 0


if __name__ == "__main__":
    print(f"Background music: {download_library()} songs")
