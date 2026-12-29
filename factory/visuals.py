"""One picture or clip per sentence, from whichever source is available and affordable.

Safety rules:
  * Cloudflare and fal run their own safety checks, so they may draw characters
    (always requested as fully clothed adults); flagged results are thrown away.
  * The keyless fallback service has produced nude, child-like figures, so it is
    only ever given fixed scenery prompts. No script text reaches it.
"""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import random
import threading
import time
import urllib.parse
from pathlib import Path

import requests

from . import config, keys, logs, models, store

STYLE = ("cinematic digital painting, ultra detailed, dramatic rim light, rich colors, shallow depth of field, "
         "{shape} composition, subject centered, no text, no watermark")
SHAPE = {"9:16": "vertical", "16:9": "wide", "1:1": "square", "4:5": "vertical"}
MODEST = "any people shown are adults in full modest clothing"
SCENERY = [
    "snow covered mountain peaks at golden sunrise, drifting clouds",
    "quiet city street with glowing windows at dusk",
    "starry night sky with a bright nebula above dark mountains",
    "misty forest river with shafts of morning light",
    "warm lamp light on a wooden table beside a rainy window",
    "storm clouds with lightning over a wide ocean",
]


PICTURE_SIZE = {"9:16": (720, 1280), "16:9": (1280, 720), "1:1": (1024, 1024), "4:5": (896, 1120)}
ORIENTATION = {"9:16": "portrait", "16:9": "landscape", "1:1": "square", "4:5": "portrait"}


def _save(path: Path, content: bytes) -> bool:
    if len(content) < 4096:
        return False
    path.write_bytes(content)
    return True


def _cloudflare(job_id: str, line: dict, prompt: str, path: Path) -> bool:
    model = models.active("cloudflare")
    body = {"prompt": prompt[:2000]}
    if "flux-1-schnell" in model:
        body["steps"] = 4  # other models reject settings they do not know
    res = keys.rotate("cloudflare", lambda a: requests.post(
        f"https://api.cloudflare.com/client/v4/accounts/{a['CLOUDFLARE_ACCOUNT_ID']}/ai/run/{model}",
        headers={"Authorization": f"Bearer {a['CLOUDFLARE_API_TOKEN']}"},
        json=body,
        timeout=90,
    ))
    if res is None or not res.ok:
        if res is not None:
            print(f"[pictures] cloudflare {model}: {res.status_code} {res.text[:200]}", flush=True)
            logs.add("pictures", f"Cloudflare {model} returned {res.status_code}", res.text[:600], level="warning")
        return False  # no key, wrong model, or every account is out of its daily allowance
    data = res.content if res.headers.get("content-type", "").startswith("image/") \
        else base64.b64decode(res.json()["result"]["image"])  # some models answer with the picture itself
    return _save(path, data) and _sharpen(path)


def _sharpen(path: Path) -> bool:
    """The square 1024 picture is shown larger and cropped in the video: sized up once with a high quality filter and
    sharpened, so it stays crisp instead of being stretched soft by the video renderer."""
    try:
        from PIL import Image, ImageFilter
        im = Image.open(path).convert("RGB")
        if im.width < 1500:
            im = im.resize((im.width * 3 // 2, im.height * 3 // 2), Image.LANCZOS)
        im.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=3)).save(path, "JPEG", quality=93)
    except (OSError, ValueError, ImportError):
        pass
    return True


def _fal(job_id: str, line: dict, prompt: str, path: Path) -> bool:
    model = models.active("fal")
    usd = models.price(model)

    def call(account: dict):
        if not store.charge(job_id, f"fal {model}", usd):
            return None  # the budget cap is reached
        res = requests.post(
            f"https://fal.run/{model}",
            headers={"Authorization": f"Key {account['FAL_API_KEY']}"},
            json={"prompt": prompt[:2000], "image_size": dict(zip(("width", "height"), PICTURE_SIZE[line["aspect"]])),
                  "num_images": 1, "enable_safety_checker": True},
            timeout=120,
        )
        if res.status_code in keys.KEY_ERRORS or res.status_code in (404, 422):
            store.refund(job_id, "fal request rejected", usd)  # nothing was billed
        return res

    res = keys.rotate("fal", call)
    if res is None or not res.ok:
        return False
    data = res.json()
    if any(data.get("has_nsfw_concepts") or []):
        return False
    return _save(path, requests.get(data["images"][0]["url"], timeout=90).content)


