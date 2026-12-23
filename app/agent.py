"""One caller's conversation: Gemini + tool calling. Transport-agnostic, so the
same agent runs over a Twilio call or in the text tester (chat_cli.py)."""
from __future__ import annotations
import asyncio, difflib, os, re, time
from google import genai
from google.genai import types
from .booking import SLOT_MINUTES, SERVICES, AppointmentBook, parse_day, parse_time
from .prompt import CALL_LANGS, LANGS, system_prompt
from . import langid, speech
from .business import FALLBACK_LINE, NAME, TZ
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
# Each Gemini model has its own free daily limit; when one is used up, use the next.
FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-3.5-flash,gemini-3-flash-preview").split(",") if m.strip()]
MISSING: dict = {}        # model -> until when to skip it, after Google answered "404 not found"
EXHAUSTED: dict = {}      # model -> quota day on which its free limit ran out
LIVE_TIMEOUT = 6          # seconds before we give up on one model during a live call
HEDGE_AFTER = 2.0         # no answer after this long: ask the next model too, first answer wins
# Short garbled Hindi or Spanish ("Ah, usted dice") can look like English to the detector, so a short
# sentence only counts as English if it has an everyday English word in it.
ENGLISH = re.compile(r"\b(the|is|are|i|i'm|my|me|you|your|we|it|this|that|yes|no|not|thank|thanks|please|want|need|book|cancel|change|"
                     r"what|when|which|how|can|could|would|do|does|have|for|at|on|today|tomorrow|time|hello|sorry|okay|good|speak)\b", re.I)


def _quota_day():
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()   # free limits reset at midnight Pacific


def models_now() -> list[str]:
    """Main model first, then the fallbacks, leaving out those whose free limit is used up today."""
    every = list(dict.fromkeys([MODEL, *FALLBACK_MODELS]))
    left = [m for m in every if EXHAUSTED.get(m) != _quota_day()] or every
    return [m for m in left if MISSING.get(m, 0) < time.monotonic()] or left

