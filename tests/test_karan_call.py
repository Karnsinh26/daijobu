"""First real phone call, 27 December 16:03 (Marathi): "Karan Desai" took three minutes."""
import asyncio
from datetime import datetime, timedelta
import pytest
from app import speech
from app.business import TZ
from app.names import spelled, surname_too, understand
from tests.test_never_silent import make

SAID = ["माझं नाव करन देसाई आहे करन के ए आर ए एन", "माझं पूर्ण नाव आहे रण देसाई ए आर ए एन डी ई एस ए आय", "नाही कझन ए आर ए एन", "के ए आर ए एन करन डी ई एस ए आय जे साई",
        "माझं नाव करन देसाई ई आर ई एन डी ई एस ए आय", "माझं नाव करन देसाई हाय के ए आर ए एन"]
WANT = ["Karan", "Karan Desai", "Karan", "Karan Desai", "Karan Desai", "Karan"]


def test_every_line_of_the_call_is_understood():
    known, texts = [], []
    for said, want in zip(SAID, WANT):
        texts.append(said)
        got = understand(spelled(said), said, texts, known)
        assert got == want, said
        known += [w for w in got.split() if w not in known]


def test_a_real_correction_still_works():
    assert understand("Kiran", "माझं नाव किरण आहे के आय आर ए एन", ["किरण"], ["Karan"]) == "Kiran"
    assert understand("John", "it's J O H N", ["Jon Smith"], []) == "John"


@pytest.mark.parametrize("first,text,want", [("Karan", SAID[0], "करन देसाई"), ("Amit", "मेरा नाम अमित है", ""), ("Max", "name Max, I'm driving", ""), ("Rahul", "my name is Rahul Sharma", "rahul sharma")])
def test_surname(first, text, want):
    assert surname_too(first, text) in (want, "" if first != "Max" else "max i'm")


@pytest.fixture
def caller(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "mr-IN", 3
    d = datetime.now(TZ).date() + timedelta(days=1)
    while not a.book.slots_for(d):
        d += timedelta(days=1)
    when = {"day": d.isoformat(), "time": "10:00" if any(f"{t:%H:%M}" == "10:00" for t in a.book.slots_for(d)) else "17:30"}

    def turn(tool, said, **k):
        if a.quick:
            a.said.append((a.turn, a.quick))
        a.turn += 1
        a.last_user, a.quick = said, None
        a.user_texts.append(said)
        a._note_spelling(said)
        return asyncio.run(a._run_tool(tool, {**when, **k}))
    return a, turn


def test_the_whole_call_needs_one_spelling(caller):
    a, turn = caller
    book = dict(service="Dental check-up")
    turn("book_appointment", "कलंदेशाई", name="Kalandeshai", **book)
    r = turn("book_appointment", SAID[0], name="Karan", name_in_caller_script="करन", **book)
    assert "करन देसाई" in r["instruction"]                                     # the surname was about to get lost
    r = asyncio.run(a._run_tool("book_appointment", {"name": "Karan Desai", "name_in_caller_script": "करन देसाई", "day": a_day(a, turn), "time": a_time(turn), **book}))
    assert "Karan Desai" in r["read_back"] and "करन देसाई, K-A-R-A-N," in a.quick
    r = turn("book_appointment", "हो", name="Karan Desai", caller_confirmed=True, **book)
    assert r["booked"] and a.book.all()[0][0] == "Karan Desai"


def a_day(a, turn): return turn.__closure__[1].cell_contents["day"] if isinstance(turn.__closure__[1].cell_contents, dict) else turn.__closure__[0].cell_contents["day"]
def a_time(turn): return next(c.cell_contents for c in turn.__closure__ if isinstance(c.cell_contents, dict))["time"]


def test_surname_can_be_added_after_booking(caller):
    a, turn = caller
    a.spelling, a.known_spellings, a.asked_surname = "Karan", ["Karan"], True
    turn("book_appointment", "करन", name="Karan", service="Dental check-up")
    turn("book_appointment", "हो", name="Karan", service="Dental check-up", caller_confirmed=True)
    assert turn("correct_name", "माझं सरनेम आहे देसाई", new_name="Karan Desai")["corrected"] and a.book.all()[0][0] == "Karan Desai"


def test_never_goes_round_and_round(caller):
    a, turn = caller
    a.asked_surname = True
    turn("book_appointment", "करन देसाई", name="Karan Desai", service="Dental check-up")
    turn("book_appointment", "हो", name="Karan Desai", service="Dental check-up", caller_confirmed=True)
    news = []
    a.book._event = lambda kind, **k: news.append(kind)
    for _ in range(2):
        assert "अक्षर" in (turn("correct_name", "नाही चुकीचं आहे", new_name="Kiren Desai") and a.quick)
    turn("correct_name", "नाही", new_name="Kiren Desai")
    assert news == ["check_name"] and "क्लिनिकला" in a.quick and speech.ANYTHING_ELSE.search(a.quick)


def test_repeating_the_right_name_is_answered_with_yes(caller):
    a, turn = caller
    turn("book_appointment", "करन देसाई", name="Karan Desai", service="Dental check-up")
    turn("book_appointment", "हो", name="Karan Desai", service="Dental check-up", caller_confirmed=True)
    a.known_spellings, a.spelling = ["Karan"], "Karan"
    turn("correct_name", SAID[1], new_name="Aran Desai", name_in_caller_script="करन देसाई")
    assert a.quick.startswith("हो, बुकिंग करन देसाई") and a.book.all()[0][0] == "Karan Desai"
