"""Video mode: AI video clips for every line, made on Kaggle's free GPU with the open LTX-Video model.

GitHub's machine has no GPU, so a private Kaggle notebook is pushed with the scene of each line, runs there (about
30 free GPU hours a week), and its clips are downloaded back. Each clip is as long as its line is spoken. Needs the
Kaggle CLI (pip install kaggle) and a Kaggle API token in KAGGLE_API_TOKEN (or ~/.kaggle/access_token).
"""
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import logs

FPS = 24
MAX_FRAMES = 161  # about 6.7 s: the model's sweet spot; a longer line holds its last frame under a slow zoom
SIZES = {"9:16": (512, 768), "16:9": (768, 512), "1:1": (640, 640), "4:5": (576, 704)}  # multiples of 32
# The open video models that fit Kaggle's free T4 GPU. ltx: fast. wan: smoother motion, slower (16 frames a second).
MODELS = {
    "ltx": {"name": "LTX-Video (fast)", "repo": "Lightricks/LTX-Video", "pipe": "LTXPipeline", "fps": 24, "steps": 30,
            "sizes": SIZES},
    "wan": {"name": "Wan 2.1 (better motion, slower)", "repo": "Wan-AI/Wan2.1-T2V-1.3B-Diffusers", "pipe": "WanPipeline",
            "fps": 16, "steps": 30, "sizes": {"9:16": (480, 832), "16:9": (832, 480), "1:1": (624, 624), "4:5": (512, 640)}},
}
WAIT_HOURS = 4.0

SCRIPT = r'''
# Made by the video generator: one AI video clip per line (LTX-Video), saved as clip_<n>.mp4.
import json, subprocess, sys, time
t0 = time.time()
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "diffusers>=0.32", "transformers", "accelerate",
                "sentencepiece", "imageio", "imageio-ffmpeg"], check=True)
import torch
import diffusers
from diffusers.utils import export_to_video
JOB = json.loads(__JOB__)
pipe = getattr(diffusers, JOB["pipe"]).from_pretrained(JOB["repo"], torch_dtype=torch.float16)
pipe.enable_model_cpu_offload()
if hasattr(pipe.vae, "enable_tiling"):
    pipe.vae.enable_tiling()
neg = ("worst quality, low quality, blurry, jittery, distorted, deformed face, extra limbs, watermark, text, letters, "
       "subtitles, logo")
done = []
for clip in JOB["clips"]:
    t = time.time()
    try:
        frames = pipe(prompt=clip["prompt"], negative_prompt=neg, width=JOB["width"], height=JOB["height"],
                      num_frames=clip["frames"], num_inference_steps=JOB["steps"], guidance_scale=JOB["guidance"],
                      generator=torch.Generator("cpu").manual_seed(clip["n"] + 11)).frames[0]
        export_to_video(frames, f"/kaggle/working/clip_{clip['n']}.mp4", fps=JOB["fps"])
        done.append({"n": clip["n"], "took": round(time.time() - t)})
    except Exception as exc:
        done.append({"n": clip["n"], "error": str(exc)[:300]})
        torch.cuda.empty_cache()
    json.dump({"done": done, "total": round(time.time() - t0)}, open("/kaggle/working/done.json", "w"))
    print(done[-1], flush=True)
'''


def available() -> bool:
    token = os.environ.get("KAGGLE_API_TOKEN") or (Path.home() / ".kaggle" / "access_token").is_file()
    return bool(token) and shutil.which("kaggle") is not None


