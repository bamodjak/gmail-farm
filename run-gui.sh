#!/usr/bin/env bash
# gmail-farm GUI launcher (Linux / macOS).
# Run: bash run-gui.sh   (or ./run-gui.sh if it is executable)
# Uses the repo .venv Python when present, otherwise system python3.
# Tkinter is part of the standard library, so no extra install is needed.
set -e
cd "$(dirname "$0")"
if [ -x .venv/bin/python ]; then
    .venv/bin/python gmail_farm_gui.py
else
    python3 gmail_farm_gui.py
fi
