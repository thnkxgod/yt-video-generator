"""Keeps the script in the chosen language: numbers as words, no letters from another script."""
import re

_HI = """शून्य एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस
बीस इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस छत्तीस सैंतीस अड़तीस उनतालीस
चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ
साठ इकसठ बासठ तिरसठ चौंसठ पैंसठ छियासठ सड़सठ अड़सठ उनहत्तर सत्तर इकहत्तर बहत्तर तिहत्तर चौहत्तर पचहत्तर छिहत्तर सतहत्तर अठहत्तर उन्यासी
अस्सी इक्यासी बयासी तिरासी चौरासी पचासी छियासी सत्तासी अट्ठासी नवासी नब्बे इक्यानवे बानवे तिरानवे चौरानवे पचानवे छियानवे सत्तानवे अट्ठानवे निन्यानवे""".split()
_UNITS = [(10**7, "करोड़"), (10**5, "लाख"), (1000, "हज़ार"), (100, "सौ")]
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def hindi_number(n: int) -> str:
    if n < 100:
        return _HI[n]
    for size, name in _UNITS:
        if n >= size:
            head, rest = divmod(n, size)
            return f"{hindi_number(head)} {name}" + (f" {hindi_number(rest)}" if rest else "")


def numbers_to_words(text: str) -> str:
    """Hindi only: 2 -> दो, 2030 -> दो हज़ार तीस, 1947 -> उन्नीस सौ सैंतालीस, 3.5% -> तीन दशमलव पाँच प्रतिशत."""
    text = text.translate(_DIGITS)
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"₹\s*(\d+(?:\.\d+)?)", r"\1 रुपये", text)
    text = text.replace("%", " प्रतिशत").replace("&", " और ")

    def spoken(match):
        whole, fraction = match.group(1), match.group(2)
        n = int(whole)
        if len(whole) > 12 or (len(whole) > 1 and whole[0] == "0"):
            words = " ".join(_HI[int(d)] for d in whole)
        elif fraction is None and len(whole) == 4 and 1100 <= n <= 1999:  # years are read in hundreds
            words = f"{_HI[n // 100]} सौ" + (f" {_HI[n % 100]}" if n % 100 else "")
        else:
            words = hindi_number(n)
        if fraction:
            words += " दशमलव " + " ".join(_HI[int(d)] for d in fraction)
        return f" {words} "

    text = re.sub(r"(\d+)(?:\.(\d+))?", spoken, text)
    return re.sub(r" +([।,.?!])", r"\1", re.sub(r"[ \t]{2,}", " ", text)).strip()


def rule(language: str) -> str:
    """Instruction given to the script AI."""
    if language == "hi":
        return ("LANGUAGE (strict): \"say\", \"keyword\", \"title\", \"thumbnail_text\" and \"description\" are the "
                "everyday Hindi people really speak, never shuddh or bookish Hindi. Hindi words are in Devanagari. "
                "Where Indians normally say an English word (computer, technology, WhatsApp, mobile, internet, video), "
                "use that word, not a formal Hindi one. EVERY English word MUST be spelled in English letters, never in "
                "Devanagari, however common it is (phone, battery, screen, app, video, office, time, tension): write "
                "\"phone की battery\", NOT \"फ़ोन की बैटरी\"; \"screen की brightness\", NOT \"स्क्रीन की चमक\". "
                "Never write Hindi words in English letters. In \"say\" and \"keyword\" no digits: write every "
                "number as Hindi words (2 -> दो, 2030 -> दो हज़ार तीस, 50% -> पचास प्रतिशत); \"title\", "
                "\"thumbnail_text\" and \"description\" keep numbers as digits (4.8, 2027, 50%). "
                "Only \"show\", \"stock\", \"mood\" and \"tags\" are fully English.")
    return ("LANGUAGE (strict): \"say\", \"keyword\", \"title\", \"thumbnail_text\" and \"description\" are English only, "
            "for a worldwide English audience, from the first line to the last (the question and the subscribe line too). "
            "No Devanagari or any other script, and no Hindi or Hinglish words in English letters either.")


HINGLISH = r"\b(?:hai|hain|ke|ki|ko|kar|karo|kijiye|lijiye|aur|bhi|yeh|ye|kya|nahi|nahin|liye|aisi|kahaniyon|dosto|zaroor|abhi)\b"


def is_clean(text: str, language: str, spoken: bool = True) -> bool:
    text = str(text)
    if language != "hi":
        # Devanagari, or Hindi typed in English letters ("channel ko subscribe kar lijiye")
        return not (re.search(r"[ऀ-ॿ]", text) or len(re.findall(HINGLISH, text, re.I)) >= 2)
    # English words are welcome in Hindi, but a whole English or Roman sentence is not
    all_english = len(text.split()) > 3 and not re.search(r"[ऀ-ॿ]", text)
    return not (all_english or (spoken and re.search(r"[0-9०-९%₹&$]", text)))  # titles may keep digits
