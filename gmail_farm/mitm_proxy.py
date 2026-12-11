"""A local MITM forwarding proxy that lets Chrome use a proxy it
otherwise cannot.

Why this exists (run 79, verified live 2026-12-06): headless Chrome
158 gets ERR_CONNECTION_RESET on every request through the Cameroon
mobile proxy (203.0.113.10:8080) while curl and Firefox sail
through. The middlebox rejects Chrome's TLS ClientHello (large,
with PQ-Kyber/ECH/QUIC extensions) — disabling those extensions
does not help (run 77). The fix is to take Chrome's handshake out
of the picture: Chrome talks to this proxy on localhost (plain
HTTP CONNECT, Chrome's TLS terminated here with a self-signed
per-host certificate — Chrome runs with
--ignore-certificate-errors), and this proxy re-originates the
upstream TLS through the mobile proxy with Python's small
classical ClientHello (TLS 1.2 only, 2 ciphers, ALPN http/1.1),
which the middlebox accepts for every Google host.

Only the standard library is used, plus the ``openssl`` CLI for
certificate minting (same dependency as the rest of the tool's
crypto). The proxy binds to 127.0.0.1 only and is started per
browser session, then stopped when the driver closes — nothing
listens after the attempt ends.

API mirrors :class:`gmail_farm.local_proxy.LocalAuthProxy`:
``MitmProxy(upstream_url).start()`` -> self, ``.proxy_url`` is
``http://127.0.0.1:<port>``, ``.stop()`` shuts it down. Attach it
to the driver as ``driver._local_proxy`` so
:func:`gmail_farm.browser.close_driver` stops it.

Bug carried over from the run-79 probe and fixed here: concurrent
CONNECTs for the same host used to race the on-demand certificate
generation (openssl key/CSR/cert files) and produce a
KEY_VALUES_MISMATCH certificate. Certificate minting is serialized
with a lock.
"""

import logging
import os
import socket
import ssl
import subprocess
import tempfile
import threading
from urllib.parse import urlparse

_log = logging.getLogger("gmail_farm.mitm_proxy")


def _relay(a, b):
    try:
        while True:
            data = a.recv(65536)
            if not data:
                break
            b.sendall(data)
    except OSError:
        pass
    finally:
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_WR)
            except OSError:
                pass


