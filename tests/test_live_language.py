"""Live calls: the voice follows the caller's real language, not garbled words."""
import asyncio, os
os.environ.setdefault("GEMINI_API_KEY", "test")
from app.agent import Agent
from app.booking import AppointmentBook


def hear(tmp_path, *lines):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    a.live_call, out = True, []
    for t in lines:
        a.turn += 1
        a.last_user = t
        asyncio.run(a._hear(t))
        out.append(a.lang)
    return out


def test_demo_script_switches_on_one_line_each(tmp_path):
    assert hear(tmp_path, "Hi, I'd like to book a dental check-up for my friend. She's visiting from Spain.",
                "माफ करा, मी मराठीत बोलतो. उद्या सकाळी अकरा वाजता जागा आहे का?",
                "Hola, soy María López. Las once me va bien, pero ¿podría ser a las once y media?",
                "すみません、日曜日は開いていますか？",
                "Great. So it's María López, tomorrow at 11:30. Yes, please confirm.") == ["en-IN", "mr-IN", "es-ES", "ja-JP", "en-IN"]


def test_garbled_hindi_does_not_switch(tmp_path):
    lines = ["मुझे हिंदी में बात करनी है.", "¿Sabe qué, vậy?", "Oh, ¿bueno para él?", "Ah, o sea y es.", "రవివాజీ క్లినిక్ చాలు అస్తక", "No.", "हां."]
    assert set(hear(tmp_path, *lines)) == {"hi-IN"}


def test_marathi_request_is_understood_when_misheard():
    from app.agent import MARATHI_MISHEARD as M
    for heard in ("मुझे minority में बात करना है.", "मतलब MRI मध्ये बोलायचं है.", "मला मॉयरीटीमध्ये बोलायचंय.", "मला मला मॉयॉरिटीमध्ये बोलायचं आहे."):
        assert "मराठी" in M.sub("मराठी", heard), heard
    assert M.sub("मराठी", "I need an MRI scan") == "I need an MRI scan"


def test_clinic_name_is_spoken_once(tmp_path):
    a = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1")
    async def r(_): return "सनराइज डेंटल क्लिनिक (Sunrise Dental Clinic) सकाळी १० वाजता उघडते."
    a._reply = r
    assert asyncio.run(a.reply("x")) == "Sunrise Dental Clinic सकाळी १० वाजता उघडते."


def test_chosen_marathi_survives_hindi_looking_text(tmp_path):
    import asyncio
    from tests.test_never_silent import make
    a, _ = make(tmp_path, {})
    a.live_call, a.turn = True, 1

    def hear(t):
        a.turn += 1
        a.last_user = t
        return asyncio.run(a._hear(t))
    hear("I want to talk in Marathi.")
    assert a.lang == "mr-IN"
    hear("आज की booking rate कर सकता है क्या?")
    assert a.lang == "mr-IN"
    hear("हो.")
    hear("मतलब December 26 ना book कर रहे थे.")
    assert a.lang == "mr-IN"
    hear("मुझे कल दोपहर दो बजे का समय चाहिए.")          # really speaking Hindi now
    assert a.lang == "hi-IN"


def test_misheard_language_name_asks_instead_of_callback(tmp_path):
    import asyncio
    from app.agent import MARATHI_ENGLISH
    from tests.test_never_silent import make
    assert MARATHI_ENGLISH.sub(r"\1 in Marathi", "I want to talk in my address, please.") == "I want to talk in Marathi, please."
    a, _ = make(tmp_path, {})
    a.live_call, a.last_user = True, "I want to talk in marmalade."
    assert "which language" in asyncio.run(a._hear(a.last_user))


def test_language_request_never_becomes_a_callback(tmp_path):
    import asyncio
    from tests.test_never_silent import make
    a, _ = make(tmp_path, {})
    a.live_call, a.turn, a.last_user = True, 3, "I want to talk in Marathi, please."
    asyncio.run(a._hear(a.last_user))
    assert "error" in asyncio.run(a._run_tool("request_owner_callback", {"reason": "talk"}))


def test_call_of_23_dec_afternoon(tmp_path):
    import asyncio
    from app.agent import MARATHI_ENGLISH
    from tests.test_never_silent import make
    a, _ = make(tmp_path, {})
    a.live_call, a.turn = True, 1

    def hear(t):
        a.turn += 1
        a.last_user = t
        return asyncio.run(a._hear(t))
    assert "Marathi" in MARATHI_ENGLISH.sub(r"\1 in Marathi", "Yes, I want to speak in my IT. Can you switch the language?")
    assert "my own language" in MARATHI_ENGLISH.sub(r"\1 in Marathi", "I want to speak in my own language")
    hear("I want to speak in marmalade")
    hear("Miyati.")
    assert a.lang == "mr-IN"
    assert "garbled" in hear("Búsquela.")
    hear("Confirm कोई उठा कर?")
    hear("By the way, कोणते service available हैं?")
    assert a.lang == "mr-IN"
    assert "error" in asyncio.run(a._run_tool("request_owner_callback", {"reason": "services"}))
    hear("Switch to Englisch.")
    assert a.lang.startswith("en")


