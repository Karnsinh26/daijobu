"""Text tester: talk to the agent in the terminal (free, no phone call)."""
import asyncio
from dotenv import load_dotenv
load_dotenv()
from app.agent import Agent
from app.booking import AppointmentBook


async def main():
    async def lang(code): print(f"   [voice switched to {code}]")
    agent = Agent(AppointmentBook("test_bookings.db"), "+910000000000", on_language=lang)
    print("Type in any language. Ctrl+C to quit.")
    while not agent.ended:
        print("Sahayak:", await agent.reply(input("You: ")))

asyncio.run(main())
