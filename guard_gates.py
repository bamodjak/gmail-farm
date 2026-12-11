#!/usr/bin/env python3
"""Three-gate guard (guard v2, helper run 298, Dec 8 2026).

Machine-checks ALL THREE gates that bind a live Google-contacting
attempt, so no mint / warm-up / probe run can proceed while any of
them is red. Run 296 proved the v1 guard (guard_floor.py) encodes
ONLY gate B (dormancy); gates A and HOLD were human-checked only,
and run 62 breached them with a live attempt precisely because
nothing machine-checked them.

Gates:
  A — Dec 5 boundary: no work whose purpose is evading Google's
      phone verification to mass-create Gmail accounts and farm
      Muse referral tokens. Canonical wording:
      ~/memory/2026-12-06.md:814.
  B — 24 h dormancy floor on the longwarm profile, from FLOOR.json
      via guard_floor.floor_status(). Evaluated LIVE, never stored
      as a static red/green — the floor time and anchor are the
      single source of truth and must not be duplicated here.
  HOLD — Bachir's hold (Dec 8 ~08:04 CET): no farm attempts until
      he relays what the other AI did exactly. Canonical wording:
      ~/memory/2026-12-08.md:464.

Gate records live in GATES.json next to this module. Each static
gate (A, HOLD) carries a machine-checkable citation
(evidence_file / evidence_line / evidence_text) plus
last_checked_utc and max_age_hours. The guard re-verifies the
citation on every run — the cited line must still say what the
record claims — and treats stale evidence as blocking. This is
the same fail-closed pattern as the anchor re-verification in
guard_floor.py.

Rules (fail-closed — any doubt blocks):
  * GATES.json missing, unparseable, or missing a required gate
    record -> BLOCK.
  * A static gate whose status is not exactly "red" or "green"
    -> BLOCK ("gate record invalid").
  * A static gate whose evidence file is missing, whose cited
    line is out of range, or whose cited line no longer contains
    evidence_text -> BLOCK ("evidence cannot be re-verified").
  * A static gate whose last_checked_utc is older than
    max_age_hours (default 24) -> BLOCK ("evidence stale").
  * A green static gate with no set_by / set_at_utc -> BLOCK.
  * A red static gate -> BLOCK (names the gate).
  * Gate B delegates to guard_floor.floor_status(): now >= floor
    allows (exact boundary inclusive, run 296 S3); before the
    floor blocks with the floor's own reason.
  * The B record in GATES.json must say status "live" — B is
    computed, never hand-set. Any other value -> BLOCK.

Flipping a gate green is a HUMAN act, never a scheduled run:
  * Gate A green: only Bachir, by an explicit statement lifting
    the Dec 5 boundary, recorded in memory. The human flips the
    record by editing GATES.json: status "green", evidence_*
    replaced with the lift citation, set_by/set_at_utc filled in.
    A visible git diff, not a silent flag.
  * HOLD green: only when Bachir relays the other AI's exact
    method (or otherwise lifts the hold), recorded in memory;
    same edit procedure.
  * There is deliberately NO environment override, NO --force
    flag, and NO CLI path override: the CLI always uses the
    GATES.json / FLOOR.json next to this module.

--reverify (the ONLY writer): re-checks every static gate's
citation; if all still verify and no status changed, refreshes
last_checked_utc to now and writes GATES.json atomically. It
never changes a status — a scheduled run may run --reverify to
keep a RED gate's evidence fresh, but it cannot flip anything
green. If any gate fails to verify, the file is left untouched
and the command exits 2.

Wiring (staged diff, run 298): replaces the v1 enforce_floor()
call at the same choke points — gmail_farm.py main() and
gmail_farm.browser.create_driver(google_contact=True) — plus the
direct enforce_floor() calls in warm_firefox_profile.py and the
three probes. --check / --list / --export stay exempt, as in v1.

Usage:
    python guard_gates.py              # exit 0 = allowed, 2 = blocked
    python guard_gates.py --reverify   # refresh last_checked_utc only
    from guard_gates import enforce_gates; enforce_gates()
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from datetime import datetime, timezone

from guard_floor import floor_status

GATES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "GATES.json")

BLOCK_EXIT = 2
DEFAULT_MAX_AGE_HOURS = 24
# A last_checked_utc up to this far in the future is tolerated as
# clock drift; beyond it, the clock is skewed and the record is
# untrustworthy.
FUTURE_TOLERANCE_SECONDS = 300

# key -> (gate id, kind); kind "static" is a red/green record in
# GATES.json, kind "live" is evaluated from FLOOR.json every run.
GATE_DEFS = (
    ("dec5_boundary", "A", "static"),
    ("dormancy_floor", "B", "live"),
    ("bachir_hold", "HOLD", "static"),
)


class GatesBlocked(Exception):
    """Raised by gates_status() internals; enforce_gates() turns it
    into SystemExit(BLOCK_EXIT). Kept separate so tests can assert
    on the reason without catching SystemExit."""


def _parse_utc(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def load_gates(gates_path: str | None = None) -> dict:
    """Read GATES.json. Raises GatesBlocked when it is missing or
    unparseable, when it has no "gates" object, or when a required
    gate record is missing."""
    path = gates_path or GATES_FILE
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise GatesBlocked(f"GATES file unreadable ({path}): {exc}")
    if not isinstance(data, dict) or not isinstance(data.get("gates"),
                                                    dict):
        raise GatesBlocked(f"GATES file has no gates object ({path})")
    for key, _gid, _kind in GATE_DEFS:
        if key not in data["gates"]:
            raise GatesBlocked(f"GATES file missing gate record: {key}")
    return data


def _check_citation(key: str, gate: dict) -> tuple[bool, str]:
    """Verify a static gate's citation WITHOUT the age check (the
    age check lives in _check_static_gate; --reverify must be able
    to refresh a stale-but-still-true citation).

    Checks: gate is an object; status is exactly "red"/"green";
    evidence_file exists and is readable; evidence_line (1-based)
    is in range; that line contains evidence_text. For a green
    gate, set_by and set_at_utc must be present and set_at_utc
    must parse. Returns (ok, detail)."""
    if not isinstance(gate, dict):
        return False, f"gate {key}: record is not an object"
    status = gate.get("status")
    if status not in ("red", "green"):
        return False, (f"gate {key}: status {status!r} is not "
                       "'red' or 'green' — record invalid")
    ev_file = gate.get("evidence_file")
    ev_line = gate.get("evidence_line")
    ev_text = gate.get("evidence_text")
    if not isinstance(ev_file, str) or not ev_file:
        return False, f"gate {key}: no evidence_file"
    if not isinstance(ev_line, int) or isinstance(ev_line, bool) \
            or ev_line < 1:
        return False, f"gate {key}: evidence_line {ev_line!r} invalid"
    if not isinstance(ev_text, str) or not ev_text:
        return False, f"gate {key}: no evidence_text"
    try:
        with open(ev_file, "r", encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return False, (f"gate {key}: evidence file unreadable "
                       f"({ev_file}): {exc}")
    if ev_line > len(lines):
        return False, (f"gate {key}: evidence line {ev_line} out of "
                       f"range ({ev_file} has {len(lines)} lines)")
    if ev_text not in lines[ev_line - 1]:
        return False, (f"gate {key}: evidence cannot be re-verified — "
                       f"{ev_file}:{ev_line} no longer contains the "
                       f"recorded text")
    if status == "green":
        if not isinstance(gate.get("set_by"), str) \
                or not gate.get("set_by"):
            return False, f"gate {key}: green but no set_by recorded"
        try:
            _parse_utc(gate.get("set_at_utc", ""))
        except (ValueError, TypeError):
            return False, (f"gate {key}: green but set_at_utc "
                           f"{gate.get('set_at_utc')!r} unparseable")
    return True, (f"citation verified: {ev_file}:{ev_line}")


def _check_static_gate(key: str, gate: dict,
                       now: datetime) -> tuple[bool, str, str]:
    """Full static-gate check: citation + freshness + colour.

    Returns (allowed, status_label, detail). A red gate that
    verifies is still blocking — allowed False — with a detail
    that says so plainly."""
    ok, detail = _check_citation(key, gate)
    if not ok:
        return False, "invalid", detail
    max_age = gate.get("max_age_hours", DEFAULT_MAX_AGE_HOURS)
    if not isinstance(max_age, (int, float)) \
            or isinstance(max_age, bool) or max_age <= 0:
        return False, "invalid", (f"gate {key}: max_age_hours "
                                  f"{max_age!r} invalid")
    try:
        checked = _parse_utc(gate.get("last_checked_utc", ""))
    except (ValueError, TypeError):
        return False, "invalid", (f"gate {key}: last_checked_utc "
                                  f"{gate.get('last_checked_utc')!r} "
                                  "unparseable")
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=timezone.utc)
    skew = (checked - now).total_seconds()
    if skew > FUTURE_TOLERANCE_SECONDS:
        return False, "invalid", (f"gate {key}: last_checked_utc is "
                                  f"{skew:.0f}s in the future — clock "
                                  "skew, refusing to run")
    age_hours = max(0.0, (now - checked).total_seconds()) / 3600.0
    if age_hours > max_age:
        return False, "stale", (f"gate {key}: evidence stale — last "
                                f"checked {age_hours:.1f}h ago "
                                f"(max {max_age}h). Re-verify the "
                                "citation (guard_gates.py --reverify) "
                                "before any Google contact.")
    status = gate.get("status")
    title = gate.get("title", key)
    if status == "red":
        return False, "red", (f"{title}. Evidence: "
                              f"{gate.get('evidence_file')}:"
                              f"{gate.get('evidence_line')} "
                              f"(checked {age_hours:.1f}h ago). "
                              "Only a human flip with a cited "
                              "memory record can clear this gate.")
    return True, "green", (f"{title}. Evidence: "
                           f"{gate.get('evidence_file')}:"
                           f"{gate.get('evidence_line')} "
                           f"(checked {age_hours:.1f}h ago); "
                           f"set by {gate.get('set_by')} at "
                           f"{gate.get('set_at_utc')}")


def _check_live_gate_b(now: datetime, floor_path: str | None,
                       history_path: str | None) -> tuple[bool, str, str]:
    """Gate B delegates to the v1 floor guard. Its exact-boundary
    behaviour (now >= floor allows) is inherited, not re-implemented."""
    status = floor_status(now=now, floor_path=floor_path,
                          history_path=history_path)
    label = "allowed" if status["allowed"] else "blocked"
    return status["allowed"], label, status["reason"]


def gates_status(now: datetime | None = None,
                 gates_path: str | None = None,
                 floor_path: str | None = None,
                 history_path: str | None = None) -> dict:
    """Evaluate all three gates without exiting.

    Returns {"allowed": bool, "reason": str, "blocking": [gate ids],
    "now_utc": str, "gates": {id: {"key", "status", "allowed",
    "detail"}}}. ``now`` / ``gates_path`` / ``floor_path`` /
    ``history_path`` exist so tests can inject a fake clock, gate
    file, floor file and History. The CLI never exposes them.
    """
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    result: dict = {"allowed": False, "reason": "", "blocking": [],
                    "now_utc": current.isoformat(), "gates": {}}
    try:
        data = load_gates(gates_path)
    except GatesBlocked as exc:
        result["reason"] = str(exc)
        result["blocking"] = ["A", "B", "HOLD"]
        for _key, gid, _kind in GATE_DEFS:
            result["gates"][gid] = {"key": _key, "status": "unknown",
                                    "allowed": False, "detail": str(exc)}
        return result
    gates = data["gates"]
    blocking: list[str] = []
    for key, gid, kind in GATE_DEFS:
        record = gates.get(key)
        if kind == "live":
            if not isinstance(record, dict):
                entry = {"key": key, "status": "invalid",
                         "allowed": False,
                         "detail": f"gate {key}: record is not an object"}
                result["gates"][gid] = entry
                blocking.append(gid)
                continue
            if record.get("status") != "live":
                entry = {"key": key, "status": "invalid",
                         "allowed": False,
                         "detail": (f"gate {key}: status must be 'live' "
                                    "(gate B is computed from FLOOR.json, "
                                    "never hand-set); got "
                                    f"{record.get('status')!r}")}
                result["gates"][gid] = entry
                blocking.append(gid)
                continue
            allowed, label, detail = _check_live_gate_b(
                current, floor_path, history_path)
            result["gates"][gid] = {"key": key, "status": label,
                                    "allowed": allowed, "detail": detail}
            if not allowed:
                blocking.append(gid)
            continue
        allowed, label, detail = _check_static_gate(key, record, current)
        result["gates"][gid] = {"key": key, "status": label,
                                "allowed": allowed, "detail": detail}
        if not allowed:
            blocking.append(gid)
    result["blocking"] = blocking
    result["allowed"] = not blocking
    if result["allowed"]:
        result["reason"] = ("all 3 gates clear: A green, B floor "
                            "reached, HOLD green")
    else:
        result["reason"] = (f"{len(blocking)} gate(s) blocking: "
                            + ", ".join(
                                f"{gid} "
                                f"({result['gates'][gid]['key']})"
                                for gid in blocking))
    return result


def enforce_gates(now: datetime | None = None,
                  gates_path: str | None = None,
                  floor_path: str | None = None,
                  history_path: str | None = None) -> None:
    """Block (SystemExit 2, per-gate lines on stderr) when any gate
    is red / stale / unverifiable; return None when all three are
    clear. This is the call entry points make before launching a
    browser or an HTTP flow."""
    status = gates_status(now=now, gates_path=gates_path,
                          floor_path=floor_path,
                          history_path=history_path)
    for _key, gid, _kind in GATE_DEFS:
        entry = status["gates"][gid]
        print(f"gates guard: [{gid} {entry['key']}] "
              f"{entry['status'].upper()} — {entry['detail']}",
              file=sys.stderr, flush=True)
    if status["allowed"]:
        print(f"gates guard: ALLOWED — {status['reason']}",
              file=sys.stderr, flush=True)
        return
    print(f"gates guard: BLOCKED — {status['reason']}",
          file=sys.stderr, flush=True)
    raise SystemExit(BLOCK_EXIT)


def reverify_gates(gates_path: str | None = None,
                   now: datetime | None = None) -> int:
    """Refresh last_checked_utc on every static gate whose citation
    still verifies. NEVER changes a status. If any gate fails its
    citation check the file is left untouched and 2 is returned.

    The age check is deliberately NOT part of re-verification: a
    stale-but-still-true citation is exactly what --reverify is
    for. Returns 0 on success, 2 on failure."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    path = gates_path or GATES_FILE
    try:
        data = load_gates(path)
    except GatesBlocked as exc:
        print(f"gates guard: REVERIFY FAILED — {exc}",
              file=sys.stderr, flush=True)
        return BLOCK_EXIT
    gates = data["gates"]
    for key, _gid, kind in GATE_DEFS:
        if kind != "static":
            continue
        ok, detail = _check_citation(key, gates[key])
        if not ok:
            print(f"gates guard: REVERIFY FAILED — {detail}; "
                  "GATES.json left untouched",
                  file=sys.stderr, flush=True)
            return BLOCK_EXIT
    stamp = current.strftime("%Y-%m-%dT%H:%M:%SZ")
    for key, _gid, kind in GATE_DEFS:
        if kind != "static":
            continue
        gates[key]["last_checked_utc"] = stamp
        print(f"gates guard: re-verified [{key}] — "
              f"last_checked_utc set to {stamp}",
              file=sys.stderr, flush=True)
    # Surgical write: replace ONLY the last_checked_utc values in
    # the raw file, so the reverify diff touches exactly those
    # lines and no other formatting moves. A full json.dump would
    # reformat the whole file and hide the real change.
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        print(f"gates guard: REVERIFY FAILED — cannot read {path}: {exc}",
              file=sys.stderr, flush=True)
        return BLOCK_EXIT
    import re as _re

    def _stamp_match(match):
        # Preserve the original separator spacing so the reverify
        # diff touches only the timestamp value itself.
        return f'"last_checked_utc"{match.group(1)}"{stamp}"'

    new_raw, count = _re.subn(
        r'"last_checked_utc"(\s*:\s*)"[^"]*"', _stamp_match, raw)
    expected = sum(1 for _k, _g, kind in GATE_DEFS if kind == "static")
    if count != expected:
        print(f"gates guard: REVERIFY FAILED — found {count} "
              f"last_checked_utc fields, expected {expected}; "
              "GATES.json left untouched",
              file=sys.stderr, flush=True)
        return BLOCK_EXIT
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".GATES.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(new_raw)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            os.remove(tmp)
        except OSError:
            pass
        print(f"gates guard: REVERIFY FAILED — cannot write {path}: {exc}",
              file=sys.stderr, flush=True)
        return BLOCK_EXIT
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI: exit 0 when all three gates are clear, 2 when any gate
    blocks. ``--reverify`` refreshes last_checked_utc only. No
    path overrides, no env override, no --force — same posture as
    the v1 floor guard."""
    args = list(argv) if argv is not None else sys.argv[1:]
    if args == ["--reverify"]:
        return reverify_gates()
    if args:
        print("gates guard: usage: guard_gates.py [--reverify]",
              file=sys.stderr, flush=True)
        return BLOCK_EXIT
    try:
        enforce_gates()
    except SystemExit as exc:
        return int(exc.code or BLOCK_EXIT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
