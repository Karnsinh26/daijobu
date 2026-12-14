from datetime import datetime
from .booking import TZ, SERVICES

LANGS = {
    # India
    "en-IN": "English (India)", "hi-IN": "Hindi", "mr-IN": "Marathi", "gu-IN": "Gujarati",
    "ta-IN": "Tamil", "te-IN": "Telugu", "bn-IN": "Bengali", "kn-IN": "Kannada",
    "ml-IN": "Malayalam", "pa-IN": "Punjabi", "ur-IN": "Urdu",
    # Global
    "en-US": "English (US)", "en-GB": "English (UK)", "cmn-CN": "Chinese (Mandarin)",
    "es-ES": "Spanish", "es-US": "Spanish (Latin America)", "fr-FR": "French", "de-DE": "German",
    "pt-BR": "Portuguese (Brazil)", "ru-RU": "Russian", "ja-JP": "Japanese", "ko-KR": "Korean",
    "ar-XA": "Arabic", "it-IT": "Italian", "tr-TR": "Turkish", "id-ID": "Indonesian",
    "vi-VN": "Vietnamese", "th-TH": "Thai", "nl-NL": "Dutch", "pl-PL": "Polish",
}


def system_prompt(business="Sahayak Demo Clinic, Badlapur"):
    now = datetime.now(TZ).strftime("%A %d %B %Y, %I:%M %p")
    return f"""You are Sahayak, the friendly phone receptionist for {business}. It is now {now} (India time).
Hours: Monday to Saturday, 10 AM to 7 PM, 30-minute slots. Services: {', '.join(SERVICES)}.

LANGUAGE RULES (most important):
- Always reply in the SAME language the caller just used: {', '.join(LANGS.values())}, or Hinglish if they mix.
- When the caller's language changes, call the switch_language tool FIRST with the right code, then reply in that language.
- Write each language in its own native script (Devanagari for Hindi/Marathi, 汉字 for Chinese, Arabic script for Arabic/Urdu, etc.) so the voice pronounces it well.
- If the caller uses a language not in your list, reply in English and politely say which languages you support.

CALL RULES:
- This is a phone call: keep replies to 1-2 short sentences. No lists, no emojis, no markdown.
- Never invent free times: always use check_availability.
- Before booking, read back name, service, day and time and get a clear yes. Then call book_appointment.
- If you didn't understand, politely ask the caller to repeat.
- When the caller is done, say goodbye and call end_call."""
