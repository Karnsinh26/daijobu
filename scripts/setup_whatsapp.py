"""Set up WhatsApp for the owner. Asks two questions, saves the answers in .env, prints the address for Twilio.
  python scripts/setup_whatsapp.py"""
import os, re, secrets, sys

ENV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


def ask_number(question, optional=False):
    while True:
        v = re.sub(r"[\s\-()]", "", input(question).strip())
        if not v and optional:
            return ""
        if re.fullmatch(r"\+[1-9]\d{8,14}", v):
            return v
        print("  Please start with + and the country code, for example +919812345678")


def main(env=ENV):
    if not os.path.exists(env):
        sys.exit("No .env file here. Run this inside the sahayak-voice-agent folder.")
    text = open(env, encoding="utf-8").read()
    old = dict(re.findall(r"^([A-Z_]+)=(.*)$", text, re.M))
    print("\nDaijobu WhatsApp setup\n")
    new = {"OWNER_WHATSAPP": ask_number("Owner's WhatsApp number (yours): "),
           "DEMO_CUSTOMER_WHATSAPP": ask_number("Second phone that plays the customer (press Enter to skip): ", optional=True),
           "OWNER_PASSWORD": old.get("OWNER_PASSWORD") or "-".join(secrets.token_hex(2) for _ in range(3)),
           "WHATSAPP_HOOK_KEY": old.get("WHATSAPP_HOOK_KEY") or secrets.token_urlsafe(24)}
    for k, v in new.items():
        line = f"{k}={v}"
        text = re.sub(rf"^{k}=.*$", lambda m: line, text, flags=re.M) if k in old else text.rstrip("\n") + f"\n{line}\n"
    open(env, "w", encoding="utf-8").write(text)
    host = re.sub(r"^https?://", "", old.get("PUBLIC_HOST", "")).strip("/\"' ") or ngrok_host()
    if not host:
        sys.exit("\nSaved, but ngrok is not running, so I don't know your web address. Start ngrok, then run this again.")
    url = f"https://{host}/whatsapp/{new['WHATSAPP_HOOK_KEY']}"
    print("\nSaved in .env.\n")
    if copy(url):
        print("1. The secret address is COPIED. In Twilio's Sandbox settings, click the box 'When a message comes in',\n"
              "   delete what is there, press Cmd+V, choose POST and save.\n")
    else:
        print(f"1. Paste this in Twilio, in the box 'When a message comes in' (method POST). Keep it secret:\n   {url}\n")
    print("2. The bookings page now needs a password (user name: owner). To see it:\n   grep OWNER_PASSWORD .env\n")


def ngrok_host():
    """Ask the ngrok program running on this computer for its public address."""
    import json, urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=3) as r:
            urls = [t["public_url"] for t in json.load(r)["tunnels"]]
        return next(u[8:] for u in urls if u.startswith("https://"))
    except Exception:
        return ""


def copy(text):
    import subprocess
    try:
        return subprocess.run(["pbcopy"], input=text.encode(), timeout=5).returncode == 0
    except Exception:
        return False


if __name__ == "__main__":
    main()
