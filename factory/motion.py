"""Depth motion: works out how near each part of a still picture is, so that the camera can move around it.

The depth model runs on this PC (Depth Anything V2 Small, Apache 2.0). The movement itself is drawn during the
video render, on the graphics card when there is one (video/src/DepthPicture.tsx).
"""
import functools
import hashlib
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

import numpy as np
import requests

from . import config, device

MODEL = config.ROOT / "models" / "depth_anything_v2_small_q.onnx"
MODEL_URL = ("https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/"
             "onnx/model_quantized.onnx")
MODEL_SHA256 = "fcf51f1b230362b28690bb9d1809bf0431f29cad20534e3f589bd7285547f20d"
MOVES = ("push", "orbit", "rise", "pull")  # taken in turn, so two pictures in a row never move alike
GRID = 4  # the depth map keeps every 4th pixel: it is smooth, so nothing is lost


def _ffmpeg() -> str:
    found = sorted(config.ROOT.glob("node_modules/@remotion/compositor-*/ffmpeg*"))
    exe = next((str(p) for p in found if p.name in ("ffmpeg", "ffmpeg.exe")), shutil.which("ffmpeg"))
    if not exe:
        raise RuntimeError("ffmpeg not found. Run npm install.")
    return exe


@functools.lru_cache(maxsize=1)
def _session():
    import onnxruntime as ort

    if not MODEL.is_file():  # downloaded once, like the voice models
        data = requests.get(MODEL_URL, timeout=600).content
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise RuntimeError("The depth model download is damaged or has changed.")
        MODEL.parent.mkdir(exist_ok=True)
        MODEL.write_bytes(data)

    def build(providers):
        options = ort.SessionOptions()
        if providers[0] == "DmlExecutionProvider":
            options.enable_mem_pattern = False  # DirectML does not allow it
        return ort.InferenceSession(str(MODEL), options, providers=providers)

    def trial(session):  # a picture of the size really used
        session.run(None, {session.get_inputs()[0].name: np.zeros((1, 3, 924, 518), np.float32)})

    return device.load("Picture motion", build, trial)


def _load(path: Path, width: int, height: int) -> np.ndarray:
    """The picture cropped to fill width x height, as RGB."""
    raw = subprocess.run(  # Remotion's ffmpeg is a small build: raw pixels through image2pipe is what it can do
        [_ffmpeg(), "-v", "error", "-i", str(path), "-vf",
         f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},format=rgb24",
         "-frames:v", "1", "-c:v", "rawvideo", "-f", "image2pipe", "-"],
        check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(height, width, 3)


