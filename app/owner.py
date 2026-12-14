"""What Daijobu does when the owner is unavailable: apologise in the customer's own
language, explain the reason, and offer the owner's next free slots."""
from __future__ import annotations
import os
from datetime import datetime
from google import genai
from .booking import AppointmentBook, TZ
from .prompt import LANGS


def _write(lang: str, brief: str) -> str:
    """Ask Gemini to write a short, warm SMS in the customer's language."""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    r = client.models.generate_content(model=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        contents=f"Write a short, polite SMS (max 300 characters) in {LANGS.get(lang, 'English')} using its native script. "
                 f"No emojis. Content: {brief}")
    return r.text.strip()


def cancellation_notices(book: AppointmentBook, affected: list[dict], reason: str, business: str) -> list[dict]:
    notices = []
    for a in affected:
        when = datetime.fromisoformat(a["start"])
        options = book.next_free_slots(when)
        opts = ", ".join(o.strftime("%a %d %b %I:%M %p") for o in options) or "a time that suits you"
        brief = (f"From {business}: Sorry {a['name']}, your {a['service']} on {when.strftime('%a %d %b at %I:%M %p')} "
                 f"has to be cancelled because {reason}. We apologise for the inconvenience. "
                 f"Available new times: {opts}. Reply or call us to pick one.")
        notices.append({**a, "new_options": [o.isoformat() for o in options], "message": _write(a["lang"], brief)})
    return notices


def delay_notices(book: AppointmentBook, minutes: int, reason: str, business: str, window_hours: int = 3) -> list[dict]:
    now = datetime.now(TZ)
    from datetime import timedelta
    affected = book.upcoming_between(now, now + timedelta(hours=window_hours))
    return [{**a, "message": _write(a["lang"],
             f"From {business}: Hello {a['name']}, the doctor is running about {minutes} minutes late ({reason}). "
             f"Please wait or come a little later. Sorry for the inconvenience.")} for a in affected]
