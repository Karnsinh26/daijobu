"""Call of 26 December, 12:53 (Marathi)."""
import asyncio
import pytest
from google.genai import types
from app import speech
from tests.test_never_silent import make


@pytest.mark.parametrize("code,text,want", [
    ("mr-IN", "नाही दोन या साडेतीन वाजताचा टायमिंग आहे का", "= 3:30"), ("mr-IN", "साडे तीन वाजता", "= 3:30"),
    ("hi-IN", "साढ़े बारह बजे", "= 12:30"), ("hi-IN", "सवा चार बजे", "= 4:15"), ("hi-IN", "पौने एक बजे", "= 12:45"),
    ("mr-IN", "पावणे पाच वाजता", "= 4:45"), ("mr-IN", "अडीच वाजता", "= 2:30"), ("hi-IN", "डेढ़ बजे", "= 1:30"),
    ("de-DE", "Geht es um halb vier?", "= 3:30"), ("nl-NL", "Kan het om half een?", "= 12:30")])
def test_half_hours(code, text, want):
    assert want in speech.half_times(code, text)


@pytest.mark.parametrize("code,text", [("mr-IN", "दोन वाजता"), ("mr-IN", "सव्वीस डिसेंबर"), ("en-IN", "half past three"), ("en-IN", "half four")])
def test_no_note_when_nothing_to_explain(code, text):
    assert speech.half_times(code, text) == ""


@pytest.mark.parametrize("code,text,ends", [
    ("mr-IN", "धन्यवाद", True), ("mr-IN", "काही नको, धन्यवाद.", True), ("en-IN", "No. Thank you.", True), ("hi-IN", "नहीं, बस। शुक्रिया", True),
    ("en-IN", "No, cancel it", False), ("en-IN", "Thanks, what time do you open?", False), ("mr-IN", "नाही, चार वाजता करा", False), ("mr-IN", "ठीक आहे", False), ("hi-IN", "और कुछ", False),
    ("es-ES", "gracias", False)])
def test_goodbye_only_for_a_plain_thanks(code, text, ends):
    assert bool(speech.goodbye(code, text)) is ends


def test_thanks_ends_the_call_without_gemini(tmp_path):
    def caller(ours):
        a, _ = make(tmp_path, {})
        a.live_call, a.lang = True, "mr-IN"
        a.langs_used.add("mr-IN")
        a.history.append(types.Content(role="model", parts=[types.Part(text=ours)]))

        async def gemini():
            raise RuntimeError("asked gemini")
        a._generate = gemini
        return a
    from datetime import date, time
    a = caller(speech.booked("mr-IN", "सौरभ कदम", "Dental check-up", date(2026, 12, 28), time(14)))
    assert "शुभ" in asyncio.run(a.reply("धन्यवाद")) and a.ended
    a = caller("सगळं बरोबर आहे का?")                      # a thank-you here is not the end
    with pytest.raises(RuntimeError):
        asyncio.run(a.reply("धन्यवाद"))
    assert not a.ended


@pytest.mark.parametrize("said", ["२ वाजताची वेळ खाली नाही", "2 वाजता उपलब्ध नाही", "दो बजे खाली नहीं है", "A las dos no está disponible", "14 Uhr ist leider belegt", "2時は空いていません"])
def test_a_taken_time_is_always_checked(said):
    from app.agent import SAYS_TAKEN
    assert SAYS_TAKEN.search(said)
    assert not SAYS_TAKEN.search("दुपारी 2 वाजता वेळ खाली आहे")


@pytest.mark.parametrize("said,want", [
    ("मी सॅमसंग डेंटल क्लिनिकमधून बोलतेय.", "मी Sunrise Dental Clinic मधून बोलतेय."), ("सनराईज डेंटल क्लिनिक में स्वागत है।", "Sunrise Dental Clinic में स्वागत है।"),
    ("साप्राइज डेन्टल क्लिनिकमध्ये आपले स्वागत", "Sunrise Dental Clinic मध्ये आपले स्वागत"), ("Welcome to Samsung Dental Clinic!", "Welcome to Sunrise Dental Clinic!"), ("Welcome to Sunrise Dental Clinic!", "Welcome to Sunrise Dental Clinic!"),
    ("आमच्या डेंटल क्लिनिकमध्ये या", "आमच्या डेंटल क्लिनिकमध्ये या"), ("our dental clinic is open", "our dental clinic is open")])
def test_the_clinic_keeps_its_name(said, want):
    from app.agent import own_name
    assert own_name(said) == want


def test_taken_times_are_in_the_instructions(tmp_path):
    from datetime import datetime, timedelta
    from app.business import TZ
    a, _ = make(tmp_path, {})
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    t = a.book.slots_for(d)[8]
    a.book.book("Ana", "+2", "Dental check-up", d, t)
    row = next(r for r in a._free_times().split("\n") if d.isoformat() in r)
    assert "TAKEN: " + a._both_clocks(t) in row


@pytest.mark.parametrize("name,texts,said", [
    ("रुपेश", ["I want to talk in Marathi", "तीन वाजता", "दात स्वच्छता"], False), ("Viraj Desai", ["तीन वाजता", "विराज देसाई"], True),
    ("Rahul Sharma", ["2:30 then, a check-up, my name is Rahul Sharma"], True), ("Rahul", ["I need a check-up"], False),
    ("田中", ["田中です"], True), ("María López", ["Soy Maria Lopez."], True), ("Li", ["my name is Lee"], True), ("Kim Min", ["김민입니다"], True)])
def test_a_name_must_come_from_the_caller(name, texts, said):
    from app.names import was_said
    assert was_said(name, texts) is said


def test_invented_name_is_not_read_back(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.turn = True, 3
    a.user_texts[:] = ["सोमवारी तीन वाजता", "दात स्वच्छता"]
    from datetime import datetime, timedelta
    from app.business import TZ
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    r = asyncio.run(a._run_tool("book_appointment", {"name": "Rupesh", "service": "Teeth cleaning", "day": d.isoformat(), "time": "15:00"}))
    assert r["booked"] is False and "did not say" in r["instruction"] and not a.pending


def test_only_real_slots_are_offered(tmp_path):
    from tests.test_broken_line import reply_with
    a, _ = make(tmp_path, {})
    a.live_call, a.lang = True, "mr-IN"
    a.langs_used.add("mr-IN")
    reply_with(a, "दुपारी सव्वा एक वाजता येऊ शकता का?", "दुपारी 1:30 वाजता येऊ शकता का?")
    assert "1:30" in asyncio.run(a.reply("सोमवारी कोणती वेळ आहे सांगा"))
    assert speech.odd_time("en-IN", "Shall we say 1:15?") and not speech.odd_time("mr-IN", "दुपारी 2:30 किंवा साडेतीन वाजता")