def _bilinear(img: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """img[y, x] for fractional positions in a 2D array."""
    h, w = img.shape
    x = np.clip(x, 0, w - 1.001)
    y = np.clip(y, 0, h - 1.001)
    x0, y0 = x.astype(np.int32), y.astype(np.int32)
    fx, fy = x - x0, y - y0
    flat, i = img.ravel(), y0 * w + x0
    top = flat.take(i) * (1 - fx) + flat.take(i + 1) * fx
    bottom = flat.take(i + w) * (1 - fx) + flat.take(i + w + 1) * fx
    return top * (1 - fy) + bottom * fy


def _depth(path: Path, width: int, height: int) -> np.ndarray:
    """How near each grid point is (1 = closest)."""
    session = _session()
    scale = 924 / max(width, height)
    w, h = (max(14, round(side * scale / 14) * 14) for side in (width, height))  # the model wants multiples of 14
    x = (_load(path, w, h) / 255 - [0.485, 0.456, 0.406]) / [0.229, 0.224, 0.225]
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    d = np.squeeze(session.run(None, {session.get_inputs()[0].name: x})[0]).astype(np.float32)
    d = (d - d.min()) / (d.max() - d.min() + 1e-6)
    gy, gx = np.mgrid[0: height // GRID + 1, 0: width // GRID + 1].astype(np.float32)
    d = _bilinear(d, gx * GRID * (d.shape[1] - 1) / width, gy * GRID * (d.shape[0] - 1) / height)

    def around(d, size, axis):
        padded = np.pad(d, [(size // 2, size // 2) if a == axis else (0, 0) for a in (0, 1)], mode="edge")
        return [np.take(padded, range(k, k + d.shape[axis]), axis) for k in range(size)]

    for axis in (0, 1):  # grow near things a little: a face or a nose then moves whole, the background stretches
        d = np.maximum.reduce(around(d, 7, axis))
    for axis in (0, 1, 0, 1):  # a wide soft edge: a step sharper than the movement tears the picture
        d = np.mean(around(d, 13, axis), axis=0)
    return d.astype(np.float32)


def _png(pixels: np.ndarray) -> bytes:
    """A grey (height, width) or colour (height, width, 3) picture as a PNG file."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    height, width = pixels.shape[:2]
    kind = 2 if pixels.ndim == 3 else 0  # PNG's numbers for colour and grey
    rows = np.zeros((height, pixels[0].size + 1), np.uint8)  # the first byte of a row says "not filtered"
    rows[:, 1:] = pixels.reshape(height, -1)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, kind, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), 6)) + chunk(b"IEND", b""))


def _fresh(made: Path, source: Path) -> bool:
    return made.is_file() and made.stat().st_mtime >= source.stat().st_mtime


def widen(job_dir: Path, picture: str, width: int, height: int) -> str:
    """Makes a square or tall picture fit a wide frame without cutting heads off: the whole picture stays, and its
    own blurred surroundings continue to both sides. Returns the new file's name, or "" if the picture fits already."""
    name = f"w_{Path(picture).stem}.png"
    if _fresh(job_dir / name, job_dir / picture):
        return name
    raw = subprocess.run(
        [_ffmpeg(), "-v", "error", "-i", str(job_dir / picture), "-vf", f"scale=-2:{height},format=rgb24",
         "-frames:v", "1", "-c:v", "rawvideo", "-f", "image2pipe", "-"], check=True, capture_output=True).stdout
    sharp = np.frombuffer(raw, np.uint8).reshape(height, -1, 3)
    inner = sharp.shape[1]
    if inner > width * 0.95:
        return ""
    left = (width - inner) // 2
    # mirrored at the edges, so that light and colours carry on with no visible line
    full = np.pad(sharp, ((0, 0), (left, width - inner - left), (0, 0)), mode="symmetric").astype(np.float32)
    cell = 8  # blurring a small copy looks the same and is much quicker
    small = full[: height // cell * cell, : width // cell * cell]
    small = small.reshape(height // cell, cell, width // cell, cell, 3).mean(axis=(1, 3))
    for axis in (0, 1, 0, 1, 0, 1):
        ends = [(5, 5) if a == axis else (0, 0) for a in range(3)]
        padded = np.pad(small, ends, mode="edge")
        small = np.mean([np.take(padded, range(k, k + small.shape[axis]), axis) for k in range(11)], axis=0)
    gy, gx = np.mgrid[0:height, 0:width].astype(np.float32)
    gx, gy = (gx + 0.5) / cell - 0.5, (gy + 0.5) / cell - 0.5
    soft = np.stack([_bilinear(small[:, :, c], gx, gy) for c in range(3)], axis=2)
    inside = np.minimum(np.arange(width) - left, left + inner - 1 - np.arange(width))  # below 0 = outside the picture
    keep = np.clip((inside + 40) / 110, 0, 1)
    keep = (keep * keep * (3 - 2 * keep))[None, :, None]
    (job_dir / name).write_bytes(_png(np.clip(full * keep + soft * (1 - keep), 0, 255).astype(np.uint8)))
    return name


def depth_map(job_dir: Path, picture: str, width: int, height: int) -> str:
    """Returns the depth picture's file name inside job_dir. One already made for the same picture is kept."""
    name = f"d_{Path(picture).stem}.png"
    if not _fresh(job_dir / name, job_dir / picture):
        near = _depth(job_dir / picture, width, height)
        (job_dir / name).write_bytes(_png(np.round(near * 255).astype(np.uint8)))
    return name


def move_for(turn: int) -> str:
    """`turn` counts only the pictures that move, so scenes with an animation card do not use up a kind of movement."""
    return MOVES[turn % len(MOVES)]
