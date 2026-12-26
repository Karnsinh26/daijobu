"""The call of 23 Dec, 16:12: free times were called taken, and Rupali's name got a Telugu letter."""
import asyncio
from types import SimpleNamespace as NS

from google.genai import types
from app import speech
from tests.test_booking_gate import DAY
from tests.test_never_silent import make


def live(tmp_path, *calls):
    """An agent whose 'model' only makes these tool calls; any extra model request fails the test."""
    a, _ = make(tmp_path, {})
    a.live_call, a.lang = True, "hi-IN"
    a.user_texts.append("मेरा नाम रूपाली है")
    queue = list(calls)

    async def gen():
        part = types.Part(function_call=types.FunctionCall(name="book_appointment", args=queue.pop(0)))
        return NS(candidates=[NS(content=types.Content(role="model", parts=[part]))])
    a._generate = gen
    return a


def args(t, yes=False): return dict(name="रूपाली", service="Dental check-up", day=DAY, time=t, caller_confirmed=yes)


def test_free_time_is_read_back_and_booked_without_the_model(tmp_path):
    a = live(tmp_path, args("13:00"), args("13:00", True))
    q = asyncio.run(a.reply("एक बजे."))
    assert "दोपहर 1 बजे" in q and "क्या सब सही है" in q and "नहीं" not in q
    done = asyncio.run(a.reply("हां."))
    assert "पक्की" in done and [r[3][11:16] for r in a.book.all()] == ["13:00"]


def test_yes_to_our_own_question_books_at_once(tmp_path):
    a = live(tmp_path, args("12:30"))                      # the model forgets caller_confirmed
    a.turn, a.said = 1, [(1, "रूपाली जी, क्या आप कल दोपहर 12:30 बजे का समय लेना चाहती हैं?")]
    assert "पक्की" in asyncio.run(a.reply("हां, मुझे साढ़े बारह का timing चलेगा."))


def test_list_of_times_or_a_but_is_not_a_yes(tmp_path):
    a = live(tmp_path, args("13:00"))
    a.turn, a.said = 1, [(1, "12 बजे, 12:30 बजे, 1 बजे खाली हैं।")]
    assert "क्या सब सही है" in asyncio.run(a.reply("हां."))
    a = live(tmp_path, args("13:00"))
    a.turn, a.said = 1, [(1, "क्या 1 बजे ठीक है?")]
    asyncio.run(a.reply("हां लेकिन रुकिए."))
    assert not [r for r in a.book.all() if r[3][11:16] == "13:00" and r[5] == "booked" and r[0] == "x"] and a.pending


def test_names_in_other_letters():
    assert speech.to_devanagari("రూపాలి గంగుళ్ళి") == "रूपाली गंगुली"
    assert speech.to_devanagari("रूपాలి जी") == "रूपाली जी"
    assert speech.to_devanagari("రాహుల్ ಶರ್ಮಾ") == "राहुल् शर्मा"
    assert speech.to_devanagari("Hello रूपाली, 5:30") == "Hello रूपाली, 5:30"


def test_telugu_letters_are_always_misheard_hindi_now(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, heard = True, "hi-IN", []

    async def gen():
        heard.append(a.last_user)
        return NS(candidates=[NS(content=types.Content(role="model", parts=[types.Part(text="ठीक है।")]))])
    a._generate = gen
    asyncio.run(a.reply("రూపాలి గంగుళ్ళి"))
    asyncio.run(a.reply("నాకు అపాయింట్మెంట్ కావాలి"))
    assert heard[0].startswith("रूपाली") and not speech.has_other_indic(heard[1])       # Telugu left live calls on 26 December


def test_sentences_in_three_languages():
    from app.booking import parse_day, parse_time
    d = parse_day("2027-01-05")
    assert speech.read_back("en-IN", "Rupali", "Dental check-up", d, parse_time("13:00")) == "Rupali, dental check-up, Tuesday 5 January at 1:00 PM. Is everything right?"
    assert "मंगळवार 5 जानेवारी रोजी संध्याकाळी 5:30 वाजता" in speech.read_back("mr-IN", "रूपाली", "Filling", d, parse_time("17:30"))
    assert speech.read_back("es-ES", "Ana", "Filling", d, parse_time("13:00")) is None


def test_taken_only_when_the_calendar_says_so(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call, a.lang, steps = True, "en-IN", []
    P = types.Part

    async def gen():
        steps.append(a.history[-1].parts[0].text or "tool result")
        part = [P(text="Sorry, 4 PM is not available."),
                P(function_call=types.FunctionCall(name="check_availability", args={"day": DAY, "time": "16:00"})),
                P(text="Yes, 4 PM is free. May I have your name?")][len(steps) - 1]
        return NS(candidates=[NS(content=types.Content(role="model", parts=[part]))])
    a._generate = gen
    out = asyncio.run(a.reply("Is 4 PM free?"))
    assert "is free" in out and "calendar" in steps[1]


def test_hindi_voice_gets_the_hindi_name(tmp_path):
    a = live(tmp_path, {**args("13:00"), "name": "Rupali", "name_in_caller_script": "रूपाली"})
    assert asyncio.run(a.reply("एक बजे.")).startswith("रूपाली जी")
    b = live(tmp_path, {**args("13:30"), "name": "Rupali", "name_in_caller_script": "रूपाली"})
    b.lang = "en-IN"
    assert asyncio.run(b.reply("1:30 please")).startswith("Rupali,")


def test_an_english_reply_needs_one_request(tmp_path):
    for lang, says in (("en-IN", "Which day suits you?"), ("es-ES", "¿Qué día le viene bien?"), ("hi-IN", "किस दिन आएंगी?")):
        a, _ = make(tmp_path, {})
        a.live_call, a.lang, n = True, lang, []

        async def gen():
            n.append(1)
            return NS(candidates=[NS(content=types.Content(role="model", parts=[types.Part(text=says)]))])
        a._generate = gen
        assert asyncio.run(a.reply("ok")) == says and len(n) == 1


def test_cancel_is_asked_once(tmp_path):
    from app.booking import parse_day, parse_time
    for first_yes, gone in (("हो.", True), ("नको.", False), ("हो पण थांबा.", False)):
        a, _ = make(tmp_path / first_yes, {}) if (tmp_path / first_yes).mkdir() is None else None
        a.live_call, a.lang = True, "mr-IN"
        a.book.book("Sanjay", a.caller, "Dental check-up", parse_day(DAY), parse_time("15:30"), "mr-IN")
        a.turn, a.last_user = 1, "माझी बुकिंग रद्द करा."
        c = {"name": "Sanjay", "day": DAY, "time": "15:30"}
        assert not asyncio.run(a._run_tool("cancel_booking", dict(c)))["cancelled"] and "रद्द करू का" in a.quick
        a.said.append((1, a.quick)); a.pending = None         # also when the question came from the model itself
        a.turn, a.last_user = 2, first_yes
        assert asyncio.run(a._run_tool("cancel_booking", dict(c)))["cancelled"] is gone


def test_live_prompt_has_no_language_tool(tmp_path):
    a, _ = make(tmp_path, {})
    a.live_call = True
    assert "switch_language" not in a._live_config().system_instruction and "LIVE CALL" in a._live_config().system_instruction