class MitmProxy:
    """Local MITM forwarder: Chrome -> 127.0.0.1 -> upstream proxy.

    ``upstream_url`` is the real proxy, e.g.
    ``http://203.0.113.10:8080``. Credentials in the URL are NOT
    supported (the Cameroon proxy takes none); a credentialed
    upstream should use :class:`LocalAuthProxy` instead.
    """

    def __init__(self, upstream_url, cert_dir=None, port=0):
        parsed = urlparse(upstream_url)
        if not parsed.hostname or not parsed.port:
            raise ValueError(
                f"MITM upstream proxy needs host:port, got {upstream_url!r}")
        if parsed.username is not None:
            raise ValueError(
                "MITM upstream proxy must not carry credentials; "
                "use LocalAuthProxy for a credentialed upstream")
        self.upstream_host = parsed.hostname
        self.upstream_port = parsed.port
        self._cert_dir = cert_dir or os.path.join(
            tempfile.gettempdir(), "gmail-farm-mitm-certs")
        os.makedirs(self._cert_dir, exist_ok=True)
        self._port = port
        self._srv = None
        self._thread = None
        self._stopped = threading.Event()
        self._cert_cache = {}
        self._cert_lock = threading.Lock()
        self._ca_key = os.path.join(self._cert_dir, "ca.key")
        self._ca_crt = os.path.join(self._cert_dir, "ca.crt")

    @property
    def proxy_url(self):
        return f"http://127.0.0.1:{self._port}"

    def start(self):
        self._ensure_ca()
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", self._port))
        self._port = self._srv.getsockname()[1]
        self._srv.listen(50)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        _log.info("MITM proxy on %s for upstream %s:%s",
                  self.proxy_url, self.upstream_host, self.upstream_port)
        return self

    def stop(self):
        self._stopped.set()
        if self._srv is not None:
            try:
                # Shutdown first: a thread blocked in accept() on
                # Linux is not reliably woken by close() alone.
                self._srv.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self._srv.close()
            except OSError:
                pass
            self._srv = None

    def _ensure_ca(self):
        # Serialized with the cert lock (same race as _host_cert,
        # Dec 11 2026): two concurrent start() calls used to both
        # see the CA missing and run openssl req -x509 over the
        # same ca.key/ca.crt. One session = one MitmProxy, so this
        # is belt-and-braces, not a live-today race.
        with self._cert_lock:
            self._ensure_ca_locked()

    def _ensure_ca_locked(self):
        if os.path.exists(self._ca_key) and os.path.exists(self._ca_crt):
            return
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048",
             "-keyout", self._ca_key, "-out", self._ca_crt,
             "-days", "365", "-nodes",
             "-subj", "/CN=GmailFarm MITM CA"],
            check=True, capture_output=True)

    def _host_cert(self, host):
        """Return (cert, key) paths for host, minting on demand.

        Serialized (run 79 bug): two concurrent CONNECTs for the
        same host raced the openssl files and produced a
        KEY_VALUES_MISMATCH certificate.
        """
        with self._cert_lock:
            if host in self._cert_cache:
                return self._cert_cache[host]
            safe = host.replace(":", "_")
            base = os.path.join(self._cert_dir, safe)
            crt, key, csr = base + ".crt", base + ".key", base + ".csr"
            if not (os.path.exists(crt) and os.path.exists(key)):
                subprocess.run(
                    ["openssl", "req", "-newkey", "rsa:2048",
                     "-keyout", key, "-out", csr, "-nodes",
                     "-subj", f"/CN={host}"],
                    check=True, capture_output=True)
                ext = os.path.join(self._cert_dir, "ext.cnf")
                with open(ext, "w") as f:
                    f.write(f"subjectAltName=DNS:{host}\n")
                subprocess.run(
                    ["openssl", "x509", "-req", "-in", csr,
                     "-CA", self._ca_crt, "-CAkey", self._ca_key,
                     "-CAcreateserial", "-out", crt, "-days", "365",
                     "-extfile", ext],
                    check=True, capture_output=True)
            self._cert_cache[host] = (crt, key)
            return crt, key

    def _serve(self):
        srv = self._srv
        while not self._stopped.is_set():
            try:
                client, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client,),
                             daemon=True).start()

    def _handle(self, client):
        # Upstream socket (Dec 11 2026 fix): the three early returns
        # below (upstream EOF, non-200 CONNECT, leg-2 TLS fail) used
        # to leak `up` — one fd per failed connection, on a proxy
        # that opens one upstream connection per CONNECT.
        up = None
        try:
            client.settimeout(60)
            req = b""
            while b"\r\n\r\n" not in req and len(req) < 65536:
                chunk = client.recv(65536)
                if not chunk:
                    return
                req += chunk
            line = req.split(b"\r\n")[0].decode("latin1")
            parts = line.split(" ")
            if len(parts) < 2 or parts[0] != "CONNECT":
                client.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            hostport = parts[1]
            host = hostport.split(":")[0]
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            crt, key = self._host_cert(host)
            srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            srv_ctx.load_cert_chain(crt, key)
            try:
                tls_client = srv_ctx.wrap_socket(client, server_side=True)
            except ssl.SSLError as exc:
                _log.debug("MITM leg-1 TLS fail %s: %s", hostport, exc)
                return
            up = socket.create_connection(
                (self.upstream_host, self.upstream_port), timeout=30)
            up.sendall(
                f"CONNECT {hostport} HTTP/1.1\r\nHost: {hostport}\r\n"
                f"Proxy-Connection: keep-alive\r\n\r\n".encode())
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = up.recv(4096)
                if not chunk:
                    _log.debug("MITM upstream EOF on %s", hostport)
                    return
                resp += chunk
            if b"200" not in resp.split(b"\r\n")[0]:
                _log.debug("MITM upstream refused %s: %r",
                           hostport, resp.splitlines()[0])
                tls_client.close()
                return
            cli_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            cli_ctx.check_hostname = False
            cli_ctx.verify_mode = ssl.CERT_NONE
            cli_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            cli_ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            cli_ctx.set_ciphers(
                "ECDHE-RSA-AES128-GCM-SHA256:ECDHE-RSA-AES256-GCM-SHA384")
            cli_ctx.set_alpn_protocols(["http/1.1"])
            try:
                tls_up = cli_ctx.wrap_socket(up, server_hostname=host)
            except ssl.SSLError as exc:
                _log.debug("MITM leg-2 TLS fail %s: %s", hostport, exc)
                tls_client.close()
                return
            _log.debug("MITM established %s (upstream %s %s)",
                       hostport, tls_up.version(), tls_up.cipher()[0])
            t1 = threading.Thread(target=_relay, args=(tls_client, tls_up),
                                  daemon=True)
            t2 = threading.Thread(target=_relay, args=(tls_up, tls_client),
                                  daemon=True)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        except Exception as exc:  # noqa: BLE001 - per-connection, log and drop
            _log.debug("MITM handle error: %r", exc)
        finally:
            if up is not None:
                try:
                    up.close()
                except OSError:
                    pass
            try:
                client.close()
            except OSError:
                pass
