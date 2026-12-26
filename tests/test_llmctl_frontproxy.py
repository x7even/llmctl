#!/usr/bin/env python3
"""
Tests for the front-proxy layout of `llmctl up/down/status` (llmproxy on the public port,
llama-swap behind it on loopback) and the LLMSTACK_NO_PROXY escape hatch.

Safety: nothing here touches the real router, the GPUs or the real state dir. The
end-to-end tests run bin/llmctl as a subprocess with HOME pointed at a temp directory (so
~/.local/share/llmstack and ~/.local/bin/llama-swap are inside it), a fake llama-swap
installed there, and LLMSTACK_PORT / LLMSTACK_ROUTER_PORT set to free ephemeral ports. Every
test asserts it is not using 8080 or 8081 before launching anything.
"""
import contextlib
import importlib.machinery
import importlib.util
import json
import os
import socket
import subprocess
import sys
import textwrap
import time
import urllib.request
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
LLMCTL = REPO / "bin" / "llmctl"
LIVE_PORTS = {8080, 8081, 9000}


def _load(home, name="llmctl_frontproxy"):
    """Import bin/llmctl with HOME set to `home`, so its state paths live there."""
    old = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        loader = importlib.machinery.SourceFileLoader(name, str(LLMCTL))
        spec = importlib.util.spec_from_loader(name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
    finally:
        if old is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old
    assert str(mod.STATE_DIR).startswith(str(home))
    return mod


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
    assert p not in LIVE_PORTS
    return p


FAKE_LLAMA_SWAP = textwrap.dedent('''\
    #!{python}
    # Fake llama-swap for tests: answers --version and serves a few JSON endpoints.
    import http.server, json, sys
    if "--version" in sys.argv:
        print("version: {version} (fake)")
        sys.exit(0)
    host, port = sys.argv[sys.argv.index("--listen") + 1].rsplit(":", 1)
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            body = {{"/v1/models": {{"data": [{{"id": "fake-model"}}]}},
                    "/running": {{"running": []}}}}.get(self.path.split("?")[0])
            out = json.dumps(body if body is not None else {{"error": "nf"}}).encode()
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
    print("fake llama-swap on", host, port, flush=True)
    http.server.ThreadingHTTPServer((host, int(port)), H).serve_forever()
''')


@pytest.fixture
def stack(tmp_path):
    """Temp HOME with a fake llama-swap; yields (env, mod) and tears everything down."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    mod = _load(home)
    fake = home / ".local" / "bin" / "llama-swap"
    fake.write_text(FAKE_LLAMA_SWAP.format(python=sys.executable,
                                           version=mod.LLAMA_SWAP_VERSION))
    fake.chmod(0o755)
    public, router = _free_port(), _free_port()
    while router == public:
        router = _free_port()
    env = {k: v for k, v in os.environ.items()
           if k not in ("LLMSTACK_NO_PROXY", "LLMPROXY_HOST", "LLMPROXY_UPSTREAM")}
    env.update(HOME=str(home), LLMSTACK_PORT=str(public), LLMSTACK_ROUTER_PORT=str(router))
    yield env, mod
    _run(env, "down")
    for pidf in ("llama-swap.pid", "llmproxy-front.pid"):   # belt and braces
        p = home / ".local" / "share" / "llmstack" / pidf
        with contextlib.suppress(Exception):
            os.kill(int(p.read_text()), 9)


def _run(env, *args, timeout=60):
    assert int(env["LLMSTACK_PORT"]) not in LIVE_PORTS
    assert int(env["LLMSTACK_ROUTER_PORT"]) not in LIVE_PORTS
    return subprocess.run([sys.executable, str(LLMCTL), *args], env=env, capture_output=True,
                          text=True, timeout=timeout)


def _get(port, path="/v1/models", host="127.0.0.1"):
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=5) as r:
        return r.status, json.loads(r.read())


def _listening(port, host="127.0.0.1"):
    try:
        socket.create_connection((host, port), timeout=0.5).close()
        return True
    except OSError:
        return False


def _lan_ip():
    """A non-loopback local address, or None."""
    with contextlib.suppress(OSError):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))   # TEST-NET-1; UDP connect sends nothing
            ip = s.getsockname()[0]
            if not ip.startswith("127."):
                return ip
    return None


# ── Launch plan (pure) ────────────────────────────────────────────────────────

def test_launch_plan_default_puts_proxy_in_front(tmp_path):
    mod = _load(tmp_path)
    plan = mod.launch_plan(no_proxy=False, router_port=8081, public_port=8080)
    assert plan["mode"] == "proxy"
    assert plan["router_argv"][-2:] == ["--listen", "127.0.0.1:8081"]
    assert plan["router_argv"][0] == str(mod.LLAMA_SWAP_BIN)
    assert plan["proxy_argv"] == [sys.executable, str(mod.PROXY_BIN), "--host", "0.0.0.0",
                                  "--upstream", "http://127.0.0.1:8081", "8080"]
    assert plan["router_url"] == "http://127.0.0.1:8081"
    assert plan["public_url"] == "http://127.0.0.1:8080"


def test_launch_plan_escape_hatch_is_the_old_layout(tmp_path):
    mod = _load(tmp_path)
    plan = mod.launch_plan(no_proxy=True, router_port=8081, public_port=8080)
    assert plan["mode"] == "direct" and plan["proxy_argv"] is None
    assert plan["router_argv"][-2:] == ["--listen", "0.0.0.0:8080"]
    assert plan["router_url"] == "http://127.0.0.1:8080"


def test_defaults_and_env(tmp_path, monkeypatch):
    for k in ("LLMSTACK_PORT", "LLMSTACK_ROUTER_PORT", "LLMSTACK_NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    mod = _load(tmp_path)
    assert (mod.PUBLIC_PORT, mod.ROUTER_PORT) == (8080, 8081)
    assert mod.launch_plan()["mode"] == "proxy"
    for v in ("1", "true", "YES", "on"):
        monkeypatch.setenv("LLMSTACK_NO_PROXY", v)
        assert mod.launch_plan()["mode"] == "direct"
    monkeypatch.setenv("LLMSTACK_NO_PROXY", "0")
    assert mod.launch_plan()["mode"] == "proxy"
    monkeypatch.setenv("LLMSTACK_ROUTER_PORT", "18999")
    monkeypatch.setenv("LLMSTACK_PORT", "nonsense")
    mod2 = _load(tmp_path, "llmctl_frontproxy_env")
    assert (mod2.PUBLIC_PORT, mod2.ROUTER_PORT) == (8080, 18999)
    with pytest.raises(ValueError):
        mod2.launch_plan(no_proxy=False, router_port=8080, public_port=8080)


def test_router_url_follows_recorded_layout_and_falls_back_to_legacy(tmp_path):
    mod = _load(tmp_path)
    # No state file: a stack started by an older llmctl, llama-swap on the public port.
    assert mod._router_url() == f"http://127.0.0.1:{mod.PUBLIC_PORT}"
    mod.STATE_DIR.mkdir(parents=True)
    mod.ROUTER_STATE_FILE.write_text(json.dumps(
        {"mode": "proxy", "router_port": 18123, "public_port": 18080}))
    assert mod._router_url() == "http://127.0.0.1:18123"
    assert mod.proxy_shim_argv()[-3:] == ["--upstream", "http://127.0.0.1:18123", "9000"]
    mod.ROUTER_STATE_FILE.write_text("garbage")
    assert mod._router_url() == f"http://127.0.0.1:{mod.PUBLIC_PORT}"


def test_stale_pid_file_of_an_unrelated_process_is_not_ours(tmp_path):
    mod = _load(tmp_path)
    mod.STATE_DIR.mkdir(parents=True)
    mod.PID_FILE.write_text(str(os.getpid()))   # alive, but it is pytest, not llama-swap
    assert not mod._is_running()
    mod.PID_FILE.write_text("not a pid")
    assert not mod._is_running()


# ── End to end, fake llama-swap, temp HOME, ephemeral ports ───────────────────

def test_up_status_down_default_layout(stack):
    env, mod = stack
    public, router = int(env["LLMSTACK_PORT"]), int(env["LLMSTACK_ROUTER_PORT"])
    r = _run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"127.0.0.1:{router}" in r.stdout and "Front proxy up" in r.stdout
    assert f"Point clients at: http://127.0.0.1:{public}/v1" in r.stdout
    # Clients on the public port reach llama-swap through the proxy ...
    assert _get(public) == (200, {"data": [{"id": "fake-model"}]})
    assert _get(public, "/running") == (200, {"running": []})
    # ... and llama-swap itself is on loopback only.
    assert _get(router)[0] == 200
    lan = _lan_ip()
    if lan:
        assert not _listening(router, lan), "router must not be LAN-reachable"
        assert _listening(public, lan), "public port must stay LAN-reachable"
    state = json.loads((Path(env["HOME"]) / ".local/share/llmstack/router.json").read_text())
    assert state == {"mode": "proxy", "router_port": router, "public_port": public}

    # Idempotent.
    r = _run(env, "up")
    assert r.returncode == 0 and "already running" in r.stdout

    s = _run(env, "status")
    assert f"port={router} (127.0.0.1, internal)" in s.stdout
    assert f"front proxy: RUNNING" in s.stdout and f"port={public} → :{router}" in s.stdout
    assert "fake-model" in s.stdout   # status reached the router directly

    # A dead front proxy is reported, and `up` restarts it without touching the router.
    router_pid = mod._read_pid(Path(env["HOME"]) / ".local/share/llmstack/llama-swap.pid")
    front_pid_file = Path(env["HOME"]) / ".local/share/llmstack/llmproxy-front.pid"
    os.kill(int(front_pid_file.read_text()), 15)
    deadline = time.time() + 5
    while _listening(public) and time.time() < deadline:
        time.sleep(0.1)
    s = _run(env, "status")
    assert "front proxy: STOPPED" in s.stdout and "WARNING" in s.stdout
    r = _run(env, "up")
    assert r.returncode == 0 and "Front proxy up" in r.stdout, r.stdout + r.stderr
    assert _get(public)[0] == 200
    assert mod._read_pid(Path(env["HOME"]) / ".local/share/llmstack/llama-swap.pid") == router_pid

    d = _run(env, "down")
    assert d.returncode == 0
    assert "front proxy" in d.stdout and "llama-swap" in d.stdout
    assert not _listening(public) and not _listening(router)
    sd = Path(env["HOME"]) / ".local/share/llmstack"
    assert not (sd / "llama-swap.pid").exists() and not (sd / "llmproxy-front.pid").exists()
    assert not (sd / "router.json").exists()
    s = _run(env, "status")
    assert "STOPPED" in s.stdout


def test_up_escape_hatch_runs_llama_swap_on_the_public_port(stack):
    env, _ = stack
    env = {**env, "LLMSTACK_NO_PROXY": "1"}
    public, router = int(env["LLMSTACK_PORT"]), int(env["LLMSTACK_ROUTER_PORT"])
    r = _run(env, "up")
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"0.0.0.0:{public}" in r.stdout and "Front proxy" not in r.stdout
    assert _get(public)[0] == 200
    assert not _listening(router)
    sd = Path(env["HOME"]) / ".local/share/llmstack"
    assert not (sd / "llmproxy-front.pid").exists()
    assert json.loads((sd / "router.json").read_text())["mode"] == "direct"
    s = _run(env, "status")
    assert f"port={public}  (no front proxy)" in s.stdout
    # Default-mode `up` against a direct stack must not try to take its port.
    r = _run({k: v for k, v in env.items() if k != "LLMSTACK_NO_PROXY"}, "up")
    assert r.returncode == 0 and "llmctl down && llmctl up" in r.stdout


def test_legacy_stack_without_state_file_is_left_alone(stack):
    env, mod = stack
    public = int(env["LLMSTACK_PORT"])
    # Start "an older llmctl's" stack: llama-swap on the public port, no router.json.
    r = _run({**env, "LLMSTACK_NO_PROXY": "1"}, "up")
    assert r.returncode == 0
    (Path(env["HOME"]) / ".local/share/llmstack/router.json").unlink()
    r = _run(env, "up")
    assert r.returncode == 0 and "no front proxy" in r.stdout
    s = _run(env, "status")
    assert f"port={public}" in s.stdout and "fake-model" in s.stdout


def test_up_refuses_when_the_public_port_is_taken(stack):
    env, _ = stack
    public = int(env["LLMSTACK_PORT"])
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", public))
    blocker.listen(1)
    try:
        r = _run(env, "up")
    finally:
        blocker.close()
    assert r.returncode == 1 and "already in use" in r.stderr
    sd = Path(env["HOME"]) / ".local/share/llmstack"
    assert not (sd / "llama-swap.pid").exists()
    assert not _listening(int(env["LLMSTACK_ROUTER_PORT"]))


def test_up_stops_the_router_again_if_the_proxy_fails(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    mod = _load(home)
    fake = home / ".local" / "bin" / "llama-swap"
    fake.write_text(FAKE_LLAMA_SWAP.format(python=sys.executable,
                                           version=mod.LLAMA_SWAP_VERSION))
    fake.chmod(0o755)
    broken = tmp_path / "llmproxy"
    broken.write_text("import sys\nprint('llmproxy: cannot start', flush=True)\nsys.exit(3)\n")
    public, router = _free_port(), _free_port()
    monkeypatch.setattr(mod, "PROXY_BIN", broken)
    monkeypatch.setattr(mod, "PUBLIC_PORT", public)
    monkeypatch.setattr(mod, "ROUTER_PORT", router)
    monkeypatch.delenv("LLMSTACK_NO_PROXY", raising=False)
    try:
        with pytest.raises(SystemExit) as ei:
            mod.cmd_up([])
        assert ei.value.code == 1
        err = capsys.readouterr().err
        assert "front proxy failed to start" in err and "exited with status 3" in err
        assert "LLMSTACK_NO_PROXY=1" in err and "stopped again" in err
        assert not mod._is_running() and not mod.PID_FILE.exists()
        assert not mod.ROUTER_STATE_FILE.exists()
        assert not _listening(router)
        assert "cannot start" in mod.FRONT_LOG_FILE.read_text()
    finally:
        with contextlib.suppress(Exception):
            os.kill(mod._read_pid(mod.PID_FILE), 9)
