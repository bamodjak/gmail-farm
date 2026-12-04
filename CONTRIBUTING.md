# Contributing to gmail-farm

Thanks for helping. This is a small, public, general-purpose tool: no
hardcoded personal details, nothing tied to one person's setup, and it
never pays for anything, never uses anyone else's phone number, and
never solves a CAPTCHA. Keep it that way.

## Getting started

```bash
git clone https://github.com/bamodjak/gmail-farm.git
cd gmail-farm
bash setup.sh          # Linux/macOS (Windows: setup.bat)
```

`setup.sh` creates `.venv`, installs the runtime + test dependencies,
copies `.env.example` to `.env` (if you don't have one), and runs
`gmail_farm.py --check` to verify Python, the packages, Chrome and
ChromeDriver. If `--check` passes, your setup works.

## Running the tests

```bash
.venv/bin/python -m pytest            # Linux/macOS
.venv\Scripts\python.exe -m pytest   # Windows
```

The suite is in `tests/` and needs **no network, no Chrome, and no
signup** — it covers config parsing/validation, identity generation,
the account store, the SMS-gateway message parser, and the read-only
CLI commands (`--help`, `--version`, `--list`, `--export`). It runs in
seconds. Run it before every pull request, and add a test for any
new behaviour you add (especially a new flag, a new validation rule,
or a new parser).

To check the live browser route by hand (needs Chrome + network):

```bash
.venv/bin/python gmail_farm.py --check                 # setup first
.venv/bin/python gmail_farm.py --count 1 --browser --dry-run   # bootstrap only, no signup step
.venv/bin/python gmail_farm.py --count 1 --browser --headed    # watch it run
```

`--dry-run` never submits a signup step. Never run the live tool
against an account or phone number that isn't yours, and never
commit the files it produces (`accounts.jsonl`, `accounts.csv`,
`qr_codes/`, `runs/`, `profiles/` — all gitignored).

## Submitting a change

1. Fork the repo, create a branch from `main` (`git checkout -b
   my-change`), make your change.
2. Run the tests (`python -m pytest`) and the setup check
   (`python gmail_farm.py --check`). Both must pass.
3. Keep the change small and focused. Do not change the engine's
   core signup behaviour in the same PR as docs/setup work.
4. Open a pull request against `main` with a short description:
   what you changed, why, and what you tested (paste the pytest
   output). If the change touches a live Google flow, say what you
   observed live (or that you didn't test it live).

## Rules for changes

- **No secrets, ever.** No API keys, tokens, passwords, phone
  numbers, or `.env` files with real values. Use `.env.example`
  with placeholders only. If a change needs a credential to test,
  it must work with a placeholder / mock instead.
- **No paid service required.** Installing, testing, and running
  the basic flow must stay free ($0). Optional integrations (like
  the textbee SMS gateway) stay opt-in behind an env var.
- **No new hard dependency without a reason.** The runtime is
  `curl_cffi` + `selenium` + `webdriver-manager` (+ `python-dotenv`
  for `.env` loading). A new dependency must be justified in the PR
  and must not break the `setup.sh` / `setup.bat` flow.
- **Honesty over optimism.** This tool's status section in the
  README records live test results, including failures (0 accounts
  created on a datacenter IP). If your change affects a live flow,
  update the README's honest-status notes with what you actually
  observed — don't claim a fix you haven't seen work live.
- **Style:** plain Python 3.9+, stdlib first, type hints where the
  file already uses them. Keep functions small and keep the
  one-job-per-module layout in `gmail_farm/`.
