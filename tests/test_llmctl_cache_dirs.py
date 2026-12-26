#!/usr/bin/env python3
"""
Tests for the compile-cache directories `llmctl up` creates.

podman will not start a container whose bind-mount source is missing, so on a fresh clone
every vLLM profile failed at once ("statfs .../.vllm-cache: no such file or directory")
while llama-swap said only "upstream command exited prematurely".

Safety: everything runs on a copied tree in a temp directory. The end-to-end test uses the
fake llama-swap, temp HOME and ephemeral ports of test_llmctl_frontproxy.py.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_llmctl_frontproxy import LIVE_PORTS, REPO, _load, stack  # noqa: E402,F401

# Undo scripts/configure, so this also passes in a configured checkout.
SHIPPED = (REPO / "config" / "models.yaml").read_text().replace(str(REPO), "__LLMSTACK_DIR__")


def _cfg(*mounts):
    body = "".join(f"        {m}\n" for m in mounts)
    return f"models:\n  a:\n    cmd: |\n      podman run --rm\n{body}        image:tag\n"


def _names(text, root="/opt/stack"):
    mod = _load("/nonexistent-home")
    return [str(d) for d in mod.cache_mount_dirs(text, Path(root))]


@pytest.fixture
def tree(tmp_path):
    """(module, stack dir) with the module's paths pointed at an empty temp stack dir."""
    root = tmp_path / "stack"
    (root / "config").mkdir(parents=True)
    mod = _load(tmp_path / "home")
    mod.STACK_DIR, mod.CONFIG_FILE = root, root / "config" / "models.yaml"
    return mod, root


# ── Which directories (pure) ──────────────────────────────────────────────────

def test_shipped_config_yields_the_caches_and_nothing_else():
    got = _names(SHIPPED.replace("__LLMSTACK_DIR__", "/opt/stack"))
    assert {"/opt/stack/.vllm-cache", "/opt/stack/.triton-cache"} <= set(got)
    assert len(got) == len(set(got))
    # The same file also mounts patches, tuned configs and templates from the stack dir.
    assert all(Path(d).parent == Path("/opt/stack") and "-cache" in d for d in got), got


def test_glimmer_profile_has_its_own_cache_pair():
    """glimmer-1.5-30b is on another vLLM image; its caches are found with no change to llmctl."""
    cfg = SHIPPED.replace("__LLMSTACK_DIR__", "/opt/stack")
    block = cfg[cfg.index("\n  glimmer-1.5-30b:"):]
    block = block[:block.index("cmdStop:")]
    assert _names(block) == ["/opt/stack/.vllm-cache-0.36", "/opt/stack/.triton-cache-0.36"]
    assert sorted(_names(cfg)) == [f"/opt/stack/{d}" for d in (
        ".triton-cache", ".triton-cache-0.36", ".vllm-cache", ".vllm-cache-0.36")]


def test_a_differently_named_cache_is_found_by_its_container_path():
    assert _names(_cfg("-v /opt/stack/.vllm-cache-0.36:/root/.cache/vllm",
                       "--volume=/opt/stack/caches/triton:/root/.triton/cache:rw")) == [
        "/opt/stack/.vllm-cache-0.36", "/opt/stack/caches/triton"]


@pytest.mark.parametrize("mount", [
    "-v /opt/stack/config/patches/x.py:/usr/lib/x.py:ro",
    "-v /opt/stack/vllm-tuned-configs:/vllm-tuned-configs:ro",
    "-v /mnt/models/llm:/models:ro",
    "-v /srv/other/.vllm-cache:/root/.cache/vllm",              # outside the stack dir
    "-v /opt/stack-old/.vllm-cache:/root/.cache/vllm",          # shares only a prefix
    "-v /opt/stack/../elsewhere:/root/.cache/vllm",
    "-v /opt/stack:/root/.cache/vllm",                          # the stack dir itself
    "-v __LLMSTACK_DIR__/.vllm-cache:/root/.cache/vllm",        # not configured yet
    "# -v /opt/stack/.vllm-cache:/root/.cache/vllm",
])
def test_other_mounts_are_ignored(mount):
    assert _names(_cfg(mount)) == []


