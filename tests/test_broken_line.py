"""Call of 26 December, 13:04: "Marathi" was heard as Marty, my IT and Telugu; then the hearing engine broke and the call died."""
import asyncio, json, re
import pytest
from google.genai import types
from fastapi.testclient import TestClient
from app import server
from tests.test_never_silent import make


def reply_with(a, *texts):
    out = list(texts)
    async def gemini():
        t = out.pop(0)
        parts = [t] if not isinstance(t, str) else [types.Part(text=t)]
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=parts))])
    a._generate = gemini


@pytest.mark.parametrize("heard", ["I want to speak to Marty.", "I want to speak to my IT.", "ఆ గాండ్ టు స్పీక్ ఇన్ మహారతి", "I want to speak in minority.", "I want to speak in मराठी."])
def test_every_way_marathi_was_misheard(tmp_path, heard):
    a, _ = make(tmp_path, {})
    a.live_call = True
    reply_with(a, "नक्कीच, मी मराठीत बोलते.")
    asyncio.run(a.reply(heard))
    assert a.lang == "mr-IN"


@pytest.mark.parametrize("said", ["I want to speak to the doctor.", "I want to speak to my dentist.", "I want to talk to Dr Mehta.", "I want to speak to someone."])
def test_asking_for_a_person_is_not_a_language(tmp_path, said):
    a, _ = make(tmp_path, {})
    a.live_call, a.turn, a.last_user = True, 1, said
    assert "language" not in asyncio.run(a._hear(said)) and a.lang == "en-IN"


def test_never_promises_the_owner_when_nothing_was_sent(tmp_path):
    lie = "I'll ask the owner about this and get back to you. Nice to meet you, have a good day. Bye!"
    call = types.Part(function_call=types.FunctionCall(name="request_owner_callback", args={"reason": "x"}))
    a, _ = make(tmp_path, {})
    a.live_call = True
    reply_with(a, call, lie, lie)
    assert "didn't catch" in asyncio.run(a.reply("Blue window seven.")) and not a.ended
    a, _ = make(tmp_path / "..", {})
    a.live_call = True
    reply_with(a, call, "I'll ask the owner and get back to you. Anything else?")          # a real question: really sent
    assert "ask the owner" in asyncio.run(a.reply("What is the price of braces?"))


def test_the_same_call_comes_back(monkeypatch):
    class Same:
        made = 0
        def __init__(self, *a, on_language=None, **k):
            Same.made += 1
            self.lang, self.ended, self.tool_log, self.acting, self.live_call, self.on_language = "mr-IN", False, [], False, False, on_language
        def snapshot(self): return None
        def restore(self, s): pass
        async def reply(self, t): return "ठीक आहे."
    monkeypatch.setattr(server, "Agent", Same)
    monkeypatch.setattr(server, "SAVED", {})
    c, view = TestClient(server.app), "a" * 32
    first = c.post("/twiml", data={"view": view}).text
    path = re.search(r'action="https://[^/]+([^"]+)"', first)[1].replace("&amp;", "&")
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CA1", "customParameters": {"view": view}}))
        ws.send_text(json.dumps({"type": "error", "description": "Deepgram connection attempt timed out after 2s"}))
    again = c.post(path, data={"CallSid": "CA1", "SessionStatus": "failed", "ErrorCode": "64114"}).text
    assert 'ttsLanguage="mr-IN"' in again and "लाईन" in again and 'name="resume"' in again and "tries=1" in again
    import xml.etree.ElementTree as ET
    ET.fromstring(first), ET.fromstring(again)
    with c.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "callSid": "CA1", "customParameters": {"view": view, "resume": "1"}}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "हो"}))
        assert json.loads(ws.receive_text())["token"] == "ठीक आहे."
    assert Same.made == 1                                           # she remembers: no new agent
    assert "Hangup" in c.post(path.replace("tries=0", "tries=2"), data={"CallSid": "CA1", "SessionStatus": "failed", "ErrorCode": "64114"}).text
    for over in ({"SessionStatus": "ended"}, {"SessionStatus": "completed"}):       # a normal goodbye is never called back
        assert "ConversationRelay" not in c.post(path, data={"CallSid": "CA1", **over}).text
