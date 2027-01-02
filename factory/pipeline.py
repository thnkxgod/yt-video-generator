"""topic -> script -> voice -> visuals -> render -> review -> upload."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import queue
import shutil
import subprocess
import threading
import time
import traceback

from . import cloud_render, config, director, kaggle_video, logs, models, motion, music, news, social, speed, store, upload_times, visuals, voice, writer, youtube

FPS = 30
_queue: "queue.Queue[str]" = queue.Queue()


def _say(job_id: str, progress: int, message: str) -> None:
    store.update_job(job_id, status="working", progress=progress, message=message)
    print(f"[{job_id}] {progress:3d}% {message}", flush=True)
    logs.add("video", f"{progress}% {message}", level="info", job=job_id)


FRAME_LINE = re.compile(r"Rendered (\d+)/(\d+)")


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


def _remotion(args: list, on_frames=None) -> None:
    npx = shutil.which("npx") or "npx.cmd"
    tail = []
    with subprocess.Popen([npx, "remotion", *args], cwd=config.ROOT, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as process:
        for line in process.stdout:  # read as it runs, so the percentage can move during the render
            tail = (tail + [line])[-20:]
            found = on_frames and FRAME_LINE.search(line)
            if found:
                on_frames(int(found[1]), int(found[2]))
    if process.returncode != 0:
        raise RuntimeError("Video render failed: " + "".join(tail)[-900:])


def save(job_id: str) -> str:
    """Copy the finished video (same file, no re-encoding) into saved/, with its thumbnail and text."""
    job = store.get_job(job_id)
    source = config.JOBS / job_id / "video.mp4"
    if job["status"] not in ("review", "uploaded") or not source.is_file():
        raise RuntimeError("There is no finished video to save yet.")
    if job.get("dirty"):
        raise RuntimeError("You changed a picture. Press 'Update video' first.")
    words = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", job.get("title") or job["topic"])
    name = f"{' '.join(words.split())[:60].rstrip('. ')} {job_id[:6]}".strip()
    config.SAVED.mkdir(exist_ok=True)
    old = job.get("saved_as")
    if old and old != name:
        for ext in (".mp4", ".jpg", ".txt"):
            (config.SAVED / (old + ext)).unlink(missing_ok=True)
    shutil.copy2(source, config.SAVED / f"{name}.mp4")
    thumb = config.JOBS / job_id / "thumb.jpg"
    if thumb.is_file():
        shutil.copy2(thumb, config.SAVED / f"{name}.jpg")
    text = f"{job.get('title', '')}\n\n{job.get('description', '')}\n\nTags: {', '.join(job.get('tags') or [])}\n"
    (config.SAVED / f"{name}.txt").write_text(text, encoding="utf-8")
    store.update_job(job_id, saved_as=name, saved_version=job.get("version", 0))
    return name


def delete(job_ids: list, saved_too: bool = False) -> int:
    """Remove videos from this computer. Copies in saved/ stay unless asked; YouTube is never touched."""
    jobs = [job for job in (store.get_job(str(i)) for i in job_ids) if job]
    if any(job["status"] in ("working", "queued") for job in jobs):
        raise RuntimeError("A selected video is still being made. Wait for it to finish.")
    for job in jobs:
        folder = config.JOBS / job["id"]
        try:
            if folder.is_dir():
                shutil.rmtree(folder)
            if saved_too and job.get("saved_as"):
                for ext in (".mp4", ".jpg", ".txt"):
                    (config.SAVED / (job["saved_as"] + ext)).unlink(missing_ok=True)
        except OSError:
            raise RuntimeError(f"Could not delete '{job.get('title') or job['topic']}': a file is open. "
                               "Close the video player and try again.")
        store.delete_job(job["id"])
    return len(jobs)


def _fit_wide(job_id: str, job_dir) -> None:
    """In a landscape video, square and tall pictures get wider sides instead of losing their top and bottom."""
    path = job_dir / "props.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    width, height = data.get("width", 1080), data.get("height", 1920)
    targets = []
    for i, shot in enumerate(data["shots"]):
        shot.pop("wide", None)
        if width > height and shot["kind"] == "image":
            targets.append((i, shot))
    if targets:
        def widen_one(item):
            i, shot = item
            try:
                return i, motion.widen(job_dir, shot["file"], width, height)
            except Exception as exc:  # the video is still made, with the picture cropped
                logs.add("pictures", f"Picture {i + 1} is cropped: {exc}", traceback.format_exc(), job=job_id, level="warning")
                return i, ""
        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2)) as pool:
            for i, wide in pool.map(widen_one, targets):
                if wide:
                    data["shots"][i]["wide"] = wide  # "file" stays the original: a 9:16 short borrows that one
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _add_motion(job_id: str, job_dir) -> None:
    """Follows this video's own motion choice: adds depth maps for the still pictures, or takes them out."""
    path = job_dir / "props.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    job = store.get_job(job_id) or {}
    on = job.get("motion", config.settings()["motion"] == "on")
    width, height = visuals.PICTURE_SIZE[job.get("aspect") or "9:16"]
    # pictures behind an animation card are blurred, so moving them would not be seen
    stills = [i for i, shot in enumerate(data["shots"]) if on and shot["kind"] == "image" and not shot.get("graphic")]
    for i, shot in enumerate(data["shots"]):
        for key in ("clip", "depth", "move"):
            shot.pop(key, None)
        if i not in stills:
            continue
        _say(job_id, 30, f"Adding motion to picture {stills.index(i) + 1}/{len(stills)}")
        try:
            shot["depth"] = motion.depth_map(job_dir, shot.get("wide") or shot["file"], width, height)
            shot["move"] = motion.move_for(stills.index(i))
        except Exception as exc:  # motion is an extra: the video is still made with the still picture
            logs.add("motion", f"Picture {i + 1} stays still: {exc}", traceback.format_exc(), job=job_id, level="warning")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _moving(job_dir) -> int:
    return sum("depth" in shot for shot in json.loads((job_dir / "props.json").read_text(encoding="utf-8"))["shots"])


