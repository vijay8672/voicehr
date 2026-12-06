"""Lightweight, deterministic language and intent cues for transcripts.

* :func:`detect_language` labels a user turn as Telugu, Hindi, English, Tenglish or Hinglish,
  from the script plus romanised marker words. Gemini replies in the user's language natively;
  this label drives the UI badge, metrics, and the audit ``language`` field.
* :func:`classify_confirmation` decides whether the user's turn *after* a read-back is an
  affirmative, a refusal or a correction. The confirmation state machine relies on it, so a write
  never executes because the model *thought* the user agreed.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum


class Lang(StrEnum):
    TELUGU = "te"
    HINDI = "hi"
    ENGLISH = "en"
    TENGLISH = "te-en"
    HINGLISH = "hi-en"
    UNKNOWN = "und"


LANG_LABELS = {
    Lang.TELUGU: "Telugu", Lang.HINDI: "Hindi", Lang.ENGLISH: "English",
    Lang.TENGLISH: "Tenglish", Lang.HINGLISH: "Hinglish", Lang.UNKNOWN: "-",
}

_TE_ROMAN = {
    "nenu", "naaku", "naku", "meeru", "miru", "repu", "ellundi", "ninna", "ivala", "eeroju", "roju", "rojulu",
    "selavu", "sel", "kavali", "kaavali", "kaavaali", "cheyyi", "cheyyandi", "chey", "cheyandi", "chesi", "chestha",
    "chesta", "chestanu", "avunu", "aunu", "sare", "sari", "vaddu", "ledu", "undi", "unnayi", "emi", "enti", "ela",
    "entha", "enni", "ivvandi", "ivvu", "pettandi", "pettu", "vachhe", "vache", "ee", "aa", "garu", "andi",
    "kaadu", "kadu", "inka", "ippudu", "tarvata", "lo", "ki", "ni", "nundi", "varaku", "vaaram",
    "shukravaram", "somavaram", "guruvaram", "budhavaram", "mangalavaram", "shanivaram", "aadivaram", "parledu",
    "anarogyam", "jwaram", "jvaram", "baaledu", "cheppu", "cheppandi", "chudu", "chudandi",
}
_HI_ROMAN = {
    "mujhe", "mujhko", "mera", "meri", "mere", "hai", "hain", "haan", "han", "nahi", "nahin", "kal", "parso",
    "parson", "aaj", "chahiye", "chaiye", "karo", "karna", "kar", "kardo", "dijiye", "kijiye", "chutti",
    "chhutti", "chuttee", "kya", "kitni", "kitne", "kaise", "theek", "thik", "bilkul", "sahi", "ki", "ka", "ke",
    "ko", "se", "tak", "wala", "wali", "agle", "agla", "bimar", "bimaar", "bukhar", "batao", "bataiye",
    "mat", "ruko", "rehne", "shukravar", "somvar", "guruvar", "budhvar", "mangalvar", "shanivar", "ravivar",
    "manzoor", "khaarij", "abhi", "baad", "pehle", "ji", "accha", "acha", "chalega", "haanji",
}
_EN = {
    "i", "me", "my", "want", "need", "leave", "please", "apply", "for", "on", "the", "a", "to", "is", "what",
    "how", "many", "check", "in", "out", "yes", "no", "tomorrow", "today", "friday", "monday", "balance",
    "approve", "reject", "reason", "sick", "casual", "half", "day", "days", "go", "ahead", "ok", "okay",
    "next", "this", "and", "can", "you", "of", "do", "it", "not", "wait", "cancel",
}

_TELUGU_SCRIPT = re.compile(r"[ఀ-౿]")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN_WORD = re.compile(r"[a-z]+")


def detect_language(text: str, hint: str | None = None) -> Lang:
    """Classify an utterance. ``hint`` is the BCP-47 code from Gemini's transcription, if any."""
    if not text or not text.strip():
        return _from_hint(hint)
    t = unicodedata.normalize("NFC", text).lower()
    te_script = len(_TELUGU_SCRIPT.findall(t))
    hi_script = len(_DEVANAGARI.findall(t))
    words = _LATIN_WORD.findall(t)
    te_hits = sum(1 for w in words if w in _TE_ROMAN)
    hi_hits = sum(1 for w in words if w in _HI_ROMAN)
    en_hits = sum(1 for w in words if w in _EN)

    te_score = te_hits + (3 if te_script else 0)
    hi_score = hi_hits + (3 if hi_script else 0)
    latin_words = len(words)

    # Script-dominant utterances
    if te_script and te_script >= hi_script:
        return Lang.TENGLISH if en_hits >= 2 else Lang.TELUGU
    if hi_script:
        return Lang.HINGLISH if en_hits >= 2 else Lang.HINDI

    if te_score == 0 and hi_score == 0:
        return Lang.ENGLISH if latin_words else _from_hint(hint)
    # Romanised: decide between te and hi, then whether English is mixed in.
    # Shared particles ("ki", "approve") count for both, so Telugu-only markers break ties.
    if te_score > hi_score or (te_score == hi_score and _from_hint(hint) == Lang.TELUGU):
        base, mixed = Lang.TELUGU, Lang.TENGLISH
    else:
        base, mixed = Lang.HINDI, Lang.HINGLISH
    return mixed if en_hits >= 1 or latin_words >= 2 * max(te_score, hi_score) + 1 else base


