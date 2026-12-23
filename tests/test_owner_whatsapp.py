"""The owner's WhatsApp messages: what is understood, what is asked first, and who is allowed in."""
import asyncio
from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from app import owner, server, whatsapp
from app.booking import TZ, AppointmentBook

NOW = datetime.now(TZ)
TODAY = date(2026, 12, 23)     # a Wednesday, for the parser tests


def open_days(book, n=2):
    out, d = [], NOW.date() + timedelta(days=1)
    while len(out) < n:
        if len(book.slots_for(d)) > 15:
            out.append(d)
        d += timedelta(days=1)
    return out


@pytest.fixture
def desk(tmp_path, monkeypatch):
    book = AppointmentBook(str(tmp_path / "o.db"))
    sent, told = [], []

    async def to_owner(t): sent.append(t)
    async def to_customer(b, t): told.append((b["name"], t)); return "message sent"
    async def same(lang, english): return f"[{lang}] {english}"
    async def no_model(*a, **k): raise RuntimeError("no model in tests")
    monkeypatch.setattr(owner, "customer_text", same)
    monkeypatch.setattr(owner, "ask_model", no_model)
    d = owner.OwnerDesk(book, to_owner, to_customer)
    d.sent, d.told, d.days = sent, told, open_days(book)
    d.say = lambda t: (asyncio.run(d.receive(t)), sent[-1])[1]
    book.book("Maria Lopez", "web", "Filling", d.days[0], time(16, 0), "es-ES")
    book.book("Rahul Sharma", "web", "Dental check-up", d.days[0], time(17, 0), "mr-IN")
    return d


def names(d): return [r[0] for r in d.book.all() if r[5] == "booked"]
def at(d, name): return next(r[3][:16] for r in d.book.all() if r[0] == name and r[5] == "booked")


@pytest.mark.parametrize("text,want", [
    ("I'm 20 minutes late", {"do": "late", "minutes": 20}),
    ("late 1 hour", {"do": "late", "minutes": 60}),
    ("running late", {"do": "late", "minutes": 0}),
    ("Cancel 4 PM", {"do": "cancel", "name": "", "day": None, "time": time(16)}),
    ("cancel the 4:30 booking tomorrow", {"do": "cancel", "name": "", "day": date(2026, 12, 24), "time": time(16, 30)}),
    ("cancel maria", {"do": "cancel", "name": "maria", "day": None, "time": None}),
    ("cancel it", {"do": "cancel", "name": "", "day": None, "time": None}),
    ("move maria to 5 pm", {"do": "move", "name": "maria", "day": None, "time": None, "new_day": None, "new_time": time(17)}),
    ("move 4 pm to saturday 11", {"do": "move", "name": "", "day": None, "time": time(16), "new_day": date(2026, 12, 26), "new_time": time(11)}),
    ("block tomorrow", {"do": "block", "day": date(2026, 12, 24), "from": None, "to": None}),
    ("block 26 dec 3 pm to 5 pm", {"do": "block", "day": date(2026, 12, 26), "from": time(15), "to": time(17)}),
    ("open tomorrow", {"do": "open", "day": date(2026, 12, 24)}),
    ("list today", {"do": "list", "day": TODAY}),
    ("help", {"do": "help"}),
])
def test_everyday_messages_need_no_ai(text, want):
    assert owner.parse_simple(text, {"maria", "lopez"}, TODAY) == want


@pytest.mark.parametrize("text", [
    "cancel everyone after 4 PM", "cancel all bookings except 4 pm", "don't cancel 4 pm", "cancel john", "block tomorrow after 4 pm",
    "block today and tomorrow", "move maria to tomorrow", "मी २० मिनिटे उशिरा येईन", "not late today", "cancel from 4 pm", "cancel 4 pm if rahul agrees"])
def test_anything_else_is_not_guessed(text):
    assert owner.parse_simple(text, {"maria", "lopez"}, TODAY) is None


def test_cancel_waits_for_yes_and_does_not_offer_the_same_time(desk):
    q = desk.say(f"cancel {desk.days[0]:%-d %b} 4 PM")
    assert "Maria Lopez" in q and "YES" in q and "Maria Lopez" in names(desk) and not desk.told
    done = desk.say("yes")
    assert "Cancelled Maria" in done and "Maria Lopez" not in names(desk)
    assert desk.told[0][0] == "Maria Lopez" and desk.told[0][1].startswith("[es-ES]")
    assert time(16) not in desk.book.slots_for(desk.days[0])
    assert "4:00 PM" not in desk.told[0][1].split("Free times:")[1].split(";")[0]
    assert "nothing waiting" in desk.say("yes")            # a second yes does nothing


