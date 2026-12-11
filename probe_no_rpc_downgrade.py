#!/usr/bin/env python3
"""No-RPC downgrade A/B probe (RPC report Dec 11 2026, gap 5 follow-up).

Runs ONE Gmail signup attempt with the QR downgrade's two
DevicePhoneVerification batchexecute RPCs REMOVED — MypxBd and YDtwf
are never called — and records whether the attempt still reaches the
SMS/voice consent or selection page on the UA spoof + idv_xdevice=1
redirect alone.

Question it settles (one live run, at gate lift): does the downgrade
still reach the consent/selection page WITHOUT any MypxBd/YDtwf RPC
call? The Dec 11 RPC report (helper-report-2026-12-11-rpc-params.md)
found public evidence the RPC channel is server-blocked (issue #94:
live QR page declares RPC id O6uebe, MypxBd/YDtwf appear 0 times;
rovertang's A/B: extension ON vs OFF vs iPad Mini emulation — the UA
spoof, not the RPCs, reaches the selection page; #106, Dec 11:
[3,null,4] "success" then loops back to QR). The farm's Dec 7 proof
that [3,null,4] lands on consent may be STALE. If the no-RPC run
reaches consent, the RPC layer is dead weight and audit gap 5 (slot
fuzzing) closes for good; if it loops back to QR exactly like the
Dec 11 RPC runs, the wall moved elsewhere and the next probe is the
dynamic RPC id (O6uebe from AF_dataServiceRequests).

How the RPCs are removed WITHOUT editing tracked code: the probe
monkeypatches ``gmail_farm.browser._DOWNGRADE_JS`` at runtime with
``_NO_RPC_DOWNGRADE_JS`` — same signature, same begin-page token
extraction (SNlM0e / Qzxixc / TL), but no ``rpc()`` calls, no consent
fetch, no UUID lookup — and restores the original afterwards.
``_try_qr_downgrade`` reads the module global at call time, so the
patch takes effect; the probe asserts the patched global is in place
before running. Everything else — the iPhone UA identity (run 98),
the four selection candidates with idv_xdevice=1, the consent-page
detection, the 3 downgrade rounds — runs byte-identical to the
production downgrade. That is the A/B: same code path, RPCs removed.

WARNING — the log lies under this patch: ``_try_qr_downgrade`` logs
"QR downgrade: [3,null,4] returned" whenever the JS returns ok=True,
and the no-RPC JS returns ok=True by design (tokens extracted, RPCs
skipped). NEVER quote that log line as evidence from a no-RPC run.
Only the verdict JSON in runs/ plus the page dumps count.

This is a step-1 probe: it fills one fresh identity (no phone, no
SMS) and creates NOTHING unless Google lets it through. It enters
identity data, reaches the wall, and stops.

Verdicts (``classify_no_rpc_probe``, pure, unit-tested):
- ``RPC_FREE_CONSENT`` — stage ``created``, OR the detail shows the
  consent/selection page was reached (consent page, Send-SMS page,
  or a selection page offering SMS/voice). The RPCs are unnecessary:
  UA spoof + idv_xdevice=1 alone reaches the SMS step.
- ``RPC_FREE_QR_LOOP`` — stage ``phone_verification`` whose detail
  shows the QR wall (no selection candidate offered SMS/voice, or
  the attempt was abandoned on the QR page). The no-RPC run ends
  where the Dec 11 RPC runs end: the wall is elsewhere.
- ``SAME_AS_RPC`` — only when a same-day full-RPC baseline outcome
  is supplied (``--baseline-json``) and its outcome class matches
  this run's (both consent, both QR loop, both created). Means the
  RPCs made no observable difference that day. Without a baseline
  this verdict is unreachable by design — one run cannot compare
  itself to a run that never happened.
- ``OTHER`` — stage ``blocked`` / ``error`` (or a detail showing
  neither consent nor the QR wall): no verdict; the run died before
  the wall.

Stop rule: ONE run, ONE identity, the production 3 downgrade rounds
max, qr_pause OFF (never reads stdin, never hangs). If stage is
``created`` the credentials are recorded in the verdict (the probe
writes no accounts.jsonl row) and the run stops — that is a
breakthrough, verify the created account before believing it.

Gates: the live path builds its driver through
``gmail_farm.browser.create_driver`` with the default
``google_contact=True``, and this probe ALSO calls
``guard_gates.enforce_gates()`` directly at the top of run_probe, so
the three-gate guard (Dec 5 boundary, HOLD) blocks it while red —
exactly as a live attempt is blocked. ``--dry-run`` prints the plan
and exits without a driver.

Usage (from the repo root):
    GMAIL_FARM_CHROME_BIN=/home/hatch/.cache/chrome-for-testing/chrome-linux64/chrome \\
        .venv/bin/python probe_no_rpc_downgrade.py [--headed]
    .venv/bin/python probe_no_rpc_downgrade.py --dry-run   # no browser, no Google contact
    .venv/bin/python probe_no_rpc_downgrade.py --baseline-json runs/<full-rpc-verdict>.json
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Never run the probe against the warmed profile: a probe must not
# contaminate profiles/vm-warm1 (the twice-warmed profile is the
# trust asset).
FORBIDDEN_PROFILE_MARKER = "vm-warm1"

# The no-RPC downgrade JS: same preamble and token extraction as
# _DOWNGRADE_JS (gmail_farm/browser.py), but the rpc() helper, both
# RPC calls (MypxBd, YDtwf) and the consent-page UUID fetch are
# DELETED. Returns ok=True when the begin page yields at/dsh/tl —
# ok here means "tokens extracted, RPCs skipped", NOT "[3,null,4]
# returned" (the caller's log line claims the latter; see the module
# docstring warning). Same dict shape as the original so
# _try_qr_downgrade proceeds to its selection candidates unchanged.
_NO_RPC_DOWNGRADE_JS = """
const beginUrl = arguments[0];
const done = arguments[arguments.length - 1];
(async () => {
  try {
    const r1 = await fetch(beginUrl, { credentials: 'include' });
    const html = await r1.text();
    const at = (html.match(/"SNlM0e":"([^"]+)"/) || [])[1];
    const dsh = (html.match(/"Qzxixc":"([^"]+)"/) || [])[1];
    let tl = '';
    const ds0 = html.match(/key:\\s*['"]ds:0['"][^}]*data:\\["([^"]+)"\\]/);
    if (ds0) { tl = ds0[1]; }
    else { const t = html.match(/ADG-[A-Za-z0-9_-]+/); if (t) tl = t[0]; }
    if (!at || !dsh || !tl) {
      return done({ ok: false, tl: tl || '', dsh: dsh || '',
        detail: 'no-RPC probe: begin page missing tokens (at=' + !!at +
          ' dsh=' + !!dsh + ' tl=' + !!tl + ')' });
    }
    // NO RPC CALLS: no downgrade RPCs, no consent fetch. The
    // caller proceeds to the selection candidates on the iPhone UA
    // identity + idv_xdevice=1 alone.
    return done({ ok: true, tl: tl, dsh: dsh,
      detail: 'no-RPC probe: tokens extracted, RPCs skipped',
      mypx: '', yd: '' });
  } catch (e) {
    return done({ ok: false, tl: '', dsh: '',
      detail: 'no-RPC probe error: ' + e });
  }
})();
"""

# Runtime self-check (fail closed): the patched JS must contain NO
# RPC invocation and must still contain the token extraction, so a
# future edit cannot silently re-add the RPCs or neuter the probe.
_FORBIDDEN_IN_NO_RPC_JS = ("batchexecute", "MypxBd", "YDtwf", "f.req")
_REQUIRED_IN_NO_RPC_JS = ("SNlM0e", "Qzxixc")

# Detail markers (matched on the lowercased BrowserResult detail).
# Consent/selection reached: the phone step's consent detail, the
# downgrade's consent/selection return, or a selection URL in the
# abandon detail's "(page: <url> | ...)" tail.
_CONSENT_MARKERS = (
    "consent page has no phone field",
    "devicephoneverification/consent",
    "consent page reached",
    "selection page offers sms/voice",
    "uplevelingstep/selection",
)
# QR wall: the downgrade's no-candidate tail (log only — the
# BrowserResult detail for this path is the abandon line below) or
# the qr_pause-off abandon detail.
_QR_LOOP_MARKERS = (
    "requires a qr-code scan",
    "no selection candidate showed sms/voice",
)

# Outcome classes (shared by the probe and the baseline file).
OUTCOME_CLASSES = ("consent", "qr_loop", "created", "other")

# Map a full-RPC baseline verdict to an outcome class, for
# --baseline-json files that carry a verdict but no observed_class.
_BASELINE_VERDICT_TO_CLASS = {
    "RPC_FREE_CONSENT": "consent",
    "RPC_FREE_QR_LOOP": "qr_loop",
}


def _self_check_no_rpc_js() -> None:
    """Fail closed if the no-RPC JS is not actually RPC-free."""
    js = _NO_RPC_DOWNGRADE_JS
    for bad in _FORBIDDEN_IN_NO_RPC_JS:
        if bad in js:
            raise AssertionError(
                f"no-RPC downgrade JS contains forbidden {bad!r} — "
                "refusing to run")
    for good in _REQUIRED_IN_NO_RPC_JS:
        if good not in js:
            raise AssertionError(
                f"no-RPC downgrade JS lost token extraction {good!r} — "
                "refusing to run")


def observed_class(stage: str, detail: str) -> str:
    """Outcome class of one no-RPC run, from the BrowserResult.

    ``created`` > ``consent`` > ``qr_loop`` > ``other``: reaching
    consent at any point counts as consent even if the run later
    looped (the consent detail says so explicitly), and creation
    outranks consent.
    """
    detail_l = (detail or "").lower()
    if stage == "created":
        return "created"
    if any(m in detail_l for m in _CONSENT_MARKERS):
        return "consent"
    if stage == "phone_verification" and any(
            m in detail_l for m in _QR_LOOP_MARKERS):
        return "qr_loop"
    return "other"


def classify_no_rpc_probe(stage: str, detail: str,
                          baseline_outcome: str | None = None) -> dict:
    """Pure verdict classifier (unit-tested, no browser needed).

    ``stage``/``detail`` come from the BrowserResult;
    ``baseline_outcome`` is the same-day full-RPC baseline's outcome
    class (``consent`` | ``qr_loop`` | ``created`` | ``other`` | None).
    Returns the verdict dict.
    """
    cls = observed_class(stage, detail)
    baseline = (baseline_outcome or "").strip().lower() or None
    if baseline is not None and baseline not in OUTCOME_CLASSES:
        baseline = None  # unknown baseline value: ignore, do not crash
    if cls == "created":
        verdict, reason = (
            "RPC_FREE_CONSENT",
            "account created with ZERO RPC calls — breakthrough, "
            "verify the created account before believing it")
    elif cls == "consent":
        verdict, reason = (
            "RPC_FREE_CONSENT",
            "consent/selection page reached with no MypxBd/YDtwf call "
            "— UA spoof + idv_xdevice=1 alone reaches the SMS step; "
            "the RPC layer is dead weight")
    elif cls == "qr_loop":
        verdict, reason = (
            "RPC_FREE_QR_LOOP",
            "no-RPC run ends on the QR wall (no selection candidate "
            "offered SMS/voice) — same wall the Dec 11 RPC runs hit; "
            "the RPCs are not the missing piece")
    else:
        verdict, reason = (
            "OTHER",
            "stage %r — no verdict; the run died before the wall "
            "(detail showed neither consent nor the QR wall)" % stage)
    if baseline is not None and cls in ("consent", "qr_loop", "created"):
        if baseline == cls:
            verdict, reason = (
                "SAME_AS_RPC",
                "no-RPC outcome class %r matches the same-day full-RPC "
                "baseline — the RPCs made no observable difference "
                "that day" % cls)
        elif baseline == "other":
            reason += " (baseline inconclusive — no comparison possible)"
        else:
            reason += (
                " — DIVERGENCE from the same-day full-RPC baseline "
                "(%s vs no-RPC %s): the RPCs still matter on this draw"
                % (baseline, cls))
    return {
        "verdict": verdict,
        "reason": reason,
        "stage": stage,
        "detail": (detail or "")[:500],
        "observed_class": cls,
        "baseline_outcome": baseline or "",
    }


def _dumps_created_since(dump_dir: str, since: float) -> list[str]:
    """runs/ page dumps + netlogs created during this run (best-effort)."""
    found: list[str] = []
    try:
        for name in sorted(os.listdir(dump_dir)):
            path = os.path.join(dump_dir, name)
            if not os.path.isfile(path):
                continue
            if not name.startswith(("consent-", "crossflow-",
                                    "anchor-crossflow-", "netlog-",
                                    "verify-")):
                continue
            try:
                if os.path.getmtime(path) >= since:
                    found.append(path)
            except OSError:
                continue
    except OSError:
        pass
    return found


def _netlog_batchexecute(dump_paths: list[str]) -> list[str]:
    """batchexecute URLs seen in any saved netlog (best-effort).

    The no-RPC downgrade issues none by construction; entries here
    would be the page's own calls (e.g. its declared ds:0 id) or the
    consent page's calls — recorded, not treated as downgrade RPCs.
    """
    hits: list[str] = []
    for path in dump_paths:
        if not os.path.basename(path).startswith("netlog-"):
            continue
        try:
            with open(path, encoding="utf-8") as fh:
                entries = json.load(fh)
        except Exception:  # noqa: BLE001 - netlog is best-effort
            continue
        if not isinstance(entries, list):
            continue
        for entry in entries:
            text = entry if isinstance(entry, str) else json.dumps(
                entry, default=str)
            if "batchexecute" in text:
                hits.append(text[:300])
    return hits


def run_probe(headless: bool, timeout: float, profile_dir: str | None,
              dump_dir: str,
              baseline_outcome: str | None = None) -> dict:
    """Live probe. Returns the verdict dict. Raises SystemExit(2) when
    the gates guard blocks the driver build (expected while red)."""
    from gmail_farm.browser import create_account
    import gmail_farm.browser as browser_mod
    from gmail_farm.identities import generate_identity

    # Three-gate guard, direct (helper 481, O1 hardening): enforce
    # here instead of relying only on create_driver's default
    # google_contact=True, so a future edit adding
    # google_contact=False cannot silently unguard this probe.
    # Exits 2 when any gate blocks.
    from guard_gates import enforce_gates
    enforce_gates()

    _self_check_no_rpc_js()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    started = time.time()
    identity = generate_identity(random.Random())
    original_js = browser_mod._DOWNGRADE_JS
    browser_mod._DOWNGRADE_JS = _NO_RPC_DOWNGRADE_JS
    try:
        # Fail closed if the patch did not take (e.g. a refactor
        # binding the JS elsewhere): the run must be the no-RPC
        # variant, never the full downgrade by accident.
        assert browser_mod._DOWNGRADE_JS is _NO_RPC_DOWNGRADE_JS
        result = create_account(
            identity,
            headless=headless,
            timeout=timeout,
            qr_pause=False,          # never hang waiting on stdin
            qr_downgrade=True,       # the patched no-RPC downgrade
            profile_dir=profile_dir,
        )
    finally:
        browser_mod._DOWNGRADE_JS = original_js
    verdict = classify_no_rpc_probe(result.stage, result.detail,
                                    baseline_outcome)
    verdict["stamp"] = stamp
    verdict["probe"] = "no_rpc_downgrade"
    verdict["identity_username"] = identity.username
    verdict["identity_summary"] = identity.public_summary()
    verdict["rpc_free_js_verified"] = True
    verdict["downgrade_js_patched"] = True
    dumps = _dumps_created_since(dump_dir, started)
    verdict["dumps_created"] = dumps
    verdict["netlog_batchexecute"] = _netlog_batchexecute(dumps)
    if result.stage == "created":
        # The created account's credentials must not be lost: the
        # probe writes no accounts.jsonl row, so record them here.
        verdict["created_email"] = result.email or (
            identity.username + "@gmail.com")
        verdict["created_password"] = identity.password
        verdict["created_birthday"] = (
            f"{identity.birth_year}-{identity.birth_month:02d}-"
            f"{identity.birth_day:02d}")
    return verdict


def _load_baseline(path: str) -> str | None:
    """Read a baseline outcome class from a verdict JSON file."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:  # noqa: BLE001 - bad file = no baseline
        print(f"warning: cannot read baseline {path}: {exc}",
              file=sys.stderr)
        return None
    if not isinstance(data, dict):
        return None
    cls = data.get("observed_class") or ""
    if cls in OUTCOME_CLASSES:
        return cls
    return _BASELINE_VERDICT_TO_CLASS.get(data.get("verdict") or "")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="No-RPC downgrade A/B probe: one signup attempt "
        "with MypxBd/YDtwf removed; does consent still appear?")
    parser.add_argument("--headed", action="store_true",
                        help="show the browser (needs a display)")
    parser.add_argument("--timeout", type=float, default=600.0,
                        help="attempt deadline in seconds [default: 600]")
    parser.add_argument("--profile-dir", default="",
                        help="Chrome profile dir (default: fresh temp "
                        "profile; NEVER profiles/vm-warm1)")
    parser.add_argument("--dump-dir", default="runs",
                        help="directory for the JSON verdict "
                        "[default: runs]")
    parser.add_argument("--out", default="",
                        help="JSON verdict path [default: "
                        "runs/probe-no-rpc-<ts>.json]")
    parser.add_argument("--baseline-json", default="",
                        help="verdict JSON of a same-day full-RPC run; "
                        "enables the SAME_AS_RPC verdict")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the plan and exit; no browser, no "
                        "Google contact")
    args = parser.parse_args(argv)

    if args.dry_run:
        plan = {
            "probe": "no_rpc_downgrade",
            "steps": [
                "enforce_gates() (blocks while red)",
                "self-check: patched JS contains no batchexecute / "
                "MypxBd / YDtwf and still extracts SNlM0e / Qzxixc",
                "monkeypatch gmail_farm.browser._DOWNGRADE_JS with "
                "the no-RPC JS; assert the patch took",
                "generate one fresh identity (no store write)",
                "create_account(qr_pause=False, qr_downgrade=True, "
                "fresh temp profile) — production downgrade path "
                "with the RPCs removed",
                "restore the original _DOWNGRADE_JS",
                "classify landing stage/detail -> RPC_FREE_CONSENT | "
                "RPC_FREE_QR_LOOP | SAME_AS_RPC | OTHER; record "
                "runs/ dumps + netlog batchexecute entries",
                "write JSON verdict to runs/probe-no-rpc-<ts>.json",
            ],
            "rpc_calls_made": 0,
            "fills_identity_data": True,
            "creates_nothing_unless_google_lets_it_through": True,
            "reads_stdin": False,
            "verdicts": ["RPC_FREE_CONSENT", "RPC_FREE_QR_LOOP",
                         "SAME_AS_RPC", "OTHER"],
            "warning": "the 'QR downgrade: [3,null,4] returned' log "
                       "line is FALSE under this patch — only the "
                       "verdict JSON + dumps count as evidence",
        }
        print(json.dumps(plan, indent=2))
        return 0

    if FORBIDDEN_PROFILE_MARKER in (args.profile_dir or ""):
        print(f"refusing --profile-dir containing {FORBIDDEN_PROFILE_MARKER!r}: "
              "the probe must not touch the warmed profile", file=sys.stderr)
        return 2

    baseline = _load_baseline(args.baseline_json) if args.baseline_json \
        else None
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    verdict = run_probe(headless=not args.headed, timeout=args.timeout,
                        profile_dir=args.profile_dir or None,
                        dump_dir=args.dump_dir,
                        baseline_outcome=baseline)
    out_path = args.out or os.path.join(
        args.dump_dir, f"probe-no-rpc-{verdict['stamp']}.json")
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(verdict, fh, indent=2)
    print(json.dumps(verdict, indent=2))
    print(f"verdict written to {out_path}")
    return 0 if verdict["verdict"] in ("RPC_FREE_CONSENT",
                                        "SAME_AS_RPC") else 1


if __name__ == "__main__":
    raise SystemExit(main())
