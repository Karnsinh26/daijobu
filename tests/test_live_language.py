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
