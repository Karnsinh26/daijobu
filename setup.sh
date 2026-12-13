#!/bin/bash
# One-time setup on your Mac
cd "$(dirname "$0")"
python3 --version || { echo "Install Python first: https://www.python.org/downloads/"; exit 1; }
python3 -m venv .venv && source .venv/bin/activate
pip install -q --upgrade pip && pip install -q -r requirements.txt
[ -f .env ] || cp .env.example .env
python -m pytest -q tests && echo "✅ Setup done. Now put your GEMINI_API_KEY in .env, then run: source .venv/bin/activate && python chat_cli.py"
