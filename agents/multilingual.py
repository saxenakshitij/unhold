"""What the agents need to work in each supported language.

* Phrases that raise care signals (bereavement, self-harm, third-party
  pressure, hardship, vulnerability), in each language's own script and in
  common romanised spellings.
* Words that show the customer is unsure, and short yes/no words, used by the
  confidence score.
* The scripted care replies, which are spoken without the model.
* The instruction that tells the model which language and script to reply in.

Indic phrases are matched as plain substrings: Python's word boundaries break
on vowel signs in Indic scripts. Bare words for "loan" or "illness" are left
out on purpose, because customers use them in ordinary servicing questions and
a false care signal pauses the account.

The care replies and phrase lists were written for this build and should be
reviewed by a native speaker of each language before production use.
"""
from __future__ import annotations

import re

from cms.domain import languages

# ---- care signals --------------------------------------------------------------
# (signal type, severity, phrases); severities match the English patterns.
_CARE_PHRASES: dict[str, list[tuple[str, str, tuple[str, ...]]]] = {
    "hi": [
        ("SELF_HARM", "HIGH", ("आत्महत्या", "जान दे दूं", "जान दे दूँ", "मर जाना चाहत",
                               "जीना नहीं चाहत", "खुद को खत्म")),
        ("BEREAVEMENT", "HIGH", ("देहांत", "निधन", "स्वर्गवास", "मौत हो गई", "अंतिम संस्कार",
                                 "चल बसे")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("ज़बरदस्ती", "जबरदस्ती", "धमकी", "मजबूर कर",
                                          "दबाव डाल")),
        ("HARDSHIP", "MEDIUM", ("नौकरी चली गई", "नौकरी चली गयी", "नौकरी छूट", "पैसे नहीं हैं",
                                "तनख्वाह नहीं", "सैलरी नहीं आई", "कारोबार बंद")),
        ("VULNERABILITY", "MEDIUM", ("अस्पताल में", "कैंसर", "इलाज चल")),
    ],
    "bgc": [
        ("HARDSHIP", "MEDIUM", ("नौकरी छूटगी", "पीस्से कोनी", "पैसे कोनी")),
    ],
    "hinglish": [
        ("SELF_HARM", "HIGH", ("aatmahatya", "atmahatya", "mar jaana chahta", "mar jana chahta",
                               "jeena nahi chahta", "jeena nahi chahti", "jaan de dunga",
                               "jaan de dungi")),
        ("BEREAVEMENT", "HIGH", ("dehant", "nidhan", "swargwas", "chal base")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("zabardasti", "jabardasti", "dhamki", "majboor kar")),
        ("HARDSHIP", "MEDIUM", ("naukri chali gayi", "job chali gayi", "job chali gai",
                                "paise nahi hai", "salary nahi aayi", "salary nahi aai")),
        ("VULNERABILITY", "MEDIUM", ("hospital mein", "aspatal mein", "aspataal")),
    ],
    "pa": [
        ("SELF_HARM", "HIGH", ("ਖੁਦਕੁਸ਼ੀ", "ਖ਼ੁਦਕੁਸ਼ੀ", "ਆਤਮ ਹੱਤਿਆ", "ਜੀਣਾ ਨਹੀਂ ਚਾਹੁੰਦ",
                               "ਮਰ ਜਾਣਾ ਚਾਹੁੰਦ")),
        ("BEREAVEMENT", "HIGH", ("ਚੜ੍ਹਾਈ ਕਰ ਗਏ", "ਮੌਤ ਹੋ ਗਈ", "ਦੇਹਾਂਤ", "ਅੰਤਿਮ ਸੰਸਕਾਰ")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("ਜ਼ਬਰਦਸਤੀ", "ਜਬਰਦਸਤੀ", "ਧਮਕੀ", "ਮਜਬੂਰ ਕਰ")),
        ("HARDSHIP", "MEDIUM", ("ਨੌਕਰੀ ਚਲੀ ਗਈ", "ਨੌਕਰੀ ਛੁੱਟ", "ਪੈਸੇ ਨਹੀਂ ਹਨ", "ਤਨਖਾਹ ਨਹੀਂ")),
        ("VULNERABILITY", "MEDIUM", ("ਹਸਪਤਾਲ ਵਿੱਚ", "ਹਸਪਤਾਲ ਵਿਚ", "ਕੈਂਸਰ")),
    ],
    "mr": [
        ("SELF_HARM", "HIGH", ("आत्महत्या", "जगायचं नाही", "जगायचे नाही", "जीव द्याव",
                               "मरून जावंसं")),
        ("BEREAVEMENT", "HIGH", ("वारले", "वारली", "निधन", "देवाघरी गेल", "मृत्यू झाला",
                                 "अंत्यसंस्कार")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("जबरदस्ती", "धमकी", "भाग पाडत")),
        ("HARDSHIP", "MEDIUM", ("नोकरी गेली", "नोकरी सुटली", "पैसे नाहीत", "पगार झाला नाही",
                                "पगार आला नाही")),
        ("VULNERABILITY", "MEDIUM", ("रुग्णालयात", "हॉस्पिटलमध्ये", "कॅन्सर")),
    ],
    "bn": [
        ("SELF_HARM", "HIGH", ("আত্মহত্যা", "বাঁচতে চাই না", "মরে যেতে চাই")),
        ("BEREAVEMENT", "HIGH", ("মারা গেছেন", "মারা গেছে", "মারা গেলেন", "প্রয়াত", "পরলোকগমন",
                                 "মৃত্যু হয়েছে", "শ্রাদ্ধ")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("জোর করছে", "জোর করে বলাচ্ছে", "হুমকি", "চাপ দিচ্ছে")),
        ("HARDSHIP", "MEDIUM", ("চাকরি চলে গেছে", "চাকরি নেই", "টাকা নেই", "বেতন পাইনি",
                                "বেতন হয়নি")),
        ("VULNERABILITY", "MEDIUM", ("হাসপাতালে", "ক্যান্সার")),
    ],
    "ta": [
        ("SELF_HARM", "HIGH", ("தற்கொலை", "வாழ விருப்பமில்லை", "சாக வேண்டும்", "உயிரை மாய்த்து")),
        ("BEREAVEMENT", "HIGH", ("இறந்துவிட்டார்", "இறந்து விட்டார்", "இறந்துவிட்டாள்", "காலமானார்",
                                 "மறைந்தார்", "இறுதிச் சடங்கு", "இறந்தார்")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("கட்டாயப்படுத்து", "மிரட்டு")),
        ("HARDSHIP", "MEDIUM", ("வேலை போய்விட்டது", "வேலை போச்சு", "வேலை இல்லை", "பணம் இல்லை",
                                "சம்பளம் வரவில்லை")),
        ("VULNERABILITY", "MEDIUM", ("மருத்துவமனையில்", "ஆஸ்பத்திரியில்", "புற்றுநோய்")),
    ],
    "te": [
        ("SELF_HARM", "HIGH", ("ఆత్మహత్య", "బతకాలని లేదు", "చనిపోవాలని")),
        ("BEREAVEMENT", "HIGH", ("చనిపోయారు", "చనిపోయాడు", "చనిపోయింది", "మరణించారు", "కాలం చేశారు",
                                 "స్వర్గస్తులయ్యారు", "అంత్యక్రియలు")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("బలవంతం", "బెదిరి")),
        ("HARDSHIP", "MEDIUM", ("ఉద్యోగం పోయింది", "ఉద్యోగం లేదు", "డబ్బులు లేవు", "జీతం రాలేదు")),
        ("VULNERABILITY", "MEDIUM", ("ఆసుపత్రిలో", "హాస్పిటల్లో", "క్యాన్సర్")),
    ],
    "kn": [
        ("SELF_HARM", "HIGH", ("ಆತ್ಮಹತ್ಯೆ", "ಬದುಕಲು ಇಷ್ಟವಿಲ್ಲ", "ಸಾಯಬೇಕು")),
        ("BEREAVEMENT", "HIGH", ("ತೀರಿಕೊಂಡರು", "ತೀರಿಹೋದರು", "ನಿಧನರಾದರು", "ಸತ್ತುಹೋದರು",
                                 "ಅಂತ್ಯಕ್ರಿಯೆ")),
        ("THIRD_PARTY_PRESSURE", "HIGH", ("ಬಲವಂತ", "ಬೆದರಿಕೆ")),
        ("HARDSHIP", "MEDIUM", ("ಕೆಲಸ ಹೋಯಿತು", "ಕೆಲಸ ಇಲ್ಲ", "ಹಣ ಇಲ್ಲ", "ದುಡ್ಡು ಇಲ್ಲ", "ಸಂಬಳ ಬಂದಿಲ್ಲ")),
        ("VULNERABILITY", "MEDIUM", ("ಆಸ್ಪತ್ರೆಯಲ್ಲಿ", "ಕ್ಯಾನ್ಸರ್")),
    ],
    "roman": [  # romanised spellings of the regional languages
        ("BEREAVEMENT", "HIGH", ("chadhai kar gaye", "vaarle", "devaghari gele", "mara gechhen",
                                 "mara geche", "iranthuvittar", "iranthu vittar", "kaalamanar",
                                 "chanipoyaru", "teerikondaru", "nidhanaradaru")),
        ("HARDSHIP", "MEDIUM", ("naukri geli", "paise nahit", "chakri chole geche", "taka nei",
                                "velai pochu", "panam illa", "udyogam poyindi", "dabbulu levu",
                                "kelasa hoyitu", "duddu illa")),
    ],
}
# "Is no more", "passed", "completed" and "expired" are everyday words too: "पैसे
# नहीं रहे" is "no money left", "due date guzar gayi" is "the due date passed",
# "EMI poore ho gaye" is "the EMIs are done". They mean a death only when a family
# member is named just before, so they are matched only in that position.
_KIN = ("पापा", "पापाजी", "पिताजी", "पिता", "बाबूजी", "बापू", "माँ", "मां", "माता", "माताजी",
        "मम्मी", "अम्मा", "पति", "पत्नी", "बीवी", "घरवाली", "घरवाला", "भाई", "भैया", "बहन",
        "दीदी", "बेटा", "बेटी", "दादा", "दादी", "नाना", "नानी", "ससुर", "सास", "चाचा", "चाची",
        "मामा", "मामी", "ताऊ", "ताई", "जीजा", "हसबैंड", "वाइफ",
        "ਪਿਤਾ", "ਪਾਪਾ", "ਬਾਪੂ", "ਮਾਂ", "ਮਾਤਾ", "ਮੰਮੀ", "ਬੇਬੇ", "ਪਤੀ", "ਪਤਨੀ", "ਘਰਵਾਲੀ",
        "ਘਰਵਾਲਾ", "ਭਰਾ", "ਭੈਣ", "ਪੁੱਤ", "ਪੁੱਤਰ", "ਧੀ", "ਦਾਦਾ", "ਦਾਦੀ", "ਨਾਨਾ", "ਨਾਨੀ",
        "ਸਹੁਰਾ", "ਸੱਸ", "ਚਾਚਾ", "ਚਾਚੀ", "ਮਾਮਾ",
        "papa", "pitaji", "pita", "babuji", "bapu", "maa", "mummy", "mumma", "mom", "mother",
        "father", "dad", "daddy", "amma", "pati", "patni", "biwi", "husband", "wife", "bhai",
        "bhaiya", "behen", "behan", "didi", "beta", "beti", "son", "daughter", "dada", "dadi",
        "nana", "nani", "sasur", "saas", "chacha", "chachi", "mama", "mami", "brother",
        "sister", "gharwali", "gharwala", "bebe")
