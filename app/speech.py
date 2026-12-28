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
NEAR = {"en": ("today", "tomorrow"), "hi": ("आज", "कल"), "mr": ("आज", "उद्या")}


def clock(lang: str, t: time) -> str:
    if lang == "en":
        return f"{t:%-I:%M %p}"
    part = 0 if t.hour < 12 else 1 if t.hour < 16 else 2
    h = f"{t.hour % 12 or 12}" + (f":{t:%M}" if t.minute else "")
    return f"{('सुबह', 'दोपहर', 'शाम')[part]} {h} बजे" if lang == "hi" else f"{('सकाळी', 'दुपारी', 'संध्याकाळी')[part]} {h} वाजता"


def day_name(lang: str, d: date) -> str:
    """Short, without commas: every comma is a stop in the voice. "today 26 December", "Monday 28 December"."""
    away = (d - datetime.now(TZ).date()).days
    first = NEAR[lang][away] if away in (0, 1) else f"{d:%A}" if lang == "en" else DAYS[lang][d.weekday()]
    return f"{first} {d.day} " + (f"{d:%B}" if lang == "en" else f"{MONTHS[lang][d.month - 1]} " + ("को" if lang == "hi" else "रोजी"))


def say_dates(code: str, text: str) -> str:
    """Nobody says "2026-12-26" on the phone."""
    lang = code.split("-")[0]

    def plain(m):
        try:
            d = date.fromisoformat(m[1])
        except ValueError:
            return m[0]
        if lang in NEAR:
            return day_name(lang, d) + (" " if m[2] else "")
        return (f"{d.month}/{d.day}" if lang in ("ja", "ko") else f"{d.day}/{d.month}") + (m[2] or "")
    return re.sub(r"\s{2,}", " ", re.sub(r"(?<!\d)(\d{4}-\d\d-\d\d)(?!\d)(\s*(?:को|रोजी)(?:\s|$))?", plain, text)).strip()


def when(lang: str, d: date, t: time) -> str:
    return day_name(lang, d) + (" at " if lang == "en" else " ") + clock(lang, t)


def for_voice(text: str) -> str:
    """The text as we send it to the voice; the page keeps the original. The Hindi full stop "।" is not a sentence end
    for every voice system, so sentences ran into each other. Line breaks and double spaces also cause odd stops."""
    return re.sub(r"\s+", " ", re.sub(r"\s*[।॥]\s*", ". ", text)).strip()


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


def ask_cancel(code: str, service: str, d: date, t: time) -> str | None:
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    w, s = when(lang, d, t), SERVICE.get(lang, {}).get(service, service[:1].lower() + service[1:])
    if lang == "hi":
        return f"{s} की बुकिंग, {w}। क्या मैं इसे रद्द कर दूँ?"
    if lang == "mr":
        return f"{s} ची बुकिंग, {w}. ही रद्द करू का?"
    return f"Your {s}, {w}. Shall I cancel it?"


def ask_change(code: str, service: str, old: tuple, new: tuple) -> str | None:
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    s, same = SERVICE.get(lang, {}).get(service, service[:1].lower() + service[1:]), old[0] == new[0]
    a, b = when(lang, *old), clock(lang, new[1]) if same else when(lang, *new)       # say the day once if it doesn't change
    if lang == "hi":
        return f"आपकी {s} की बुकिंग {a} की है। क्या मैं इसे {b} कर दूँ?"
    if lang == "mr":
        return f"तुमची {s} ची बुकिंग {a} आहे. ती {b} करू का?"
    return f"Your {s} is {a}. Shall I move it to {b}?"


def changed(code: str, service: str, d: date, t: time) -> str | None:
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    w, s = when(lang, d, t), SERVICE.get(lang, {}).get(service, service[:1].lower() + service[1:])
    if lang == "hi":
        return f"हो गया। आपकी {s} की बुकिंग अब {w} की है। क्या मैं और कोई मदद कर सकती हूँ?"
    if lang == "mr":
        return f"झालं. तुमची {s} ची बुकिंग आता {w} आहे. आणखी काही मदत हवी आहे का?"
    return f"Done. Your {s} is now {w}. Is there anything else I can help you with?"


