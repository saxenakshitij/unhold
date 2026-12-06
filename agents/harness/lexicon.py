"""A second opinion on "yes".

The coordinator model decides whether the caller confirmed, but a confirmation moves money
or changes an account, so the harness will not act on the model's reading alone. The caller's
own words must contain an affirmative: English, Hindi (Devanagari) or Hinglish. The first live
run saw "it is the card ending 7796" read as a yes. Saying no is always safe (it cancels),
so only a *yes* is checked.
"""
from __future__ import annotations

import re

_WORDS = (
    "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "go ahead", "please do", "do it",
    "confirm", "confirmed", "correct", "right", "proceed", "agreed", "that is right",
    "haan", "han", "haa", "ji", "jee", "kar do", "kardo", "karo", "theek hai", "thik hai",
    "bilkul", "sahi hai",
    "\u0939\u093e\u0901", "\u0939\u093e\u0902", "\u091c\u0940", "\u0920\u0940\u0915 \u0939\u0948",
    "\u0915\u0930 \u0926\u094b", "\u0915\u0930\u094b", "\u092c\u093f\u0932\u094d\u0915\u0941\u0932",
    "\u0938\u0939\u0940 \u0939\u0948",
)
_AFFIRMATIVE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in _WORDS) + r")(?!\w)",
                          re.IGNORECASE)


def looks_affirmative(text: str) -> bool:
    return bool(_AFFIRMATIVE.search(text or ""))


_NEGATIVE_WORDS = (
    "no", "nope", "nah", "no thanks", "no thank you", "not now", "never mind", "nevermind", "don't",
    "do not", "cancel", "leave it", "not needed", "no need", "forget it",
    "nahi", "nahin", "nai", "mat", "rehne do", "rahne do", "chhodo", "chodo", "jaane do",
    "zaroorat nahi", "abhi nahi",
    "\u0928\u0939\u0940\u0902", "\u092e\u0924", "\u0930\u0939\u0928\u0947 \u0926\u094b",
    "\u0930\u0939\u0928\u0947 \u0926\u0940\u091c\u093f\u090f", "\u091b\u094b\u0921\u093c\u094b",
    "\u091c\u093e\u0928\u0947 \u0926\u094b", "\u0905\u092d\u0940 \u0928\u0939\u0940\u0902",
    "\u091c\u093c\u0930\u0942\u0930\u0924 \u0928\u0939\u0940\u0902",
)
_NEGATIVE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in _NEGATIVE_WORDS) + r")(?!\w)",
                       re.IGNORECASE)


def looks_negative(text: str) -> bool:
    """A short answer that says no. Used only to *decline*: declining changes nothing, so
    acting on it without the model is safe. Long sentences are left to the model."""
    return len((text or "").split()) <= 6 and bool(_NEGATIVE.search(text or ""))


# Words a caller uses to say "on" or "off" about a setting, in three languages. Deliberately
# specific: "limit on online payments" must not count, "switch it off" and "band kar do" must.
_ON_OFF = re.compile("|".join((
    r"(?<!\w)(?:enable[ds]?|disable[ds]?|activate[ds]?|deactivate[ds]?|resume|restore|pause[ds]?|stop|allow|"
    r"unblock|block|close|reopen)(?!\w)",
    r"(?<!\w)(?:turn|switch|keep|put|leave)(?:\s+\w+){0,5}\s+(?:on|off)(?!\w)",
    r"(?<!\w)(?:payments?|upi|channel|it|them|atm|pos|ecom|online|contactless)\s+(?:on|off)(?!\w)",
    r"(?<!\w)(?:on|off)\s+(?:kar|karo|karna|kijiye|kardo|do|please)(?!\w)",
    r"(?<!\w)(?:band|bandh|chalu|chaalu|shuru|khol|kholo|rok|roko)(?!\w)",
    # Devanagari has no \\w boundary: ऑन must not match inside ऑनलाइन (online)
    "(?<![\u0900-\u097f])(?:\u092c\u0902\u0926|\u092c\u0928\u094d\u0926|\u091a\u093e\u0932\u0942|\u0936\u0941\u0930\u0942|"
    "\u0916\u094b\u0932|\u0930\u094b\u0915|\u0911\u0928|\u0911\u092b|\u090f\u0915\u094d\u091f\u093f\u0935\u0947\u091f|"
    "\u0921\u093f\u090f\u0915\u094d\u091f\u093f\u0935\u0947\u091f)(?![\u0900-\u097f])")), re.IGNORECASE)


def mentions_on_off(text: str) -> bool:
    """Did the caller say whether something should be on or off?"""
    return bool(_ON_OFF.search(text or ""))
