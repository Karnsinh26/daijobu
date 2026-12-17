"""Barge-in: the caller talks over Daijobu. No Gemini or Twilio needed."""
import asyncio, json, os
os.environ.setdefault("GEMINI_API_KEY", "test-key")
from fastapi.testclient import TestClient
from google.genai import types
import app.server as server
from app.agent import Agent
from app.booking import AppointmentBook


def _agent(tmp_path):
    return Agent(AppointmentBook(str(tmp_path / "t.db")))


def test_heard_keeps_only_what_caller_heard(tmp_path):
    a = _agent(tmp_path)
    a.history = [types.Content(role="user", parts=[types.Part(text="Book me tomorrow")]),
                 types.Content(role="model", parts=[types.Part(text="Tomorrow we have 10:00, 11:30 and 17:00. Which one?")])]
    a.heard("Tomorrow we have 10:00")
    said = a.history[-1].parts[-1].text
    assert said.startswith("Tomorrow we have 10:00") and "11:30" not in said and "interrupted" in said


def test_restore_rolls_back_a_dropped_reply(tmp_path):
    a = _agent(tmp_path)
    snap = a.snapshot()
    a.turn += 1
    a.history.append(types.Content(role="user", parts=[types.Part(text="half a sentence")]))
    a.restore(snap)
    assert a.history == [] and a.turn == 0


class SlowAgent:
    """Stands in for the real agent: thinks for a moment, records what it was asked."""
    asked = []
    def __init__(self, *a, **k):
        self.ended, self.acting = False, False
    def snapshot(self): return None
    def restore(self, snap): pass
    def heard(self, u): SlowAgent.asked.append(("heard", u))
    async def reply(self, text):
        SlowAgent.asked.append(("reply", text))
        await asyncio.sleep(0.4)
        return f"OK: {text}"


def test_caller_adds_more_while_agent_thinks(monkeypatch):
    SlowAgent.asked = []
    monkeypatch.setattr(server, "Agent", SlowAgent)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "+100"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "I want tomorrow"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "at 5 PM please"}))
        out = json.loads(ws.receive_text())
    # one answer, covering both parts, not two separate answers
    assert out["token"] == "OK: I want tomorrow at 5 PM please" and out["last"] is True


def test_interrupt_is_recorded(monkeypatch):
    SlowAgent.asked = []
    monkeypatch.setattr(server, "Agent", SlowAgent)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "+100"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello"}))
        json.loads(ws.receive_text())
        ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "Hello! We have"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "sorry, Friday"}))
        json.loads(ws.receive_text())
    assert ("heard", "Hello! We have") in SlowAgent.asked
