"""One caller's conversation: Gemini + tool calling. Transport-agnostic, so the
same agent runs over a Twilio call or in the text tester (chat_cli.py)."""
from __future__ import annotations
import asyncio, os, re
from google import genai
from google.genai import types
from .booking import SERVICES, AppointmentBook, parse_day, parse_time
from .prompt import LANGS, system_prompt
from .business import FALLBACK_LINE, TZ
from datetime import datetime

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
# Each Gemini model has its own free daily limit; when one is used up, use the next.
FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite").split(",") if m.strip()]
EXHAUSTED: set = set()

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




_SCRIPTS = [("devanagari", "\u0900", "\u097f"), ("tamil", "\u0b80", "\u0bff"), ("telugu", "\u0c00", "\u0c7f"),
            ("kannada", "\u0c80", "\u0cff"), ("malayalam", "\u0d00", "\u0d7f"), ("thai", "\u0e00", "\u0e7f"),
            ("hangul", "\uac00", "\ud7af"), ("kana", "\u3040", "\u30ff"), ("cjk", "\u4e00", "\u9fff"),
            ("cyrillic", "\u0400", "\u04ff"), ("arabic", "\u0600", "\u06ff")]


def script_of(text: str) -> str:
    """Main writing system of a text ('latin' if none of the others)."""
    counts = {name: sum(lo <= ch <= hi for ch in text) for name, lo, hi in _SCRIPTS}
    if counts["kana"]:
        return "kana"            # Japanese mixes kanji with kana
    best = max(counts, key=counts.get)
    letters = sum(ch.isalpha() for ch in text) or 1
    return best if counts[best] * 2 >= letters * 0.5 and counts[best] else "latin"


LANG_SCRIPT = {"hi-IN": "devanagari", "mr-IN": "devanagari", "ta-IN": "tamil", "te-IN": "telugu", "kn-IN": "kannada",
               "ml-IN": "malayalam", "th-TH": "thai", "ko-KR": "hangul", "ja-JP": "kana", "cmn-CN": "cjk",
               "ru-RU": "cyrillic", "ar-XA": "arabic", "bn-IN": "bengali", "gu-IN": "gujarati", "pa-IN": "gurmukhi", "ur-IN": "arabic"}
for _c in LANGS:
    LANG_SCRIPT.setdefault(_c, "latin")


# The caller is finished: thanks / bye / no / that's all, in the call languages.
BYE_WORDS = re.compile(r"\b(no|nope|nothing|bye|goodbye|thanks?|thank you|that'?s all|done)\b|नहीं|नही|नाही|नको|धन्यवाद|शुक्रिया|थँक|थैंक|अलविदा|बाय|बस|no gracias|gracias|adiós|merci|au revoir|non|danke|tschüss|nein|ありがとう|いいえ|結構|さようなら|obrigad|tchau|não|спасибо|нет|до свидания|grazie|arrivederci|teşekkür|hayır|terima kasih|tidak|cảm ơn|không|tạm biệt|ขอบคุณ|ไม่|bedankt|dank je|nee|dziękuję|nie|நன்றி|இல்லை|ధన్యవాదాలు|లేదు|ಧನ್ಯವಾದ|ಇಲ್ಲ|നന്ദി|ഇല്ല|감사|아니|안녕", re.I)

