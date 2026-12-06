#!/usr/bin/env python3
"""
Transparency tests for bin/llmproxy as the front door on :8080.

Since `llmctl up` puts the proxy in front of llama-swap, everything that used to talk to
llama-swap directly goes through it: llmpanel (/running, /v1/models, /unload), the web UI and
its long-lived streams (/logs/stream, /api/events), benches with 32+ concurrent streams, and
clients sending multi-MB base64 images. Each test drives the real _Handler, bound with the real
make_server(), against a fake upstream on an ephemeral loopback port. Nothing touches llama-swap,
vLLM, the GPUs or the real state dir.
"""
import hashlib
import http.client
import http.server
import importlib.machinery
import importlib.util
import json
import socket
import threading
import time
from pathlib import Path

import pytest

_REPO = Path(__file__).parent.parent
_path = str(_REPO / "bin" / "llmproxy")
_loader = importlib.machinery.SourceFileLoader("llmproxy_passthrough", _path)
_spec = importlib.util.spec_from_loader("llmproxy_passthrough", _loader)
_mod = importlib.util.module_from_spec(_spec)
_loader.exec_module(_mod)


# ── Fake upstream ─────────────────────────────────────────────────────────────

class _Up(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"      # chunked responses, like llama-swap (Go)
    release = threading.Event()        # streams block on this after their first event
    stream_closed = threading.Event()  # set when a write to a gone client fails
    seen = []                          # (method, path, headers, body)

    def log_message(self, *a):
        pass

    def _body(self):
        if "chunked" in self.headers.get("Transfer-Encoding", ""):
            raise AssertionError("proxy must forward a Content-Length body")
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def _send(self, status, body=b"", ctype="application/json", extra=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _chunk(self, data: bytes):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def _start_chunked(self, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "keep-alive")   # hop-by-hop: must not leak through
        self.end_headers()

    def _handle(self):
        body = self._body()
        _Up.seen.append((self.command, self.path, dict(self.headers), body))
        p = self.path
        if p == "/v1/models":
            self._send(200, json.dumps({"data": [{"id": "m"}]}).encode())
        elif p == "/missing":
            self._send(404, b'{"error":"no such thing"}', extra=[("X-Up", "1")])
        elif p == "/busy":
            self._send(503, b"upstream busy\n", ctype="text/plain")
        elif p == "/redirect":
            self._send(302, b"", extra=[("Location", "/ui/")])
        elif p == "/echo":
            out = json.dumps({"method": self.command, "len": len(body),
                              "sha": hashlib.sha256(body).hexdigest()}).encode()
            self._send(200, out)
        elif p == "/logs/stream":
            self._start_chunked("text/plain; charset=utf-8")
            self._chunk(b"first log line\n")
            _Up.release.wait(10)
            self._chunk(b"second log line\n")
            self._chunk(b"")
        elif p == "/api/events":
            self._start_chunked("text/event-stream")
            # llama-swap's events are not chat chunks; non-dict JSON too
            self._chunk(b'data: [1, 2, 3]\n\ndata: "plain"\n\n')
            _Up.release.wait(10)
            self._chunk(b'data: {"type":"metrics","data":"x"}\n\n')
            self._chunk(b"")
        elif p == "/v1/chat/completions" and self.command == "POST":
            self._start_chunked("text/event-stream")
            ev = {"id": "c1", "object": "chat.completion.chunk",
                  "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}]}
            self._chunk(("data: " + json.dumps(ev) + "\n\n").encode())
            _Up.release.wait(10)
            self._chunk(b"data: [DONE]\n\n")
            self._chunk(b"")
        elif p == "/big-chunked":
            self._start_chunked("application/octet-stream")
            for i in range(200):
                self._chunk(bytes([i % 256]) * 25_000)
            self._chunk(b"")
        elif p == "/forever":
            self._start_chunked("text/event-stream")
            try:
                for _ in range(2000):
                    self._chunk(b"data: tick\n\n")
                    time.sleep(0.01)
            except OSError:
                _Up.stream_closed.set()
                return
            self._chunk(b"")
        elif p == "/slow":
            time.sleep(0.5)
            self._send(200, b'{"ok":true}')
        else:
            self._send(200, b'{"method":"%s"}' % self.command.encode())
        self.close_connection = True

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _handle


@pytest.fixture
def proxy(monkeypatch, tmp_path):
    _Up.release = threading.Event()
    _Up.stream_closed = threading.Event()
    _Up.seen = []
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Up)
    up.daemon_threads = True
    up.request_queue_size = 256
    monkeypatch.setattr(_mod, "UPSTREAM", f"http://127.0.0.1:{up.server_address[1]}")
    monkeypatch.setattr(_mod, "DEBUG_LOG", tmp_path / "dbg.log")
    monkeypatch.setattr(_mod, "UPSTREAM_TIMEOUT", 20.0)
    px = _mod.make_server("127.0.0.1", 0)
    for s in (up, px):
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
    yield px.server_address[1]
    _Up.release.set()
    for s in (up, px):
        s.shutdown()
        s.server_close()


def _conn(port, timeout=10):
    return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)


def _req(port, method, path, body=None, headers=None):
    c = _conn(port)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r, data


# ── Streaming is relayed, not buffered ────────────────────────────────────────

@pytest.mark.parametrize("method,path,first", [
    ("GET", "/logs/stream", b"first log line"),
    ("GET", "/api/events", b'data: [1, 2, 3]'),
    ("POST", "/v1/chat/completions", b'"content": "hi"'),
])
def test_stream_first_bytes_arrive_before_upstream_finishes(proxy, method, path, first):
    c = _conn(proxy, timeout=5)
    body = json.dumps({"model": "m", "stream": True}).encode() if method == "POST" else None
    c.request(method, path, body=body,
              headers={"Content-Type": "application/json"} if body else {})
    r = c.getresponse()
    assert r.status == 200
    got = b""
    deadline = time.time() + 5
    while first not in got and time.time() < deadline:
        got += r.read1(4096)
    assert first in got, got
    assert not _Up.release.is_set()   # the upstream is still holding the rest back
    _Up.release.set()
    got += r.read()
    c.close()
    assert got.count(b"\n") >= 2


def test_llama_swap_event_stream_passes_through_byte_for_byte(proxy):
    _Up.release.set()
    r, data = _req(proxy, "GET", "/api/events")
    assert r.status == 200 and "event-stream" in r.getheader("Content-Type")
    assert data == (b'data: [1, 2, 3]\n\ndata: "plain"\n\n'
                    b'data: {"type":"metrics","data":"x"}\n\n')


def test_hop_by_hop_headers_are_not_forwarded(proxy):
    _Up.release.set()
    r, _ = _req(proxy, "GET", "/logs/stream")
    assert r.getheader("Transfer-Encoding") is None
    assert r.getheader("Connection") == "close"


# ── Status codes, bodies, methods ─────────────────────────────────────────────

def test_non_200_status_body_and_headers_unchanged(proxy):
    r, data = _req(proxy, "GET", "/missing")
    assert r.status == 404 and data == b'{"error":"no such thing"}'
    assert r.getheader("X-Up") == "1"
    r, data = _req(proxy, "GET", "/busy")
    assert r.status == 503 and data == b"upstream busy\n"
    assert r.getheader("Content-Type") == "text/plain"


def test_redirect_is_passed_to_the_client_not_followed(proxy):
    r, _ = _req(proxy, "GET", "/redirect")
    assert r.status == 302 and r.getheader("Location") == "/ui/"
    assert [s[1] for s in _Up.seen] == ["/redirect"]


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_every_method_is_forwarded(proxy, method):
    r, data = _req(proxy, method, "/whatever", body=b"{}" if method in ("POST", "PUT", "PATCH")
                   else None)
    assert r.status == 200 and json.loads(data) == {"method": method}
    assert _Up.seen[-1][0] == method


def test_head_has_headers_and_no_body(proxy):
    r, data = _req(proxy, "HEAD", "/v1/models")
    assert r.status == 200 and data == b""
    assert _Up.seen[-1][0] == "HEAD"


def test_query_string_and_forwarded_for(proxy):
    _req(proxy, "GET", "/v1/models?x=1&y=2")
    method, path, headers, _ = _Up.seen[-1]
    assert path == "/v1/models?x=1&y=2"
    assert headers.get("X-Forwarded-For") == "127.0.0.1"


# ── Large bodies ──────────────────────────────────────────────────────────────

def test_multi_megabyte_request_body(proxy):
    body = (b"A" * 1000 + b"\n") * 8000   # ~8 MB, like a base64 image payload
    r, data = _req(proxy, "POST", "/echo", body=body,
                   headers={"Content-Type": "application/json"})
    out = json.loads(data)
    assert r.status == 200 and out["len"] == len(body)
    assert out["sha"] == hashlib.sha256(body).hexdigest()


def test_multi_megabyte_chat_body_reaches_upstream_intact(proxy):
    # /v1/chat/completions takes the image-trim path; an unknown model is never trimmed.
    img = "data:image/png;base64," + "Q" * 6_000_000
    payload = json.dumps({"model": "not-a-profile", "messages": [
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": img}}]}]})
    _Up.release.set()
    r, _ = _req(proxy, "POST", "/v1/chat/completions", body=payload.encode(),
                headers={"Content-Type": "application/json"})
    assert r.status == 200
    assert _Up.seen[-1][3] == payload.encode()


def test_chunked_request_body_is_forwarded_with_length(proxy):
    s = socket.create_connection(("127.0.0.1", proxy), timeout=5)
    parts = [b"hello ", b"chunked ", b"world"]
    raw = b"".join(b"%x\r\n%s\r\n" % (len(p), p) for p in parts) + b"0\r\n\r\n"
    s.sendall(b"POST /echo HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n" + raw)
    resp = b""
    while True:
        d = s.recv(65536)
        if not d:
            break
        resp += d
    s.close()
    out = json.loads(resp.split(b"\r\n\r\n", 1)[1])
    assert out["len"] == len(b"hello chunked world")


def test_large_chunked_response(proxy):
    r, data = _req(proxy, "GET", "/big-chunked")
    assert r.status == 200 and len(data) == 200 * 25_000
    assert data[:25_000] == b"\x00" * 25_000 and data[-1:] == bytes([199])


# ── Failures and disconnects ──────────────────────────────────────────────────

def test_upstream_down_gives_502_with_json_body(proxy, monkeypatch):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()
    monkeypatch.setattr(_mod, "UPSTREAM", f"http://127.0.0.1:{dead}")
    r, data = _req(proxy, "GET", "/v1/models")
    assert r.status == 502
    assert json.loads(data)["error"]["type"] == "llmproxy_error"


def test_client_disconnect_mid_stream_closes_upstream_and_frees_thread(proxy):
    before = threading.active_count()
    s = socket.create_connection(("127.0.0.1", proxy), timeout=5)
    s.sendall(b"GET /forever HTTP/1.1\r\nHost: x\r\n\r\n")
    got = b""
    while b"tick" not in got:
        got += s.recv(4096)
    s.shutdown(socket.SHUT_RDWR)
    s.close()
    # The proxy notices on its next write, closes the upstream connection, and the
    # upstream's own write then fails: that is what makes vLLM abort a generation.
    assert _Up.stream_closed.wait(10), "upstream never saw the disconnect"
    deadline = time.time() + 5
    while threading.active_count() > before and time.time() < deadline:
        time.sleep(0.05)
    assert threading.active_count() <= before
    r2, _ = _req(proxy, "GET", "/v1/models")   # and the proxy still serves
    assert r2.status == 200


# ── Concurrency ───────────────────────────────────────────────────────────────

def test_server_is_sized_for_a_fleet():
    assert _mod.ProxyServer.request_queue_size >= 128   # stdlib default is 5
    assert _mod.ProxyServer.daemon_threads is True


def test_many_concurrent_connections(proxy):
    n = 64
    results = [None] * n

    def one(i):
        try:
            r, data = _req(proxy, "GET", "/slow")
            results[i] = (r.status, data)
        except Exception as e:   # pragma: no cover - reported below
            results[i] = e

    t0 = time.time()
    threads = [threading.Thread(target=one, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert all(r == (200, b'{"ok":true}') for r in results), results
    assert time.time() - t0 < 10   # served in parallel, not one 0.5 s request at a time


# ── Binding and arguments ─────────────────────────────────────────────────────

def _ipv6_available():
    try:
        s = socket.socket(socket.AF_INET6)
        s.bind(("::1", 0))
        s.close()
        return True
    except OSError:
        return False


def test_wildcard_host_binds_ipv4_and_ipv6():
    srv = _mod.make_server("0.0.0.0", 0)
    port = srv.server_address[1]
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        if _ipv6_available():
            socket.create_connection(("::1", port), timeout=2).close()
    finally:
        srv.server_close()


def test_parse_args_defaults_env_and_argv():
    assert _mod.parse_args([], {}) == ("127.0.0.1", 9000, "http://127.0.0.1:8080")
    env = {"LLMPROXY_HOST": "0.0.0.0", "LLMPROXY_UPSTREAM": "http://127.0.0.1:18081/"}
    assert _mod.parse_args(["9100"], env) == ("0.0.0.0", 9100, "http://127.0.0.1:18081")
    assert _mod.parse_args(["--host", "127.0.0.1", "--upstream", "http://h:1", "80"], env) == \
        ("127.0.0.1", 80, "http://h:1")
    with pytest.raises(SystemExit):
        _mod.parse_args(["--upstream", "127.0.0.1:8081"], {})


def test_upstream_path_prefix_is_kept(proxy, monkeypatch):
    monkeypatch.setattr(_mod, "UPSTREAM", _mod.UPSTREAM + "/prefix")
    _req(proxy, "GET", "/v1/models")
    assert _Up.seen[-1][1] == "/prefix/v1/models"