# ── Creating them ─────────────────────────────────────────────────────────────

def test_creates_missing_and_keeps_existing(tree, capsys):
    mod, root = tree
    mod.CONFIG_FILE.write_text(_cfg(f"-v {root}/.vllm-cache:/root/.cache/vllm",
                                    f"-v {root}/.triton-cache:/root/.triton/cache",
                                    f"-v {root}/patches:/patches:ro"))
    (root / ".vllm-cache").mkdir()
    (root / ".vllm-cache" / "kernel").write_text("compiled")
    mod._ensure_cache_dirs()
    out = capsys.readouterr().out
    assert (root / ".vllm-cache" / "kernel").read_text() == "compiled"
    assert (root / ".triton-cache").is_dir() and not (root / "patches").exists()
    assert ".triton-cache" in out and ".vllm-cache" not in out
    mod._ensure_cache_dirs()
    assert capsys.readouterr() == ("", "")


def test_symlinks_are_respected_and_never_followed_to_create(tree, tmp_path, capsys):
    mod, root = tree
    shared = tmp_path / "shared"
    shared.mkdir()
    (root / ".vllm-cache").symlink_to(shared)               # a worktree sharing a cache
    (root / ".triton-cache").symlink_to(tmp_path / "gone")  # dangling
    (root / "linked").symlink_to(shared)                    # parent leads outside
    mod.CONFIG_FILE.write_text(_cfg(f"-v {root}/.vllm-cache:/root/.cache/vllm",
                                    f"-v {root}/.triton-cache:/root/.triton/cache",
                                    f"-v {root}/linked/new:/root/.cache/vllm"))
    mod._ensure_cache_dirs()
    out, err = capsys.readouterr()
    assert out == "" and err.count("was not created") == 2 and ".vllm-cache " not in err
    assert (root / ".vllm-cache").is_symlink() and list(shared.iterdir()) == []
    assert not (tmp_path / "gone").exists()


def test_problems_warn_and_do_not_stop_up(tree, capsys):
    mod, root = tree
    mod._ensure_cache_dirs()                                # no models.yaml
    assert "could not read" in capsys.readouterr().err
    (root / ".vllm-cache").write_text("a file, not a directory")
    mod.CONFIG_FILE.write_text(_cfg(f"-v {root}/.vllm-cache:/root/.cache/vllm"))
    mod._ensure_cache_dirs()
    assert "will fail to start" in capsys.readouterr().err


def test_up_on_a_fresh_clone_creates_them(stack, tmp_path):  # noqa: F811
    env, _ = stack
    assert not {int(env["LLMSTACK_PORT"]), int(env["LLMSTACK_ROUTER_PORT"])} & LIVE_PORTS
    clone = tmp_path / "clone"
    for f in ("bin/llmctl", "bin/llmproxy", "scripts/llmhw.py"):
        (clone / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / f, clone / f)
    (clone / "config").mkdir()
    cfg = SHIPPED.replace("__LLMSTACK_DIR__", str(clone))
    (clone / "config" / "models.yaml").write_text(cfg)

    def up():
        return subprocess.run([sys.executable, str(clone / "bin" / "llmctl"), "up"], env=env,
                              capture_output=True, text=True, timeout=60)

    before = set(os.listdir(clone))
    r = up()
    assert r.returncode == 0, r.stdout + r.stderr
    want = {Path(d).name for d in _names(cfg, clone)}
    assert {".vllm-cache", ".triton-cache"} <= want
    assert set(os.listdir(clone)) - before == want
    # `up` on a running stack restores one that has been deleted.
    (clone / ".vllm-cache").rmdir()
    r = up()
    assert r.returncode == 0 and "already running" in r.stdout
    assert (clone / ".vllm-cache").is_dir()


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