# Words that say nothing about the speaker's language: confirmations, HR terms, dates, filler.
_NEUTRAL = {
    "yes", "no", "ok", "okay", "go", "ahead", "confirm", "confirmed", "submit", "cancel", "done", "sure", "fine",
    "correct", "right", "yeah", "yep", "nope", "thanks", "thank", "you", "please", "sorry", "hello", "hi", "bye",
    "leave", "casual", "sick", "earned", "half", "day", "days", "approve", "reject", "check", "in", "out",
    "balance", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "today",
    "tomorrow", "the", "a", "it", "do", "this", "that", "next", "for", "on", "to", "of", "and", "my", "me", "i",
}
_SHORT_TURN_WORDS = 3


def carry_language(detected: Lang, text: str, previous: Lang | None) -> Lang:
    """Keep the conversation's language through short or neutral turns.

    "Go ahead" after a Tenglish read-back is still a Tenglish conversation: switching the label (and the
    reply language) on every "ok" feels erratic. A turn in native script, or a longer sentence with real
    language markers, does switch.
    """
    if previous is None or previous == Lang.UNKNOWN or detected == previous:
        return detected
    t = unicodedata.normalize("NFC", text).lower()
    if _TELUGU_SCRIPT.search(t) or _DEVANAGARI.search(t):
        return detected
    words = _LATIN_WORD.findall(t)
    if len(words) <= _SHORT_TURN_WORDS or all(w in _NEUTRAL for w in words):
        return previous
    return detected


def _from_hint(hint: str | None) -> Lang:
    if not hint:
        return Lang.UNKNOWN
    h = hint.lower()
    if h.startswith("te"):
        return Lang.TELUGU
    if h.startswith("hi"):
        return Lang.HINDI
    if h.startswith("en"):
        return Lang.ENGLISH
    return Lang.UNKNOWN


# ------------------------------------------------------------------ confirmation
class Confirmation(StrEnum):
    AFFIRM = "affirm"
    DENY = "deny"
    CORRECTION = "correction"
    UNCLEAR = "unclear"


