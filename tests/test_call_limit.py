"""A public phone number must not be able to use up the Twilio credit."""
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from app import server
from app.booking import TZ, AppointmentBook


def test_limits_per_number_and_per_day(tmp_path):
    b, now = AppointmentBook(str(tmp_path / "x.db")), datetime.now(TZ)
    assert [b.allow_call("+1555", 5, 2, now) for _ in range(3)] == [True, True, False]
    assert [b.allow_call(f"+{i}", 5, 2, now) for i in range(4)] == [True, True, True, False]
    assert b.allow_call("+1555", 5, 2, now + timedelta(days=1))
    assert "+1555" not in str(b.db.execute("SELECT * FROM calls").fetchall())


def test_twilio_gets_a_polite_no(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "book", AppointmentBook(str(tmp_path / "x.db")))
    monkeypatch.setattr(server, "MAX_CALLS_PER_NUMBER", 1)
    c, call = TestClient(server.app), {"CallSid": "CA1", "From": "+15550001111", "To": "+15550009999", "Direction": "inbound"}
    assert "ConversationRelay" in c.post("/twiml", data=call).text
    no = c.post("/twiml", data=call).text
    assert "limit for today" in no and "ConversationRelay" not in no
    out = {"CallSid": "CA2", "From": "+15550009999", "Direction": "outbound-api"}
    assert "ConversationRelay" in c.post("/twiml", data={**out, "To": "+919999999991"}).text and "ConversationRelay" in c.post("/twiml", data={**out, "To": "+919999999992"}).text
