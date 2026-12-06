import pytest

from app.agent.language import Confirmation, Lang, carry_language, classify_confirmation, detect_language


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        ("I need leave tomorrow", Lang.ENGLISH),
        ("नमस्ते मुझे कल छुट्टी चाहिए", Lang.HINDI),
        ("నాకు రేపు సెలవు కావాలి", Lang.TELUGU),
        ("naaku repu leave kavali", Lang.TENGLISH),
        ("nenu repu selavu kavali", Lang.TELUGU),
        ("mujhe kal ki leave chahiye please", Lang.HINGLISH),
        ("mujhe kal chutti chahiye", Lang.HINDI),
        ("Priya ki leave approve karo", Lang.HINGLISH),
        ("Ravi leave reject cheyyi reason shutdown week", Lang.TENGLISH),
    ],
)
def test_detect_language(text: str, lang: Lang) -> None:
    assert detect_language(text) == lang


def test_detect_language_uses_hint_for_empty() -> None:
    assert detect_language("", "te-IN") == Lang.TELUGU
    assert detect_language("", None) == Lang.UNKNOWN


@pytest.mark.parametrize(
    "text",
    ["yes", "Yes please go ahead", "haan", "haan ji kar do", "theek hai", "avunu", "sare cheyyi", "ok",
     "అవును", "సరే", "हाँ", "ठीक है", "no problem", "problem ledu", "parledu, cheyyandi", "bilkul", "confirm"],
)
def test_affirmatives(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.AFFIRM


@pytest.mark.parametrize("text", ["no", "nahi", "vaddu", "cancel it", "wait", "వద్దు", "नहीं", "ruko", "no no"])
def test_denials(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.DENY


@pytest.mark.parametrize(
    "text",
    ["no, Thursday not Friday", "kaadu, guruvaram", "nahi, parso", "no make it sick leave", "No, the 15th"],
)
def test_corrections(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.CORRECTION


@pytest.mark.parametrize("text", ["", "hmm", "what?", "how many leaves do I have"])
def test_unclear(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.UNCLEAR


# What Gemini actually transcribes in code-mixed Telugu and Hindi speech (seen in live sessions and in
# Gemini's own transcription of spoken Telugu): English words arrive in the native script.
@pytest.mark.parametrize(
    "text",
    ["ఎస్", "ఎస్.", "కొనసాగించండి.", "అవునండి, కొనసాగించండి.", "ఎస్ సబ్మిట్ చేయండి.", "సరే.", "సరేనండి",
     "ఓకే చేసేయండి", "అలాగే", "తప్పకుండా", "గో అహెడ్", "కన్ఫర్మ్", "ఫర్వాలేదు, పెట్టేయండి",
     "यस", "ओके", "हाँ जी, आगे बढ़िए।", "जी हाँ", "ठीक है, सबमिट कीजिए", "जरूर",
     "konasaginchandi", "avunandi", "zaroor", "continue"],
)
def test_affirmatives_in_native_script(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.AFFIRM


@pytest.mark.parametrize(
    "text",
    # Negation as a Telugu verb suffix, and English "no / cancel / wait" written in Telugu or Devanagari.
    ["cheyyoddu", "వద్దండి", "చేయొద్దు", "చెయ్యొద్దు", "పెట్టకండి", "ఆపండి", "నో నో", "క్యాన్సిల్ చేయండి",
     "వెయిట్", "नो", "कैंसल करो", "मत करो", "रुकिये"],
)
def test_denials_in_native_script(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.DENY


@pytest.mark.parametrize(
    "text",
    ["వద్దు అండి, శుక్రవారం కాదు గురువారం.", "yes but make it Thursday", "ఎస్ కానీ సిక్ లీవ్ పెట్టండి",
     "हाँ लेकिन शुक्रवार"],
)
def test_corrections_in_native_script(text: str) -> None:
    assert classify_confirmation(text) == Confirmation.CORRECTION


@pytest.mark.parametrize("text", ["yes but quickly", "ఏమిటి?", "సరేనా?", "क्या?", "ok?, wait"])
def test_not_a_clear_yes(text: str) -> None:
    assert classify_confirmation(text) != Confirmation.AFFIRM



@pytest.mark.parametrize(
    ("text", "previous", "expected"),
    [
        ("Go ahead.", Lang.TENGLISH, Lang.TENGLISH),
        ("ok", Lang.HINGLISH, Lang.HINGLISH),
        ("Yes, confirm the casual leave for Monday", Lang.TENGLISH, Lang.TENGLISH),
        ("haan", Lang.ENGLISH, Lang.ENGLISH),
        ("Please tell me how many sick leaves I have left this year", Lang.TENGLISH, Lang.ENGLISH),
        ("Mujhe kal se do din ki chutti chahiye", Lang.TENGLISH, Lang.HINGLISH),
        ("అవును", Lang.ENGLISH, Lang.TELUGU),
        ("Go ahead.", None, Lang.ENGLISH),
    ],
)
def test_short_turns_keep_the_conversation_language(text: str, previous: Lang | None, expected: Lang) -> None:
    assert carry_language(detect_language(text), text, previous) == expected
