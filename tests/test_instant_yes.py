"""27 December, first online call: after "हां" she needed 12.5 seconds, because a yes still went to a busy model."""
import asyncio
from datetime import datetime, timedelta

import pytest

from app.agent import Agent
from app.booking import TZ, AppointmentBook
from tests.test_owner_whatsapp import open_days


def call(tmp_path, monkeypatch, lang):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    book = AppointmentBook(str(tmp_path / "y.db"))
    a = Agent(book, caller="client:web-1")
    a.live_call, a.lang, a.models = True, lang, 0

    async def model():
        a.models += 1
        raise RuntimeError("busy")
    a._generate = model
    a.day, a.turn = open_days(book)[0], 1
    a.user_texts.append("Sahil Bhandare"); a.last_user = "Sahil Bhandare"
    r = asyncio.run(a._run_tool("book_appointment", dict(name="Sahil Bhandare", service="Dental check-up", day=a.day.isoformat(), time="10:00", name_in_caller_script="साहिल भंडारे")))
    assert r["status"] == "needs_caller_confirmation"
    a.said.append((1, a.quick)); a.quick = None
    return a


def booked(a): return [(r[0], r[3][11:16]) for r in a.book.all() if r[5] == "booked"]


@pytest.mark.parametrize("lang,yes,done", [("hi-IN", "हां,", "हो गया"), ("mr-IN", "हो", "झालं"), ("en-IN", "Yes, that's right.", "All done")])
def test_yes_books_at_once(tmp_path, monkeypatch, lang, yes, done):
    a = call(tmp_path, monkeypatch, lang)
    out = asyncio.run(a.reply(yes))
    assert done in out and a.models == 0 and booked(a) == [("Sahil Bhandare", "10:00")]


@pytest.mark.parametrize("said", ["हां लेकिन 11 बजे", "नहीं", "हां, नाम गलत है", "हो, नाव चुकीचं आहे", "क्या?", "हाँ 11 बजे कर दो"])
def test_anything_else_books_nothing(tmp_path, monkeypatch, said):
    a = call(tmp_path, monkeypatch, "hi-IN")
    with pytest.raises(RuntimeError):
        asyncio.run(a.reply(said))
    assert not booked(a)


def test_question_they_never_heard_is_not_confirmed(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, "hi-IN")
    a.heard("साहिल")
    with pytest.raises(RuntimeError):
        asyncio.run(a.reply("हां"))
    assert not booked(a)


def test_time_taken_meanwhile(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, "hi-IN")
    a.book.book("Fast Caller", "x", "Filling", a.day, datetime.strptime("10:00", "%H:%M").time(), "en-IN")
    with pytest.raises(RuntimeError):
        asyncio.run(a.reply("हां"))
    assert booked(a) == [("Fast Caller", "10:00")]
