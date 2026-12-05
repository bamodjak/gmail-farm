# Probes

Standalone experiments that proved (or killed) a hypothesis. These are not part
of the main `gmail_farm` engine; they are kept here so a result is never lost.

## probe_gmail_firefox_proxy.py — run 42 (Dec 5, 2026)

**Finding: a mobile carrier IP kills the phone wall.**

The Gmail Farmer PRO insight: that bot's workers create Gmail accounts on real
phones with real carrier IPs in relaxed countries. The VM's US datacenter IP is
the worst case; all 41 gmail-farm runs before this one used it.

- Proxy: `102.244.78.61:8086` → exit `102.244.78.57`, Cameroon (Garoua),
  Orange Cameroun SA, `mobile:true`, `hosting:false`.
- Browser: Firefox 153 ESR + geckodriver (own instance on :4447). **Chrome is
  broken through these mobile proxies** (`ERR_CONNECTION_RESET` on every page
  load while curl works) — Firefox only.
- Result: the signup flow went name → birthday → username → password → commit
  with **zero phone steps** — no QR, no consent, no SMS (0/17 phone markers).
  Google then hard-refused at commit: `/signup/error/1`
  ("Sorry, we could not create your Google Account", account never created).
- Meaning: the carrier IP changed the risk branch (datacenter IP → phone wall;
  carrier IP → no phone wall, commit fails on trust instead). Next levers: a
  warmed Firefox profile through the same proxy, a different fresh carrier exit
  IP, fixing `navigator.webdriver=True` in Firefox. Do not hammer error/1 and
  do not reuse the `noah.clark771hnr` identity from run 42.

Run it with the pool's currently-live proxy (proxies die in minutes — re-test
with `curl -x http://PROXY https://ifconfig.me/ip` first) and a fresh
geckodriver port. Full report:
`helper-report-2026-12-05-run42-firefox-proxy.md` (in the VM clone).
