"""What went wrong in the online calls of 28 December."""
import asyncio
from datetime import datetime, timedelta

import pytest
from google.genai import types

from app import outcall
from app.agent import SAID_YES, SAYS_BOOKED, SCREENING, Agent
from app.booking import TZ, AppointmentBook
from app.names import without_titles
from tests.test_owner_whatsapp import open_days


def call(tmp_path, monkeypatch, lang="en-IN", replies=()):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    a = Agent(AppointmentBook(str(tmp_path / "z.db")), caller="client:web-1")
    a.live_call, a.lang, a.replies, a.day = True, lang, list(replies), open_days(a.book)[0]

    async def model():
        text = a.replies.pop(0)
        return types.GenerateContentResponse(candidates=[types.Candidate(content=types.Content(role="model", parts=[types.Part(text=text)]))])
    a._generate = model
    return a


def book(a, name="Sanjay Desai"):
    a.turn += 1
    a.user_texts.append(f"My name is {name}"); a.last_user = a.user_texts[-1]
    r = asyncio.run(a._run_tool("book_appointment", dict(name=name, service="Dental check-up", day=a.day.isoformat(), time="11:30")))
    a.said.append((a.turn, a.quick or "")); a.quick = None
    return r


def rename(a, new, said):
    a.turn += 1
    a.user_texts.append(said); a.last_user = said
    return asyncio.run(a._run_tool("correct_name", dict(new_name=new, day=a.day.isoformat(), time="11:30")))


def names(a): return [r[0] for r in a.book.all() if r[5] == "booked"]


@pytest.mark.parametrize("text", ["हो, धन्यवाद. मी तुमची अपॉइंटमेंट उद्या सकाळी 10 वाजता नोंदवली आहे.", "Your appointment is booked for Tuesday.", "आपकी बुकिंग पक्की है।", "Su cita está confirmada.", "Ihr Termin ist gebucht.", "ご予約を承りました"])
def test_she_never_says_booked_before_it_is(tmp_path, monkeypatch, text):
    assert SAYS_BOOKED.search(text)
    a = call(tmp_path, monkeypatch, replies=[text, "Sanjay, Tuesday at 11:30. Is that right?"])
    assert "right?" in asyncio.run(a.reply("Hmm hmm")) and not names(a)
    b = call(tmp_path, monkeypatch, replies=[text, text])
    assert not SAYS_BOOKED.search(asyncio.run(b.reply("Hmm hmm")))


@pytest.mark.parametrize("text", ["Shall I book it?", "क्या मैं बुक कर दूँ?", "बुक करू का?", "Is everything right?", "10 वाजताची वेळ मोकळी आहे."])
def test_asking_is_not_saying_booked(text):
    assert not SAYS_BOOKED.search(text)


def test_after_a_real_booking_she_may_say_it(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, replies=["Yes, your appointment is booked for 11:30."])
    assert book(a)["status"] == "needs_caller_confirmation"
    asyncio.run(a.reply("Yes"))
    assert names(a) == ["Sanjay Desai"]
    assert "is booked" in asyncio.run(a.reply("Can you say it again?"))


def test_misheard_ho_books(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, "mr-IN")
    book(a)
    assert "झालं" in asyncio.run(a.reply("हाय")) and names(a) == ["Sanjay Desai"]


def test_titles_are_not_names():
    assert without_titles("Sanjay Ji Singh") == "Sanjay Singh" and without_titles("Mr. John Smith") == "John Smith" and without_titles("Ji") == "Ji"


def test_name_does_not_change_again_and_again(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch)
    book(a, "Sanjay"); asyncio.run(a.reply("Yes"))
    assert rename(a, "Sanjay Desai", "My name is Sanjay Desai.")["corrected"]
    assert not rename(a, "Sanjay Ji Singh", "My name is संजय जी सिंह. I want dental checkup.")["corrected"]
    assert not rename(a, "Sunday Devi Desai", "Sunday देवी Desai DESAi.")["corrected"]
    assert names(a) == ["Sanjay Desai"]
    assert rename(a, "Sanjai Desai", "S A N J A I")["corrected"] and names(a) == ["Sanjai Desai"]


def test_a_weekday_is_no_first_name(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch)
    assert "misheard" in book(a, "Sunday Desai")["instruction"]


def test_service_answer_is_understood(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, "hi-IN", ["आपका नाम क्या है?"])
    asyncio.run(a.reply("Dental checkup."))
    assert any("named the service: Dental check-up" in (p.text or "") for c in a.history for p in c.parts)


def test_a_time_that_is_over_is_not_a_busy_doctor(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch)
    y = datetime.now(TZ) - timedelta(days=1)
    r = asyncio.run(a._run_tool("check_availability", dict(day=y.date().isoformat(), time="13:00")))
    assert r["reason"] == "That time is already over."


def test_alo_is_hello(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, replies=["Hello! How can I help?"])
    asyncio.run(a.reply("Aló."))
    assert a.user_texts == ["Hello."]


