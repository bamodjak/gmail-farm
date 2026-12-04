#!/usr/bin/env python3
"""gmail-farm GUI — a small Tkinter front end for gmail_farm.py.

Launch it with run-gui.bat (Windows, double-click) or run-gui.sh
(Linux/macOS). Standard library only: no new dependencies.

The GUI never creates accounts itself. It starts gmail_farm.py as a
subprocess — the same command you would type in a terminal — and
streams the engine's output into the log view. All account creation,
verification and storage still happen in the engine.

What it shows:
  * Run / Stop — start the engine with a chosen account count and
    mode (Browser/Chrome or HTTP), stop a running attempt.
  * Accounts — the accounts recorded in accounts.jsonl, with their
    stage. Passwords are never shown.
  * Check setup — runs `gmail_farm.py --check` and shows the result.
  * Status line — idle / running / done / error.
"""

# Re-launch under the repo's .venv Python when one exists and we are not
# already running under it, so `python gmail_farm_gui.py` works from any
# Python. The GUI itself is stdlib-only, but the engine it launches
# needs the venv's packages (curl_cffi, selenium); without this, a
# system Python would open the GUI fine and the engine would then fail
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

import json
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import scrolledtext, ttk

ROOT = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(ROOT, "gmail_farm.py")
ACCOUNTS_FILE = os.path.join(ROOT, "accounts.jsonl")
MAX_ACCOUNT_ROWS = 200  # show only the newest rows, keeps the list fast


