"""A live caller is never left in silence when Gemini is busy or out of free quota."""
import re, asyncio, json, os
os.environ.setdefault("GEMINI_API_KEY", "test")
from types import SimpleNamespace as NS
from fastapi.testclient import TestClient
from app import agent as ag, server
from app.booking import AppointmentBook


def make(tmp_path, answers):
    a = ag.Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.live_call, tried = True, []
    async def gen(model, contents, config):
        tried.append(model)
        if isinstance(answers[model], Exception):
            raise answers[model]
        return answers[model]
    a.client = NS(aio=NS(models=NS(generate_content=gen)))
    return a, tried


def test_used_up_model_is_skipped_at_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ag, "EXHAUSTED", {})
    m1, m2 = ag.models_now()[:2]
    a, tried = make(tmp_path, {m1: Exception("429 limit: 500 requests per day"), m2: "ok"})
    assert asyncio.run(a._generate()) == "ok" and asyncio.run(a._generate()) == "ok"
    assert tried == [m1, m2, m2]
    ag.EXHAUSTED[m1] = "yesterday"          # new quota day: the main model is used again
    assert ag.models_now()[0] == m1


def test_polish_is_a_service_and_a_language(tmp_path):
    a, _ = make(tmp_path, {})
    for text, want in [("I want teeth polish", False), ("Can we speak Polish?", True), ("I don't speak Polish", False)]:
        a.last_user = text
        assert a._asked_for("pl-PL") is want


class Broken:
    ended, acting, lang = False, False, "hi-IN"
    def __init__(self, *a, **k): pass
    def snapshot(self): return None
    async def reply(self, t):
        await asyncio.sleep(0.2)
        raise RuntimeError("all models busy")


def test_caller_hears_something_when_everything_fails(monkeypatch):
    monkeypatch.setattr(server, "Agent", Broken)
    monkeypatch.setattr(server, "WAIT_AFTER", 0.05)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "+1"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello"}))
        assert json.loads(ws.receive_text())["token"] == server.speech.for_voice(server.ONE_MOMENT["hi"])
        assert json.loads(ws.receive_text())["token"] == server.speech.for_voice(server.TROUBLE["hi"])


class Quick(Broken):
    async def reply(self, t): return "Which day?"


def test_daijobu_asks_again_when_nothing_is_heard(monkeypatch):
    monkeypatch.setattr(server, "Agent", Quick)
    monkeypatch.setattr(server, "QUIET_AFTER", -0.7)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "+1"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "hello"}))
        assert json.loads(ws.receive_text())["token"] == "Which day?"
        assert json.loads(ws.receive_text())["token"] == server.speech.for_voice(server.STILL_THERE["hi"])


def test_free_times_list_only_free_slots(tmp_path):
    from tests.test_booking_gate import DAY
    from app.booking import parse_day, parse_time
    a, _ = make(tmp_path, {})
    a.book.book("X", "+1", "Dental check-up", parse_day(DAY), parse_time("14:00"), "en-IN")
    row = next(r for r in re.sub(r'\. TAKEN:.*', '', a._free_times()).splitlines() if DAY in r)
    assert "13:30 (1:30 PM), 14:30" in row and "14:00" not in row


def test_slow_model_is_overtaken_and_404_moves_on(tmp_path, monkeypatch):
    import asyncio, time
    from app import agent as ag
    monkeypatch.setattr(ag, "HEDGE_AFTER", 0.05)
    monkeypatch.setattr(ag, "models_now", lambda: ["gone", "slow", "fast"])
    a, _ = make(tmp_path, {})
    a.live_call = True

    async def gen(model, **_):
        if model == "gone": raise RuntimeError("404 NOT_FOUND")
        await asyncio.sleep(5 if model == "slow" else 0.01)
        return model
    a.client = type("C", (), {"aio": type("A", (), {"models": type("M", (), {"generate_content": staticmethod(gen)})})})
    t = time.monotonic()
    assert asyncio.run(a._generate()) == "fast"
    assert time.monotonic() - t < 1


def test_short_garble_does_not_switch_to_english(tmp_path):
    import asyncio
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, a.last_user = True, "hi-IN", ""
    assert "garbled" in asyncio.run(a._hear("Ah, usted dice."))
    assert a.lang == "hi-IN"
    asyncio.run(a._hear("What time is free"))
    assert a.lang.startswith("en")


def test_a_missing_model_is_skipped_for_a_while(monkeypatch):
    from app import agent as ag
    monkeypatch.setattr(ag, "MISSING", {})
    monkeypatch.setattr(ag, "EXHAUSTED", {})
    gone = ag.models_now()[-1]
    ag.Agent._model_trouble(gone, RuntimeError("404 NOT_FOUND"))
    assert gone not in ag.models_now() and ag.models_now()


def test_never_talks_over_the_caller(monkeypatch):
    """26 Dec, 11:58: "I didn't hear anything" was said while the caller was answering."""
    import time as t

    class Reply:
        def __init__(self, *a, **k): self.lang, self.ended, self.tool_log, self.acting = "hi-IN", False, [], False
        def snapshot(self): return None
        def restore(self, s): pass
        async def reply(self, x): return f"आपने कहा {x}। ठीक है?"
    monkeypatch.setattr(server, "Agent", Reply)
    monkeypatch.setattr(server, "QUIET_AFTER", 0.5)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "x"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "हां", "last": True}))
        assert json.loads(ws.receive_text())["token"] == "आपने कहा हां. ठीक है?"       # "।" becomes a normal full stop for the voice
        for _ in range(8):                                                            # speaking for 2.4 s: longer than the quiet time
            t.sleep(.3)
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "बुक कर", "last": False}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "बुक कर दीजिए", "last": True}))
        assert json.loads(ws.receive_text())["token"].startswith("आपने कहा बुक कर दीजिए")   # and nothing in between
        m = json.loads(ws.receive_text())                                             # now real silence
        assert m["token"] == server.speech.for_voice(server.STILL_THERE["hi"]) and m["preemptible"] is True
