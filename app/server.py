"""Twilio Conversation Relay server. Twilio does speech-to-text and text-to-speech;
we exchange text over a WebSocket and switch languages mid-call."""
from __future__ import annotations
import json, os
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import HTMLResponse, Response
from dotenv import load_dotenv
from .agent import Agent
from .booking import AppointmentBook
from .prompt import LANGS

load_dotenv()
app = FastAPI(title="Sahayak")
book = AppointmentBook(os.getenv("DB_PATH", "bookings.db"))
GREETING = "Namaste! Sahayak clinic mein aapka swagat hai. You can speak in any major language: Hindi, Marathi, English, Chinese, Spanish, Arabic and more. How can I help?"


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
    return f"<h1>Sahayak bookings</h1><table border=1 cellpadding=6><tr><th>Name</th><th>Phone</th><th>Service</th><th>Time</th><th>Language</th></tr>{rows}</table>"