_PASSED = ("गुज़र गए", "गुजर गए", "गुज़र गई", "गुजर गई", "गुजर गये", "गुज़र गये", "नहीं रहे",
           "नहीं रहीं", "गुजर गे", "ना रहे", "पूरे हो गे", "पूरे हो गए",
           "ਗੁਜ਼ਰ ਗਏ", "ਗੁਜਰ ਗਏ", "ਗੁਜ਼ਰ ਗਈ", "ਪੂਰੇ ਹੋ ਗਏ", "ਨਹੀਂ ਰਹੇ",
           "guzar gaye", "gujar gaye", "guzar gayi", "gujar gayi", "guzar gaye hain",
           "nahi rahe", "nahin rahe", "expire ho gaye", "expire ho gayi", "poore ho gaye",
           "pure ho gaye")
_KIN_PASSED = re.compile(
    r"(?:^|[\s,.!?।])(?:" + "|".join(re.escape(k) for k in sorted(_KIN, key=len, reverse=True))
    + r")(?:\s+जी|\s+ji|\s+ਜੀ)?(?:\s+[^\s,.!?।]+){0,4}?\s+(?:"
    + "|".join(re.escape(p) for p in _PASSED) + ")", re.IGNORECASE)

SIGNAL_PATTERNS: list[tuple[str, str, re.Pattern]] = [
    (sig, sev, re.compile("|".join(re.escape(p) for p in phrases), re.IGNORECASE))
    for groups in _CARE_PHRASES.values() for sig, sev, phrases in groups
] + [("BEREAVEMENT", "HIGH", _KIN_PASSED)]