TOOLS = types.Tool(function_declarations=[
    types.FunctionDeclaration(name="switch_language",
        description="Switch the phone voice and speech recognition to the caller's language.",
        parameters={"type": "object", "properties": {"code": {"type": "string", "enum": list(LANGS)}}, "required": ["code"]}),
    types.FunctionDeclaration(name="check_availability", description="List free appointment times for a day.",
        parameters={"type": "object", "properties": {"time": {"type": "string", "description": "HH:MM 24-hour; give it to ask about one exact time"}, "day": {"type": "string", "description": "YYYY-MM-DD, 'today' or 'tomorrow'"}}, "required": ["day"]}),
    types.FunctionDeclaration(name="book_appointment", description="Two steps: first call with caller_confirmed=false to get the exact read-back text and say it to the caller; after the caller says yes, call again with the SAME details and caller_confirmed=true.",
        parameters={"type": "object", "properties": {"name_in_caller_script": {"type": "string", "description": "the same name as people write it in the caller's language, e.g. रूपाली for a Hindi or Marathi caller"}, 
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
BYE_WORDS = re.compile(r"न्यबाद|न्यवाद|\b(no|nope|nothing|bye|goodbye|thanks?|thank you|that'?s all|done)\b|नहीं|नही|नाही|नको|धन्यवाद|शुक्रिया|थँक|थैंक|अलविदा|बाय|बस|no gracias|gracias|adiós|merci|au revoir|non|danke|tschüss|nein|ありがとう|いいえ|結構|さようなら|obrigad|tchau|não|спасибо|нет|до свидания|grazie|arrivederci|teşekkür|hayır|terima kasih|tidak|cảm ơn|không|tạm biệt|ขอบคุณ|ไม่|bedankt|dank je|nee|dziękuję|nie|நன்றி|இல்லை|ధన్యవాదాలు|లేదు|ಧನ್ಯವಾದ|ಇಲ್ಲ|നന്ദി|ഇല്ല|감사|아니|안녕", re.I)

# "मराठी में बात / मराठीमध्ये बोलायचं" as phone speech-to-text really wrote it on our calls
MARATHI_MISHEARD = re.compile(r"(\b(?:minority|majority|MRI)\b|मॉय\S*?टी)(?=\s*(?:(?:में|मे)\s*बात|मध्ये\s*बोल))", re.I)

# "I want to talk in Marathi" was once written "…talk in my address"
# ("…speak in my IT" on another call). "In my own language" / "in my mother tongue" are real, so they stay.
MARATHI_ENGLISH = re.compile(r"\b(talk|speak)(ing)?\s+in\s+(my (?!own|mother|native|language|first)\w+|maratha|morality|minority|majority|MRI)\b", re.I)
# Words that are Marathi and never Hindi: they settle it when speech-to-text mixes the two
MARATHI_ONLY = re.compile(r"(?<!\S)(आहे|आहेत|मला|माझ\S*|तुम्ह\S*|कोणत\S*|नाही|पाहिजे|होय|हवं|हवी|करायच\S*|शकत[ेो]|उद्या|आणि|काय|सांगा)(?=\s|[.?!,]|$)")
# The caller really wants a person, or asks something only the owner can answer
OWNER_WORDS = re.compile(r"\b(owner|doctor|dentist|manager|human|person|someone|staff|call me|call ?back|complain\w*|price|cost|fees?|charge|refund|insurance|medicine|"
                         r"dueño|doctor[ae]?|persona|precio|propriétaire|médecin|prix|arzt|chef|preis)\b|मालक|मालिक|डॉक्टर|ओनर|किंमत|कीमत|फीस|फी|खर्च|पैसे|इंसान|माणूस|औषध|दवा|院長|先生|料金|値段", re.I)
SPEAK_IN = re.compile(r"\b(?:talk|speak)(?:ing)?\s+in\s+(?!a\b|the\b|an\b|detail|private|person|future)\w+", re.I)

# The caller's answer starts with a clear yes ("हां, साढ़े बारह चलेगा") and takes nothing back
SAID_YES = re.compile(r"^\W*(yes|yeah|yep|yup|ok|okay|sure|correct|right|ha|haa|haan|han|ji|jee|हाँ|हां|हा|जी|अच्छा|ठीक|सही|बिल्कुल|हो|होय|बरोबर|चालेल|चलेगा)(?![\w\u0900-\u097F])", re.I)
BUT_NO = re.compile(r"\b(no|not|but|wait|change|instead|nahi|nako)\b|नहीं|नही|लेकिन|मगर|रुक|बदल|नाही|नको|पण|थांब", re.I)

SAYS_TAKEN = re.compile(r"(not|isn'?t|no longer) (available|free)|unavailable|already (booked|taken)|(उपलब्ध|खाली|फ्री) नहीं|व्यस्त|(उपलब्ध|रिकाम[ीा]|मोकळ[ीा]) नाही", re.I)

LIVE_TOOLS = types.Tool(function_declarations=[f for f in TOOLS.function_declarations if f.name != "switch_language"])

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
        self.last_heard = (None, 0)
        self.asked_language = -1    # turn in which she asked "which language?"
        self.owner_checked = -1     # turn in which a callback was questioned once
        self.last_words = 0
        self.refused_turn = -1      # turn in which the calendar itself said "not free"
        self.cancelled_turn = -1    # turn in which a booking was cancelled
        self.quick = None           # a fixed sentence to say next instead of asking the model
        self.on_tool = None         # called with (name, arguments, result), for the log
        self.language_turn = -1     # turn in which the caller only asked to change language
        self.chosen = None          # language the caller asked for by name ("I want to talk in Marathi")
        self.user_texts: list[str] = []
        self.config = types.GenerateContentConfig(system_instruction=system_prompt(), tools=[TOOLS],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    async def _run_tool(self, name, a):
        self.quick = None
        r = await self._tool(name, a)
        if self.on_tool:
            self.on_tool(name, a, r)
        return r

    async def _tool(self, name, a):
        if name == "request_owner_callback" and self.language_turn == self.turn:
            return {"error": "The caller only asked to change the language, not for the owner. No callback was sent. "
                             "Don't mention the owner; just say in the new language that you can help, and continue."}
        if (name == "request_owner_callback" and self.live_call and self.owner_checked != self.turn
                and not OWNER_WORDS.search(self.last_user)):
            self.owner_checked = self.turn
            return {"error": "Nothing was sent. The caller did not ask for the owner. If their words are unclear, ask them to repeat. "
                             f"If they asked about services, answer it yourself: {', '.join(SERVICES)}. If they asked about free times or a booking, "
                             "do that. Only if it is a clear question you truly cannot answer, call this tool again."}
        self.tool_log.append(name)
        try:
            if name == "switch_language":
                # Live calls: the language was already judged from the caller's words in _hear().
                # Gemini may still switch when the caller asks for a language by name.
                code = a["code"]
                if self.live_call and code.split("-")[0] != self.lang.split("-")[0] and not self._asked_for(code):
                    now = LANGS.get(self.lang, self.lang)
                    return {"ok": False, "language": now,
                            "instruction": f"The caller is speaking {now}. Reply ONLY in {now}. If their words made no sense, politely say you didn't catch that and ask them to repeat."}
                self.pending_lang = None
                self.langs_used.add(a["code"])
                self.lang = a["code"]
                if self.on_language:
                    await self.on_language(self.lang)
                return {"ok": True, "language": LANGS[self.lang]}
            if name == "check_availability":
                d = parse_day(a["day"])
                free = self.book.slots_for(d)
                r = {"day": d.isoformat(), "free_slots": [self._both_clocks(t) for t in free]}
                if a.get("time"):
                    t = parse_time(a["time"])
                    r = {"day": d.isoformat(), "time": self._both_clocks(t), "is_free": t in free, **({} if t in free else r)}
                    if t not in free:
                        self.refused_turn = self.turn
                elif not free:
                    self.refused_turn = self.turn
                return r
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
                    self.refused_turn = self.turn
                    return {"booked": False, "reason": self.book.why_unavailable(d, t) or "That exact time is not free.",
                            "free_slots_that_day": [self._both_clocks(x) for x in self.book.slots_for(d)],
                            "instruction": "Tell the caller this exact time is not free and offer these times. Never book a different time without asking."}
                gate_ok = self.pending is not None and self.pending[0] == key and self.pending[1] < self.turn
                if not gate_ok and a.get("caller_confirmed") and (self._read_back_earlier(t) or self._caller_restated(t, a["name"])):
                    gate_ok = True   # we already read this exact time back to the caller in an earlier turn
                if not gate_ok and self.live_call and self._read_back_earlier(t) and SAID_YES.search(self.last_user) and not BUT_NO.search(self.last_user):
                    gate_ok = a["caller_confirmed"] = True      # we asked about this time and they said yes: don't ask again
                if not a.get("caller_confirmed") or not gate_ok:
                    if not a.get("caller_confirmed") and self.said and self.said[-1][0] == self.turn - 1 and self._read_back_earlier(t) \
                            and any(p in self.said[-1][1] for p in self._time_pats(t)):
                        # we asked this in our last reply without using the tool; don't ask the same thing twice
                        return {"booked": False, "time_is_free": True, "status": "already_read_back",
                                "instruction": "You read this time back in your last reply. If the caller's latest message is a clear yes, call book_appointment again NOW with the same details and caller_confirmed=true. If it is not a clear yes, answer what they said instead."}
                    self.pending = (key, self.turn)
                    when = f"{d.strftime('%A %d %B')} at {t.strftime('%-I:%M %p')}"
                    if self.live_call:
                        self.quick = speech.read_back(self.lang, self._spoken_name(a), a["service"], d, t, self.cancelled_turn == self.turn)
                    return {"booked": False, "time_is_free": True, "status": "needs_caller_confirmation",
                            "read_back": f"{a['name']}, {a['service']}, {when}",
                            "instruction": "This time IS FREE; it only waits for the caller's yes. Never say it is taken. In ONE question, read ALL of these details back in the caller's language (name, service, day AND time, with the time in digits) and ask if everything is right. Don't check the name on its own. Do not say it is booked yet."}
                self.pending = None
                r = self.book.book(a["name"], self.caller, a["service"], parse_day(a["day"]), parse_time(a["time"]), self.lang,
                                   urgent=bool(a.get("urgent")))
                if self.on_booked:
                    await self.on_booked(r, self.lang)
                if self.live_call and langid.size(self.last_user) <= 9 and "?" not in self.last_user:   # nothing else to answer
                    self.quick = speech.booked(self.lang, self._spoken_name(a), a["service"], d, t)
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
                self.cancelled_turn = self.turn if ok else -1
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

    def _spoken_name(self, a) -> str:
        """The name in the script of the voice that will say it: a Hindi voice says "रूपाली" better than "Rupali"."""
        own = (a.get("name_in_caller_script") or "").strip()
        return own if own and script_of(own) == LANG_SCRIPT.get(self.lang, "latin") else a["name"].strip()

    @staticmethod
    def _both_clocks(t) -> str:
        """"16:00 (4:00 PM)": the model once said "4 PM is not available, but we have 4:00 PM"."""
        return f"{t:%H:%M}" + (f" ({t:%-I:%M %p})" if t.hour > 12 else "")

    def _free_times(self) -> str:
        """The next open days, listing only the times that really are free."""
        rows, d, today = [], datetime.now(TZ).date(), datetime.now(TZ).date()
        for _ in range(8):
            free = [self._both_clocks(t) for t in self.book.slots_for(d)]
            if free:
                tag = " = TODAY" if d == today else " = TOMORROW" if d == today + timedelta(days=1) else ""
                rows.append(f"- {d.strftime('%A %d %B')} ({d.isoformat()}){tag}: {', '.join(free)}")
            d += timedelta(days=1)
            if len(rows) == 4:
                break
        return ("ALL FREE TIMES (use these directly, call check_availability only for later days):\n" + "\n".join(rows)
                + "\nA time in this list IS free. A time that is not in the list is taken: never offer it. When you offer times, pick at most three "
                  "from the list that fit what the caller asked (for 'between 12 and 3', only times from 12:00 to 15:00). "
                  "As soon as you know name, service, day and a time from the list, call book_appointment.")

    def _live_config(self):
        """Live calls: today's free times and the language are already in the instructions, so most
        replies need one Gemini request instead of two or three (faster, and saves the free quota)."""
        extra = (f"\n\nLIVE CALL (this replaces the switch_language rule above): the voice is already set to {LANGS[self.lang]}. "
                 f"Reply only in {LANGS[self.lang]}.\n{self._free_times()}\n"
                 "MISHEARD WORDS: speech recognition swaps short answers for words that sound alike. When an odd answer sounds like "
                 "something you just offered or asked, take it as that and check it in your reply instead of asking again. Real examples: "
                 "'CPM' = 3 PM; 'services' or 'service package' after you asked for a date = सव्वीस (26); 'rate' or 'रात करके' = रद्द (cancel); 'con phone call' = confirm करा.")
        return types.GenerateContentConfig(system_instruction=self.config.system_instruction + extra, tools=[LIVE_TOOLS],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))

    @staticmethod
    def _model_trouble(model, e):
        """Note why a model failed. Returns seconds to wait (or None); raises if it's a real bug, not a busy model."""
        text = str(e)
        if "per day" in text or "PerDay" in text:
            EXHAUSTED[model] = _quota_day()
            print(f"   ↪ {model}: today's free limit is used up; trying the next model")
            return 0
        # 404 too: Google sometimes answers "not found" for a preview model that works a minute later
        transient = ("429", "503", "500", "504", "404", "UNAVAILABLE", "disconnected", "timed out", "Timeout", "Connection")
        if not (any(c in text for c in transient) or isinstance(e, (ConnectionError, TimeoutError, asyncio.TimeoutError))):
            raise e
        if "404" in text:
            MISSING[model] = time.monotonic() + 600       # don't lose time on it again for ten minutes
        print(f"   ⏳ {model} busy ({text[:80] or 'too slow'})")
        m = re.search(r"retry in ([\d.]+)s", text)
        return float(m.group(1)) + 1 if m else None

    async def _race(self, models, config):
        """Live call: ask the first model; if it hasn't answered in HEDGE_AFTER seconds, ask the next one
        as well and use whichever answers first. Raises the last error if none does."""
        queue = list(models) if len(models) > 1 else list(models) * 2     # only one left: a second try often overtakes a stuck first one
        running, last = {}, asyncio.TimeoutError()
        loop = asyncio.get_running_loop()
        try:
            while queue or running:
                if queue:
                    m = queue.pop(0)
                    t = asyncio.ensure_future(self.client.aio.models.generate_content(model=m, contents=self.history, config=config))
                    running[t] = (m, loop.time() + LIVE_TIMEOUT)
                while running:
                    left = max(0, min(end for _, end in running.values()) - loop.time())
                    done, _ = await asyncio.wait(running, timeout=min(left, HEDGE_AFTER) if queue else left,
                                                 return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        m, _end = running.pop(t)
                        if t.exception() is None:
                            return t.result()
                        last = t.exception()
                        self._model_trouble(m, last)
                    for t in [t for t, (_, end) in running.items() if end <= loop.time()]:
                        t.cancel()
                        last = asyncio.TimeoutError()
                        self._model_trouble(running.pop(t)[0], last)
                    if queue:
                        break          # someone failed or is slow: bring in the next model
            raise last
        finally:
            for t in running:
                t.cancel()

    async def _generate(self):
        """Call Gemini. A live caller never waits for one busy model (see _race).
        In text tests we wait the time Google suggests and retry."""
        last = None
        if self.live_call:
            config = self._live_config()
            for _ in range(3):
                try:
                    return await self._race(models_now(), config)
                except Exception as e:
                    last = e
                    self._model_trouble("all models", e)
                await asyncio.sleep(0.5)
            raise last
        for attempt in range(5):
            wait = 10 * (attempt + 1)
            for model in models_now():
                try:
                    return await self.client.aio.models.generate_content(model=model, contents=self.history, config=self.config)
                except Exception as e:
                    last = e
                    w = self._model_trouble(model, e)
                    if w == 0:
                        continue       # out for today: next model
                    wait = w or wait
                    break              # tests: stay on the same model and wait
            await asyncio.sleep(min(wait, 90))
        raise last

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
        hour = r"(?<![\d:.])\d{1,2}(?=\s*(?:बजे|वाजता|वाजे))"        # "दोपहर 1 बजे" says the time without ":00"
        one_time = lambda text: len(set(re.findall(rf"\d{{1,2}}[:.]\d{{2}}|{hour}", text))) <= 1   # "10:00, 10:30 or 11:00" is an offer
        said = lambda text: any(p in text for p in pats) or (t.minute == 0 and str(t.hour % 12 or 12) in re.findall(hour, text))
        plain = str.maketrans("०१२३४५६७८९", "0123456789")
        return any(turn < self.turn and one_time(x) and said(x) for turn, text in self.said for x in [text.translate(plain)])

    def _booking_pending(self, turn) -> bool:
        """A booking (not a cancellation, which also uses self.pending) was read back in this turn."""
        return bool(self.pending) and self.pending[1] == turn and len(self.pending[0]) == 4

    def _pending_time_spoken(self, text: str) -> bool:
        """Did this text really tell the caller the time that is waiting for their yes?"""
        (_, _, day, hhmm), _turn = self.pending
        h, m = int(hhmm[:2]), int(hhmm[3:])
        nums = [int(n) for n in re.findall(r"\d+", text)]          # \d also matches Devanagari, Bengali… digits
        hours = {h, (h % 12) or 12}
        need = 2 if int(day[8:]) in hours else 1                   # "11 December at 11" must have both
        half = m == 30 and re.search(r"半|साढ़े|साडे|half|media|demi|halb|반", text)
        return sum(n in hours for n in nums) >= need and (m == 0 or m in nums or bool(half))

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
        if self.said:
            turn = self.said[-1][0]
            self.said[-1] = (turn, utterance or "")
            if self._booking_pending(turn) and not self._pending_time_spoken(utterance or ""):
                self.pending = None      # they never heard the time, so a "yes" can't confirm it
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
        # "सनराइज डेंटल क्लिनिक (Sunrise Dental Clinic)" would be read aloud twice: say the name once
        out = re.sub(rf"(?:सनरा\S*\s+डें\S*\s+क्लि\S*\s*)?\(\s*{re.escape(NAME)}\s*\)", NAME, out)
        out = re.sub(r"(?<!\w)'([^'\n]{2,40})'(?!\w)", r"\1", out)      # 'Dental check-up' -> no quote marks
        if self.live_call and self.lang[:2] in ("hi", "mr"):    # one Telugu letter in a Hindi name makes the voice stumble
            out = speech.to_devanagari(out)
        if self.live_call:      # "कर्णसिंह देसाई (Karnsinh Desai)" would be read aloud twice
            out = re.sub(r"\s*\([^)]*\)", "", out)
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

    def _asked_for(self, code) -> bool:
        """"Can we speak French?" / "मराठी में बात करनी है": the caller named the language."""
        own = {"hi": "हिंदी|हिन्दी", "mr": "मराठी", "es": "español", "fr": "français", "de": "deutsch", "ja": "日本語",
               "en": r"englis\w*|अंग्रे\S*|इंग्लिश|इंग्रजी"}
        b, text = code.split("-")[0], self.last_user.lower()
        name = LANGS[code].split(" ")[0].lower()
        if re.search(rf"(don'?t|can'?t|not|no)\b.{{0,12}}\b{name}\b", text):
            return False                                  # "I don't speak Hindi"
        # "polish" is also something a dentist does, so English names need "speak / in / to" before them
        return bool(re.search(rf"\b(speak|talk|in|to)\s+(in\s+)?{name}\b", text) or (b in own and re.search(own[b], text)))

    async def _hear(self, text: str) -> str:
        """Live calls: decide the caller's language from their words (Twilio's own tag is often wrong)
        and set the voice before answering. Returns a short note for Gemini, or ''."""
        lang, sure = langid.detect(text)
        words, now = langid.size(text), self.lang.split("-")[0]
        asked = next((c for c in CALL_LANGS if c.split("-")[0] != now and self._asked_for(c)), None)
        if not asked and self.asked_language == self.turn - 1 and words <= 3:     # "Which language?" -> "Miyati."
            names = {CALL_LANGS[c].split(" ")[0].lower(): c for c in reversed(CALL_LANGS)}
            near = [m for w in re.findall(r"[a-z]{4,}", text.lower()) for m in difflib.get_close_matches(w, names, 1, 0.6)]
            asked = names[near[0]] if near else None
        if asked:
            self.chosen = asked.split("-")[0]
            self.language_turn = self.turn
            await self._set_voice(asked)
            return (f"(system: the caller asked for {LANGS[asked]}. Carry on in {LANGS[asked]} from where you were: "
                    "no new greeting or welcome, and keep every detail and booking from before.)")
        if SPEAK_IN.search(text) and not any(self._asked_for(c) for c in LANGS):
            self.asked_language = self.turn
            return "(system: the caller probably named a language but it was misheard. Ask which language they want. Use no tools.)"
        prev, self.last_heard = self.last_heard, (lang if sure >= 0.9 and words >= 3 else None, self.turn)
        prev_words, self.last_words = self.last_words, words
        if LANG_SCRIPT.get(self.lang) not in (None, "latin") and script_of(text) == "latin" and words < 3 and not ENGLISH.search(text):
            return (f"(system: speech recognition garbled this short answer. Reply only in {LANGS[self.lang]}. If it sounds like a yes, "
                    "'confirm' or 'book it' to your last question, check that; otherwise ask them to repeat. Never contact the owner for this.)")
        if not lang or lang == now or sure < 0.9 or words < 3:
            return ""
        # Speech-to-text has no Marathi of its own on this engine and writes it as broken Hindi. If the caller
        # asked for one of the two by name, keep it until they clearly speak the other for two turns.
        if {self.chosen, lang} == {"hi", "mr"} and (
                (lang == "hi" and MARATHI_ONLY.search(text)) or not (words >= 5 and prev_words >= 5 and prev == (lang, self.turn - 1))):
            return (f"(system: the caller chose {LANGS[self.lang]}; speech recognition mixes up Hindi and Marathi. "
                    f"Reply only in {LANGS[self.lang]}.)")
        code = next((c for c in CALL_LANGS if c in self.langs_used and c.startswith(lang + "-")),
                    next((c for c in CALL_LANGS if c.startswith(lang + "-")), None))
        known = lang in ("en", "hi", "mr") or code in self.langs_used
        twice = prev == (lang, self.turn - 1)
        if lang == "en" and words < 5 and not ENGLISH.search(text):
            known = twice = False
        # Garbled Hindi can come out as a few words of Spanish or Telugu, so a language that is new to
        # this call needs a full sentence, or two turns in a row.
        if not code or not (known or words >= 6 or twice):
            return (f"(system: speech recognition may have garbled this. Reply only in {LANGS[self.lang]}; "
                    "if it makes no sense, say you didn't catch that and ask them to repeat.)")
        await self._set_voice(code)
        return f"(system: the caller now speaks {LANGS[code]}. Reply only in {LANGS[code]}.)"

    async def _set_voice(self, code):
        self.lang = code
        self.langs_used.add(code)
        if self.on_language:
            await self.on_language(code)

    async def _reply(self, user_text: str) -> str:
        self.turn += 1
        self.last_user = user_text
        self.user_texts.append(user_text)
        if self.live_call:   # phone speech-to-text writes "मराठी में बात" as "minority में बात"
            user_text = MARATHI_MISHEARD.sub("मराठी", user_text)
            user_text = MARATHI_ENGLISH.sub(r"\1 in Marathi", user_text)
            self.last_user = self.user_texts[-1] = user_text
        odd = ""
        if self.live_call and self.lang[:2] in ("en", "hi", "mr") and speech.has_other_indic(user_text) and langid.size(user_text) < 6:
            odd = langid.detect(user_text)[0] or ""       # one short answer in Telugu letters is misheard Hindi; two in a row is a Telugu caller
            if odd not in {c.split("-")[0] for c in self.langs_used} and self.last_heard != (odd, self.turn - 1):
                user_text = speech.to_devanagari(user_text)
                self.last_user = self.user_texts[-1] = user_text
            else:
                odd = ""
        note = await self._hear(user_text) if self.live_call else ""
        if odd:
            self.last_heard = (odd, self.turn)
        self.history.append(types.Content(role="user", parts=[types.Part(text=f"{user_text}\n{note}".strip())]))
        spoken = []      # text said earlier in this turn (e.g. before end_call)
        nudged = reread = relang = recheck = False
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
                out = self._merge(spoken)
                if self.live_call and not recheck and self.refused_turn != self.turn and SAYS_TAKEN.search(out):
                    recheck, spoken = True, []       # the model says "not available" but never asked the calendar
                    self.history.pop()
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        "(system: not said yet. You may only call a time taken after the calendar says so. Call check_availability now with the day "
                        "AND the exact time the caller asked for, then answer from its result.)")]))
                    continue
                want = LANG_SCRIPT.get(self.lang)
                if self.live_call and want not in (None, "latin") and script_of(out) == "latin" and not relang:
                    # One garbled word ("Búsquela") must not make her answer a Marathi caller in Spanish
                    relang, spoken = True, []
                    self.history.pop()
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        f"(system: not said yet. Say your reply in {LANGS[self.lang]} only.)")]))
                    continue
                if self._booking_pending(self.turn) and not self._pending_time_spoken(out):
                    # The read-back left out the time (e.g. only checked the name). The caller's "yes"
                    # would then book a time they never heard, so say it properly first.
                    if not reread:
                        reread, spoken = True, []
                        self.history.pop()
                        self.history.append(types.Content(role="user", parts=[types.Part(text=
                            "(system: not said yet. In one short question in the caller's language, read back the name, "
                            "service, day AND time together, time in digits, and ask if everything is right.)")]))
                        continue
                    self.pending = None
                return out
            parts = []
            for c in calls:
                if c.name in self.SIDE_EFFECTS:
                    self.acting = True
                result = await self._run_tool(c.name, dict(c.args or {}))
                parts.append(types.Part.from_function_response(name=c.name, response=result))
            self.history.append(types.Content(role="user", parts=parts))
            if self.quick and not self.ended:      # the exact sentence is already known: no second Gemini call
                self.history.append(types.Content(role="model", parts=[types.Part(text=self.quick)]))
                return self.quick
            if self.ended and spoken:   # goodbye already said and call hung up: done, no extra Gemini call
                return self._merge(spoken)
        return "Sorry, one moment please."
