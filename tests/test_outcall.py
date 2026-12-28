"""Daijobu phones the customer for the owner. Nothing moves until the customer says yes."""
import asyncio
from datetime import datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app import outcall, owner, server, speech
from app.agent import Agent
from app.booking import TZ, AppointmentBook
from tests.test_owner_whatsapp import open_days

PHONE = "+919876543210"
NOON = datetime.now(TZ).replace(hour=12)


@pytest.fixture
def env(tmp_path, monkeypatch):
    for k in ("TWILIO_ACCOUNT_SID", "TWILIO_API_KEY", "TWILIO_API_SECRET", "TWIML_APP_SID"):
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(outcall, "JOBS", {})
    monkeypatch.setattr(outcall, "HOURS", (0, 24))
    rung = []
    monkeypatch.setattr(outcall, "_place", rung.append)
    book = AppointmentBook(str(tmp_path / "c.db"))
    sent, told = [], []

    async def to_owner(t): sent.append(t)
    async def to_customer(b, t): told.append(t); return "message sent"
    async def no_model(*a, **k): raise RuntimeError("no model in tests")
    monkeypatch.setattr(owner, "ask_model", no_model)
    d = owner.OwnerDesk(book, to_owner, to_customer)
    d.rung, d.sent, d.told, d.day = rung, sent, told, open_days(book)[0]
    d.say = lambda t: (asyncio.run(d.receive(t)), sent[-1])[1]
    events = []
    book.on_event = lambda kind, a: events.append((kind, a))
    d.events = events
    return d


def booked(d, lang="hi-IN", phone=PHONE):
    d.book.book("Karnsinh Desai", phone, "Dental check-up", d.day, time(15), lang)
    return d.book.upcoming_between(datetime.now(TZ), datetime.now(TZ) + timedelta(days=30))[0]


def on_phone(d, **kw):
    """The customer has picked up."""
    job = outcall.Job("move", booked(d, **kw), new=datetime.combine(d.day, time(17), TZ))
    outcall.JOBS[job.id] = job
    async def same(lang, t): return f"[{lang}] {t}"
    asyncio.run(outcall.prepare(job, same))
    a = Agent(d.book, caller=PHONE)
    a.live_call = True
    a.begin_outcall(job)
    return job, a


def start_of(d): return d.book.all()[0][3][11:16]


def test_owner_yes_rings_and_moves_nothing(env):
    booked(env)
    q = env.say("move karnsinh to 5 pm")
    assert "phone Karnsinh" in q and "Hindi" in q and not env.rung
    assert "stays at" in env.say("yes")
    assert len(env.rung) == 1 and start_of(env) == "15:00" and not env.told


def test_owner_can_move_without_a_call(env):
    booked(env)
    assert "phone" not in env.say("move karnsinh to 5 pm without calling").lower()
    env.say("yes")
    assert start_of(env) == "17:00" and not env.rung and env.told


def test_web_callers_cannot_be_phoned(env):
    booked(env, phone="client:web-1")
    assert "No phone call: there is no phone number" in env.say("move karnsinh to 5 pm")
    env.say("yes")
    assert start_of(env) == "17:00" and not env.rung


def test_twilio_refuses(env, monkeypatch):
    booked(env)
    def broken(job): raise RuntimeError("no credit")
    monkeypatch.setattr(outcall, "_place", broken)
    env.say("move karnsinh to 5 pm")
    assert "nothing changed" in env.say("yes") and start_of(env) == "15:00"


@pytest.mark.parametrize("phone,ok", [(PHONE, True), ("+12165550123", True), ("+18765550123", False), ("+447911123456", False),
                                      ("+919", False), ("client:web", False), ("", False), ("+911234567890", False)])
def test_only_allowed_numbers(phone, ok):
    assert outcall.callable_number(phone) is ok


def test_limits(env, monkeypatch):
    b = booked(env)
    monkeypatch.setattr(outcall, "HOURS", (9, 21))
    assert outcall.why_not(b, NOON) == ""
    assert "between" in outcall.why_not(b, NOON.replace(hour=22)) and "between" in outcall.why_not(b, NOON.replace(hour=8))
    j = outcall.Job("move", b); outcall.JOBS[j.id] = j
    assert "already on the phone" in outcall.why_not(b, NOON)
    j.closed = True
    monkeypatch.setattr(outcall, "PER_DAY", 1)
    assert "already made 1" in outcall.why_not(b, NOON)