# ---- confidence words ------------------------------------------------------------
_UNSURE = ("पता नहीं", "शायद", "मालूम नहीं", "याद नहीं", "बेरा कोनी", "बेरा नी",
           "pata nahi", "pata nahin", "shayad", "maloom nahi", "yaad nahi", "pata koni",
           "ਪਤਾ ਨਹੀਂ", "ਸ਼ਾਇਦ", "ਯਾਦ ਨਹੀਂ", "pata ni",
           "माहीत नाही", "माहित नाही", "कदाचित", "आठवत नाही",
           "জানি না", "হয়তো", "মনে নেই", "jani na",
           "தெரியாது", "தெரியலை", "ஒருவேளை", "ஞாபகம் இல்லை", "theriyala", "theriyathu",
           "తెలియదు", "తెలీదు", "బహుశా", "గుర్తు లేదు", "teliyadu",
           "ಗೊತ್ತಿಲ್ಲ", "ಬಹುಶಃ", "ನೆನಪಿಲ್ಲ", "gottilla")
UNSURE_RE = re.compile("|".join(re.escape(p) for p in _UNSURE), re.IGNORECASE)

YES_WORDS = frozenset({
    "हाँ", "हां", "जी", "ठीक", "haan", "han", "ha", "ji", "theek", "thik",
    "ਹਾਂ", "ਹਾਂਜੀ", "ਜੀ", "ਠੀਕ", "haanji",
    "हो", "होय", "barobar",
    "হ্যাঁ", "হাঁ", "ঠিক", "accha", "thik ache",
    "ஆமா", "ஆமாம்", "சரி", "aama", "aamam", "sari",
    "అవును", "సరే", "avunu", "sare",
    "ಹೌದು", "ಸರಿ", "houdu",
})
NO_WORDS = frozenset({
    "नहीं", "ना", "मत", "कोनी", "nahi", "nahin", "na", "mat",
    "ਨਹੀਂ", "ਨਾ", "नाही", "नको", "nako",
    "না", "নাহ",
    "இல்லை", "இல்ல", "வேண்டாம்", "illa", "illai", "vendam",
    "లేదు", "వద్దు", "ledu", "vaddu",
    "ಇಲ್ಲ", "ಬೇಡ", "beda",
})

