# Daijobu — multilingual AI phone receptionist (Twilio Voice AI Hackathon, Track 1)

Callers speak Hindi, Marathi, English and more — even switching mid-call — and Daijobu replies in the same language, checks real availability, and books appointments.

**Stack:** Twilio Conversation Relay · Python FastAPI WebSocket · Google Gemini (tool calling) · SQLite

## Run
1. `./setup.sh`
2. Add `GEMINI_API_KEY` to `.env` (free key: https://aistudio.google.com/apikey)
3. Text test (free): `python chat_cli.py`
4. Server: `uvicorn app.server:app --port 8080`, expose with `ngrok http 8080`, point your Twilio number's voice webhook to `https://<ngrok-host>/twiml`.

## Credits
Booking logic adapted from [Saad-Umar/urdu-voice-agent](https://github.com/Saad-Umar/urdu-voice-agent) (MIT, see `LICENSE-reference-urdu-agent`). Rebuilt for Twilio Conversation Relay with multilingual switching, Gemini tool calling and persistent SQLite storage.

## Languages on live phone calls

Daijobu's brain (Gemini) understands and replies in 30+ languages; in text tests it passed 53/53 scenarios across 20 languages.
On a **live Twilio call**, each language also needs a speech-to-text (STT) engine that Twilio's Conversation Relay accepts.
We set each language to the engine in Twilio's own default table:

| Speech-to-text | Languages |
|---|---|
| Google, `long` model | Marathi, Tamil, Telugu, Kannada, Malayalam |
| Deepgram, `nova-3-general` | English (IN/US/UK), Hindi, Spanish (ES/US), French, German, Portuguese (BR), Russian, Japanese, Korean, Italian, Turkish, Indonesian, Vietnamese, Dutch, Polish |
| Deepgram, `nova-2-general` | Thai |

**24 languages on live calls.** Voices (text-to-speech) use Google.

### Not available on live calls yet

Twilio rejected these when we tested real calls (error 64101, "Invalid values for transcription settings"):

| Language | Code | What happened |
|---|---|---|
| Gujarati | gu-IN | Rejected by Twilio (Google STT) |
| Bengali | bn-IN | Rejected by Twilio (Google STT) |
| Chinese (Mandarin) | cmn-CN | Rejected by Twilio (Google STT) |

Not in Twilio's Conversation Relay language table, so left out to keep calls reliable:
Punjabi (pa-IN), Urdu (ur-IN), Arabic (ar-XA).

One unsupported language makes Twilio refuse the whole call, so we only list languages Twilio supports.
These languages still work in Daijobu's text chat; they can return to live calls as soon as Twilio's speech-to-text supports them.
