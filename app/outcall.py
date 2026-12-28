"""Daijobu phones a customer for the owner: "The doctor is busy at 3, is 5 o'clock okay?"

A booking is moved only when the customer says yes on the phone. The owner always hears how the call ended.
Protections: only customers who called us before, only India and the US/Canada, only by day, a few calls a day."""
from __future__ import annotations
import asyncio, os, re, secrets, time
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import speech
from .booking import TZ
from .business import NAME
from .prompt import CALL_LANGS

PER_DAY = int(os.getenv("MAX_OUTCALLS_PER_DAY", "10"))
HOURS = tuple(int(x) for x in os.getenv("OUTCALL_HOURS", "9-21").split("-"))
# +1 numbers that are not the US or Canada: they can cost dollars a minute
FAR_PLUS1 = "242 246 264 268 284 345 441 473 649 658 664 721 758 767 784 809 829 849 868 869 876 900 976".split()


@dataclass
class Job:
    kind: str                      # "move" or "cancel"
    booking: dict                  # name, phone, service, start, lang
    new: datetime | None = None
    busy: bool = False             # the owner can't do the old time
    reason: str = ""
    free: list = field(default_factory=list)
    id: str = field(default_factory=lambda: secrets.token_hex(16))
    made: float = field(default_factory=time.monotonic)
    phase: str = "who"             # who -> ask -> talk
    asked_who: int = 0
    result: str = ""               # agreed, wrong_person, voicemail
    closed: bool = False
    opening: str = ""
    proposal: str = ""
    wrong: str = ""
    voicemail: str = ""
    asked_at: float = 0.0
    offer_open: bool = True        # they haven't refused our time or named another

    def heard(self) -> bool:
        """Could they have heard the question already? She speaks about 14 characters a second."""
        return time.monotonic() - self.asked_at >= len(self.proposal) / 14 * 0.6

    @property
    def old(self) -> datetime:
        return datetime.fromisoformat(self.booking["start"])

    @property
    def lang(self) -> str:
        return self.booking["lang"] if self.booking["lang"] in CALL_LANGS else "en-IN"


JOBS: dict[str, Job] = {}

# "The person you're trying to reach is not available. At the tone, please record your message": also as our Marathi and
# Hindi hearing writes it ("नॉट अव्हेलेबल ... प्लीज रेकॉर्ड यो मेसेज ... यू मे हँग अप")
_MACHINE = [re.compile(p, re.I) for p in (
    r"voice ?mail|मेलबॉक्स|(?:व्हॉ|वॉ|बॉ)[ईइय]\S*\s?मेल|buz[oó]n|mailbox|messagerie|répondeur|segreteria|voicemail|留守番|caixa postal|автоответчик|语音信箱|음성 ?사서함",
    r"not available|unavailable|can'?t (?:take|come|answer)|नॉट\s?अ\S*बल|उपलब्ध न|no (?:está )?disponible|nicht (?:erreichbar|verfügbar)|pas disponible|出ることができ",
    r"(?:at|after|hear) the (?:tone|beep)|\b(?:tone|beep)\b|टोन|बीप|señal|tono|signalton|\bbip\b|segnale|発信音|сигнал",
    r"record|रे?ि?कॉ?र्?ड|रेकॉर्ड|रिकॉर्ड|leave (?:a|your|me)|संदेश|grab|aufnahme|enregistr",
    r"message|मेसेज|मैसेज|mensaje|nachricht|messaggio|mensagem|メッセージ|сообщени|留言",
    r"hang ?up|हँग|हैंग")]


def is_machine(text: str) -> bool:
    """A voicemail greeting: at least two of its typical phrases together. One alone ("he's not available") is a person."""
    return sum(bool(p.search(text)) for p in _MACHINE) >= 2


def public_host() -> str:
    """Our address on the internet, without https://. Render tells us its own; on a laptop it comes from ngrok."""
    return os.getenv("PUBLIC_HOST") or os.getenv("RENDER_EXTERNAL_HOSTNAME") or ""


def callable_number(phone: str) -> bool:
    p = phone or ""
    return bool(re.fullmatch(r"\+91[6-9]\d{9}", p) or (re.fullmatch(r"\+1[2-9]\d{2}[2-9]\d{6}", p) and p[2:5] not in FAR_PLUS1))


def ready() -> bool:
    return all(os.getenv(k) for k in ("TWILIO_ACCOUNT_SID", "TWILIO_API_KEY", "TWILIO_API_SECRET", "TWIML_APP_SID"))