def _pexels(job_id: str, line: dict, prompt: str, path: Path) -> bool:
    if not line.get("stock"):
        return False
    res = keys.rotate("pexels", lambda a: requests.get(
        "https://api.pexels.com/v1/videos/search",
        headers={"Authorization": a["PEXELS_API_KEY"]},
        params={"query": line["stock"], "orientation": ORIENTATION[line["aspect"]], "per_page": 8},
        timeout=30,
    ))
    if res is None or not res.ok:
        return False
    videos = res.json().get("videos", [])
    random.shuffle(videos)  # "change this photo" must be able to return a different clip
    for video in videos:
        files = [f for f in video["video_files"]
                 if f.get("height") and f.get("width") and 700 <= min(f["width"], f["height"]) <= 1200]
        if files and video.get("duration", 0) >= 4:
            best = min(files, key=lambda f: f["height"])
            return _save(path.with_suffix(".mp4"), requests.get(best["link"], timeout=180).content)
    return False


def _free_picture(prompt: str, path: Path, aspect: str) -> bool:
    """A free picture (pollinations.ai, no key) of this exact prompt with a fresh random seed every time, so a fallback
    picture still fits its line and never repeats from one video to the next. Its small mark in the corner is cut off."""
    seed = random.randint(1, 2_000_000_000)
    url = (f"https://image.pollinations.ai/prompt/{urllib.parse.quote(prompt[:900], safe='')}"
           f"?width={PICTURE_SIZE[aspect][0]}&height={PICTURE_SIZE[aspect][1]}&nologo=true&safe=true&seed={seed}")
    for attempt in range(4):
        try:
            res = requests.get(url, timeout=90)
            if res.status_code == 200 and res.headers.get("content-type", "").startswith("image/") and _save(path, res.content):
                try:
                    from PIL import Image
                    im = Image.open(path).convert("RGB")
                    im.crop((0, 0, im.width, int(im.height * 0.94))).save(path, "JPEG", quality=93)  # the corner mark
                except (OSError, ValueError, ImportError):
                    pass
                return True
        except requests.RequestException:
            pass
        time.sleep(8 * (attempt + 1))
    return False


def _scenery(index: int, path: Path, aspect: str, line: dict = None) -> bool:
    """Last fallback when no image key works: the line's OWN picture, made free (it used to be a fixed list of
    landscapes picked by the line number, so every video got the very same pictures)."""
    show = str((line or {}).get("show") or "").strip()
    prompt = f"{show}. {MODEST}. {STYLE.format(shape=SHAPE[aspect])}" if show else \
        f"{random.choice(SCENERY)}, empty of people, {STYLE.format(shape=SHAPE[aspect])}"
    return _free_picture(prompt, path, aspect)


def fetch_one(job_id: str, line: dict, path: Path):
    """Try the keyed sources in order. `path` must not exist yet. Returns {file, kind, source} or None."""
    providers = [("cloudflare", _cloudflare), ("pexels", _pexels), ("fal", _fal)]
    if config.settings()["visual_mode"] == "best":
        providers = [("fal", _fal), ("cloudflare", _cloudflare), ("pexels", _pexels)]
    line = {**line, "aspect": line.get("aspect", "9:16")}
    # Cloudflare only makes square pictures. They are shown whole, but the camera moves in a little.
    wide = " Whole head in the picture with clear space above it." if line["aspect"] == "16:9" else ""
    prompt = f"{line.get('show', '')}. {MODEST}. {STYLE.format(shape=SHAPE[line['aspect']])}{wide}"
    for name, provider in providers:
        try:
            ok = provider(job_id, line, prompt, path)
        except (requests.RequestException, KeyError, ValueError):
            ok = False
        if ok:
            real = path if path.is_file() else path.with_suffix(".mp4")
            return {"file": real.name, "kind": "video" if real.suffix == ".mp4" else "image", "source": name}
    return None


THUMB_STYLE = ("YouTube thumbnail photo, eye-catching, hyper detailed, vivid saturated colours, strong contrast, dramatic "
               "cinematic lighting, sharp focus on the subject, the main subject big in the upper two thirds of the frame "
               "looking at the viewer or caught in a dramatic moment, a darker calmer lower third (the title goes there), "
               "clean uncluttered background, professional photography, 8k detail, no text, no letters, no watermark")


# The thumbnail's own picture: made at the thumbnail's shape (no cropping) by the sharpest image models first.
# Only FLUX.2 klein (about 1,400 of the 10,000 free daily neurons of a Cloudflare account): Lucid Origin and FLUX.2 dev
# cost more and, tried after it on every account, used up the whole day's allowance. After it comes the free maker.
THUMB_MODELS = [("@cf/black-forest-labs/flux-2-klein-9b", "form", {})]


