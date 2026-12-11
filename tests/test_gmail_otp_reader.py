"""Tests for gmail_otp_reader.py (offline only).

No network, no Google/Muse contact, no real Chrome. A FakeDriver
implements the surface the reader touches; browser.py seams
(load_url, probe_signed_in, attempt_sign_in) are monkeypatched so no
real page load ever runs. A controllable clock drives the poll loop.

Run: .venv/bin/python -m pytest tests/test_gmail_otp_reader.py -q
"""

import json
import re
import time

import pytest

import gmail_otp_reader as reader

FIXED_NOW = 1796655600.0  # 2026-12-07 15:00:00 local (fixed clock)


def _empty_inbox_driver(n=6):
    """FakeDriver whose DOM inbox never yields rows (selector drift /
    JS-render failure): every poll page is an empty, marker-bearing
    inbox. The HTTP fallback is the only path that can find a code.
    """
    pages = [inbox_html([], markers=True)] * n
    return driver_for(pages)


def _basic_html_fetch(listing_threads, thread_pages, calls):
    """Fake _http_get: records (url, cookie_header), serves canned
    basic-HTML pages. `thread_pages`: {thread_id: html}."""
    def fake_fetch(url, cookie_header):
        calls.append((url, cookie_header))
        if "?v=c&th=" in url:
            tid = url.split("th=")[-1].split("&")[0]
            return thread_pages.get(tid, "<html><body></body></html>")
        links = "".join(
            f'<a href="/mail/u/0/h/?v=c&th={t}">thread {t}</a>'
            for t in listing_threads)
        return f"<html><body>{links}</body></html>"
    return fake_fetch


def test_http_fallback_finds_code_when_dom_rows_empty(
        monkeypatch, tmp_path, clock, no_browser, capsys):
    """Run 295: DOM poll sees zero rows for its whole budget; the HTTP
    basic-HTML fallback finds the labelled Muse code. Pins the
    DOM -> HTTP routing in main()."""
    calls = []
    thread_pages = {
        "18abc123def456": ("<html><body>Hi, your Muse confirmation "
                           "code is here. Confirmation code 482910."
                           "</body></html>"),
    }
    monkeypatch.setattr(
        reader, "_http_get",
        _basic_html_fetch(["18abc123def456"], thread_pages, calls))
    driver = _empty_inbox_driver()
    rc = run_reader(monkeypatch, tmp_path, driver,
                    argv_extra=["--timeout", "150"])
    assert rc == reader.EXIT_CODE
    assert capsys.readouterr().out.strip() == "482910"
    assert calls, "HTTP fallback never fetched"
    assert calls[0][0] == reader.BASIC_HTML_URL
    assert "SID=fake-session" in (calls[0][1] or "")


def test_http_fallback_skips_google_g_code(
        monkeypatch, tmp_path, clock, no_browser, capsys):
    """Run 295: the only thread mail carries a Google G-###### code --
    the labelled-only guard must not return it as the Muse code."""
    calls = []
    thread_pages = {
        "18abc123def456": ("<html><body>Your Google verification code "
                           "is G-123456. Do not share it.</body></html>"),
    }
    monkeypatch.setattr(
        reader, "_http_get",
        _basic_html_fetch(["18abc123def456"], thread_pages, calls))
    driver = _empty_inbox_driver()
    rc = run_reader(monkeypatch, tmp_path, driver,
                    argv_extra=["--timeout", "150"])
    assert rc == reader.EXIT_TIMEOUT
    assert capsys.readouterr().out.strip() == ""


def test_http_fallback_disabled_by_flag(
        monkeypatch, tmp_path, clock, no_browser, capsys):
    """Run 295: --no-http-fallback keeps the reader DOM-only; the HTTP
    fetch seam is never called and the run times out."""
    calls = []
    monkeypatch.setattr(
        reader, "_http_get",
        _basic_html_fetch(["18abc123def456"], {}, calls))
    driver = _empty_inbox_driver()
    rc = run_reader(monkeypatch, tmp_path, driver,
                    argv_extra=["--timeout", "150", "--no-http-fallback"])
    assert rc == reader.EXIT_TIMEOUT
    assert calls == []


