"""The agent can't book without reading back details and getting a yes in a later turn."""
import asyncio, os
os.environ.setdefault("GEMINI_API_KEY", "test")
from app.agent import Agent
from app.booking import AppointmentBook


def test_booking_needs_readback_and_later_yes(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    args = {"name": "Lin Mei", "service": "Dental check-up", "day": "tomorrow", "time": "16:00", "caller_confirmed": True}
    run = lambda: asyncio.run(a._run_tool("book_appointment", dict(args)))
    a.turn = 1
    r = run()
    assert r["status"] == "needs_caller_confirmation" and "04:00 PM" in r["read_back"]   # no skipping the read-back
    r = run()
    assert r["booked"] is False                       # same turn: the caller hasn't answered yet
    a.turn = 2
    r = run()
    assert r["booked"] is True and "04:00 PM" in r["when"]   # exact time, not 4:30


def test_unavailable_time_is_never_swapped(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    r = asyncio.run(a._run_tool("book_appointment", {"name": "X", "service": "Dental check-up", "day": "tomorrow", "time": "23:00"}))
    assert r["booked"] is False and "free_slots_that_day" in r


def test_cancel_needs_confirmation(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    book = {"name": "Anna", "service": "Dental check-up", "day": "tomorrow", "time": "14:00", "caller_confirmed": True}
    a.turn = 1; asyncio.run(a._run_tool("book_appointment", dict(book)))
    a.turn = 2; assert asyncio.run(a._run_tool("book_appointment", dict(book)))["booked"]
    c = {"day": "tomorrow", "time": "14:00", "caller_confirmed": True}
    a.turn = 3
    r = asyncio.run(a._run_tool("cancel_booking", dict(c)))
    assert r["cancelled"] is False and r["status"] == "needs_caller_confirmation"   # must ask first
    a.turn = 4
    assert asyncio.run(a._run_tool("cancel_booking", dict(c)))["cancelled"] is True
