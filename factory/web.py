"""Local web UI. Listens on 127.0.0.1 only."""
import os
import re
import time
import traceback

from flask import Flask, Response, abort, jsonify, redirect, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import config, keys, logs, models, music, news, pipeline, store, upload_times, voice, writer, youtube

app = Flask(__name__, static_folder=None)
STATIC = config.ROOT / "factory" / "static"
MAX_INSTRUCTIONS = 6000  # about a five minute script; more would not fit the free AI limits


@app.before_request
def only_this_computer():
    # Stops other websites in your browser from driving the app (CSRF / DNS rebinding).
    if request.host.split(":")[0] not in ("127.0.0.1", "localhost"):
        abort(403)
    if request.method == "POST" and request.headers.get("X-Factory") != "1":
        abort(403)


@app.errorhandler(RuntimeError)
def runtime_error(exc):
    logs.add(f"screen: {request.path}", str(exc), level="warning")
    return jsonify(error=str(exc)), 400


@app.errorhandler(Exception)
def unexpected_error(exc):
    if isinstance(exc, HTTPException):
        return exc
    logs.add(f"server: {request.path}", f"{type(exc).__name__}: {exc}", traceback.format_exc())
    return jsonify(error="Something went wrong. See the Logs tab."), 500


@app.get("/api/logs")
def get_logs():
    entries = logs.read()
    logged = {e["job"] for e in entries if e["level"] == "error"}
    # videos that failed before this log existed still show up
    entries += [{"time": j["created"], "level": "error", "area": "video", "job": j["id"],
                 "message": logs.clean(j.get("error") or j.get("message", "")),
                 "detail": logs.clean(f"Topic: {j['topic']}\nStopped at: {j.get('progress', 0)}%\n"
                                      f"Script written: {'yes' if j.get('script') else 'no'}\n"
                                      "(older failure: no technical trace was recorded)")}
                for j in store.list_jobs(100) if j["status"] == "failed" and j["id"] not in logged]
    entries.sort(key=lambda e: e["time"], reverse=True)
    return jsonify(entries=entries, context=logs.context())


@app.post("/api/logs/clear")
def clear_logs():
    logs.clear()
    return jsonify(ok=True)


@app.get("/")
def home():
    return send_from_directory(STATIC, "index.html", max_age=0)


@app.get("/api/state")
def state():
    times = upload_times.overview()
    jobs = [dict(j, shots=pipeline.shots(j["id"])) if j["status"] == "review" else j for j in store.list_jobs(500)]
    for job in jobs:
        job["format"] = upload_times.format_of(job.get("aspect"), job.get("seconds"), times.get("limit", 180))
    return jsonify(
        jobs=jobs,
        upload_times=times,
        settings=config.settings(),
        keys=keys.overview(),
        models=models.overview(),
        in_use=models.in_use(),
        youtube=youtube.connected(),
        platforms=pipeline.connected(),
        spent=round(store.spent_inr(), 2),
        instruction_presets=config.instruction_presets(),
        music_categories=music.categories(),
    )


@app.post("/api/settings")
def save_settings():
    try:
        config.save_settings(request.get_json())
    except (TypeError, ValueError):
        raise RuntimeError("One of the number fields is not a number.")
    return jsonify(ok=True)


@app.post("/api/keys/<action>")
def change_keys(action):
    body = request.get_json(silent=True) or {}
    if action == "add":
        keys.add(str(body.get("service")), body.get("values") or {})
    elif action == "delete":
        keys.remove(str(body.get("service")), str(body.get("id")))
    elif action == "test":
        return jsonify(keys.test(str(body.get("service")), str(body.get("id"))))
    elif action == "note":
        keys.set_note(str(body.get("service")), str(body.get("id")), str(body.get("note", "")))
    elif action == "import":
        return jsonify(added=keys.import_old_app())
    else:
        abort(404)
    return jsonify(ok=True)


@app.post("/api/models/<action>")
def change_models(action):
    body = request.get_json(silent=True) or {}
    models.change(action, str(body.get("service")), str(body.get("name", "")), body.get("usd"))
    return jsonify(ok=True)


@app.post("/api/ideas")
def ideas():
    body = request.get_json(silent=True) or {}
    custom_prompt = str(body.get("prompt") or "").strip()
    niche = str(body.get("niche") or "").strip()
    focus = custom_prompt or niche
    return jsonify(ideas=writer.ideas(
        focus,
        youtube.trending(focus or config.settings()["channel_prompt"]),
        user_focus=bool(custom_prompt),
    ))


