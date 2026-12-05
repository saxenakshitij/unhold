"""Fixed replies, written in code, for when a model is unavailable or time is up.

Three language modes. Wording is short and spoken-friendly; numbers are never included
except what the caller needs.
"""
from __future__ import annotations

_P: dict[str, dict[str, str]] = {
    "APOLOGY": {
        "en-IN": "Sorry, I could not do that just now. Could you say that again?",
        "hi-IN": "\u0915\u094d\u0937\u092e\u093e \u0915\u0930\u0947\u0902, \u0905\u092d\u0940 \u092f\u0939 \u0928\u0939\u0940\u0902 \u0939\u094b \u092a\u093e\u092f\u093e\u0964 \u0915\u094d\u092f\u093e \u0906\u092a \u0926\u094b\u092c\u093e\u0930\u093e \u092c\u094b\u0932 \u0938\u0915\u0924\u0947 \u0939\u0948\u0902?",
        "hinglish": "Sorry, abhi yeh nahi ho paya. Kya aap dobara bol sakte hain?",
    },
    "STILL_WORKING": {
        "en-IN": "I am still working on that. Please give me a moment.",
        "hi-IN": "\u092e\u0948\u0902 \u0905\u092d\u0940 \u0907\u0938 \u092a\u0930 \u0915\u093e\u092e \u0915\u0930 \u0930\u0939\u093e \u0939\u0942\u0901\u0964 \u0915\u0943\u092a\u092f\u093e \u0925\u094b\u0921\u093c\u0940 \u0926\u0947\u0930 \u0930\u0941\u0915\u093f\u090f\u0964",
        "hinglish": "Main abhi is par kaam kar raha hoon. Thodi der rukiye.",
    },
    "ASK_VERIFY": {
        "en-IN": "For your security, please tell me your date of birth and the last four digits of your card or your registered mobile number, together.",
        "hi-IN": "\u0906\u092a\u0915\u0940 \u0938\u0941\u0930\u0915\u094d\u0937\u093e \u0915\u0947 \u0932\u093f\u090f, \u0915\u0943\u092a\u092f\u093e \u0905\u092a\u0928\u0940 \u091c\u0928\u094d\u092e \u0924\u093f\u0925\u093f \u0914\u0930 \u0915\u093e\u0930\u094d\u0921 \u092f\u093e \u0930\u091c\u093f\u0938\u094d\u091f\u0930\u094d\u0921 \u092e\u094b\u092c\u093e\u0907\u0932 \u0915\u0947 \u0905\u0902\u0924\u093f\u092e \u091a\u093e\u0930 \u0905\u0902\u0915 \u090f\u0915 \u0938\u093e\u0925 \u092c\u0924\u093e\u0907\u090f\u0964",
        "hinglish": "Aapki security ke liye, kripya apni date of birth aur card ya registered mobile ke last four digits ek saath bataiye.",
    },
    "ASK_VERIFY_LOST_CARD": {
        "en-IN": "I will help with that right away. First, please tell me your date of birth and the last four digits of your registered mobile number, together.",
        "hi-IN": "\u092e\u0948\u0902 \u0924\u0941\u0930\u0902\u0924 \u092e\u0926\u0926 \u0915\u0930\u0942\u0901\u0917\u093e\u0964 \u092a\u0939\u0932\u0947 \u0905\u092a\u0928\u0940 \u091c\u0928\u094d\u092e \u0924\u093f\u0925\u093f \u0914\u0930 \u0930\u091c\u093f\u0938\u094d\u091f\u0930\u094d\u0921 \u092e\u094b\u092c\u093e\u0907\u0932 \u0915\u0947 \u0905\u0902\u0924\u093f\u092e \u091a\u093e\u0930 \u0905\u0902\u0915 \u090f\u0915 \u0938\u093e\u0925 \u092c\u0924\u093e\u0907\u090f\u0964",
        "hinglish": "Main turant madad karta hoon. Pehle apni date of birth aur registered mobile ke last four digits ek saath bataiye.",
    },
    "VERIFY_RETRY": {
        "en-IN": "That did not match. Please try again.",
        "hi-IN": "\u092f\u0939 \u092e\u0947\u0932 \u0928\u0939\u0940\u0902 \u0916\u093e\u092f\u093e\u0964 \u0915\u0943\u092a\u092f\u093e \u092b\u093f\u0930 \u0938\u0947 \u0915\u094b\u0936\u093f\u0936 \u0915\u0930\u0947\u0902\u0964",
        "hinglish": "Yeh match nahi hua. Kripya phir se try kijiye.",
    },
    "VERIFIED": {
        "en-IN": "Thank you, you are verified.",
        "hi-IN": "\u0927\u0928\u094d\u092f\u0935\u093e\u0926, \u0906\u092a\u0915\u0940 \u092a\u0939\u091a\u093e\u0928 \u0939\u094b \u0917\u0908\u0964",
        "hinglish": "Thank you, aapki verification ho gayi.",
    },
    "LOCKED": {
        "en-IN": "I could not verify you, so I am connecting you to a colleague who can help.",
        "hi-IN": "\u092e\u0948\u0902 \u0906\u092a\u0915\u0940 \u092a\u0939\u091a\u093e\u0928 \u0928\u0939\u0940\u0902 \u0915\u0930 \u092a\u093e\u092f\u093e, \u0907\u0938\u0932\u093f\u090f \u0906\u092a\u0915\u094b \u0938\u0939\u0915\u0930\u094d\u092e\u0940 \u0938\u0947 \u091c\u094b\u0921\u093c \u0930\u0939\u093e \u0939\u0942\u0901\u0964",
        "hinglish": "Main aapki verification nahi kar paya, isliye aapko ek colleague se connect kar raha hoon.",
    },
    "HANDOFF": {
        "en-IN": "I am connecting you to a colleague who can help with this.",
        "hi-IN": "\u092e\u0948\u0902 \u0906\u092a\u0915\u094b \u0938\u0939\u0915\u0930\u094d\u092e\u0940 \u0938\u0947 \u091c\u094b\u0921\u093c \u0930\u0939\u093e \u0939\u0942\u0901\u0964",
        "hinglish": "Main aapko ek colleague se connect kar raha hoon.",
    },
    "FAILED": {
        "en-IN": "I was not able to complete that, and nothing was changed.",
        "hi-IN": "\u092e\u0948\u0902 \u092f\u0939 \u092a\u0942\u0930\u093e \u0928\u0939\u0940\u0902 \u0915\u0930 \u092a\u093e\u092f\u093e, \u0914\u0930 \u0915\u0941\u091b \u092d\u0940 \u092c\u0926\u0932\u093e \u0928\u0939\u0940\u0902 \u0917\u092f\u093e\u0964",
        "hinglish": "Main yeh poora nahi kar paya, aur kuch bhi change nahi hua.",
    },
    "ANYTHING_ELSE": {
        "en-IN": "Is there anything else I can help with?",
        "hi-IN": "\u0915\u094d\u092f\u093e \u0915\u0941\u091b \u0914\u0930 \u092e\u0926\u0926 \u0915\u0930 \u0938\u0915\u0924\u093e \u0939\u0942\u0901?",
        "hinglish": "Kya main aur kuch madad kar sakta hoon?",
    },
    "GOODBYE": {
        "en-IN": "Thank you for calling. Goodbye.",
        "hi-IN": "\u0915\u0949\u0932 \u0915\u0930\u0928\u0947 \u0915\u0947 \u0932\u093f\u090f \u0927\u0928\u094d\u092f\u0935\u093e\u0926\u0964 \u0905\u0932\u0935\u093f\u0926\u093e\u0964",
        "hinglish": "Call karne ke liye dhanyavaad. Goodbye.",
    },
    "CLARIFY": {
        "en-IN": "Could you tell me a little more about what you need?",
        "hi-IN": "\u0915\u094d\u092f\u093e \u0906\u092a \u0925\u094b\u0921\u093c\u093e \u0914\u0930 \u092c\u0924\u093e \u0938\u0915\u0924\u0947 \u0939\u0948\u0902 \u0915\u093f \u0906\u092a\u0915\u094b \u0915\u094d\u092f\u093e \u091a\u093e\u0939\u093f\u090f?",
        "hinglish": "Kya aap thoda aur bata sakte hain ki aapko kya chahiye?",
    },
    "CONFIRM_AGAIN": {
        "en-IN": "I did not catch a clear yes or no. Shall I go ahead?",
        "hi-IN": "\u092e\u0948\u0902 \u0938\u093e\u092b\u093c \u0939\u093e\u0901 \u092f\u093e \u0928\u0939\u0940\u0902 \u0928\u0939\u0940\u0902 \u0938\u092e\u091d \u092a\u093e\u092f\u093e\u0964 \u0915\u094d\u092f\u093e \u092e\u0948\u0902 \u0906\u0917\u0947 \u092c\u0922\u093c\u0942\u0901?",
        "hinglish": "Mujhe clear yes ya no nahi mila. Kya main aage badhoon?",
    },
    "CONFIRMATION_LAPSED": {
        "en-IN": "That confirmation has expired, so I have not done it. Please tell me again what you would like.",
        "hi-IN": "\u0935\u0939 \u092a\u0941\u0937\u094d\u091f\u093f \u0938\u092e\u093e\u092a\u094d\u0924 \u0939\u094b \u0917\u0908, \u0907\u0938\u0932\u093f\u090f \u092e\u0948\u0902\u0928\u0947 \u0935\u0939 \u0928\u0939\u0940\u0902 \u0915\u093f\u092f\u093e\u0964 \u0915\u0943\u092a\u092f\u093e \u092b\u093f\u0930 \u092c\u0924\u093e\u0907\u090f\u0964",
        "hinglish": "Woh confirmation expire ho gaya, isliye maine woh nahi kiya. Kripya phir se bataiye.",
    },
    "CANCELLED": {
        "en-IN": "Okay, I have not done that.",
        "hi-IN": "\u0920\u0940\u0915 \u0939\u0948, \u092e\u0948\u0902\u0928\u0947 \u0935\u0939 \u0928\u0939\u0940\u0902 \u0915\u093f\u092f\u093e\u0964",
        "hinglish": "Theek hai, maine woh nahi kiya.",
    },
    "SESSION_ENDED": {
        "en-IN": "This call has ended. Please call again if you need anything.",
        "hi-IN": "\u092f\u0939 \u0915\u0949\u0932 \u0938\u092e\u093e\u092a\u094d\u0924 \u0939\u094b \u091a\u0941\u0915\u0940 \u0939\u0948\u0964 \u091c\u093c\u0930\u0942\u0930\u0924 \u0939\u094b \u0924\u094b \u0915\u0943\u092a\u092f\u093e \u092b\u093f\u0930 \u0915\u0949\u0932 \u0915\u0940\u091c\u093f\u090f\u0964",
        "hinglish": "Yeh call khatam ho chuki hai. Zaroorat ho to phir call kijiye.",
    },
    "UNCERTAIN_HANDOFF": {
        "en-IN": "I cannot be sure whether your last request went through, so I am connecting you to a colleague to check it.",
        "hi-IN": "\u092e\u0941\u091d\u0947 \u092f\u0915\u0940\u0928 \u0928\u0939\u0940\u0902 \u0915\u093f \u0906\u092a\u0915\u093e \u092a\u093f\u091b\u0932\u093e \u0905\u0928\u0941\u0930\u094b\u0927 \u0939\u094b \u0917\u092f\u093e \u092f\u093e \u0928\u0939\u0940\u0902, \u0907\u0938\u0932\u093f\u090f \u0906\u092a\u0915\u094b \u0938\u0939\u0915\u0930\u094d\u092e\u0940 \u0938\u0947 \u091c\u094b\u0921\u093c \u0930\u0939\u093e \u0939\u0942\u0901\u0964",
        "hinglish": "Mujhe yakeen nahi ki aapka pichla request ho gaya ya nahi, isliye aapko colleague se connect kar raha hoon.",
    },
    "STILL_PROCESSING": {
        "en-IN": "Your last request is still being processed. I will not repeat it.",
        "hi-IN": "\u0906\u092a\u0915\u093e \u092a\u093f\u091b\u0932\u093e \u0905\u0928\u0941\u0930\u094b\u0927 \u0905\u092d\u0940 \u092a\u094d\u0930\u094b\u0938\u0947\u0938 \u0939\u094b \u0930\u0939\u093e \u0939\u0948\u0964 \u092e\u0948\u0902 \u0907\u0938\u0947 \u0926\u094b\u092c\u093e\u0930\u093e \u0928\u0939\u0940\u0902 \u0915\u0930\u0942\u0901\u0917\u093e\u0964",
        "hinglish": "Aapka pichla request abhi process ho raha hai. Main ise dobara nahi karunga.",
    },
}


