"""python run.py            -> web app at http://127.0.0.1:5050
python run.py "topic"    -> make one video from the command line (waits for review, no upload)
"""
import sys
import webbrowser
from threading import Timer

from factory import config, pipeline, store

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) > 1:
        job = store.create_job(" ".join(sys.argv[1:]))
        config.save_settings({})
        pipeline.build(job["id"])
        print("Video:", config.JOBS / job["id"] / "video.mp4")
    else:
        from factory.web import app

        pipeline.start_background()
        Timer(1.5, webbrowser.open, ["http://127.0.0.1:5050"]).start()
        app.run(host="127.0.0.1", port=5050, threaded=True)
