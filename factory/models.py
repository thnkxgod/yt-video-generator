"""Which model each AI service uses. The user can add, switch and delete models in Settings."""
import re

from . import config, keys

# service -> (label, built-in model)
SERVICES = {
    "groq": ("Groq (script)", "openai/gpt-oss-120b"),
    "gemini": ("Gemini (script)", "gemini-flash-latest"),
    "cloudflare": ("Cloudflare (pictures)", "@cf/black-forest-labs/flux-1-schnell"),
    "fal": ("fal.ai (pictures, paid)", "fal-ai/flux/schnell"),
    "gemini_tts": ("Gemini (voice)", "gemini-3.8-flash-tts"),
    "elevenlabs": ("ElevenLabs (voice)", "eleven_v3"),
}
FAL_USD = 0.003  # price per image of the built-in fal model
# Model names go into request URLs, so only plain path-like names are accepted.
NAME = re.compile(r"[A-Za-z0-9@][A-Za-z0-9@._:/-]{1,99}")


def _entry(service: str) -> dict:
    """{"list": [names], "active": name, "price": {name: usd}}"""
    saved = config.stored().get("models", {}).get(service)
    if saved:
        return saved
    builtin = SERVICES[service][1]
    # Settings written before this screen existed kept the script model here.
    old = config.stored().get(f"{service}_model", builtin)
    return {"list": list(dict.fromkeys([old, builtin])), "active": old,
            "price": {builtin: FAL_USD} if service == "fal" else {}}


def active(service: str) -> str:
    return _entry(service)["active"]


def price(model: str) -> float:
    return float(_entry("fal").get("price", {}).get(model, FAL_USD))


def change(action: str, service: str, name: str, usd=None) -> None:
    if service not in SERVICES:
        raise RuntimeError("Unknown service.")
    name = name.strip()
    with config.lock:
        entry = _entry(service)
        if action == "add":
            if not NAME.fullmatch(name) or ".." in name:
                raise RuntimeError("That does not look like a model name. Copy the exact model ID from the provider's site.")
            if service == "fal":
                try:
                    cost = float(usd)
                except (TypeError, ValueError):
                    cost = 0
                if not 0 < cost <= 1:
                    raise RuntimeError("Enter this fal model's price per image in dollars, so the spend limit stays correct.")
                entry.setdefault("price", {})[name] = cost
            if name not in entry["list"]:
                entry["list"].append(name)
            entry["active"] = name
        elif name not in entry["list"]:
            raise RuntimeError("No such model.")
        elif action == "use":
            entry["active"] = name
        elif action == "delete":
            if len(entry["list"]) == 1:
                raise RuntimeError("Add another model first: each service needs at least one.")
            entry["list"].remove(name)
            entry.get("price", {}).pop(name, None)
            if entry["active"] == name:
                entry["active"] = entry["list"][0]
        else:
            raise RuntimeError("Unknown action.")
        data = config.stored()
        data.setdefault("models", {})[service] = entry
        config.write(data)


def overview() -> list:
    return [{"service": s, "label": label, "list": e["list"], "active": e["active"], "price": e.get("price", {})}
            for s, (label, _) in SERVICES.items() for e in [_entry(s)]]


def in_use() -> list:
    """Plain summary of what the next video will be made with."""
    from . import device, writer  # writer imports this module

    s = config.settings()
    have = {name: bool(keys.accounts(name)) for name in keys.SERVICES}
    names = {"groq": "Groq", "gemini": "Gemini", "cloudflare": "Cloudflare", "pexels": "Pexels", "fal": "fal.ai"}
    model = {n: active(n) for n in SERVICES}

    def chain(order):
        parts = [f"{names[n]} · {model[n]}" if n in model else f"{names[n]} stock video" for n in order if have[n]]
        if not parts:
            return "No key added"
        return parts[0] + (f"  (backup: {', '.join(parts[1:])})" if parts[1:] else "")

    script = [s["llm_provider"]] + [p for p in ("groq", "gemini") if p != s["llm_provider"]]
    pictures = ["cloudflare", "pexels", "fal"] if s["visual_mode"] != "best" else ["fal", "cloudflare", "pexels"]
    voice = {
        "supertonic": f"Supertonic 3 · {s['supertonic_voice']} (on this PC)",
        "gemini": f"Gemini TTS · {s['gemini_voice']} ({model['gemini_tts']})" if have["gemini"] else "Gemini TTS: no key added",
        "elevenlabs": f"ElevenLabs · {model['elevenlabs']}" if have["elevenlabs"] else "ElevenLabs: no key added",
    }[s["voice_engine"]]
    quick = [f"{names[p]} · {m}" for p, m in writer.QUICK if have[p]]
    short = quick[0] + (f"  (backup: {', '.join(quick[1:])})" if quick[1:] else "") if quick else "No key added"
    render = {"huggingface": "Hugging Face Space (cloud)", "fast": "This PC (fast: CPU + GPU)",
              "local": "This PC (local)"}.get(s["render_mode"], "This PC (local)")
    return [["Script", chain(script)], ["Translation and topics", short], ["Pictures", chain(pictures)], ["Voice", voice],
            ["Video render", render], ["Voice and motion run on", device.name()]]
