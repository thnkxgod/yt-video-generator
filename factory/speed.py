"""Fits the video render to the computer it runs on.

How many frames are drawn at once follows the CPU and memory. Whether the graphics card helps differs from
PC to PC, so it is timed once on the first video and remembered in data/speed.json.
"""
import ctypes
import json
import os
import platform
import time

from . import config, logs

SAMPLE = "--frames=0-119"  # four seconds of the real video are enough to compare
ENCODER = "--x264-preset=veryfast"  # much quicker to write the file, no visible difference


def _memory_gb() -> float:
    try:
        if os.name == "nt":
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("rest", ctypes.c_ulonglong * 6)]
            status = Status(length=ctypes.sizeof(Status))
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            return status.total / 2**30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    except (AttributeError, OSError, ValueError):
        return 8.0


def concurrency(fast: bool = False) -> int:
    """One core stays free for the rest of the PC; each drawing tab needs about 1.2-1.5 GB."""
    if fast:
        return max(1, min((os.cpu_count() or 2) - 1, int(_memory_gb() / 1.15), 12))
    return max(1, min((os.cpu_count() or 2) - 1, int(_memory_gb() / 1.5), 8))


def _file():
    return config.DATA / "speed.json"


def _machine() -> str:
    return f"{platform.node()}|{os.cpu_count()}"


def _remember(gl: str) -> None:
    config.DATA.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps({"machine": _machine(), "gl": gl}), encoding="utf-8")


def _saved():
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return data["gl"] if data["machine"] == _machine() else None
    except (OSError, ValueError, KeyError):
        return None


def _options(gl: str, webgl: bool = False, fast: bool = False, hw_accel: bool = False) -> list:
    if webgl and not gl:
        gl = "swangle"  # picture motion needs WebGL; without a graphics card the processor draws it
    if fast and hw_accel:
        opts = [f"--concurrency={concurrency(fast)}", "--hardware-acceleration=if-possible"]
    else:
        preset = "--x264-preset=ultrafast" if fast else ENCODER
        opts = [f"--concurrency={concurrency(fast)}", preset]
    return opts + ([f"--gl={gl}"] if gl else [])


def _measure(run, out, shared: list, webgl: bool) -> str:
    """Time a short piece with and without the graphics card; keep it only if clearly faster."""
    took = {}
    for gl in ("", "angle"):
        began = time.time()
        try:
            run(["render", "video/src/index.ts", "Reel", str(out), SAMPLE, *_options(gl, webgl), *shared])
            took[gl] = time.time() - began
        except RuntimeError:
            took[gl] = float("inf")
    out.unlink(missing_ok=True)
    best = "angle" if took["angle"] < took[""] * 0.9 else ""
    logs.add("speed", f"Render test: without graphics card {took['']:.0f}s, with it {took['angle']:.0f}s; "
                      f"using {'the graphics card' if best else 'the processor only'}", level="info")
    return best


def render(run, out, shared: list, on_frames, webgl: bool = False, fast: bool = False) -> None:
    """run(args, on_frames) calls Remotion and raises RuntimeError when it fails."""
    command = ["render", "video/src/index.ts", "Reel", str(out)]
    if fast:
        try:
            run([*command, *_options("angle", webgl, fast=True, hw_accel=True), *shared], on_frames)
            return
        except RuntimeError:
            logs.add("speed", "Fast GPU render failed; falling back to CPU fast render", level="warning")
            run([*command, *_options("", webgl, fast=True, hw_accel=False), *shared], on_frames)
            return
    gl = _saved()
    if gl is None:
        gl = _measure(run, out.with_name("speedtest.mp4"), shared, webgl)
        _remember(gl)
    try:
        run([*command, *_options(gl, webgl), *shared], on_frames)
    except RuntimeError:
        if not gl:
            raise
        # graphics drivers can fail on long videos: finish this one without it and stop using it
        logs.add("speed", "Rendering with the graphics card failed; trying again without it", level="warning")
        _remember("")
        run([*command, *_options("", webgl), *shared], on_frames)