_P["RECOVERED_DONE"] = {
    "en-IN": "Your earlier request did go through. The request number is {ref}.",
    "hi-IN": "\u0906\u092a\u0915\u093e \u092a\u093f\u091b\u0932\u093e \u0905\u0928\u0941\u0930\u094b\u0927 \u0939\u094b \u0917\u092f\u093e \u0939\u0948\u0964 \u0905\u0928\u0941\u0930\u094b\u0927 \u0938\u0902\u0916\u094d\u092f\u093e {ref} \u0939\u0948\u0964",
    "hinglish": "Aapka pichla request ho gaya hai. Request number {ref} hai.",
}
_P["RECOVERED_FAILED"] = {
    "en-IN": "Your earlier request did not go through and nothing was changed. Shall I try again?",
    "hi-IN": "\u0906\u092a\u0915\u093e \u092a\u093f\u091b\u0932\u093e \u0905\u0928\u0941\u0930\u094b\u0927 \u0928\u0939\u0940\u0902 \u0939\u094b \u092a\u093e\u092f\u093e \u0914\u0930 \u0915\u0941\u091b \u092d\u0940 \u092c\u0926\u0932\u093e \u0928\u0939\u0940\u0902 \u0917\u092f\u093e\u0964 \u0915\u094d\u092f\u093e \u092e\u0948\u0902 \u092b\u093f\u0930 \u0915\u094b\u0936\u093f\u0936 \u0915\u0930\u0942\u0901?",
    "hinglish": "Aapka pichla request nahi ho paya aur kuch change nahi hua. Kya main phir try karun?",
}