# Multi-word phrases that contain a negation word but *mean* yes ("no problem", "parledu").
_AFFIRM_PHRASES = (
    "no problem", "not a problem", "why not", "problem ledu", "problem nahi", "koi baat nahi", "dikkat nahi",
    "parledu", "paravaledu", "paravaaledu", "पर्वाह नहीं", "कोई बात नहीं", "పర్లేదు", "పరవాలేదు",
    "go ahead", "please proceed", "do it", "kar do", "kar dijiye", "kardo", "ho jaye", "chey", "cheyyi",
    "cheyyandi", "cheseyyi", "pettu", "pettandi", "theek hai", "thik hai", "ठीक है", "कर दो", "कर दीजिए",
    "चलेगा", "చేయి", "చేయండి", "చేసేయి", "పెట్టు", "పెట్టండి", "that's right", "thats right", "sounds good",
    "ఫర్వాలేదు", "పర్వాలేదు", "గో అహెడ్", "గో ఎహెడ్", "ముందుకు వెళ్ళండి", "ముందుకు వెళ్లండి",
    "गो अहेड", "आगे बढ़िए", "आगे बढ़ो", "आगे बढ़ें", "जी हाँ", "हो जाए", "कर दीजिये",
)
# Gemini transcribes code-mixed speech in the script of the main language, so an English "yes" said
# by a Telugu speaker arrives as "ఎస్" and a Hindi speaker's "okay" as "ओके". Each list therefore has
# the native words, their romanised forms, and English words as they appear in Telugu and Devanagari.
_AFFIRM_WORDS = {
    # English
    "yes", "yeah", "yep", "yup", "ya", "ok", "okay", "okey", "sure", "confirm", "confirmed", "proceed", "correct",
    "right", "fine", "done", "submit", "approve", "yess", "yea", "continue", "absolutely", "definitely",
    # Hindi, romanised and Devanagari
    "haan", "han", "haa", "ha", "haanji", "hanji", "ji", "bilkul", "sahi", "chalega", "accha", "acha", "zaroor",
    "jaroor", "karo", "kijiye", "badhiye", "chalo",
    "हाँ", "हां", "हा", "हाँजी", "हांजी", "जी", "बिल्कुल", "सही", "ठीक", "चलेगा", "चलो", "ज़रूर", "जरूर", "करो",
    "कीजिए", "कीजिये", "बढ़िए", "बढ़ो",
    # Telugu, romanised and Telugu script
    "avunu", "aunu", "avnu", "avunandi", "sare", "sari", "sarenandi", "sarle", "alage", "alaage", "konasaginchandi",
    "konasaginchu", "konasagandi", "cheseyandi", "cheseyyandi", "cheyyandi", "pampandi", "tappakunda",
    "kachitanga", "kachchitanga", "pampinchu", "pampinchandi",
    "హా", "హాఁ", "అవును", "అవునండి", "ఔను", "సరే", "సరేనండి", "సరేండి", "సర్లే", "సరి", "అలాగే", "అలాగేనండి",
    "కొనసాగించండి", "కొనసాగించు", "కొనసాగండి", "కొనసాగించవచ్చు", "ముందుకెళ్ళండి", "చెయ్యి", "చెయ్యండి",
    "చేసేయండి", "చేసెయ్యండి", "చేసెయ్యి", "చేసెయ్", "పెట్టేయండి", "పెట్టెయ్యండి", "పెట్టేయి", "పంపండి", "పంపు",
    "పంపించండి", "పంపించు", "తప్పకుండా", "ఖచ్చితంగా",
    # English said in Telugu or Hindi speech
    "ఎస్", "యెస్", "యస్", "ఎస్స్", "ఓకే", "ఓకె", "ఒకే", "ఒకె", "ఓకేనండి", "కన్ఫర్మ్", "కన్ఫమ్", "ప్రొసీడ్",
    "ప్రోసీడ్", "సబ్మిట్", "కరెక్ట్", "కరెక్టే", "రైట్", "ష్యూర్", "షూర్", "డన్",
    "यस", "येस", "यस्", "ओके", "ओक", "ओकै", "कन्फर्म", "प्रोसीड", "सबमिट", "करेक्ट", "राइट", "श्योर", "शुअर",
}
_DENY_WORDS = {
    "no", "nope", "nah", "don't", "dont", "cancel", "stop", "wait", "hold", "not", "wrong", "change", "instead",
    "nahi", "nahin", "mat", "ruko", "ruk", "galat", "badlo", "vaddu", "vadhu", "vaddandi", "kaadu", "kadu", "ledu",
    "aagu", "aagandi", "agu", "maarchu", "marchu", "tappu", "aapu", "aapandi",
    "didn't", "didnt", "never", "won't", "wont", "can't", "cant", "isn't", "isnt", "doesn't", "doesnt",
    "shouldn't", "later", "forget", "rehne", "chhodo", "chodo", "baad", "baadme", "tarvata", "taruvata",
    "vadileyandi", "vadilei", "vadiley",
    "తర్వాత", "వదిలేయండి", "వదిలెయ్", "వదిలేయి", "छोड़ो", "छोड़िए", "रहने", "बाद",
    "నో", "వద్దు", "వద్దండి", "వొద్దు", "కాదు", "కాదండి", "లేదు", "లేదండి", "ఆగు", "ఆగండి", "ఆపు", "ఆపండి",
    "తప్పు", "మార్చు", "మార్చండి", "క్యాన్సిల్", "కాన్సిల్", "వెయిట్", "స్టాప్", "రాంగ్", "చేంజ్",
    "नहीं", "नही", "मत", "रुको", "रुकिए", "रुकिये", "गलत", "ग़लत", "रद्द", "बदलो", "नो", "कैंसल", "वेट", "स्टॉप",
}
# Telugu negation is often a suffix on the verb: చేయొద్దు / cheyyoddu ("don't do it"), చేయకండి ("please don't").
_TE_DENY_SUFFIX = re.compile(r"(ద్దు|ద్దండి|కండి|[a-z]ddu|[a-z]ddandi|[a-z]kandi)$")
# "Yes, but ..." is not a plain yes: it usually carries a change.
_HEDGE_WORDS = {"but", "kani", "kaani", "lekin", "magar", "కానీ", "కాని", "लेकिन", "मगर", "पर"}
# A question is not an answer: "should I say yes?", "ok?", "is it paid?". The rules leave these to the
# reply classifier (or to asking again) instead of reading the "yes" inside them.
_QUESTION_WORDS = {
    "what", "why", "how", "when", "which", "should", "shall", "kya", "kyun", "kyon", "kaise", "kab", "enduku",
    "ela", "eppudu", "emiti", "ఏమిటి", "ఎందుకు", "ఎలా", "ఎప్పుడు", "ఏం", "ఏంటి", "क्या", "क्यों", "कैसे", "कब",
}
_CORRECTION_CUES = (
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat)\b",
    r"(somvar|mangalvar|budhvar|guruvar|shukravar|shanivar|somavaram|mangalavaram|budhavaram|guruvaram|"
    r"shukravaram|shanivaram|sukravaram)",
    r"\b(tomorrow|today|repu|ellundi|kal|parso|parson|next|this)\b",
    r"\b(casual|sick|earned|half|first half|second half|cl|sl|el)\b",
    r"\b\d{1,2}(st|nd|rd|th)?\b",
    r"(सोमवार|मंगलवार|बुधवार|गुरुवार|शुक्रवार|शनिवार|कल|परसों|రేపు|ఎల్లుండి|శుక్రవారం|గురువారం|సోమవారం)",
    r"(మంగళవారం|బుధవారం|శనివారం|ఆదివారం|రవివార|తేదీ|క్యాజువల్|సిక్|ఎర్న్డ్|హాఫ్|కాజువల్|कैजुअल|सिक|अर्न्ड|हाफ|तारीख)",
)


