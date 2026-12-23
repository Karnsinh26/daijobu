"""The /owner chat page, and that one visitor never sees another visitor's call."""
import json, re
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import owner, server
from app.booking import TZ, AppointmentBook


@pytest.fixture
def page(tmp_path, monkeypatch):
    book = AppointmentBook(str(tmp_path / "p.db"))
    async def same(lang, english): return english
    monkeypatch.setattr(owner, "customer_text", same)
    monkeypatch.setattr(server, "book", book)
    monkeypatch.setattr(server, "desk", owner.OwnerDesk(book, server._to_owner, server._to_customer))
    monkeypatch.setattr(server, "CHAT", [])
    monkeypatch.setenv("OWNER_PASSWORD", "abcd1234")
    monkeypatch.delenv("WHATSAPP_HOOK_KEY", raising=False)
    book.on_event = server.tell_owner
    return book


def free_day(book):
    d = datetime.now(TZ).date() + timedelta(days=1)
    while len(book.slots_for(d)) < 18:
        d += timedelta(days=1)
    return d


def until(ws, ok):
    for _ in range(12):
        s = json.loads(ws.receive_text())
        if ok(s) and not s["busy"]:
            return s
    raise AssertionError(s)


def test_password_then_chat_cancels_after_yes(page):
    d = free_day(page)
    page.on_event = None
    page.book("Maria Lopez", "client:web", "Filling", d, time(16), "es-ES")
    with TestClient(server.app) as c:
        assert c.get("/owner").status_code == 401
        html = c.get("/owner", auth=("owner", "abcd1234")).text
        ticket = re.search(r'TICKET = "([^"]+)"', html)[1]
        with c.websocket_connect("/owner/live") as ws:
            ws.send_text(json.dumps({"ticket": ticket}))
            s = until(ws, lambda s: True)
            assert s["booked"] == 1 and s["days"][0]["rows"][0]["name"] == "Maria Lopez"
            ws.send_text(json.dumps({"text": "cancel maria"}))
            s = until(ws, lambda s: s["pending"])
            assert s["booked"] == 1 and "Reply YES" in s["chat"][-1]["text"]
            ws.send_text(json.dumps({"text": "yes"}))
            s = until(ws, lambda s: s["booked"] == 0)
            assert "Cancelled Maria" in s["chat"][-1]["text"] and "not sent" in s["chat"][-1]["text"]
            assert any(r["shut"] for r in s["days"][0]["rows"])


def test_live_connection_needs_a_ticket(page):
    c = TestClient(server.app)
    for first in ({"ticket": "guess"}, {}):
        with c.websocket_connect("/owner/live") as ws:
            ws.send_text(json.dumps(first))
            with pytest.raises(WebSocketDisconnect) as e:
                ws.receive_text()
            assert e.value.code == 4401


def test_visitor_only_sees_own_call(monkeypatch):
    class Fake:
        def __init__(self, *a, **k): self.lang, self.ended, self.tool_log, self.acting = "en-IN", False, [], False
        def snapshot(self): return None
        async def reply(self, t): return "secret reply"
    monkeypatch.setattr(server, "Agent", Fake)
    mine, other = "a" * 32, "b" * 32
    with TestClient(server.app) as c:
        xml = c.post("/twiml", data={"view": mine}).text
        assert f'<Parameter name="view" value="{mine}"/>' in xml
        assert "<Parameter" not in c.post("/twiml", data={"view": '"/><Say>'}).text
        assert "<Parameter" not in c.post("/twiml").text
        with c.websocket_connect("/events") as a, c.websocket_connect("/events") as b, c.websocket_connect("/ws") as call:
            a.send_text(json.dumps({"view": mine})); b.send_text(json.dumps({"view": other}))
            import time as t
            t.sleep(.2)
            call.send_text(json.dumps({"type": "setup", "from": "client:x", "customParameters": {"view": mine}}))
            call.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello", "lang": "en"}))
            assert json.loads(call.receive_text())["token"] == "secret reply"
            assert [json.loads(a.receive_text())["type"] for _ in range(3)] == ["start", "caller", "agent"]
            assert all(q.empty() for q in server.WATCHERS[other])


def test_password_script(tmp_path, monkeypatch):
    import scripts.set_owner_password as sp
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=abc\nOWNER_PASSWORD=old\n")
    answers = iter(["short", "sunrise2026"])
    monkeypatch.setattr("builtins.input", lambda q: next(answers))
    sp.main(str(env))
    assert env.read_text() == "GEMINI_API_KEY=abc\nOWNER_PASSWORD=sunrise2026\n"
