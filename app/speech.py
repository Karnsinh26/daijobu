"""Fixed sentences for the moments that must never go wrong: reading a booking back and confirming it.
They are said by code, not by the model, so a free time can't be called "taken", and the caller waits less."""
from __future__ import annotations
import re, unicodedata
from datetime import date, datetime, time, timedelta

from .booking import TZ

DAYS = {"hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
        "mr": ["सोमवार", "मंगळवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"]}
MONTHS = {"hi": "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(),
          "mr": "जानेवारी फेब्रुवारी मार्च एप्रिल मे जून जुलै ऑगस्ट सप्टेंबर ऑक्टोबर नोव्हेंबर डिसेंबर".split()}
SERVICE = {"hi": {"Dental check-up": "डेंटल चेक-अप", "Teeth cleaning": "दांतों की सफ़ाई", "Tooth pain / emergency": "दांत दर्द की जांच",
                  "Filling": "फिलिंग", "Follow-up visit": "फॉलो-अप"},
           "mr": {"Dental check-up": "डेंटल चेक-अप", "Teeth cleaning": "दातांची स्वच्छता", "Tooth pain / emergency": "दातदुखीची तपासणी",
                  "Filling": "फिलिंग", "Follow-up visit": "फॉलो-अप"}}
NEAR = {"en": ("today, ", "tomorrow, "), "hi": ("आज, ", "कल, "), "mr": ("आज, ", "उद्या, ")}


def when(lang: str, d: date, t: time) -> str:
    today = datetime.now(TZ).date()
    near = NEAR[lang][0] if d == today else NEAR[lang][1] if d == today + timedelta(days=1) else ""
    if lang == "en":
        return f"{near}{d:%A %-d %B} at {t:%-I:%M %p}"
    part = 0 if t.hour < 12 else 1 if t.hour < 16 else 2
    clock = f"{t.hour % 12 or 12}" + (f":{t:%M}" if t.minute else "")
    if lang == "hi":
        return f"{near}{DAYS['hi'][d.weekday()]} {d.day} {MONTHS['hi'][d.month - 1]} को {('सुबह', 'दोपहर', 'शाम')[part]} {clock} बजे"
    return f"{near}{DAYS['mr'][d.weekday()]} {d.day} {MONTHS['mr'][d.month - 1]} रोजी {('सकाळी', 'दुपारी', 'संध्याकाळी')[part]} {clock} वाजता"


def read_back(code: str, name: str, service: str, d: date, t: time, cancelled=False) -> str | None:
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    w, s = when(lang, d, t), SERVICE.get(lang, {}).get(service, service[:1].lower() + service[1:])
    if lang == "hi":
        return ("पुरानी बुकिंग रद्द कर दी है। " if cancelled else "") + f"{name} जी, {s}, {w}। क्या सब सही है?"
    if lang == "mr":
        return ("जुनी बुकिंग रद्द केली आहे. " if cancelled else "") + f"{name}, {s}, {w}. सगळं बरोबर आहे का?"
    return ("I've cancelled the old booking. " if cancelled else "") + f"{name}, {s}, {w}. Is everything right?"


def booked(code: str, name: str, service: str, d: date, t: time) -> str | None:
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    w, s = when(lang, d, t), SERVICE.get(lang, {}).get(service, service[:1].lower() + service[1:])
    if lang == "hi":
        return f"हो गया, {name} जी। {s} की बुकिंग {w} के लिए पक्की है। क्या मैं और कोई मदद कर सकती हूँ?"
    if lang == "mr":
        return f"झालं, {name}. {s} ची बुकिंग {w} नक्की झाली आहे. आणखी काही मदत हवी आहे का?"
    return f"All done, {name}. Your {s} is booked for {w}. Is there anything else I can help you with?"


# ---- one voice, one script
_BLOCKS = range(0x0980, 0x0D80, 0x80)      # Bengali … Malayalam: same letter order as Devanagari


def has_other_indic(text: str) -> bool:
    return any(0x0980 <= ord(c) < 0x0D80 for c in text)


def to_devanagari(text: str) -> str:
    """Speech recognition sometimes writes a Hindi or Marathi name in Telugu or Kannada letters ("రూపాలి").
    Indian scripts share one letter order, so each letter has a Devanagari twin: "रूपाली"."""
    def letter(c):
        if 0x0980 <= ord(c) < 0x0D80:
            twin = chr(0x0900 + (ord(c) - 0x0900) % 0x80)
            return twin if unicodedata.name(twin, "").startswith("DEVANAGARI") else ""
        return c

    # Telugu and Kannada write a doubled ళ where Hindi has a plain ल: గంగుళ్ళి is गंगुली
    text = re.sub("[\u0C33\u0CB3]\u0C4D[\u0C33\u0CB3]|\u0CB3\u0CCD\u0CB3", "\u0C32", text)

    def word(m):
        w = m[0]
        if not has_other_indic(w):
            return w
        w = "".join(map(letter, w)).replace("ॆ", "े").replace("ॊ", "ो")
        return re.sub("ि$", "ी", w)          # Hindi and Marathi names end in a long ी
    return re.sub(r"[\u0900-\u0D7F]+", word, text)
