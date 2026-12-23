"""Twilio Conversation Relay server. Twilio does speech-to-text and text-to-speech;
we exchange text over a WebSocket and switch languages mid-call."""
from __future__ import annotations
import asyncio, json, os, time
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, Response
from dotenv import load_dotenv
from .agent import Agent
from .booking import AppointmentBook
from .prompt import CALL_LANGS
from datetime import datetime
from pydantic import BaseModel
from .booking import TZ
from .owner import cancellation_notices, delay_notices

BUSINESS = os.getenv('BUSINESS_NAME', 'Sunrise Dental Clinic')

load_dotenv()
app = FastAPI(title="Daijobu")
book = AppointmentBook(os.getenv("DB_PATH", "bookings.db"))
GREETING = "Hello! Thanks for calling. I'm Daijobu, the clinic's assistant. You can speak in any language you like. How can I help?"



# Deepgram nova-3 "multi" hears these languages at once and tells us which one it heard.
# Marathi isn't on Deepgram's list, but "multi" writes it down well enough (same script as Hindi) and
# app/langid.py tells the two apart. The Marathi-only engine often returned nothing for up to a minute
# on our calls, and it can't hear callers who mix in Hindi or English.
MULTI = {"en", "es", "fr", "de", "hi", "ru", "pt", "ja", "it", "nl", "mr"}
HINTS = os.getenv("CALL_HINTS", "Daijobu,Sunrise Dental,Karnsinh,Desai,Rahul,Sharma,Abhishek,María López,check-up,Sunday,रविवार,सोमवार,Marathi,मराठी,Hindi,हिंदी,रद्द,सव्वीस,3 PM")

# Speech recognition per language, from Twilio's Conversation Relay defaults table.
GOOGLE_LONG = {"kn-IN", "ml-IN", "mr-IN", "te-IN"}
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
    host = os.getenv("PUBLIC_HOST") or request.headers["host"]
    langs = "".join(_lang_tag(c) for c in CALL_LANGS)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?><Response><Connect>
