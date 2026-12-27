"""Twilio Conversation Relay server. Twilio does speech-to-text and text-to-speech;
we exchange text over a WebSocket and switch languages mid-call."""
from __future__ import annotations
import asyncio, contextlib, json, logging, os, re, secrets, time, urllib.request
from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from dotenv import load_dotenv
from .agent import Agent
from .booking import AppointmentBook
from .prompt import CALL_LANGS
from datetime import datetime, timedelta
from html import escape as html_escape
from urllib.parse import parse_qsl
from .booking import TZ
from . import outcall, speech, whatsapp
from .owner import HELP, OwnerDesk, lang_name

BUSINESS = os.getenv('BUSINESS_NAME', 'Sunrise Dental Clinic')

load_dotenv()


async def keep_awake(url: str, every: int = 600):
    """A free Render server sleeps after 15 minutes without visitors, and a sleeping server can't answer the phone."""
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(lambda: urllib.request.urlopen(f"{url}/health", timeout=20).read())
        except Exception as e:
            print(f"KEEP AWAKE: {type(e).__name__}: {str(e)[:100]}", flush=True)


@contextlib.asynccontextmanager
async def lifespan(_):
    url = os.getenv("RENDER_EXTERNAL_URL", "")       # only set on Render
    task = asyncio.create_task(keep_awake(url)) if url else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Daijobu", lifespan=lifespan)


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    return {"ok": True}


book = AppointmentBook(os.getenv("DB_PATH", "bookings.db"))

_background = set()        # keeps references, so Python doesn't drop a task halfway


def background(coro):
    t = asyncio.get_running_loop().create_task(coro)
    _background.add(t)
    t.add_done_callback(_background.discard)


CHAT: list[dict] = []           # the owner's conversation, shown on /owner
OWNER_PAGES: set = set()        # open /owner pages
TICKETS: dict[str, float] = {}  # given to a page that passed the password; the live connection must show one
_busy = False


def _chat_add(who: str, text: str):
    CHAT.append({"who": who, "text": text, "at": datetime.now(TZ).strftime("%-I:%M %p")})
    del CHAT[:-200]
    owner_refresh()


async def _to_owner(text: str):
    _chat_add("daijobu", text)
    log(f"TO OWNER: {text[:120]!r}")
    if whatsapp.ready():                       # optional: the same message on WhatsApp
        background(whatsapp.send(whatsapp.owner_number(), text))


async def _to_customer(booking: dict, text: str) -> str:
    if whatsapp.ready():
        return await whatsapp.to_customer(booking, text)
    return "message ready, not sent because no messaging service is connected yet"


desk = OwnerDesk(book, _to_owner, _to_customer)


def tell_owner(kind: str, details: dict):
    """A caller booked, cancelled or needs a callback. Runs beside the call and never slows it down."""
    background(desk.news(kind, details))


def owner_state() -> dict:
    now = datetime.now(TZ)
    rows = [{"start": b["start"], "time": datetime.fromisoformat(b["start"]).strftime("%-I:%M %p"), "name": b["name"],
             "detail": f"{b['service']} · {lang_name(b['lang'])}", "shut": False} for b in book.upcoming_between(now, now + timedelta(days=60))]
    booked = len(rows)
    for s, e, reason in book.blocks_after(now):
        a, z = datetime.fromisoformat(s), datetime.fromisoformat(e)
        whole = z - a >= timedelta(hours=23)
        rows.append({"start": s, "time": "All day" if whole else a.strftime("%-I:%M %p"), "name": "Closed" if whole else f"Closed until {z.strftime('%-I:%M %p')}",
                     "detail": reason[:1].upper() + reason[1:], "shut": True})
    days: dict = {}
    for r in sorted(rows, key=lambda r: r["start"]):
        days.setdefault(datetime.fromisoformat(r["start"]).strftime("%A %-d %B"), []).append(r)
    return {"business": BUSINESS, "chat": CHAT[-80:], "pending": bool(desk.pending), "choices": desk.choices, "busy": _busy, "booked": booked,
            "callbacks": len(book.open_callbacks()), "days": [{"label": d, "rows": r} for d, r in days.items()]}


def owner_refresh():
    for q in list(OWNER_PAGES):
        q.put_nowait(1)