@pytest.mark.parametrize("lang,me,yes", [("hi-IN", "हाँ, बोल रहा हूँ", "हाँ ठीक है"), ("mr-IN", "हो, मीच बोलतोय", "हो चालेल"), ("en-IN", "Yes, speaking", "Yes, that's fine"),
                                          ("mr-IN", "बोला", "बरं ठीक आहे"), ("en-IN", "This is him", "Alright")])
def test_yes_moves_it_without_the_model(env, monkeypatch, lang, me, yes):
    job, a = on_phone(env, lang=lang)
    assert "Karnsinh" in job.opening and "check" not in job.opening.lower()       # the booking is private until we know who it is
    assert a._outcall(me)[0] == job.proposal and start_of(env) == "15:00"
    job.asked_at -= 60
    assert a._outcall(yes)[0] and start_of(env) == "17:00" and a.acting
    assert env.events[-1][0] == "agreed"
    asyncio.run(env.news(*env.events[-1]))
    assert "said yes on the phone" in env.sent[-1]
    assert outcall.finish(job, "completed", env.book) == ""


@pytest.mark.parametrize("said", ["Who is this?", "कौन बोल रहा है?", "हाँ, कौन?", "कोण बोलतंय?", "Yes, who is speaking?", "हॅलो", "Hello?"])
def test_who_is_this_is_not_a_yes(env, said):
    job, a = on_phone(env)
    assert a._outcall(said)[0] == job.opening and job.phase == "who"


@pytest.mark.parametrize("said", ["No, wrong number", "नहीं, वो घर पर नहीं हैं", "नाही, कर्णसिंह नाहीये", "No, Karnsinh is not here"])
def test_wrong_person_hears_nothing_private(env, said):
    job, a = on_phone(env)
    line, _ = a._outcall(said)
    assert line == job.wrong and a.ended and speech.clock("hi", time(15)) not in line
    assert "was not Karnsinh" in outcall.finish(job, "completed", env.book) and start_of(env) == "15:00"


def test_second_yes_before_the_question_is_not_agreement(env):
    job, a = on_phone(env)
    a._outcall("हाँ")
    assert a._outcall("हाँ जी")[0] == job.proposal and start_of(env) == "15:00"


@pytest.mark.parametrize("said", ["नहीं, मैं नहीं आ सकता", "हाँ लेकिन 6 बजे", "Yes, but can we do 6?", "हाँ, 4 बजे ठीक है", "क्यों?"])
def test_anything_else_goes_to_the_model(env, said):
    job, a = on_phone(env)
    a._outcall("हाँ"); job.asked_at -= 60
    assert a._outcall(said)[0] == "" and start_of(env) == "15:00"


def test_interrupted_reply_is_rolled_back(env):
    job, a = on_phone(env)
    snap = a.snapshot()
    a._outcall("हाँ")
    a.restore(snap)
    assert job.phase == "who"


def test_new_time_taken_during_the_call(env):
    job, a = on_phone(env)
    a._outcall("हाँ"); job.asked_at -= 60
    env.book.book("Fast Caller", "web", "Filling", env.day, time(17), "en-IN")
    line, note = a._outcall("हाँ")
    assert not line and "taken" in note and not any(k == "agreed" for k, _ in env.events)


def test_no_answer_is_told_honestly_once(env):
    job, _ = on_phone(env)
    assert "didn't pick up" in outcall.finish(job, "no-answer", env.book)
    assert outcall.finish(job, "no-answer", env.book) == "" and start_of(env) == "15:00"


def test_busy_owner_old_time_closes_only_after_the_yes(env):
    job, a = on_phone(env)
    job.busy = True
    old = lambda: env.book.why_unavailable(env.day, time(15))
    a._outcall("हाँ"); job.asked_at -= 60
    assert not old()
    a._outcall("हाँ")
    asyncio.run(env.news(*env.events[-1]))
    assert old()


def test_cancel_phones_with_new_times(env):
    booked(env)
    assert "phone the customer" in env.say("cancel karnsinh")
    assert "phoning Karnsinh" in env.say("yes")
    job = env.rung[0]
    assert job.kind == "cancel" and job.free and "रद्द" in job.proposal and "didn't pick up" in outcall.finish(job, "busy", env.book)


def test_twilio_gets_the_right_first_sentence(env, monkeypatch):
    monkeypatch.setattr(server, "book", env.book)
    job, _ = on_phone(env, lang="mr-IN")
    c, form = TestClient(server.app), {"CallSid": "CA1", "From": "+12165550123", "To": PHONE, "Direction": "outbound-api"}
    xml = c.post(f"/twiml?job={job.id}", data=form).text
    assert "मी" in xml and job.id in xml and 'ttsLanguage="mr-IN"' in xml
    assert "ConversationRelay" not in c.post("/twiml?job=guess", data=form).text
    monkeypatch.setattr(server, "desk", env)
    assert c.post(f"/outcall-status?job={job.id}", data={"CallStatus": "no-answer"}).status_code == 204


