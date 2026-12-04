#!/usr/bin/env bash
# gmail-farm one-command setup (Linux / macOS).
# Creates .venv, installs dependencies, copies .env.example to .env
# (only if you don't have one yet), and runs the setup check.
# Usage: bash setup.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 not found — install Python 3.9+ first: https://www.python.org/downloads/"
    exit 1
fi

# Only create the venv when it is missing — re-running setup must not
# try to recreate it (that can fail with a permission error when the
# repo lives in a protected folder).
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt -r requirements-dev.txt

if [ ! -f .env ]; then
    cp .env.example .env
    echo "Created .env from .env.example — edit it to add your phone number / API key (all optional)."
fi

echo "--- setup check ---"
.venv/bin/python gmail_farm.py --check
echo
echo "Setup done. Run one attempt with:"
echo "  .venv/bin/python gmail_farm.py --count 1 --browser"
echo "Or verify the test suite with:"
echo "  .venv/bin/python -m pytest"