def test_http_fallback_not_used_when_dom_succeeds(
        monkeypatch, tmp_path, clock, no_browser, capsys):
    """Run 295: DOM poll finds the code -- the fallback must not run
    (no wasted HTTP fetch, no second code path)."""
    calls = []
    monkeypatch.setattr(
        reader, "_http_get",
        _basic_html_fetch(["18abc123def456"], {}, calls))
    muse_row = row_html("t1", "Muse", "Your Muse code",
                        "Confirmation code 135792", "Dec 8")
    muse_body = ("<html><body>Confirmation code 135792</body></html>")
    poll0 = inbox_html([])
    poll1 = inbox_html([muse_row])
    driver = driver_for([poll0, poll1], body_by_thread={"t1": muse_body})
    rc = run_reader(monkeypatch, tmp_path, driver,
                    argv_extra=["--timeout", "150"])
    assert rc == reader.EXIT_CODE
    assert capsys.readouterr().out.strip() == "135792"
    assert calls == []


# ---------------------------------------------------------------------------
# Fixtures: canned Gmail-like HTML (candidate row structure, run-171 §2.4)
# ---------------------------------------------------------------------------
def row_html(thread_id, sender, subject, snippet, date_str,
             body_code=None):
    return (
        f'<tr class="zA zE" data-legacy-thread-id="{thread_id}">'
        f'<td><span class="yW">{sender}</span></td>'
        f'<td><span class="zT">{subject}</span>'
        f'<span>{snippet}</span></td>'
        f'<td><span>{date_str}</span></td>'
        f'<td><a href="#inbox/{thread_id}">open</a></td></tr>')


def inbox_html(rows, markers=True):
    markers_html = ("<div>Compose</div><div>Inbox</div>"
                    if markers else "")
    return (f"<html><head><title>Inbox</title></head><body>"
            f"{markers_html}<div role=\"main\"><table>"
            + "".join(rows) +
            "</table></div></body></html>")


MYACCOUNT_HTML = (
    "<html><head><title>Google Account</title></head><body>"
    "Google Account Personal info</body></html>")

CHALLENGE_HTML = (
    "<html><head><title>Sign in</title></head><body>"
    "Verify it's you before you continue</body></html>")

MUSE_BODY = ("<html><body>Hi, your Muse confirmation code is here. "
             "Confirmation code 654321. It expires soon.</body></html>")
GOOGLE_BODY = ("<html><body>Hi, Your verification code is G-123456. "
               "Enter it to verify your email address.</body></html>")
MUSE_BODY_222222 = ("<html><body>Confirmation code 222222</body></html>")
MUSE_BODY_111111 = ("<html><body>Confirmation code 111111</body></html>")


class FakeElement:
    def __init__(self, text):
        self.text = text


class FakeDriver:
    """Minimal driver surface. get() serves the next scripted page for
    the requested URL kind; message bodies come from body_by_thread."""

    def __init__(self, script=None, body_by_thread=None,
                 mail_url="https://mail.google.com/mail/u/0/#inbox"):
        self.script = list(script or [])
        self.body_by_thread = body_by_thread or {}
        self.mail_url = mail_url
        self.current_url = ""
        self.title = ""
        self.page_source = ""
        self.quit_called = False
        self.saved_screenshots = []

    def get_cookies(self):
        return [{"name": "SID", "value": "fake-session",
                 "domain": ".google.com"}]

    def get(self, url):
        if "#inbox/" in url:
            tid = url.split("#inbox/")[-1].split("/")[0].split("?")[0]
            self.page_source = self.body_by_thread.get(tid, "")
            self.current_url = url
            self.title = "Message"
            return
        if "myaccount.google.com" in url:
            self.current_url = url
            self.title = "Google Account"
            self.page_source = self.script.pop(0) if self.script else ""
            return
        if "mail.google.com" in url:
            self.current_url = self.mail_url
            self.title = "Inbox"
            self.page_source = self.script.pop(0) if self.script else ""
            return
        self.current_url = url
        self.page_source = self.script.pop(0) if self.script else ""

    def find_element(self, by, value):
        text = re.sub(r"<[^>]+>", " ", self.page_source or "")
        return FakeElement(" ".join(text.split()))

    def find_elements(self, by, value):
        return []

    def save_screenshot(self, path):
        self.saved_screenshots.append(path)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("fake-png")
        return True

    def quit(self):
        self.quit_called = True

    def execute_cdp_cmd(self, *args, **kwargs):
        return {}


