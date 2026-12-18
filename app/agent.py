"""One caller's conversation: Gemini + tool calling. Transport-agnostic, so the
same agent runs over a Twilio call or in the text tester (chat_cli.py)."""
from __future__ import annotations
import asyncio, os, re
from google import genai
from google.genai import types
from .booking import SERVICES, AppointmentBook, parse_day, parse_time
from .prompt import LANGS, system_prompt
from .business import FALLBACK_LINE

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

TOOLS = types.Tool(function_declarations=[
    types.FunctionDeclaration(name="switch_language",
        description="Switch the phone voice and speech recognition to the caller's language.",
        parameters={"type": "object", "properties": {"code": {"type": "string", "enum": list(LANGS)}}, "required": ["code"]}),
    types.FunctionDeclaration(name="check_availability", description="List free appointment times for a day.",
        parameters={"type": "object", "properties": {"day": {"type": "string", "description": "YYYY-MM-DD, 'today' or 'tomorrow'"}}, "required": ["day"]}),
    types.FunctionDeclaration(name="book_appointment", description="Two steps: first call with caller_confirmed=false to get the exact read-back text and say it to the caller; after the caller says yes, call again with the SAME details and caller_confirmed=true.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string", "description": "Caller's name in English letters"},
            "service": {"type": "string", "enum": SERVICES},
            "day": {"type": "string"}, "time": {"type": "string", "description": "24-hour HH:MM"},
            "urgent": {"type": "boolean", "description": "True if the caller said it is urgent (pain, emergency)"},
            "caller_confirmed": {"type": "boolean", "description": "true ONLY after you read back these exact details and the caller said yes in their latest message"}},
            "required": ["name", "service", "day", "time"]}),
    types.FunctionDeclaration(name="find_my_bookings", description="Look up the caller's existing bookings (by their phone number, or the name they give).",
        parameters={"type": "object", "properties": {"name": {"type": "string"}}}),
    types.FunctionDeclaration(name="cancel_booking", description="Two steps: first call with caller_confirmed=false to get the read-back and ask 'are you sure?'; after the caller says yes in a later message, call again with caller_confirmed=true.",
        parameters={"type": "object", "properties": {"name": {"type": "string"}, "day": {"type": "string"}, "time": {"type": "string", "description": "24-hour HH:MM"},
            "caller_confirmed": {"type": "boolean"}},
            "required": ["day", "time"]}),
    types.FunctionDeclaration(name="request_owner_callback",
        description="Use when you are NOT sure, the request is outside what you can do, the caller asks for a human, or it is urgent and no slot fits. The owner will call the caller back.",
        parameters={"type": "object", "properties": {
            "name": {"type": "string"}, "reason": {"type": "string", "description": "Short summary for the owner, in English"},
            "urgent": {"type": "boolean"}}, "required": ["reason"]}),
    types.FunctionDeclaration(name="end_call", description="Hang up after saying goodbye.",
        parameters={"type": "object", "properties": {}}),
])


