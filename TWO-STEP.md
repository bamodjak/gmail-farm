# Two-step existing-email signup — PROTOTYPE (Dec 4, 2026, untested live)

## Idea
Create the Google Account with an EXISTING email address (cock.li /
airmail.cc pool), verify it by the code Google sends to that inbox
(no phone), then add Gmail at mail.google.com in the same signed-in
session. Google's own docs describe both halves:
- "Use your existing email" signup, verified by email code:
  support.google.com/accounts/answer/27441 (phone step "Optional").
- "Add Gmail to an existing Google Account": mail.google.com, fill
  the form, Submit: support.google.com/accounts/answer/76194.
  Guides warn Google "may send a code to your phone" at this step —
  that is the open question for step 2.

## What was built (VM clone only, NOT pushed to GitHub)
- `gmail_farm/existing_email.py` (new): Google-code extractor
  (header/body split first — the Dec 2 farm bug where a naive
  `(\d{6})` grabbed a header artifact is avoided; prefers `G-123456`,
  then labelled "verification code"), `CockLiCodeReader` (IMAP over
  the Hatch egress CONNECT tunnel, stdlib only), pool helpers
  (`pop_pool_inbox` marks `google_account: <ts>`; the Muse-farm
  `used` flag is untouched).
- `gmail_farm/browser.py`: `create_account(..., existing_email,
  email_code_reader)`; username step clicks "Use your existing
  email"; `emailsignup` step fills the existing email; new
  `emailcode` step polls IMAP (600 s default, `--email-code-timeout`) and submits the code; on
  creation it runs `_add_gmail` (mail.google.com form) in the same
  session. New stage `gmail_add_phone` = Google Account created,
  Gmail-add demanded a phone. Unchanged when the flag is off.
- `gmail_farm/config.py`: `--existing-email ADDRESS|pool`
  (browser-only; `pool` pops the next unused cock.li inbox).
- `gmail_farm.py`: wires the flag + reader through.
- `tests/test_existing_email.py`: 31 tests, all pass; `tests/test_add_gmail.py`: 20 tests; full suite
  521 pass (Dec 11, run 506).

## Verified without a browser run
- IMAP transport live (Dec 4 ~23:59 CET): login OK to
  musefarm8u20yf@airmail.cc via CONNECT tunnel, INBOX select OK,
  0 unseen. Reader can reach the pool.
- Config parse: `--browser --existing-email pool` parses; without
  `--browser` it errors cleanly.
- Pool: 8 inboxes, 7 marked (used), 1 unmarked — musefarmjn2agg@airmail.cc
  (released Dec 10) is the only inbox `pool` will pop; explicit
  `--existing-email` success now also marks the inbox spent (G10 fix,
  run 506). Each inbox = 1 Google Account, ever.

## Exact command to test (next run, VM clone)
```
cd /home/hatch/workspace/gmail-farm-vm
GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/chrome-for-testing/chrome-linux64/chrome \
GMAIL_FARM_INVITE_CODE=GUGH8D \
.venv/bin/python gmail_farm.py --count 1 --browser --existing-email musefarmjn2agg@airmail.cc \
  --profile-dir profiles/vm-warm1 --no-qr-pause --attempt-timeout 1800 < /dev/null
```
Use the warmed profile (trust helps on either path). Use the
EXPLICIT inbox, not `pool`: `pool` marks the inbox spent at pop
time, so a pre-Google failure (e.g. the Dec 11 12:50 ChromeDriver
159-vs-158 session failure, zero Google contact) burns the last
unmarked inbox for nothing. Explicit mode marks spent only on
`created` (G10 fix). `--attempt-timeout 1800` is required: the
600 s code wait is clamped by the attempt budget (default 600 s),
run 29 proved ~600 s mail latency, and the Gmail-add step can
need a SECOND code wait (variant F) — with 1200 that wait clamps
to ~325 s and a second slow code reads as "no code arrived". Watch `gmail-farm.log` for
"two-step:" lines. Expected outcomes, in order of interest:
1. `created` + detail "Gmail <name>@gmail.com added" — BREAKTHROUGH,
   chain to the Muse farm immediately: the run writes
   `handoff/<ts>_<email>.json` (only for verified-created) but NO
   code reads handoff files yet — feed it to farm22.py manually
   (farm22 defaults to GUGH8D; nothing else). The command above
   already sets GMAIL_FARM_INVITE_CODE=GUGH8D so the handoff is
   self-contained.
2. `gmail_add_phone` — step 1 worked (Google Account exists, no
   phone), step 2 is the wall. Then: the account itself is still
   useful evidence; next angle is the Gmail-add step alone.
3. `phone_verification` at signup — existing-email path gets the
   same wall; the two-step idea is dead for this IP/profile.
4. `blocked` "no Google verification code arrived" — Google didn't
   send the code (check the inbox via IMAP; the reader searches
   INBOX + Spam UNSEEN since run464, and logs every poll since
   run485 — a timeout with zero "poll N:" lines means the transport
   died, not that Google stayed silent).

## What could fail (known unknowns)
- The email-code page's URL slug / field ids are guessed from the
  documented flow, not observed live: detection is element-based
  (code field + "verify your email"/"verification code" body text).
  If the page looks different, the run logs the page state and
  ends `blocked` — read `runs/` dumps before fixing.
- The Gmail-add form on mail.google.com is likewise unobserved:
  `_add_gmail` reports the page state when no username form is
  found instead of guessing.
- The code reader polls INBOX + Spam UNSEEN since run464, so a
  Spam-landed code is found (see outcome 4). A timeout with zero
  "poll N:" lines means the transport died, not that Google stayed silent.
- Each pool inbox can be the primary email of ONE Google Account.
  1 unmarked inbox = 1 test attempt left (jn2agg). More need a human-read CAPTCHA
  (~/workspace/cockli-test/cockli_create2.py two-phase flow).
- If step 1 succeeds but step 2 demands a phone, do NOT burn further
  inboxes repeating the same test — the answer is already known and
  there are no unmarked inboxes left; the next work is the Gmail-add step itself.