@pytest.mark.parametrize("she_said", ["डॉक्टर उपलब्ध नहीं हैं। क्या यह ठीक रहेगा?", "क्या शाम 5 बजे का समय ठीक रहेगा?", "Would 5:00 PM be okay?"])
def test_okay_after_a_why_question_is_the_yes(env, she_said):
    job, a = on_phone(env)
    a._outcall("हाँ"); job.asked_at -= 60
    assert a._outcall("क्यों क्या हुआ?") == ("", "")
    a.history.append(types.Content(role="model", parts=[types.Part(text=she_said)]))
    assert a._outcall("ठीक है")[0] and start_of(env) == "17:00"


@pytest.mark.parametrize("before,she_said", [("नहीं", "ठीक है, क्या कोई और समय चलेगा?"), ("क्यों?", "क्या शाम 6 बजे ठीक रहेगा?")])
def test_yes_to_something_else_does_not_move_it(env, before, she_said):
    job, a = on_phone(env)
    a._outcall("हाँ"); job.asked_at -= 60
    a._outcall(before)
    a.history.append(types.Content(role="model", parts=[types.Part(text=she_said)]))
    assert a._outcall("ठीक है") == ("", "") and start_of(env) == "15:00"


def test_okay_after_why_in_a_whole_call(env):
    """The same through reply(), as in a real call."""
    job, a = on_phone(env)
    asyncio.run(a.reply("हाँ")); job.asked_at -= 60
    a._outcall("क्यों क्या हुआ?")
    a.history.append(types.Content(role="model", parts=[types.Part(text="डॉक्टर उपलब्ध नहीं हैं। क्या यह ठीक रहेगा?")]))
    asyncio.run(a.reply("ठीक है"))
    assert start_of(env) == "17:00" and job.result == "agreed"


def said_by_her(a, text):
    """She asked this in her own words in the previous turn."""
    a.turn += 1
    a.said.append((a.turn, text))
    a.history.append(types.Content(role="model", parts=[types.Part(text=text)]))


@pytest.mark.parametrize("ask,yes", [("क्षमस्व, 4 वाजता वेळ उपलब्ध आहे. तुमची बुकिंग {d} डिसेंबर रोजी दुपारी 3 वाजतावरून संध्याकाळी 4 वाजता बदलू का?", "हो"),
                                     ("क्या मैं आपकी {d} दिसंबर की बुकिंग 3:00 बजे से बदलकर 4:00 बजे कर दूँ?", "हाँ जी")])
def test_yes_to_her_own_question_moves_it_at_once(env, ask, yes):
    """27 December: she asked "3 to 4?", heard हो, thought for 19 seconds and asked again. No model may be needed here."""
    job, a = on_phone(env)
    job.phase, job.offer_open = "talk", False
    said_by_her(a, ask.format(d=env.day.day))
    assert asyncio.run(a.reply(yes)) and start_of(env) == "16:00"
    assert env.events[-1][0] == "changed"


@pytest.mark.parametrize("ask", ["{d} तारखेला 3 वाजता ठेवू किंवा 4 वाजता?", "{d} तारीख, 3 वाजतावरून 4 वाजता की 5 वाजता?", "3 वाजतावरून 4 वाजता बदलू का?",
                                 "{o} तारखेला 3 वाजतावरून 4 वाजता बदलू का?", "{d} तारखेला 3 वाजता आहे. 4 वाजता वेळ आहे."])
def test_unclear_questions_are_never_a_move(env, ask):
    job, a = on_phone(env)
    said_by_her(a, ask.format(d=env.day.day, o=(env.day + timedelta(days=1)).day))
    a.turn += 1
    assert a._asked_to_move(job.old) is None


def test_yes_after_the_read_back_needs_no_model(env):
    job, a = on_phone(env)
    job.phase, job.offer_open = "talk", False
    a.turn = 3
    asyncio.run(a._run_tool("change_booking", dict(old_day=env.day.isoformat(), old_time="15:00", new_day=env.day.isoformat(), new_time="16:00")))
    assert asyncio.run(a.reply("हो करा")) and start_of(env) == "16:00"


@pytest.mark.parametrize("lang,text,want", [("mr-IN", "चार वाजता पाहिजे मला कारण पाच वाजता ही फ्री नसणार", [(4, 0), (5, 0)]), ("hi-IN", "साढ़े पाँच बजे ठीक है", [(5, 30)]),
                                            ("en-IN", "4:30 pm or 6 pm", [(4, 30), (6, 0)]), ("mr-IN", "२९ तारखेला ४ वाजता", [(4, 0)]), ("en-IN", "I have 2 children", [])])