def _kaggle(*args, timeout=300) -> str:
    res = subprocess.run(["kaggle", *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                         errors="replace")
    if res.returncode:
        raise RuntimeError(f"kaggle {args[0]} {args[1] if len(args) > 1 else ''}: {(res.stderr or res.stdout).strip()[:300]}")
    return res.stdout


def _user() -> str:
    if os.environ.get("KAGGLE_USERNAME"):
        return os.environ["KAGGLE_USERNAME"].strip()
    out = _kaggle("config", "view")
    found = re.search(r"username:\s*(\S+)", out)
    if not found or found[1] == "None":
        raise RuntimeError("Kaggle is not signed in (no username).")
    return found[1]


def frames_for(seconds: float, fps: int = FPS) -> int:
    """LTX wants 8k+1 frames and Wan 4k+1; a little longer than the line so the next picture fades in over it."""
    top = int(MAX_FRAMES * fps / FPS) // 8 * 8 + 1
    want = min(top, max(33, math.ceil((seconds + 0.5) * fps)))
    return min(top, (want - 1 + 7) // 8 * 8 + 1)


def scene(line: dict) -> str:
    show = str(line.get("show") or line.get("say") or "").strip()
    return (f"{show}. Cinematic, realistic, well lit and clearly visible, bright vivid colours, rich detail, smooth slow "
            f"camera movement, natural motion, soft dramatic light, film look")


# Modal's H100 is fast enough for a sharper picture and more steps than Kaggle's T4.
MODAL_SIZES = {"ltx": {"9:16": (576, 1024), "16:9": (1024, 576), "1:1": (768, 768), "4:5": (640, 800)},
               "wan": {"9:16": (480, 832), "16:9": (832, 480), "1:1": (624, 624), "4:5": (512, 640)}}


def make_clips(job_id: str, lines: list, seconds: list, job_dir: Path, aspect: str = "9:16", on_progress=None,
               model: str = "ltx", gpu: str = "modal") -> list:
    """Returns one item per line, {file, kind: "video", source} or None where no clip came back.
    gpu: "modal" (fast H100 from Modal's free monthly credits, the default) or "kaggle" (free T4, slower, a queue)."""
    if gpu != "kaggle":
        try:
            return _modal_clips(job_id, lines, seconds, job_dir, aspect, model)
        except Exception as exc:  # no payment method on Modal, no token, Modal down...: Kaggle makes them instead
            logs.add("video mode", f"Modal could not make the clips, using Kaggle instead: {exc}", level="warning", job=job_id)
            if not available():
                raise RuntimeError(f"Modal failed ({exc}) and Kaggle is not set up.")
    m = MODELS.get(model, MODELS["ltx"])
    width, height = m["sizes"].get(aspect, m["sizes"]["9:16"])
    clips = [{"n": i, "prompt": scene(ln)[:900], "frames": frames_for(sec, m["fps"])}
             for i, (ln, sec) in enumerate(zip(lines, seconds)) if not ln.get("graphic")]
    job = {"clips": clips, "width": width, "height": height, "steps": m["steps"], "fps": m["fps"], "repo": m["repo"],
           "pipe": m["pipe"], "guidance": 3.0 if model == "ltx" else 5.0}
    user = _user()
    slug = f"{user}/yt-video-clips"
    with tempfile.TemporaryDirectory(prefix="kaggle_job_") as td:
        folder = Path(td)
        (folder / "clips.py").write_text(SCRIPT.replace("__JOB__", json.dumps(json.dumps(job))), encoding="utf-8")
        (folder / "kernel-metadata.json").write_text(json.dumps({
            "id": slug, "title": "yt video clips", "code_file": "clips.py", "language": "python",
            "kernel_type": "script", "is_private": True, "enable_gpu": True, "enable_internet": True,
            "machine_shape": "NvidiaTeslaT4", "dataset_sources": [], "competition_sources": [], "kernel_sources": []}),
            encoding="utf-8")
        _kaggle("kernels", "push", "-p", str(folder))
    logs.add("video mode", f"{len(clips)} clips sent to Kaggle: {m['name']}, {width}x{height}", job=job_id, level="info")
    start, status = time.time(), ""
    while time.time() - start < WAIT_HOURS * 3600:
        time.sleep(60)
        try:
            status = _kaggle("kernels", "status", slug).strip().lower()
        except RuntimeError as exc:
            status = str(exc).lower()
            continue
        if on_progress:
            on_progress(time.time() - start)
        if any(word in status for word in ("complete", "error", "cancel")):
            break
    out = job_dir / "kaggle"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    try:
        _kaggle("kernels", "output", slug, "-p", str(out), "--force", timeout=900)
    except RuntimeError as exc:
        raise RuntimeError(f"Kaggle clips could not be downloaded ({status or 'no status'}): {exc}")
    try:
        report = json.loads((out / "done.json").read_text(encoding="utf-8"))
        logs.add("video mode", f"Kaggle made {sum(1 for d in report['done'] if 'took' in d)} of {len(clips)} clips "
                 f"in {report.get('total', 0) // 60} min", json.dumps(report)[:1500], job=job_id, level="info")
    except (OSError, ValueError, KeyError):
        pass
    items = []
    for i in range(len(lines)):
        src = out / f"clip_{i}.mp4"
        if src.is_file() and src.stat().st_size > 10_000:
            dst = job_dir / f"k{i}.mp4"
            shutil.copyfile(src, dst)
            items.append({"file": dst.name, "kind": "video", "source": "kaggle video"})
        else:
            items.append(None)
    if not any(items):
        raise RuntimeError(f"Kaggle made no clips ({status or 'no status'}).")
    return items


def _modal_clips(job_id: str, lines: list, seconds: list, job_dir: Path, aspect: str, model: str) -> list:
    from . import modal_app  # needs the modal package and MODAL_TOKEN_ID / MODAL_TOKEN_SECRET
    m = MODELS.get(model, MODELS["ltx"])
    width, height = MODAL_SIZES.get(model, MODAL_SIZES["ltx"]).get(aspect, (576, 1024))
    clips = [{"n": i, "prompt": scene(ln)[:900], "frames": frames_for(sec, m["fps"])}
             for i, (ln, sec) in enumerate(zip(lines, seconds)) if not ln.get("graphic")]
    job = {"clips": clips, "width": width, "height": height, "steps": 40 if model == "ltx" else m["steps"],
           "fps": m["fps"], "repo": m["repo"], "pipe": m["pipe"], "guidance": 3.0 if model == "ltx" else 5.0}
    logs.add("video mode", f"{len(clips)} clips sent to Modal (H100): {m['name']}, {width}x{height}", job=job_id, level="info")
    start = time.time()
    made = dict(modal_app.run(job))
    logs.add("video mode", f"Modal made {len(made)} of {len(clips)} clips in {int(time.time() - start) // 60} min",
             job=job_id, level="info")
    items = []
    for i in range(len(lines)):
        if made.get(i):
            dst = job_dir / f"k{i}.mp4"
            dst.write_bytes(made[i])
            items.append({"file": dst.name, "kind": "video", "source": "modal video"})
        else:
            items.append(None)
    if not any(items):
        raise RuntimeError("Modal made no clips.")
    return items
