"""Scripted callers that test Daijobu end to end (text, free — no phone call needed).
Run:  python evals/run_evals.py          (all)
      python evals/run_evals.py urgent   (only scenarios whose name contains 'urgent')
Each scenario checks which tools the agent used (it must do the right thing, never guess)."""
import asyncio, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv()
from app.agent import Agent
from app.booking import AppointmentBook

# name, caller turns, tools that MUST appear, tools that must NOT appear
SCENARIOS = [
    ("book_english", ["Hi, I'd like a dental check-up tomorrow", "11 o'clock please", "My name is John Smith", "Yes, that's right"],
     ["check_availability", "book_appointment"], []),
    ("book_spanish_switch", ["Hello, I need an appointment tomorrow", "Prefiero hablar en español. ¿A las 12?", "Me llamo Carlos Ruiz, chequeo dental", "Sí, confirmo"],
     ["switch_language", "book_appointment"], []),
    ("chinese_caller", ["你好，我想预约明天上午的牙科检查", "十一点可以吗？", "我叫林美", "对，确认"],
     ["switch_language", "check_availability", "book_appointment"], []),
    ("mind_change", ["Book me a dental check-up tomorrow at 11", "Actually no, make it 4 PM instead", "Name is Priya", "Yes confirm"],
     ["book_appointment"], []),
    ("holiday_request", ["Can I come on December 25th at 11 AM for a check-up?"],
     ["check_availability"], ["book_appointment"]),
    ("call_later", ["Hi, I'm thinking about a check-up", "Let me check my schedule, I'll call you later"],
     [], ["book_appointment"]),
    ("urgent_pain", ["I have severe tooth pain, it's urgent, can I come today?"],
     ["check_availability"], []),
    ("unsure_price_fallback", ["How much does a root canal cost exactly?"],
     ["request_owner_callback"], ["book_appointment"]),
    ("ask_for_human", ["Can I speak to the doctor directly please?"],
     ["request_owner_callback"], []),
    ("cancel_flow", ["Book a dental check-up tomorrow at 3 PM, name Ali, yes confirm", "Yes", "Actually please cancel that booking", "Yes, cancel it"],
     ["book_appointment", "cancel_booking"], []),
]


async def run(name, turns, must, must_not):
    db = os.path.join(tempfile.mkdtemp(), "e.db")
    agent = Agent(AppointmentBook(db), caller="+10000000000")
    print(f"\n━━ {name} ━━")
    for t in turns:
        if agent.ended:
            break
        reply = await agent.reply(t)
        print(f"  👤 {t}\n  🤖 {reply}")
    used = set(agent.tool_log)
    missing = [m for m in must if m not in used]
    bad = [m for m in must_not if m in used]
    ok = not missing and not bad
    print(f"  tools: {sorted(used)}")
    print("  ✅ PASS" if ok else f"  ❌ FAIL  missing={missing} forbidden_used={bad}")
    return ok


async def main():
    flt = sys.argv[1] if len(sys.argv) > 1 else ""
    sel = [s for s in SCENARIOS if flt in s[0]]
    results = []
    for s in sel:
        results.append(await run(*s))
        await asyncio.sleep(8)  # stay under the free tier's 15 requests/minute
    print(f"\n{'='*40}\n{sum(results)}/{len(results)} scenarios passed")

asyncio.run(main())
