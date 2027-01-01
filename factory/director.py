"""Decides the music mood and which sentences are better shown as an animation than a picture."""
import json
import re

from . import language, logs, music, writer
from .voice import TONES

MOODS = ("devotional", "mystery", "energetic", "calm", "sad")
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# On screen numbers stay as digits; only the spoken script spells them out.
_THUMB_EG = {  # examples in the video's own language, or the AI copies the language of the examples
    "hi": ("🤯 सच, 🤫 रहस्य, 🔥 बड़ी खबर, 🙏 आस्था", "सूरज ढलते ही यहाँ कोई नहीं रुकता", "Hindi (Devanagari)"),
    "en": ("🤯 TRUE, 🤫 SECRET, 🔥 BREAKING, 🧠 FACT", "Nobody stays here after sunset", "English (no Hindi at all)"),
}
_SCREEN_RULE = {
    "hi": "LANGUAGE (strict): every label, title, item and text is everyday Hindi in Devanagari; English words "
          "the sentence has in English letters stay in English letters. "
          "Write numbers as digits (2030, 50%), never as words.",
    "en": "LANGUAGE (strict): every label, title, item and text is English only, no Devanagari. "
          "Write numbers as digits (2030, 50%).",
}


def script_language(lines: list) -> str:
    """The language the script is really in, whatever the setting says now."""
    return "hi" if re.search(r"[\u0900-\u097F]", " ".join(ln["say"] for ln in lines)) else "en"