@app.post("/api/instructions/<action>")
def manage_instructions(action):
    body = request.get_json(silent=True) or {}
    if action == "save":
        presets = config.save_instruction_preset(body.get("name", ""), body.get("text", ""), str(body.get("id") or ""))
    elif action == "delete":
        presets = config.delete_instruction_preset(str(body.get("id") or ""))
    else:
        abort(404)
    return jsonify(ok=True, presets=presets)


@app.post("/api/music/category")
def add_music_category():
    body = request.get_json(silent=True) or {}
    cat = music.create_category(body.get("name", ""))
    return jsonify(ok=True, category=cat, categories=music.categories())


@app.post("/api/music/category/delete")
def remove_music_category():
    body = request.get_json(silent=True) or {}
    music.delete_category(body.get("name", ""))
    return jsonify(ok=True, categories=music.categories())


@app.post("/api/music/upload")
def upload_music():
    category = request.form.get("category", "")
    files = request.files.getlist("files")
    added = music.add_tracks(category, files)
    return jsonify(ok=True, added=added, categories=music.categories())


@app.post("/api/music/delete")
def remove_music_track():
    body = request.get_json(silent=True) or {}
    music.delete_track(body.get("category", ""), body.get("filename", ""))
    return jsonify(ok=True, categories=music.categories())


@app.post("/api/music/move")
def move_music_track():
    body = request.get_json(silent=True) or {}
    moved = music.move_track(body.get("category", ""), body.get("to_category", ""), body.get("filename", ""))
    return jsonify(ok=True, filename=moved, categories=music.categories())


@app.get("/api/music/file/<category>/<path:filename>")
def get_music_file(category, filename):
    try:
        path = music.track_path(category, filename)
    except RuntimeError:
        abort(404)
    return send_file(path, conditional=True)


@app.post("/api/hindi")
def hindi():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", "")).strip()[:300]
    if not text:
        raise RuntimeError("Type a topic first.")
    return jsonify(text=writer.to_hindi(text, str(body.get("mode"))))


@app.post("/api/voice-preview")
def voice_preview():
    return Response(voice.preview(request.get_json(silent=True) or {}), mimetype="audio/wav")


@app.get("/api/news/top")
def top_news():
    return jsonify(stories=news.top(str(request.args.get("topic") or "").strip()[:200]))


@app.post("/api/jobs")
def create():
    body = request.get_json() or {}
    topic = str(body.get("topic", "")).strip()[:300]
    instructions = str(body.get("instructions") or "").strip()
    if not topic:
        raise RuntimeError("Type a topic first.")
    if len(instructions) > MAX_INSTRUCTIONS:
        raise RuntimeError(f"The script instructions are too long. Keep them under {MAX_INSTRUCTIONS} characters.")
    pick = body.get("news_pick") if isinstance(body.get("news_pick"), dict) else None
    if pick:  # a story chosen from the top list: only plain fields are kept
        pick = {"title": str(pick.get("title") or "")[:300], "url": str(pick.get("url") or "")[:1000],
                "source": str(pick.get("source") or "")[:100], "summary": str(pick.get("summary") or "")[:1000],
                "thumb": str(pick.get("thumb") or "")[:1000], "headline_only": bool(pick.get("headline_only")),
                "time": float(pick.get("time") or 0)}
        if not pick["title"] or not re.match(r"https?://", pick["url"]):
            raise RuntimeError("That news story could not be read. Load the list again.")
    return jsonify(id=pipeline.submit(topic, instructions=instructions, news=bool(body.get("news")) or bool(pick),
                                      news_pick=pick))


def _job(job_id: str) -> dict:
    job = store.get_job(job_id)
    if not job:
        abort(404)
    return job