def why_not(booking: dict, now: datetime | None = None) -> str:
    """'' when we may phone this customer now, otherwise the reason in words for the owner."""
    now = now or datetime.now(TZ)
    if not ready():
        return "phone calls are not set up"
    if not callable_number(booking.get("phone", "")):
        return "there is no phone number I can call (they called from the web page)" if not (booking.get("phone") or "").startswith("+") else "I may only phone numbers in India, the US and Canada"
    if not HOURS[0] <= now.hour < HOURS[1]:
        return f"I only phone customers between {HOURS[0]}:00 and {HOURS[1]}:00"
    for k in [k for k, j in JOBS.items() if time.monotonic() - j.made > 86400]:
        JOBS.pop(k)
    if len(JOBS) >= PER_DAY:
        return f"I have already made {PER_DAY} calls today"
    if any(j.booking["phone"] == booking["phone"] and not j.closed and time.monotonic() - j.made < 420 for j in JOBS.values()):
        return "I am already on the phone with them"
    return ""


async def prepare(job: Job, translate):
    """Write what she will say before the phone rings, so the first sentences come at once in any language."""
    lines = speech.outcall(job.lang, job, NAME)
    if lines is None:
        en = speech.outcall("en-IN", job, NAME)
        lines = await asyncio.gather(*(translate(job.lang, x) for x in en))
    job.opening, job.proposal, job.wrong, job.voicemail = lines


def _place(job: Job):
    from twilio.rest import Client
    c = Client(os.environ["TWILIO_API_KEY"], os.environ["TWILIO_API_SECRET"], os.environ["TWILIO_ACCOUNT_SID"])
    host = public_host()
    if not host:                 # the same public address that incoming calls already use
        host = re.sub(r"^https?://([^/]+).*$", r"\1", c.applications(os.environ["TWIML_APP_SID"]).fetch().voice_url or "")
    mine = os.getenv("TWILIO_NUMBER") or next((n.phone_number for n in c.incoming_phone_numbers.list(limit=1)), None)
    if not host or not mine:
        raise RuntimeError("no public address or no phone number")
    c.calls.create(to=job.booking["phone"], from_=mine, url=f"https://{host}/twiml?job={job.id}", timeout=30, time_limit=300,
                   status_callback=f"https://{host}/outcall-status?job={job.id}", status_callback_event=["completed"])


async def start(job: Job, translate) -> bool:
    """Ring the customer. False when Twilio refused; nothing has changed then."""
    JOBS[job.id] = job
    try:
        await prepare(job, translate)
        await asyncio.to_thread(_place, job)
        return True
    except Exception as e:
        print(f"OUTCALL FAILED: {type(e).__name__}: {str(e)[:200]}")
        job.closed = True
        return False


def finish(job: Job, status: str, book) -> str:
    """What to tell the owner when the call is over. '' if they already know."""
    if job.closed:
        return ""
    job.closed = True
    b, name = job.booking, job.booking["name"]
    slot = lambda t: t.strftime("%a %-d %b, %-I:%M %p")
    kept = any(x["start"] == b["start"] and x["name"] == name for x in book.upcoming_between(job.old, job.old + timedelta(minutes=1)))
    if job.busy and not kept and not book.why_unavailable(job.old.date(), job.old.time()):
        book.mark_unavailable(job.old, job.old + timedelta(minutes=30), "the doctor is busy")
    if job.result == "voicemail":
        return f"📭 {name}'s voicemail answered. I left a short message asking them to call back, without any details of the booking.\n" + (
            f"They may not know yet that {slot(job.old)} is cancelled." if job.kind == "cancel" else f"The booking stays at {slot(job.old)}." + (" You said you're busy then, so please try again later." if job.busy else ""))
    if job.kind == "cancel":
        if status in ("no-answer", "busy", "failed", "canceled"):
            return f"📵 {name} didn't pick up, so they don't know yet that {slot(job.old)} is cancelled. Write 'call again' to try once more."
        return f"⚠️ The person who answered was not {name}. {name} doesn't know yet that {slot(job.old)} is cancelled. Write 'call again' to try once more." if job.result == "wrong_person" else \
            f"📞 Call with {name} is over. " + ("They know the booking is cancelled." if job.phase == "talk" else "I got no clear answer, so please check with them.")
    if job.result == "agreed":
        return ""
    stay = f"The booking stays at {slot(job.old)}." + (" You said you're busy then, so please call them." if job.busy else "")
    if status in ("no-answer", "busy", "failed", "canceled"):
        return f"📵 {name} didn't pick up. {stay}\nWrite 'call again' to try once more, or repeat your message with 'without calling' to move it anyway."
    if job.result == "wrong_person":
        return f"⚠️ The person who answered was not {name}, so I said nothing about the booking. {stay} Write 'call again' to try once more."
    if not kept:
        return ""                  # moved to another time or cancelled in the call: that news was sent already
    return f"📞 I spoke with {name}, but they didn't agree to {slot(job.new)}. {stay}" if job.phase == "talk" else f"📞 I called {name}, but got no clear answer. {stay} Write 'call again' to try once more."
