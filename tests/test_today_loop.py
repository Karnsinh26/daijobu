"""Call of 26 December, 13:42 (Hindi): "मुझे आज" was heard as "मुजाज", and she asked for the day nine times."""
import asyncio
from datetime import datetime
import pytest
from app import speech
from app.business import TZ
from tests.test_never_silent import make


@pytest.fixture
def caller(tmp_path, monkeypatch):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.turn = True, "hi-IN", 0
    from datetime import time
    monkeypatch.setattr(a.book, "slots_for", lambda d, now=None: [time(16, 30)])
    monkeypatch.setattr(a.book, "book", lambda *x, **k: {"name": x[0]})

    def book(text, yes=False):
        a.turn += 1
        a.last_user = text
        a.user_texts.append(text)
        a.quick = None
        return asyncio.run(a._run_tool("book_appointment", {"name": "पृथ्वीराज", "service": "Dental check-up", "day": datetime.now(TZ).date().isoformat(),
                                                            "time": "16:30", "caller_confirmed": yes}))
    return a, book


def test_asks_for_the_day_once_then_reads_it_back(caller):
    a, book = caller
    assert "which day" in book("मेरा नाम पृथ्वीराज है")["instruction"]
    r = book("अच्छा.")
    assert r["status"] == "needs_caller_confirmation" and "आज" in a.quick and "4:30" in a.quick
    a.said.append((a.turn, a.quick))
    assert book("हां.", True)["booked"] is True


def test_no_question_when_she_said_today_herself(caller):
    a, book = caller
    a.said.append((0, "आज शाम 4:30 बजे का समय खाली है। आपका नाम?"))
    assert book("मेरा नाम पृथ्वीराज है")["status"] == "needs_caller_confirmation"


def test_dates_are_spoken_like_a_person():
    d = datetime.now(TZ).date()
    hi = speech.say_dates("hi-IN", f"क्या आप {d} को शाम 4:30 बजे आएंगे?")
    assert str(d) not in hi and "आज" in hi and "को को" not in hi and "को शाम" in hi
    assert "28 December at" in speech.say_dates("en-IN", "Monday slot, 2026-12-28 at 3:00 PM") and speech.say_dates("de-DE", "am 2026-12-28 um 15:00") == "am 28/12 um 15:00"


def test_the_clinic_name_is_said_once(tmp_path):
    from tests.test_broken_line import reply_with
    for text in ("नमस्ते! Sunrise Dental Clinic सनराइज डेंटल क्लिनिक में आपका स्वागत है।", "नमस्ते! सनराइज डेंटल क्लिनिक (Sunrise Dental Clinic) में आपका स्वागत है।"):
        a, _ = make(tmp_path, {})
        a.live_call, a.lang = True, "hi-IN"
        a.langs_used.add("hi-IN")
        reply_with(a, text)
        assert asyncio.run(a.reply("नमस्ते जी")) == "नमस्ते! Sunrise Dental Clinic में आपका स्वागत है।"
