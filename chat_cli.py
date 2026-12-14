"""Talk to Daijobu in the terminal (free, no phone call).
  python chat_cli.py                         → type yourself, one line at a time
  python chat_cli.py scripts/2_chinese*.txt  → plays a scripted caller line by line
  python chat_cli.py all                     → plays every script in scripts/"""
import asyncio, glob, os, sys, tempfile
from dotenv import load_dotenv
load_dotenv()
from app.agent import Agent
from app.booking import AppointmentBook


async def lang(code):
    print(f"   [voice switched to {code}]")


async def call(lines=None, title=""):
    agent = Agent(AppointmentBook(os.path.join(tempfile.mkdtemp(), "chat.db")), "+910000000000", on_language=lang)
    print(f"\n━━━━ {title or 'Live chat — type in any language (Ctrl+C to quit)'} ━━━━")
    i = 0
    while not agent.ended:
        if lines is None:
            text = input("You: ").strip()
            if not text:
                continue
        else:
            if i >= len(lines):
                break
            text = lines[i]; i += 1
            print(f"You: {text}")
        n = len(agent.tool_log)
        r = await agent.reply(text)
        for t in agent.tool_log[n:]:
            print(f"   [tool: {t}]")
        print(f"Daijobu: {r}")
    print("   📞 call ended")


async def main():
    args = sys.argv[1:]
    if not args:
        return await call()
    files = sorted(glob.glob("scripts/*.txt")) if args == ["all"] else args
    for f in files:
        lines = [l.strip() for l in open(f, encoding="utf-8") if l.strip()]
        await call(lines, title=f)
        await asyncio.sleep(5)

try:
    asyncio.run(main())
except (KeyboardInterrupt, EOFError):
    print("\nBye! 👋")
