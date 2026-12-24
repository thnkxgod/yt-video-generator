"""What one unattended run used: CPU, memory, GPU and disk of the machine, and how long each step took.
Saved with the run, so the dashboard can show it. Reads Linux's /proc (GitHub's machines); elsewhere it reports less."""
import os
import re
import shutil
import subprocess
import threading
import time

from . import config, store

EVERY_SEC = 3
STEPS = (  # first match wins: (words in the progress message, step name)
    ("news on the web", "Search news"), ("script", "Write script"), ("hooks", "Write script"), ("part", "Write script"),
    ("music and animations", "Plan music & graphics"), ("news photos", "Place news photos"),
    ("voice", "Voice & pictures"), ("visual", "Voice & pictures"), ("motion", "Picture motion"),
    ("hugging face", "Render (Hugging Face)"), ("bundle", "Render (Hugging Face)"), ("rendering", "Render (this machine)"),
    ("thumbnail", "Thumbnail"), ("uploading to youtube", "Upload YouTube"), ("uploading to facebook", "Upload Facebook"),
    ("instagram", "Upload Instagram"), ("uploading to", "Upload"),
)


def _meminfo() -> dict:
    try:
        rows = dict(line.split(":", 1) for line in open("/proc/meminfo", encoding="ascii"))
        return {k: int(rows[k].split()[0]) / 1048576 for k in ("MemTotal", "MemAvailable")}  # GB
    except (OSError, KeyError, ValueError):
        return {}


def _cpu_times():
    try:
        parts = [int(x) for x in open("/proc/stat", encoding="ascii").readline().split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        return sum(parts), idle
    except (OSError, ValueError, IndexError):
        return None


def gpu() -> str:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return "none"
    try:
        out = subprocess.run([smi, "--query-gpu=name,memory.total,utilization.gpu", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return out or "none"
    except (OSError, subprocess.SubprocessError):
        return "none"


def step_of(message: str) -> str:
    text = message.lower()
    return next((name for words, name in STEPS if words in text), "")


class Sampler:
    """Runs beside the video: samples the machine every few seconds and notes when the step changes."""

    def __init__(self):
        self.job = ""
        self.on_step = None  # called with each new step's name (the run reports it live)
        self.mem_peak = self.cpu_peak = 0.0
        self.cpu_sum = self.samples = 0
        self.steps: list = []  # [name, started, ended]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self.started = time.time()

    def start(self):
        self._thread.start()
        return self

    def _loop(self):
        last = _cpu_times()
        while not self._stop.wait(EVERY_SEC):
            mem = _meminfo()
            if mem:
                self.mem_peak = max(self.mem_peak, mem["MemTotal"] - mem["MemAvailable"])
            now = _cpu_times()
            if last and now and now[0] > last[0]:
                busy = 100 * (1 - (now[1] - last[1]) / (now[0] - last[0]))
                self.cpu_peak = max(self.cpu_peak, busy)
                self.cpu_sum += busy
                self.samples += 1
            last = now
            self._note_step()

    def _note_step(self):
        job = store.get_job(self.job) if self.job else None
        name = step_of(job.get("message", "")) if job else ""
        if name and (not self.steps or self.steps[-1][0] != name):
            if self.steps:
                self.steps[-1][2] = time.time()
            self.steps.append([name, time.time(), 0])
            if self.on_step:
                try:
                    self.on_step(name)
                except Exception:  # reporting must never stop the video
                    pass

    def mark(self, name: str):
        """A step the progress messages do not show, such as waiting for the upload time."""
        if self.steps:
            self.steps[-1][2] = time.time()
        self.steps.append([name, time.time(), 0])

    def stop(self) -> dict:
        self._stop.set()
        self._thread.join(timeout=EVERY_SEC + 2)
        end = time.time()
        if self.steps and not self.steps[-1][2]:
            self.steps[-1][2] = end
        mem = _meminfo()
        disk = shutil.disk_usage(config.DATA if config.DATA.exists() else "/")
        try:
            import resource
            children = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1048576  # GB (Linux gives KB)
            own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1048576
        except (ImportError, AttributeError):
            children = own = 0.0
        merged: dict = {}
        for name, began, ended in self.steps:  # a step seen twice (render retried here) is added up
            merged[name] = merged.get(name, 0) + max(0, ended - began)
        return {
            "machine": os.environ.get("RUNNER_NAME") or ("GitHub Actions" if os.environ.get("GITHUB_ACTIONS") else "this computer"),
            "os": os.environ.get("ImageOS", "") or os.name,
            "cpu_count": os.cpu_count(),
            "cpu_avg_pct": round(self.cpu_sum / self.samples, 1) if self.samples else None,
            "cpu_peak_pct": round(self.cpu_peak, 1) if self.samples else None,
            "ram_total_gb": round(mem.get("MemTotal", 0), 2) or None,
            "ram_peak_used_gb": round(self.mem_peak, 2) or None,
            "app_peak_gb": round(own, 2) or None,
            "tools_peak_gb": round(children, 2) or None,  # node, Chrome, ffmpeg
            "gpu": gpu(),
            "disk_free_gb": round(disk.free / 1e9, 1),
            "seconds": round(end - self.started),
            "steps": [{"name": n, "seconds": round(s)} for n, s in merged.items()],
        }
