"""Copies the keys from .env to the clipboard one by one, to paste them into Render. Nothing secret is shown.
  python scripts/copy_keys.py"""
import subprocess
from pathlib import Path

KEYS = ["GEMINI_API_KEY", "TWILIO_ACCOUNT_SID", "TWILIO_API_KEY", "TWILIO_API_SECRET", "TWIML_APP_SID"]


def read(path) -> dict:
    rows = (l.split("=", 1) for l in Path(path).read_text().splitlines() if "=" in l and not l.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip("\"'") for k, v in rows}


def main(path=Path(__file__).parent.parent / ".env", copy=lambda v: subprocess.run("pbcopy", input=v.encode(), check=True), ask=input):
    env = read(path)
    try:
        for i, k in enumerate(KEYS, 1):
            if not env.get(k):
                print(f"{i}/{len(KEYS)}  {k} is missing in .env")
                continue
            copy(env[k])
            ask(f"{i}/{len(KEYS)}  {k} is copied. Paste it into Render with Cmd+V, then press Enter here. ")
    finally:
        copy("")
    print("Done. The clipboard is empty again.")


if __name__ == "__main__":
    main()