def render(job_id: str) -> None:
    job_dir = config.JOBS / job_id
    _fit_wide(job_id, job_dir)
    _add_motion(job_id, job_dir)
    shared = ["--props", str(job_dir / "props.json"), "--public-dir", str(job_dir)]

    cloud = False
    if config.settings()["render_mode"] == "huggingface":
        def cloud_progress(percent: int, message: str, log: bool = False) -> None:
            if log:
                _say(job_id, percent, message)
            else:
                store.update_job(job_id, progress=percent, message=message)

        try:
            cloud_render.render_huggingface(job_id, job_dir, job_dir / "video.new.mp4", on_progress=cloud_progress)
            cloud = True
        except Exception as exc:
            if not config.SERVER:
                raise
            # unattended: a sleeping or broken Space must not cost the day's video, so this machine renders it
            logs.add("cloud-render", f"Hugging Face render failed, rendering here instead: {exc}",
                     traceback.format_exc(), job=job_id, level="warning")
            cloud = False
    if config.settings()["render_mode"] != "huggingface" or not cloud:
        _say(job_id, 30, "Rendering video")
        began, shown = time.time(), [""]

        def frames(done: int, total: int) -> None:
            if not done:
                return
            percent = 30 + int(67 * done / total)  # rendering is by far the longest step
            left = (time.time() - began) * (total - done) / done
            message = "Rendering video" + (f", about {_duration(left)} left" if done > 30 else "")
            if f"{percent}{message[:30]}" != shown[0]:
                shown[0] = f"{percent}{message[:30]}"
                store.update_job(job_id, progress=percent, message=message)

        speed.render(_remotion, job_dir / "video.new.mp4", shared, frames,
                     webgl=_moving(job_dir) > 0, fast=config.settings()["render_mode"] == "fast")

    (job_dir / "video.new.mp4").replace(job_dir / "video.mp4")
    store.update_job(job_id, has_motion=_moving(job_dir))  # what the video file really contains
    _say(job_id, 98, "Designing thumbnail")
    _remotion(["still", "video/src/index.ts", "Thumbnail", str(job_dir / "thumb.jpg"), "--image-format=jpeg",
               "--jpeg-quality=95", *shared])



def _original_link(job_dir: Path) -> str:
    """News: a link to the original stream or video the news is about (from the story's own page), so viewers can
    watch what was really said there."""
    try:
        stories = json.loads((job_dir / "news.json").read_text(encoding="utf-8")).get("stories") or []
    except (OSError, ValueError):
        return ""
    link = next((st.get("youtube") for st in stories[:3] if st.get("youtube")), "")
    return f"\n\n▶ Original stream / video: {link}" if link else ""


def _news_card(path: Path, aspect: str) -> bool:
    """A plain news background made here (no AI, no logo: news videos go to the Global channel): a dark blue gradient,
    faint broadcast lines and a red band."""
    try:
        from PIL import Image, ImageDraw
        w, h = config.FRAMES.get(aspect, (1080, 1920))
        img = Image.new("RGB", (w, h), "#070b16")
        draw = ImageDraw.Draw(img)
        for y in range(h):  # a soft vertical gradient
            k = y / h
            draw.line([(0, y), (w, y)], fill=(int(8 + 14 * k), int(12 + 20 * k), int(28 + 46 * (1 - abs(k - 0.5) * 2))))
        for i in range(-h, w, 90):  # faint diagonal broadcast lines
            draw.line([(i, 0), (i + h, h)], fill=(18, 28, 56), width=3)
        band = int(h * 0.42)
        draw.rectangle([0, band, w, band + int(h * 0.012)], fill="#e11d2e")
        img.save(path, "JPEG", quality=92)
        return True
    except (ImportError, OSError, ValueError):
        return False