def ask_details(code: str, missing: list[str]) -> str | None:
    """Asked instead of any hint about whether a booking exists."""
    lang = code.split("-")[0]
    if lang not in NEAR:
        return None
    word = {"en": {}, "hi": {"name": "नाम", "day": "दिन", "time": "समय"}, "mr": {"name": "नाव", "day": "दिवस", "time": "वेळ"}}[lang]
    w = [word.get(m, m) for m in missing]
    both = {"en": " and ", "hi": " और ", "mr": " आणि "}[lang]
    w = both.join([", ".join(w[:-1]), w[-1]]) if len(w) > 1 else w[0]
    if lang == "hi":
        return f"मैं सिर्फ़ आपकी अपनी बुकिंग देख सकती हूँ। कृपया अपनी बुकिंग का {w} बताइए।"
    if lang == "mr":
        return f"मी फक्त तुमची स्वतःची बुकिंग पाहू शकते. कृपया तुमच्या बुकिंगची माहिती सांगा: {w}."
    return f"I can only look up your own booking. Please tell me the {w} of your booking."


NOT_CAUGHT = {"en": "Sorry, I didn't catch that. Could you say it again?", "hi": "माफ़ कीजिए, मैं समझ नहीं पाई। क्या आप फिर से बोलेंगे?",
              "mr": "माफ करा, मला ते नीट समजलं नाही. पुन्हा सांगाल का?", "es": "Perdone, no le he entendido. ¿Puede repetirlo?",
              "fr": "Pardon, je n'ai pas compris. Pouvez-vous répéter ?", "de": "Entschuldigung, das habe ich nicht verstanden. Können Sie das wiederholen?",
              "ja": "申し訳ありません、聞き取れませんでした。もう一度お願いできますか？"}


def not_caught(code: str) -> str:
    return NOT_CAUGHT.get(code.split("-")[0], NOT_CAUGHT["en"])


# ---- Hindi and Marathi as the many-language engine really wrote it (26 and 27 December)
def fix_heard(text: str) -> str:
    text = re.sub(r"^\W*(?:much[ao]s?|मुजाज|मुझाज)\s+(?=[\u0900-\u097F]|dental|check)", "मुझे आज ", text, flags=re.I)
    text = re.sub(r"\b(?:dead|ded|dedh|date)\s+(?=बजे|baje)", "डेढ़ ", text, flags=re.I)
    return text.replace("बजाना है", "बजे आना है")


HERSELF = re.compile(r"(?:ती|रही|गई)\s+(?:हूं|हूँ)|[ूँंउऊ]+गी(?![\u0900-\u0963\u0966-\u097F])")      # the caller speaks of herself: "चाहती हूँ", "आऊंगी"


def polite_you(text: str) -> str:
    """She mixed up her own form with the caller's: "क्या आप चाहेंगी?" to a man. आप + चाहेंगे / सकते हैं is right for everyone."""
    def one(m):
        x = m[0]
        if not re.search(r"(?<![\u0900-\u0963\u0966-\u097F])आप(?![\u0900-\u0963\u0966-\u097F])", x):
            return x
        x = re.sub(r"ेंगी(?![\u0900-\u0963\u0966-\u097F])", "ेंगे", x)
        return re.sub(r"(त|रह)ी(?=\s+हैं)", lambda k: k[1] + ("े"), x)
    return re.sub(r"[^।.?!]+[।.?!]*", one, text)


def as_a_woman(code: str, text: str) -> str:
    """Daijobu has a woman's voice, but the model sometimes says "मी मदत करू शकतो" or "मैं कर सकता हूँ"."""
    if code == "mr-IN":
        return re.sub(r"[^.?!।]+", lambda m: re.sub(r"(शक|कर|बोल|सांग|दे|घे|पाह|बघ|ठेव|विचार)तो(?=ये)?(?![\u0900-\u0963\u0966-\u097F])", r"\1ते", m[0])
                      if re.search(r"(?<![\u0900-\u0963\u0966-\u097F])मी(?![\u0900-\u0963\u0966-\u097F])", m[0]) else m[0], text)
    if code == "hi-IN":
        text = re.sub(r"(त|रह)ा(?=\s+ह(?:ूँ|ूं))", r"\1ी", text)
        return re.sub(r"([ूउऊ][ँं])गा(?![\u0900-\u0963\u0966-\u097F])", r"\1गी", text)
    return text


def no_second_welcome(text: str, clinic: str) -> str:
    """"नमस्ते! Sunrise Dental Clinic में आपका स्वागत है।" in the middle of a call sounds like a new call."""
    parts = re.findall(r"[^।.?!]+[।.?!]*\s*", text)
    keep = [p for p in parts if not (clinic in p and re.search(r"स्वागत|welcome|bienvenid|willkommen|bienvenue", p, re.I))]
    while len(keep) > 1 and len(keep) < len(parts) and re.fullmatch(r"\s*(?:नमस्ते|नमस्कार|hello|hi|hola)\s*[!।.]*\s*", keep[0], re.I):
        keep = keep[1:]
    return "".join(keep).strip() or text


