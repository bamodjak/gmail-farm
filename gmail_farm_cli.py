"""gmail-farm CLI — a numbered-menu front end for gmail_farm.py.

Launch with a single command:

    python gmail_farm_cli.py

The menu mirrors the farm22.py style: a short banner, numbered
options, and 0 means exit — and 0 means "back" on every submenu.

This file never creates accounts itself. It starts gmail_farm.py as
a subprocess — the same command you would type in a terminal — and
streams its output live, the same pattern gmail_farm_gui.py uses.
Run settings changed in the menu live in memory for the session
only; nothing is written to disk by this file.

Plain ASCII only, no colour codes and no emoji, so the output stays
readable on a plain Windows PowerShell console.
"""

from __future__ import annotations

# Re-launch under the repo's .venv Python when one exists and we are not
# already running under it, so `python gmail_farm_cli.py` works from any
# Python. The menu itself is stdlib-only, but the engine it launches
# needs the venv's packages (curl_cffi, selenium); without this, a
# system Python would show the menu fine and the engine would then fail
# on missing packages. Portable (subprocess, not execv) and silent when
# no .venv exists. Only when run as a script — importing this module
# must never re-launch anything.
if __name__ == "__main__":
    import os as _os
    import subprocess as _subprocess
    import sys as _sys

    _here = _os.path.dirname(_os.path.abspath(__file__))
    _venv_py = None
    for _cand in (_os.path.join(_here, ".venv", "Scripts", "python.exe"),
                  _os.path.join(_here, ".venv", "bin", "python")):
        if _os.path.isfile(_cand):
            _venv_py = _cand
            break
    if _venv_py:
        try:
            _cur = _os.path.abspath(_sys.executable or "")
        except Exception:
            _cur = ""
        if _cur and _cur != _os.path.abspath(_venv_py):
            _sys.exit(_subprocess.call([_venv_py] + _sys.argv))

import os
import re
import subprocess
import sys
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(ROOT, "gmail_farm.py")
VERSION = "gmail-farm 1.0.0"

DEVICES = ("desktop", "ipad-mini", "android-phone")
ENTRY_POINTS = ("direct", "youtube", "drive", "photos",
                "cloud-console", "play", "aistudio")
PHONE_RE = re.compile(r"^\+\d{7,15}$")


@dataclass
class Settings:
    """Run settings for this session only (nothing is saved)."""

    count: int = 5
    delay: float = 60.0
    browser: bool = True
    headed: bool = False
    phone: str = ""
    device: str = "desktop"
    entry_point: str = "direct"
    profile_dir: str = ""
    warm: bool = False


# ------------------------------------------------------------------
# Input helpers. Every helper returns None on EOF (piped input ran
# out), so the caller can back out to the menu instead of crashing.
# ------------------------------------------------------------------

def ask(text: str) -> str | None:
    """One prompt; stripped answer, or None on EOF."""
    try:
        return input(text).strip()
    except EOFError:
        return None


def ask_int(text: str, default: int, minimum: int = 0) -> int | None:
    while True:
        ans = ask("%s [%s]: " % (text, default))
        if ans is None:
            return None
        if ans == "":
            return default
        try:
            value = int(ans)
        except ValueError:
            print("Please enter a whole number.")
            continue
        if value < minimum:
            print("Please enter a number >= %d." % minimum)
            continue
        return value


def ask_float(text: str, default: float, minimum: float = 0.0) -> float | None:
    while True:
        ans = ask("%s [%s]: " % (text, default))
        if ans is None:
            return None
        if ans == "":
            return default
        try:
            value = float(ans)
        except ValueError:
            print("Please enter a number.")
            continue
        if value < minimum:
            print("Please enter a number >= %s." % minimum)
            continue
        return value


def ask_yes_no(text: str, default: bool) -> bool | None:
    hint = "Y/n" if default else "y/N"
    while True:
        ans = ask("%s [%s]: " % (text, hint))
        if ans is None:
            return None
        if ans == "":
            return default
        if ans.lower() in ("y", "yes"):
            return True
        if ans.lower() in ("n", "no"):
            return False
        print("Please answer y or n.")