def test_short_or_odd_language_codes_never_break_the_call(tmp_path):
    """26 Dec, 11:40: the model sent "mr" instead of "mr-IN" and every later reply failed."""
    import asyncio
    from app.agent import full_code
    from app.prompt import LANGS
    from tests.test_never_silent import make
    for code, name in LANGS.items():
        base = code.split("-")[0]
        for v in (code, code.lower(), base, name, name.split(" (")[0]):
            assert full_code(v) and full_code(v).split("-")[0] == base, (v, full_code(v))
    for live in (True, False):
        for v in ("mr", "hi", "Marathi", "xx", "", None, "klingon"):
            a, _ = make(tmp_path, {})
            a.live_call, a.lang, a.last_user = live, "mr-IN", "I want to talk in Marathi"
            asyncio.run(a._run_tool("switch_language", {"code": v}))
            assert a.lang in LANGS
            a.lang = v
            assert a.lang in LANGS and a._live_config()


def test_a_failed_reply_does_not_poison_the_next(monkeypatch):
    import json
    from fastapi.testclient import TestClient
    from app import server
    restored = []

    class Once:
        def __init__(self, *a, **k): self.lang, self.ended, self.tool_log, self.acting, self.n = "mr-IN", False, [], False, 0
        def snapshot(self): return "before"
        def restore(self, s): restored.append(s)
        async def reply(self, t):
            self.n += 1
            if self.n == 1: raise KeyError("mr")
            return "नमस्कार"
    monkeypatch.setattr(server, "Agent", Once)
    with TestClient(server.app).websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "from": "x"}))
        for want in (server.TROUBLE["mr"], "नमस्कार"):
            ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "हॅलो"}))
            assert json.loads(ws.receive_text())["token"] == want
    assert restored == ["before"]


def test_spanish_sentence_in_a_marathi_call_is_not_spanish(tmp_path):
    """26 Dec, 12:07"""
    import asyncio
    from tests.test_never_silent import make

    def caller(*used):
        a, _ = make(tmp_path, {})
        a.live_call, a.turn, a.lang = True, 1, used[-1]
        a.langs_used |= set(used)

        def hear(t):
            a.turn += 1
            a.last_user = t
            return asyncio.run(a._hear(t))
        return a, hear
    a, hear = caller("hi-IN")
    assert "Marathi or English" in hear("Muchas buenas, a ti me habla, Wendy.") and a.lang == "hi-IN"
    hear("I want to speak in मराठी.")
    assert a.lang == "mr-IN"
    hear("The new 1.")
    assert a.lang == "mr-IN"
    hear("Quiero hablar en español, por favor.")                    # asked by name: at once
    assert a.lang == "es-ES"
    a, hear = caller("hi-IN")
    hear("Buenos días, le llamo porque tengo una pregunta.")
    assert a.lang == "hi-IN"
    hear("Quisiera una revisión dental a las once de la mañana.")   # two turns: a real Spanish caller
    assert a.lang == "es-ES"
    a, hear = caller("en-IN")
    hear("Buenos días, quisiera pedir una cita para mañana.")       # no Hindi in this call: at once, as before
    assert a.lang == "es-ES"


def test_own_model_for_marathi_and_the_way_back(monkeypatch):
    import json
    from fastapi.testclient import TestClient
    from app import server

    class Marathi:
        def __init__(self, *a, on_language=None, **k): self.lang, self.ended, self.tool_log, self.acting, self.go = "en-IN", False, [], False, on_language
        def snapshot(self): return None
        def restore(self, s): pass
        async def reply(self, t):
            if t == "मराठी":
                self.lang = "mr-IN"
                await self.go("mr-IN")
            return "ठीक आहे."
    monkeypatch.setattr(server, "Agent", Marathi)
    monkeypatch.setattr(server, "OWN_MODEL", {"mr", "te"})
    with TestClient(server.app).websocket_connect("/ws") as ws:
        get = lambda: json.loads(ws.receive_text())
        ws.send_text(json.dumps({"type": "setup", "from": "x"}))
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "मराठी"}))
        assert get() == {"type": "language", "ttsLanguage": "mr-IN", "transcriptionLanguage": "multi"}
        own = get()
        assert own["transcriptionLanguage"] == "mr-IN" and own["speechModel"] == "nova-3-general"
        assert get()["token"] == "ठीक आहे."
        ws.send_text(json.dumps({"type": "error", "description": "Invalid speechModel"}))
        assert get()["transcriptionLanguage"] == "multi" and server.OWN_MODEL == {"te"}
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "मराठी"}))
        assert get()["ttsLanguage"] == "mr-IN"
        assert get()["token"] == "ठीक आहे."                         # not tried again


def test_language_named_in_devanagari(tmp_path):
    """The Marathi engine writes every word in Devanagari, language names too."""
    import asyncio
    from tests.test_never_silent import make
    for text, want in (("मला स्पॅनिशमध्ये बोलायचं आहे", "es"), ("मला इंग्रजीत बोलायचं आहे", "en"), ("मला हिंदीत बोलायचं आहे", "hi"), ("जपानी भाषेत बोला", "ja")):
        a, _ = make(tmp_path, {})
        a.live_call, a.lang, a.last_user = True, "mr-IN", text
        asyncio.run(a._hear(text))
        assert a.lang.split("-")[0] == want