book.on_event = tell_owner


class HideHookKey(logging.Filter):
    """Keep the secret webhook address out of the terminal (and out of screenshots)."""
    def filter(self, record):
        if isinstance(record.args, tuple):
            record.args = tuple("/whatsapp/***" if isinstance(a, str) and a.startswith("/whatsapp/") else a for a in record.args)
        return True


logging.getLogger("uvicorn.access").addFilter(HideHookKey())


def owner_only(cred: HTTPBasicCredentials = Depends(HTTPBasic())):
    """The owner's pages hold customers' names and numbers. Any user name works; the password is OWNER_PASSWORD."""
    want = os.getenv("OWNER_PASSWORD", "")
    if not want:
        raise HTTPException(503, "Set OWNER_PASSWORD in .env first (python scripts/set_owner_password.py)")
    if not secrets.compare_digest(cred.password.encode(), want.encode()):
        raise HTTPException(401, "Wrong password", headers={"WWW-Authenticate": "Basic"})


GREETING = "Hello! Thanks for calling. I'm Daijobu, the clinic's assistant. You can speak in any language you like. How can I help?"



# Deepgram nova-3 "multi" hears these languages at once and tells us which one it heard.
# Marathi isn't on Deepgram's list, but "multi" writes it down well enough (same script as Hindi) and
# app/langid.py tells the two apart. The Marathi-only engine often returned nothing for up to a minute
# on our calls, and it can't hear callers who mix in Hindi or English.
MULTI = {"en", "es", "fr", "de", "hi", "ru", "pt", "ja", "it", "nl", "mr"}
HINTS = os.getenv("CALL_HINTS", "Daijobu,Sunrise Dental,Karnsinh,Desai,Rahul,Sharma,Abhishek,María López,check-up,Sunday,रविवार,सोमवार,Marathi,मराठी,Hindi,हिंदी,रद्द,सव्वीस,3 PM")

# Speech recognition per language, from Twilio's Conversation Relay defaults table.
# Deepgram added its own models for these during 2026. Twilio's table still lists Google for them, so we ask for
# Deepgram during the call: if Twilio says no, the call goes on with the old engine and we don't ask again.
OWN_MODEL = set(os.getenv("DEEPGRAM_OWN_MODEL", "hi,mr,kn,ml").split(","))
GOOGLE_LONG = {"kn-IN", "ml-IN", "mr-IN"}
NOVA2 = {"th-TH"}


# Google's most natural voices (Chirp 3 HD). One voice name in all three languages, so Daijobu sounds like the
# same person after a switch. Without this Twilio uses its default (for Marathi: the robotic "Standard-A").
# Other female names to try: Kore, Leda, Sulafat, Achernar. CALL_VOICE=off goes back to the defaults.
CALL_VOICE = os.getenv("CALL_VOICE", "Aoede")
HD_LANGS = {"en-IN", "hi-IN", "mr-IN"}


def _voice(c):
    return f' voice="{c}-Chirp3-HD-{CALL_VOICE}"' if c in HD_LANGS and CALL_VOICE.lower() != "off" else ""


def _lang_tag(c):
    if c in GOOGLE_LONG:
        stt = 'transcriptionProvider="Google" speechModel="long"'
    elif c in NOVA2:
        stt = 'transcriptionProvider="Deepgram" speechModel="nova-2-general"'
    else:
        stt = 'transcriptionProvider="Deepgram" speechModel="nova-3-general"'
    return f'<Language code="{c}" ttsProvider="Google"{_voice(c)} {stt}/>'


@app.api_route("/twiml", methods=["GET", "POST"])
async def twiml(request: Request):
    host = outcall.public_host() or request.headers["host"]
    form = dict(parse_qsl((await request.body())[:20000].decode("utf-8", "replace")))
    view = form.get("view", "")          # the call page's own code: it comes back to us in the "setup" message
    if form.get("CallSid"):
        who = form.get("To") if form.get("Direction", "").startswith("outbound") else form.get("From")
        if not book.allow_call(who or "unknown", MAX_CALLS_PER_DAY, MAX_CALLS_PER_NUMBER):
            log("(call refused: today's limit is reached)")
            return Response("<Response><Say>Thank you for calling. Our demo line has reached its limit for today. Please try again tomorrow.</Say><Hangup/></Response>", media_type="text/xml")
    job = outcall.JOBS.get(request.query_params.get("job", ""))
    if request.query_params.get("job") and not job:
        return Response("<Response><Hangup/></Response>", media_type="text/xml")
    if job:                              # we are calling a customer for the owner
        return Response(relay_xml(host, "", code=job.lang, greeting=job.opening, job=job.id), media_type="text/xml")
    return Response(relay_xml(host, view), media_type="text/xml")


