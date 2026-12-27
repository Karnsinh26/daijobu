"""Daijobu calls your phone, so you can test a real phone line without an international plan.
  python scripts/call_me.py +9198XXXXXXXX
The number is not saved anywhere. Costs about 12 US cents a minute from the Twilio balance."""
import os, re, sys
from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def clean(number: str) -> str | None:
    """Only Indian mobile numbers: a mistyped number must never ring an expensive country."""
    n = re.sub(r"[\s()-]", "", number)
    n = "+91" + n if re.fullmatch(r"[6-9]\d{9}", n) else n
    return n if re.fullmatch(r"\+91[6-9]\d{9}", n) else None


def main():
    load_dotenv(os.path.join(ROOT, ".env"))
    to = clean(sys.argv[1] if len(sys.argv) > 1 else input("Your mobile number (+91...): "))
    if not to:
        sys.exit("That is not an Indian mobile number. Write it like +9198XXXXXXXX.")
    missing = [k for k in ("TWILIO_ACCOUNT_SID", "TWILIO_API_KEY", "TWILIO_API_SECRET", "TWIML_APP_SID") if not os.getenv(k)]
    if missing:
        sys.exit(f"Missing in .env: {', '.join(missing)}")
    if input(f"Daijobu will call {to} now. Type yes to start: ").strip().lower() not in ("y", "yes"):
        sys.exit("No call made.")
    from twilio.rest import Client
    from twilio.base.exceptions import TwilioRestException
    client = Client(os.environ["TWILIO_API_KEY"], os.environ["TWILIO_API_SECRET"], os.environ["TWILIO_ACCOUNT_SID"])
    try:
        mine = os.getenv("TWILIO_NUMBER") or next((n.phone_number for n in client.incoming_phone_numbers.list(limit=1)), None)
        if not mine:
            sys.exit("Your Twilio account has no phone number yet.")
        call = client.calls.create(to=to, from_=mine, application_sid=os.environ["TWIML_APP_SID"], timeout=30, time_limit=300)
    except TwilioRestException as e:
        sys.exit(f"Twilio said no ({e.code}): {e.msg}")
    print(f"Calling... pick up your phone. Watch the uvicorn window. (call id {call.sid})")


if __name__ == "__main__":
    main()
