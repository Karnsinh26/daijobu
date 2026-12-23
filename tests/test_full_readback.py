"""A caller's "yes" only books a time they were actually told."""
import asyncio, os
os.environ.setdefault("GEMINI_API_KEY", "test")
from types import SimpleNamespace as NS
from google.genai import types
from app.agent import Agent
from app.booking import AppointmentBook
from tests.test_booking_gate import DAY

ARGS = {"name": "Rahul Sharma", "service": "Dental check-up", "day": DAY, "time": "14:00"}


def say(t): return types.Part(text=t)
def tool(**kw): return types.Part(function_call=types.FunctionCall(name="book_appointment", args={**ARGS, **kw}))


def agent(tmp_path, script):
    a, it = Agent(AppointmentBook(str(tmp_path / "t.db")), "+1"), iter(script)
    async def gen():
        return NS(candidates=[NS(content=types.Content(role="model", parts=[next(it)]))])
    a._generate = gen
    return a


def booked(a): return [r for r in a.book.all() if r[5] == "booked"]


def test_name_only_check_is_replaced_by_full_readback(tmp_path):
    a = agent(tmp_path, [tool(caller_confirmed=False), say("I heard Rahul Sharma, is that right?"),
                         say("Rahul Sharma, dental check-up at 2:00 PM. Is everything right?"),
                         tool(caller_confirmed=True), say("Booked for 2:00 PM.")])
    assert "2:00 PM" in asyncio.run(a.reply("2 pm check-up, Rahul Sharma"))
    asyncio.run(a.reply("yes"))
    assert len(booked(a)) == 1


def test_time_never_said_means_no_booking(tmp_path):
    a = agent(tmp_path, [tool(caller_confirmed=False), say("Rahul Sharma, right?"), say("Rahul Sharma, right?"),
                         tool(caller_confirmed=True), say("So 2:00 PM, right?")])
    asyncio.run(a.reply("2 pm check-up, Rahul Sharma"))
    asyncio.run(a.reply("yes"))
    assert booked(a) == []


def test_readback_cut_off_before_the_time_doesnt_count(tmp_path):
    a = agent(tmp_path, [tool(caller_confirmed=False), say("Rahul Sharma, dental check-up at 2:00 PM, right?"),
                         tool(caller_confirmed=True), say("So 2:00 PM, right?")])
    asyncio.run(a.reply("2 pm check-up, Rahul Sharma"))
    a.heard("Rahul Sharma, dental")
    asyncio.run(a.reply("yes"))
    assert booked(a) == []


def test_offering_several_times_is_not_a_readback(tmp_path):
    a = agent(tmp_path, [])
    a.turn, a.said = 2, [(1, "We have 1:30, 2:00 and 2:30. Which one?")]
    r = asyncio.run(a._run_tool("book_appointment", {**ARGS, "caller_confirmed": True}))
    assert r["booked"] is False


def test_cancelling_still_works_through_a_full_conversation(tmp_path):
    def cancel(yes): return types.Part(function_call=types.FunctionCall(name="cancel_booking",
                        args={"day": DAY, "time": "14:00", "caller_confirmed": yes}))
    a = agent(tmp_path, [tool(caller_confirmed=False), say("Rahul Sharma at 2:00 PM, right?"),
                         tool(caller_confirmed=True), say("Booked."),
                         cancel(False), say("Are you sure you want to cancel?"),
                         cancel(True), say("Cancelled.")])
    for line in ("2 pm check-up, Rahul Sharma", "yes", "cancel it please"):
        asyncio.run(a.reply(line))
    a.heard("Are you sure")                       # interrupting a cancel question must not crash either
    asyncio.run(a.reply("yes, cancel"))
    assert booked(a) == []
