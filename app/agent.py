"""One caller's conversation: Gemini + tool calling. Transport-agnostic, so the
same agent runs over a Twilio call or in the text tester (chat_cli.py)."""
from __future__ import annotations
import os
from google import genai
from google.genai import types
from .booking import SERVICES, AppointmentBook, parse_day, parse_time
from .prompt import LANGS, system_prompt

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

TOOLS = types.Tool(function_declarations=[
    types.FunctionDeclaration(name="switch_language",
        description="Switch the phone voice and speech recognition to the caller's language.",
        parameters={"type": "object", "properties": {"code": {"type": "string", "enum": list(LANGS)}}, "required": ["code"]}),
    types.FunctionDeclaration(name="check_availability", description="List free appointment times for a day.",
        parameters={"type": "object", "properties": {"day": {"type": "string", "description": "YYYY-MM-DD, 'today' or 'tomorrow'"}}, "required": ["day"]}),
    types.FunctionDeclaration(name="book_appointment", description="Book once the caller confirmed every detail.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string", "description": "Caller's name in English letters"},
            "service": {"type": "string", "enum": SERVICES},
            "day": {"type": "string"}, "time": {"type": "string", "description": "24-hour HH:MM"}},
            "required": ["name", "service", "day", "time"]}),
    types.FunctionDeclaration(name="end_call", description="Hang up after saying goodbye.",
        parameters={"type": "object", "properties": {}}),
])


class Agent:
    def __init__(self, book: AppointmentBook, caller: str = "unknown", on_language=None, on_booked=None):
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.book, self.caller = book, caller
        self.lang, self.ended = "en-IN", False
        self.on_language, self.on_booked = on_language, on_booked
        self.history: list[types.Content] = []
        self.config = types.GenerateContentConfig(system_instruction=system_prompt(), tools=[TOOLS],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    async def _run_tool(self, name, a):
        try:
            if name == "switch_language":
                self.lang = a["code"]
                if self.on_language:
                    await self.on_language(self.lang)
                return {"ok": True, "language": LANGS[self.lang]}
            if name == "check_availability":
                d = parse_day(a["day"])
                return {"day": d.isoformat(), "free_slots": [t.strftime("%H:%M") for t in self.book.slots_for(d)]}
            if name == "book_appointment":
                r = self.book.book(a["name"], self.caller, a["service"], parse_day(a["day"]), parse_time(a["time"]), self.lang)
                if self.on_booked:
                    await self.on_booked(r, self.lang)
                return {"booked": True, **r}
            if name == "end_call":
                self.ended = True
                return {"ok": True}
        except (ValueError, KeyError) as e:
            return {"error": str(e)}
        return {"error": "unknown tool"}

    async def reply(self, user_text: str) -> str:
        self.history.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
        for _ in range(5):  # allow a few tool rounds
            resp = await self.client.aio.models.generate_content(model=MODEL, contents=self.history, config=self.config)
            content = resp.candidates[0].content
            self.history.append(content)
            calls = [p.function_call for p in content.parts if p.function_call]
            if not calls:
                return "".join(p.text or "" for p in content.parts).strip()
            parts = []
            for c in calls:
                result = await self._run_tool(c.name, dict(c.args or {}))
                parts.append(types.Part.from_function_response(name=c.name, response=result))
            self.history.append(types.Content(role="user", parts=parts))
        return "Sorry, one moment please."