def _tokens(t: str) -> list[str]:
    return re.findall(r"[\wऀ-ॿఀ-౿']+", t)


# Whole words only: "chey" (do it) must not match inside "cheyyoddu" (don't do it).
_WORD = r"\wऀ-ॿఀ-౿'"
_AFFIRM_PATTERNS = [(ph, re.compile(rf"(?<![{_WORD}]){re.escape(ph)}(?![{_WORD}])")) for ph in _AFFIRM_PHRASES]


def classify_confirmation(text: str) -> Confirmation:
    """Classify the user's reply to a read-back. Negation wins over affirmation."""
    if not text or not text.strip():
        return Confirmation.UNCLEAR
    t = unicodedata.normalize("NFC", text).lower().strip()
    asks = "?" in t
    t = re.sub(r"[.!?,;:।॥]", " ", t)
    affirm = False
    for phrase, pattern in _AFFIRM_PATTERNS:
        if phrase in t and pattern.search(t):
            affirm = True
            t = pattern.sub(" ", t)
    toks = _tokens(t)
    deny = any(tok in _DENY_WORDS or _TE_DENY_SUFFIX.search(tok) for tok in toks)
    has_change = any(re.search(p, t) for p in _CORRECTION_CUES)
    if deny:
        return Confirmation.CORRECTION if has_change else Confirmation.DENY
    if affirm or any(tok in _AFFIRM_WORDS for tok in toks):
        if any(tok in _HEDGE_WORDS for tok in toks):
            # "Yes, but make it Thursday" changes the request; "yes, but quickly" is not a clear yes.
            return Confirmation.CORRECTION if has_change else Confirmation.UNCLEAR
        if asks or any(tok in _QUESTION_WORDS for tok in toks):
            return Confirmation.UNCLEAR
        return Confirmation.AFFIRM
    return Confirmation.UNCLEAR