class Clock:
    """Controllable time: time.time() is frozen; time.sleep() advances."""

    def __init__(self, start=FIXED_NOW):
        self.now = start

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    clk = Clock()
    monkeypatch.setattr(time, "time", clk.time)
    monkeypatch.setattr(time, "sleep", clk.sleep)
    return clk


@pytest.fixture
def no_browser(monkeypatch):
    """Patch the browser.py seams so no real driver/page code runs."""
    monkeypatch.setattr(reader, "load_url",
                        lambda driver, url: driver.get(url) or True)
    monkeypatch.setattr(reader, "probe_signed_in",
                        lambda driver: (True, "fake signed-in"))
    monkeypatch.setattr(reader, "attempt_sign_in",
                        lambda d, e, p: ("signed_in", "fake"))


def driver_for(polls, **kw):
    """FakeDriver for a poll sequence. load_inbox consumes one GET
    before poll 0, so the first poll page is served twice (once for
    the load, once for poll 0)."""
    return FakeDriver(script=[polls[0]] + list(polls), **kw)


def run_reader(monkeypatch, tmp_path, driver, argv_extra=None,
               clock=None):
    """Run main() with a fake driver; capture stdout/stderr via capfd
    in the calling test. Returns the exit code."""
    monkeypatch.setattr(reader, "shutdown_driver",
                        lambda d: d.quit())
    argv = ["--profile-dir", str(tmp_path / "profile"),
            "--since", str(int(FIXED_NOW - 3600)),
            "--timeout", "590",
            "--out-dir", str(tmp_path / "runs")]
    argv += argv_extra or []
    (tmp_path / "profile").mkdir()
    return reader.main(argv, driver_factory=lambda args: driver)


# ---------------------------------------------------------------------------
# 1. CLI contract (exact argv farm22 builds)
# ---------------------------------------------------------------------------
def test_parse_args_farm22_argv():
    args = reader.parse_args([
        "--profile-dir", "/x/profiles/vm-warm1",
        "--since", "1796096400", "--timeout", "590"])
    assert args.profile_dir == "/x/profiles/vm-warm1"
    assert args.since == 1796096400
    assert args.timeout == 590
    assert args.chrome_bin is None
    assert args.handoff is None
    assert args.probe is False


def test_parse_args_farm22_argv_with_chrome_bin_and_handoff():
    args = reader.parse_args([
        "--profile-dir", "/x/profiles/vm-warm1",
        "--since", "1796096400", "--timeout", "590",
        "--chrome-bin", "/x/chrome", "--handoff", "/x/h.json"])
    assert args.chrome_bin == "/x/chrome"
    assert args.handoff == "/x/h.json"


def test_parse_args_defaults():
    args = reader.parse_args(["--profile-dir", "/x", "--since", "1"])
    assert args.timeout == 590
    assert args.out_dir == "runs"
    assert args.headed is False


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as exc:
        reader.parse_args(["--help"])
    assert exc.value.code == 0


# ---------------------------------------------------------------------------
# 2. Extraction fixtures (farm22 _extract_code, copied verbatim)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("blob, expected", [
    ("Confirmation code 123456", "123456"),
    ("Confirmation code=20=31=32=33=34=35=36", "123456"),  # QP hex
    ("Confirmation code 123=\n456", "123456"),  # QP soft line break
    ("Your code is 123456, ignore 654321", "123456"),  # bare fallback
    ("Confirmation code 111111 and also 222222", "111111"),  # labelled wins
    ("no code here", None),
    ("", None),
    (None, None),
    (["Confirmation code ", "789012"], "789012"),  # list-valued HTML
    ("G-123456", "123456"),  # bare fallback also matches G- codes
])
def test_extract_code_fixtures(blob, expected):
    assert reader._extract_code(blob) == expected


def test_extract_code_exclude_set():
    assert reader._extract_code("Confirmation code 111111",
                                exclude={"111111"}) is None