def _real_photos_everywhere(job: dict, script: dict, found: dict, job_dir: Path) -> bool:
    """Every pictured sentence of a news video gets a real photo: the stories' own photos first, then free Wikimedia
    photos of the topic, then the same real photos again (never the same one twice in a row). An AI picture is made
    only when not one real photo exists. Returns True when sentences got photos."""
    lines = script["lines"]
    empty = [i for i, ln in enumerate(lines) if not ln.get("photo") and not ln.get("graphic")]
    if not empty:
        return False
    pool = [ph["file"] for ph in found.get("photos") or [] if (job_dir / ph["file"]).is_file()]
    if len(pool) < max(3, len(lines) // 3):  # few news photos: add Wikimedia's free photos of the subject
        from . import posts
        import requests
        try:
            hits = requests.get("https://en.wikipedia.org/w/rest.php/v1/search/page",
                                params={"q": job["topic"], "limit": 6}, headers=posts.WIKI_HEADERS, timeout=20).json()
            titles = [h["title"] for h in hits.get("pages") or [] if h.get("title")]
        except Exception:
            titles = []
        for k, title in enumerate(titles):
            name = f"wiki_{k}.jpg"
            if posts.real_photo([title], job_dir / name, search=False):
                pool.append(name)
    if not pool:  # not one real photo: a plain news background, never an AI picture (the owner's rule)
        if _news_card(job_dir / "news_card.jpg", job.get("aspect") or "9:16"):
            pool = ["news_card.jpg"]
            logs.add("news", "No real photo for this news video: the plain news background is used", level="warning", job=job["id"])
        else:
            return False
    used = [ln.get("photo") for ln in lines]
    k = 0
    for i in empty:
        before = used[i - 1] if i else None
        choice = pool[k % len(pool)]
        if choice == before and len(pool) > 1:
            k += 1
            choice = pool[k % len(pool)]
        lines[i]["photo"] = used[i] = choice
        k += 1
    logs.add("news", f"Real photos on every sentence ({len(pool)} photos for {len(lines)} sentences)", level="info", job=job["id"])
    return True

def _finished(job: dict) -> str:
    """The status of a video that has a file: one already posted somewhere stays "uploaded"."""
    return "uploaded" if any(post.get("url") for post in posts(job).values()) else "review"


def _rerender(job_id: str) -> None:
    render(job_id)
    job = store.get_job(job_id)
    message = "Updated: watch it, then upload" if _finished(job) == "review" else "Updated on this computer. Uploaded copies stay as they were."
    if job.get("motion") and not job.get("has_motion"):
        message = "Motion could not be added to any picture. See the Logs tab."
    store.update_job(job_id, status=_finished(job), progress=100, dirty=False, version=int(time.time()), message=message)


def shots(job_id: str) -> list:
    """The pictures of a finished video, with the sentence each one illustrates."""
    job = store.get_job(job_id)
    props = config.JOBS / job_id / "props.json"
    if not (job and job.get("script") and props.is_file()):
        return []
    data = json.loads(props.read_text(encoding="utf-8"))
    return [{"file": shot.get("wide") or shot["file"], "kind": shot["kind"], "say": line["say"], "show": line.get("show", ""),
             "graphic": (shot.get("graphic") or {}).get("type", "")}
            for shot, line in zip(data["shots"], job["script"]["lines"])]


_picture_lock = threading.Lock()


def change_picture(job_id: str, index: int, show: str) -> None:
    """Fetch a new picture for one sentence. The video is re-rendered later, once."""
    with _picture_lock:
        job = store.get_job(job_id)
        if job["status"] != "review":
            raise RuntimeError("Pictures can only be changed while the video is waiting for review.")
        job_dir = config.JOBS / job_id
        data = json.loads((job_dir / "props.json").read_text(encoding="utf-8"))
        script = job["script"]
        if not 0 <= index < min(len(data["shots"]), len(script["lines"])):
            raise RuntimeError("No such picture.")
        line = script["lines"][index]
        line["show"] = show.strip()[:600] or line.get("show", "")
        line.pop("photo", None)  # a news photo the user replaced is not put back by a later rebuild
        item = visuals.fetch_one(job_id, {**line, "aspect": job.get("aspect") or "9:16"}, job_dir / f"v{index}_{time.time_ns()}.jpg")
        if not item:
            raise RuntimeError("New picture could not be made (daily free limit, key or internet). The old one is kept.")
        data["shots"][index].pop("wide", None)  # made again for the new picture when the video is updated
        data["shots"][index].update(file=item["file"], kind=item["kind"])
        (job_dir / "props.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        store.update_job(job_id, script=script, dirty=True, version=int(time.time()),
                         message="Picture changed. Press 'Update video' when done.")


def build(job_id: str) -> None:
    job = store.get_job(job_id)
    if config.settings()["speed_mode"] != "auto":
        return _build(job_id)
    # chosen before the script is written, because the speed decides how many words fit
    pace = job.get("voice_speed")
    if not pace:
        _say(job_id, 1, "Choosing the voice speed")
        pace = writer.pick_speed(f"{job['topic']}\n{job.get('instructions') or ''}".strip())
        store.update_job(job_id, voice_speed=pace)
    logs.add("voice", f"Automatic voice speed: {pace:.2f}x", job=job_id, level="info")
    with config.override(voice_speed=pace):
        _build(job_id)


def _build(job_id: str) -> None:
    job = store.get_job(job_id)
    job_dir = config.JOBS / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    aspect = job.get("aspect") or "9:16"
    script = job.get("script")
    found = None
    if job.get("news") and not job.get("short_of"):
        _say(job_id, 1, "Searching the latest news on the web")
        found = news.collect(job["topic"], job_dir, aspect, pick=job.get("news_pick"))
        if not job.get("news_stories"):
            store.update_job(job_id, news_stories=found["stories"][:10], news_photos=len(found["photos"]))
            logs.add("news", f"Found {len(found['stories'])} stories and {len(found['photos'])} photos", job=job_id, level="info")
    if not script and job.get("short_of"):
        _say(job_id, 2, "Writing the short from the full video")
        full = store.get_job(job["short_of"])
        if not (full and full.get("script")):
            raise RuntimeError("The full video this short belongs to has been deleted.")
        script = writer.write_short(job["topic"], full["script"], job["duration"], job.get("instructions") or "")
        script["model"] = writer.used
        store.update_job(job_id, script=script)
    if not script:
        _say(job_id, 2, "Writing the news script" if found else "Writing script and testing hooks")
        with config.override(news_brief=found["brief"] if found else ""):
            script = writer.write_script(
                job["topic"], VIDEO_TARGET_S if job.get("video_mode") else job.get("duration", 0), aspect, job.get("draft"),
                keep=lambda draft: store.update_job(job_id, draft=draft),
                say=lambda i, n: _say(job_id, 2 + int(8 * i / n), f"Writing part {i}/{n}" if i else "Planning the whole video"),
                instructions=(job.get("instructions") or "") + (VIDEO_SCENES if job.get("video_mode") else ""))
        script["model"] = writer.used
        store.update_job(job_id, script=script, draft=None)

    s = config.settings()
    animate = s["animations"] == "on"
    acting = s["voice_engine"] != "elevenlabs" or "v3" in models.active("elevenlabs")  # can the voice use tones?
    if (not script.get("directed") and (animate or s["music"] == "auto")) or (acting and not any(ln.get("tone") for ln in script["lines"])):
        _say(job_id, 9, "Choosing music and animations")
        director.direct(script, title=script.get("title") or job["topic"])
        for line in script["lines"]:
            if line.get("promo"):  # the pointer to the full video is always heard over a picture
                line.pop("graphic", None)
        store.update_job(job_id, script=script)
    if found and found["photos"] and not any(ln.get("photo") for ln in script["lines"]):
        _say(job_id, 9, "Placing the news photos")
        for i, p in writer.match_photos(script["lines"], found["photos"]).items():
            script["lines"][i]["photo"] = found["photos"][p]["file"]
        store.update_job(job_id, script=script)
    if found and script.get("music") != "news":  # news: its own music bed and an anchor's voice (voice.DIRECTION)
        script["music"], script["music_track"] = "news", ""
        store.update_job(job_id, script=script)
    if found and not job.get("short_of"):  # news: only real photos, never AI pictures (the owner's rule)
        if _real_photos_everywhere(job, script, found, job_dir):
            store.update_job(job_id, script=script)
    if not animate:
        script = {**script, "lines": [{k: v for k, v in ln.items() if k != "graphic"} for ln in script["lines"]]}

    if job.get("short_of"):
        _say(job_id, 10, "Recording voice")
        total, timings = voice.narrate(script["lines"], job_dir, script.get("music", ""))
        media = _borrow_pictures(job["short_of"], script["lines"], job_dir)
    elif job.get("video_mode"):  # video mode: the voice first, then an AI clip as long as each line (Kaggle GPU)
        _say(job_id, 10, "Recording voice")
        total, timings = voice.narrate(script["lines"], job_dir, script.get("music", ""))
        total, timings = voice.fit_length(job_dir, total, timings, VIDEO_MIN_S, VIDEO_MAX_S)  # 1:00 to 1:10
        _say(job_id, 14, "Making AI video clips (Modal or Kaggle GPU)")
        try:
            media = kaggle_video.make_clips(
                job_id, script["lines"], [t["end"] - t["start"] for t in timings], job_dir, aspect,
                lambda waited: _say(job_id, 14 + min(14, int(waited / 300)), f"Making AI video clips on Kaggle ({int(waited // 60)} min)"),
                model=str(job.get("video_model") or config.settings().get("video_model") or "ltx"),
                gpu=str(job.get("video_gpu") or config.settings().get("video_gpu") or "modal"))
        except RuntimeError as exc:
            logs.add("video mode", f"No AI clips, the video uses pictures instead: {exc}", level="warning", job=job_id)
            media = [None] * len(script["lines"])
        # a line drawn as a graphic needs no clip; any other line without a clip gets a picture, and if no picture can
        # be made either, the nearest clip, so a video is never left with a gap and never fails here
        missing = [i for i, m in enumerate(media) if m is None and not script["lines"][i].get("graphic")]
        if missing:
            _say(job_id, 29, f"Making pictures for {len(missing)} lines without a clip")
            try:
                pictures = visuals.fetch_all(job_id, {**script, "lines": [script["lines"][i] for i in missing]}, job_dir,
                                             lambda i, n: None, aspect)
            except RuntimeError as exc:
                logs.add("video mode", f"No pictures for the lines without a clip: {exc}", level="warning", job=job_id)
                pictures = [None] * len(missing)
            for i, item in zip(missing, pictures):
                media[i] = item
        # every empty line (also a graphic line, whose animation is drawn over a picture) borrows the nearest clip
        clips = [i for i, m in enumerate(media) if m]
        if not clips:
            raise RuntimeError("Video mode made no clips and no pictures.")
        for i in [i for i, m in enumerate(media) if m is None]:
            media[i] = dict(media[min(clips, key=lambda c: abs(c - i))])
    else:
        _say(job_id, 10, "Recording voice & creating visuals")
        with ThreadPoolExecutor(max_workers=2) as pool:
            voice_fut = pool.submit(voice.narrate, script["lines"], job_dir, script.get("music", ""))
            visual_fut = pool.submit(
                visuals.fetch_all, job_id, script, job_dir,
                lambda i, n: _say(job_id, 11 + int(19 * i / n), f"Recording voice & creating visual {i}/{n}"),
                aspect,
            )
            total, timings = voice_fut.result()
            media = visual_fut.result()

    shots = []
    for i, (line, timing, item) in enumerate(zip(script["lines"], timings, media)):
        start = 0 if i == 0 else round(timing["start"] * FPS) - 3
        words = [{"text": w["text"], "from": round(w["start"] * FPS), "to": round(w["end"] * FPS)}
                 for w in timing["words"]]
        key = str(line.get("keyword", "")).strip("।,.?!\"' ")
        cue = next((w["from"] for w in words if key and key in w["text"]), words[0]["from"])
        shots.append({"from": start, "file": item["file"], "kind": item["kind"], "mood": str(line.get("mood", "dust")).split(" ")[0],
                      "keyword": key, "cue": cue, "words": words})
    total_frames = int(total * FPS) + 1
    for i, shot in enumerate(shots):
        shot["to"] = shots[i + 1]["from"] if i + 1 < len(shots) else total_frames

    news_style = bool(job.get("news"))
    news_cut = ("news",) if voice._real("news") else ("zap", "slam")  # real news transition sounds, when added
    events = [(shot["from"] / FPS, news_cut[i % len(news_cut)] if news_style else voice.CUTS[i % len(voice.CUTS)])
              for i, shot in enumerate(shots[1:])]
    if len(shots) > 4 and not news_style:  # the story beats: a hit when the story starts after the hook, tension rising before the turn
        events.append((shots[1]["from"] / FPS, "impact"))
        events.append((shots[int(len(shots) * 0.7)]["from"] / FPS, "riser"))
    for shot, line in zip(shots, script["lines"]):
        graphic = line.get("graphic")
        if graphic:
            at = director.reveal_frames(graphic, shot["words"], shot["from"], shot["to"])
            shot["graphic"] = {**graphic, "at": [frame - shot["from"] for frame in at]}
            sound = {"number": "tick", "percent": "tick", "question": "ding", "fact": "ding", "versus": "boom"}.get(graphic["type"], "pop")
            if graphic.get("link", "VS") != "VS":
                sound = "pop"  # two things that belong together do not clash
            events += [(frame / FPS, sound) for frame in at]
    voice.effects_track(job_dir / "sfx.wav", total, events)
    mood = script.get("music", "calm") if s["music"] == "auto" else s["music"]
    title = script.get("title") or job["topic"]
    preferred = script.get("music_track", "") if s["music"] == "auto" else director.pick_track(mood, title)
    track = music.make(mood, total, job_dir, track_name=preferred)
    used = job_dir / "music_used.txt"
    music_credit = music.credit(used.read_text(encoding="utf-8")) if track and used.exists() else ""
    width, height = config.FRAMES[aspect]
    thumb = script.get("thumb") or {}
    thumb_image = ""
    # a sharp picture made only for the thumbnail (FLUX.2 / Lucid Origin at the thumbnail's own shape), for every video,
    # news too (the owner wants no real photos on thumbnails; the scene never shows real named people's faces);
    # "video" in the setting uses the video's own picture instead
    if thumb.get("scene") and config.settings().get("thumb_picture") != "video" and not job.get("news"):
        _say(job_id, 96, "Making the thumbnail picture")
        if visuals.thumbnail_picture(job_id, thumb["scene"], job_dir / "thumb_bg.jpg", aspect):
            thumb_image = "thumb_bg.jpg"
    pictured = [i for i, sh in enumerate(shots) if sh["kind"] != "none" and not sh.get("graphic")]
    thumb_shot = thumb.get("from") if thumb.get("from") in pictured else (pictured[0] if pictured else 0)
    if job.get("news") and shots:  # the news thumbnail shows the whole real photo, not the one fitted to the video
        m = re.fullmatch(r"news(\d+)\.png", str(shots[thumb_shot].get("file", "")))
        full = next(iter(sorted(job_dir.glob(f"news{m[1]}_full.*"))), None) if m else None
        if full:
            thumb_image = full.name
    props = {"music": track, "musicMood": mood, "width": width, "height": height, "frames": total_frames, "shots": shots,
             "thumbnailText": thumb.get("words") or script.get("thumbnail_text") or job["topic"],
             "thumbHighlight": thumb.get("highlight", ""), "thumbBadge": thumb.get("badge", ""), "thumbShot": thumb_shot,
             "thumbImage": thumb_image, "thumbSubline": thumb.get("subline", ""),
             "look": "news" if job.get("news") else ""}
    (job_dir / "props.json").write_text(json.dumps(props, ensure_ascii=False), encoding="utf-8")

    render(job_id)

    store.update_job(
        job_id, status="review", progress=100, message="Ready: watch it, then upload",
        title=script.get("title") or job["topic"],
        # the news sites are not listed: a clean description reads better; a music licence that asks for it is credited
        description=script.get("description", "") + _original_link(job_dir) + (f"\n\nMusic: {music_credit}" if music_credit else ""),
        tags=script.get("tags", []), privacy=s["privacy"], warnings=script.get("fact_warnings", []),
        sources=sorted({m["source"] for m in media}), seconds=round(total, 1),
        dirty=False, version=int(time.time()),
        took=int(time.time() - (store.get_job(job_id).get("started") or time.time())),
    )
    print(f"\n{upload_times.text_for(aspect, total)}\n", flush=True)  # the web page shows the same on the video's card
    _queue_short(job_id)  # before uploading, so a failed upload does not lose the short
    if s["publish_mode"] == "auto" and youtube.connected() and not job.get("auto"):  # auto news waits for its time
        publish(job_id)


def _borrow_pictures(full_id: str, lines: list, job_dir) -> list:
    """The full video's pictures for the lines of its short, copied so that either video can be deleted."""
    source = config.JOBS / full_id
    try:
        taken = json.loads((source / "props.json").read_text(encoding="utf-8"))["shots"]
    except (OSError, ValueError, KeyError):
        raise RuntimeError("The full video's pictures are not there any more.")
    out = []
    for i, line in enumerate(lines):
        shot = taken[min(line.get("from", 0), len(taken) - 1)]
        name = shot["file"]
        if name and (source / name).is_file():
            name = f"v{i}{Path(shot['file']).suffix}"
            shutil.copy2(source / shot["file"], job_dir / name)
        out.append({"file": name, "kind": shot["kind"], "source": "same as the full video"})
    return out


def _queue_short(job_id: str) -> None:
    job = store.get_job(job_id)
    if not job.get("with_short") or job.get("short_job"):
        return
    short = store.create_job(job["topic"])
    store.update_job(short["id"], short_of=job_id, aspect="9:16", duration=job.get("short_sec") or 45,
                     motion=job.get("motion", False), instructions=job.get("instructions") or "")
    store.update_job(job_id, short_job=short["id"])
    submit(job["topic"], job_id=short["id"])


PLATFORMS = {"youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}


def posts(job: dict) -> dict:
    """Where this video has been uploaded or has failed: {platform: {"url": ...} or {"error": ...}}."""
    found = dict(job.get("posts") or {})
    if job.get("youtube_id"):
        found["youtube"] = {"url": f"https://youtu.be/{job['youtube_id']}"}
    return found


def connected() -> dict:
    return {"youtube": youtube.connected(), "instagram": social.connected("instagram"),
            "facebook": social.connected("facebook")}


_cancel_lock = threading.Lock()
_cancel_events: dict = {}


def _cancel_check(job_id: str):
    with _cancel_lock:
        ev = _cancel_events.get(job_id)
    return ev.is_set if ev else (lambda: False)


def cancel_upload(job_id: str) -> None:
    job = store.get_job(job_id)
    if not job:
        raise RuntimeError("Video not found.")
    with _cancel_lock:
        ev = _cancel_events.setdefault(job_id, threading.Event())
        ev.set()
    if job.get("status") in ("queued", "working"):
        store.update_job(job_id, message="Stopping upload…")


def publish(job_id: str) -> None:
    """Uploads to job["publish_to"]. One platform failing never stops the others."""
    job = store.get_job(job_id)
    job_dir = config.JOBS / job_id
    wanted = [p for p in job.get("publish_to") or ["youtube"] if not posts(job).get(p, {}).get("url")]
    publish_at = float(job.get("publish_at") or 0.0)
    is_cancelled = _cancel_check(job_id)
    failed = []
    cancelled = False
    for number, platform in enumerate(wanted):
        if is_cancelled():
            cancelled = True
            break
        name = PLATFORMS[platform]
        _say(job_id, 90 + int(9 * number / len(wanted)), f"Uploading to {name}")
        job = store.get_job(job_id)
        changes = {}
        try:
            if platform == "youtube":
                video_id = youtube.upload(_youtube_copy(job_dir), job_dir / "thumb.jpg", job,
                                          publish_at=publish_at, cancel_check=is_cancelled)
                changes = {"youtube_id": video_id, "views": 0}
                result = {"url": f"https://youtu.be/{video_id}", **({"scheduled_at": publish_at} if publish_at else {})}
            elif platform == "facebook":
                url = social.upload_facebook(job_dir / "video.mp4", job["title"], job.get("description", ""),
                                             publish_at=publish_at, cancel_check=is_cancelled,
                                             thumbnail=job_dir / "thumb.jpg")
                result = {"url": url, **({"scheduled_at": publish_at} if publish_at else {})}
            else:
                def ig_progress(frac: float, msg: str) -> None:
                    base = 90 + int(9 * number / len(wanted))
                    span = max(1, int(9 / len(wanted)))
                    store.update_job(job_id, progress=min(99, base + int(frac * span)), message=msg)

                result = {"url": social.upload_instagram(job_dir / "video.mp4", job["title"],
                                                         job.get("description", ""), cancel_check=is_cancelled,
                                                         on_progress=ig_progress, thumbnail=job_dir / "thumb.jpg")}
        except youtube.UploadCancelled:
            cancelled = True
            logs.add(f"upload {platform}", "Upload stopped by user", job=job_id, level="info")
            break
        except Exception as exc:  # recorded on the video, so the other platforms still get it
            logs.add(f"upload {platform}", str(exc), traceback.format_exc(), job=job_id)
            result = {"error": str(exc)[:300]}
            failed.append(name)
        # saved at once: if the app closes now, what was uploaded is not uploaded twice
        store.update_job(job_id, posts={**(job.get("posts") or {}), platform: result}, **changes)
    job = store.get_job(job_id)
    done = [PLATFORMS[p] for p, result in posts(job).items() if result.get("url")]
    if cancelled:
        message = "Upload stopped" + (" (already uploaded: " + ", ".join(done) + ")" if done else "")
    else:
        message = "Uploaded to " + ", ".join(done) if done else "Not uploaded"
        if failed:
            message += f". Failed: {', '.join(failed)} (see below)"
    store.update_job(job_id, status="uploaded" if done else "review", progress=100, publish_at=0.0, action="", message=message)


def submit(topic: str, action: str = "build", job_id: str = "", instructions: str = "", news: bool = False,
           news_pick: dict = None) -> str:
    if not job_id:
        job_id = store.create_job(topic)["id"]
        s = config.settings()
        store.update_job(job_id, instructions=instructions, aspect=s["aspect"], duration=s["duration_sec"],  # fixed for this video's whole life
                         with_short=s["with_short"] == "on" and int(s["duration_sec"]) > 60, short_sec=s["short_sec"],
                         motion=s["motion"] == "on", news=bool(news), news_pick=news_pick)  # can be changed later on the video itself
    if action == "publish":
        with _cancel_lock:
            _cancel_events[job_id] = threading.Event()
    store.update_job(job_id, status="queued", action=action, message="Waiting", error="")
    _queue.put((action, job_id))
    return job_id


def _worker() -> None:
    while True:
        action, job_id = _queue.get()
        try:
            if action == "publish" and _cancel_check(job_id)():
                job = store.get_job(job_id) or {}
                store.update_job(job_id, status=_finished(job), progress=100, publish_at=0.0, action="", message="Upload stopped")
                continue
            store.update_job(job_id, started=time.time(), progress=0)  # time waiting in the queue is not counted
            {"publish": publish, "render": _rerender, "motion": _rerender}.get(action, build)(job_id)
            store.update_job(job_id, action="")
        except Exception as exc:  # shown to the user in the UI
            traceback.print_exc()
            failed = store.get_job(job_id) or {}
            logs.add(f"video {action}", str(exc), f"Topic: {failed.get('topic')}\nStep: {failed.get('message')} "
                     f"({failed.get('progress')}%)\n{traceback.format_exc()}", job=job_id)
            done = (config.JOBS / job_id / "video.mp4").is_file()
            store.update_job(job_id, status=_finished(failed) if done and action != "build" else "failed",
                             action="", message=str(exc)[:600], error=str(exc)[:600])


def _scheduler() -> None:
    while True:
        try:
            s = config.settings()
            today = time.strftime("%Y-%m-%d")
            if s["daily_auto_videos"] > 0 and time.localtime().tm_hour >= s["daily_auto_hour"]:
                made = [j for j in store.list_jobs(50)
                        if j.get("auto") and time.strftime("%Y-%m-%d", time.localtime(j["created"])) == today]
                if len(made) < s["daily_auto_videos"]:
                    ideas = writer.ideas(s["channel_prompt"], youtube.trending(s["channel_prompt"]))
                    if ideas:
                        job = store.create_job(ideas[0]["topic"])
                        store.update_job(job["id"], auto=True)
                        submit(job["topic"], job_id=job["id"])
            if youtube.connected():
                youtube.refresh_views()
        except Exception as exc:
            traceback.print_exc()
            logs.add("scheduler", str(exc), traceback.format_exc())
        time.sleep(1800)


VIDEO_MIN_S, VIDEO_MAX_S, VIDEO_TARGET_S = 60, 70, 62  # video mode's length: at least 1:00, at most 1:10

# Video mode's script: every line's picture is a short moving shot made by a video model, so it is described as one.
VIDEO_SCENES = ("\n\nThis video is made of AI VIDEO CLIPS, not still pictures. For every line, describe in \"show\" ONE "
                "short moving shot of 4-6 seconds: one clear subject, what moves (people walking, wind in the sand, "
                "fire flickering, water flowing, crowds) and one slow camera move (slow push in, slow pan, drone "
                "glide). Keep each shot simple and physically natural; no text, no fast action, no many characters.")


def _youtube_copy(job_dir: Path) -> Path:
    """YouTube's copy starts with the thumbnail for a blink (0.15 s), as Instagram's does: Shorts often show a frame of
    the video instead of the uploaded thumbnail, and this way the first frame is the designed one (and it can be
    picked in YouTube Studio). The plain video is used when that cannot be made."""
    video, thumb = job_dir / "video.mp4", job_dir / "thumb.jpg"
    out = job_dir / "video_youtube.mp4"
    if out.is_file() and out.stat().st_mtime >= video.stat().st_mtime:
        return out
    if thumb.is_file():
        try:
            return social._encode_with_cover(video, thumb, out)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            logs.add("upload youtube", f"Could not put the thumbnail first; uploading the plain video: {exc}", level="warning")
    return video


def start_background() -> None:
    # Jobs interrupted by a restart must not look as if they are still running.
    for job in store.list_jobs(100):
        if job["status"] in ("working", "queued"):
            if (config.JOBS / job["id"] / "video.mp4").is_file():  # only a re-render was cut off: the video is fine
                store.update_job(job["id"], status=_finished(job), message="App was closed before the update finished.")
            else:
                store.update_job(job["id"], status="failed", message="App was closed. Press Retry.")
    threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_scheduler, daemon=True).start()
    from . import autopilot, mailer  # both use this module
    mailer.start()

    def autopilot_loop() -> None:
        while True:
            try:
                autopilot.tick()
            except Exception as exc:  # the loop must keep going
                logs.add("autopilot", str(exc), traceback.format_exc())
            time.sleep(60)

    threading.Thread(target=autopilot_loop, daemon=True).start()