def direct(script: dict, title: str = "") -> None:
    """Adds script["music"], optional script["music_track"], and line["graphic"]. A failure only means a plainer video."""
    lines = script["lines"]
    lang = script_language(lines)
    listing = "\n".join(f"{i}. {ln['say']}" for i, ln in enumerate(lines))
    cats = music.categories()
    cats = [c for c in cats if c["tracks"]] or cats  # real songs only, when there are any: never the plain generated tone
    cat_names = [c["name"] for c in cats]
    music_menu = "\n".join(
        f"- {c['name']}: tracks =\n" + "\n".join(f"    {t['name']}" + (f"  ({t['note']})" if t.get("note") else "")
                                                for t in c["tracks"]) if c["tracks"]
        else f"- {c['name']}: (built-in generated)"
        for c in cats
    )
    title_line = f"Video title/topic: {json.dumps(title, ensure_ascii=False)}\n" if title else ""
    prompt = f"""
You are a video editor. {title_line}Sentences of one video, numbered:
{listing}

1. "mood": pick the single best music category for this title and script from ONLY these categories:
{music_menu}
2. "music_track": if your chosen category lists tracks above, pick the single filename from that list whose note
   best fits what the title is about and how the video should feel (a horror story gets creepy music, a fun fact
   playful music, a cricket match action music). Return the exact filename without the note; otherwise "".
2. "graphics": sentences that are clearly better as an on-screen animation than as a picture. At most one third of
   them, never sentence 0, never two in a row. Use ONLY facts said in that very sentence. Skip if nothing fits.
   Types:
   {{"type":"number","value":2030,"suffix":"","label":"max 5 words"}}   a year, count or percentage said in the sentence
   {{"type":"timeline","items":[{{"when":"2008","what":"max 4 words"}}]}}   2 to 4 dated events in that sentence
   {{"type":"versus","left":"max 3 words","right":"max 3 words"}}   ONLY two things set against each other: one is better, different, or "not this but that"
   {{"type":"both","left":"max 3 words","right":"max 3 words"}}   two things that simply go together or are both true ("X and Y")
   {{"type":"list","title":"max 4 words","items":["max 4 words"]}}   2 to 4 things named together
   {{"type":"question","text":"max 10 words"}}   a question put to the viewer
   {{"type":"steps","title":"max 4 words","items":["max 5 words"]}}   2 to 4 actions done in order (how-to, process)
   {{"type":"percent","value":70,"label":"max 5 words"}}   only when the sentence says a percentage
   {{"type":"fact","text":"max 12 words from the sentence"}}   one surprising fact worth stopping on
   {{"type":"quote","text":"the quoted words","who":"speaker named in the sentence"}}   only real words someone said
Pick the type from what the sentence itself is. If two could fit, choose the simpler; if unsure, leave the picture.
{_SCREEN_RULE[lang]}

4. "thumbnail": the YouTube thumbnail, made to be clicked (truthful, no fake claims):
   {{"from": number of the sentence whose picture will be the most eye-catching (a face, an emotion, a dramatic
     scene or object; not sentence numbers of graphics),
    "words": "2 to 4 punchy words in the video's spoken language that make people curious (a question, a shocking
     number or a bold claim from the video)",
    "highlight": "the ONE word of "words" to put in a bright box",
    "badge": "one emoji and 1-2 words in the spoken language that label the video, e.g. {_THUMB_EG[lang][0]}",
    "subline": "5 to 8 words in the spoken language under the big words that tell what the video is about and make people curious, e.g. {_THUMB_EG[lang][1]}",
   THUMBNAIL LANGUAGE (strict): "words", "highlight", "badge" and "subline" are in {_THUMB_EG[lang][2]} only.
    "scene": "in English, a detailed picture made only for the thumbnail that shows what the video is about at a glance:
     ONE clear subject from the story, big and close, a strong emotion (shock, awe, fear, curiosity) or its most dramatic
     moment, with one telling detail of the place or time, bold contrasting colours, cinematic light, simple background.
     Never real named people's faces, no text in the picture"}}

3. "tones": how the narrator says a sentence, one of: {", ".join(TONES)}. Only where the sentence clearly calls
   for it, at most half of them; the rest are spoken normally. The opening line is usually curious or mysterious.

Return JSON only: {{"mood": "...", "music_track": "...", "thumbnail": {{...}}, "graphics": {{"<sentence number>": {{...}}}}, "tones": {{"<sentence number>": "..."}}}}
""".strip()
    try:
        plan = writer._json(prompt, 2500)
        mood = plan.get("mood") if plan.get("mood") in cat_names else "calm"
        wanted_track = str(plan.get("music_track") or "").strip()
        avail_tracks = [p.name for p in music.tracks_in(mood)]
        track = wanted_track if wanted_track in avail_tracks else ""
        wanted = dict(plan.get("graphics") or {})
        tones = dict(plan.get("tones") or {})
        thumb = plan.get("thumbnail") if isinstance(plan.get("thumbnail"), dict) else {}
    except (RuntimeError, ValueError, TypeError, AttributeError) as exc:
        logs.add("animations", f"Animations were skipped: {exc}", level="warning")
        script.setdefault("music", "calm")
        return
    script["music"], script["music_track"], script["directed"] = mood, track, True
    words = " ".join(str(thumb.get("words") or "").split()[:5])
    if words and lang != "hi" and not all(language.is_clean(str(thumb.get(k) or ""), lang) for k in ("words", "badge", "subline")):
        logs.add("animations", "Thumbnail text was not in the video's language: using the title instead", level="warning")
        thumb.update(badge="", subline="", highlight="")
        words = " ".join(str(script.get("thumbnail_text") or script.get("title") or "").split()[:5])
    if words:
        script["thumb"] = {"from": int(thumb["from"]) if str(thumb.get("from", "")).isdigit() else 0, "words": words,
                           "highlight": str(thumb.get("highlight") or "").strip(), "badge": str(thumb.get("badge") or "")[:24],
                           "subline": " ".join(str(thumb.get("subline") or "").split()[:9]),
                           "scene": str(thumb.get("scene") or "")[:600]}
    for i, ln in enumerate(lines):
        ln.pop("graphic", None)
        ln.pop("tone", None)
        if tones.get(str(i)) in TONES:
            ln["tone"] = tones[str(i)]
    last, used, seen = -2, 0, {}
    for key in sorted(wanted, key=lambda k: int(k) if str(k).isdigit() else 10**6):
        if not str(key).isdigit():
            continue
        i = int(key)
        if not 0 < i < len(lines) or i - last < 2 or used > len(lines) // 3:
            continue
        graphic = _checked(wanted[key], lines[i]["say"], lang)
        # at most two big "fact" cards, so they stay special
        if graphic and not (graphic["type"] in ("fact", "quote") and seen.get(graphic["type"], 0) >= 2):
            seen[graphic["type"]] = seen.get(graphic["type"], 0) + 1
            lines[i]["graphic"], last, used = graphic, i, used + 1