TODAY_WORDS = re.compile(r"today|tonight|this (?:morning|afternoon|evening)|\baaj\b|आज|hoy|aujourd|heute|今日|今天|오늘|oggi|hoje|сегодня|bugün|hari ini|hôm nay|วันนี้|vandaag|dzi[sś]|இன்று|ఈరోజు|ఈ రోజు|ಇಂದು|ഇന്ന്", re.I)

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
        self.live_call = False   # set by the phone server: enables the speech-recognition guards
        self.langs_used = {"en-IN", "en-US", "en-GB"}
        self.pending_lang = None
        self.user_texts: list[str] = []
        self.config = types.GenerateContentConfig(system_instruction=system_prompt(), tools=[TOOLS],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    async def _run_tool(self, name, a):
        self.tool_log.append(name)
        try:
            if name == "switch_language":
                # Live calls: speech-to-text sometimes turns garbled Hindi into fake Spanish/Vietnamese.
                # A switch is trusted when the caller's words are in the new language's own script
                # (e.g. Devanagari for Hindi); a jump into a Latin-script language from a non-Latin
                # conversation needs the caller to ask for it twice.
                code = a["code"]
                if self.live_call and code != self.lang and code not in self.langs_used:
                    words = len(self.last_user.split())
                    same_script = script_of(self.last_user) == LANG_SCRIPT.get(code) and words >= 3
                    latin_hop = LANG_SCRIPT.get(code) == "latin" and LANG_SCRIPT.get(self.lang) != "latin"
                    asked_before = self.pending_lang and self.pending_lang[0] == code and self.turn - self.pending_lang[1] <= 2
                    if not ((same_script and not latin_hop) or asked_before):
                        self.pending_lang = (code, self.turn)
                        return {"ok": False, "language": LANGS.get(self.lang, self.lang),
                                "instruction": f"Speech recognition may have misheard. Reply ONLY in {LANGS.get(self.lang, self.lang)}: politely say you didn't catch that and ask them to repeat."}
                self.pending_lang = None
                self.langs_used.add(a["code"])
                self.lang = a["code"]
                if self.on_language:
                    await self.on_language(self.lang)
                return {"ok": True, "language": LANGS[self.lang]}
            if name == "check_availability":
                d = parse_day(a["day"])
                return {"day": d.isoformat(), "free_slots": [t.strftime("%H:%M") for t in self.book.slots_for(d)]}
            if name == "book_appointment" and self.live_call and parse_day(a.get("day", "")) == datetime.now(TZ).date() \
                    and not TODAY_WORDS.search(" ".join(self.user_texts)):
                return {"booked": False, "instruction": "The caller never said 'today'. Ask which day they want (in their language) before booking."}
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
                if self.live_call:   # never hang up on a caller just because one question needs the owner
                    return {"ok": True, "instruction": "In ONE short reply, ONLY in the caller's language, tell them you'll ask the owner and get back to them, then ask if there is anything else you can help with. Do NOT call end_call and do NOT say goodbye now."}
                return {"ok": True, "instruction": "In ONE short reply, ONLY in the caller's language (no English unless they speak English), tell them: you'll ask the owner and get back to them; nice to meet them; have a good day; bye. Then call end_call."}
            if name == "end_call":
                if self.live_call and not BYE_WORDS.search(self.last_user):
                    return {"ok": False, "instruction": "The caller has not said goodbye or that they are done. Don't hang up: ask if there is anything else you can help with."}
                self.ended = True
                return {"ok": True, "note": "Call is over. Say nothing more; never describe the hang-up."}
        except (ValueError, KeyError) as e:
            return {"error": str(e)}
        return {"error": "unknown tool"}

    async def _generate(self):
        """Call Gemini; on free-tier rate limits (429) wait the suggested time and retry."""
        global MODEL
        for attempt in range(5):
            try:
                return await self.client.aio.models.generate_content(model=MODEL, contents=self.history, config=self.config)
            except Exception as e:
                # Free daily limit used up for this model: move to the next free model right away
                if "per day" in str(e) or "PerDay" in str(e):
                    nxt = next((m for m in FALLBACK_MODELS if m not in EXHAUSTED and m != MODEL), None)
                    EXHAUSTED.add(MODEL)
                    if nxt:
                        print(f"   ↪ {MODEL} daily free limit reached; switching to {nxt}")
                        MODEL = nxt
                        continue
                    raise
                transient = ("429", "503", "500", "UNAVAILABLE", "disconnected", "timed out", "Timeout", "Connection")
                if not (any(c in str(e) for c in transient) or isinstance(e, (ConnectionError, TimeoutError))) or attempt == 4:
                    raise
                m = re.search(r"retry in ([\d.]+)s", str(e))
                wait = float(m.group(1)) + 1 if m else 10 * (attempt + 1)
                print(f"   ⏳ Gemini busy ({str(e)[:90]}) — retrying in {wait:.0f}s…")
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
        # Live calls: never let the voice and the words disagree (an English voice reading Hindi).
        sc = script_of(out)
        if self.live_call and sc != "latin" and LANG_SCRIPT.get(self.lang) != sc:
            pend = self.pending_lang[0] if self.pending_lang else None
            choices = [c for c in LANGS if LANG_SCRIPT.get(c) == sc]
            pick = pend if pend in choices else next((c for c in choices if c in self.langs_used), choices[0] if choices else None)
            if pick:
                self.lang = pick
                self.langs_used.add(pick)
                self.pending_lang = None
                if self.on_language:
                    await self.on_language(pick)
        if not self.lang.startswith("en"):  # non-English caller: 24h clock, never "AM/PM"
            def _24(m):
                h, mi, ap = int(m.group(1)), m.group(2), m.group(3).upper()
                h = (h % 12) + (12 if ap == "PM" else 0)
                return f"{h}:{mi}"
            out = re.sub(r"\b(\d{1,2}):(\d{2})\s?([AaPp][Mm])\b", _24, out)
            # "7:00 बजे" is read aloud as "सात बजे बजे": drop ":00" so every voice says the hour once
            if self.lang.endswith("-IN"):   # Indian callers use the 12-hour clock: "शाम 17 बजे" -> "शाम 5 बजे"
                d2a = str.maketrans("०१२३४५६७८९", "0123456789")
                def _12(m):
                    h = int(m.group(1).translate(d2a))
                    if not 13 <= h <= 23:
                        return m.group(1)
                    t = str(h - 12)
                    return t.translate(str.maketrans("0123456789", "०१२३४५६७८९")) if m.group(1)[0] in "०१२३४५६७८९" else t
                out = re.sub(r"(?<![0-9\u0966-\u096F:.])([0-9\u0966-\u096F]{2})(?=(?:[:.][0-9\u0966-\u096F]{2})?\s*(?:बजे|वाजता|वाजे|वाजेपर्यंत|बजकर|पर्यंत|तक|मणि|గంటల|ಗಂಟೆ|മണി|[:.]))", _12, out)
            if self.lang.endswith("-IN"):   # Indian voices add their own hour word
                out = re.sub(r"([0-9\u0966-\u096F]{1,2})[:.][0\u0966]{2}(?![0-9])", r"\1", out)
        return out

    async def _reply(self, user_text: str) -> str:
        self.turn += 1
        self.last_user = user_text
        self.user_texts.append(user_text)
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