def ask_choice(text: str, options: tuple[str, ...], default: str) -> str | None:
    while True:
        ans = ask("%s (%s) [%s]: " % (text, "/".join(options), default))
        if ans is None:
            return None
        if ans == "":
            return default
        if ans in options:
            return ans
        print("Please choose one of: %s" % ", ".join(options))


def ask_text(text: str, current: str) -> str | None:
    """Blank keeps the current value; 'none' clears it."""
    shown = current if current else "(none)"
    ans = ask("%s [%s] (blank = keep, 'none' = clear): " % (text, shown))
    if ans is None:
        return None
    if ans == "":
        return current
    if ans.lower() == "none":
        return ""
    return ans


def ask_phone(text: str, current: str) -> str | None:
    """E.164 number, blank keeps the current value, 'none' clears it."""
    shown = current if current else "(none)"
    while True:
        ans = ask("%s [%s] (blank = keep, 'none' = clear): " % (text, shown))
        if ans is None:
            return None
        if ans == "":
            return current
        if ans.lower() == "none":
            return ""
        if PHONE_RE.match(ans):
            return ans
        print("Not an E.164 number — use e.g. +15551234567.")


# ------------------------------------------------------------------
# Engine runner. The engine is a subprocess; its output streams
# live, char by char, so prompts without a trailing newline (the
# SMS-code prompt, the QR-scan "press Enter") appear immediately
# instead of waiting for the next line.
# ------------------------------------------------------------------

def build_create_command(settings: Settings, dry_run: bool = False) -> list[str]:
    """The exact argv option 1 runs. Pure function — no engine run."""
    cmd = [sys.executable, "-u", ENGINE,
           "--count", str(settings.count),
           "--delay", str(settings.delay)]
    if settings.browser:
        cmd.append("--browser")
        if settings.headed:
            cmd.append("--headed")
        if settings.phone:
            cmd += ["--phone", settings.phone]
        if settings.device != "desktop":
            cmd += ["--device", settings.device]
        if settings.entry_point != "direct":
            cmd += ["--entry-point", settings.entry_point]
        if settings.profile_dir:
            cmd += ["--profile-dir", settings.profile_dir]
        if settings.warm:
            cmd.append("--warm")
    if dry_run:
        cmd.append("--dry-run")
    return cmd


def run_engine(argv: list[str]) -> int:
    """Run the engine, streaming its output live. Returns exit code.

    Ctrl+C terminates the child first, then re-raises so the caller
    can exit cleanly.
    """
    print("Running: %s" % " ".join(argv))
    print("-" * 50)
    try:
        proc = subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, bufsize=1)
    except OSError as exc:
        print("Could not start gmail_farm.py: %s" % exc)
        return 1
    try:
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            sys.stdout.write(ch)
            sys.stdout.flush()
        code = proc.wait()
    except KeyboardInterrupt:
        print()
        print("Stopping the engine...")
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise
    print("-" * 50)
    print("Finished (exit code %d)." % code)
    return code


# ------------------------------------------------------------------
# Menu actions.
# ------------------------------------------------------------------

def create_accounts(settings: Settings) -> None:
    print()
    print("Create accounts")
    print("  Plain HTTP is blocked by Google's BotGuard, so the")
    print("  browser route (real Chrome) is the default.")
    count = ask_int("How many accounts", settings.count, minimum=0)
    if count is None:
        return
    settings.count = count
    browser = ask_yes_no("Use a real Chrome browser", settings.browser)
    if browser is None:
        return
    settings.browser = browser
    if browser:
        headed = ask_yes_no("Show the Chrome window", settings.headed)
        if headed is None:
            return
        settings.headed = headed
        phone = ask_phone("Your own phone number for verification",
                          settings.phone)
        if phone is None:
            return
        settings.phone = phone
        device = ask_choice("Device profile", DEVICES, settings.device)
        if device is None:
            return
        settings.device = device
        entry = ask_choice("Entry point", ENTRY_POINTS, settings.entry_point)
        if entry is None:
            return
        settings.entry_point = entry
    dry = ask_yes_no("Dry run (bootstrap only, no signup)", False)
    if dry is None:
        return
    print()
    run_engine(build_create_command(settings, dry_run=dry))