def ask_spelling(code: str, name: str) -> str | None:
    letters = ", ".join("-".join(w.upper()) for w in name.split())
    return {"en": f"The booking says {letters}. If that's wrong, please spell your name slowly, letter by letter. Is it right?",
            "hi": f"बुकिंग में नाम है {letters}। अगर यह ग़लत है, तो एक-एक अक्षर धीरे-धीरे बताइए। क्या यह सही है?",
            "mr": f"बुकिंगमध्ये नाव आहे {letters}. चुकीचं असेल तर एक-एक अक्षर हळू सांगा. हे बरोबर आहे का?"}.get(code.split("-")[0])


def name_is(code: str, name: str, spoken: str) -> str | None:
    """They repeat a name that is already right."""
    letters = "-".join(name.split()[0].upper())
    return {"en": f"Yes, the booking is for {name}: {letters}. Is there anything else I can help you with?",
            "hi": f"जी, बुकिंग {spoken} के नाम से है: {letters}। क्या मैं और कोई मदद कर सकती हूँ?",
            "mr": f"हो, बुकिंग {spoken} या नावाने आहे: {letters}. आणखी काही मदत हवी आहे का?"}.get(code.split("-")[0])


def name_later(code: str, name: str) -> str | None:
    """After several tries: honest, and the call goes on. The owner gets a message to check it."""
    return {"en": "Your booking is safe. I've asked the clinic to check the spelling of your name. Is there anything else I can help you with?",
            "hi": "आपकी बुकिंग पक्की है। नाम की स्पेलिंग जाँचने के लिए मैंने क्लिनिक को बता दिया है। क्या मैं और कोई मदद कर सकती हूँ?",
            "mr": "तुमची बुकिंग नक्की आहे. नावाचं स्पेलिंग तपासायला मी क्लिनिकला सांगितलं आहे. आणखी काही मदत हवी आहे का?"}.get(code.split("-")[0])


def name_fixed(code: str, name: str, fixed: str, spoken: str) -> str | None:
    lang = code.split("-")[0]
    letters = "-".join(fixed.upper())
    return {"en": f"I've corrected the name to {name}: {letters}. Your booking stays the same. Is there anything else I can help you with?",
            "hi": f"नाम ठीक कर दिया है: {spoken}, {letters}। बुकिंग का समय वही है। क्या मैं और कोई मदद कर सकती हूँ?",
            "mr": f"नाव दुरुस्त केलं आहे: {spoken}, {letters}. बुकिंगची वेळ तीच आहे. आणखी काही मदत हवी आहे का?"}.get(lang)


# ---- when Daijobu phones the customer for the owner (outcall.py)
def outcall(code: str, job, clinic: str) -> tuple | None:
    """(who is there?, what it is about, wrong person, voicemail). The booking is only mentioned after they said who they are."""
    lang, b = code.split("-")[0], job.booking
    if lang not in NEAR:
        return None
    name, old = b["name"], job.old
    s = SERVICE.get(lang, {}).get(b["service"], b["service"][:1].lower() + b["service"][1:])
    a = when(lang, old.date(), old.time())
    n = "" if not job.new else clock(lang, job.new.time()) if job.new.date() == old.date() else when(lang, job.new.date(), job.new.time())
    free = [when(lang, t.date(), t.time()) for t in job.free[:2]]
    if lang == "hi":
        if job.kind == "move":
            about = f"आपकी {s} की बुकिंग {a} की है। " + ("उस समय डॉक्टर उपलब्ध नहीं हैं। " if job.busy else "") + f"क्या हम इसे {n} कर सकते हैं?"
        else:
            about = f"माफ़ कीजिए, आपकी {s} की बुकिंग, {a}, रद्द करनी पड़ी है, क्योंकि डॉक्टर उपलब्ध नहीं हैं। " + (f"क्या {' या '.join(free)} आपके लिए ठीक रहेगा?" if free else "क्या मैं दूसरा समय देखूँ?")
        return (f"नमस्ते! मैं {clinic} से Daijobu बोल रही हूँ। क्या मेरी बात {name} जी से हो रही है?", about,
                f"माफ़ कीजिए, ग़लत नंबर लग गया। कृपया {name} जी से कहिए कि {clinic} को फ़ोन करें। धन्यवाद, नमस्ते!",
                f"नमस्ते, मैं {clinic} से Daijobu बोल रही हूँ। यह संदेश {name} जी के लिए है। कृपया हमें फ़ोन कीजिए। धन्यवाद!")
    if lang == "mr":
        if job.kind == "move":
            about = f"तुमची {s} ची बुकिंग {a} आहे. " + ("त्या वेळी डॉक्टर उपलब्ध नाहीत. " if job.busy else "") + f"ती {n} केली तर चालेल का?"
        else:
            about = f"माफ करा, तुमची {s} ची बुकिंग, {a}, रद्द करावी लागली, कारण डॉक्टर उपलब्ध नाहीत. " + (f"{' किंवा '.join(free)} चालेल का?" if free else "दुसरी वेळ पाहू का?")
        return (f"नमस्कार! मी {clinic} मधून Daijobu बोलतेय. मी {name} यांच्याशी बोलतेय का?", about,
                f"माफ करा, चुकीचा नंबर लागला. कृपया {name} यांना {clinic} ला फोन करायला सांगा. धन्यवाद!",
                f"नमस्कार, मी {clinic} मधून Daijobu बोलतेय. हा निरोप {name} यांच्यासाठी आहे. कृपया आम्हाला फोन करा. धन्यवाद!")
    if job.kind == "move":
        about = f"You have a {s} booked for {a}. " + ("The doctor isn't available then. " if job.busy else "") + f"Could we move it to {n}?"
    else:
        about = f"I'm sorry, your {s}, {a}, had to be cancelled, because the doctor isn't available. " + (f"Would {' or '.join(free)} work for you?" if free else "Shall I look for another time?")
    return (f"Hello! This is Daijobu, calling from {clinic}. Am I speaking with {name}?", about,
            f"Sorry, I have the wrong person. Please ask {name} to call {clinic}. Thank you, goodbye!",
            f"Hello, this is Daijobu from {clinic}, with a message for {name}. Please give us a call. Thank you, goodbye!")


