# Daijobu — Feature Checklist 🔖
Twilio Voice AI Hackathon · Track 1 · Deadline 25 Jan 2027 (target submit 23 Jan)
Tick `[x]` when a feature is built **and** tested.

## ✅ Done
- [x] Gemini agent with tool calling (check slots, book, end call)
- [x] 25 languages in chat, 18 on live calls (dropped Tamil, Vietnamese and Telugu: not reliable enough), auto-switch mid-call (tested in text)
- [x] SQLite bookings that survive restarts
- [x] Caller changes mind mid-call → agent re-checks availability
- [x] Owner availability: leave / holiday / emergency blocks slots
- [x] Owner cancels → clashing bookings cancelled + apology with next 3 free slots (generated in caller's language)
- [x] Owner running late → delay notice for upcoming customers (generated)
- [x] Call page: DAW timeline, live word-by-word transcript + live EN translation, 3 language scenarios, booking card, SMS preview
- [x] Public GitHub repo + MIT license + credit to urdu-voice-agent

## 🔖 Bookmarked — to build
- [ ] **Send SMS for real** (Twilio) — booking confirmation, cancellation apology, delay notice
- [ ] **Outbound call** for important notices (emergency cancellation) → apologise + rebook on the call
- [ ] **Owner dashboard buttons**: "I'm on leave", "Running late", "Cancel slot" (instead of API calls)
- [ ] **4th demo scenario**: "Doctor had an emergency → Daijobu calls the customer, apologises, rebooks"

## ⏳ Waiting on $25 promo code
- [ ] Redeem code → upgrade Twilio account
- [ ] Buy US number + Conversation Relay → first real phone call (Hindi / Marathi)
- [ ] Browser call page for judges (Twilio Voice JS SDK)

## 🎨 Polish
- [ ] Final UI design (user's chosen style)
- [ ] One natural multilingual voice across languages
- [ ] Streaming replies (no pause before speaking)
- [ ] Confirm spelling of caller's name before booking
- [ ] Save the language actually used at booking time
- [ ] Auto language detection on first sentence (Soniox / multilingual STT)

## 🧠 Smart agent core (14 Dec)
- [x] National holidays for 100+ countries (e.g. Chinese New Year, Eid, Christmas) block bookings automatically
- [x] Customer intents: cancel booking, "I'll call later", urgent (earliest slot / owner alert), ask for a human
- [x] Safe fallback — never guesses: "I'll ask the owner about this and get back to you. Nice to meet you, have a good day. Bye!" + callback logged for the owner
- [x] Test scenarios runner (`python evals/run_evals.py`) — 10 scripted callers
- [x] 8 multilingual test scripts run (ES, ZH, AR, FR, JA, DE, mixed, PT) — bugs found & fixed: wrong time booked, booking/cancel without confirmation, placeholder name
- [x] Booking and cancelling are code-enforced: read back → caller's yes in a later message
- [x] 53-scenario eval suite: 20 languages, 12 categories, auto-checks + results.md report
- [x] Ran all 53 → **53/53 (100%)** on 14 Dec (fixes along the way: English leaking into replies, 'Namaste' to non-Hindi callers, 03:00 → 3:00, network-drop retries, privacy rule, Japanese fallback wording, dental-only services)
- [ ] Publish the score table in README + demo video ("tested on 53 calls in 20 languages")
- [ ] Owner's Google Calendar / Outlook sync (busy = no booking; bookings appear in owner's calendar)
- [ ] Owner working rules (lunch break, max bookings per day, no Friday evenings…)
- [x] Show callbacks list on owner dashboard

## 📲 Owner ↔ Agent two-way messaging (bookmarked 14 Dec)
- [x] Every new booking → instant message to the owner on the /owner chat page (WhatsApp code ready, needs a registered sender): customer name, service, date & time, language
- [x] Owner replies in plain words to that booking message, e.g. "move him to tomorrow", "next free slot today", "cancel, I have an emergency"
- [x] Agent understands the reply, finds the new slot, and **confirms with the owner first** ("Move Aarav to today 6:00 PM? Reply YES")
- [ ] After owner says yes → agent messages **and** calls the customer in their language: reason, apology, new time
- [ ] Customer can accept or ask for another time on that call → agent rebooks and tells the owner the final slot
- [ ] All of it logged on the booking (original time → new time, reason, who changed it)

## 🌍 Direction & Brand (decided 14 Dec)
- [x] Go **global**, not India-only (India stays one market among many)
- [x] Final name: **Daijobu** ("no problem, in any language")
- [x] Rename code, call page, README and greeting to Daijobu
- [x] Rename GitHub repo to `daijobu` + update links
- [ ] Check & grab domain (daijobu.ai / getdaijobu.com) and social handles
- [ ] Brand story (3-word call arc): 📞 **Moshi moshi** (hello) → 🤝 **Daijobu** (no problem) → 🙏 **Arigato** (thank you)
- [ ] Website hero line: *"Moshi moshi → Daijobu → Arigato. Every call, handled. In 30 languages."*
- [ ] Demo video intro: 3 quick shots — phone rings / booking solved / happy caller
- [ ] Global demo scenarios first: English → Spanish (US), English → Arabic (UK/Gulf), English → 中文; keep Hindi → Marathi as an option
- [ ] Neutral global example business (e.g. "Bright Smile Dental, London")
- [x] Time zone & country configurable per business (`BUSINESS_TZ`, `BUSINESS_COUNTRY` in .env)
- [ ] Pitch: problem + cost first (missed calls / customers who don't speak English), HBR speed-to-lead study, then live demo

## 💡 Ideas from FulcrumOS video (bookmarked)
- [ ] Priority / urgent callers (regulars, VIPs, "severe pain") get earliest slot or owner hand-off
- [ ] Owner daily WhatsApp digest: calls, booked, cancelled, needs attention
- [ ] Business knowledge (services, prices, FAQs) so callers get real answers
- [ ] After hackathon: book via WhatsApp chat too

## 🚀 Ship
- [ ] Deploy server (Render / Railway) with secrets in env vars
- [ ] Demo video < 3 min (live call in first 15 s)
- [ ] README + architecture diagram + Devpost write-up
- [ ] Submit on Devpost