_JOIN = {"और": "और", "एवं": "और", "तथा": "और", "व": "और", "या": "या", "अथवा": "या", "and": "AND", "&": "AND", "or": "OR"}
_COMPARED = re.compile(r"फ़?र्क|फ़र्क|अंतर|मुक़?ाबल|तुलना|बनाम|\b(?:vs|versus|differen\w*|compar\w*)\b", re.I)
_BETTER = re.compile(r"बेहतर|\b(?:better|worse|than)\b", re.I)
_TOGETHER = re.compile(r"दोनों|साथ|\b(?:both|together)\b", re.I)
_AGAINST = re.compile(r"नहीं|बल्कि|जबकि|लेकिन|मगर|वहीं|तरफ़?|\b(?:not|but|instead|rather|while|whereas)\b", re.I)


def _between(say: str, left: str, right: str) -> str:
    """The word to put between two things: VS only when the sentence really sets them against each other. "" = no card."""
    words = [w.strip("।,.?!…\"'").lower() for w in say.split()]
    left_words, right_words = ({w.lower() for w in t.split()} - set(_JOIN) for t in (left, right))
    joined = ""
    for i, word in enumerate(words):
        before = words[max(0, i - 4):i]
        if (word in _JOIN and left_words & set(before) and right_words & set(words[i + 1:i + 5])
                and not _AGAINST.search(" ".join(before))):  # "not X but Y and Z" does not join X with Z
            joined = _JOIN[word]
            break
    if _COMPARED.search(say):
        return "VS"
    if joined:
        return "VS" if _BETTER.search(say) and not _TOGETHER.search(say) else joined
    return "VS" if _AGAINST.search(say) or _BETTER.search(say) else ""