class GmailFarmGui:
    """The main window. All engine work runs in a background thread."""

    def __init__(self, root):
        self.root = root
        root.title("gmail-farm")
        root.geometry("920x680")
        root.minsize(700, 480)

        self.proc = None          # the running engine subprocess, if any
        self.running = False
        self.stopping = False
        self.kind = "run"         # "run" or "check" for the active job
        self.msg_queue = queue.Queue()

        self._build_widgets()
        self.refresh_accounts()
        self.root.after(100, self._poll_queue)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- layout -------------------------------------------------------

    def _build_widgets(self):
        # Controls row: count, mode, Run / Stop / Check setup.
        controls = ttk.Frame(self.root, padding=(10, 10, 10, 4))
        controls.pack(fill="x")

        ttk.Label(controls, text="Accounts:").grid(row=0, column=0, sticky="w")
        self.count_var = tk.StringVar(value="1")
        count = ttk.Spinbox(controls, from_=1, to=20, width=4,
                            textvariable=self.count_var)
        count.grid(row=0, column=1, padx=(4, 12))

        ttk.Label(controls, text="Mode:").grid(row=0, column=2, sticky="w")
        self.mode_var = tk.StringVar(value="browser")
        ttk.Radiobutton(controls, text="Browser (Chrome)",
                        variable=self.mode_var, value="browser").grid(
                            row=0, column=3, padx=(4, 8))
        ttk.Radiobutton(controls, text="HTTP",
                        variable=self.mode_var, value="http").grid(
                            row=0, column=4, padx=(0, 12))

        self.run_button = ttk.Button(controls, text="Run",
                                     command=self._on_run)
        self.run_button.grid(row=0, column=5, padx=(0, 6))
        self.stop_button = ttk.Button(controls, text="Stop",
                                      command=self._on_stop,
                                      state="disabled")
        self.stop_button.grid(row=0, column=6, padx=(0, 6))
        self.check_button = ttk.Button(controls, text="Check setup",
                                       command=self._on_check)
        self.check_button.grid(row=0, column=7)

        # Accounts list.
        accounts_frame = ttk.LabelFrame(self.root, text="Accounts",
                                        padding=(10, 6, 10, 8))
        accounts_frame.pack(fill="both", padx=10, pady=(4, 4))
        header = ttk.Frame(accounts_frame)
        header.pack(fill="x")
        self.accounts_label = ttk.Label(header, text="Accounts (0)")
        self.accounts_label.pack(side="left")
        ttk.Button(header, text="Refresh",
                   command=self.refresh_accounts).pack(side="right")

        columns = ("email", "stage", "time")
        self.tree = ttk.Treeview(accounts_frame, columns=columns,
                                 show="headings", height=8,
                                 selectmode="browse")
        self.tree.heading("email", text="Email")
        self.tree.heading("stage", text="Stage")
        self.tree.heading("time", text="Time")
        self.tree.column("email", width=340)
        self.tree.column("stage", width=180)
        self.tree.column("time", width=180)
        tree_scroll = ttk.Scrollbar(accounts_frame, orient="vertical",
                                    command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

        # Log view.
        log_frame = ttk.LabelFrame(self.root, text="Log",
                                   padding=(10, 6, 10, 8))
        log_frame.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        self.log_view = scrolledtext.ScrolledText(
            log_frame, wrap="word", state="disabled",
            font=("TkFixedFont", 10))
        self.log_view.pack(fill="both", expand=True)

        # Status line.
        self.status_var = tk.StringVar(value="Idle")
        status = ttk.Label(self.root, textvariable=self.status_var,
                           relief="sunken", anchor="w", padding=(8, 2))
        status.pack(fill="x", padx=10, pady=(0, 10))

    # -- actions ------------------------------------------------------

    def _on_run(self):
        if self.running:
            return
        try:
            count = int(self.count_var.get())
        except ValueError:
            count = 1
        count = max(1, min(20, count))
        self.count_var.set(str(count))
        args = [sys.executable, "-u", ENGINE, "--count", str(count)]
        if self.mode_var.get() == "browser":
            args.append("--browser")
        self._start(args, "run")

    def _on_check(self):
        if self.running:
            return
        self._start([sys.executable, "-u", ENGINE, "--check"], "check")

    def _on_stop(self):
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        self.stopping = True
        self.set_status("Stopping...")
        self.stop_button.config(state="disabled")
        try:
            proc.terminate()
        except Exception:
            pass
        # Force-kill if it does not exit on its own. The proc object is
        # captured here so a later run is never killed by mistake.
        threading.Timer(5.0, self._force_kill, args=(proc,)).start()

    def _force_kill(self, proc):
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

    def _start(self, args, kind):
        self.running = True
        self.stopping = False
        self.kind = kind
        self.run_button.config(state="disabled")
        self.check_button.config(state="disabled")
        self.stop_button.config(state="normal")
        self.set_status("Running..." if kind == "run"
                        else "Checking setup...")
        self._append_log("$ " + " ".join(args) + "\n")
        worker = threading.Thread(target=self._worker, args=(args,),
                                  daemon=True)
        worker.start()

    # -- background worker --------------------------------------------

    def _worker(self, args):
        try:
            self.proc = subprocess.Popen(
                args, cwd=ROOT, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1)
        except Exception as exc:  # noqa: BLE001 - show it, don't crash
            self.msg_queue.put(("log", f"Could not start the engine: {exc}\n"))
            self.msg_queue.put(("done", 1))
            return
        try:
            for line in self.proc.stdout:
                self.msg_queue.put(("log", line))
        except Exception:
            pass
        self.msg_queue.put(("done", self.proc.wait()))

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.msg_queue.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "done":
                    self._on_finished(payload)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _on_finished(self, rc):
        self.proc = None
        self.running = False
        self.run_button.config(state="normal")
        self.check_button.config(state="normal")
        self.stop_button.config(state="disabled")
        if self.stopping:
            self.set_status("Stopped")
        elif self.kind == "check":
            self.set_status("Setup OK — ready for --browser" if rc == 0
                            else "Setup check failed — see the log")
        elif rc == 0:
            self.set_status("Done")
        else:
            self.set_status(f"Error (exit {rc}) — see the log")
        self.refresh_accounts()

    # -- views ----------------------------------------------------------

    def refresh_accounts(self):
        """Re-read accounts.jsonl and show the newest rows first."""
        for row in self.tree.get_children():
            self.tree.delete(row)
        records = []
        try:
            with open(ACCOUNTS_FILE, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue  # tolerate a bad line, like the engine does
        except FileNotFoundError:
            pass
        records = records[-MAX_ACCOUNT_ROWS:]
        for rec in reversed(records):
            email = rec.get("email") or rec.get("username", "")
            stage = rec.get("stage", "")
            ts = rec.get("ts", "").replace("T", " ").split("+")[0]
            self.tree.insert("", "end", values=(email, stage, ts))
        self.accounts_label.config(text=f"Accounts ({len(records)})")

    def _append_log(self, text):
        self.log_view.config(state="normal")
        self.log_view.insert("end", text)
        self.log_view.see("end")
        self.log_view.config(state="disabled")

    def set_status(self, text):
        self.status_var.set(text)

    def _on_close(self):
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        self.root.destroy()


def main():
    root = tk.Tk()
    GmailFarmGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