<ConversationRelay url="wss://{host}/ws" ttsLanguage="en-IN" ttsProvider="Google"{_voice("en-IN")} transcriptionLanguage="multi" transcriptionProvider="Deepgram" speechModel="nova-3-general"
 hints="{HINTS}" interruptible="true" welcomeGreeting="{GREETING}">{langs}</ConversationRelay></Connect></Response>"""
    return Response(xml, media_type="text/xml")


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


WATCHERS: set = set()   # browser pages watching calls live (/events)


def emit(event: dict):
    for q in list(WATCHERS):
        q.put_nowait(event)


@app.websocket("/events")
async def events(socket: WebSocket):
    await socket.accept()
    q: asyncio.Queue = asyncio.Queue()
    WATCHERS.add(q)
    try:
        while True:
            await socket.send_text(json.dumps(await q.get(), ensure_ascii=False))
    except Exception:
        pass
    finally:
        WATCHERS.discard(q)


def log(line):
    stamp = time.strftime("%H:%M:%S")
    print(f"{stamp}  {line}", flush=True)
    with open("calls.log", "a", encoding="utf-8") as f:
        f.write(f"{stamp}  {line}\n")


@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    agent = None

    async def switch(code):
        if code not in CALL_LANGS:   # Twilio can't do speech-to-text for it; keep the current call language
            return
        stt = "multi" if code.split("-")[0] in MULTI else code
        log(f"switch -> voice {code}, hearing {stt}")
        emit({"type": "switch", "lang": code})
        await socket.send_text(json.dumps({"type": "language", "ttsLanguage": code, "transcriptionLanguage": stt}))

    task = None        # the reply being prepared right now
    snap = None        # agent state from before that reply (to roll back if dropped)
    heard_text = ""    # what the caller said for that reply

    quiet = None         # timer: the caller may be talking while speech-to-text returns nothing
    asked_again = 0

    async def check_quiet(spoken: str):
        nonlocal asked_again
        await asyncio.sleep(len(spoken) / 13 + QUIET_AFTER)     # about 13 characters a second when spoken
        asked_again += 1
        base = getattr(agent, "lang", "en").split("-")[0]
        if base not in MULTI:                                   # this engine may be stuck: listen with the other one
            await socket.send_text(json.dumps({"type": "language", "transcriptionLanguage": "multi"}))
        text = phrase(STILL_THERE, agent)
        log(f"(heard nothing: asked the caller again) {text}")
        emit({"type": "agent", "text": text, "lang": getattr(agent, "lang", ""), "latency": None, "tools": []})
        await socket.send_text(json.dumps({"type": "text", "token": text, "last": True}))
        if asked_again < 2:
            wait_for_caller(text)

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
        await socket.send_text(json.dumps({"type": "text", "token": phrase(ONE_MOMENT, agent), "last": True}))

    async def answer(text: str):
        log_ = getattr(agent, "tool_log", [])
        t0, n0 = time.monotonic(), len(log_)
        before = {r[3] for r in book.all() if (r[5] or "booked") == "booked"}
        waiting = asyncio.create_task(say_wait())
        try:
            out = await agent.reply(text)
        except asyncio.CancelledError:
            raise
        except Exception as e:           # every model failed: say so instead of going silent
            log(f"REPLY FAILED: {type(e).__name__}: {str(e)[:160]}")
            out = phrase(TROUBLE, agent)
        finally:
            waiting.cancel()
        tools = ", ".join(log_[n0:])
        emit({"type": "agent", "text": out, "lang": getattr(agent, "lang", ""), "latency": round(time.monotonic() - t0, 1), "tools": log_[n0:]})
        for r in book.all():
            if (r[5] or "booked") == "booked" and r[3] not in before:
                emit({"type": "booked", "name": r[0], "service": r[2], "start": str(r[3]), "lang": r[4]})
        log(f"AGENT ({time.monotonic()-t0:.1f}s) [{tools}]: {out}")
        await socket.send_text(json.dumps({"type": "text", "token": out, "last": True}))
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
            log("--- call started ---")
            emit({"type": "start", "greeting": GREETING})
            agent = Agent(book, caller=msg.get("from", "unknown"), on_language=switch)
            if hasattr(agent, "live_call"):
                agent.live_call = True
        elif msg["type"] == "prompt" and agent:
            log(f"CALLER [{msg.get('lang', '?')}]: {msg['voicePrompt']}")
            emit({"type": "caller", "text": msg["voicePrompt"], "lang": msg.get("lang", "")})
            stop_waiting()
            asked_again = 0
            await start(msg["voicePrompt"])
        elif msg["type"] == "error":
            log(f"TWILIO ERROR: {msg}")
        elif msg["type"] == "interrupt" and agent:
            log(f"(caller interrupted after: {msg.get('utteranceUntilInterrupt', '')!r})")
            # Twilio already stopped the voice; remember only what the caller heard.
            agent.heard(msg.get("utteranceUntilInterrupt", ""))
            wait_for_caller("")
    if task and not task.done():
        task.cancel()
    limiter.cancel()
    stop_waiting()
    emit({"type": "end"})


@app.get("/bookings", response_class=HTMLResponse)
async def dashboard():
    import html
    rows = "".join(
        "<tr class='{}'><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>".format(
            html.escape(r[5] or "booked"), *(html.escape(str(x or "")) for x in (r[0], r[1], r[2], str(r[3]).replace("T", " ")[:16], r[4], r[5] or "booked")))
        for r in book.all())
    return f"""<!doctype html><meta charset=utf-8><title>Daijobu bookings</title>
<style>body{{font-family:system-ui;background:#f4f3ff;margin:40px;color:#1e1b4b}}h1{{color:#4338CA}}
table{{border-collapse:collapse;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 4px 20px #4338ca22}}
th,td{{padding:10px 16px;text-align:left;border-bottom:1px solid #eee}}th{{background:#4338CA;color:#fff}}
tr.cancelled td{{color:#999;text-decoration:line-through}}</style>
<h1>Daijobu 大丈夫 · Sunrise Dental Clinic bookings</h1>
<table><tr><th>Name</th><th>Phone</th><th>Service</th><th>Time</th><th>Language</th><th>Status</th></tr>{rows or "<tr><td colspan=6>No bookings yet</td></tr>"}</table>"""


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
    import secrets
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


class Unavailable(BaseModel):
    start: str   # "2026-12-15T17:00"
    end: str     # "2026-12-15T19:00"
    reason: str  # "emergency surgery", "on leave", "public holiday"


class Late(BaseModel):
    minutes: int
    reason: str = "an emergency"


@app.post("/owner/unavailable")
async def owner_unavailable(u: Unavailable):
    """Owner blocks time off. Clashing bookings are cancelled and each customer gets an
    apology in their own language with the next free slots (SMS sending via Twilio comes next)."""
    s = datetime.fromisoformat(u.start).replace(tzinfo=TZ)
    e = datetime.fromisoformat(u.end).replace(tzinfo=TZ)
    affected = book.mark_unavailable(s, e, u.reason)
    return {"blocked": [u.start, u.end], "cancelled": len(affected),
            "notices": cancellation_notices(book, affected, u.reason, BUSINESS)}


@app.post("/owner/late")
async def owner_late(l: Late):
    """Owner is running late: tell the next few hours' customers to wait, in their language."""
    return {"notices": delay_notices(book, l.minutes, l.reason, BUSINESS)}