@app.post("/outcall-status")
async def outcall_status(request: Request):
    """Twilio tells us how a call to a customer ended; the owner gets one clear sentence."""
    job = outcall.JOBS.get(request.query_params.get("job", ""))
    if job:
        form = dict(parse_qsl((await request.body())[:20000].decode("utf-8", "replace")))
        status = form.get("CallStatus", "")
        log(f"(call to the customer ended: {status})")
        text = outcall.finish(job, status, book)
        if text:
            background(desk.to_owner(text))
        owner_refresh()
    return Response(status_code=204)


def relay_xml(host: str, view: str, tries: int = 0, code: str = "en-IN", greeting: str = GREETING, job: str = "") -> str:
    langs = "".join(_lang_tag(c) for c in CALL_LANGS)
    view = view if VIEW.fullmatch(view) else ""
    param = (f'<Parameter name="view" value="{view}"/>' if view else "") + ('<Parameter name="resume" value="1"/>' if tries else "") + (f'<Parameter name="job" value="{job}"/>' if job else "")
    xml = f"""<?xml version="1.0" encoding="UTF-8"?><Response><Connect action="https://{host}/relay-ended?tries={tries}&amp;view={view}">
<ConversationRelay url="wss://{host}/ws" ttsLanguage="{code}" ttsProvider="Google"{_voice(code)} transcriptionLanguage="multi" transcriptionProvider="Deepgram" speechModel="nova-3-general"
 hints="{HINTS}" interruptible="true" partialPrompts="true" welcomeGreeting="{html_escape(speech.for_voice(greeting))}">{langs}{param}</ConversationRelay></Connect></Response>"""
    return xml


# When speech recognition or the voice breaks, Twilio ends the session, and without an answer here the whole call
# (26 December: "Deepgram connection attempt timed out after 2s"). We connect the same call again and she goes on.
SAVED: dict = {}        # CallSid -> (time, agent, view): what she knew in that call
MAX_RETRIES = 2
WELCOME_BACK = {"en": "Sorry, the line dropped for a moment. Could you say that again?", "hi": "माफ़ कीजिए, लाइन एक पल के लिए कट गई थी। क्या आप फिर से बोलेंगे?",
    "mr": "माफ करा, लाईन क्षणभर कट झाली होती. पुन्हा सांगाल का?", "es": "Perdone, se ha cortado un momento. ¿Puede repetirlo?",
    "fr": "Pardon, la ligne a coupé un instant. Pouvez-vous répéter ?", "de": "Entschuldigung, die Leitung war kurz weg. Können Sie das wiederholen?",
    "ja": "申し訳ありません、一瞬途切れました。もう一度お願いできますか？"}


@app.post("/relay-ended")
async def relay_ended(request: Request):
    form = dict(parse_qsl((await request.body())[:20000].decode("utf-8", "replace")))
    code, tries = form.get("ErrorCode", ""), request.query_params.get("tries", "0")
    tries = int(tries) if tries.isdigit() else MAX_RETRIES
    _, agent, _ = SAVED.get(form.get("CallSid", ""), (0, None, ""))
    broke = bool(code) or form.get("SessionStatus") == "failed"
    if not broke or form.get("SessionStatus") == "completed" or code == "64104" or (agent and agent.ended):
        SAVED.pop(form.get("CallSid", ""), None)
        return Response("<Response><Hangup/></Response>", media_type="text/xml")
    log(f"   CALL BROKE ({code} {form.get('ErrorMessage', '')[:120]}): " + ("connecting again" if tries < MAX_RETRIES else "giving up"))
    if tries >= MAX_RETRIES:
        return Response("<Response><Say>Sorry, we have a problem with the line. Please call again in a few minutes.</Say><Hangup/></Response>", media_type="text/xml")
    host = outcall.public_host() or request.headers["host"]
    lang = getattr(agent, "lang", "en-IN")
    return Response(relay_xml(host, request.query_params.get("view", ""), tries + 1, lang, phrase(WELCOME_BACK, agent) if agent else GREETING), media_type="text/xml")