@pytest.mark.parametrize("said", ["If you record your name and reason for calling, I'll see if this person is available.", "इफ यू रेकॉर्ड युवर नेम अँड रीजन फॉर कॉलिंग"])
def test_iphone_call_screening(tmp_path, monkeypatch, said):
    a = call(tmp_path, monkeypatch)
    assert SCREENING.search(said) and not outcall.is_machine(said) and "This is Daijobu" in asyncio.run(a.reply(said))


@pytest.mark.parametrize("text,want", [
    ("My name is Karns here s I. K e r n s I n h.", "Kernsinh"), ("K a r n s I n h. D e s a I.", "Karnsinh Desai"), ("My name is k a r n. S I n h, Karnsinh, Karnsinh, d e s a I, Desai.", "Karnsinh Desai"),
    ("K a r n s I. N h करनसीह.", "Karnsinh"), ("S. A. N. J. A. Y", "Sanjay"), ("My spelling needs k a r n s I nh.", "Karnsinh"), ("at 5 PM", ""), ("S-A-N-J-A-Y", "Sanjay"), ("S, A, N, J, A, Y", "Sanjay"), ("K e r n s I n h, Kernsinh, Kernesia, D E S A I, Desai.", "Kernsinh Desai"),
    ("My name is करनसिर KARNSINH.", "Karnsinh"), ("I want a dental checkup", ""), ("I need a check up at 5", ""), ("I am John", ""), ("OK YES", ""), ("My name is Rahul", "")])
def test_letters_in_pieces(text, want):
    from app.names import spelled
    assert spelled(text) == want


@pytest.mark.parametrize("said", ["K e r n s I n h, Kernsinh, Kernesia, D E S A I, Desai.", "My name is करनसिर KARNSINH.", "My name is संजय जी सिंह"])
def test_names_never_change_the_language(tmp_path, monkeypatch, said):
    a = call(tmp_path, monkeypatch)
    assert asyncio.run(a._hear(said)) == "" and a.lang == "en-IN"


def test_noise_is_no_goodbye(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, replies=["Thank you for calling, goodbye!"])
    book(a); asyncio.run(a.reply("Yes"))
    a.turn += 1; a.last_user = "Chicken से nut."
    assert not asyncio.run(a._run_tool("end_call", {}))["ok"]
    a.stay_on = a.turn + 1
    out = asyncio.run(a.reply("Chicken से nut."))
    assert "goodbye" not in out and not a.ended and a.lang == "en-IN"


def test_one_misheard_word_keeps_the_language(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch)
    a.turn = 6
    assert "Reply only in English" in asyncio.run(a._hear("नाही")) and a.lang == "en-IN"
    a.turn = 1
    assert "Reply only in English" not in asyncio.run(a._hear("नमस्ते"))


@pytest.mark.parametrize("ask,yes,at", [("অনিক রায়, আগামীকাল সকাল ১১ টায় দাঁতের চেক-আপের জন্য আপনার অ্যাপয়েন্টমেন্ট কি নিশ্চিত করব?", "হ্যাঁ, ঠিক আছে", "11:00"),
                                        ("请问李娜女士，您是预约明天上午十一点的牙科检查吗？", "对", "11:00"), ("明天下午两点半，对吗？", "对", "14:30"), ("明日の十一時でよろしいですか？", "はい", "11:00"),
                                        ("उद्या सकाळी ११ वाजता, बरोबर आहे का?", "हो", "11:00")])
def test_times_in_every_number_system(tmp_path, monkeypatch, ask, yes, at):
    from app.agent import BUT_NO
    from app.booking import parse_time
    a = call(tmp_path, monkeypatch)
    a.turn, a.said = 2, [(1, ask)]
    assert a._read_back_earlier(parse_time(at)) and not a._read_back_earlier(parse_time("16:00"))
    assert SAID_YES.search(yes) and not BUT_NO.search(yes)


@pytest.mark.parametrize("text,yes", [("অনিক রায়, আগামীকাল ২৯শে ডিসেম্বর সকাল ১১ টায় দাঁতের চেক-আপের অ্যাপয়েন্টমেন্ট নিশ্চিত করা হয়েছে।", True), ("您的牙科检查已经预约在明天上午11:00。", True),
                                      ("আপনার অ্যাপয়েন্টমেন্ট কি নিশ্চিত করব?", False), ("您是预约明天上午十一点的牙科检查吗？", False), ("我没有找到这个预约", False)])
def test_says_booked_in_more_languages(text, yes):
    assert bool(SAYS_BOOKED.search(text)) is yes


def test_chat_may_not_say_booked_either(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, replies=["Your appointment is booked.", "Is 11:00 right?"])
    a.live_call = False
    assert "right?" in asyncio.run(a.reply("Hmm"))


def test_time_written_as_a_word_is_asked_again_in_digits(tmp_path, monkeypatch):
    a = call(tmp_path, monkeypatch, "es-ES", replies=["Ana, revisión a las once. ¿Correcto?", "Ana, revisión, mañana a las 11:00. ¿Correcto?"])
    assert "11:00" in asyncio.run(a.reply("Soy Ana, quiero una revisión mañana a las 11"))
