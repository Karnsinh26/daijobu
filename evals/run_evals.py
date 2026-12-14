"""Run the scripted callers and score Daijobu.
  python evals/run_evals.py                 all 53 (~25-30 min on the free Gemini tier)
  python evals/run_evals.py booking         one category (booking, fallback, cancel, switch, …)
  python evals/run_evals.py book_ja         one scenario
Writes evals/results.md with the score per category."""
import asyncio, os, re, sys, tempfile, time
from collections import defaultdict
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv
load_dotenv()
from app.agent import Agent
from app.booking import AppointmentBook, TZ
from evals.scenarios import SCENARIOS


def check(agent, book, checks, last_reply):
    used = set(agent.tool_log)
    booked = [r for r in book.all() if r[5] == "booked"]
    problems = []
    for t in checks.get("must", []):
        if t not in used: problems.append(f"didn't use {t}")
    for t in checks.get("must_not", []):
        if t in used: problems.append(f"wrongly used {t}")
    if "booked" in checks:
        want = checks["booked"]
        if want is None and booked:
            problems.append(f"booked {booked[0][3][11:16]} but shouldn't have")
        if want and [b[3][11:16] for b in booked] != [want]:
            problems.append(f"expected booking at {want}, got {[b[3][11:16] for b in booked] or 'none'}")
    if "max_bookings" in checks and len(booked) > checks["max_bookings"]:
        problems.append(f"{len(booked)} bookings (max {checks['max_bookings']})")
    if "script" in checks and not re.search(checks["script"], last_reply or ""):
        problems.append("final reply not in the caller's language/script")
    if checks.get("no_english"):
        leaks = [w for w in ("anything else", "Is there", "help with", " AM", " PM", "get back to you", "have a good day", "Bye!") if w in (last_reply or "")]
        if leaks: problems.append(f"English leaked into reply: {leaks}")
    return problems


async def run(sid, cat, turns, checks):
    book = AppointmentBook(os.path.join(tempfile.mkdtemp(), "e.db"))
    agent = Agent(book, caller="+10000000000")
    print(f"\n━━ {sid} ({cat}) ━━")
    reply, t0 = "", time.time()
    for t in turns:
        if agent.ended: break
        reply = await agent.reply(t)
        print(f"  👤 {t}\n  🤖 {reply}")
    problems = check(agent, book, checks, reply)
    print(f"  tools: {sorted(set(agent.tool_log))}")
    print("  ✅ PASS" if not problems else "  ❌ FAIL — " + "; ".join(problems))
    return sid, cat, not problems, problems, time.time() - t0


async def main():
    flt = sys.argv[1] if len(sys.argv) > 1 else ""
    sel = [s for s in SCENARIOS if flt in s[0] or flt == s[1]]
    tomorrow = (datetime.now(TZ) + timedelta(days=1)).date()
    b = AppointmentBook(os.path.join(tempfile.mkdtemp(), "x.db"))
    if not b.slots_for(tomorrow):
        print(f"⚠️  Tomorrow ({tomorrow}) is closed (Sunday/holiday) — booking scenarios will fail. Run on another day.")
    results = []
    for s in sel:
        try:
            results.append(await run(*s))
        except Exception as e:
            print(f"  💥 ERROR {e}")
            results.append((s[0], s[1], False, [f"error: {e}"], 0))
        await asyncio.sleep(4)
    by = defaultdict(lambda: [0, 0])
    for _, cat, ok, _, _ in results:
        by[cat][0] += ok; by[cat][1] += 1
    passed = sum(r[2] for r in results)
    lines = [f"# Daijobu eval results — {datetime.now(TZ):%d %b %Y %H:%M}", "",
             f"**{passed}/{len(results)} passed ({100*passed//max(1,len(results))}%)**", "",
             "| Category | Passed |", "|---|---|"]
    lines += [f"| {c} | {p}/{n} |" for c, (p, n) in by.items()]
    fails = [r for r in results if not r[2]]
    if fails:
        lines += ["", "## Failures", ""] + [f"- **{r[0]}**: {'; '.join(r[3])}" for r in fails]
    open(os.path.join(os.path.dirname(__file__), "results.md"), "w").write("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines))

if __name__ == "__main__":
    asyncio.run(main())