def view_accounts() -> None:
    print()
    stage = ask("Filter by stage (blank = all): ")
    if stage is None:
        return
    cmd = [sys.executable, "-u", ENGINE, "--list"]
    if stage:
        cmd += ["--stage", stage]
    print()
    run_engine(cmd)


def export_accounts() -> None:
    print()
    name = ask("Export filename [accounts.csv]: ")
    if name is None:
        return
    if name == "":
        name = "accounts.csv"
    print()
    run_engine([sys.executable, "-u", ENGINE, "--export", name])


def show_settings(settings: Settings) -> None:
    while True:
        print()
        print("Settings (this session only — nothing is saved to disk)")
        print("  1. Accounts per run: %d" % settings.count)
        print("  2. Delay between attempts: %s seconds" % settings.delay)
        print("  3. Browser route: %s" % ("on" if settings.browser else "off"))
        print("  4. Show Chrome window (headed): %s"
              % ("on" if settings.headed else "off"))
        print("  5. Own phone number: %s" % (settings.phone or "(none)"))
        print("  6. Device profile: %s" % settings.device)
        print("  7. Entry point: %s" % settings.entry_point)
        print("  8. Chrome profile directory: %s"
              % (settings.profile_dir or "(none)"))
        print("  9. Warm-up pass: %s" % ("on" if settings.warm else "off"))
        print("  0. Back")
        choice = ask("Choice: ")
        if choice is None or choice == "0":
            return
        if choice == "1":
            value = ask_int("Accounts per run", settings.count, minimum=0)
            if value is not None:
                settings.count = value
        elif choice == "2":
            value = ask_float("Delay between attempts (seconds)",
                              settings.delay, minimum=0.0)
            if value is not None:
                settings.delay = value
        elif choice == "3":
            value = ask_yes_no("Browser route", settings.browser)
            if value is not None:
                settings.browser = value
        elif choice == "4":
            value = ask_yes_no("Show Chrome window (headed)", settings.headed)
            if value is not None:
                settings.headed = value
        elif choice == "5":
            value = ask_phone("Own phone number", settings.phone)
            if value is not None:
                settings.phone = value
        elif choice == "6":
            value = ask_choice("Device profile", DEVICES, settings.device)
            if value is not None:
                settings.device = value
        elif choice == "7":
            value = ask_choice("Entry point", ENTRY_POINTS,
                               settings.entry_point)
            if value is not None:
                settings.entry_point = value
        elif choice == "8":
            value = ask_text("Chrome profile directory", settings.profile_dir)
            if value is not None:
                settings.profile_dir = value
        elif choice == "9":
            value = ask_yes_no("Warm-up pass", settings.warm)
            if value is not None:
                settings.warm = value
        else:
            print("Unknown choice: %r — please pick 0-9." % choice)


# ------------------------------------------------------------------
# Main menu.
# ------------------------------------------------------------------

def print_banner() -> None:
    print("=" * 50)
    print("  %s" % VERSION)
    print("  Create Gmail accounts in a loop.")
    print("  Stops cleanly at phone verification / blocks.")
    print("  Nothing is faked, nothing is paid for.")
    print("=" * 50)


def print_menu(settings: Settings) -> None:
    print()
    print("  1. Create accounts")
    print("  2. Check setup")
    print("  3. View my accounts")
    print("  4. Export accounts to CSV")
    print("  5. Settings")
    print("  0. Exit")
    print("  (run: %d account(s), %s, %s, %s)"
          % (settings.count,
             "browser" if settings.browser else "plain HTTP",
             settings.device, settings.entry_point))
    print()


def main() -> int:
    settings = Settings()
    print_banner()
    try:
        while True:
            print_menu(settings)
            choice = ask("Choice: ")
            if choice is None or choice == "0":
                print("Bye.")
                return 0
            if choice == "1":
                create_accounts(settings)
            elif choice == "2":
                print()
                run_engine([sys.executable, "-u", ENGINE, "--check"])
            elif choice == "3":
                view_accounts()
            elif choice == "4":
                export_accounts()
            elif choice == "5":
                show_settings(settings)
            else:
                print("Unknown choice: %r — please pick 0-5." % choice)
    except KeyboardInterrupt:
        print()
        print("Bye.")
        return 0
    except EOFError:
        print()
        print("Bye.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
