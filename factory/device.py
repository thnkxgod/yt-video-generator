"""Runs the local AI models (voices, depth) on whichever is quicker on this PC: graphics card or processor.

Which graphics cards can be used depends on the onnxruntime package installed: onnxruntime-directml (any
DirectX 12 card on Windows), onnxruntime-gpu (NVIDIA) or the standard one on a Mac. A small built-in graphics
chip is often slower than the processor, so both are timed once and the answer is kept in data/device.json.
"""
import json
import time

from . import config, logs

CPU = "CPUExecutionProvider"
GPUS = {"CUDAExecutionProvider": "NVIDIA graphics card", "DmlExecutionProvider": "graphics card (DirectML)",
        "CoreMLExecutionProvider": "Apple graphics chip"}


def providers() -> list:
    """Best first. The processor is always the last resort."""
    import onnxruntime as ort

    found = ort.get_available_providers()
    return [p for p in GPUS if p in found] + [CPU]


def name() -> str:
    first = providers()[0]
    if first == CPU:
        return "processor (no graphics card support found)"
    return f"{GPUS[first]} or processor, whichever is quicker"


def _took(model, trial) -> float:
    trial(model)  # the first run sets things up and is not counted
    start = time.perf_counter()
    trial(model)
    return time.perf_counter() - start


def load(what: str, build, trial):
    """build(providers) makes the model, trial(model) runs it once. A graphics card that fails is not a failed video."""
    order = providers()
    if order[0] == CPU:
        return build([CPU])
    saved = config.DATA / "device.json"
    try:
        known = json.loads(saved.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    key = f"{what}: {order[0]}"  # a different card or package is measured again
    try:
        if key in known:
            return build(order if known[key] else [CPU])
        processor, card = build([CPU]), build(order)
        slow, fast = _took(processor, trial), _took(card, trial)
    except Exception as exc:  # old drivers and unsupported model parts raise many kinds of errors
        logs.add("device", f"{what}: the graphics card did not work, using the processor ({exc})", level="warning")
        return build([CPU])
    known[key] = fast < slow
    config.DATA.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(known, indent=1), encoding="utf-8")
    logs.add("device", f"{what}: graphics card {fast:.1f}s, processor {slow:.1f}s. "
                       f"Using the {'graphics card' if known[key] else 'processor'}.")
    return card if known[key] else processor
