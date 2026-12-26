#!/usr/bin/env python3
"""
Unit and end-to-end tests for the image-trimming hook in bin/llmproxy.

vLLM returns 400 "At most N image(s) may be provided in one prompt" when a chat request
carries more images than the profile allows. The proxy trims older images so the request
succeeds. These tests cover limit resolution (the real config/models.yaml included, which is
the guard against comments between profiles leaking into a cmd block), counting, trimming,
and one round trip through a fake upstream on an ephemeral port. No real backend is touched.
"""
import http.server
import importlib.machinery
import importlib.util
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

import pytest

_REPO = Path(__file__).parent.parent
_path = str(_REPO / "bin" / "llmproxy")
_loader = importlib.machinery.SourceFileLoader("llmproxy_images", _path)
_spec = importlib.util.spec_from_loader("llmproxy_images", _loader)
_mod = importlib.util.module_from_spec(_spec)
_loader.exec_module(_mod)

REAL_CONFIG = _REPO / "config" / "models.yaml"


def _img(url="data:image/png;base64,AAAA"):
    return {"type": "image_url", "image_url": {"url": url}}


def _text(t):
    return {"type": "text", "text": t}


@pytest.fixture
def config(tmp_path, monkeypatch):
    """A small models.yaml the module is repointed at; returns its path."""
    cfg = tmp_path / "models.yaml"
    cfg.write_text(
        "healthCheckTimeout: 2100\n"
        "models:\n"
        "  vision-4:\n"
        "    name: \"vision\"\n"
        "    aliases:\n"
        "      - v4\n"
        "      - \"v4-quoted\"\n"
        "    cmd: |\n"
        "      podman run --rm\n"
        "        vllm serve /models/x\n"
        "        --limit-mm-per-prompt '{\"image\": 4, \"video\": 0}'\n"
        "        --max-num-seqs 32\n"
        "    cmdStop: podman stop x\n"
        "\n"
        "  # A comment between profiles that mentions --language-model-only and\n"
        "  # --limit-mm-per-prompt '{\"image\": 1}' must not attach to either neighbour.\n"
        "  text-only:\n"
        "    aliases:\n"
        "      - txt\n"
        "    cmd: |\n"
        "      podman run --rm\n"
        "        vllm serve /models/y\n"
        "        --language-model-only\n"
        "    cmdStop: podman stop y\n"
        "\n"
        "  no-flag:\n"
        "    cmd: |\n"
        "      podman run --rm vllm serve /models/z --max-num-seqs 32\n"
        "\n"
        "  equals-form:\n"
        "    cmd: |\n"
        "      vllm serve /models/w --limit-mm-per-prompt='{\"image\":2}'\n"
        "groups:\n"
        "  g:\n"
        "    cmd: |\n"
        "      --language-model-only\n"
    )
    monkeypatch.setattr(_mod, "CONFIG_FILE", cfg)
    monkeypatch.setattr(_mod, "TRIM_IMAGES", True)
    monkeypatch.setattr(_mod, "IMAGE_TRIM_STEP", None)   # ignore the caller's environment
    monkeypatch.setattr(_mod, "DEBUG_LOG", tmp_path / "dbg.log")
    _mod._limits_cache["key"] = None
    return cfg


# ── limit resolution ──────────────────────────────────────────────────────────

def test_limit_from_profile_and_aliases(config):
    assert _mod._image_limit_for("vision-4") == 4
    assert _mod._image_limit_for("v4") == 4
    assert _mod._image_limit_for("v4-quoted") == 4


def test_language_model_only_is_zero(config):
    assert _mod._image_limit_for("text-only") == 0
    assert _mod._image_limit_for("txt") == 0


def test_no_flag_unknown_and_non_string_are_none(config):
    assert _mod._image_limit_for("no-flag") is None
    assert _mod._image_limit_for("nope") is None
    assert _mod._image_limit_for(None) is None
    assert _mod._image_limit_for("g") is None   # outside models:


def test_equals_form(config):
    assert _mod._image_limit_for("equals-form") == 2


def test_missing_config_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(_mod, "CONFIG_FILE", tmp_path / "absent.yaml")
    _mod._limits_cache["key"] = None
    assert _mod._image_limit_for("vision-4") is None


