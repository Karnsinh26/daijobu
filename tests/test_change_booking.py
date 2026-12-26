"""26 Dec, 11:48: Sanjay called again to change his booking and Daijobu could not find it."""
import asyncio
from datetime import datetime, timedelta

import pytest
from app import owner
from app.booking import TZ, parse_time
from app.names import same_person
from tests.test_never_silent import make


@pytest.mark.parametrize("a,b", [("संजय Desai", "Sanjay Desai"), ("Sanjay", "Sanjay Desai"), ("संजय देसाई जी", "Sanjay Desai"), ("రూపాలి", "Rupali Ganguly"),
                                 ("राहुल शर्मा", "Rahul Sharma"), ("Vishwajit Desai", "Vishwajeet Desai"), ("विश्वजीत", "Vishwajeet Desai"), ("Maria Lopez", "María López"),
                                 ("आयुष राजभर", "Ayush Rajbhar"), ("田中", "田中"), ("Mr. Sanjay Desai", "संजय देसाई"), ("Li Na", "Li Na")])
def test_same_person(a, b): assert same_person(a, b) and same_person(b if len(b.split()) <= len(a.split()) else a, b)


@pytest.mark.parametrize("a,b", [("Rahul Desai", "Sanjay Desai"), ("Sanjay Sharma", "Sanjay Desai"), ("", "Sanjay Desai"), ("Mr", "Sanjay Desai"), ("Amit", "Sanjay Desai"),
                                 ("田中", "鈴木"), ("Ana", "Eva"), ("Karnsinh", "Sanjay Desai")])
def test_different_people(a, b): assert not same_person(a, b)


def days(book, n=2):
    out, d = [], datetime.now(TZ).date() + timedelta(days=1)
    while len(out) < n:
        if len(book.slots_for(d)) == 18: out.append(d)
        d += timedelta(days=1)
    return out


@pytest.fixture
def again(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.caller, a.turn = True, "en-IN", "client:web-second", 1
    a.d = days(a.book)
    a.book.book("Sanjay Desai", "client:web-first", "Dental check-up", a.d[0], parse_time("15:30"), "en-IN")
    a.book.book("Maria Lopez", "client:web-third", "Filling", a.d[0], parse_time("12:00"), "es-ES")
    a.tool = lambda n, said="", **k: (setattr(a, "turn", a.turn + 1), setattr(a, "last_user", said), asyncio.run(a._run_tool(n, k)))[2]
    return a


def test_found_changed_and_owner_told(again):
    a, day, new = again, again.d[0].isoformat(), again.d[1].isoformat()
    events = []
    a.book.on_event = lambda k, d: events.append((k, d))
    assert a.tool("find_my_bookings", name="Sanjay")["need"] == ["day", "time"]                       # a name alone shows nothing
    assert a.tool("find_my_bookings", name="संजय Desai", day=day, time="15:30")["bookings"][0]["time"] == "15:30"
    c = dict(old_day=day, old_time="15:30", new_day=new, new_time="16:00")
    r = a.tool("change_booking", "make it 4 PM", **c)
    assert r["status"] == "needs_caller_confirmation" and "3:30 PM" in a.quick and "4:00 PM" in a.quick and not events
    r = a.tool("change_booking", "Yes, change it.", **c)
    assert r["changed"] and "4:00 PM" in a.quick
    assert [(x[0], x[3][:16]) for x in a.book.all() if x[0] == "Sanjay Desai"] == [("Sanjay Desai", f"{new}T16:00")]
    assert parse_time("15:30") in a.book.slots_for(a.d[0])
    assert events[0][0] == "changed"
    sent = []
    async def to(t): sent.append(t)
    asyncio.run(owner.OwnerDesk(a.book, to, None).news(*events[0]))
    assert "Changed by the customer" in sent[0] and "3:30 PM" in sent[0] and "4:00 PM" in sent[0]


def test_no_yes_no_change(again):
    c = dict(name="Sanjay Desai", old_day=again.d[0].isoformat(), old_time="15:30", new_day=again.d[1].isoformat(), new_time="16:00")
    assert again.tool("change_booking", "4 PM", caller_confirmed=True, **c)["changed"] is False        # never on the first call
    assert again.tool("change_booking", "no wait", **c)["changed"] is False
    c["new_time"] = "12:00"; c["new_day"] = c["old_day"]
    r = again.tool("change_booking", "12 PM", **c)
    assert r["old_booking"] == "unchanged" and "15:30" in str([x[3] for x in again.book.all()])


def test_strangers_learn_nothing(again):
    day = again.d[0].isoformat()
    wrong = again.tool("find_my_bookings", name="Rahul", day=day, time="15:30")
    none = again.tool("find_my_bookings", name="Rahul", day=day, time="17:00")
    assert wrong == none and wrong["bookings"] == []                                                   # same answer whether the time is taken or not
    assert "owner" in again.tool("find_my_bookings", name="Rahul", day=day, time="12:00")["instruction"]
    assert again.tool("cancel_booking", "yes", name="Rahul", day=day, time="15:30", caller_confirmed=True)["cancelled"] is False


def test_booking_your_own_time_again_is_recognised(again):
    day = again.d[0].isoformat()
    r = again.tool("book_appointment", "today 3:30, Sanjay Desai", name="Sanjay Desai", service="Dental check-up", day=day, time="15:30")
    assert r["already_has_this_booking"]
    r = again.tool("book_appointment", "12 PM", name="Sanjay Desai", service="Dental check-up", day=day, time="12:00")
    assert "already_has_this_booking" not in r and "Maria" not in str(r)


def test_cancel_from_a_second_call(again):
    c = dict(name="संजय Desai", day=again.d[0].isoformat(), time="15:30")
    assert again.tool("cancel_booking", "cancel my booking", **c)["status"] == "needs_caller_confirmation"
    assert again.tool("cancel_booking", "yes", caller_confirmed=True, **c)["cancelled"] is True


def test_same_phone_number_needs_no_details(again):
    again.caller = "client:web-first"
    assert [b["name"] for b in again.tool("find_my_bookings")["bookings"]] == ["Sanjay Desai"]


def test_asking_about_someone_gives_no_hint(again):
    for lang, word in (("en-IN", "your own"), ("hi-IN", "अपनी"), ("mr-IN", "स्वतःची")):
        again.lang = lang
        real = again.tool("find_my_bookings", "Does Sanjay have an appointment today?", name="Sanjay Desai", day="today"), again.quick
        fake = again.tool("find_my_bookings", "Does Zoya have an appointment today?", name="Zoya Khan", day="today"), again.quick
        assert real == fake and word in again.quick and "bookings" not in real[0]
