"""One caller's conversation: Gemini + tool calling. Transport-agnostic, so the
same agent runs over a Twilio call or in the text tester (chat_cli.py)."""
from __future__ import annotations
import asyncio, difflib, os, re, time
from google import genai
from google.genai import types
from .booking import OPEN, SLOT_MINUTES, SERVICES, AppointmentBook, parse_day, parse_time
from .prompt import CALL_LANGS, LANGS, system_prompt
from . import langid, outcall, speech
from .names import _fits, corrected, same_person, spelled, surname_too, understand, was_said, was_said_strict, without_titles
from .business import FALLBACK_LINE, NAME, TZ
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
# Each Gemini model has its own free daily limit; when one is used up, use the next.
FALLBACK_MODELS = [m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-3-flash-preview,gemini-3.5-flash").split(",") if m.strip()]
MISSING: dict = {}        # model -> until when to skip it, after Google answered "404 not found"
EXHAUSTED: dict = {}      # model -> quota day on which its free limit ran out
LIVE_TIMEOUT = 9          # seconds before we give up on one model during a live call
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
    types.FunctionDeclaration(name="find_my_bookings", description="Find a booking the caller already has, also from an earlier call. Bookings of this call or this phone number are found "
        "by themselves; otherwise give the name, day AND time the caller tells you.",
        parameters={"type": "object", "properties": {"name": {"type": "string", "description": "in English letters"}, "day": {"type": "string", "description": "YYYY-MM-DD, 'today' or 'tomorrow'"},
            "time": {"type": "string", "description": "24-hour HH:MM"}}}),
    types.FunctionDeclaration(name="change_booking", description="Move an existing booking to another time, in one step. Two calls: first caller_confirmed=false to get the read-back, "
        "then, after the caller's yes, the SAME details with caller_confirmed=true. Never cancel and book again for a change.",
        parameters={"type": "object", "properties": {"name": {"type": "string", "description": "in English letters"},
            "old_day": {"type": "string"}, "old_time": {"type": "string", "description": "24-hour HH:MM"},
            "new_day": {"type": "string"}, "new_time": {"type": "string", "description": "24-hour HH:MM"}, "caller_confirmed": {"type": "boolean"}},
            "required": ["old_day", "old_time", "new_day", "new_time"]}),
    types.FunctionDeclaration(name="correct_name", description="The caller says the NAME on their existing booking is wrong or misspelled. Changes only the name; day and time stay. "
        "Never cancel or rebook for this.",
        parameters={"type": "object", "properties": {"day": {"type": "string"}, "time": {"type": "string", "description": "24-hour HH:MM"},
            "name": {"type": "string", "description": "the name on the booking now, in English letters"},
            "new_name": {"type": "string", "description": "the right full name in English letters, exactly as the caller spelled it"},
            "name_in_caller_script": {"type": "string", "description": "the right name as people write it in the caller's language"}},
            "required": ["day", "time", "new_name"]}),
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


# "Am I speaking with Karnsinh?" -> "speaking", "बोलतोय", "मीच बोलतोय", "बोल रहा हूँ"
THATS_ME = re.compile(r"\b(speaking|this is (he|she|him|her|me)|it'?s me|that'?s me|soy yo|c'est moi|am apparat)\b|बोलतोय|बोलतेय|बोलत आहे|बोला(?![\u0900-\u097F])|बोल रह|मीच|मैं ही|बोलिए|बोलो|本人|はい、私", re.I)
# "Who is this?", "कौन बोल रहा है?", "he isn't here": never a sign that it is them
NOT_ME = re.compile(r"\b(who|whos|what|which|wrong|kaun|kon|qui[eé]n|qui|wer|quem|chi|кто|kim|siapa|wie)\b|कौन|कोण|क्या काम|काय काम|ग़लत|गलत|चुकीच|誰|どなた|谁|誰|누구|ใคร", re.I)
# The caller is finished: thanks / bye / no / that's all, in the call languages.
BYE_WORDS = re.compile(r"\bthe new (1|one)\b|acuraude|braude|राहू\s?दे|राहुदे|रहने दो|न्यबाद|न्यवाद|\b(no|nope|nothing|bye|goodbye|thanks?|thank you|that'?s all|done)\b|नहीं|नही|नाही|नको|धन्यवाद|शुक्रिया|थँक|थैंक|अलविदा|बाय|बस|no gracias|gracias|adiós|merci|au revoir|non|danke|tschüss|nein|ありがとう|いいえ|結構|さようなら|obrigad|tchau|não|спасибо|нет|до свидания|grazie|arrivederci|teşekkür|hayır|terima kasih|tidak|cảm ơn|không|tạm biệt|ขอบคุณ|ไม่|bedankt|dank je|nee|dziękuję|nie|நன்றி|இல்லை|ధన్యవాదాలు|లేదు|ಧನ್ಯವಾದ|ಇಲ್ಲ|നന്ദി|ഇല്ല|감사|아니|안녕", re.I)

# "मराठी में बात / मराठीमध्ये बोलायचं" as phone speech-to-text really wrote it on our calls
MARATHI_MISHEARD = re.compile(r"(\b(?:minority|majority|MRI)\b|मॉय\S*?टी)(?=\s*(?:(?:में|मे)\s*बात|मध्ये\s*बोल))", re.I)

# "I want to talk in Marathi" was once written "…talk in my address"
# ("…speak in my IT" on another call). "In my own language" / "in my mother tongue" are real, so they stay.
MARATHI_ENGLISH = re.compile(r"\b(talk|speak)(ing)?\s+in\s+(my (?!own|mother|native|language|first)\w+|maratha|morality|minority|majority|MRI|marty|marti|martha)\b"
                             # "speak to Marty", "speak to my IT" (26 December): nobody at the clinic is called that
                             r"|\b(talk|speak)(ing)?\s+(?:to|with)\s+(my IT|marty|marti|maratha|marathi|morality|minority|majority|MRI)\b", re.I)
# The same request written in Hindi, Telugu or Kannada letters: "ఆ గాండ్ టు స్పీక్ ఇన్ మహారతి"
MARATHI_LETTERS = re.compile(r"(?:स्[पी]ी?ि?क|टॉक|टाक)\s+(?:इन|टू|टु)\s+म\S+|(?<!\S)(?:महारत[ीि]|मराट[ीि]|मराथ[ीि]|महाराठ[ीि])(?!\S)")
# "I want to speak to Germany": probably a language too, unless they mean a person
SPEAK_TO = re.compile(r"\bwant to (?:talk|speak) (?:to|with) (?!a\b|an\b|the\b|you\b|my\b|your\b|him\b|her\b|them\b|some|any|dr\b)(\w+)\W*$", re.I)
# She says the owner will be asked. True only if a message really went to the owner.
PROMISE = re.compile(r"\b(i'?ll|i will|let me) (ask|tell|inform|check with|contact|pass)\b.{0,25}\b(owner|doctor|team)|get back to you|call you back|"
                     r"(मालक|ओनर|डॉक्टर)\S*\s.{0,25}(पूछ|विचार|बता|सांग|कळव)|preguntar\S* al dueño|demanderai au propriétaire|オーナーに(確認|聞)", re.I)
FAREWELL = re.compile(r"\bbye\b|goodbye|have a (good|nice|great) day|अलविदा|दिन शुभ|दिवस शुभ|adiós|au revoir|auf wiederhören|auf wiedersehen|tschüss|arrivederci|até logo|tchau|до свидания|さようなら|tot ziens|do widzenia|काळजी घ्या|ख्याल रख|take care", re.I)
# Words that are Marathi and never Hindi: they settle it when speech-to-text mixes the two
MARATHI_ONLY = re.compile(r"(?<!\S)(आहे|आहेत|मला|माझ\S*|तुम्ह\S*|कोणत\S*|नाही|पाहिजे|होय|हवं|हवी|करायच\S*|शकत[ेो]|उद्या|आणि|काय|सांगा)(?=\s|[.?!,]|$)")
# The caller really wants a person, or asks something only the owner can answer
OWNER_WORDS = re.compile(r"\b(owner|doctor|dentist|manager|human|person|someone|staff|call me|call ?back|complain\w*|price|cost|fees?|charge|refund|insurance|medicine|"
                         r"dueño|doctor[ae]?|persona|precio|propriétaire|médecin|prix|arzt|chef|preis)\b|मालक|मालिक|डॉक्टर|ओनर|किंमत|कीमत|फीस|फी|खर्च|पैसे|इंसान|माणूस|औषध|दवा|院長|先生|料金|値段", re.I)
SPEAK_IN = re.compile(r"\b(?:talk|speak)(?:ing)?\s+in\s+(?!a\b|the\b|an\b|detail|private|person|future)\w+", re.I)

# The caller's answer starts with a clear yes ("हां, साढ़े बारह चलेगा") and takes nothing back
SAID_YES = re.compile(r"^\W*(?:(?:yes|हाय|aj[aá]|aha|yeah|yep|yup|ok|okay|sure|correct|right|ha|haa|haan|han|ji|jee|हाँ|हां|हा|जी|अच्छा|ठीक|सही|बिल्कुल|हो|होय|बरोबर|बरं|चालेल|चलेगा|fine|all? ?right|"
                      r"s[ií]|sì|claro|correcto|exacto|vale|oui|d'accord|exact|ja|genau|stimmt|richtig|да|верно|конечно|sim|certo|isso|esatto|giusto|evet|tamam|doğru|ya|benar|betul|klopt|tak|zgadza)"
                      r"(?![\w\u0900-\u0963\u0966-\u097F])|对|對|是的|好的|可以|没错|沒錯|确认|確認|はい|ええ|そうです|네|예|맞|좋아|ใช่|ถูกต้อง|ಹೌದು|ಸರಿ|അതെ|ശരി|হ্যাঁ|হাঁ|হ্যা|ঠিক|હા|ਹਾਂ|అవును|సరే|نعم|أجل|ہاں|جی)", re.I)
BUT_NO = re.compile(r"\b(no|not|but|wait|change|instead|nahi|nako|pero|cambi\w*|non|mais|nein|nicht|aber|нет|не|но|não|mas|ma|hayır|ama|değil|tidak|bukan|tapi|nee|niet|maar|nie|ale)\b|"
                    r"नहीं|नही|लेकिन|मगर|रुक|बदल|नाही|नको|पण|थांब|不是|不对|不對|但|等|いいえ|違|でも|ちょっと|아니|하지만|잠깐|ไม่|แต่|ಇಲ್ಲ|ಆದರೆ|ഇല്ല|പക്ഷേ|(?<!\S)না(?!\S)|কিন্তু|નહીં|(?<!\S)ના(?!\S)|પણ|ਨਹੀਂ|ਪਰ|కాదు|వద్దు|కానీ|(?<!\S)لا(?!\S)|لكن|نہیں|لیکن", re.I)

# "11 बजे", "11点", "11時", "11 Uhr", "11h", "at 11": a full hour said without ":00"
FULL_HOUR = re.compile(r"(?<![\d:.])(\d{1,2})(?=\s*(?:बजे|वाजता|वाजे|時(?!間|\d|半)|点(?!\d|半)|點(?!\d|半)|시(?!간|\s*\d|\s*반)|uhr\b|uur\b|h\b(?!\s*\d)|o'clock|[ap]\.?m\b|ಗಂಟೆ|മണി|น\.|টা|વાગ્યે|વાગે|ਵਜੇ|గంటల|بجے|صباح|مساء))"
                       r"|\b(?:at|alle|às|as|a las|um|om|saat|pukul|jam|o|в)\s+(\d{1,2})(?![\d:.]*\d|\s*(?:h\b|uhr|uur|[ap]\.?m\b|o'clock))", re.I)
TWO_TIMES = re.compile(r"\d{1,2}(?:[:.]\d{2})?\s*(?:,|or|या|किंवा|o|u|ou|oder|или|e|of|lub|veya|atau|或|还是|か|または|또는|หรือ|ಅಥವಾ|അല്ലെങ്കിൽ)\s*(?:a las |às |à |um |om |alle )?\d{1,2}(?=\s*(?:बजे|वाजता|[:.]\d{2}|時|点|點|시|uhr|uur|h\b|[ap]\.?m|\W*$))", re.I)

CANCEL_WORDS = re.compile(r"cancel|delete|remove|won'?t come|can'?t (come|make)|not coming|हटा|डिलीट|नहीं आ (?:सक|पा)|नहीं आऊं|काढून|येऊ शकत नाही|येणार नाही|कॅन्सल|कैंसिल|रद्द|कैंसल|कॅन्सल|anular|annul|stornier|キャンセル", re.I)
# What a real caller of a clinic talks about, in the languages written with Latin letters. Misheard Hindi has none of it.
TOPIC = re.compile(r"\b(soy|me llamo|quisiera|quiero|podr[ií]a\w*|once|media|je voudrais|je suis|ich (?:bin|möchte)|vorrei|sono|gostaria|citas?|cit[aá]|dent\w*|diente\w*|muela\w*|revisi[oó]n|mañana|reserv\w*|cancel\w*|hor[ao]s?|lunes|martes|rendez|demain|dents?|contr[oô]l\w*|heures?|"
                   r"termin\w*|zahn\w*|morgen|uhr|consulta\w*|amanh[ãa]|marcar|appuntament\w*|domani|visita|afspraak|tand\w*|wizyt\w*|z[ęe]b\w*|jutro|godzin\w*|"
                   r"randevu\w*|diş\w*|yarın|saat|janji|gigi|besok|jam|español|français|deutsch|italiano|português|nederlands|polski|türkçe)\b", re.I)
SAYS_TAKEN = re.compile(r"(not|isn'?t|no longer) (available|free)|unavailable|already (booked|taken)|(उपलब्ध|खाली|फ्री) नहीं|व्यस्त|(आधीच|पहले से|पहले ही)\s+(ही\s+)?(बुक|भर|आरक्षित|घेत|ले ली)|"
                        r"ya está (reservad|cogid)|déjà (pris|réservé)|(schon|bereits) (vergeben|gebucht)|já está (reservad|marcad)|既に|すでに|"
                        r"(उपलब्ध|रिकाम[ीा]|मोकळ[ीा]|खाली|फ्री|शिल्लक) ना?ही"
                        r"|no (está|hay|es) (disponible|libre)|ocupad[oa]|(pas|plus) (disponible|libre)|nicht (mehr )?(frei|verfügbar)|belegt|não está (disponível|livre)|non è (disponibile|liber[oa])|"
                        r"niet (meer )?(beschikbaar|vrij)|niedostępn|zajęt|müsait değil|dolu\b|tidak (tersedia|kosong)|занят|недоступ|空いて(い)?(ない|ません)|埋まって|예약이? ?(다 )?찼|불가능|ไม่ว่าง", re.I)

# "Your appointment is booked" in the call languages. On 28 December she said it after an unclear answer, before any booking.
SAYS_BOOKED = re.compile(r"\b(is|are|been|you're|i've|i have|now) (now |all |successfully )?(booked|confirmed|scheduled|set)\b|नोंदवल|बुक (कर दी|कर दिया|हो गई|हो गया|केल|झाल)|(पक्की|नक्की|निश्चित|कन्फर्म) (है|हो गई|कर दी|झाली|केली|आहे)|"
                         r"(está|queda|ha sido|he) (reservad|confirmad|agendad)|(est|c'est|ai) (bien )?(réservé|confirmé)|ist (gebucht|bestätigt|eingetragen)|habe .{0,40}(gebucht|eingetragen)|está (marcad|confirmad|agendad)|"
                         r"(予約|ご予約).{0,12}(しました|いたしました|完了|承りました)|(è|stato) (prenotat|confermat)|забронирован|записал|예약(이|을)? ?(되었|완료|했)|is (geboekt|bevestigd)|zarezerwowan|umówion|sudah (dipesan|dijadwalkan)|onaylandı|จอง\S*เรียบร้อย|(নিশ্চিত|বুক|কনফার্ম)\s*(করা\s*)?(হয়েছে|হয়ে গেছে|করেছি)|(બુક|કન્ફર્મ)\s*(થઈ|કરી)|(ਬੁੱਕ|ਪੱਕੀ)\s*(ਹੋ|ਕਰ)|బుక్ (అయింది|చేశాను|చేయబడింది)|(ಬುಕ್|ಕಾಯ್ದಿರಿಸ)\S* (ಆಗಿದೆ|ಮಾಡ)|ബുക്ക് ചെയ്തു|"
                         r"已(经|經)?(为您|為您|帮您)?(预约|預約|预订|確認|确认)|预约(好了|成功)|(تم|لقد تم) (ال)?(حجز|تأكيد)|بک (ہو گئی|ہو گیا|کر دی)", re.I)
# iPhone call screening answers for the person: "record your name and reason for calling, I'll see if this person is available"
SCREENING = re.compile(r"reason for calling|(record|state|say) your name|see if this person is available|र[ीि][जझ़]*न फ[ॉो]र|रेकॉर्ड यु\S* नेम", re.I)
NAME_INTRO = re.compile(r"^\W*(my (full )?name is|name is|मेरा (पूरा )?नाम|माझ[ंेा] (पूर्ण )?नाव|me llamo|mi nombre es|je m'appelle|ich heiße|mein name ist)", re.I)
BUTS = re.compile(r"\b(but|pero|mais|aber|mas|ma|ama|tapi|maar|ale|но)\b|लेकिन|मगर|पण|但|でも|하지만|แต่", re.I)
HELLO = re.compile(r"\W*(al+[oóô]|hall?o|हॅलो|हैलो|हेलो)\W*", re.I)
# A short answer that names the service, as phone hearing writes it
SAID_SERVICE = (("Tooth pain / emergency", re.compile(r"tooth ?ache|pain|दर्द|दुख", re.I)), ("Dental check-up", re.compile(r"check ?-?up|चेक ?-?अप|चेकअप|तपासणी|जांच|जाँच", re.I)), ("Teeth cleaning", re.compile(r"clean|क्लीन|सफाई|सफ़ाई|स्वच्छता", re.I)), ("Filling", re.compile(r"\bfilling|फिलिंग|फीलिंग", re.I)))
WEEKDAY = re.compile(r"(sun|mon|tues|wednes|thurs|fri|satur)day|today|tomorrow", re.I)

# The model wrote our name in Marathi letters as "सॅमसंग डेंटल क्लिनिक" (Samsung) on 26 December
_OUR = r"(?!(?:आमच|आपल|हमार|अपन|इस|या|एक|our|the|a|this|your)\S*\s)"
WRONG_NAME = re.compile(rf"(?<![\w\u0900-\u0963\u0966-\u097F]){_OUR}[\w\u0900-\u097F]+\s+(?:ड[ेैॅ](?:ं|न्)ट\S*\s+(?:क्लिनिक|क्लीनिक|क्लिनीक)|dental clinic)", re.I)


def own_name(text: str) -> str:
    """Whatever stands before "Dental Clinic" becomes the real name; an ending like -मधून stays."""
    return WRONG_NAME.sub(lambda m: NAME + " " if re.match(r"[\u0900-\u097F]", text[m.end():m.end() + 1]) else NAME, text) if NAME.endswith("Dental Clinic") and NAME.count(" ") == 2 else text


LIVE_TOOLS = types.Tool(function_declarations=[f for f in TOOLS.function_declarations if f.name != "switch_language"])

TODAY_WORDS = re.compile(r"today|मुजाज|मुझाज|tonight|this (?:morning|afternoon|evening)|\baaj\b|आज|hoy|aujourd|heute|今日|今天|오늘|oggi|hoje|сегодня|bugün|hari ini|hôm nay|วันนี้|vandaag|dzi[sś]|இன்று|ఈరోజు|ఈ రోజు|ಇಂದು|ഇന്ന്", re.I)

def full_code(value) -> str | None:
    """The model sometimes writes "mr" or "Marathi" instead of "mr-IN". Returns the code we use, or None."""
    v = str(value or "").strip().replace("_", "-").lower()
    if not v:
        return None
    for test in (lambda c: c.lower() == v, lambda c: c.split("-")[0].lower() == v.split("-")[0], lambda c: LANGS[c].lower().split(" (")[0] == v.split(" (")[0]):
        hit = next((c for c in LANGS if test(c)), None)
        if hit:
            return hit
    return None


class Agent:
    @property
    def lang(self) -> str:
        return self._lang

    @lang.setter
    def lang(self, value):
        """Only a language we know can be set, so one odd word from the model can't break the rest of the call."""
        self._lang = full_code(value) or getattr(self, "_lang", "en-IN")

    def __init__(self, book: AppointmentBook, caller: str = "unknown", on_language=None, on_booked=None, on_callback=None):
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
        self.book, self.caller = book, caller
        self.lang, self.ended = "en-IN", False
        self.on_language, self.on_booked, self.on_callback = on_language, on_booked, on_callback
        self.tool_log: list[str] = []  # for evals
        self.pending = None   # booking details waiting for the caller's yes
        self.read_back_args = None      # (key, the exact details) of that booking, so a yes can book it without the model
        self.turn = 0
        self.history: list[types.Content] = []
        self.last_user = ""
        self.said: list = []   # (turn, text) the caller actually heard, for read-back checks
        self.acting = False   # True once a reply has changed something real (booked, cancelled…)
        self.live_call = False   # set by the phone server: enables the speech-recognition guards
        self.langs_used = {"en-IN", "en-US", "en-GB"}
        self.pending_lang = None
        self.last_heard = (None, 0)
        self.cancel_doubted = False
        self.has_booking = False    # a booking was made, found or changed in this call
        self.renamed = 0
        self.stay_on = -1           # the turn in which hanging up was refused: the caller never said they were done
        self.job = None             # set when we phoned this person for the owner (outcall.Job)
        self.full_name = ""         # the longest name we were given for the booking
        self.spelled_turn = -1
        self.known_spellings: list = []      # every word they spelled in this call, oldest first
        self.asked_surname = False
        self.asked_spelling = 0
        self.spelling = ""          # the name as the caller spelled it, letter by letter
        self.day_asked = False      # she already asked "which day?" because nobody had said "today"
        self.doubted = set()        # names the caller doesn't seem to have said
        self.owner_told = -1        # turn in which a message really went to the owner
        self.asked_language = -1    # turn in which she asked "which language?"
        self.owner_checked = -1     # turn in which a callback was questioned once
        self.last_words = 0
        self.verified: set[str] = set()     # start times of bookings the caller proved are theirs
        self.lookup_misses = 0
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
        if any(r.get(k) for k in ("booked", "changed", "bookings", "already_has_this_booking", "corrected", "name_on_booking", "cancelled")):
            self.has_booking = True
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
                code = full_code(a.get("code"))
                if self.live_call and code and code.split("-")[0] == self.lang.split("-")[0]:
                    return {"ok": True, "language": LANGS[self.lang]}          # already done from the caller's words
                if not code:
                    return {"ok": False, "language": LANGS[self.lang], "instruction": f"That is not a language you have. Keep speaking {LANGS[self.lang]}."}
                if self.live_call and code.split("-")[0] != self.lang.split("-")[0] and not self._asked_for(code):
                    now = LANGS.get(self.lang, self.lang)
                    return {"ok": False, "language": now,
                            "instruction": f"The caller is speaking {now}. Reply ONLY in {now}. If their words made no sense, politely say you didn't catch that and ask them to repeat."}
                self.pending_lang = None
                self.langs_used.add(code)
                self.lang = code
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
                        over = datetime.combine(d, t, TZ) <= datetime.now(TZ)
                        r["reason"] = "That time is already over." if over else self.book.why_unavailable(d, t) or "Another customer has booked it."
                        r["instruction"] = ("Give only the reason above, never another one. If the caller says they ALREADY HAVE a booking at this time, it may be theirs: call find_my_bookings with their name, "
                                            "this day and this time. Otherwise say the time is taken and offer free ones.")
                elif not free:
                    self.refused_turn = self.turn
                return r
            if name == "book_appointment" and self.live_call and parse_day(a.get("day", "")) == datetime.now(TZ).date() \
                    and not self.day_asked and not TODAY_WORDS.search(" ".join(self.user_texts)) and not self._said_today():
                # Once only. On 26 December "मुझे आज" was heard as "मुजाज" and she asked for the day nine times. From the
                # second time on, the read-back names the day and the caller's yes decides.
                self.day_asked = True
                return {"booked": False, "instruction": "The caller never said 'today'. Ask which day they want (in their language) before booking."}
            if name == "book_appointment":
                if a["name"].strip().lower() in ("", "visitor", "caller", "guest", "unknown", "访客", "客人", "customer"):
                    return {"booked": False, "instruction": "Ask the caller for their name first, then read back the details."}
                if self.live_call and not self.spelling and a["name"] not in self.doubted and not was_said(a["name"], [*self.user_texts, self.last_user]):
                    self.doubted.add(a["name"])        # once: a spelled-out name can be right without matching
                    return {"booked": False, "instruction": f"The caller did not say the name {a['name']}. Ask for their name. Only if they really gave it, call this again."}
                a["name"] = without_titles(a["name"])
                if self.live_call and WEEKDAY.fullmatch(a["name"].split()[0]) and self.spelled_turn != self.turn and a["name"] not in self.doubted:
                    self.doubted.add(a["name"])
                    return {"booked": False, "instruction": f"'{a['name']}' is a misheard name (a day of the week). Ask them to spell their name letter by letter."}
                a["name"] = " ".join(w.capitalize() if len(w) > 2 and w.isupper() and w.isascii() else w for w in a["name"].split())      # "Swapnil JOSHI"
                if self.live_call:
                    self._note_spelling(self.last_user)
                    a["name"] = self._true_name(a["name"], self.full_name)
                    missing = self._missing_surname(a["name"])
                    if missing:
                        return missing
                self.full_name = a["name"]
                if self.live_call and self.spelled_turn == self.turn and not SAID_YES.search(self.last_user):
                    a["caller_confirmed"] = False         # spelling a name is not a yes: read the letters back first
                d, t = parse_day(a["day"]), parse_time(a["time"])
                key = (a["name"].strip().lower(), a["service"], d.isoformat(), t.strftime("%H:%M"))
                if t not in self.book.slots_for(d):
                    self.pending = None
                    own = [b for b in self._my_bookings(a["name"], d, t) if (b["day"], b["time"]) == (d.isoformat(), t.strftime("%H:%M"))]
                    if own:        # "I have booked 3:30, Sanjay Desai": that time is taken by the caller's own booking
                        return {"booked": False, "already_has_this_booking": True, "booking": own[0],
                                "instruction": "This is the caller's OWN booking from before. Tell them you found it and ask if they want to change the time, cancel it, or keep it."}
                    self.refused_turn = self.turn
                    return {"booked": False, "reason": self.book.why_unavailable(d, t) or "That exact time is not free.",
                            "free_slots_that_day": [self._both_clocks(x) for x in self.book.slots_for(d)],
                            "instruction": "Tell the caller this exact time is not free and offer these times. Never book a different time without asking."}
                gate_ok = self.pending is not None and self.pending[0] == key and self.pending[1] < self.turn
                if not gate_ok and a.get("caller_confirmed") and (self._read_back_earlier(t) or self._caller_restated(t, a["name"])):
                    gate_ok = True   # we already read this exact time back to the caller in an earlier turn
                if not gate_ok and self._read_back_earlier(t) and SAID_YES.search(self.last_user) and not BUT_NO.search(self.last_user):
                    gate_ok = a["caller_confirmed"] = True      # we asked about this time and they said yes: don't ask again
                if not a.get("caller_confirmed") or not gate_ok:
                    if not a.get("caller_confirmed") and not a.get("name_corrected") and self.spelled_turn != self.turn and self.said and self.said[-1][0] == self.turn - 1 and self._read_back_earlier(t) \
                            and any(p in self.said[-1][1] for p in self._time_pats(t)) \
                            and (not self.live_call or was_said(a["name"], [self.said[-1][1]])):      # without the name it was no read-back
                        # we asked this in our last reply without using the tool; don't ask the same thing twice
                        return {"booked": False, "time_is_free": True, "status": "already_read_back",
                                "instruction": "You read this time back in your last reply. If the caller's latest message is a clear yes, call book_appointment again NOW with the same details and caller_confirmed=true. If it is not a clear yes, answer what they said instead."}
                    self.pending, self.read_back_args = (key, self.turn), (key, dict(a))
                    when = f"{d.strftime('%A %d %B')} at {t.strftime('%-I:%M %p')}"
                    if self.live_call:
                        self.quick = speech.read_back(self.lang, self._spoken_name(a), a["service"], d, t, self.cancelled_turn == self.turn)
                        if self.quick and self.spelled_turn == self.turn:       # they just spelled it: let them hear the letters, once
                            fixed = next((w for w in a["name"].split() if self.spelling.lower().startswith(w.lower())), "")
                            self.quick = self.quick.replace(",", f", {'-'.join(fixed.upper())},", 1) if fixed else self.quick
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
                return self._find(a)
            if name == "change_booking":
                return self._change(a)
            if name == "correct_name":
                self._note_spelling(self.last_user)
                a["new_name"] = without_titles(a["new_name"])
                d, t = parse_day(a["day"]), parse_time(a["time"])
                mine = [b for b in self._my_bookings(a.get("name", ""), d, t) if (b["day"], b["time"]) == (d.isoformat(), f"{t:%H:%M}")]
                waiting = self.pending[0] if self.pending and len(self.pending[0]) == 4 else None
                if waiting and waiting[2:] == (d.isoformat(), f"{t:%H:%M}"):      # not booked yet: read it back again with the right name
                    self.pending = None
                    return await self._run_tool("book_appointment", {"name": self._true_name(a["new_name"], waiting[0].title()), "service": waiting[1], "day": a["day"],
                                                                     "time": a["time"], "name_corrected": True, "name_in_caller_script": a.get("name_in_caller_script", "")})
                if not mine and self.live_call and "book_appointment" not in self.tool_log and t in self.book.slots_for(d):
                    return {"corrected": False, "instruction": "Nothing is booked yet, so there is nothing to correct. Don't say that no booking was found. "
                                                               f"Call book_appointment NOW with the name {self.spelling or a['new_name']} and caller_confirmed=false."}
                if not mine:
                    return {"corrected": False, **self._not_found()}
                old = mine[0]["name"]
                self._note_spelling(self.last_user)
                new = self._true_name(a["new_name"], old)
                missing = self._missing_surname(new)
                if missing:
                    return missing
                adds = len(new.split()) > len(old.split()) and all(any(_fits(o.lower(), w.lower()) for w in new.split()) for o in old.split()) and all(was_said(w, [*self.user_texts, self.last_user]) for w in new.split())      # "and my surname is Desai"
                if self.live_call and self.spelled_turn != self.turn and not adds and (self.renamed or WEEKDAY.fullmatch(new.split()[0]) or self.spelling or not was_said(a["new_name"], [self.last_user])):
                    self.asked_spelling += 1
                    if self.asked_spelling > 2:       # don't go round and round: the clinic can fix a letter
                        self.asked_spelling = 0
                        self.book._event("check_name", name=old, phone=self.caller, service=mine[0]["service"], lang=self.lang, start=datetime.combine(d, t, TZ).isoformat())
                        self.quick = speech.name_later(self.lang, old)
                        return {"corrected": False, "name_on_booking": old, "owner_told": True, "instruction": "Say the booking is safe, that the clinic was asked to check the spelling, and ask if there is anything else."}
                    # They spelled it before, or only said "that's wrong": never guess a new spelling
                    self.quick = speech.ask_spelling(self.lang, old)
                    return {"corrected": False, "name_on_booking": old, "instruction": f"Say the booking has the name {old}, letter by letter, and ask them to spell it if that is wrong. Don't change it by guessing."}
                if new.casefold() == old.casefold():
                    if self.live_call:
                        self.quick = speech.name_is(self.lang, old, self._spoken_name({"name": old, "name_in_caller_script": a.get("name_in_caller_script", "")}))
                    return {"corrected": False, "name_on_booking": old, "instruction": f"The booking already says {old}. Ask them to spell the right name letter by letter. Don't offer to cancel."}
                self.pending = None
                if not self.book.rename(datetime.combine(d, t, TZ).isoformat(), new):
                    return {"corrected": False, "instruction": "Say it didn't work and ask them to repeat the name."}
                self.renamed += 1
                if self.live_call:
                    self.quick = speech.name_fixed(self.lang, new, next((w for w in new.split() if w not in old.split()), new.split()[0]), self._spoken_name({"name": new, "name_in_caller_script": a.get("name_in_caller_script", "")}))
                return {"corrected": True, "name_on_booking": new, "instruction": "Say the corrected name, spell the changed part once, and ask if there is anything else."}
            if name == "cancel_booking" and self.live_call and self.lang[:2] in ("en", "hi", "mr") and not self.cancel_doubted \
                    and not CANCEL_WORDS.search(" ".join([*self.user_texts, self.last_user, *(x for _, x in self.said[-1:])])) \
                    and not (self.pending and self.pending[0][0] == "cancel"):
                self.cancel_doubted = True         # 27 December: "fix the spelling" was answered with "shall I cancel it?"
                return {"cancelled": False, "instruction": "The caller never asked to cancel, so don't mention cancelling. If the NAME is wrong use correct_name; if they want another time use change_booking; otherwise ask what they need."}
            if name == "cancel_booking":
                d, t = parse_day(a["day"]), parse_time(a["time"])
                key = ("cancel", d.isoformat(), t.strftime("%H:%M"))
                mine = [b for b in self._my_bookings(a.get("name", ""), d, t) if b["day"] == d.isoformat() and b["time"] == t.strftime("%H:%M")]
                if not mine:
                    return {"cancelled": False, **self._not_found()}
                last = self.said[-1] if self.said else (0, "")
                agreed = (self.live_call and last[0] == self.turn - 1 and CANCEL_WORDS.search(last[1]) and self._read_back_earlier(t)
                          and SAID_YES.search(self.last_user) and not BUT_NO.search(self.last_user))      # we asked, they said yes: don't ask twice
                if not agreed and (not a.get("caller_confirmed") or self.pending is None or self.pending[0] != key or self.pending[1] >= self.turn):
                    if self.live_call:
                        self.quick = speech.ask_cancel(self.lang, mine[0]["service"], d, t)
                    self.pending = (key, self.turn)
                    return {"cancelled": False, "status": "needs_caller_confirmation",
                            "read_back": f"{mine[0]['service']} on {mine[0]['when']}",
                            "instruction": "Ask the caller to confirm they want to cancel THIS booking. Do not say it is cancelled yet."}
                self.pending = None
                ok = self.book.cancel(self.caller, mine[0]["name"], d, t)
                self.cancelled_turn = self.turn if ok else -1
                return {"cancelled": ok} if ok else {"cancelled": False, "reason": "No matching booking found."}
            if name == "request_owner_callback":
                self.owner_told = self.turn
                self.book.add_callback(self.caller, a.get("name", ""), a["reason"], bool(a.get("urgent")), self.lang)
                if self.on_callback:
                    await self.on_callback(a)
                if self.live_call:   # never hang up on a caller just because one question needs the owner
                    return {"ok": True, "instruction": "In ONE short reply, ONLY in the caller's language, tell them you'll ask the owner and get back to them, then ask if there is anything else you can help with. Do NOT call end_call and do NOT say goodbye now."}
                return {"ok": True, "instruction": "In ONE short reply, ONLY in the caller's language (no English unless they speak English), tell them: you'll ask the owner and get back to them; nice to meet them; have a good day; bye. Then call end_call."}
            if name == "end_call":
                if self.live_call and not BYE_WORDS.search(self.last_user):
                    self.stay_on = self.turn
                    return {"ok": False, "instruction": "The caller has not said goodbye or that they are done. Don't hang up: ask if there is anything else you can help with."}
                self.ended = True
                return {"ok": True, "note": "Call is over. Say nothing more; never describe the hang-up."}
        except (ValueError, KeyError) as e:
            return {"error": str(e)}
        return {"error": "unknown tool"}

    # ---- bookings from an earlier call
    def _my_bookings(self, name="", day=None, at=None) -> list[dict]:
        """Upcoming bookings this caller may see: made from the same phone number or in this call, or proven by
        name + day + time. A name alone is never enough, because anyone could say it."""
        out, now = [], datetime.now(TZ)
        for b in self.book.upcoming_between(now, now + timedelta(days=366)):
            s = b["start"]
            if name and day and at and s[:16] == f"{day.isoformat()}T{at:%H:%M}" and same_person(name, b["name"]):
                self.verified.add(s)
            if s in self.verified or (b["phone"] == self.caller and self.caller not in ("", "unknown", "anonymous")):
                out.append({"name": b["name"], "service": b["service"], "when": datetime.fromisoformat(s).strftime("%A %d %B, %-I:%M %p"), "day": s[:10], "time": s[11:16]})
        return out

    def _not_found(self) -> dict:
        self.lookup_misses += 1
        if self.lookup_misses >= 3:
            self.owner_checked = self.turn      # after three wrong tries the owner may be asked
            return {"reason": "Not found after several tries.", "instruction": "Don't guess any more. Say you can't find it with these details, and offer that the owner calls them back (request_owner_callback)."}
        return {"reason": "No booking matches that name, day and time.", "instruction": "Say you can't find it with these details and ask them to check the name, the day and the time. "
                "Never say which bookings exist, and never offer to look up other names."}

    def _find(self, a) -> dict:
        day = parse_day(a["day"]) if a.get("day") else None
        at = parse_time(a["time"]) if a.get("time") else None
        mine = self._my_bookings(a.get("name", ""), day, at)
        exact = [b for b in mine if (not day or b["day"] == day.isoformat()) and (not at or b["time"] == f"{at:%H:%M}")]
        if exact or mine:
            return {"bookings": exact or mine, "instruction": "Tell the caller what you found. For another time use change_booking, to cancel use cancel_booking. If they want a change but gave no new time, ask for it."}
        missing = [w for w, v in (("name", a.get("name")), ("day", day), ("time", at)) if not v]
        if missing:
            if self.live_call:
                self.quick = speech.ask_details(self.lang, missing)
            return {"result": "NOT CHECKED: details are missing, so you do not know if such a booking exists", "need": missing,
                    "instruction": f"Never say yes or no about a booking. If the caller asks about another person's appointment, say you can't share that. To protect customers, ask the caller for the {' and the '.join(missing)} of their booking. Then call this again with name, day and time."}
        return {"bookings": [], **self._not_found()}

    def _asked_to_move(self, old: datetime) -> datetime | None:
        """She asked in her own words "from 3 PM on the 29th to 4 PM?": the new time, if exactly one was offered for that same day."""
        turn, text = self.said[-1] if self.said else (-1, "")
        text = text.translate(str.maketrans("०१२३४५६७८९", "0123456789"))
        if turn != self.turn - 1 or not re.search(r"[?？؟]", text) or TWO_TIMES.search(text) or re.search(r"\bor\b|किंवा|\sया\s|\sकि\s" + (r"|\sकी\s" if self.lang == "mr-IN" else ""), text):
            return None
        found = {(int(h), int(m)) for h, m in re.findall(r"(?<!\d)(\d{1,2})[:.](\d{2})(?!\d)", text)}
        rest = re.sub(r"\d{1,2}[:.]\d{2}", " ", text)
        found |= {(int(x or y), 0) for x, y in FULL_HOUR.findall(rest)}
        if {int(n) for n in re.findall(r"\d+", FULL_HOUR.sub(" ", rest))} - {old.year} != {old.day}:
            return None                               # another day, or no day at all: the usual read-back comes first
        times = {(h + 12 if h < OPEN.hour else h, m) for h, m in found if h < 24 and m in (0, 30)}
        fresh = times - {(old.hour, old.minute)}
        if len(times) != len(found) or len(fresh) != 1 or (len(times) != 2 and not self.job):      # in a call about this booking, "4 PM?" is enough
            return None
        h, m = fresh.pop()
        return old.replace(hour=h, minute=m) if h < 24 else None

    async def _plain_yes(self, text: str) -> str:
        """A plain yes to "is everything right?" or "shall I move it to 4?" needs no model: no waiting, no request used."""
        if not (SAID_YES.search(text) and not BUT_NO.search(text) and not NOT_ME.search(text) and not spelled(text) and "?" not in text and langid.size(text) <= 5 and not re.search(r"\d|बजे|वाजता|वाजले", text)):
            return ""
        if self._booking_pending(self.turn - 1) and self.read_back_args and self.read_back_args[0] == self.pending[0]:
            args = self.read_back_args[1]
            if speech.booked(self.lang, args["name"], args["service"], parse_day(args["day"]), parse_time(args["time"])) is None:
                return ""                             # other languages: the model says it in that language
            self.acting = True
            r = await self._run_tool("book_appointment", {**args, "caller_confirmed": True})
            return (self.quick or "") if r.get("booked") else ""
        old = new = None
        if self.pending and self.pending[0][0] == "change":
            if self.pending[1] == self.turn - 1:
                old, new = (datetime.fromisoformat(x) for x in self.pending[0][1:3])
        elif self.job and self.job.kind == "move" and not self.pending:
            old = self.job.old
            new = self._asked_to_move(old)
        if not new or speech.changed(self.lang, "", new.date(), new.time()) is None:
            return ""                                 # other languages: the model says it in that language
        self.acting = True
        r = await self._run_tool("change_booking", dict(old_day=old.date().isoformat(), old_time=f"{old:%H:%M}", new_day=new.date().isoformat(), new_time=f"{new:%H:%M}", caller_confirmed=True))
        return speech.changed(self.lang, r["service"], new.date(), new.time()) if r.get("changed") else ""

    def _change(self, a) -> dict:
        od, ot, nd, nt = parse_day(a["old_day"]), parse_time(a["old_time"]), parse_day(a["new_day"]), parse_time(a["new_time"])
        mine = [b for b in self._my_bookings(a.get("name", ""), od, ot) if (b["day"], b["time"]) == (od.isoformat(), f"{ot:%H:%M}")]
        if not mine:
            return {"changed": False, **self._not_found()}
        b, old, new = mine[0], datetime.combine(od, ot, TZ), datetime.combine(nd, nt, TZ)
        if old == new:
            return {"changed": False, "reason": "That is the time they already have.", "instruction": "Ask which other time they want."}
        if nt not in self.book.slots_for(nd):
            self.pending, self.refused_turn = None, self.turn
            return {"changed": False, "reason": self.book.why_unavailable(nd, nt) or "The new time is not free.", "old_booking": "unchanged",
                    "free_slots_that_day": [self._both_clocks(x) for x in self.book.slots_for(nd)], "instruction": "Say the new time is not free, that the old booking stays, and offer free times."}
        key = ("change", old.isoformat(), new.isoformat())
        asked = (self.pending is not None and self.pending[0] == key and self.pending[1] < self.turn) or self._asked_to_move(old) == new
        words = re.sub(r"change|बदल\S*", "", self.last_user, flags=re.I)        # "yes, change it" is a yes
        if not asked or not (a.get("caller_confirmed") or (self.live_call and SAID_YES.search(words) and not BUT_NO.search(words))):
            self.pending = (key, self.turn)
            if self.live_call:
                self.quick = speech.ask_change(self.lang, b["service"], (od, ot), (nd, nt))
            return {"changed": False, "new_time_is_free": True, "status": "needs_caller_confirmation",
                    "read_back": f"{b['service']}: from {b['when']} to {new.strftime('%A %d %B, %-I:%M %p')}",
                    "instruction": "The new time IS free. In ONE question, read back the old and the new day and time and ask if you should change it. It is not changed yet."}
        self.pending = None
        if not self.book.change(old.isoformat(), new):
            return {"changed": False, "reason": "That time was just taken.", "instruction": "Say the old booking is unchanged and offer another time."}
        self.verified.discard(old.isoformat())
        self.verified.add(new.isoformat())
        if self.live_call and langid.size(self.last_user) <= 9 and "?" not in self.last_user:
            self.quick = speech.changed(self.lang, b["service"], nd, nt)
        return {"changed": True, "service": b["service"], "when": new.strftime("%A %d %B, %-I:%M %p")}

    # ---- we phoned the customer for the owner
    def begin_outcall(self, job):
        """Everything she must know before the customer says hello."""
        b, self.job, self.lang, self.chosen = job.booking, job, job.lang, job.lang.split("-")[0]
        self.langs_used.add(job.lang)
        self.verified.add(b["start"])
        self.full_name, self.owner_told, self.day_asked = b["name"], 0, True
        self.doubted.add(b["name"])
        old, slot = job.old, lambda t: t.strftime("%A %Y-%m-%d %H:%M")
        if job.kind == "move":
            task = (f"The clinic asks to move their {b['service']} from {slot(old)} to {slot(job.new)}. " + ("The doctor can't do the old time, so it can't stay there. " if job.busy else "")
                    + "Nothing has changed yet. If the time doesn't suit them, ask which other time would, and offer free times. If they agree, or choose another free time, use change_booking (old day and time, new day and time). "
                    + ("Only if they refuse other times too, say you will tell the doctor." if job.busy else "If they don't want to change, say kindly that the booking stays as it is."))
        else:
            task = (f"Their {b['service']} on {slot(old)} was cancelled by the clinic, because {job.reason or 'the doctor is not available'}. Offer free times. "
                    f"If they choose one, use book_appointment with the name {b['name']} and the service {b['service']}.")
        self.history = [types.Content(role="user", parts=[types.Part(text=f"(system: YOU phoned this customer for the clinic; they did not call you. Customer: {b['name']}. {task} "
                                                                          f"If they ask why: {job.reason or 'the doctor is not available then' if job.busy or job.reason or job.kind == 'cancel' else 'the clinic is rearranging its schedule'}. You know nothing more, so never invent another reason. "
                                                                          "Don't ask for their name or the service again. Be brief and apologise once for the trouble.)")]),
                        types.Content(role="model", parts=[types.Part(text=job.opening)])]

    def _outcall(self, text: str) -> tuple[str, str]:
        """The first steps of such a call, without the model: (what to say, '') or ('', a note for the model)."""
        job, no = self.job, BUT_NO.search(text)
        # "Yes, but you spell my name wrong": it is them (28 December: she said "wrong person" and hung up)
        name_wrong = SAID_YES.search(text) and re.search(r"spell|my name|स्पेल|नाम|नाव", text, re.I)
        real_no = BUT_NO.search(BUTS.sub(" ", text)) and not name_wrong
        them = SAID_YES.search(text) and not real_no and (name_wrong or not NOT_ME.search(text))
        same = self.lang == job.lang
        if job.phase == "who":
            if outcall.is_machine(text):
                job.result, self.ended = "voicemail", True
                self.tool_log.append("end_call")
                return job.voicemail, ""
            if them or not no and not NOT_ME.search(text) and (THATS_ME.search(text) or SAID_YES.search(text) or was_said_strict(job.booking["name"], text)):
                job.phase, job.asked_at = "ask", time.monotonic()
                return (job.proposal, "") if same else ("", f"(system: it is them. Now say this in {LANGS[self.lang]}: {speech.outcall('en-IN', job, NAME)[1]})")
            job.asked_who += 1
            if no or job.asked_who > 2:
                job.result, self.ended = "wrong_person", True
                self.tool_log.append("end_call")
                return job.wrong, ""
            return (job.opening, "") if same else ("", f"(system: say in {LANGS[self.lang]} that you are Daijobu from {NAME} and ask if you are speaking with {job.booking['name']}. Don't mention the booking yet.)")
        if job.phase == "ask" and SAID_YES.search(text) and not no and langid.size(text) <= 4 and not job.heard():
            job.asked_at = time.monotonic()          # a second "yes, speaking" while she was still explaining: not an answer yet
            return (job.proposal, "") if same else ("", f"(system: they spoke before you had finished. Say it again in {LANGS[self.lang]}: {speech.outcall('en-IN', job, NAME)[1]} Call no tool.)")
        # "Why?" ... "ठीक है": still a yes to our time, unless they refused, named a time, or she offered another one
        said = next((p.text for c in reversed(self.history) if c.role == "model" for p in c.parts or [] if p.text), "0")
        ours = {job.new.hour, job.new.hour % 12 or 12, job.new.minute, 0} if job.new else set()
        asked = job.phase == "ask" or {int(n) for n in re.findall(r"\d+", said)} <= ours
        job.phase = "talk"
        if no or re.search(r"\d|बजे|वाजता|वाजले", text):
            job.offer_open = False
        if job.kind == "move" and job.offer_open and asked and not self.pending and SAID_YES.search(text) and not no and "?" not in text and langid.size(text) <= 7 and not re.search(r"\d|बजे|वाजता|वाजले", text):
            if self.book.move(job.booking["start"], job.new):
                self.verified.add(job.new.isoformat())
                job.result, self.acting = "agreed", True
                self.tool_log.append("change_booking")
                self.book._event("agreed", **{**job.booking, "old": job.booking["start"], "start": job.new.isoformat(), "busy": job.busy})
                line = speech.changed(self.lang, job.booking["service"], job.new.date(), job.new.time())
                return (line, "") if line else ("", f"(system: they agreed and the booking IS moved now to {job.new:%A %d %B, %H:%M}. Say that, and ask if there is anything else. Call no tool.)")
            return "", "(system: they agreed, but that time was taken a moment ago. Say sorry and offer other free times.)"
        return "", self._calendar_says(text) if job.kind == "move" else ""

    def _calendar_says(self, text: str) -> str:
        """The times they named, checked in the calendar. A backup model once said a free 4 PM was "already booked" (27 December)."""
        day, facts = self.job.old.date(), []
        for h, m in speech.clock_times(self.lang, text):
            h = h + 12 if h < OPEN.hour else h
            if h < 24 and m in (0, 30) and (h, m) != (self.job.old.hour, self.job.old.minute):
                at = self.job.old.replace(hour=h, minute=m).time()
                facts.append(f"{h}:{m:02d} is {'FREE' if at in self.book.slots_for(day) else 'NOT free'}")
        return (f"(system: the calendar for {day:%A %d %B} ({day.isoformat()}): {'; '.join(facts)}. If they want a FREE one of these on that day, call change_booking NOW "
                "(caller_confirmed=false); don't ask in your own words first.)") if facts else ""

    def _note_spelling(self, text: str):
        """Remember the letters of this turn, repaired with everything said and spelled before."""
        letters = spelled(text)
        if letters and self.spelled_turn != self.turn:
            self.spelling, self.spelled_turn = understand(letters, text, [*self.user_texts, text], self.known_spellings), self.turn
            self.known_spellings += [w for w in self.spelling.split() if w not in self.known_spellings]

    def _true_name(self, given: str, old: str = "") -> str:
        """The full name from three sources: what the model heard now, the name we had, and the letters."""
        g, o, runs = given.split(), old.split(), self.spelling.split()
        near = lambda x, y: x.lower() == y.lower() or _fits(x.lower(), y.lower())
        base = o if len(o) > len(g) and (same_person(given, old) or all(any(near(w, r) for r in runs) for w in g)) else g
        known = [*self.known_spellings, *(r for r in runs if r not in self.known_spellings)]
        name = [next((k for k in reversed(known) if near(w, k)), w) for w in base]
        if len(runs) >= max(2, len(name)):
            return " ".join(runs)
        for r in runs:
            if r not in name:
                name = corrected(" ".join(name), r).split()
        return " ".join(name)

    def _missing_surname(self, name: str) -> dict | None:
        """They said "करन देसाई" and only "Karan" reached us: ask the model once to pass on both words."""
        both = surname_too(name, self.last_user) if self.live_call and len(name.split()) == 1 and not self.asked_surname else ""
        if not both:
            return None
        self.asked_surname = True
        return {"booked": False, "instruction": f"The caller said '{both}'. If the second word is their surname, call this again NOW with the full name (first name {name} plus the surname, in English letters). "
                                                "If it is not a surname, call this again with the same name."}

    def _spoken_name(self, a) -> str:
        """The name in the script of the voice that will say it: a Hindi voice says "रूपाली" better than "Rupali"."""
        own = (a.get("name_in_caller_script") or "").strip()
        # "ZAYDAN मतलब वेदांत": the misheard word must not be said for a name that was spelled out
        return own if own and script_of(own) == LANG_SCRIPT.get(self.lang, "latin") and (script_of(own) != "devanagari" or same_person(own, a["name"])) else a["name"].strip()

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
                busy = [self._both_clocks(t) for t in self.book.all_slots(d) if t not in self.book.slots_for(d) and (d > today or t > datetime.now(TZ).time())]
                rows.append(f"- {d.strftime('%A %d %B')} ({d.isoformat()}){tag}: {', '.join(free)}" + (f". TAKEN: {', '.join(busy)}" if busy else ""))
            d += timedelta(days=1)
            if len(rows) == 4:
                break
        return ("ALL FREE TIMES (use these directly, call check_availability only for later days):\n" + "\n".join(rows)
                + "\nA time in this list IS free. A time that is not in the list is taken: never offer it. When you offer times, pick at most three "
                  "from the list that fit what the caller asked (for 'between 12 and 3', only times from 12:00 to 15:00). "
                  "If the caller names two or more times ('2 or 3:30'), check each one against the list and offer exactly the ones that are free. "
                  "Appointments start only at :00 or :30. Write times in digits (1:30, not words). "
                  "If the caller picks a TAKEN time, say so at once and offer the nearest free ones, BEFORE you ask for the service or the name. "
                  "As soon as you know name, service, day and a time from the list, call book_appointment.")

    def _live_config(self):
        """Live calls: today's free times and the language are already in the instructions, so most
        replies need one Gemini request instead of two or three (faster, and saves the free quota)."""
        extra = (f"\n\nLIVE CALL: there is no tool for changing the language, it happens by itself. The voice is already set to {LANGS[self.lang]}. "
                 f"Reply only in {LANGS[self.lang]}.\n{self._free_times()}\n"
                 f"SHORT: at most 20 words, and only ONE question in each reply. Ask in this order for what is missing: day, time, service, name. "
                 f"The clinic is always called {NAME}, written exactly like that in Latin letters.\n"
                 "NAME: until the caller has told you their own name, never call them by any name: ask for it.\n"
                 "MISHEARD WORDS: speech recognition swaps short answers for words that sound alike. When an odd answer sounds like "
                 "something you just offered or asked, take it as that and check it in your reply instead of asking again. Real examples: "
                 "'CPM' = 3 PM; 'services' or 'service package' after you asked for a date = सव्वीस (26); 'rate' or 'रात करके' = रद्द (cancel); 'con phone call' = confirm करा; 'the new 1' = धन्यवाद (thank you); 'Caín Acuraude' or 'Roberto Braude' = काही नको, राहू दे (no, nothing else).")
        # On calls the code sets the voice. Rules about the switch_language tool only made the model waste a request on it.
        base = "\n".join(l for l in self.config.system_instruction.split("\n") if "switch_language" not in l)
        return types.GenerateContentConfig(system_instruction=base + extra, tools=[LIVE_TOOLS],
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
    SIDE_EFFECTS = {"book_appointment", "cancel_booking", "change_booking", "correct_name", "request_owner_callback", "end_call"}

    @staticmethod
    def _time_pats(t):
        h24, h12, m = t.hour, (t.hour % 12) or 12, t.strftime("%M")
        pats = {f"{h}:{m}" for h in (h24, h12, f"{h24:02d}")} | {f"{h}h{m}" for h in (h24, h12)} | \
               {f"{h} h {m}" for h in (h24, h12)} | {f"{h}.{m}" for h in (h24, h12)} | {f"{h}{u}{m}" for h in (h24, h12) for u in ("時", "点", "點", "시 ", "시")}
        if m == "30":
            pats |= {f"{h}{u}半" for h in (h24, h12) for u in ("時", "点", "點")} | {f"{h}시 반" for h in (h24, h12)}
        return pats

    def _read_back_earlier(self, t) -> bool:
        """Did we already ask the caller about exactly this one time? Then a yes books it, in every language."""
        pats = self._time_pats(t)
        full = {str(t.hour), str(t.hour % 12 or 12)}

        def asked(text):
            hours = [a or b for a, b in FULL_HOUR.findall(text)]                 # times said without ":00"
            if len(set(re.findall(r"\d{1,2}[:.]\d{2}", text)) | set(hours)) > 1 or TWO_TIMES.search(text):
                return False                                                     # "10:00, 10:30 or 11:00" is an offer
            return any(re.search(rf"(?<!\d){re.escape(p)}(?!\d)", text) for p in pats) or (t.minute == 0 and bool(full & set(hours)))
        return any(turn < self.turn and asked(speech.western_digits(text)) for turn, text in self.said)

    def _said_today(self) -> bool:
        """The caller already heard us say "today" (or today's date) and went on with the booking."""
        now = datetime.now(TZ)
        date_ = re.compile(rf"(?<!\d){now.day}(?!\d)\s*(?:{now:%B}|{'|'.join(m[now.month - 1] for m in speech.MONTHS.values())})", re.I)
        return any(turn < self.turn and (TODAY_WORDS.search(x) or date_.search(x)) for turn, x in self.said)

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
        return (len(self.history), self.turn, self.pending, list(self.tool_log), self.job and (self.job.phase, self.job.asked_who, self.job.asked_at, self.job.offer_open))

    def restore(self, snap):
        n, self.turn, self.pending, self.tool_log, call = snap
        if call:
            self.job.phase, self.job.asked_who, self.job.asked_at, self.job.offer_open = call
        del self.history[n:]

    def heard(self, utterance: str):
        """Caller talked over us: keep only what they actually heard in memory, so the
        agent never assumes the caller got information that was cut off."""
        if self.said:
            turn = self.said[-1][0]
            self.said[-1] = (turn, utterance or "")
            if self._booking_pending(turn) and not self._pending_time_spoken(utterance or ""):
                self.pending = None      # they never heard the time, so a "yes" can't confirm it
            elif self.pending and self.pending[1] == turn and not (utterance or "").strip():
                self.pending = None      # the question about changing or cancelling was not heard at all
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
        out = own_name(out)
        out = re.sub(rf"{re.escape(NAME)}(?:[\s,(–-]+{re.escape(NAME)}\)?)+", NAME, out)      # once in Latin and once in Hindi letters
        out = speech.say_dates(self.lang, out)
        if self.live_call:
            out = speech.as_a_woman(self.lang, out)
            if self.lang == "hi-IN" and not speech.HERSELF.search(" ".join(self.user_texts)):
                out = speech.polite_you(out)
            if self.turn > 2:
                out = speech.no_second_welcome(out, NAME)
            if not self.ended and self.stay_on == self.turn and FAREWELL.search(out):
                out = speech.not_caught(self.lang)        # "Chicken से nut." is noise, not a goodbye
            if (not self.ended and FAREWELL.search(out) and not out.rstrip().endswith("?") 
                    and ((self.said and speech.ANYTHING_ELSE.search(self.said[-1][1])) or speech.goodbye(self.lang, self.last_user))):
                self.ended = True            # she said goodbye herself: hang up, don't ask "are you there?" later
                self.tool_log.append("end_call")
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
        own = {"hi": "हिंदी|हिन्दी", "mr": "मराठी", "es": "español|स्पॅनिश|स्पैनिश|स्पेनिश", "fr": "français|फ्रेंच|फ़्रेंच", "de": "deutsch|जर्मन", "ja": "日本語|जपानी|जापानी|जॅपनीज",
               "te": "तेलुगू|तेलगू|తెలుగు", "kn": "कन्नड|ಕನ್ನಡ", "ml": "मलयालम|മലയാളം", "ko": "कोरियन|한국어", "ru": "रशियन|русск", "it": "इटालियन|italiano", "pt": "पोर्तुगीज|पुर्तगाली|português",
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
        if (spelled(text) or NAME_INTRO.search(text)) and not SPEAK_IN.search(text) and not any(self._asked_for(c) for c in CALL_LANGS):
            return ""              # letters and names have no language: spelling "Karnsinh" is not Portuguese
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
        person = SPEAK_TO.search(text)
        if (SPEAK_IN.search(text) or (person and not OWNER_WORDS.search(text))) and not any(self._asked_for(c) for c in LANGS):
            self.asked_language = self.turn
            return "(system: the caller probably named a language but it was misheard. Ask which language they want. Use no tools.)"
        prev, self.last_heard = self.last_heard, (lang if sure >= 0.9 and words >= 3 else None, self.turn)
        prev_words, self.last_words = self.last_words, words
        if LANG_SCRIPT.get(self.lang) not in (None, "latin") and script_of(text) == "latin" and words < 3 and not ENGLISH.search(text):
            return (f"(system: speech recognition garbled this short answer. Reply only in {LANGS[self.lang]}. If it sounds like a yes, "
                    "'confirm' or 'book it' to your last question, check that; otherwise ask them to repeat. Never contact the owner for this.)")
        if self.turn > 3 and words < 3 and LANG_SCRIPT.get(self.lang) in (None, "latin") and script_of(text) != "latin":
            return (f"(system: one short word in other letters is no change of language. Reply only in {LANGS[self.lang]}. It may be a misheard yes or no "
                    "to your last question: if you are not sure, ask that question once more. Never contact the owner for this.)")
        if not lang or lang == now or sure < 0.9 or words < 3:
            return ""
        if now == "en" and words < 5 and script_of(text) == "latin" and re.search(r"[\u0900-\u097F]", text):      # "Chicken से nut."
            return f"(system: speech recognition garbled this. Stay in {LANGS[self.lang]}, say you didn't catch that and ask them to repeat.)"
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
        # Marathi or Hindi heard by the wrong engine can look like a whole Spanish sentence ("मला मराठीत बोलायचं आहे" came
        # out as "Muchas buenas, a ti me habla, Wendy"). In a call that is already Hindi or Marathi, another language
        # needs two turns in a row, or its name.
        indian = {"hi-IN", "mr-IN"} & self.langs_used
        if indian and code not in self.langs_used and not twice and script_of(text) == "latin" and not TOPIC.search(text):
            return (f"(system: this is probably Hindi or Marathi written down wrongly. Do not answer in another language. In {LANGS[self.lang]}, in one short "
                    "sentence, say you didn't catch that and ask if they would like to go on in Hindi, Marathi or English. Use no tools.)")
        if lang == "en" and self.chosen in ("hi", "mr") and words < 5 and not twice:      # "The new 1." was धन्यवाद
            return f"(system: may be misheard. Stay in {LANGS[self.lang]}.)"
        await self._set_voice(code)
        return f"(system: the caller now speaks {LANGS[code]}. Reply only in {LANGS[code]}.)"

    def _asked_anything_else(self) -> bool:
        """Was our last sentence "Is there anything else?" (any of the fixed ones, or the model's own)?"""
        last = next((c for c in reversed(self.history) if c.role == "model" and any(p.text for p in c.parts or [])), None)
        return bool(last and speech.ANYTHING_ELSE.search("".join(p.text or "" for p in last.parts)))

    def _indian_letters(self, text: str) -> str:
        """Telugu letters on a call are always misheard speech (Telugu is not a call language). Kannada and Malayalam
        letters only when they spell "speak in Marathi"."""
        if speech.has_other_indic(text) and self.lang[:2] in ("en", "hi", "mr"):
            twin = speech.to_devanagari(text)
            if MARATHI_LETTERS.search(twin) or langid.detect(text)[0] == "te":
                text = twin
        return MARATHI_LETTERS.sub("मराठी में बात", text)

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
            user_text = MARATHI_ENGLISH.sub("speak in Marathi", user_text)
            user_text = self._indian_letters(user_text)
            if self.lang[:2] in ("hi", "mr"):
                user_text = speech.fix_heard(user_text)
            self.last_user = self.user_texts[-1] = user_text
            if HELLO.fullmatch(user_text):          # "Hello" on a phone line is often written "Aló": no reason to speak Spanish
                user_text = self.last_user = self.user_texts[-1] = "Hello." if self.lang[:2] == "en" else user_text
            if SCREENING.search(user_text) and self.turn <= 4:
                line = self.job.opening if self.job else f"This is Daijobu from {NAME}, calling about an appointment."
                self.history += [types.Content(role="user", parts=[types.Part(text=user_text)]), types.Content(role="model", parts=[types.Part(text=line)])]
                return line
        odd = ""
        if self.live_call and self.lang[:2] in ("en", "hi", "mr") and speech.has_other_indic(user_text) and langid.size(user_text) < 6:
            odd = langid.detect(user_text)[0] or ""       # one short answer in Telugu letters is misheard Hindi; two in a row is a Telugu caller
            if odd not in {c.split("-")[0] for c in self.langs_used} and self.last_heard != (odd, self.turn - 1):
                user_text = speech.to_devanagari(user_text)
                self.last_user = self.user_texts[-1] = user_text
            else:
                odd = ""
        note = await self._hear(user_text) if self.live_call else ""
        if self.job and not self.job.result:
            line, extra = self._outcall(user_text)
            if line:
                self.history += [types.Content(role="user", parts=[types.Part(text=user_text)]), types.Content(role="model", parts=[types.Part(text=line)])]
                return line
            note = f"{note}\n{extra}".strip()
        done = await self._plain_yes(user_text) if self.live_call else ""
        if done:
            self.quick = None
            self.history += [types.Content(role="user", parts=[types.Part(text=user_text)]), types.Content(role="model", parts=[types.Part(text=done)])]
            return done
        if self.live_call and not self.pending and self._asked_anything_else():
            bye = speech.goodbye(self.lang, user_text)
            if bye:       # "धन्यवाद" after "anything else?": the call is over, no need to ask Gemini and make them wait
                self.history.append(types.Content(role="user", parts=[types.Part(text=user_text)]))
                await self._run_tool("end_call", {})
                self.history.append(types.Content(role="model", parts=[types.Part(text=bye)]))
                return bye
        if self.live_call and not self.has_booking and langid.size(user_text) <= 5 and not BUT_NO.search(user_text):
            named = next((s for s, rx in SAID_SERVICE if rx.search(user_text)), "")
            if named:
                note = f"{note}\n(system: they named the service: {named}. That is clear; go on with what is still missing.)".strip()
        if self.live_call and spelled(user_text):
            self._note_spelling(user_text)
            note = f"{note}\n(system: they spelled a name: {self.spelling}. Use exactly this spelling for that part of the name and keep the rest of the name (the surname). If it is for a booking already made, call correct_name now.)".strip()
        if self.live_call:
            note = f"{note}\n{speech.half_times(self.lang, user_text)}".strip()
        if odd:
            self.last_heard = (odd, self.turn)
        self.history.append(types.Content(role="user", parts=[types.Part(text=f"{user_text}\n{note}".strip())]))
        spoken = []      # text said earlier in this turn (e.g. before end_call)
        nudged = reread = relang = recheck = honest = slot = falsely = digits = False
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
                        "AND the exact time the caller asked for (once for each time, if they named more than one), then answer from its result.)")]))
                    continue
                if (not digits and self.lang[:2] not in ("en", "hi", "mr") and not self.has_booking and not self.pending and re.search(r"[?？؟]\s*$", out)
                        and re.search(r"\d", speech.western_digits(self.last_user)) and not re.search(r"\d", speech.western_digits(out))):
                    # "সকাল এগারোটা ... ঠিক আছে?": a time in words can't be checked against their yes
                    digits, spoken = True, []
                    self.history.pop()
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        "(system: not said yet. If you know name, service, day and time, call book_appointment now with caller_confirmed=false, then read ALL of them back in one question "
                        "with the time in digits (11:00). If something is missing, ask for that in one short question.)")]))
                    continue
                if self._booking_pending(self.turn) and SAID_YES.search(self.last_user) and not falsely and self.lang[:2] not in ("en", "hi", "mr"):
                    # They said yes, but it could not be booked yet: here the model likes to say "done!" in any language
                    falsely, spoken = True, []
                    self.history.pop()
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        "(system: not said yet. NOTHING IS BOOKED. Never say it is booked, confirmed, completed or successful. Say only ONE question that reads back name, service, "
                        "day and time (time in digits) and asks if it is right.)")]))
                    continue
                if not self.job and not self.has_booking and SAYS_BOOKED.search(out) and not re.search(r"[?？]", out.split(".")[0]):
                    self.history.pop()
                    if not falsely:
                        falsely, spoken = True, []
                        self.history.append(types.Content(role="user", parts=[types.Part(text=
                            "(system: not said yet, and NOT TRUE: nothing is booked. If their last message was a yes to your read-back, call book_appointment now with the same details "
                            "and caller_confirmed=true. If it was unclear, read back name, service, day and time once more and ask if it is right.)")]))
                        continue
                    out = speech.not_caught(self.lang)
                    self.history.append(types.Content(role="model", parts=[types.Part(text=out)]))
                    return out
                # "I'll ask the owner. Bye!" after the callback was refused: nobody would ever call them (26 December)
                refused = self.owner_checked == self.turn and self.owner_told != self.turn
                if self.live_call and ((self.owner_told < 0 and PROMISE.search(out)) or (refused and FAREWELL.search(out))):
                    self.history.pop()
                    if not honest:
                        honest, spoken = True, []
                        self.history.append(types.Content(role="user", parts=[types.Part(text=
                            f"(system: not said yet, and not true: no message went to the owner. Do not mention the owner and do not say goodbye. In {LANGS[self.lang]}, "
                            "in one short sentence, say you didn't catch that and ask them to say it again, or which language they would like.)")]))
                        continue
                    out = speech.not_caught(self.lang)
                    self.history.append(types.Content(role="model", parts=[types.Part(text=out)]))
                    return out
                if self.live_call and not slot and speech.odd_time(self.lang, out) and not speech.odd_time(self.lang, user_text):
                    slot, spoken = True, []          # she offered "सव्वा एक" (1:15); slots are every 30 minutes
                    self.history.pop()
                    self.history.append(types.Content(role="user", parts=[types.Part(text=
                        "(system: not said yet. Appointments start only at :00 or :30. Say it again in the same language with times copied from ALL FREE TIMES, in digits.)")]))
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