WAIT_AFTER = 4    # seconds of silence before Daijobu says "one moment"
ONE_MOMENT = {"en": "One moment, please.", "hi": "एक पल रुकिए।", "mr": "एक क्षण थांबा.", "es": "Un momento, por favor.",
    "fr": "Un instant, s'il vous plaît.", "de": "Einen Moment, bitte.", "ja": "少々お待ちください。", "pt": "Um momento, por favor.",
    "it": "Un momento, per favore.", "nl": "Een ogenblik, alstublieft.", "pl": "Chwileczkę, proszę.", "ru": "Одну минуту, пожалуйста.",
    "tr": "Bir dakika, lütfen.", "id": "Mohon tunggu sebentar.", "ko": "잠시만 기다려 주세요."}
TROUBLE = {"en": "Sorry, I'm having a little trouble. Could you say that once more?", "hi": "माफ़ कीजिए, थोड़ी दिक्कत आ रही है। क्या आप एक बार फिर बोलेंगे?",
    "mr": "माफ करा, थोडी अडचण येत आहे. कृपया पुन्हा सांगाल का?", "es": "Perdone, tengo un pequeño problema. ¿Puede repetirlo, por favor?",
    "ja": "申し訳ありません。もう一度おっしゃっていただけますか？"}


STILL_THERE = {"en": "Sorry, I didn't hear anything. Could you say that again?", "hi": "माफ़ कीजिए, मुझे कुछ सुनाई नहीं दिया। क्या आप फिर से बोलेंगे?",
    "mr": "माफ करा, मला काही ऐकू आलं नाही. पुन्हा सांगाल का?", "es": "Perdone, no le he oído. ¿Puede repetirlo, por favor?",
    "fr": "Pardon, je n'ai rien entendu. Pouvez-vous répéter ?", "de": "Entschuldigung, ich habe nichts gehört. Können Sie das wiederholen?",
    "ja": "申し訳ありません、聞こえませんでした。もう一度お願いできますか？"}
QUIET_AFTER = 12   # seconds without hearing the caller (after Daijobu finished speaking) before she asks again


def phrase(table: dict, agent) -> str:
    return table.get(getattr(agent, "lang", "en").split("-")[0], table["en"])


VIEW = re.compile(r"[0-9a-f]{32}")
WATCHERS: dict[str, set] = {}   # a call page's own random code -> its live connections


def emit_to(view: str, event: dict):
    """Only the page that started a call sees that call. Everyone else sees nothing."""
    for q in list(WATCHERS.get(view, ())):
        q.put_nowait(event)


@app.websocket("/events")
async def events(socket: WebSocket):
    await socket.accept()
    q: asyncio.Queue = asyncio.Queue()
    view = ""
    try:
        view = str(json.loads(await asyncio.wait_for(socket.receive_text(), 10)).get("view", ""))
        if not VIEW.fullmatch(view):
            return await socket.close(4400)
        WATCHERS.setdefault(view, set()).add(q)
        while True:
            await socket.send_text(json.dumps(await q.get(), ensure_ascii=False))
    except (Exception, asyncio.CancelledError):      # page closed, or Ctrl+C
        pass
    finally:
        WATCHERS.get(view, set()).discard(q)
        if not WATCHERS.get(view):
            WATCHERS.pop(view, None)


def log(line):
    stamp = time.strftime("%H:%M:%S")
    print(f"{stamp}  {line}", flush=True)
    with open("calls.log", "a", encoding="utf-8") as f:
        f.write(f"{stamp}  {line}\n")