# ---------------------------------------------------------------------------
# 2b. Fallback extraction (run-174 finding 2): labelled-only, G- stripped
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("blob, expected", [
    ("Confirmation code 654321", "654321"),
    ("Confirmation code: 654321", "654321"),
    ("Your verification code is G-123456.", None),
    ("Confirmation code G-123456", None),
    ("Your code is 123456, ignore 654321", None),  # bare digits: no label
    ("no code here", None),
    ("", None),
    (None, None),
])
def test_extract_fallback_code_fixtures(blob, expected):
    assert reader._extract_fallback_code(blob) == expected


def test_fallback_ignores_google_code(monkeypatch, tmp_path, capsys,
                                      clock, no_browser):
    """Poll-0 empty, poll-1 body holds only a Google G-123456: the
    whole-body fallback must NOT return it (exit 1, not 123456)."""
    poll0 = inbox_html([])
    driver = driver_for([poll0, GOOGLE_BODY])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--timeout", "25"])
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.splitlines()[0].startswith("timeout: no Muse mail")


def test_fallback_returns_labelled_muse_code(monkeypatch, tmp_path,
                                             capsys, clock, no_browser):
    """Same shape, but the body holds a labelled Muse code: the
    fallback DOES return it (the fallback still works for real mail)."""
    poll0 = inbox_html([])
    driver = driver_for([poll0, MUSE_BODY])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--timeout", "25"])
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "654321\n"


# ---------------------------------------------------------------------------
# 3. Thread-list parsing (candidate selectors)
# ---------------------------------------------------------------------------
def test_parse_thread_list_candidate_rows():
    html = inbox_html([
        row_html("aaa111", "Muse", "Your confirmation code",
                 "code is 654321", "2:30 PM"),
        row_html("bbb222", "Google", "Verify your email address",
                 "G-123456", "1:00 PM"),
    ])
    threads = reader.parse_thread_list(html)
    assert len(threads) == 2
    assert threads[0].sender == "Muse"
    assert threads[0].subject == "Your confirmation code"
    assert threads[0].date_str == "2:30 PM"
    assert threads[0].href == "#inbox/aaa111"
    assert threads[0].key == "aaa111"
    assert threads[0].matched_via == "tr.zA"
    assert threads[1].sender == "Google"


def test_parse_thread_list_empty_when_no_candidate_rows():
    assert reader.parse_thread_list("<html><body>no rows</body></html>") == []
    assert reader.parse_thread_list("") == []


def test_parse_thread_list_row_with_void_elements():
    """H1 (run 523): a row containing void elements (<input>, <img>,
    <br>) must still terminate. Void elements have no end tag, so
    counting them in _row_depth left the row unappended and the poll
    saw [] on every poll."""
    html = (
        '<tr class="zA zE" data-legacy-thread-id="v1">'
        '<td><span class="yW">Muse</span><input type="checkbox"></td>'
        '<td><span class="zT">Your confirmation code</span>'
        '<img src="x.png"><br></td>'
        '<td><span>2:30 PM</span></td>'
        '<td><a href="#inbox/v1">open</a></td></tr>')
    threads = reader.parse_thread_list(inbox_html([html]))
    assert len(threads) == 1
    assert threads[0].sender == "Muse"
    assert threads[0].subject == "Your confirmation code"
    assert threads[0].date_str == "2:30 PM"
    assert threads[0].key == "v1"


def test_parse_thread_list_row_with_self_closing_void():
    """H1 (run 523): self-closing void elements (<br/>, <input/>)
    must not corrupt _row_depth either (the default
    handle_startendtag calls start+end)."""
    html = (
        '<tr class="zA zE" data-legacy-thread-id="v2">'
        '<td><span class="yW">Muse</span><input type="checkbox"/></td>'
        '<td><span class="zT">Your confirmation code</span><br/></td>'
        '<td><span>2:30 PM</span></td>'
        '<td><a href="#inbox/v2">open</a></td></tr>')
    threads = reader.parse_thread_list(inbox_html([html]))
    assert len(threads) == 1
    assert threads[0].sender == "Muse"
    assert threads[0].key == "v2"