@app.post("/api/jobs/<job_id>/<action>")
def job_action(job_id, action):
    job = _job(job_id)
    body = request.get_json(silent=True) or {}
    if action == "cancel-upload":
        pipeline.cancel_upload(job_id)
        return jsonify(ok=True)
    if job["status"] in ("working", "queued"):
        raise RuntimeError("This video is still being made.")
    if action == "save":
        if body.get("title"):  # keep the edited text with the saved copy
            store.update_job(job_id, title=str(body["title"])[:100],
                             description=str(body.get("description", job.get("description", ""))))
        return jsonify(name=pipeline.save(job_id))
    if action == "upload":
        if job["status"] not in ("review", "uploaded"):
            raise RuntimeError("Only a finished video can be uploaded.")
        if job.get("dirty"):
            raise RuntimeError("You changed a picture. Press 'Update video' first.")
        asked = body.get("platforms") if isinstance(body.get("platforms"), list) else []
        reupload = body.get("reupload") is True
        publish_at = float(body.get("publish_at") or 0.0)
        ready, posted = pipeline.connected(), pipeline.posts(job)
        targets = [p for p in pipeline.PLATFORMS if p in asked and (reupload or not posted.get(p, {}).get("url"))]
        if not targets:
            raise RuntimeError("Nothing to upload: it is already there.")
        missing = [pipeline.PLATFORMS[p] for p in targets if not ready[p]]
        if missing:
            raise RuntimeError(f"Connect {', '.join(missing)} in Settings first.")
        if publish_at and any(p in ("youtube", "facebook") for p in targets):
            delta = publish_at - time.time()
            if "facebook" in targets and delta < 600:
                raise RuntimeError("Facebook scheduled time must be at least 10 minutes from now.")
            if "facebook" in targets and delta > 30 * 86400:
                raise RuntimeError("Facebook scheduled time cannot be more than 30 days in the future.")
            if delta < 60:
                raise RuntimeError("Pick a future date and time to schedule.")
        privacy = body.get("privacy") if body.get("privacy") in ("private", "unlisted", "public") else "private"
        extra = {}
        if reupload:
            cleaned = dict(job.get("posts") or {})
            for p in targets:
                cleaned.pop(p, None)
            extra["posts"] = cleaned
            if "youtube" in targets:
                extra["youtube_id"] = ""
                extra["views"] = 0
        store.update_job(job_id, title=str(body.get("title") or job["title"])[:100], publish_to=targets,
                         description=str(body.get("description", job["description"])), privacy=privacy,
                         publish_at=publish_at, **extra)
        pipeline.submit(job["topic"], "publish", job_id)
    elif action == "picture":
        pipeline.change_picture(job_id, int(body.get("index", -1)), str(body.get("show", "")))
    elif action == "render":
        if job["status"] != "review":
            raise RuntimeError("Nothing to update.")
        pipeline.submit(job["topic"], "render", job_id)
    elif action == "motion":
        if job["status"] not in ("review", "uploaded") or not (config.JOBS / job_id / "props.json").is_file():
            raise RuntimeError("There is no finished video to add motion to.")
        store.update_job(job_id, motion=body.get("on") is True)
        pipeline.submit(job["topic"], "motion", job_id)
    elif action == "retry":
        pipeline.submit(job["topic"], "build", job_id)
    elif action == "remake":  # new script, voice and visuals
        store.update_job(job_id, script=None, draft=None, short_job=None, posts=None)  # a new video gets a new short
        pipeline.submit(job["topic"], "build", job_id)
    else:
        abort(404)
    return jsonify(ok=True)


@app.get("/media/<job_id>/<any('video.mp4','thumb.jpg'):name>")
def media(job_id, name):
    _job(job_id)
    return send_from_directory(config.JOBS / job_id, name, conditional=True)


@app.get("/media/<job_id>/shot/<int:index>")
def shot(job_id, index):
    shots = pipeline.shots(_job(job_id)["id"])
    if index >= len(shots) or not shots[index]["file"]:
        abort(404)
    return send_from_directory(config.JOBS / job_id, shots[index]["file"], conditional=True)


@app.post("/api/delete")
def delete_videos():
    body = request.get_json(silent=True) or {}
    ids = body.get("ids") if isinstance(body.get("ids"), list) else []
    return jsonify(deleted=pipeline.delete(ids, body.get("saved_too") is True))


@app.post("/api/open-saved")
def open_saved():
    config.SAVED.mkdir(exist_ok=True)
    if not hasattr(os, "startfile"):
        raise RuntimeError(f"Saved videos are in {config.SAVED}")
    os.startfile(config.SAVED)  # opens the folder on this computer
    return jsonify(ok=True)


@app.get("/oauth/start")
def oauth_start():
    return redirect(youtube.auth_url())


@app.get("/oauth/callback")
def oauth_callback():
    youtube.finish_auth(request.args.get("code", ""), request.args.get("state", ""))
    return redirect("/")
