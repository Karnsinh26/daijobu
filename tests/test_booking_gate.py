"""The agent can't book without reading back details and getting a yes in a later turn."""
import asyncio, os
os.environ.setdefault("GEMINI_API_KEY", "test")
from app.agent import Agent
from app.booking import AppointmentBook
from datetime import datetime, timedelta
import holidays as _h
from app.business import TZ, COUNTRY

# First open day from tomorrow on (tests must not fail just because tomorrow is a Sunday or a holiday).
_d = datetime.now(TZ).date() + timedelta(days=1)
while _d.weekday() == 6 or _d in _h.country_holidays(COUNTRY):
    _d += timedelta(days=1)
DAY = _d.isoformat()


def test_booking_needs_readback_and_later_yes(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    args = {"name": "Lin Mei", "service": "Dental check-up", "day": DAY, "time": "16:00", "caller_confirmed": True}
    run = lambda: asyncio.run(a._run_tool("book_appointment", dict(args)))
    a.turn = 1
    r = run()
    assert r["status"] == "needs_caller_confirmation" and "4:00 PM" in r["read_back"]   # no skipping the read-back
    r = run()
    assert r["booked"] is False                       # same turn: the caller hasn't answered yet
    a.turn = 2
    r = run()
    assert r["booked"] is True and "4:00 PM" in r["when"]   # exact time, not 4:30


def test_unavailable_time_is_never_swapped(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    r = asyncio.run(a._run_tool("book_appointment", {"name": "X", "service": "Dental check-up", "day": DAY, "time": "23:00"}))
    assert r["booked"] is False and "free_slots_that_day" in r


def test_cancel_needs_confirmation(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    book = {"name": "Anna", "service": "Dental check-up", "day": DAY, "time": "14:00", "caller_confirmed": True}
    a.turn = 1; asyncio.run(a._run_tool("book_appointment", dict(book)))
    a.turn = 2; assert asyncio.run(a._run_tool("book_appointment", dict(book)))["booked"]
    c = {"day": DAY, "time": "14:00", "caller_confirmed": True}
    a.turn = 3
    r = asyncio.run(a._run_tool("cancel_booking", dict(c)))
    assert r["cancelled"] is False and r["status"] == "needs_caller_confirmation"   # must ask first
    a.turn = 4
    assert asyncio.run(a._run_tool("cancel_booking", dict(c)))["cancelled"] is True


def test_spoken_readback_in_earlier_turn_counts(tmp_path):
    """Agent asked '¿…a las 11:30?' in words (no tool call); the caller's later yes books it."""
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.said = [(1, "Hola María, ¿te gustaría reservar una revisión dental para mañana a las 11:30?")]
    a.turn = 3
    r = asyncio.run(a._run_tool("book_appointment", {"name": "María López", "service": "Dental check-up",
                                                      "day": DAY, "time": "11:30", "caller_confirmed": True}))
    assert r["booked"] is True


def test_no_readback_of_that_time_still_blocks(tmp_path):
    """A different time was mentioned earlier, so the caller never heard 11:30 read back: no booking."""
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.said = [(1, "Tomorrow at 11:00 is free.")]
    a.turn = 3
    r = asyncio.run(a._run_tool("book_appointment", {"name": "María López", "service": "Dental check-up",
                                                      "day": DAY, "time": "11:30", "caller_confirmed": True}))
    assert r["booked"] is False and r["status"] == "needs_caller_confirmation"


def test_caller_restates_details_and_says_yes(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.turn, a.last_user = 5, "Great. So it's María López, tomorrow at 11:30. Yes, please confirm."
    r = asyncio.run(a._run_tool("book_appointment", {"name": "Maria Lopez", "service": "Dental check-up",
                                                      "day": DAY, "time": "11:30", "caller_confirmed": True}))
    assert r["booked"] is True


def test_plain_yes_without_details_still_needs_readback(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.turn, a.last_user = 2, "Yes, please book it."
    r = asyncio.run(a._run_tool("book_appointment", {"name": "Maria Lopez", "service": "Dental check-up",
                                                      "day": DAY, "time": "11:30", "caller_confirmed": True}))
    assert r["booked"] is False