def test_parse_gmail_date():
    # M2: time-only dates fail open (return None) -- Gmail renders
    # list times in the account/profile timezone, not VM-local time.
    assert reader.parse_gmail_date("2:30 PM", now=FIXED_NOW) is None
    assert reader.parse_gmail_date("10:15 AM", now=FIXED_NOW) is None
    assert reader.parse_gmail_date("Dec 7", now=FIXED_NOW) == (
        time.mktime((2026, 12, 7, 0, 0, 0, 0, 0, -1)))
    assert reader.parse_gmail_date("yesterday", now=FIXED_NOW) is None
    assert reader.parse_gmail_date("", now=FIXED_NOW) is None


# ---------------------------------------------------------------------------
# 4. Stdout purity + success path
# ---------------------------------------------------------------------------
def test_success_stdout_is_bare_code_only(monkeypatch, tmp_path, capsys,
                                          clock, no_browser):
    muse_row = row_html("m1", "Muse", "Your confirmation code",
                        "code inside", "2:30 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([muse_row])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"m1": MUSE_BODY})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, err = capsys.readouterr()
    assert out == "654321\n"
    # stderr carries no poll chatter: first (only) stderr line is empty
    # on success -- the diagnosis channel is unused.
    assert err == ""
    assert driver.quit_called


def test_poll0_snapshot_exclusion(monkeypatch, tmp_path, capsys,
                                  clock, no_browser):
    """A code-bearing thread visible at poll 0 is never returned; the
    code arriving at poll 1 is."""
    old_row = row_html("old1", "Muse", "Your confirmation code",
                       "code inside", "1:00 PM")
    new_row = row_html("new1", "Muse", "Your confirmation code",
                       "code inside", "2:30 PM")
    poll0 = inbox_html([old_row])
    poll1 = inbox_html([new_row, old_row])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"old1": MUSE_BODY_111111,
                                        "new1": MUSE_BODY_222222})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "222222\n"


def test_open_thread_body_polls_until_content(monkeypatch, clock):
    """M1: a slow message pane reads empty first; the body is polled
    until content appears instead of returning empty after a fixed
    2 s sleep (a false 'no code in thread' was permanent: the
    thread is already in `seen`)."""
    texts = iter(["", "  ", "Confirmation code 654321"])

    class SlowDriver:
        def get(self, url):
            pass

        def find_element(self, by, value):
            return FakeElement(next(texts))

    monkeypatch.setattr(reader, "load_url", lambda d, u: None)
    thread = reader.Thread(key="m1", sender="Muse",
                           subject="Your confirmation code",
                           snippet="", date_str="2:30 PM",
                           href="#inbox/m1", matched_via="test")
    body = reader.open_thread_body(SlowDriver(), thread)
    assert "654321" in body


def test_poll_fallback_runs_with_bare_digits_in_snapshot(
        monkeypatch, tmp_path, capsys, clock, no_browser):
    """L2: the poll-0 snapshot check uses the labelled-only
    extraction -- a bare 6-digit number in the poll-0 list body must
    NOT disable the whole-body fallback for the entire run."""
    monkeypatch.setattr(
        reader, "open_thread_body",
        lambda *a, **k: (_ for _ in ()).throw(
            reader.SelectorsNotPinnedError("selectors unpinned")))
    row = row_html("u1", "Muse", "Your confirmation code",
                   "code inside", "2:30 PM")
    poll0 = inbox_html([]).replace(
        "</body>", "<div>order 123456 shipped</div></body>")
    poll1 = inbox_html([row]).replace(
        "</body>", "<div>Confirmation code 333333</div></body>")
    driver = driver_for([poll0, poll1])
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "333333\n"


def test_poll_fallback_when_no_thread_opens(monkeypatch, tmp_path,
                                            capsys, clock, no_browser):
    """H2 (run 523): rows parse but every open raises
    SelectorsNotPinnedError -- the whole-body fallback must still
    run. It was gated on `not threads`, so the poll burned the full
    timeout even with the code visible in the inbox body."""
    monkeypatch.setattr(
        reader, "open_thread_body",
        lambda *a, **k: (_ for _ in ()).throw(
            reader.SelectorsNotPinnedError("selectors unpinned")))
    row = row_html("u1", "Muse", "Your confirmation code",
                   "code inside", "2:30 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([row]).replace(
        "</body>", "<div>Confirmation code 333333</div></body>")
    driver = driver_for([poll0, poll1])
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "333333\n"