# ---- scripted care replies --------------------------------------------------------
# Haryanvi callers hear the Hindi reply; respectful Hindi is clearer in a crisis.
CARE_REPLIES: dict[str, dict[str, str]] = {
    "hi": {
        "SELF_HARM": (
            "मुझे बहुत दुख है कि आप ऐसा महसूस कर रहे हैं, और बताने के लिए धन्यवाद। अगर आप अभी "
            "खतरे में हैं, तो कृपया 112 पर कॉल करें। आप टेली-मानस हेल्पलाइन 14416 पर कभी भी बात कर "
            "सकते हैं। यह कॉल अब हमारे एक साथी को दी जा रही है, और आज आपके खाते में कोई बदलाव नहीं होगा।"),
        "BEREAVEMENT": (
            "आपके नुकसान के लिए हमें गहरा दुख है। इस खाते से जुड़ी किसी भी बात की कोई जल्दी नहीं है। "
            "आपकी कॉल हमारी शोक सहायता टीम के एक साथी को दी जा रही है, जो आगे की प्रक्रिया में मदद "
            "करेंगे, और तब तक रिमाइंडर और ऑफ़र रोक दिए गए हैं।"),
        "THIRD_PARTY_PRESSURE": (
            "बताने के लिए धन्यवाद। आपकी सुरक्षा के लिए इस कॉल पर खाते में कोई बदलाव नहीं किया जाएगा। "
            "आपकी कॉल एक साथी को दी जा रही है जो अकेले में आपकी मदद कर सकते हैं। अगर आप खतरे में "
            "हैं, तो कृपया 112 पर कॉल करें।"),
    },
    "hinglish": {
        "SELF_HARM": (
            "Mujhe bahut dukh hai ki aap aisa mehsoos kar rahe hain, aur batane ke liye shukriya. "
            "Agar aap abhi khatre mein hain, toh please 112 par call karein. Aap Tele-MANAS helpline "
            "14416 par kabhi bhi baat kar sakte hain. Yeh call ab hamare ek colleague ko di ja rahi "
            "hai, aur aaj aapke account mein koi badlav nahi hoga."),
        "BEREAVEMENT": (
            "Aapke nuksaan ke liye humein gehra dukh hai. Is account se judi kisi baat ki koi jaldi "
            "nahi hai. Aapki call hamari bereavement support team ke ek colleague ko di ja rahi hai "
            "jo aage ki process mein madad karenge, aur tab tak reminders aur offers rok diye gaye hain."),
        "THIRD_PARTY_PRESSURE": (
            "Batane ke liye shukriya. Aapki suraksha ke liye is call par account mein koi badlav nahi "
            "kiya jayega. Aapki call ek colleague ko di ja rahi hai jo akele mein aapki madad kar sakte "
            "hain. Agar aap khatre mein hain, toh please 112 par call karein."),
    },
    "pa": {
        "SELF_HARM": (
            "ਸਾਨੂੰ ਬਹੁਤ ਦੁੱਖ ਹੈ ਕਿ ਤੁਸੀਂ ਇਸ ਤਰ੍ਹਾਂ ਮਹਿਸੂਸ ਕਰ ਰਹੇ ਹੋ, ਅਤੇ ਦੱਸਣ ਲਈ ਧੰਨਵਾਦ। ਜੇ ਤੁਸੀਂ ਇਸ ਵੇਲੇ "
            "ਖ਼ਤਰੇ ਵਿੱਚ ਹੋ, ਤਾਂ ਕਿਰਪਾ ਕਰਕੇ 112 'ਤੇ ਕਾਲ ਕਰੋ। ਤੁਸੀਂ ਟੈਲੀ-ਮਾਨਸ ਹੈਲਪਲਾਈਨ 14416 'ਤੇ ਕਿਸੇ ਵੀ ਵੇਲੇ "
            "ਗੱਲ ਕਰ ਸਕਦੇ ਹੋ। ਤੁਹਾਡੀ ਕਾਲ ਹੁਣ ਸਾਡੇ ਇੱਕ ਸਾਥੀ ਨੂੰ ਦਿੱਤੀ ਜਾ ਰਹੀ ਹੈ, ਅਤੇ ਅੱਜ ਤੁਹਾਡੇ ਖਾਤੇ ਵਿੱਚ ਕੋਈ "
            "ਬਦਲਾਅ ਨਹੀਂ ਹੋਵੇਗਾ।"),
        "BEREAVEMENT": (
            "ਤੁਹਾਡੇ ਨੁਕਸਾਨ ਦਾ ਸਾਨੂੰ ਬਹੁਤ ਦੁੱਖ ਹੈ। ਇਸ ਖਾਤੇ ਨਾਲ ਜੁੜੀ ਕਿਸੇ ਵੀ ਗੱਲ ਦੀ ਕੋਈ ਕਾਹਲੀ ਨਹੀਂ ਹੈ। ਤੁਹਾਡੀ "
            "ਕਾਲ ਸਾਡੀ ਸੋਗ ਸਹਾਇਤਾ ਟੀਮ ਦੇ ਇੱਕ ਸਾਥੀ ਨੂੰ ਦਿੱਤੀ ਜਾ ਰਹੀ ਹੈ ਜੋ ਅੱਗੇ ਦੀ ਪ੍ਰਕਿਰਿਆ ਵਿੱਚ ਮਦਦ ਕਰਨਗੇ, "
            "ਅਤੇ ਉਦੋਂ ਤੱਕ ਰਿਮਾਈਂਡਰ ਅਤੇ ਆਫ਼ਰ ਰੋਕ ਦਿੱਤੇ ਗਏ ਹਨ।"),
        "THIRD_PARTY_PRESSURE": (
            "ਦੱਸਣ ਲਈ ਧੰਨਵਾਦ। ਤੁਹਾਡੀ ਸੁਰੱਖਿਆ ਲਈ ਇਸ ਕਾਲ 'ਤੇ ਖਾਤੇ ਵਿੱਚ ਕੋਈ ਬਦਲਾਅ ਨਹੀਂ ਕੀਤਾ ਜਾਵੇਗਾ। ਤੁਹਾਡੀ ਕਾਲ "
            "ਇੱਕ ਸਾਥੀ ਨੂੰ ਦਿੱਤੀ ਜਾ ਰਹੀ ਹੈ ਜੋ ਇਕੱਲੇ ਵਿੱਚ ਤੁਹਾਡੀ ਮਦਦ ਕਰ ਸਕਦੇ ਹਨ। ਜੇ ਤੁਸੀਂ ਖ਼ਤਰੇ ਵਿੱਚ ਹੋ, ਤਾਂ "
            "ਕਿਰਪਾ ਕਰਕੇ 112 'ਤੇ ਕਾਲ ਕਰੋ।"),
    },
    "mr": {
        "SELF_HARM": (
            "तुम्हाला असं वाटतंय याचं आम्हाला खूप वाईट वाटतं, आणि सांगितल्याबद्दल धन्यवाद. तुम्ही आत्ता "
            "धोक्यात असाल तर कृपया 112 वर कॉल करा. तुम्ही टेली-मानस हेल्पलाइन 14416 वर कधीही बोलू शकता. "
            "तुमचा कॉल आता आमच्या एका सहकाऱ्याकडे दिला जात आहे, आणि आज तुमच्या खात्यात कोणताही बदल "
            "केला जाणार नाही."),
        "BEREAVEMENT": (
            "तुमच्या दुःखात आम्ही सहभागी आहोत. या खात्याबद्दल कोणत्याही गोष्टीची घाई नाही. तुमचा कॉल "
            "आमच्या शोक सहाय्य टीममधील एका सहकाऱ्याकडे दिला जात आहे, जे पुढील प्रक्रियेत मदत करतील, "
            "आणि तोपर्यंत रिमाइंडर आणि ऑफर थांबवले आहेत."),
        "THIRD_PARTY_PRESSURE": (
            "सांगितल्याबद्दल धन्यवाद. तुमच्या सुरक्षिततेसाठी या कॉलवर खात्यात कोणताही बदल केला जाणार नाही. "
            "तुमचा कॉल एका सहकाऱ्याकडे दिला जात आहे जे तुमच्याशी खासगीत बोलून मदत करू शकतील. तुम्ही "
            "धोक्यात असाल तर कृपया 112 वर कॉल करा."),
    },
    "bn": {
        "SELF_HARM": (
            "আপনি এমন বোধ করছেন জেনে আমরা সত্যিই দুঃখিত, এবং আমাদের জানানোর জন্য ধন্যবাদ। আপনি যদি এখন "
            "বিপদে থাকেন, দয়া করে 112-এ ফোন করুন। আপনি যে কোনো সময় টেলি-মানস হেল্পলাইন 14416-এ কথা বলতে "
            "পারেন। আপনার কলটি এখন আমাদের একজন সহকর্মীর কাছে দেওয়া হচ্ছে, এবং আজ আপনার অ্যাকাউন্টে কোনো "
            "পরিবর্তন করা হবে না।"),
        "BEREAVEMENT": (
            "আপনার এই ক্ষতিতে আমরা গভীরভাবে দুঃখিত। এই অ্যাকাউন্টের কোনো বিষয়ে কোনো তাড়া নেই। আপনার কলটি "
            "আমাদের শোক সহায়তা দলের একজন সহকর্মীর কাছে দেওয়া হচ্ছে, যিনি পরবর্তী ধাপে আপনাকে সাহায্য "
            "করবেন, এবং ততদিন রিমাইন্ডার ও অফার বন্ধ রাখা হয়েছে।"),
        "THIRD_PARTY_PRESSURE": (
            "আমাদের জানানোর জন্য ধন্যবাদ। আপনার নিরাপত্তার জন্য এই কলে অ্যাকাউন্টে কোনো পরিবর্তন করা হবে না। "
            "আপনার কলটি একজন সহকর্মীর কাছে দেওয়া হচ্ছে, যিনি একান্তে আপনাকে সাহায্য করতে পারবেন। আপনি "
            "বিপদে থাকলে দয়া করে 112-এ ফোন করুন।"),
    },
    "ta": {
        "SELF_HARM": (
            "நீங்கள் இப்படி உணர்வது எங்களுக்கு மிகவும் வருத்தமாக இருக்கிறது, எங்களிடம் சொன்னதற்கு நன்றி. "
            "நீங்கள் இப்போது ஆபத்தில் இருந்தால், தயவுசெய்து 112-ஐ அழைக்கவும். டெலி-மானஸ் உதவி எண் 14416-இல் "
            "எப்போது வேண்டுமானாலும் பேசலாம். உங்கள் அழைப்பு இப்போது எங்கள் சக ஊழியர் ஒருவரிடம் "
            "மாற்றப்படுகிறது, இன்று உங்கள் கணக்கில் எந்த மாற்றமும் செய்யப்படாது."),
        "BEREAVEMENT": (
            "உங்கள் இழப்புக்கு எங்கள் ஆழ்ந்த இரங்கல். இந்தக் கணக்கு தொடர்பான எதற்கும் அவசரம் இல்லை. உங்கள் "
            "அழைப்பு எங்கள் துக்க ஆதரவுக் குழுவின் சக ஊழியர் ஒருவரிடம் மாற்றப்படுகிறது, அவர் அடுத்த படிகளில் "
            "உதவுவார்; அதுவரை நினைவூட்டல்களும் சலுகைகளும் நிறுத்தி வைக்கப்பட்டுள்ளன."),
        "THIRD_PARTY_PRESSURE": (
            "எங்களிடம் சொன்னதற்கு நன்றி. உங்கள் பாதுகாப்புக்காக இந்த அழைப்பில் கணக்கில் எந்த மாற்றமும் "
            "செய்யப்படாது. தனிப்பட்ட முறையில் உதவக்கூடிய சக ஊழியர் ஒருவரிடம் உங்கள் அழைப்பு மாற்றப்படுகிறது. "
            "நீங்கள் ஆபத்தில் இருந்தால், தயவுசெய்து 112-ஐ அழைக்கவும்."),
    },
    "te": {
        "SELF_HARM": (
            "మీరు ఇలా భావిస్తున్నందుకు మాకు చాలా బాధగా ఉంది, మాతో చెప్పినందుకు ధన్యవాదాలు. మీరు ఇప్పుడు "
            "ప్రమాదంలో ఉంటే, దయచేసి 112కు కాల్ చేయండి. మీరు టెలి-మానస్ హెల్ప్‌లైన్ 14416లో ఎప్పుడైనా "
            "మాట్లాడవచ్చు. మీ కాల్ ఇప్పుడు మా సహోద్యోగికి బదిలీ చేయబడుతోంది, ఈ రోజు మీ ఖాతాలో ఎలాంటి మార్పు "
            "చేయబడదు."),
        "BEREAVEMENT": (
            "మీకు కలిగిన నష్టానికి మా ప్రగాఢ సానుభూతి. ఈ ఖాతాకు సంబంధించి దేనికీ తొందర లేదు. మీ కాల్ మా "
            "సంతాప సహాయ బృందంలోని సహోద్యోగికి బదిలీ చేయబడుతోంది, వారు తదుపరి ప్రక్రియలో సహాయం చేస్తారు; "
            "అప్పటివరకు రిమైండర్లు, ఆఫర్లు ఆపివేయబడ్డాయి."),
        "THIRD_PARTY_PRESSURE": (
            "మాతో చెప్పినందుకు ధన్యవాదాలు. మీ భద్రత కోసం ఈ కాల్‌లో ఖాతాలో ఎలాంటి మార్పు చేయబడదు. ఏకాంతంగా "
            "మీకు సహాయం చేయగల సహోద్యోగికి మీ కాల్ బదిలీ చేయబడుతోంది. మీరు ప్రమాదంలో ఉంటే, దయచేసి 112కు "
            "కాల్ చేయండి."),
    },
    "kn": {
        "SELF_HARM": (
            "ನೀವು ಹೀಗೆ ಅನುಭವಿಸುತ್ತಿರುವುದಕ್ಕೆ ನಮಗೆ ತುಂಬಾ ಬೇಸರವಾಗಿದೆ, ನಮಗೆ ಹೇಳಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು. ನೀವು ಈಗ "
            "ಅಪಾಯದಲ್ಲಿದ್ದರೆ, ದಯವಿಟ್ಟು 112ಕ್ಕೆ ಕರೆ ಮಾಡಿ. ಟೆಲಿ-ಮಾನಸ್ ಸಹಾಯವಾಣಿ 14416ರಲ್ಲಿ ಯಾವಾಗ ಬೇಕಾದರೂ "
            "ಮಾತನಾಡಬಹುದು. ನಿಮ್ಮ ಕರೆಯನ್ನು ಈಗ ನಮ್ಮ ಸಹೋದ್ಯೋಗಿಯೊಬ್ಬರಿಗೆ ವರ್ಗಾಯಿಸಲಾಗುತ್ತಿದೆ, ಇಂದು ನಿಮ್ಮ ಖಾತೆಯಲ್ಲಿ "
            "ಯಾವುದೇ ಬದಲಾವಣೆ ಮಾಡಲಾಗುವುದಿಲ್ಲ."),
        "BEREAVEMENT": (
            "ನಿಮ್ಮ ನಷ್ಟಕ್ಕೆ ನಮ್ಮ ಆಳವಾದ ಸಂತಾಪಗಳು. ಈ ಖಾತೆಗೆ ಸಂಬಂಧಿಸಿದ ಯಾವುದಕ್ಕೂ ಆತುರವಿಲ್ಲ. ನಿಮ್ಮ ಕರೆಯನ್ನು "
            "ನಮ್ಮ ಶೋಕ ಸಹಾಯ ತಂಡದ ಸಹೋದ್ಯೋಗಿಯೊಬ್ಬರಿಗೆ ವರ್ಗಾಯಿಸಲಾಗುತ್ತಿದೆ, ಅವರು ಮುಂದಿನ ಪ್ರಕ್ರಿಯೆಯಲ್ಲಿ ಸಹಾಯ "
            "ಮಾಡುತ್ತಾರೆ; ಅಲ್ಲಿಯವರೆಗೆ ಜ್ಞಾಪನೆಗಳು ಮತ್ತು ಆಫರ್‌ಗಳನ್ನು ನಿಲ್ಲಿಸಲಾಗಿದೆ."),
        "THIRD_PARTY_PRESSURE": (
            "ನಮಗೆ ಹೇಳಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು. ನಿಮ್ಮ ಸುರಕ್ಷತೆಗಾಗಿ ಈ ಕರೆಯಲ್ಲಿ ಖಾತೆಯಲ್ಲಿ ಯಾವುದೇ ಬದಲಾವಣೆ "
            "ಮಾಡಲಾಗುವುದಿಲ್ಲ. ಖಾಸಗಿಯಾಗಿ ನಿಮಗೆ ಸಹಾಯ ಮಾಡಬಲ್ಲ ಸಹೋದ್ಯೋಗಿಯೊಬ್ಬರಿಗೆ ನಿಮ್ಮ ಕರೆಯನ್ನು "
            "ವರ್ಗಾಯಿಸಲಾಗುತ್ತಿದೆ. ನೀವು ಅಪಾಯದಲ್ಲಿದ್ದರೆ, ದಯವಿಟ್ಟು 112ಕ್ಕೆ ಕರೆ ಮಾಡಿ."),
    },
}
CARE_REPLIES["bgc"] = CARE_REPLIES["hi"]


