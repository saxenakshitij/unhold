"""Languages the agents can serve, and working out which one a customer is using.

Each language has a speech code for Gemini Live. Haryanvi has no speech code
of its own, so it uses Hindi speech and the agent is told to speak Haryanvi;
Hinglish is Hindi-English code-mixing written in Latin script.

Detection is deliberately simple and deterministic: the script a message is
written in decides most cases, a few marker words split languages that share a
script (Hindi, Marathi and Haryanvi all use Devanagari), and a few romanised
marker words catch customers typing their language in English letters. When
nothing is clear the caller keeps the language already in use.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_LANGUAGE = "en"


@dataclass(frozen=True)
class Language:
    code: str
    label: str
    native: str
    script: str
    speech_code: str


LANGUAGES: dict[str, Language] = {lang.code: lang for lang in (
    Language("en", "English", "English", "Latin", "en-IN"),
    Language("hi", "Hindi", "हिन्दी", "Devanagari", "hi-IN"),
    Language("hinglish", "Hinglish", "Hinglish", "Latin", "hi-IN"),
    Language("pa", "Punjabi", "ਪੰਜਾਬੀ", "Gurmukhi", "pa-IN"),
    Language("bgc", "Haryanvi", "हरियाणवी", "Devanagari", "hi-IN"),
    Language("mr", "Marathi", "मराठी", "Devanagari", "mr-IN"),
    Language("bn", "Bengali", "বাংলা", "Bengali", "bn-IN"),
    Language("ta", "Tamil", "தமிழ்", "Tamil", "ta-IN"),
    Language("kn", "Kannada", "ಕನ್ನಡ", "Kannada", "kn-IN"),
    Language("te", "Telugu", "తెలుగు", "Telugu", "te-IN"),
)}

_ALIASES = {
    "english": "en", "en-in": "en", "en-us": "en", "en-gb": "en",
    "hindi": "hi", "hi-in": "hi",
    "hinglish": "hinglish", "hi-latn": "hinglish",
    "punjabi": "pa", "panjabi": "pa", "pa-in": "pa",
    "haryanvi": "bgc", "bgc-in": "bgc",
    "marathi": "mr", "mr-in": "mr",
    "bengali": "bn", "bangla": "bn", "bn-in": "bn",
    "tamil": "ta", "ta-in": "ta",
    "kannada": "kn", "kn-in": "kn",
    "telugu": "te", "te-in": "te",
}


def normalise(value: str | None) -> str | None:
    """A supported language code for a code, locale or name; None if unknown."""
    key = str(value or "").strip().lower()
    if not key:
        return None
    if key in LANGUAGES:
        return key
    return _ALIASES.get(key)


def get(value: str | None) -> Language:
    return LANGUAGES[normalise(value) or DEFAULT_LANGUAGE]


# ---- detection -------------------------------------------------------------
_SCRIPTS = (  # Unicode block -> language (Devanagari is split further below)
    ((0x0900, 0x097F), "hi"),
    ((0x0980, 0x09FF), "bn"),
    ((0x0A00, 0x0A7F), "pa"),
    ((0x0B80, 0x0BFF), "ta"),
    ((0x0C00, 0x0C7F), "te"),
    ((0x0C80, 0x0CFF), "kn"),
)
# Marathi stems match the start of a word; Haryanvi markers match whole words
# (so the Hindi "सैलरी" is not read as Haryanvi "सै").
_MARATHI = ("आहे", "नाही", "मला", "तुम्ही", "माझ", "तुमच", "करायच", "पाहिजे",
            "झाल", "कधी", "किती", "कसं", "नको")
_HARYANVI = ("सै", "कोनी", "थारा", "थारी", "थारे", "म्हारा", "म्हारी", "म्हारे", "म्हैं",
             "किसा", "करया", "बेरा")
_DEVANAGARI_WORD = re.compile(r"[\u0900-\u097F]+")
# Romanised marker words; two different ones are needed. Words that are also
# English banking terms (Telugu "emi" = "what", but EMI) are left out.
_ROMAN = {
    "hinglish": ("kya", "hai", "hain", "nahi", "nahin", "mera", "meri", "mere", "aap", "aapka",
                 "kaise", "kab", "kitna", "kitne", "chahiye", "karna", "karo", "haan", "mujhe",
                 "paise", "kyun", "abhi", "batao", "bataiye", "theek"),
    "pa": ("tusi", "tusin", "tuhada", "tuhadi", "kiddan", "mainu", "sanu", "haanji", "karna ji",
           "dasso", "ki haal"),
    "bgc": ("thara", "thari", "mhara", "mhari", "koni", "bera", "ram ram"),
    "mr": ("mala", "tumhi", "aahe", "aahet", "pahije", "majha", "majhe", "tumcha", "kay zala"),
    "bn": ("ami", "tumi", "apni", "apnar", "kemon", "korbo", "korte", "taka", "bolun", "achhe"),
    "ta": ("enna", "vanakkam", "illai", "romba", "naan", "ungal", "enakku", "panam", "sollunga"),
    "te": ("emiti", "enti", "ledu", "nenu", "meeru", "cheppandi", "namaskaram", "kavali", "naaku", "dabbulu"),
    "kn": ("naanu", "neevu", "yenu", "beku", "hegide", "namaskara", "nanage", "duddu", "maadi"),
}
_ROMAN_RE = {code: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b")
             for code, words in _ROMAN.items()}


def detect(text: str | None) -> str | None:
    """The language of a message, or None when it cannot be told apart from English."""
    text = text or ""
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        for (lo, hi), code in _SCRIPTS:
            if lo <= cp <= hi:
                counts[code] = counts.get(code, 0) + 1
                break
    if counts:
        code = max(counts, key=counts.get)
        if counts[code] >= 2:
            if code == "hi":
                words = _DEVANAGARI_WORD.findall(text)
                marathi = sum(1 for w in words if w.startswith(_MARATHI))
                haryanvi = sum(1 for w in words if w in _HARYANVI) + text.count("राम राम")
                if haryanvi and haryanvi >= marathi:
                    return "bgc"
                if marathi >= 2 or (marathi and "है" not in text and "हैं" not in text):
                    return "mr"
            return code
    low = text.lower()
    best, hits = None, 0
    for code, rx in _ROMAN_RE.items():
        n = len(set(rx.findall(low)))
        if n > hits:
            best, hits = code, n
    return best if hits >= 2 else None


def choose(message: str | None, *, current: str | None = None,
           preferred: str | None = None) -> str:
    """Language for a turn: what the customer wrote in, else the one in use, else
    their preference, else English."""
    return (detect(message) or normalise(current) or normalise(preferred)
            or DEFAULT_LANGUAGE)


def as_list() -> list[dict[str, str]]:
    return [{"code": lang.code, "label": lang.label, "native": lang.native,
             "script": lang.script, "speech_code": lang.speech_code}
            for lang in LANGUAGES.values()]