def test_config_reloaded_when_it_changes(config):
    assert _mod._image_limit_for("v4") == 4
    config.write_text(config.read_text().replace('"image": 4', '"image": 7'))
    st = config.stat()
    os.utime(config, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert _mod._image_limit_for("v4") == 7


def test_both_flags_take_the_smaller():
    cmd = "vllm serve x --limit-mm-per-prompt '{\"image\": 4}' --language-model-only"
    assert _mod._image_limit_from_cmd(cmd) == 0


@pytest.mark.parametrize("model,expected", [
    ("qwen3.8-flash-next-vllm", 4),
    ("flash-next-vllm", 4),
    ("qwen3.8-flash-next-vllm-text", 0),
    ("flash-next-vllm-text", 0),
    ("qwen4-35b-code", 8),
    ("qwen4", 8),
    ("qwen4-35b", 8),
    ("glimmer-1.5-30b", 8),
    ("glimmer", 8),
    ("muse-glimmer", 8),
    ("qwen3.8-27b-code", None),   # vLLM, neither flag
    ("gemma4-26b-q8", None),      # llama-server
    ("no-such-model", None),
])
def test_real_models_yaml(monkeypatch, model, expected):
    monkeypatch.setattr(_mod, "CONFIG_FILE", REAL_CONFIG)
    _mod._limits_cache["key"] = None
    assert _mod._image_limit_for(model) == expected


# ── counting and trimming ─────────────────────────────────────────────────────

def test_count_all_image_part_types():
    msgs = [
        {"role": "system", "content": "plain string content"},
        {"role": "user", "content": [_text("a"), _img(), {"type": "input_image"},
                                     {"type": "image"}]},
        {"role": "assistant", "content": None},
        "not a dict",
    ]
    assert _mod._count_images(msgs) == 3


def test_trim_at_limit_is_noop():
    payload = {"messages": [{"role": "user", "content": [_img("1"), _img("2")]}]}
    before = json.dumps(payload)
    assert _mod._trim_images(payload, 2) == 0
    assert json.dumps(payload) == before


def test_trim_over_limit_keeps_newest():
    payload = {"messages": [
        {"role": "user", "content": [_text("first"), _img("1"), _img("2")]},
        {"role": "assistant", "content": "ok"},
        {"role": "user", "content": [_img("3"), _text("mid"), _img("4"), _img("5")]},
    ]}
    assert _mod._trim_images(payload, 2) == 3
    m0, m1, m2 = payload["messages"]
    assert m0["content"][0] == _text("first")
    assert m0["content"][1]["type"] == "text" and "at most 2 images" in m0["content"][1]["text"]
    assert m0["content"][2]["type"] == "text"
    assert m1 == {"role": "assistant", "content": "ok"}
    assert m2["content"][0]["type"] == "text" and "llmproxy" in m2["content"][0]["text"]
    assert m2["content"][1] == _text("mid")
    assert m2["content"][2] == _img("4")
    assert m2["content"][3] == _img("5")


def test_trim_zero_drops_all_with_text_only_wording():
    payload = {"messages": [{"role": "user", "content": [_img("1"), _text("q")]}]}
    assert _mod._trim_images(payload, 0) == 1
    part = payload["messages"][0]["content"][0]
    assert part["type"] == "text" and "text-only" in part["text"]
    assert payload["messages"][0]["content"][1] == _text("q")


def test_singular_wording():
    assert "at most 1 image per prompt" in _mod._omitted_note(1)


def test_trim_failure_with_unwritable_debug_log_still_passes_through(config, monkeypatch):
    monkeypatch.setattr(_mod, "DEBUG_LOG", config.parent / "no-such-dir" / "dbg.log")
    monkeypatch.setattr(_mod, "_count_images", lambda _m: 1 / 0)
    body = b'{"model": "txt", "messages": []}'
    assert _mod._maybe_trim_body("/v1/chat/completions", "POST", body) == (body, 0)


def test_maybe_trim_returns_original_bytes_when_untouched(config):
    body = json.dumps({"model": "v4", "messages": [
        {"role": "user", "content": [_img(), _img()]}]}).encode()
    assert _mod._maybe_trim_body("/v1/chat/completions", "POST", body) == (body, 0)
    # Other path, other method, unknown model, garbage body: untouched.
    over = json.dumps({"model": "txt", "messages": [
        {"role": "user", "content": [_img()]}]}).encode()
    assert _mod._maybe_trim_body("/v1/completions", "POST", over) == (over, 0)
    assert _mod._maybe_trim_body("/v1/chat/completions", "GET", over) == (over, 0)
    assert _mod._maybe_trim_body("/v1/chat/completions", "POST", b"{not json") == (
        b"{not json", 0)
    unknown = over.replace(b'"txt"', b'"nope"')
    assert _mod._maybe_trim_body("/v1/chat/completions", "POST", unknown) == (unknown, 0)


def test_maybe_trim_query_string_and_opt_out(config, monkeypatch):
    body = json.dumps({"model": "txt", "messages": [
        {"role": "user", "content": [_img()]}]}).encode()
    new, dropped = _mod._maybe_trim_body("/v1/chat/completions?x=1", "POST", body)
    assert dropped == 1 and b"image_url" not in new
    monkeypatch.setattr(_mod, "TRIM_IMAGES", False)
    assert _mod._maybe_trim_body("/v1/chat/completions", "POST", body) == (body, 0)


# ── batched drop boundary (prefix-cache stability) ───────────────────────────

@pytest.mark.parametrize("n,limit,step,dropped", [
    (4, 4, 2, 0),     # at the limit: untouched
    (5, 4, 2, 2),     # keep 3
    (6, 4, 2, 2),     # keep 4
    (7, 4, 2, 4),     # keep 3
    (8, 4, 2, 4),     # keep 4
    (5, 4, 1, 1),     # S=1 is the old keep-exactly-L rule
    (9, 4, 1, 5),
    (5, 4, 3, 3),     # keep 2
    (7, 4, 3, 3),     # keep 4
    (8, 4, 3, 6),     # keep 2
    (11, 8, 4, 4),    # keep 7
    (12, 8, 4, 4),    # keep 8
    (13, 8, 4, 8),    # keep 5
    (5, 4, 10, 3),    # S clamped to L - 1 = 3
    (2, 1, 1, 1),     # L=1 always keeps exactly one
    (7, 1, 5, 6),     # L=1, S=5 unclamped but capped at n - 1
    (3, 0, 2, 3),     # text-only drops everything
])
def test_images_to_drop_arithmetic(n, limit, step, dropped):
    assert _mod._images_to_drop(n, limit, step) == dropped


@pytest.mark.parametrize("limit,step", [(1, 1), (2, 1), (3, 1), (4, 2), (4, 3), (8, 4),
                                        (8, 7), (5, 2)])
def test_kept_in_window_and_at_least_one(limit, step):
    s = _mod._trim_step(limit, step)
    for n in range(limit + 1, limit + 40):
        kept = n - _mod._images_to_drop(n, limit, step)
        assert max(1, limit - s + 1) <= kept <= limit


@pytest.mark.parametrize("limit,expected", [(0, 1), (1, 1), (2, 1), (3, 1), (4, 2), (5, 2),
                                            (8, 4)])
def test_default_step(monkeypatch, limit, expected):
    monkeypatch.setattr(_mod, "IMAGE_TRIM_STEP", None)
    assert _mod._trim_step(limit) == expected


@pytest.mark.parametrize("raw,expected", [
    (None, None), ("", None), ("abc", None), ("0", None), ("-3", None), ("2.5", None),
    ("1", 1), (" 3 ", 3), ("100", 100),
])
def test_parse_trim_step_env(raw, expected):
    assert _mod._parse_trim_step(raw) == expected


def test_env_override_applies_and_clamps(monkeypatch):
    monkeypatch.setattr(_mod, "IMAGE_TRIM_STEP", 3)
    assert _mod._trim_step(8) == 3
    assert _mod._trim_step(4) == 3
    assert _mod._trim_step(2) == 1      # clamped to L - 1
    assert _mod._trim_step(1) == 3      # not clamped at L=1; the n - 1 cap does the work
    assert _mod._images_to_drop(5, 1) == 4
    monkeypatch.setattr(_mod, "IMAGE_TRIM_STEP", 100)
    assert _mod._trim_step(4) == 3


def test_env_override_read_at_import(monkeypatch):
    for raw, expected in (("3", 3), ("0", None), ("x", None)):
        monkeypatch.setenv("LLMPROXY_IMAGE_TRIM_STEP", raw)
        loader = importlib.machinery.SourceFileLoader("llmproxy_images_env", _path)
        spec = importlib.util.spec_from_loader("llmproxy_images_env", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        assert mod.IMAGE_TRIM_STEP == expected


def _conversation(n):
    """n user turns, each a text and an image, with an assistant reply between them."""
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(n):
        msgs.append({"role": "user", "content": [_text(f"turn {i}"), _img(f"u{i}")]})
        msgs.append({"role": "assistant", "content": f"reply {i}"})
    return msgs


def _trimmed(n, limit, step):
    payload = {"messages": _conversation(n)}
    _mod._trim_images(payload, limit, step)
    return [json.dumps(m, ensure_ascii=False) for m in payload["messages"]]


@pytest.mark.parametrize("limit,step", [(4, 2), (4, 3), (8, 4), (3, 1)])
def test_prefix_stable_within_batch(limit, step):
    """Going from n to n+1 images, every message the two requests share is byte-identical
    unless the drop count moved (a batch boundary). That is what keeps vLLM's prefix cache."""
    boundaries = 0
    for n in range(1, 30):
        a, b = _trimmed(n, limit, step), _trimmed(n + 1, limit, step)
        common = len(a)   # b is a plus one more turn
        same = a[:common] == b[:common]
        moved = _mod._images_to_drop(n, limit, step) != _mod._images_to_drop(n + 1, limit, step)
        assert same == (not moved), (n, limit, step)
        boundaries += moved
    # S=1 moves on every request past the limit; larger S moves once per S.
    over = 30 - limit   # requests n+1 in 2..30 that are past the limit
    assert boundaries == -(-over // step)


def test_step_one_matches_old_keep_exactly_limit():
    for limit in (1, 2, 4):
        for n in range(0, 12):
            payload = {"messages": _conversation(n)}
            _mod._trim_images(payload, limit, 1)
            assert _mod._count_images(payload["messages"]) == min(n, limit)
            urls = [p["image_url"]["url"] for m in payload["messages"]
                    if isinstance(m["content"], list) for p in m["content"]
                    if p["type"] == "image_url"]
            assert urls == [f"u{i}" for i in range(max(0, n - limit), n)]


def test_note_text_depends_only_on_limit():
    notes = set()
    for n in range(5, 15):
        payload = {"messages": _conversation(n)}
        _mod._trim_images(payload, 4, 2)
        notes |= {p["text"] for m in payload["messages"] if isinstance(m["content"], list)
                  for p in m["content"] if p["type"] == "text" and "llmproxy" in p["text"]}
    assert notes == {_mod._omitted_note(4)}


def test_maybe_trim_batched_header_and_kept_below_limit(config, monkeypatch):
    monkeypatch.setattr(_mod, "IMAGE_TRIM_STEP", None)   # v4: L=4, S=2
    body = json.dumps({"model": "v4", "messages": _conversation(7)}).encode()
    new, dropped = _mod._maybe_trim_body("/v1/chat/completions", "POST", body)
    assert dropped == 4
    assert _mod._count_images(json.loads(new)["messages"]) == 3


# ── end to end through a fake upstream ───────────────────────────────────────

class _FakeUpstream(http.server.BaseHTTPRequestHandler):
    received = []

    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        _FakeUpstream.received.append((self.headers.get("Content-Length"), body))
        out = json.dumps({"ok": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


@pytest.fixture
def servers(config, monkeypatch):
    _FakeUpstream.received = []
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeUpstream)
    monkeypatch.setattr(_mod, "UPSTREAM", f"http://127.0.0.1:{up.server_address[1]}")
    proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _mod._Handler)
    for s in (up, proxy):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{proxy.server_address[1]}"
    for s in (up, proxy):
        s.shutdown()
        s.server_close()


def _post(base, body: bytes):
    req = urllib.request.Request(base + "/v1/chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, dict(r.headers), r.read()


def test_e2e_over_limit_upstream_gets_trimmed_body(servers):
    msgs = [{"role": "user", "content": [_text(f"turn {i}"), _img(f"u{i}")]}
            for i in range(6)]
    body = json.dumps({"model": "v4", "messages": msgs, "stream": False}).encode()
    status, headers, _ = _post(servers, body)
    assert status == 200
    assert headers.get("X-LLMProxy-Images-Dropped") == "2"
    clen, got = _FakeUpstream.received[-1]
    assert int(clen) == len(got)
    sent = json.loads(got)
    urls = [p["image_url"]["url"] for m in sent["messages"] for p in m["content"]
            if p["type"] == "image_url"]
    assert urls == ["u2", "u3", "u4", "u5"]
    assert sent["messages"][0]["content"][1]["type"] == "text"
    assert sent["messages"][0]["content"][0] == _text("turn 0")
    assert sent["stream"] is False and sent["model"] == "v4"


def test_e2e_under_limit_upstream_gets_exact_bytes(servers):
    body = json.dumps({"model": "v4", "messages": [
        {"role": "user", "content": [_img("a"), _text("é")]}]}).encode()
    status, headers, _ = _post(servers, body)
    assert status == 200
    assert "X-LLMProxy-Images-Dropped" not in headers
    assert _FakeUpstream.received[-1][1] == body