@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    agent = None
    view = ""

    def emit(event: dict):
        emit_to(view, event)

    async def switch(code):
        if code not in CALL_LANGS:   # Twilio can't do speech-to-text for it; keep the current call language
            return
        stt = "multi" if code.split("-")[0] in MULTI else code
        log(f"switch -> voice {code}, hearing {stt}")
        emit({"type": "switch", "lang": code})
        await socket.send_text(json.dumps({"type": "language", "ttsLanguage": code, "transcriptionLanguage": stt}))
        engine.update(base="", fallback=stt, at=0.0)
        base = code.split("-")[0]
        if base in OWN_MODEL and not resumed:       # after a break we stay on the engine that works
            log(f"   listening with Deepgram's own {base} model")
            engine.update(base=base, at=time.monotonic())
            await socket.send_text(json.dumps({"type": "language", "transcriptionLanguage": code, "transcriptionProvider": "Deepgram", "speechModel": "nova-3-general"}))

    async def old_engine(why: str):
        """Listen again with the engine we used before."""
        log(f"   {why}: listening with {engine['fallback']} again")
        engine.update(base="", at=0.0)
        await socket.send_text(json.dumps({"type": "language", "transcriptionLanguage": engine["fallback"], "transcriptionProvider": "Deepgram", "speechModel": "nova-3-general"}
                                          if engine["fallback"] == "multi" else {"type": "language", "transcriptionLanguage": engine["fallback"]}))

    resumed = broke = False
    engine = {"base": "", "fallback": "multi", "at": 0.0}      # which special model is listening, and since when

    task = None        # the reply being prepared right now
    snap = None        # agent state from before that reply (to roll back if dropped)
    heard_text = ""    # what the caller said for that reply

    quiet = None         # timer: the caller may be talking while speech-to-text returns nothing
    asked_again = 0

    talking = 0.0        # when we last heard the caller in the middle of a sentence; 0 = they finished

    async def say(text: str, preemptible=False):
        await socket.send_text(json.dumps({"type": "text", "token": speech.for_voice(text), "last": True, "preemptible": preemptible}))

    async def let_them_finish():
        """Don't start a sentence while the caller is speaking: it would be cut off after one word."""
        end = time.monotonic() + 3
        while talking and time.monotonic() - talking < 1.2 and time.monotonic() < end:
            await asyncio.sleep(0.05)

    async def check_quiet(spoken: str):
        nonlocal asked_again
        await asyncio.sleep(len(spoken) / 11 + QUIET_AFTER)     # about 11 characters a second when spoken
        asked_again += 1
        base = getattr(agent, "lang", "en").split("-")[0]
        if engine["base"]:
            await old_engine("heard nothing")
        elif base not in MULTI:                                   # this engine may be stuck: listen with the other one
            await socket.send_text(json.dumps({"type": "language", "transcriptionLanguage": "multi"}))
        text = phrase(STILL_THERE, agent)
        log(f"(heard nothing: asked the caller again) {text}")
        emit({"type": "agent", "text": text, "lang": getattr(agent, "lang", ""), "latency": None, "tools": []})
        await say(text, preemptible=True)       # if the answer comes after all, it replaces this
        if asked_again < 2:
            wait_for_caller(text)
        elif getattr(agent, "job", None):        # voicemail or nobody there: don't pay for five minutes of silence
            await asyncio.sleep(8)
            await socket.send_text(json.dumps({"type": "end"}))

    def wait_for_caller(spoken: str):
        nonlocal quiet
        stop_waiting()
        quiet = asyncio.create_task(check_quiet(spoken))

    def stop_waiting():
        if quiet and quiet is not asyncio.current_task():
            quiet.cancel()

    async def say_wait():
        await asyncio.sleep(WAIT_AFTER)
        log("(slow reply: asked the caller to wait)")
        await say(phrase(ONE_MOMENT, agent))

    async def answer(text: str):
        log_ = getattr(agent, "tool_log", [])
        t0, n0 = time.monotonic(), len(log_)
        before = {(r[3], r[0]) for r in book.all() if (r[5] or "booked") == "booked"}
        waiting = asyncio.create_task(say_wait())
        try:
            out = await agent.reply(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:           # every model failed: say so instead of going silent
            log(f"REPLY FAILED: {type(e).__name__}: {str(e)[:160]}")
            out = phrase(TROUBLE, agent)
            if snap is not None and not getattr(agent, "acting", False):
                agent.restore(snap)      # forget the half-finished turn, so the next one starts clean
        finally:
            waiting.cancel()
        await let_them_finish()
        tools = ", ".join(log_[n0:])
        emit({"type": "agent", "text": out, "lang": getattr(agent, "lang", ""), "latency": round(time.monotonic() - t0, 1), "tools": log_[n0:]})
        for r in book.all():
            if (r[5] or "booked") == "booked" and (r[3], r[0]) not in before:
                emit({"type": "booked", "name": r[0], "service": r[2], "start": str(r[3]), "lang": r[4]})
        log(f"AGENT ({time.monotonic()-t0:.1f}s) [{tools}]: {out}")
        await say(out)
        if agent.ended:
            await socket.send_text(json.dumps({"type": "end"}))
        else:
            wait_for_caller(out)

    async def start(text: str):
        nonlocal task, snap, heard_text
        if task and not task.done():
            if agent.acting:          # already booked/cancelled: let it finish, then answer
                await task
            else:                     # still just thinking: drop it and answer both parts together
                task.cancel()
                try: await task
                except asyncio.CancelledError: pass
                agent.restore(snap)
                text = f"{heard_text} {text}"
        snap, heard_text = agent.snapshot(), text
        task = asyncio.create_task(answer(text))

    async def time_limit():
        await asyncio.sleep(MAX_CALL_SECONDS)
        try:
            await socket.send_text(json.dumps({"type": "text", "token": "Our time is up for this demo call. Thank you, goodbye!", "last": True}))
            await asyncio.sleep(4)
            await socket.send_text(json.dumps({"type": "end"}))
        except Exception:
            pass
    limiter = asyncio.create_task(time_limit())

    while True:
        try:
            msg = json.loads(await socket.receive_text())
        except Exception:
            break
        if msg["type"] == "setup":
            custom, sid = msg.get("customParameters") or {}, str(msg.get("callSid", ""))
            view = str(custom.get("view", ""))
            for k in [k for k, v in SAVED.items() if time.monotonic() - v[0] > 900]:
                SAVED.pop(k)
            _, old, old_view = SAVED.get(sid, (0, None, ""))
            resumed = bool(custom.get("resume"))
            if resumed and old:
                log("--- same call, connected again ---")
                agent, view = old, old_view
                agent.on_language = switch
                text = phrase(WELCOME_BACK, agent)
                emit({"type": "agent", "text": text, "lang": agent.lang, "latency": None, "tools": []})
                if agent.lang.split("-")[0] not in MULTI:
                    engine["fallback"] = agent.lang
                    await socket.send_text(json.dumps({"type": "language", "transcriptionLanguage": agent.lang}))
                wait_for_caller(text)
                continue
            log("--- call started ---")
            emit({"type": "start", "greeting": GREETING})
            # When Daijobu calls somebody, "from" is our own number and the customer is in "to"
            who = msg.get("to") if str(msg.get("direction", "")).startswith("outbound") else msg.get("from")
            agent = Agent(book, caller=who or "unknown", on_language=switch)
            if hasattr(agent, "live_call"):
                agent.live_call = True
                agent.on_tool = lambda n, a, r: log(f"   TOOL {n} {a.get('day', '')} {a.get('time', '')} -> "
                                                    + str({k: v for k, v in r.items() if k not in ("instruction", "free_slots_that_day")})[:170])
            job = outcall.JOBS.get(str(custom.get("job", "")))
            if job and job.phase == "who" and not job.closed:
                log(f"(calling a customer for the owner, in {lang_name(job.lang)}) {job.opening}")
                agent.begin_outcall(job)
                if job.lang != "en-IN":
                    await switch(job.lang)
                wait_for_caller(job.opening)
            if sid:
                SAVED[sid] = (time.monotonic(), agent, view)
        elif msg["type"] == "prompt" and agent and msg.get("last") is False:
            talking = time.monotonic()           # a piece of a sentence: the caller is speaking right now
            wait_for_caller("")
        elif msg["type"] == "prompt" and agent:
            talking, broke = 0.0, False
            log(f"CALLER [{msg.get('lang', '?')}]: {msg['voicePrompt']}")
            emit({"type": "caller", "text": msg["voicePrompt"], "lang": msg.get("lang", "")})
            stop_waiting()
            asked_again = 0
            await start(msg["voicePrompt"])
        elif msg["type"] == "error":
            log(f"TWILIO ERROR: {msg}")
            broke = True
            if engine["base"]:
                if not re.search(r"time|connect|provider", str(msg.get("description", "")), re.I):      # refused, not just a bad moment
                    OWN_MODEL.discard(engine["base"])
                try:
                    await old_engine("the special model failed")
                except Exception:      # already closed: /relay-ended brings the call back
                    pass
        elif msg["type"] == "interrupt" and agent:
            log(f"(caller interrupted after: {msg.get('utteranceUntilInterrupt', '')!r})")
            # Twilio already stopped the voice; remember only what the caller heard.
            agent.heard(msg.get("utteranceUntilInterrupt", ""))
            wait_for_caller("")
    if task and not task.done():
        task.cancel()
        if snap is not None and agent and not getattr(agent, "acting", False):
            agent.restore(snap)
    limiter.cancel()
    stop_waiting()
    if not broke:
        emit({"type": "end"})


@app.get("/bookings", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
async def dashboard():
    import html
    rows = "".join(
        "<tr class='{}'><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(r[5] or "booked"), *(html.escape(str(x or "")) for x in (r[0], r[1], r[2], str(r[3]).replace("T", " ")[:16], r[4], r[5] or "booked")))
        for r in book.all())
    calls = "".join("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
        html.escape(("🚨 " if urgent else "") + (name or "Caller")), html.escape(phone or ""), html.escape(reason or ""), html.escape(lang or ""))
        for phone, name, reason, urgent, lang, _ in book.open_callbacks())
    return f"""<!doctype html><meta charset=utf-8><title>Daijobu bookings</title>
<style>body{{font-family:system-ui;background:#f4f3ff;margin:40px;color:#1e1b4b}}h1{{color:#4338CA}}
table{{border-collapse:collapse;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 4px 20px #4338ca22}}
th,td{{padding:10px 16px;text-align:left;border-bottom:1px solid #eee}}th{{background:#4338CA;color:#fff}}
tr[class^=cancelled] td{{color:#999;text-decoration:line-through}}</style>
<h1>Daijobu 大丈夫 · Sunrise Dental Clinic bookings</h1>
<table><tr><th>Name</th><th>Phone</th><th>Service</th><th>Time</th><th>Language</th><th>Status</th></tr>{rows or "<tr><td colspan=6>No bookings yet</td></tr>"}</table>
<h2>Waiting for a call back</h2>
<table><tr><th>Name</th><th>Phone</th><th>Reason</th><th>Language</th></tr>{calls or "<tr><td colspan=4>Nobody</td></tr>"}</table>"""


MAX_CALLS_PER_DAY = int(os.getenv("MAX_CALLS_PER_DAY", "40"))
MAX_CALLS_PER_NUMBER = int(os.getenv("MAX_CALLS_PER_NUMBER", "8"))
MAX_CALL_SECONDS = int(os.getenv("MAX_CALL_SECONDS", "300"))   # protects the Twilio credit


@app.get("/token")
async def token():
    """Short-lived pass that lets a browser place a call to Daijobu (Twilio Voice JS SDK)."""
    from twilio.jwt.access_token import AccessToken
    from twilio.jwt.access_token.grants import VoiceGrant
    need = ["TWILIO_ACCOUNT_SID", "TWILIO_API_KEY", "TWILIO_API_SECRET", "TWIML_APP_SID"]
    missing = [k for k in need if not os.getenv(k)]
    if missing:
        return Response(json.dumps({"error": f"missing in .env: {', '.join(missing)}"}), status_code=503, media_type="application/json")
    t = AccessToken(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_API_KEY"], os.environ["TWILIO_API_SECRET"],
                    identity=f"web-{secrets.token_hex(3)}", ttl=600)
    t.add_grant(VoiceGrant(outgoing_application_sid=os.environ["TWIML_APP_SID"], incoming_allow=False))
    return {"token": t.to_jwt()}


@app.get("/")
@app.get("/phone")
async def phone_page():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "live.html"))