def care_reply(signal_type: str, language: str | None, english: dict[str, str]) -> str | None:
    """The scripted reply for a signal in the caller's language (English otherwise)."""
    code = languages.normalise(language) or languages.DEFAULT_LANGUAGE
    return (CARE_REPLIES.get(code) or {}).get(signal_type) or english.get(signal_type)


# ---- reply-language instruction -----------------------------------------------------
_STYLE = {
    "en": "Speak natural Indian English.",
    "hi": "Reply in Hindi written in Devanagari. Use the respectful आप form.",
    "hinglish": ("Reply in Hinglish: conversational Hindi mixed with common English words, "
                 "written in Latin letters (for example 'Aapka bill 12,450 rupaye ka hai')."),
    "pa": "Reply in Punjabi written in Gurmukhi. Use the respectful ਤੁਸੀਂ form and 'ਜੀ'.",
    "bgc": ("Reply in Haryanvi, the Hindi dialect of Haryana, written in Devanagari "
            "(words such as थारा, म्हारा, सै, कोनी). Stay warm and respectful; 'राम राम जी' "
            "is a natural greeting. If the customer seems not to follow, switch to plain Hindi."),
    "mr": "Reply in Marathi written in Devanagari. Use the respectful तुम्ही/आपण form.",
    "bn": "Reply in Bengali written in Bengali script. Use the respectful আপনি form.",
    "ta": "Reply in Tamil written in Tamil script. Use the respectful நீங்கள் form.",
    "kn": "Reply in Kannada written in Kannada script. Use the respectful ನೀವು form.",
    "te": "Reply in Telugu written in Telugu script. Use the respectful మీరు form.",
}