# ---- the end of the call
ANYTHING_ELSE = re.compile(r"anything else[^.?!]*\?\s*$|(?:और (?:कोई|कुछ|किसी|क्या)|(?:कोई|कुछ|किसी|क्या) और)[^।?!]*\?\s*$|(?:आणखी|अजून) (?:काही|कोणती)[^.?!]*\?\s*$", re.I)
_ONLY_BYE = re.compile(r"(?:\b(?:no|nope|nothing|else|that'?s all|that is all|it|ok|okay|thanks?|thank you|so much|very much|bye|goodbye)\b|धन्यवाद|शुक्रिया|थँक्स?|थैंक्स?|थँक्यू|थैंक्यू|यू|"
                       r"नहीं|नही|नाही|नको|काही|कुछ|और|आणखी|बस|राहू\s?दे|राहुदे|रहने दो|ठीक है|ठीक आहे|बाय|जी|[\s.,!।?'’-])+", re.I)
GOODBYE = {"en": "You're welcome. Have a lovely day, goodbye!", "hi": "आपका स्वागत है। आपका दिन शुभ हो, नमस्ते!",
           "mr": "काही हरकत नाही. काळजी घ्या, तुमचा दिवस शुभ जावो!"}


def goodbye(code: str, text: str) -> str | None:
    """Our goodbye, but only when the caller said nothing except "no / thanks / bye"."""
    done = re.search(r"\b(?:no|nope|nothing|thanks?|thank you|bye|goodbye|that'?s all)\b|धन्यवाद|शुक्रिया|थँक|थैंक|नहीं|नही|नाही|नको|बस|राहू\s?दे|राहुदे|रहने दो|बाय", text, re.I)
    if code[:2] in ("hi", "mr") and re.match(r"\W*(?:नहीं|नही|नाही|नको|no\b)", text, re.I) and len(text.split()) <= 6:
        # "नहीं है llenando, ok" was नहीं, धन्यवाद: drop foreign words that mean nothing here, but never a request
        text = re.sub(r"\b(?!cancel|change|book|time|name|spell|wait|but|sorry|day|date|call|doctor|owner)[a-z\u00c0-\u024f]+\b", "", text, flags=re.I)
        text = re.sub(r"(?<![\u0900-\u0963\u0966-\u097F])(?:है|हैं|तो|आज|आहे|अब)(?![\u0900-\u0963\u0966-\u097F])", "", text)
    return GOODBYE.get(code.split("-")[0]) if done and _ONLY_BYE.fullmatch(text.strip()) else None


