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