@app.get("/phone-simple")
async def phone_simple():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "phone.html"))


@app.get("/call")
async def call_page():
    return FileResponse(os.path.join(os.path.dirname(__file__), "static", "call.html"))


_seen: list[str] = []       # Twilio may deliver the same message twice


@app.post("/whatsapp/{key}")
async def whatsapp_in(key: str, request: Request):
    """A WhatsApp message arrived. Twilio knows the secret address; only the owner's number is obeyed."""
    want = os.getenv("WHATSAPP_HOOK_KEY", "")
    if not want or not secrets.compare_digest(key.encode(), want.encode()):
        raise HTTPException(404)
    form = dict(parse_qsl((await request.body())[:20000].decode("utf-8", "replace")))
    sender, text, sid = str(form.get("From", "")), str(form.get("Body", "")).strip()[:500], str(form.get("MessageSid", ""))
    if sid and sid in _seen:
        return Response("<Response/>", media_type="text/xml")
    _seen.append(sid)
    del _seen[:-200]
    if sender != f"whatsapp:{whatsapp.owner_number()}":
        log("WHATSAPP from someone who is not the owner: sent the standard answer")
        return Response(f"<Response><Message>Thank you for your message. To book or change an appointment at {html_escape(BUSINESS)}, please call us.</Message></Response>",
                        media_type="text/xml")
    log(f"WHATSAPP from owner: {text!r}")
    if text:
        _chat_add("owner", text)
        background(_answer_owner(text))        # answer Twilio at once; the reply follows as its own message
    return Response("<Response/>", media_type="text/xml")


