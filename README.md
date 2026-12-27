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

## The owner's side: a chat

The page `/owner` is a chat between the owner and Daijobu, with the live schedule beside it. She writes there about every booking, cancellation and callback request. The owner answers in plain words, in any language:
"I'm 20 minutes late", "cancel 4 PM", "move Rahul to tomorrow 5 PM", "block tomorrow", "list today".

- **Nothing changes until the owner replies YES.** Daijobu first says back exactly what she will do and who is affected.
- **Daijobu phones the customer for the owner** (`app/outcall.py`). After "move Rahul to 5 PM" and a YES, she calls Rahul in his language, checks she has the right person, and asks. The booking moves only when he agrees; he can also pick another free time. The owner hears how it went, also when nobody answers. Calls go only to customers who phoned before, by day, with a daily limit.
- Everyday messages are read by plain code (`app/owner.py`). Only other wording goes to Gemini, and an unclear message changes nothing.
- For every change she writes the customer a message in the language they spoke on the phone, with the next free times.
- `/owner` and `/bookings` need a password. A visitor on the call page can only see their own call.

Set the password with `python scripts/set_owner_password.py`, start the server and open `/owner`.

**Not connected yet: WhatsApp.** The customer messages are written and shown to the owner, but not sent. The sending and receiving code
(`app/whatsapp.py`, `scripts/setup_whatsapp.py`) is written and unit-tested; it needs a WhatsApp sender registered with Meta, which is the next step.

## Changing a booking on a later call

A customer can call again and say "I booked 3:30 today, please change it". Daijobu finds the booking by phone number, or by **name + day + time**
when there is no number (calls from the web page), reads back the old and the new time, and moves it in one step after a yes.
Names match by sound, so "संजय Desai" finds "Sanjay Desai" (`app/names.py`). A name alone is never enough, and after three wrong tries she offers a callback:
nobody can use her to find out who has an appointment.

## Languages on live phone calls

Daijobu's brain (Gemini) is set up for 25 languages in chat. It is tested with 51 scripted conversations; the latest score is in `evals/results.md`.
On a **live Twilio call**, each language also needs a speech-to-text (STT) engine that Twilio's Conversation Relay accepts.
We set each language to the engine in Twilio's own default table:

| Speech-to-text | Languages |
|---|---|
| Google, `long` model | Marathi, Kannada, Malayalam |
| Deepgram, `nova-3-general` | English (IN/US/UK), Hindi, Spanish (ES/US), French, German, Portuguese (BR), Russian, Japanese, Korean, Italian, Turkish, Indonesian, Dutch, Polish |
| Deepgram, `nova-2-general` | Thai |

**21 language settings on live calls (18 languages, some with regional variants).** Voices (text-to-speech) use Google.

Marathi, Kannada and Malayalam start on the engine in the table. Once the caller speaks one of them, Daijobu asks Twilio for Deepgram's
newer single-language model during the call (Hindi too: on our calls the many-language model often wrote Hindi as Spanish), and goes back by herself if Twilio refuses it or nothing is heard.

If speech recognition breaks during a call, `/relay-ended` connects the same call again and she continues with everything she already knew.

### Not available on live calls yet

Telugu works in chat only: on calls, misheard Hindi, Marathi and English were often written in Telugu letters.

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

## How Daijobu knows which language you speak

On our test calls, the language tag from the phone speech-to-text was often wrong (clear Hindi was tagged Spanish).
So Daijobu judges the language from the caller's words with a small built-in detector (`app/langid.py`).
On 47 real lines from our own test calls the phone tag was right on 19 and our detector on 45
(one rule was adjusted after seeing these lines). On held-out dataset sentences of 4-8 words it is 97-100% accurate.
It is trained on transcripts of real human speech: [Google FLEURS](https://huggingface.co/datasets/google/fleurs)
and [Amazon MASSIVE](https://huggingface.co/datasets/AmazonScience/massive), both CC BY 4.0. Rebuild it with `scripts/train_langid.py`.

## Put it online

`render.yaml` runs Daijobu on Render's free plan. In Render choose New > Blueprint, pick this repository, and paste the five keys it asks for (`python scripts/copy_keys.py` copies them one by one without showing them). Render makes the owner password itself. Then set the Voice URL of the Twilio TwiML App to `https://<your-service>.onrender.com/twiml`.

The free plan has no permanent disk, so bookings are erased at every restart. The server visits its own `/health` page every 10 minutes, because a sleeping server can't answer the phone.