def test_times_people_say(lang, text, want):
    assert speech.clock_times(lang, text) == want


def test_the_calendar_answers_not_the_model(env):
    job, a = on_phone(env, lang="mr-IN")
    job.phase = "talk"
    env.book.book("Other", "web", "Filling", env.day, time(17), "en-IN")
    note = a._outcall("चार वाजता पाहिजे मला कारण पाच वाजता ही फ्री नसणार")[1]
    assert "16:00 is FREE" in note and "17:00 is NOT free" in note


@pytest.mark.parametrize("text", ["दुपारी 4 वाजताची वेळ आधीच बुक झालेली आहे", "4 बजे पहले से बुक है", "Las 4 ya está reservada"])
def test_already_booked_is_checked_in_every_wording(text):
    from app.agent import SAYS_TAKEN
    assert SAYS_TAKEN.search(text)
    assert not SAYS_TAKEN.search("तुमची बुकिंग 4 वाजता झाली आहे") and not SAYS_TAKEN.search("आपकी बुकिंग हो गई है")


def test_yes_to_a_new_time_named_alone(env):
    job, a = on_phone(env)
    job.phase, job.offer_open = "talk", False
    said_by_her(a, f"क्या आप {env.day.day} दिसंबर को शाम 4 बजे आ सकते हैं?")
    assert asyncio.run(a.reply("हाँ")) and start_of(env) == "16:00"


# as our Marathi hearing wrote it on the real call of 27 December
JIO = "तू बॉईजमेल पर्स न यू आर ट्रायइंग टू रीच इज नॉट अव्हेलेबल अँड अतून प्लीज रेकॉर्ड यो मेसेज you have शनिस्ट रेकॉर्डिंग you may hang अप"


@pytest.mark.parametrize("said", [JIO, "The person you're trying to reach is not available. At the tone, please record your message.", "Hi, leave a message after the beep.",
                                  "Deje su mensaje después de la señal", "Bitte hinterlassen Sie eine Nachricht nach dem Signalton", "ただいま電話に出ることができません。発信音の後にメッセージをどうぞ"])
def test_voicemail_gets_a_short_message_without_details(env, said):
    job, a = on_phone(env, lang="mr-IN")
    line = asyncio.run(a.reply(said))
    assert a.ended and "Sunrise" in line and "वाजता" not in line and "चेक-अप" not in line
    assert "voicemail answered" in outcall.finish(job, "completed", env.book) and start_of(env) == "15:00"


@pytest.mark.parametrize("said", ["He is not available", "वो उपलब्ध नहीं हैं", "हो बोलतोय", "Can I take a message?", "Hello, who is this?"])
def test_a_person_is_not_a_machine(said):
    assert not outcall.is_machine(said)


@pytest.mark.parametrize("said", ["Yes, but you spell my spelling wrong, by the way.", "हाँ, लेकिन मेरा नाम गलत लिखा है", "हो, पण नाव चुकीचं आहे", "Yes, but who told you my name?", "Yes, but quickly please"])
def test_yes_but_is_still_them(env, said):
    job, a = on_phone(env)
    assert a._outcall(said)[0] == job.proposal and not job.result


@pytest.mark.parametrize("said", ["Yes, but he is not here", "हाँ, लेकिन वो घर पर नहीं हैं"])
def test_yes_but_not_here_is_somebody_else(env, said):
    job, a = on_phone(env)
    assert a._outcall(said)[0] != job.proposal


def test_call_again_after_a_cancel(env):
    booked(env)
    assert "haven't phoned" in env.say("call again")
    env.say("cancel karnsinh"); env.say("yes")
    job = env.rung[0]
    job.result = "wrong_person"
    assert "call again" in outcall.finish(job, "completed", env.book)
    assert "Phone Karnsinh Desai again" in env.say("call again") and len(env.rung) == 1
    env.say("yes")
    assert len(env.rung) == 2 and env.rung[1].kind == "cancel" and env.rung[1].proposal and env.rung[1].phase == "who"


def test_call_again_after_a_move(env):
    booked(env)
    env.say("move karnsinh to 5 pm"); env.say("yes")
    outcall.finish(env.rung[0], "no-answer", env.book)
    env.say("call him again"); env.say("yes")
    assert len(env.rung) == 2 and env.rung[1].new == env.rung[0].new and start_of(env) == "15:00"
