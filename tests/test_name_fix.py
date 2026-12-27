"""Call of 27 December, 12:33 (Hindi): "Zaydan, not Zedan" was answered with "shall I cancel it?"."""
import asyncio
from datetime import datetime, timedelta
import pytest
from google.genai import types
from app import speech
from app.business import NAME, TZ
from app.names import corrected, spelled
from tests.test_broken_line import reply_with
from tests.test_never_silent import make


@pytest.fixture
def caller(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "hi-IN", 3
    a.langs_used.add("hi-IN")
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    t = a.book.slots_for(d)[7]
    a.book.book("Zedan Khan", a.caller, "Dental check-up", d, t, "hi-IN")
    return a, {"day": d.isoformat(), "time": f"{t:%H:%M}"}


def call(a, tool, said, **args):
    a.turn += 1
    a.last_user, a.quick = said, None
    a.user_texts.append(said)
    return asyncio.run(a._run_tool(tool, args))


def test_name_is_corrected_and_the_owner_is_told(caller):
    a, when = caller
    news = []
    a.book._event = lambda kind, **k: news.append((kind, k["old"], k["name"]))
    r = call(a, "correct_name", "मेरा spelling का नाम z a y d a n है.", new_name="Zaidan", name_in_caller_script="ज़ैदान खान", **when)
    assert r["corrected"] and [x[0] for x in a.book.all()] == ["Zaydan Khan"] and news == [("renamed", "Zedan Khan", "Zaydan Khan")]
    assert "Z-A-Y-D-A-N" in a.quick and "ज़ैदान खान" in a.quick


def test_a_stranger_cannot_rename(caller):
    a, when = caller
    a.caller, a.verified = "+999", set()
    r = call(a, "correct_name", "my name is wrong", new_name="Bob", **when)
    assert not r["corrected"] and "Zedan" not in str(r) and a.book.all()[0][0] == "Zedan Khan"


def test_never_offers_to_cancel_unasked(caller):
    a, when = caller
    assert "correct_name" in call(a, "cancel_booking", "बस मेरा spelling change कर दीजिए.", **when)["instruction"] and not a.quick
    a, when = caller
    assert call(a, "cancel_booking", "मेरी बुकिंग रद्द कर दीजिए", **when)["status"] == "needs_caller_confirmation"


def test_spelling():
    assert spelled("मेरा spelling का नाम z a y d a n है.") == "Zaydan" and spelled("It's J-O-H-N") == "John"
    assert spelled("I am a dentist") == "" and spelled("at 3 p.m.") == ""
    assert corrected("Zedan Khan", "Zaydan") == "Zaydan Khan" and corrected("Rahul Sharma", "Sharmaa") == "Rahul Sharmaa" and corrected("Zedan", "Zaydan Khan") == "Zaydan Khan"


@pytest.mark.parametrize("heard,want", [("Muchas का dental checkup का appointment चाहिए.", "मुझे आज का"), ("Dead बजे.", "डेढ़ बजे"), ("मुझे डेढ़ बजाना है.", "डेढ़ बजे आना है")])
def test_words_heard_wrong(heard, want):
    assert want in speech.fix_heard(heard)


def test_polite_form_for_every_caller():
    assert speech.polite_you("क्या आप 1:30 बजे आना चाहेंगी?") == "क्या आप 1:30 बजे आना चाहेंगे?"
    assert speech.polite_you("आप किस दिन लेना चाहती हैं? मैं मदद कर सकती हूँ।") == "आप किस दिन लेना चाहते हैं? मैं मदद कर सकती हूँ।"
    assert speech.HERSELF.search("मैं कल आऊंगी") and speech.HERSELF.search("मैं आना चाहती हूं") and not speech.HERSELF.search("मैं आना चाहूंगा")


@pytest.mark.parametrize("text,ends", [("नहीं है llenando, ok.", True), ("नहीं तो नहीं आज.", True), ("नहीं धन्यवाद.", True), ("नहीं, चार बजे करो", False),
                                       ("नहीं सुनाई दिया", False), ("नहीं, cancel करो", False), ("नहीं, spelling गलत है", False)])
def test_end_of_the_call_in_hindi(text, ends):
    assert bool(speech.goodbye("hi-IN", text)) is ends


def test_no_new_welcome_and_goodbye_hangs_up(caller):
    a, _ = caller
    reply_with(a, f"नमस्ते! {NAME} में आपका स्वागत है। क्या मैं आपकी कोई और सहायता कर सकती हूँ?", "धन्यवाद जी! आपका दिन शुभ हो। अलविदा।")
    assert asyncio.run(a.reply("अच्छा सुनिए")) == "क्या मैं आपकी कोई और सहायता कर सकती हूँ?" and not a.ended
    asyncio.run(a.reply("फिर ठीक रहेगा"))
    assert a.ended and a.tool_log[-1] == "end_call"


def test_spelled_the_way_the_hindi_engine_writes_it():
    assert spelled("मेरे नाम का spelling ZAYDANKHAN मतलब वेदांत खान.") == "Zaydankhan" and spelled("ZAYDAN.") == "Zaydan"
    assert spelled("ज़ेड ए वाय डी ए एन") == "Zaydan" and spelled("मुझे MRI के बारे में पूछना है") == "" and spelled("नाम है ज़ेदान खान") == ""
    assert corrected("Zedan Khan", "Zaydankhan") == "Zaydan Khan" and corrected("Emma Brown", "Emmabrown") == "Emma Brown"


def test_name_is_fixed_before_the_booking_is_made(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "hi-IN", 3
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    when = {"day": d.isoformat(), "time": "16:30"}
    call(a, "book_appointment", "नाम है ज़ेदान खान.", name="Zedan Khan", service="Dental check-up", name_in_caller_script="ज़ेदान खान", **when)
    a.said.append((a.turn, a.quick))
    a.spelling = "Zaydan Khan"
    r = call(a, "correct_name", "मेरे नाम का spelling ZAYDANKHAN मतलब वेदांत खान.", new_name="Zaydan Khan", name_in_caller_script="वेदांत खान", **when)
    assert r["status"] == "needs_caller_confirmation" and "Zaydan Khan" in a.quick and "वेदांत" not in a.quick and "Z-A-Y-D-A-N" in a.quick
    a.said.append((a.turn, a.quick))
    assert call(a, "book_appointment", "हां,", name="Zedan Khan", service="Dental check-up", caller_confirmed=True, **when)["booked"]
    assert a.book.all()[0][0] == "Zaydan Khan"


def test_a_right_spelling_is_not_overwritten_by_a_guess(caller):
    a, when = caller
    a.spelling = "Zaydan"
    call(a, "correct_name", "z a y d a n", new_name="Zaydan", **when)
    for said, guess in (("मेरा नाम ज़ेदांग खान है.", "Zedang Khan"), ("नहीं, spelling wrong है.", "Zayedan Khan")):
        assert not call(a, "correct_name", said, new_name=guess, **when)["corrected"] and "Z-A-Y-D-A-N" in a.quick
    assert a.book.all()[0][0] == "Zaydan Khan"


def test_only_saying_wrong_asks_for_the_letters(caller):
    a, when = caller
    assert not call(a, "correct_name", "नहीं, spelling wrong है.", new_name="Zayedan Khan", **when)["corrected"] and "अक्षर" in a.quick


def test_more_ways_to_ask_anything_else():
    for q in ("क्या मैं आपकी किसी और प्रकार से सहायता कर सकती हूँ?", "मैं आपकी और क्या मदद कर सकती हूँ?", "क्या मैं और कोई मदद कर सकती हूँ?", "आणखी काही मदत हवी आहे का?"):
        assert speech.ANYTHING_ELSE.search(q)
    assert not speech.ANYTHING_ELSE.search("क्या सब सही है?")


def test_joined_letters_are_split_by_what_was_said(tmp_path):
    from app.names import split_spelling
    said = ["मुझे कल dental checkup चाहिए. नाम है ज़ेदान खान.", "मेरे नाम का spelling ZAYDANKHAN मतलब वेदांत खान."]
    assert split_spelling("Zaydankhan", said) == "Zaydan Khan" and split_spelling("Zaydan", said) == "Zaydan" and split_spelling("Emma", ["I am Emma"]) == "Emma"
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "hi-IN", 3
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    r = call(a, "correct_name", said[1], new_name="Zaydan Khan", day=d.isoformat(), time="16:30")
    assert "book_appointment NOW" in r["instruction"]


def test_spelling_the_first_name_keeps_the_surname(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "mr-IN", 3
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    b = dict(service="Dental check-up", day=d.isoformat(), time="17:30")
    call(a, "book_appointment", "माझं नाव स्वप्नील जोशी आहे", name="Swapnil Joshi", name_in_caller_script="स्वप्नील जोशी", **b)
    a.said.append((a.turn, a.quick))
    a.spelling, a.spelled_turn = "Swapnil", a.turn + 1
    r = call(a, "book_appointment", "माझ्या नावाचं स्पेलिंग S W A P N I L आहे", name="Swapnil", name_in_caller_script="स्वप्नील जोशी", **b)
    assert r["status"] == "needs_caller_confirmation" and "S-W-A-P-N-I-L" in a.quick and "जोशी" in a.quick
    a.said.append((a.turn, a.quick))
    assert call(a, "book_appointment", "हो", name="Swapnil JOSHI", caller_confirmed=True, **b)["booked"] and a.book.all()[0][0] == "Swapnil Joshi"


def test_she_speaks_as_a_woman():
    assert speech.as_a_woman("mr-IN", "मी तुम्हाला कशी मदत करू शकतो?") == "मी तुम्हाला कशी मदत करू शकते?"
    assert speech.as_a_woman("mr-IN", "डॉक्टर उद्या येऊ शकतो.") == "डॉक्टर उद्या येऊ शकतो."
    assert speech.as_a_woman("hi-IN", "मैं मदद कर सकता हूँ, मैं पूछूँगा।") == "मैं मदद कर सकती हूँ, मैं पूछूँगी।"


def test_spelling_is_not_a_yes(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "mr-IN", 3
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    b = dict(name="Swapnil Joshi", service="Dental check-up", day=d.isoformat(), time="17:30")
    call(a, "book_appointment", "माझं नाव स्वप्नील जोशी आहे", **b)
    a.said.append((a.turn, a.quick))
    a.spelling, a.spelled_turn = "Swapnil", a.turn + 1
    assert not call(a, "book_appointment", "माझ्या नावाचं स्पेलिंग S W A P N I L आहे", caller_confirmed=True, **b)["booked"] and not a.book.all()


def test_hindi_full_stop_ends_a_word():
    from app.agent import SAID_YES
    assert SAID_YES.search("हां।") and SAID_YES.search("हो।") and not SAID_YES.search("होली") and speech.polite_you("क्या आप आना चाहेंगी।") == "क्या आप आना चाहेंगे।"
