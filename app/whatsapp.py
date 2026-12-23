"""Sending WhatsApp messages through Twilio. Settings live in .env (scripts/setup_whatsapp.py writes them):
OWNER_WHATSAPP            the owner's number, e.g. +919812345678
WHATSAPP_HOOK_KEY         secret part of the webhook address, so only Twilio can reach it
WHATSAPP_FROM             sender; default is Twilio's shared Sandbox number
DEMO_CUSTOMER_WHATSAPP    optional second phone that plays "the customer" for callers from the web page"""
from __future__ import annotations
import asyncio, os, re, time

SANDBOX = "+14155238886"
GAP = 3.1                 # the Sandbox sends at most one message every 3 seconds
_lock = asyncio.Lock()
_last = 0.0


def owner_number() -> str:
    return re.sub(r"[^\d+]", "", os.getenv("OWNER_WHATSAPP", ""))


def ready() -> bool:
    return bool(owner_number() and os.getenv("WHATSAPP_HOOK_KEY") and os.getenv("TWILIO_API_KEY"))


def _send(to: str, text: str):
    from twilio.rest import Client
    c = Client(os.environ["TWILIO_API_KEY"], os.environ["TWILIO_API_SECRET"], os.environ["TWILIO_ACCOUNT_SID"])
    c.messages.create(from_=f"whatsapp:{os.getenv('WHATSAPP_FROM', SANDBOX)}", to=f"whatsapp:{to}", body=text)


async def send(to: str, text: str) -> bool:
    """True when Twilio accepted the message. Never raises: a failed text must not break a phone call."""
    global _last
    async with _lock:
        await asyncio.sleep(max(0, GAP - (time.monotonic() - _last)))
        try:
            for i in range(0, len(text), 1500):          # WhatsApp allows 1600 characters
                if i:
                    await asyncio.sleep(GAP)
                await asyncio.to_thread(_send, to, text[i:i + 1500])
            return True
        except Exception as e:
            print(f"WHATSAPP FAILED: {type(e).__name__}: {str(e)[:200]}")
            return False
        finally:
            _last = time.monotonic()


async def to_customer(booking: dict, text: str) -> str:
    """Returns a note for the owner that says honestly what happened."""
    phone = booking.get("phone") or ""
    demo = os.getenv("DEMO_CUSTOMER_WHATSAPP", "")
    if re.fullmatch(r"\+\d{8,15}", phone):
        return "message sent" if await send(phone, text) else "NOT sent, please call them. The message was"
    if demo:
        return "message sent to the demo phone" if await send(demo, text) else "NOT sent. The message was"
    return "called from the web page, so there is no number to message. The text would be"