class Agent:
    def __init__(self, book: AppointmentBook, caller: str = "unknown", on_language=None, on_booked=None, on_callback=None):
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.book, self.caller = book, caller
        self.lang, self.ended = "en-IN", False
        self.on_language, self.on_booked, self.on_callback = on_language, on_booked, on_callback
        self.tool_log: list[str] = []  # for evals
        self.pending = None   # booking details waiting for the caller's yes
        self.turn = 0
        self.history: list[types.Content] = []
        self.last_user = ""
        self.said: list = []   # (turn, text) the caller actually heard, for read-back checks
        self.acting = False   # True once a reply has changed something real (booked, cancelled…)
        self.config = types.GenerateContentConfig(system_instruction=system_prompt(), tools=[TOOLS],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    async def _run_tool(self, name, a):
        self.tool_log.append(name)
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
                if a["name"].strip().lower() in ("", "visitor", "caller", "guest", "unknown", "访客", "客人", "customer"):
                    return {"booked": False, "instruction": "Ask the caller for their name first, then read back the details."}
                d, t = parse_day(a["day"]), parse_time(a["time"])
                key = (a["name"].strip().lower(), a["service"], d.isoformat(), t.strftime("%H:%M"))
                if t not in self.book.slots_for(d):
                    self.pending = None
                    return {"booked": False, "reason": self.book.why_unavailable(d, t) or "That exact time is not free.",
                            "free_slots_that_day": [x.strftime("%H:%M") for x in self.book.slots_for(d)],
                            "instruction": "Tell the caller this exact time is not free and offer these times. Never book a different time without asking."}
                gate_ok = self.pending is not None and self.pending[0] == key and self.pending[1] < self.turn
                if not gate_ok and a.get("caller_confirmed") and (self._read_back_earlier(t) or self._caller_restated(t, a["name"])):
                    gate_ok = True   # we already read this exact time back to the caller in an earlier turn
                if not a.get("caller_confirmed") or not gate_ok:
                    self.pending = (key, self.turn)
                    when = f"{d.strftime('%A %d %B')} at {t.strftime('%-I:%M %p')}"
                    return {"booked": False, "status": "needs_caller_confirmation",
                            "read_back": f"{a['name']}, {a['service']}, {when}",
                            "instruction": "Read these exact details back to the caller in their language and ask them to confirm. Do not say it is booked yet."}
                self.pending = None
                r = self.book.book(a["name"], self.caller, a["service"], parse_day(a["day"]), parse_time(a["time"]), self.lang,
                                   urgent=bool(a.get("urgent")))
                if self.on_booked:
                    await self.on_booked(r, self.lang)
                return {"booked": True, **r}
            if name == "find_my_bookings":
                return {"bookings": self.book.find_bookings(self.caller, a.get("name", ""))}
            if name == "cancel_booking":
                d, t = parse_day(a["day"]), parse_time(a["time"])
                key = ("cancel", d.isoformat(), t.strftime("%H:%M"))
                mine = [b for b in self.book.find_bookings(self.caller, a.get("name", "")) if b["day"] == d.isoformat() and b["time"] == t.strftime("%H:%M")]
                if not mine:
                    return {"cancelled": False, "reason": "No matching booking found. Use find_my_bookings and ask which one."}
                if not a.get("caller_confirmed") or self.pending is None or self.pending[0] != key or self.pending[1] >= self.turn:
                    self.pending = (key, self.turn)
                    return {"cancelled": False, "status": "needs_caller_confirmation",
                            "read_back": f"{mine[0]['service']} on {mine[0]['when']}",
                            "instruction": "Ask the caller to confirm they want to cancel THIS booking. Do not say it is cancelled yet."}
                self.pending = None
                ok = self.book.cancel(self.caller, a.get("name", ""), d, t)
                return {"cancelled": ok} if ok else {"cancelled": False, "reason": "No matching booking found."}
            if name == "request_owner_callback":
                self.book.add_callback(self.caller, a.get("name", ""), a["reason"], bool(a.get("urgent")), self.lang)
                if self.on_callback:
                    await self.on_callback(a)
                return {"ok": True, "instruction": "In ONE short reply, ONLY in the caller's language (no English unless they speak English), tell them: you'll ask the owner and get back to them; nice to meet them; have a good day; bye. Then call end_call."}
            if name == "end_call":
                self.ended = True
                return {"ok": True, "note": "Call is over. Say nothing more; never describe the hang-up."}
        except (ValueError, KeyError) as e:
            return {"error": str(e)}
        return {"error": "unknown tool"}

    async def _generate(self):
        """Call Gemini; on free-tier rate limits (429) wait the suggested time and retry."""
        for attempt in range(5):
            try:
                return await self.client.aio.models.generate_content(model=MODEL, contents=self.history, config=self.config)
            except Exception as e:
                transient = ("429", "503", "500", "UNAVAILABLE", "disconnected", "timed out", "Timeout", "Connection")
                if not (any(c in str(e) for c in transient) or isinstance(e, (ConnectionError, TimeoutError))) or attempt == 4:
                    raise
                m = re.search(r"retry in ([\d.]+)s", str(e))
                wait = float(m.group(1)) + 1 if m else 10 * (attempt + 1)
                print(f"   ⏳ Gemini busy — retrying in {wait:.0f}s…")
                await asyncio.sleep(wait)

    # ---- barge-in support -------------------------------------------------
    SIDE_EFFECTS = {"book_appointment", "cancel_booking", "request_owner_callback", "end_call"}

    @staticmethod
    def _time_pats(t):
        h24, h12, m = t.hour, (t.hour % 12) or 12, t.strftime("%M")
        pats = {f"{h}:{m}" for h in (h24, h12, f"{h24:02d}")} | {f"{h}h{m}" for h in (h24, h12)} | \
               {f"{h} h {m}" for h in (h24, h12)} | {f"{h}.{m}" for h in (h24, h12)} | {f"{h24}時{m}分", f"{h24}点{m}"}
        if m == "30":
            pats |= {f"{h24}時半", f"{h24}点半"}
        return pats

    def _read_back_earlier(self, t) -> bool:
        pats = self._time_pats(t)
        return any(turn < self.turn and any(p in text for p in pats) for turn, text in self.said)

    def _caller_restated(self, t, name) -> bool:
        """The caller themselves said the name and exact time while saying yes, e.g.
        "So it's María López, tomorrow at 11:30. Yes, please confirm." """
        import unicodedata
        norm = lambda x: unicodedata.normalize("NFKD", x).encode("ascii", "ignore").decode().casefold()
        said, first = norm(self.last_user), norm(name.split()[0]) if name.strip() else ""
        return bool(first) and first in said and any(p in self.last_user for p in self._time_pats(t))

    def snapshot(self):
        """State to roll back to if this reply is cancelled before it does anything real."""
        return (len(self.history), self.turn, self.pending, list(self.tool_log))

    def restore(self, snap):
        n, self.turn, self.pending, self.tool_log = snap
        del self.history[n:]

    def heard(self, utterance: str):
        """Caller talked over us: keep only what they actually heard in memory, so the
        agent never assumes the caller got information that was cut off."""
        for c in reversed(self.history):
            if c.role == "model" and any(p.text for p in c.parts or []):
                kept = [p for p in c.parts if p.function_call]
                note = (utterance or "").strip()
                kept.append(types.Part(text=(note + " " if note else "") + "[caller interrupted here; they did not hear the rest]"))
                c.parts = kept
                return

    @staticmethod
    def _merge(spoken):
        """Join what was said this turn, dropping parts already said (e.g. a repeated 'Bye!')."""
        out = ""
        for t in spoken:
            if t and t.casefold() not in out.casefold():
                out = f"{out} {t}".strip()
        return out

    async def reply(self, user_text: str) -> str:
        self.acting = False
        out = await self._reply(user_text)
        self.said.append((self.turn, out))
        if not self.lang.startswith("en"):  # non-English caller: 24h clock, never "AM/PM"
            def _24(m):
                h, mi, ap = int(m.group(1)), m.group(2), m.group(3).upper()
                h = (h % 12) + (12 if ap == "PM" else 0)
                return f"{h}:{mi}"
            out = re.sub(r"\b(\d{1,2}):(\d{2})\s?([AaPp][Mm])\b", _24, out)
        return out

    async def _reply(self, user_text: str) -> str:
        self.turn += 1
        self.last_user = user_text
        self.history.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
        spoken = []      # text said earlier in this turn (e.g. before end_call)
        nudged = False
        for _ in range(6):  # allow a few tool rounds
            content = None
            for _try in range(3):  # Gemini occasionally returns an empty reply — retry
                resp = await self._generate()
                cand = (resp.candidates or [None])[0]
                content = cand.content if cand else None
                if content and content.parts:
                    break
            if not (content and content.parts):
                if spoken:
                    return self._merge(spoken)
                if not nudged:  # model went silent (often after end_call) — ask it to speak
                    nudged = True
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        "(system: say your final reply to the caller now, in the caller's language.)")]))
                    continue
                return FALLBACK_LINE
            self.history.append(content)
            t = "".join(p.text or "" for p in content.parts if not p.function_call).strip()
            if t and not (self.ended and spoken):   # nothing after hang-up ("The call has ended.")
                spoken.append(t)
            calls = [p.function_call for p in content.parts if p.function_call]
            if not calls:
                return self._merge(spoken)
            parts = []
            for c in calls:
                if c.name in self.SIDE_EFFECTS:
                    self.acting = True
                result = await self._run_tool(c.name, dict(c.args or {}))
                parts.append(types.Part.from_function_response(name=c.name, response=result))
            self.history.append(types.Content(role="user", parts=parts))
            if self.ended and spoken:   # goodbye already said and call hung up: done, no extra Gemini call
                return self._merge(spoken)
        return "Sorry, one moment please."