def test_newest_first(monkeypatch, tmp_path, capsys, clock, no_browser):
    """Two new code threads: the newer (listed first) wins."""
    newer = row_html("n1", "Muse", "Your confirmation code",
                     "code inside", "2:30 PM")
    older = row_html("n2", "Muse", "Your confirmation code",
                     "code inside", "2:00 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([newer, older])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"n1": MUSE_BODY_222222,
                                        "n2": MUSE_BODY_111111})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "222222\n"


def test_google_exclusion(monkeypatch, tmp_path, capsys, clock,
                          no_browser):
    """A newer Google G-code thread is skipped; the Muse code wins."""
    google_row = row_html("g1", "no-reply@accounts.google.com",
                          "Verify your email address", "G-123456",
                          "2:45 PM")
    muse_row = row_html("m1", "Muse", "Your confirmation code",
                        "code inside", "2:30 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([google_row, muse_row])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"g1": GOOGLE_BODY,
                                        "m1": MUSE_BODY})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "654321\n"


def test_google_display_name_exclusion(monkeypatch, tmp_path, capsys,
                                        clock, no_browser):
    """Run-174 finding 3: a Google thread whose row shows the display
    name 'Google' (not the raw address) is still skipped; the Muse
    code wins."""
    google_row = row_html("g1", "Google",
                          "Security alert", "G-123456",
                          "2:45 PM")
    muse_row = row_html("m1", "Muse", "Your confirmation code",
                        "code inside", "2:30 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([google_row, muse_row])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"g1": GOOGLE_BODY,
                                        "m1": MUSE_BODY})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "654321\n"


def test_is_google_display_name():
    # Subject deliberately has no "verify your email" phrase: the
    # sender arm alone must catch the "Google" display name.
    assert reader.Thread(
        key="g", sender="Google",
        subject="Security alert").is_google()
    assert reader.Thread(
        key="g", sender="no-reply@accounts.google.com",
        subject="Verify your email address").is_google()
    assert not reader.Thread(
        key="m", sender="Muse",
        subject="Your confirmation code").is_google()