async def _answer_owner(text: str):
    global _busy
    async with _owner_lock:                    # one message at a time, in order
        _busy = True
        owner_refresh()
        try:
            await desk.receive(text)
        except Exception as e:
            log(f"OWNER MESSAGE FAILED: {type(e).__name__}: {str(e)[:160]}")
            await _to_owner("Sorry, something went wrong. Please write 'list today' to check your bookings before you try again.")
        finally:
            _busy = False
            owner_refresh()


_owner_lock = asyncio.Lock()


@app.get("/owner", response_class=HTMLResponse, dependencies=[Depends(owner_only)])
async def owner_page():
    """The owner's chat with Daijobu, and the schedule beside it."""
    now = time.monotonic()
    for t in [t for t, end in TICKETS.items() if end < now]:
        del TICKETS[t]
    ticket = secrets.token_urlsafe(24)
    TICKETS[ticket] = now + 12 * 3600
    if not CHAT:
        _chat_add("daijobu", "Hello! I'll write here when a caller books, cancels or needs you.\n\n" + HELP)
    with open(os.path.join(os.path.dirname(__file__), "static", "owner.html"), encoding="utf-8") as f:
        return HTMLResponse(f.read().replace("__TICKET__", ticket), headers={"Cache-Control": "no-store"})


@app.websocket("/owner/live")
async def owner_live(socket: WebSocket):
    await socket.accept()
    try:
        ticket = str(json.loads(await asyncio.wait_for(socket.receive_text(), 10)).get("ticket", ""))
    except Exception:
        return await socket.close(4400)
    if TICKETS.get(ticket, 0) < time.monotonic():
        return await socket.close(4401)
    q: asyncio.Queue = asyncio.Queue()
    OWNER_PAGES.add(q)

    async def show():
        while True:
            await socket.send_text(json.dumps(owner_state(), ensure_ascii=False))
            await q.get()
            while not q.empty():
                q.get_nowait()
    showing = asyncio.create_task(show())
    try:
        while True:
            text = str(json.loads(await socket.receive_text()).get("text", "")).strip()[:500]
            if text:
                _chat_add("owner", text)
                log(f"FROM OWNER: {text!r}")
                background(_answer_owner(text))
    except (Exception, asyncio.CancelledError):
        pass
    finally:
        OWNER_PAGES.discard(q)
        showing.cancel()


@app.post("/call-quality/{view}")
async def call_quality(view: str, request: Request):
    """The call page tells us when the internet connection is poor, so a broken voice is not blamed on the code."""
    name = (await request.body())[:60].decode("utf-8", "replace")
    if view in WATCHERS and re.fullmatch(r"[a-z\-]{3,40}( ok)?", name):
        log(f"   CONNECTION: {name}")
    return Response(status_code=204)
