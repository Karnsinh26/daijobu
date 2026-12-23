"""Choose the password for the owner's pages (/owner and /bookings). Saved in .env, which is never uploaded.
  python scripts/set_owner_password.py"""
import os, re, secrets, sys

ENV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")


def main(env=ENV):
    if not os.path.exists(env):
        sys.exit("No .env file here. Run this inside the sahayak-voice-agent folder.")
    while True:
        pw = input("Choose a password for the owner page (8 or more letters and numbers), or press Enter and I'll make one: ").strip()
        if not pw:
            pw = "-".join(secrets.token_hex(2) for _ in range(3))
        if re.fullmatch(r"[A-Za-z0-9_\-]{8,64}", pw):
            break
        print("  Please use 8 or more letters and numbers, without spaces.")
    text = open(env, encoding="utf-8").read()
    text = "\n".join(l for l in text.splitlines() if not l.startswith("OWNER_PASSWORD=")) + f"\nOWNER_PASSWORD={pw}\n"
    open(env, "w", encoding="utf-8").write(text)
    print(f"\nSaved. User name: owner\nPassword: {pw}\n\nStart the server again, then open http://127.0.0.1:8000/owner\n")


if __name__ == "__main__":
    main()
