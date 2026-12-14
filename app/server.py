"""Twilio Conversation Relay server. Twilio does speech-to-text and text-to-speech;
we exchange text over a WebSocket and switch languages mid-call."""
from __future__ import annotations
import json, os
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, Response
from dotenv import load_dotenv
from .agent import Agent
from .booking import AppointmentBook
from .prompt import LANGS
from datetime import datetime
from pydantic import BaseModel
from .booking import TZ
from .owner import cancellation_notices, delay_notices

BUSINESS = os.getenv('BUSINESS_NAME', 'Sunrise Dental Clinic')

load_dotenv()
app = FastAPI(title="Daijobu")
book = AppointmentBook(os.getenv("DB_PATH", "bookings.db"))
GREETING = "Hello! Thanks for calling. I'm Daijobu, the clinic's assistant. You can speak in any language you like. How can I help?"


@app.api_route("/twiml", methods=["GET", "POST"])
async def twiml(request: Request):
    host = os.getenv("PUBLIC_HOST") or request.headers["host"]
    langs = "".join(f'<Language code="{c}" ttsProvider="Google" transcriptionProvider="Google"/>' for c in LANGS)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?><Response><Connect>
<ConversationRelay url="wss://{host}/ws" language="en-IN" ttsProvider="Google" transcriptionProvider="Google"
 interruptible="true" welcomeGreeting="{GREETING}">{langs}</ConversationRelay></Connect></Response>"""
    return Response(xml, media_type="text/xml")


@app.websocket("/ws")
async def ws(socket: WebSocket):
    await socket.accept()
    agent = None

    async def switch(code):
        await socket.send_text(json.dumps({"type": "language", "ttsLanguage": code, "transcriptionLanguage": code}))

    while True:
        try:
            msg = json.loads(await socket.receive_text())
        except Exception:
            break
        if msg["type"] == "setup":
            agent = Agent(book, caller=msg.get("from", "unknown"), on_language=switch)
        elif msg["type"] == "prompt" and agent:
            text = await agent.reply(msg["voicePrompt"])
            await socket.send_text(json.dumps({"type": "text", "token": text, "last": True}))
            if agent.ended:
                await socket.send_text(json.dumps({"type": "end"}))
        # "interrupt" messages: Twilio already stopped speaking; nothing else needed for v1.


@app.get("/", response_class=HTMLResponse)
async def dashboard():
    rows = "".join(f"<tr><td>{n}</td><td>{p}</td><td>{s}</td><td>{t}</td><td>{l}</td></tr>" for n, p, s, t, l in book.all())
    return f"<h1>Daijobu bookings</h1><table border=1 cellpadding=6><tr><th>Name</th><th>Phone</th><th>Service</th><th>Time</th><th>Language</th></tr>{rows}</table>"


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