def test_no_and_new_request_drop_the_old_one(desk):
    desk.say("cancel maria")
    assert "changed nothing" in desk.say("no")
    desk.say("cancel maria")
    desk.say("list tomorrow")
    assert "nothing waiting" in desk.say("yes")
    assert "Maria Lopez" in names(desk)


def test_old_question_expires(desk):
    desk.say("cancel maria")
    desk.pending = (NOW - timedelta(minutes=1), desk.pending[1])
    assert "nothing waiting" in desk.say("yes") and "Maria Lopez" in names(desk)


def test_move(desk):
    assert "not free" in desk.say("move maria to 5 pm")       # Rahul has 5 PM
    assert "from" in desk.say("move maria to 6 pm")
    assert "Moved Maria" in desk.say("haan")
    assert at(desk, "Maria Lopez").endswith("18:00")
    desk.say("move it to 11 am")                              # "it" = the booking just moved
    desk.say("yes")
    assert at(desk, "Maria Lopez").endswith("11:00")


def test_time_taken_while_waiting(desk):
    desk.say("move maria to 6 pm")
    desk.book.book("Fast Caller", "web", "Filling", desk.days[0], time(18), "en-IN")
    assert "couldn't move" in desk.say("yes")
    assert at(desk, "Maria Lopez").endswith("16:00") and not desk.told


def test_customer_cancelled_while_waiting(desk):
    desk.say("cancel maria")
    desk.book.cancel("x", "Maria Lopez", desk.days[0], time(16))
    assert "did nothing" in desk.say("yes") and not desk.told


def test_block_day_and_open_again(desk):
    q = desk.say(f"block {desk.days[0]:%-d %b}")
    assert "Maria" in q and "Rahul" in q and "the doctor is not available" in q
    desk.say("yes")
    assert names(desk) == [] and len(desk.told) == 2 and desk.book.slots_for(desk.days[0]) == []
    desk.say(f"open {desk.days[0]:%-d %b}")
    desk.say("ok")
    assert len(desk.book.slots_for(desk.days[0])) > 15


def test_same_time_on_two_days_asks_which(desk):
    desk.book.book("Second Person", "web", "Filling", desk.days[1], time(16), "en-IN")
    assert "Which one" in desk.say("cancel 4 pm") and desk.pending is None


def test_no_model_changes_nothing(desk):
    assert "couldn't understand" in desk.say("cancel everyone after 4 pm")
    assert len(names(desk)) == 2 and desk.pending is None


def test_news_reaches_owner(desk):
    b = dict(name="Aarav", phone="web", service="Filling", start=datetime.combine(desk.days[0], time(12), TZ).isoformat(), lang="mr-IN")
    asyncio.run(desk.news("booked", b))
    assert "New booking" in desk.sent[-1] and "Marathi" in desk.sent[-1] and "Phone" not in desk.sent[-1]
    asyncio.run(desk.news("callback", dict(name="", phone="+919800000000", reason="Price of filling", urgent=False, lang="hi-IN")))
    assert "Price of filling" in desk.sent[-1] and "+919800000000" in desk.sent[-1]


def test_owner_problem_never_breaks_a_booking(tmp_path):
    book = AppointmentBook(str(tmp_path / "b.db"))
    seen = []
    def boom(kind, d): seen.append(kind); raise RuntimeError
    book.on_event = boom
    day = open_days(book)[0]
    book.book("A", "p", "Filling", day, time(12))
    book.cancel("p", "A", day, time(12))
    assert seen == ["booked", "cancelled"]


def test_customer_note_is_honest(monkeypatch):
    async def ok(to, t): return True
    async def bad(to, t): return False
    monkeypatch.delenv("DEMO_CUSTOMER_WHATSAPP", raising=False)
    monkeypatch.setattr(whatsapp, "send", ok)
    assert "no number" in asyncio.run(whatsapp.to_customer({"phone": "client:web-1"}, "x"))
    assert asyncio.run(whatsapp.to_customer({"phone": "+919812345678"}, "x")) == "message sent"
    monkeypatch.setattr(whatsapp, "send", bad)
    assert "NOT sent" in asyncio.run(whatsapp.to_customer({"phone": "+919812345678"}, "x"))