_P["HOW_CAN_I_HELP"] = {
    "en-IN": "How can I help you today?",
    "hi-IN": "\u092e\u0948\u0902 \u0906\u092a\u0915\u0940 \u0915\u0948\u0938\u0947 \u092e\u0926\u0926 \u0915\u0930 \u0938\u0915\u0924\u093e \u0939\u0942\u0901?",
    "hinglish": "Main aapki kaise madad kar sakta hoon?",
}
_P["DONE_ACTION"] = {
    "en-IN": "Done. {action}. Your request number is {ref}.",
    "hi-IN": "\u0939\u094b \u0917\u092f\u093e\u0964 {action}\u0964 \u0906\u092a\u0915\u0940 \u0905\u0928\u0941\u0930\u094b\u0927 \u0938\u0902\u0916\u094d\u092f\u093e {ref} \u0939\u0948\u0964",
    "hinglish": "Ho gaya. {action}. Aapka request number {ref} hai.",
}
_P["PENDING_ACTION"] = {
    "en-IN": "I have raised this: {action}. Your request number is {ref}. It is waiting for approval and is expected by {date}.",
    "hi-IN": "\u092e\u0948\u0902\u0928\u0947 \u092f\u0939 \u0905\u0928\u0941\u0930\u094b\u0927 \u0926\u0930\u094d\u091c \u0915\u0930 \u0926\u093f\u092f\u093e \u0939\u0948: {action}\u0964 \u0906\u092a\u0915\u0940 \u0905\u0928\u0941\u0930\u094b\u0927 \u0938\u0902\u0916\u094d\u092f\u093e {ref} \u0939\u0948\u0964 \u092f\u0939 \u092e\u0902\u091c\u093c\u0942\u0930\u0940 \u0915\u0947 \u0932\u093f\u090f \u0939\u0948 \u0914\u0930 {date} \u0924\u0915 \u092a\u0942\u0930\u093e \u0939\u094b\u0928\u0947 \u0915\u0940 \u0909\u092e\u094d\u092e\u0940\u0926 \u0939\u0948\u0964",
    "hinglish": "Maine yeh request raise kar diya hai: {action}. Aapka request number {ref} hai. Yeh approval ke liye hai aur {date} tak hone ki ummeed hai.",
}
_P["PENDING_ACTION_NODATE"] = {
    "en-IN": "I have raised this: {action}. Your request number is {ref}. It is waiting for approval.",
    "hi-IN": "\u092e\u0948\u0902\u0928\u0947 \u092f\u0939 \u0905\u0928\u0941\u0930\u094b\u0927 \u0926\u0930\u094d\u091c \u0915\u0930 \u0926\u093f\u092f\u093e \u0939\u0948: {action}\u0964 \u0906\u092a\u0915\u0940 \u0905\u0928\u0941\u0930\u094b\u0927 \u0938\u0902\u0916\u094d\u092f\u093e {ref} \u0939\u0948\u0964 \u092f\u0939 \u092e\u0902\u091c\u093c\u0942\u0930\u0940 \u0915\u0947 \u0932\u093f\u090f \u0939\u0948\u0964",
    "hinglish": "Maine yeh request raise kar diya hai: {action}. Aapka request number {ref} hai. Yeh approval ke liye hai.",
}
_P["REFUSED"] = {
    "en-IN": "I could not do that. {reason}",
    "hi-IN": "\u092e\u0948\u0902 \u092f\u0939 \u0928\u0939\u0940\u0902 \u0915\u0930 \u092a\u093e\u092f\u093e\u0964 {reason}",
    "hinglish": "Main yeh nahi kar paya. {reason}",
}
_P["DONE_REF"] = {
    "en-IN": "Done. Your request number is {ref}.",
    "hi-IN": "\u0939\u094b \u0917\u092f\u093e\u0964 \u0906\u092a\u0915\u0940 \u0905\u0928\u0941\u0930\u094b\u0927 \u0938\u0902\u0916\u094d\u092f\u093e {ref} \u0939\u0948\u0964",
    "hinglish": "Ho gaya. Aapka request number {ref} hai.",
}


def say(key: str, mode: str = "en-IN", **fmt: str) -> str:
    table = _P[key]
    text = table.get(mode) or table["en-IN"]
    return text.format(**fmt) if fmt else text
