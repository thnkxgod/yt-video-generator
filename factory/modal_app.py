"""Video mode on Modal: AI video clips made on a fast cloud GPU (H100), paid from Modal's free monthly credits.

This file is sent to Modal as it is, so it must not import the rest of the app. The models are kept in a Modal
volume, so only the first run downloads them. Needs `pip install modal` and MODAL_TOKEN_ID / MODAL_TOKEN_SECRET.
"""
import os

import modal

# H100 is fastest; Modal asks for a payment method on the account before it (the $30 free monthly credits also need
# one). A10G / L4 are slower and cheaper. MODAL_GPU picks it.
GPU = os.environ.get("MODAL_GPU", "H100")
app = modal.App("yt-video-clips")
image = (modal.Image.debian_slim(python_version="3.11")
         .apt_install("ffmpeg")
         .pip_install("torch", "diffusers>=0.32", "transformers", "accelerate", "sentencepiece", "imageio",
                      "imageio-ffmpeg", "ftfy"))
models = modal.Volume.from_name("yt-video-models", create_if_missing=True)

NEGATIVE = ("worst quality, low quality, blurry, jittery, distorted, deformed face, extra limbs, watermark, text, "
            "letters, subtitles, logo")


@app.function(image=image, gpu=GPU, timeout=3600, volumes={"/models": models})
def make(job: dict) -> list:
    """job: {repo, pipe, width, height, steps, fps, guidance, clips: [{n, prompt, frames}]}. Returns [(n, mp4 bytes)]."""
    import os
    import tempfile
    import time
    os.environ["HF_HOME"] = "/models/hf"
    import torch
    import diffusers
    from diffusers.utils import export_to_video
    t0 = time.time()
    pipe = getattr(diffusers, job["pipe"]).from_pretrained(job["repo"], torch_dtype=torch.bfloat16).to("cuda")
    models.commit()  # keep the downloaded weights for the next run
    print("model ready in", round(time.time() - t0), "s", flush=True)
    out = []
    for clip in job["clips"]:
        t = time.time()
        try:
            frames = pipe(prompt=clip["prompt"], negative_prompt=NEGATIVE, width=job["width"], height=job["height"],
                          num_frames=clip["frames"], num_inference_steps=job["steps"], guidance_scale=job["guidance"],
                          generator=torch.Generator("cuda").manual_seed(clip["n"] + 11)).frames[0]
            path = os.path.join(tempfile.gettempdir(), f"clip_{clip['n']}.mp4")
            export_to_video(frames, path, fps=job["fps"])
            out.append((clip["n"], open(path, "rb").read()))
            print({"n": clip["n"], "took": round(time.time() - t)}, flush=True)
        except Exception as exc:  # one bad clip must not lose the others
            print({"n": clip["n"], "error": str(exc)[:300]}, flush=True)
    print("all clips in", round(time.time() - t0), "s", flush=True)
    return out


def run(job: dict) -> list:
    """Starts the app on Modal for this one job and waits for its clips."""
    with modal.enable_output():
        with app.run():
            return make.remote(job)