# ---- half and quarter hours that are one word: "साडेतीन" (3:30) was answered with "2 or 2:30" on 26 December
_NUM = {"एक": 1, "दोन": 2, "दो": 2, "तीन": 3, "चार": 4, "पाच": 5, "पांच": 5, "पाँच": 5, "सहा": 6, "छह": 6, "छः": 6, "छे": 6, "सात": 7, "आठ": 8, "नऊ": 9, "नौ": 9,
        "दहा": 10, "दस": 10, "अकरा": 11, "ग्यारह": 11, "बारा": 12, "बारह": 12}
_DE = {"eins": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "elf": 11, "zwölf": 12}
_NL = {"een": 1, "één": 1, "twee": 2, "drie": 3, "vier": 4, "vijf": 5, "zes": 6, "zeven": 7, "acht": 8, "negen": 9, "tien": 10, "elf": 11, "twaalf": 12}


def _alt(words) -> str:
    return "|".join(sorted(words, key=len, reverse=True)) + r"|1[0-2]|[1-9]"


_END = r"(?![\w\u0900-\u0963\u0966-\u097F])"
_START = r"(?<![\w\u0900-\u0963\u0966-\u097F])"
_INDIC = re.compile(unicodedata.normalize("NFC", rf"{_START}(साडे|साड़े|साढे|साढ़े|सव्वा|सवा|पावणे|पाऊणे|पौने)\s*({_alt(_NUM)}){_END}|{_START}(दीड|डेढ|डेढ़|अडीच|ढाई){_END}"))
_HALB = {"de": (re.compile(rf"\bhalb\s+({_alt(_DE)})\b", re.I), _DE), "nl": (re.compile(rf"\bhalf\s+({_alt(_NL)})\b", re.I), _NL)}


def odd_time(code: str, text: str) -> bool:
    """A time that is not on the hour or half hour: "1:15", "सव्वा एक". The clinic has no such slots."""
    return bool(re.search(r"(?<!\d)\d{1,2}[:.](?!00|30)[0-5]\d(?!\d)|= \d+:(?:15|45)", f"{text} {half_times(code, text)}"))


_HAN = {"一": 1, "二": 2, "两": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def western_digits(text: str) -> str:
    """"১১ টায়", "११ वाजता", "十一点半" -> "11 টায়", "11 वाजता", "11点半": the same time in every way of writing numbers."""
    text = "".join(str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() and unicodedata.digit(c, None) is not None else c for c in text)

    def han(m):
        w = m[0]
        return str(10 + _HAN.get(w[1:], 0) if w[0] == "十" else _HAN[w[0]])
    return re.sub(r"(?:十[一二]?|[一二两兩三四五六七八九])(?=\s*[点點時])", han, text)


def clock_times(code: str, text: str) -> list[tuple[int, int]]:
    """Clock times said in a sentence, as (hour, minute) on a 12-hour clock: "चार वाजता", "साडेपाच", "4:30", "5 pm"."""
    plain = unicodedata.normalize("NFC", text).translate(str.maketrans("०१२३४५६७८९", "0123456789"))
    out = [(int(h), int(m)) for h, m in re.findall(r"= (\d+):(\d\d)", half_times(code, text))]
    plain = _INDIC.sub(" ", plain)
    out += [(int(h), int(m)) for h, m in re.findall(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)", plain)]
    plain = re.sub(r"\d{1,2}[:.]\d{2}", " ", plain)
    for m in re.finditer(unicodedata.normalize("NFC", rf"{_START}({_alt(_NUM)}|2[0-3]|1[3-9])\s*(?:वाज|बजे|baje|o'clock|[ap]\.?m\b|時|点|點|시|uhr\b|uur\b|h\b)"), plain, re.I):
        out.append((_NUM.get(m[1]) or int(m[1]), 0))
    return list(dict.fromkeys(out))


def half_times(code: str, text: str) -> str:
    """A note for the model with the exact clock time of each such word."""
    text, found, lang = unicodedata.normalize("NFC", text), [], code.split("-")[0]
    for m in _INDIC.finditer(text):
        if m[3]:
            t = "2:30" if m[3] in ("अडीच", "ढाई") else "1:30"
        else:
            n = _NUM.get(m[2]) or int(m[2])
            t = f"{n}:30" if m[1].startswith("सा") else f"{n}:15" if m[1].startswith("स") else f"{(n - 2) % 12 + 1}:45"
        found.append(f"{m[0]} = {t}")
    if lang in _HALB:
        rx, num = _HALB[lang]
        for m in rx.finditer(text):
            n = num.get(m[1].lower()) or int(m[1])
            found.append(f"{m[0]} = {(n - 2) % 12 + 1}:30")
    return f"(system: exact times in what they said: {'; '.join(found)}. Answer about every time the caller named.)" if found else ""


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