def _checked(raw, say: str, lang: str):
    """Only well-formed animations whose text is short, in the right language and backed by the sentence."""

    def text(value, limit):
        value = str(value or "").strip().translate(_DIGITS)
        if not all(said(n.replace(",", "")) for n in _NUMBER.findall(value)):
            return ""
        letters = re.sub(r"[0-9%₹]", "", value)  # digits and their signs are fine on screen in any language
        return value if 0 < len(value) <= limit and language.is_clean(letters, lang) else ""

    def said(number) -> bool:  # never show a number the narrator does not say
        plain = str(number)
        if plain in say.replace(",", ""):
            return True
        return lang == "hi" and language.numbers_to_words(plain) in say

    def from_sentence(value: str) -> bool:  # facts and quotes must not add anything new
        def tokens(t):
            return [w for w in re.split(r"[\s।,.?!\"'“”:;()-]+", t.lower()) if len(w) > 1]
        have = tokens(say)
        want = tokens(language.numbers_to_words(value) if lang == "hi" else value)
        return bool(want) and sum(w in have for w in want) / len(want) >= 0.7

    if not isinstance(raw, dict):
        return None
    kind = raw.get("type")
    if kind == "number":
        try:
            value = float(str(raw.get("value")).replace(",", ""))
        except ValueError:
            return None
        value = int(value) if value.is_integer() else value
        label = text(raw.get("label"), 44)
        suffix = "%" if "%" in str(raw.get("suffix")) else ""
        return {"type": kind, "value": value, "suffix": suffix, "label": label} if label and said(value) else None
    if kind == "timeline":
        items = []
        for item in list(raw.get("items") or [])[:4]:
            if not isinstance(item, dict):
                return None
            when = re.sub(r"[^0-9]", "", str(item.get("when", "")).translate(_DIGITS))
            what = text(item.get("what"), 34)
            if not (when and what and said(when)):
                return None
            items.append({"when": when, "what": what})
        return {"type": kind, "items": items} if len(items) >= 2 else None
    if kind in ("versus", "both"):  # the sentence decides which of the two it is, not the AI
        left, right = text(raw.get("left"), 26), text(raw.get("right"), 26)
        link = _between(say, left, right) if left and right else ""
        return {"type": "versus", "left": left, "right": right, "link": link} if link else None
    if kind == "list":
        items = [text(v, 34) for v in list(raw.get("items") or [])[:4]]
        if len(items) < 2 or not all(items):
            return None
        return {"type": kind, "title": text(raw.get("title"), 34), "items": items}
    if kind == "steps":
        items = [text(v, 34) for v in list(raw.get("items") or [])[:4]]
        if len(items) < 2 or not all(items):
            return None
        return {"type": kind, "title": text(raw.get("title"), 34), "items": items}
    if kind == "percent":
        try:
            value = float(str(raw.get("value")).replace("%", ""))
        except ValueError:
            return None
        value = int(value) if value.is_integer() else value
        label = text(raw.get("label"), 44)
        named = any(w in say.lower() for w in ("प्रतिशत", "फ़ीसद", "फीसद", "percent", "%"))
        return {"type": kind, "value": value, "label": label} if label and 0 < value <= 100 and named and said(value) else None
    if kind == "fact":
        fact = text(raw.get("text"), 90)
        return {"type": kind, "text": fact} if fact and from_sentence(fact) else None
    if kind == "quote":
        quote, who = text(raw.get("text"), 120), text(raw.get("who"), 34)
        if not (quote and from_sentence(quote)):
            return None
        return {"type": kind, "text": quote, "who": who if who and from_sentence(who) else ""}
    if kind == "question" and "?" in say:
        question = text(raw.get("text"), 90)
        return {"type": kind, "text": question} if question else None
    return None


def reveal_frames(graphic: dict, words: list, start: int, end: int) -> list:
    """The frame at which each part of an animation appears: when it is spoken, else evenly spaced."""
    if graphic["type"] == "versus":
        parts = [graphic["left"], graphic["right"]]
    elif graphic["type"] in ("list", "timeline", "steps"):
        parts = [i["what"] if isinstance(i, dict) else i for i in graphic["items"]]
    else:
        return [start + 6]
    step = max(8, int((end - start) * 0.75 / len(parts)))
    frames, previous = [], start
    for n, part in enumerate(parts):
        if any(re.search(r"[\u0900-\u097F]", w["text"]) for w in words):
            part = language.numbers_to_words(part)  # match what the narrator says
        tokens = [t for t in part.split() if len(t) > 2]
        spoken = next((w["from"] for w in words if w["from"] > previous and any(t in w["text"] for t in tokens)), None)
        frame = spoken if spoken is not None else start + 6 + n * step
        frame = min(max(frame, previous + 6), end - 8)
        frames.append(frame)
        previous = frame
    return frames


def pick_track(category: str, title: str) -> str:
    """When a specific music category has multiple tracks, ask AI which filename suits the video title best."""
    tracks = [p.name for p in music.tracks_in(category)]
    if len(tracks) <= 1 or not title.strip():
        return tracks[0] if tracks else ""
    menu = {t: music.note(category, t) for t in tracks}
    try:
        ans = writer._quick(
            f"Pick the single best background music filename for a video titled {json.dumps(title, ensure_ascii=False)} "
            f"in the category {json.dumps(category, ensure_ascii=False)}. Each file has a note on how it feels.\n"
            f"Available files: {json.dumps(menu, ensure_ascii=False)}\n"
            f"Return JSON only: {{\"track\": \"exact filename from the list\"}}"
        )
        picked = str(ans.get("track") or "").strip()
        if picked in tracks:
            return picked
    except (RuntimeError, ValueError, TypeError, AttributeError):
        pass
    return ""