def test_only_the_owner_with_the_right_address(monkeypatch):
    got = []
    async def receive(t): got.append(t)
    monkeypatch.setattr(server.desk, "receive", receive)
    monkeypatch.setenv("WHATSAPP_HOOK_KEY", "k3y")
    monkeypatch.setenv("OWNER_WHATSAPP", "+919812345678")
    with TestClient(server.app) as c:
        msg = {"From": "whatsapp:+919812345678", "Body": "list today", "MessageSid": "S1"}
        assert c.post("/whatsapp/wrong", data=msg).status_code == 404
        r = c.post("/whatsapp/k3y", data={**msg, "From": "whatsapp:+911111111111", "MessageSid": "S0"})
        assert "please call us" in r.text and got == []
        c.post("/whatsapp/k3y", data=msg)
        c.post("/whatsapp/k3y", data=msg)          # Twilio repeats it
        assert [m["text"] for m in server.CHAT if m["who"] == "owner"][-1] == "list today"
    assert got == ["list today"]


def test_bookings_page_needs_the_password(monkeypatch):
    c = TestClient(server.app)
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    assert c.get("/bookings", auth=("owner", "")).status_code == 503
    monkeypatch.setenv("OWNER_PASSWORD", "abcd")
    assert c.get("/bookings").status_code == 401
    assert c.get("/bookings", auth=("owner", "no")).status_code == 401
    assert c.get("/bookings", auth=("owner", "abcd")).status_code == 200
    assert c.post("/owner/late", json={"minutes": 5}).status_code == 404


def test_setup_script(tmp_path, monkeypatch, capsys):
    import scripts.setup_whatsapp as sw
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=abc\nPUBLIC_HOST=x.ngrok-free.dev\n")
    answers = iter(["9812345678", "+91 98123 45678", "", "+919812345679", ""])
    monkeypatch.setattr("builtins.input", lambda q: next(answers))
    monkeypatch.setattr(sw, "copy", lambda t: False)
    sw.main(str(env)); first = env.read_text()
    sw.main(str(env)); second = env.read_text()
    assert "GEMINI_API_KEY=abc" in second and "+919812345679" in second and second.count("OWNER_WHATSAPP=") == 1
    key = lambda s: [l for l in s.splitlines() if l.startswith(("OWNER_PASSWORD", "WHATSAPP_HOOK_KEY"))]
    assert key(first) == key(second)
    assert "https://x.ngrok-free.dev/whatsapp/" in capsys.readouterr().out


def test_busy_owner_moves_a_booking_in_two_messages(desk, monkeypatch):
    """The chat of 23 Dec, 16:22: "I'm busy, switch him to another free slot" / "4:00pm i'm free select this time"."""
    async def model(prompt, schema=None):
        return '{"do": "move", "name": "Maria Lopez"}'
    monkeypatch.setattr(owner, "ask_model", model)
    q = desk.say("I'm busy at 4:00 pm due to a client, can you change his time to another slot which is free")
    assert "Which time" in q and "3:30 PM" in desk.choices and "5:00 PM" not in desk.choices      # Rahul has 5 PM
    assert "Which time" in desk.say("i dont understand")
    q = desk.say("6:00pm i'm free select this time")
    assert "to " in q and "6:00 PM" in q and "keep that time closed" in q and not desk.choices
    assert "4:00 PM is closed now" in desk.say("yes")
    assert at(desk, "Maria Lopez").endswith("18:00") and time(16) not in desk.book.slots_for(desk.days[0])


def test_other_wishes_are_not_taken_as_the_time(desk):
    desk.moving = (NOW + timedelta(minutes=5), desk.book.upcoming_between(NOW, NOW + timedelta(days=20))[0], False)
    assert "Cancel Rahul" in desk.say("cancel 5 pm")
    assert "changed nothing" in desk.say("no") and desk.moving is None


def test_a_plain_move_leaves_the_old_time_open(desk):
    desk.say("move maria to 6 pm")
    desk.say("yes")
    assert time(16) in desk.book.slots_for(desk.days[0])