def test_google_only_inbox_times_out(monkeypatch, tmp_path, capsys,
                                     clock, no_browser):
    google_row = row_html("g1", "no-reply@accounts.google.com",
                          "Verify your email address", "G-123456",
                          "2:45 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([google_row])
    driver = driver_for([poll0, poll1, poll1],
                        body_by_thread={"g1": GOOGLE_BODY})
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--timeout", "5"])
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.splitlines()[0].startswith("timeout: no Muse mail")


def test_since_filter(monkeypatch, tmp_path, capsys, clock, no_browser):
    """A new thread dated before since-120s is skipped; the fresh
    one is returned. since = FIXED_NOW-3600 = 14:00; grace to 13:58.
    1:00 PM is stale, 2:30 PM is fresh."""
    stale = row_html("s1", "Muse", "Your confirmation code",
                     "code inside", "1:00 PM")
    fresh = row_html("s2", "Muse", "Your confirmation code",
                     "code inside", "2:30 PM")
    poll0 = inbox_html([])
    poll1 = inbox_html([fresh, stale])
    driver = driver_for([poll0, poll1],
                        body_by_thread={"s1": MUSE_BODY_111111,
                                        "s2": MUSE_BODY_222222})
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 0
    out, _ = capsys.readouterr()
    assert out == "222222\n"


def test_selectors_unpinned_thread_raises():
    """A thread with no navigable href cannot be opened -- the
    extractor raises instead of guessing a pane selector."""
    driver = FakeDriver()
    thread = reader.Thread(key=("a", "b", "c"), sender="Muse",
                           subject="code", href=None)
    with pytest.raises(reader.SelectorsNotPinnedError):
        reader.open_thread_body(driver, thread)


# ---------------------------------------------------------------------------
# 5. Exit-code table
# ---------------------------------------------------------------------------
def test_timeout_exit_1_first_stderr_line(monkeypatch, tmp_path, capsys,
                                          clock, no_browser):
    driver = FakeDriver(script=[inbox_html([]), inbox_html([])])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--timeout", "5"])
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    lines = err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("timeout: no Muse mail after 5s")
    assert len(lines[0]) <= 120
    assert driver.quit_called


def test_missing_profile_dir_exit_3(monkeypatch, tmp_path, capsys):
    argv = ["--profile-dir", str(tmp_path / "no-such-profile"),
            "--since", "1", "--timeout", "5",
            "--out-dir", str(tmp_path / "runs")]
    assert reader.main(argv, driver_factory=lambda a: FakeDriver()) == 3
    _, err = capsys.readouterr()
    assert err.splitlines()[0].startswith(
        "usage: --profile-dir not a directory")


def test_profile_locked_exit_3(monkeypatch, tmp_path, capsys, no_browser):
    def locked_factory(args):
        raise reader.ReaderError(
            "profile-locked: Chrome already holds /x/profile")
    (tmp_path / "profile").mkdir()
    argv = ["--profile-dir", str(tmp_path / "profile"),
            "--since", "1", "--timeout", "5",
            "--out-dir", str(tmp_path / "runs")]
    assert reader.main(argv, driver_factory=locked_factory) == 3
    _, err = capsys.readouterr()
    assert err.splitlines()[0].startswith("profile-locked:")


def test_gmail_never_loads_exit_4(monkeypatch, tmp_path, capsys,
                                  clock, no_browser):
    """Host gate fails: mail.google.com lands on accounts.google.com."""
    driver = FakeDriver(
        script=[inbox_html([])],
        mail_url="https://accounts.google.com/signin")
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 4
    _, err = capsys.readouterr()
    assert err.splitlines()[0].startswith("gmail-unavailable:")
    assert driver.quit_called


def test_challenge_exit_2_no_credentials(monkeypatch, tmp_path, capsys,
                                         clock):
    """Signed-in probe fails and no --handoff credentials exist:
    exit 2 (STOP), never a human step."""
    monkeypatch.setattr(reader, "load_url",
                        lambda driver, url: driver.get(url) or True)
    monkeypatch.setattr(reader, "probe_signed_in",
                        lambda driver: (False, "fake unsigned"))
    driver = FakeDriver(script=[CHALLENGE_HTML])
    code = run_reader(monkeypatch, tmp_path, driver)
    assert code == 2
    _, err = capsys.readouterr()
    assert err.splitlines()[0].startswith("challenge:")
    assert driver.quit_called


def test_challenge_exit_2_via_signin_fallback(monkeypatch, tmp_path,
                                              capsys, clock):
    """Dead session + handoff credentials + sign-in challenge -> 2."""
    monkeypatch.setattr(reader, "load_url",
                        lambda driver, url: driver.get(url) or True)
    monkeypatch.setattr(reader, "probe_signed_in",
                        lambda driver: (False, "fake unsigned"))
    monkeypatch.setattr(reader, "attempt_sign_in",
                        lambda d, e, p: ("challenge", "fake challenge"))
    handoff = tmp_path / "h.json"
    handoff.write_text(json.dumps(
        {"email": "new@gmail.com", "password": "x" * 12}))
    driver = FakeDriver(script=[CHALLENGE_HTML])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--handoff", str(handoff)])
    assert code == 2
    _, err = capsys.readouterr()
    assert "challenge: Google sign-in challenge" in err.splitlines()[0]


def test_signin_wrong_password_exit_3(monkeypatch, tmp_path, capsys,
                                      clock):
    monkeypatch.setattr(reader, "load_url",
                        lambda driver, url: driver.get(url) or True)
    monkeypatch.setattr(reader, "probe_signed_in",
                        lambda driver: (False, "fake unsigned"))
    monkeypatch.setattr(reader, "attempt_sign_in",
                        lambda d, e, p: ("wrong_password", "fake"))
    handoff = tmp_path / "h.json"
    handoff.write_text(json.dumps(
        {"email": "new@gmail.com", "password": "x" * 12}))
    driver = FakeDriver(script=[CHALLENGE_HTML])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--handoff", str(handoff)])
    assert code == 3
    _, err = capsys.readouterr()
    assert err.splitlines()[0].startswith("signin-wrong-password:")


# ---------------------------------------------------------------------------
# 6. Probe mode
# ---------------------------------------------------------------------------
def test_probe_dumps_threads_exits_1_no_code_on_stdout(
        monkeypatch, tmp_path, capsys, clock, no_browser):
    rows = [row_html(f"t{i}", f"Sender{i}", f"Subject {i}",
                     f"snippet {i}", "2:30 PM") for i in range(3)]
    driver = FakeDriver(script=[inbox_html(rows)])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--probe", "--timeout", "60"])
    assert code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "probe thread 0: Sender0 | Subject 0" in err
    assert "probe thread 2: Sender2 | Subject 2" in err
    assert err.splitlines()[-1].startswith(
        "probe: inbox readable, no code requested")
    assert driver.quit_called
    assert driver.saved_screenshots  # stage artifact saved


def test_probe_saves_page_source_artifact(monkeypatch, tmp_path,
                                          clock, no_browser):
    driver = FakeDriver(script=[inbox_html([])])
    code = run_reader(monkeypatch, tmp_path, driver,
                      argv_extra=["--probe", "--timeout", "60"])
    assert code == 1
    artifacts = list((tmp_path / "runs").glob("otp-reader-inbox-*.html"))
    assert len(artifacts) == 1
    assert "Compose" in artifacts[0].read_text()


# ---------------------------------------------------------------------------
# 7. Consumer compatibility: the exact argv farm22 builds is accepted
# ---------------------------------------------------------------------------
def test_consumer_argv_shape_accepted(monkeypatch, tmp_path, clock,
                                      no_browser):
    """Mirror of staged tests/test_farm22_handoff.py: farm22 invokes
    [reader, --profile-dir, --since, --timeout] (+ --chrome-bin /
    --handoff). The reader must accept that argv and reach the poll
    loop (exit 1 on an empty inbox with a short timeout)."""
    driver = FakeDriver(script=[inbox_html([]), inbox_html([])])
    (tmp_path / "profile").mkdir()
    argv = ["--profile-dir", str(tmp_path / "profile"),
            "--since", str(int(FIXED_NOW)), "--timeout", "5",
            "--chrome-bin", "/x/chrome",
            "--handoff", str(tmp_path / "h.json"),
            "--out-dir", str(tmp_path / "runs")]
    assert reader.main(argv, driver_factory=lambda a: driver) == 1
    assert driver.quit_called


def test_handoff_credentials_loading(tmp_path):
    handoff = tmp_path / "h.json"
    handoff.write_text(json.dumps(
        {"email": "new@gmail.com", "password": "secret12"}))
    assert reader.load_handoff_credentials(str(handoff)) == (
        "new@gmail.com", "secret12")
    assert reader.load_handoff_credentials(None) == (None, None)
    assert reader.load_handoff_credentials(str(tmp_path / "missing")) == (
        None, None)


# ---------------------------------------------------------------------------
# 8. Bounded shutdown (run-174 finding 4)
# ---------------------------------------------------------------------------
def test_shutdown_driver_hanging_close_driver_is_bounded(monkeypatch):
    """A hanging close_driver cannot block past SHUTDOWN_SECONDS;
    driver.quit() is still attempted."""
    import threading
    monkeypatch.setattr(reader, "SHUTDOWN_SECONDS", 0.2)
    hung = threading.Event()

    class StubBrowser:
        def close_driver(self, driver):
            hung.wait()  # never returns

    monkeypatch.setattr(reader, "_browser_module", lambda: StubBrowser())
    driver = FakeDriver()
    start = time.monotonic()
    reader.shutdown_driver(driver)
    assert time.monotonic() - start < 5
    assert driver.quit_called


def test_shutdown_driver_close_error_falls_back_to_quit(monkeypatch):
    monkeypatch.setattr(reader, "SHUTDOWN_SECONDS", 0.2)

    class StubBrowser:
        def close_driver(self, driver):
            raise RuntimeError("boom")

    monkeypatch.setattr(reader, "_browser_module", lambda: StubBrowser())
    driver = FakeDriver()
    reader.shutdown_driver(driver)
    assert driver.quit_called


def test_shutdown_driver_clean_close_skips_quit(monkeypatch):
    class StubBrowser:
        def close_driver(self, driver):
            return True

    monkeypatch.setattr(reader, "_browser_module", lambda: StubBrowser())
    driver = FakeDriver()
    reader.shutdown_driver(driver)
    assert not driver.quit_called


def test_shutdown_driver_none_driver_is_noop():
    reader.shutdown_driver(None)  # must not raise