def thumbnail_picture(job_id: str, scene: str, path: Path, aspect: str = "9:16") -> bool:
    """A sharp picture made only for the thumbnail, at its own shape, then sharpened and sized to 1080 wide.
    False when none could be made (the video's own picture is used then)."""
    if not scene.strip():
        return False
    prompt = f"{scene.strip()}. {MODEST}. {THUMB_STYLE}"
    width, height = {"16:9": (1344, 768), "1:1": (1024, 1024), "4:5": (896, 1120)}.get(aspect, (768, 1344))
    for model, kind, extra in THUMB_MODELS:
        body = {"prompt": prompt[:2000], "width": width, "height": height, **extra}
        try:
            res = keys.rotate("cloudflare", lambda a: requests.post(
                f"https://api.cloudflare.com/client/v4/accounts/{a['CLOUDFLARE_ACCOUNT_ID']}/ai/run/{model}",
                headers={"Authorization": f"Bearer {a['CLOUDFLARE_API_TOKEN']}"}, timeout=180,
                **({"files": {k: (None, str(v)) for k, v in body.items()}} if kind == "form" else {"json": body})))
        except requests.RequestException:
            res = None
        if res is None or not res.ok:
            logs.add("pictures", f"Thumbnail picture: {model} returned {getattr(res, 'status_code', 'nothing')}",
                     getattr(res, "text", "")[:400], level="warning")
            continue
        try:
            data = res.content if res.headers.get("content-type", "").startswith("image/") \
                else base64.b64decode(res.json()["result"]["image"])
        except (ValueError, KeyError, TypeError):
            continue
        if _save(path, data) and _finish_thumb(path, aspect):
            return True
    if _free_picture(prompt, path, aspect) and _finish_thumb(path, aspect):  # free, at the thumbnail's shape
        return True
    path.unlink(missing_ok=True)
    return False


def _finish_thumb(path: Path, aspect: str) -> bool:
    """Crops to the thumbnail's shape if needed, sizes it to 1080 wide with a high quality filter and sharpens it."""
    try:
        from PIL import Image, ImageEnhance, ImageFilter
        im = Image.open(path).convert("RGB")
        w, h = {"16:9": (1920, 1080), "1:1": (1080, 1080), "4:5": (1080, 1350)}.get(aspect, (1080, 1920))
        scale = max(w / im.width, h / im.height)
        im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
        left, top = (im.width - w) // 2, (im.height - h) // 3  # keep a little more of the top, where faces are
        im = im.crop((left, top, left + w, top + h))
        im = im.filter(ImageFilter.UnsharpMask(radius=2, percent=90, threshold=2))
        im = ImageEnhance.Contrast(im).enhance(1.05)
        im.save(path, "JPEG", quality=95)
        return True
    except (OSError, ValueError, ImportError):
        return False


def _line_key(line: dict) -> str:
    """A saved picture is only valid for the exact sentence and description it was made for."""
    text = "|".join(str(line.get(k, "")) for k in ("say", "show", "stock"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fetch_all(job_id: str, script: dict, job_dir: Path, progress, aspect: str = "9:16") -> list:
    """Returns [{file, kind, source}] in line order, fetching multiple lines in parallel."""
    lines = script["lines"]
    out = [None] * len(lines)
    record = job_dir / "pictures.json"  # pictures already made, so Retry does not pay for them again
    try:
        made = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        made = {}
    lock = threading.Lock()
    done = [0]

    def work(i: int, line: dict):
        try:
            if line.get("graphic"):  # drawn as an animation over a neighbouring picture
                return None
            if line.get("photo") and (job_dir / line["photo"]).is_file():  # news mode: the real photo of the story
                return {"file": line["photo"], "kind": "image", "source": "news photo"}
            path = job_dir / f"v{i}.jpg"
            with lock:
                kept = made.get(str(i))
            if kept and kept["key"] == _line_key(line) and (job_dir / kept["item"]["file"]).is_file():
                return kept["item"]
            for old in (path, path.with_suffix(".mp4")):  # leftovers from an earlier attempt
                old.unlink(missing_ok=True)
            item = fetch_one(job_id, {**line, "aspect": aspect}, path)
            if item:  # fallbacks below are not recorded, so a Retry tries for a proper one
                with lock:
                    made[str(i)] = {"key": _line_key(line), "item": item}
                    record.write_text(json.dumps(made), encoding="utf-8")
            if not item and _scenery(i, path, aspect, line):
                item = {"file": path.name, "kind": "image", "source": "free scenery"}
            return item
        finally:
            with lock:
                done[0] += 1
                progress(done[0], len(lines))

    with ThreadPoolExecutor(max_workers=min(3, max(1, len(lines)))) as pool:
        futures = [(i, pool.submit(work, i, line)) for i, line in enumerate(lines)]
        for i, fut in futures:
            out[i] = fut.result()

    # A failed source must never leave a blank screen: borrow the nearest picture.
    if not any(out):
        raise RuntimeError("No visuals could be fetched. Check internet or add an image key in Settings, then Retry.")
    for i, item in enumerate(out):
        if not item:
            nearest = min((j for j, m in enumerate(out) if m), key=lambda j: abs(j - i))
            out[i] = out[nearest]
    return out