def instruction(language: str | None) -> str:
    lang = languages.get(language)
    return (
        "\n--- LANGUAGE & DYNAMIC SWITCHING (HIGHEST PRIORITY) ---\n"
        f"Opening language (ONLY for the initial greeting before the caller speaks): {lang.label}. {_STYLE[lang.code]}\n"
        "- DYNAMIC ADAPTATION (OVERRIDES OPENING LANGUAGE): The moment the caller speaks in ANY other "
        "language (Hindi, Hinglish, English, Punjabi, Haryanvi, Marathi, Bengali, Tamil, Telugu, Kannada, "
        "Gujarati, etc.) OR asks to speak in a specific language (e.g. 'Hindi mein baat karo', 'speak in Tamil', "
        "'English please'), you MUST IMMEDIATELY switch 100% of your response to the caller's chosen language "
        "from that very turn onward and STAY in that language for the rest of the call unless they switch again.\n"
        "- NEVER continue speaking the opening language after the caller has spoken or opted for a different language.\n"
        "- Say amounts as digits with the local word for rupees, and use lakh where natural. "
        "Read card digits, reference numbers and dates digit by digit.\n"
        "- Common banking words customers use in English (EMI, OTP, credit limit, statement, "
        "due date) may stay in English.\n"
        "- Tool calls, codes and parameters stay in English; only what the customer hears or "
        "reads changes language.\n"
        "- If the customer asks to always be spoken to in a language (or switches explicitly), call "
        "`set_preferred_language` AND immediately reply in that new language."
    )
