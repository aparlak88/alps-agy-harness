#!/usr/bin/env python3
"""Shared deterministic core library for Alps AGY Harness hooks, CLI tools, and daemon.

This module serves as the single source of truth for command parsing, package
verification, Markdown glossary and walkthrough validation, Git code-tree
hashing, stamp freshness checks, environment diagnostics, and iOS crash
parsing across both the persistent ``harness-daemon`` sidecar and cold
fallback hook scripts.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import ast
import contextlib
import fcntl
import fnmatch
import functools
import glob
import http.client
import json
import math
import os
import plistlib
import posixpath
import re
import shlex
import shutil
import socket
import stat
import subprocess
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
CACHE_SCHEMA_VERSION = 1
DEFAULT_DAEMON_TIMEOUT_SEC = 0.35
DEFAULT_HEALTH_READ_MAX_AGE_SEC = 600
DEFAULT_MOBILE_CRASH_MAX_AGE_SEC = 86400

SQL_CONCAT_RE = re.compile(
    r"(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s.*(['\"]\s*\+\s*[A-Za-z0-9_$(]|\+\s*['\"])",
    re.IGNORECASE,
)
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
EVAL_CALL_RE = re.compile(r"(?:^|[^a-zA-Z0-9_])eval\s*\(")
GLOBAL_CONSTRAINTS_RE = re.compile(r"^## Global Constraints(?:\s|$)")
WALKTHROUGH_H2_FILE_RE = re.compile(
    r"^##\s+(?:\d+\.\s+)?(?:Dosya Bazlı(?: Tam)? Değişiklik Analizi|File-by-File Change Analysis)\s*$",
    re.IGNORECASE,
)
GLOSSARY_H2_RE = re.compile(r"^## ([0-9]+\. )?(Teknik Terimler Sözlüğü|Technical Glossary)\s*$")
DOTNET_VAL_FLAGS = frozenset(
    ("--version", "-v", "--framework", "-f", "--source", "-s", "--package-directory", "--project", "--file")
)
AUDITOR_BASENAMES = frozenset(("canon-auditor.md", "security-reviewer.md", "pr-auditor.md"))
PBXPROJ_BUNDLE_RE = re.compile(r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*\"?([^;\n\"]+)\"?\s*;")

WEB_UI_EXTENSIONS = frozenset(
    (".html", ".htm", ".tsx", ".jsx", ".vue", ".svelte", ".astro", ".css", ".scss", ".sass", ".less", ".component.ts")
)
WEB_CONFIG_FILENAMES = frozenset(
    (
        "angular.json",
        "next.config.js",
        "next.config.mjs",
        "next.config.ts",
        "vite.config.js",
        "vite.config.mjs",
        "vite.config.ts",
        "svelte.config.js",
        "astro.config.mjs",
        "nuxt.config.ts",
    )
)
WEB_PACKAGE_DEPS = frozenset(
    ("@angular/core", "react", "react-dom", "vue", "svelte", "next", "nuxt", "astro", "tailwindcss", "solid-js")
)
IMPECCABLE_SAFE_ENV = {
    "DO_NOT_TRACK": "1",
    "IMPECCABLE_LIVE_COPY_AGENT": "off",
    "IMPECCABLE_TELEMETRY_CHANNEL": "disabled",
}
UI_TEST_FILE_RE = re.compile(
    r"(?:\.(?:spec|test)\.(?:[jt]sx?|mjs|cjs)|(?:Tests?|Specs?)\.(?:swift|kt|cs))$",
    re.IGNORECASE,
)
ANDROID_RES_LAYOUT_RE = re.compile(r"(?:^|/)res/layout/[^/]+\.xml$")
UI_SKIP_WALK_DIRS = frozenset(
    (
        ".git",
        ".harness",
        ".impeccable",
        ".superpowers",
        "node_modules",
        ".worktrees",
        "Pods",
        "DerivedData",
        "__pycache__",
        "dist",
        "build",
        "target",
        "bin",
        "obj",
        "medium-kit",
        "tests",
        "test",
        "docs",
        "assets",
        ".agents",
        ".agent",
    )
)


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 seconds with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_socket_path() -> Path:
    """Resolve the secure per-user AF_UNIX socket path under /tmp."""
    override = os.environ.get("HARNESS_DAEMON_SOCK", "").strip()
    if override:
        return Path(override)
    return Path(f"/tmp/agy-hd-{os.getuid()}") / "d.sock"


def default_data_dir() -> Path:
    """Resolve the persistent daemon state and log directory."""
    override = os.environ.get("HARNESS_DAEMON_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path.home() / ".gemini" / "antigravity" / "sidecar_data" / "alps-agy-harness-daemon"


def atomic_write_json(target_dir: Path, filename: str, data: Any) -> Path:
    """Atomically write JSON data into ``target_dir/filename`` via temp file and replace."""
    target_dir.mkdir(parents=True, exist_ok=True)
    content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    if not content.endswith("\n"):
        content += "\n"
    tmp_path = target_dir / f".{filename}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target_dir / filename)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target_dir / filename


def read_json_file(path: Path) -> Optional[dict[str, Any]]:
    """Safely read a JSON object from ``path``, returning None on missing or invalid input."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            parsed = json.load(fh)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


@contextlib.contextmanager
def locked_state_file(state_dir: Path, lock_name: str) -> Iterator[None]:
    """Acquire an exclusive ``fcntl.flock`` advisory lock on ``state_dir/.<lock_name>.lock``."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state_dir / f".{lock_name}.lock"
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def _nearest_existing_dir(path: Path) -> Optional[Path]:
    """Walk upward from ``path`` until an existing directory is located."""
    try:
        cur = Path(os.path.expanduser(str(path)))
    except Exception:
        return None
    while True:
        try:
            if cur.is_dir():
                return cur
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            return None
        cur = parent


def _has_git_marker_in_ancestors(start_dir: Path) -> bool:
    """Return True if ``start_dir`` or an ancestor contains a ``.git`` file or directory."""
    try:
        cur = Path(os.path.realpath(str(start_dir)))
    except OSError:
        cur = start_dir
    while True:
        try:
            if (cur / ".git").exists():
                return True
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent


def get_git_repo_identity(path: Path) -> tuple[Optional[Path], Optional[Path]]:
    """Resolve ``(worktree_toplevel, git_common_dir)`` for ``path``, or ``(None, None)`` outside git."""
    existing = _nearest_existing_dir(path)
    if existing is None or not _has_git_marker_in_ancestors(existing):
        return None, None
    try:
        real_existing = Path(os.path.realpath(str(existing)))
    except OSError:
        real_existing = existing
    res = _run_git(real_existing, ["rev-parse", "--show-toplevel", "--git-common-dir"])
    if res.returncode != 0:
        return None, None
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        return None, None
    raw_top, raw_common = lines[0], lines[1]
    top_abs = raw_top if os.path.isabs(raw_top) else os.path.join(str(real_existing), raw_top)
    common_abs = raw_common if os.path.isabs(raw_common) else os.path.join(str(real_existing), raw_common)
    try:
        return Path(os.path.realpath(top_abs)), Path(os.path.realpath(common_abs))
    except OSError:
        return Path(os.path.normpath(top_abs)), Path(os.path.normpath(common_abs))


def resolve_linked_worktree(
    base_workspace: Path,
    target_path: Path,
    base_common_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Return the worktree root if ``target_path`` shares ``base_workspace``'s ``git-common-dir``."""
    if base_common_dir is None:
        _, base_common_dir = get_git_repo_identity(base_workspace)
    if base_common_dir is None:
        return None
    target_top, target_common = get_git_repo_identity(target_path)
    if target_top is not None and target_common == base_common_dir:
        return target_top
    return None


def _is_path_within(parent: Path, child: Path) -> bool:
    """Return True if ``child`` is equal to or nested inside ``parent``."""
    try:
        return os.path.commonpath([str(parent), str(child)]) == str(parent)
    except ValueError:
        return False


def resolve_registered_submodule(
    base_workspace: Path,
    target_path: Path,
    base_common_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Return the submodule root if ``target_path`` lies inside a registered Git submodule of ``base_workspace``."""
    base_top, resolved_base_common = get_git_repo_identity(base_workspace)
    if base_common_dir is None:
        base_common_dir = resolved_base_common
    if base_top is None or base_common_dir is None:
        return None

    target_top, target_common = get_git_repo_identity(target_path)
    if target_top is None or target_common is None:
        return None
    if target_top == base_top or target_common == base_common_dir:
        return None
    if not _is_path_within(base_top, target_top):
        return None

    if _is_path_within(base_common_dir, target_common):
        return target_top

    rel_sub = os.path.relpath(str(target_top), str(base_top)).replace(os.sep, "/")
    ls_res = _run_git(base_top, ["ls-files", "--stage", "--", rel_sub])
    if ls_res.returncode == 0:
        for line in ls_res.stdout.splitlines():
            if line.startswith("160000 "):
                return target_top
    return None


def list_linked_worktrees(workspace: Path) -> list[dict[str, str]]:
    """Return active non-bare git worktrees sharing ``workspace``'s repository."""
    res = _run_git(workspace, ["worktree", "list", "--porcelain"])
    if res.returncode != 0:
        return []

    worktrees: list[dict[str, str]] = []
    cur_raw = ""
    cur_branch = "HEAD"
    cur_bare = False

    def flush_entry() -> None:
        if not cur_raw or cur_bare:
            return
        wt_dir = Path(cur_raw)
        if not wt_dir.is_dir():
            return
        try:
            real_wt = os.path.realpath(cur_raw)
        except OSError:
            real_wt = cur_raw
        worktrees.append({"path": real_wt, "rawPath": cur_raw, "branch": cur_branch})

    for raw_line in res.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            flush_entry()
            cur_raw = ""
            cur_branch = "HEAD"
            cur_bare = False
            continue
        if line.startswith("worktree "):
            cur_raw = line[len("worktree ") :].strip()
        elif line.startswith("branch "):
            b_ref = line[len("branch ") :].strip()
            cur_branch = b_ref[len("refs/heads/") :] if b_ref.startswith("refs/heads/") else (b_ref or "HEAD")
        elif line == "detached":
            cur_branch = "HEAD"
        elif line == "bare":
            cur_bare = True

    flush_entry()
    return worktrees


def is_harness_ignored(workspace: Path) -> bool:
    """Return True when the workspace opts out of harness enforcement via ``.harness-ignore``."""
    return (workspace / ".harness-ignore").is_file()


def _run_git(workspace: Path, args: list[str], stdin_data: Optional[str] = None) -> subprocess.CompletedProcess[str]:
    """Run a bounded git command scoped to ``workspace`` with text output."""
    cmd = ["git", "-C", str(workspace), *args]
    timeout_sec = max(1, int(os.environ.get("HARNESS_GIT_TIMEOUT_SEC", "15")))
    try:
        return subprocess.run(
            cmd,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args=cmd, returncode=124, stdout="", stderr="git timed out")


def ensure_harness_git_exclude(workspace: Path) -> None:
    """Idempotently add ``.harness/`` to the git repository's local info/exclude file."""
    res = _run_git(workspace, ["rev-parse", "--is-inside-work-tree"])
    if res.returncode != 0:
        return
    excl_res = _run_git(workspace, ["rev-parse", "--git-path", "info/exclude"])
    if excl_res.returncode != 0:
        return
    exclude_rel = excl_res.stdout.strip()
    if not exclude_rel:
        return
    exclude_path = Path(exclude_rel) if os.path.isabs(exclude_rel) else (workspace / exclude_rel)
    exclude_path.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if exclude_path.is_file():
        existing = exclude_path.read_text(encoding="utf-8", errors="replace")
    lines = existing.splitlines()
    if ".harness/" not in lines:
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        with open(exclude_path, "a", encoding="utf-8") as fh:
            fh.write(f"{prefix}.harness/\n")


REFERENCE_TRANSACTION_START_MARKER = "# >>> ALPS-AGY-HARNESS-REF-TX-START"
REFERENCE_TRANSACTION_END_MARKER = "# <<< ALPS-AGY-HARNESS-REF-TX-END"
_REFERENCE_TRANSACTION_USER_CHAIN_MARKER = "# ALPS-AGY-HARNESS-USER-CHAIN"


def _build_reference_transaction_harness_block() -> str:
    """Return the Bash 3.2-compatible harness block for Git's ``reference-transaction`` hook."""
    return "\n".join(
        [
            REFERENCE_TRANSACTION_START_MARKER,
            'if [ "${1:-}" = "prepared" ]; then',
            '  if [ "${_HARNESS_REF_TX_BUFFERED:-}" = "pid:$$" ]; then',
            '    _harness_tx_lines="${_HARNESS_REF_TX_INPUT:-}"',
            "  else",
            '    _harness_tx_lines="$(cat)"',
            "  fi",
            '  _harness_remote_rc=0',
            '  _harness_remotes="$(git remote 2>/dev/null)" || _harness_remote_rc=$?',
            '  if [ "$_harness_remote_rc" -ne 0 ] || [ -n "$_harness_remotes" ]; then',
            '    while IFS=\' \' read -r _harness_old_oid _harness_new_oid _harness_ref_name || [ -n "${_harness_ref_name:-}" ]; do',
            '      [ -z "$_harness_ref_name" ] && continue',
            '      case "$_harness_ref_name" in',
            "        refs/heads/main|refs/heads/master)",
            '          case "$_harness_new_oid" in',
            "            0000000000000000000000000000000000000000|0000000000000000000000000000000000000000000000000000000000000000)",
            "              ;;",
            "            *)",
            '              if [ "$_harness_remote_rc" -ne 0 ]; then',
            '                echo "[alps-agy-harness] Blocked local update to protected branch \'${_harness_ref_name#refs/heads/}\' (failed to inspect git remotes)." >&2',
            "                exit 1",
            "              fi",
            '              _harness_short="${_harness_ref_name#refs/heads/}"',
            '              _harness_remote_oid="$(git rev-parse --verify --quiet "refs/remotes/origin/${_harness_short}" 2>/dev/null || git rev-parse --verify --quiet "${_harness_short}@{upstream}" 2>/dev/null || true)"',
            '              if [ -z "$_harness_remote_oid" ]; then',
            '                for _harness_cand_oid in $(git for-each-ref --format=\'%(objectname)\' "refs/remotes/*/${_harness_short}" 2>/dev/null || true); do',
            '                  _harness_remote_oid="$_harness_cand_oid"',
            '                  [ "$_harness_new_oid" = "$_harness_cand_oid" ] && break',
            "                done",
            "              fi",
            '              if [ -n "$_harness_remote_oid" ] && [ "$_harness_new_oid" != "$_harness_remote_oid" ]; then',
            '                echo "[alps-agy-harness] Blocked local update to protected branch \'$_harness_short\' (use a feature branch and Pull Request; fast-forward from origin/$_harness_short is allowed)." >&2',
            "                exit 1",
            "              fi",
            '              if [ -z "$_harness_remote_oid" ]; then',
            '                _harness_head_born=0',
            '                git rev-parse --verify --quiet HEAD >/dev/null 2>&1 && _harness_head_born=1',
            '                case "$_harness_old_oid:$_harness_head_born" in',
            '                  0000000000000000000000000000000000000000:0|0000000000000000000000000000000000000000000000000000000000000000:0)',
            "                    ;;",
            "                  *)",
            '                    echo "[alps-agy-harness] Blocked local update to protected branch \'$_harness_short\' (remote configured but remote tracking ref is missing)." >&2',
            "                    exit 1",
            "                    ;;",
            "                esac",
            "              fi",
            "              ;;",
            "          esac",
            "          ;;",
            "      esac",
            '    done <<< "$_harness_tx_lines"',
            "  fi",
            "fi",
            REFERENCE_TRANSACTION_END_MARKER,
        ]
    )


def _inspect_reference_transaction_block(hook_text: str) -> tuple[bool, int, int, bool, bool]:
    """Return ``(is_current, start_idx, end_idx, is_chained, has_env_reset)`` for a reference-transaction hook."""
    chain_boundary = ') <<< "$_HARNESS_REF_TX_INPUT"\n'
    is_chained = _REFERENCE_TRANSACTION_USER_CHAIN_MARKER in hook_text
    search_from = 0
    if is_chained:
        cb_idx = hook_text.rfind(chain_boundary)
        if cb_idx >= 0:
            search_from = cb_idx + len(chain_boundary)
    start_idx = hook_text.find(REFERENCE_TRANSACTION_START_MARKER, search_from)
    end_pos = (
        hook_text.find(REFERENCE_TRANSACTION_END_MARKER, start_idx + len(REFERENCE_TRANSACTION_START_MARKER))
        if start_idx >= 0
        else -1
    )
    if start_idx < 0 or end_pos < 0:
        return False, start_idx, -1, is_chained, False
    end_idx = end_pos + len(REFERENCE_TRANSACTION_END_MARKER)
    expected_prefix = "unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT"
    has_env_reset = expected_prefix in hook_text[:start_idx]
    has_pid_marker = (not is_chained) or ('_HARNESS_REF_TX_BUFFERED="pid:$$"' in hook_text[:start_idx])
    is_current = (
        hook_text[start_idx:end_idx] == _build_reference_transaction_harness_block()
        and has_env_reset
        and has_pid_marker
    )
    return is_current, start_idx, end_idx, is_chained, has_env_reset


def _is_reference_transaction_block_current(hook_text: str) -> bool:
    """Return True if ``hook_text`` holds an up-to-date harness ``reference-transaction`` sentinel block."""
    return _inspect_reference_transaction_block(hook_text)[0]


def _write_hook_atomic(hook_path: Path, content: str) -> None:
    """Atomically write ``hook_path`` with mode ``0755`` using thread-safe ``mkstemp``."""
    fd, tmp_name = tempfile.mkstemp(prefix=f".{hook_path.name}.tmp.", dir=str(hook_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
        os.chmod(tmp_name, 0o755)
        os.replace(tmp_name, hook_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def ensure_reference_transaction_hook(workspace: Path) -> str:
    """Idempotently install or update the Git ``reference-transaction`` hook in the common hooks dir."""
    if is_harness_ignored(workspace):
        return "ignored"
    res = _run_git(workspace, ["rev-parse", "--git-common-dir"])
    if res.returncode != 0 or not res.stdout.strip():
        return "not_git"
    raw_common = res.stdout.strip()
    common_dir = Path(raw_common) if os.path.isabs(raw_common) else (workspace / raw_common)
    try:
        common_dir = Path(os.path.realpath(str(common_dir)))
    except OSError:
        pass
    if not common_dir.is_dir():
        return "not_git"

    hooks_dir = common_dir / "hooks"
    if hooks_dir.is_symlink() or (hooks_dir.exists() and not hooks_dir.is_dir()):
        return "user_hook_preserved"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "reference-transaction"
    block = _build_reference_transaction_harness_block()

    if hook_path.is_symlink() or hook_path.is_dir():
        return "user_hook_preserved"

    if not hook_path.exists():
        _write_hook_atomic(
            hook_path,
            f"#!/usr/bin/env bash\nunset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT\n{block}\n",
        )
        return "installed"

    try:
        fd = os.open(str(hook_path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return "user_hook_preserved"
    try:
        hook_st_mode = os.fstat(fd).st_mode
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
    except OSError:
        return "user_hook_preserved"
    finally:
        os.close(fd)
    if b"\x00" in raw_bytes:
        return "user_hook_preserved"
    try:
        existing = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        if not raw_bytes.lstrip().startswith(b"#!"):
            return "user_hook_preserved"
        existing = raw_bytes.decode("utf-8", errors="replace")
    is_current, start_idx, end_idx, is_chained, has_env_reset = _inspect_reference_transaction_block(existing)
    if start_idx >= 0 and end_idx >= 0:
        expected_prefix = "unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT"
        if is_current:
            try:
                if not hook_path.is_symlink():
                    fd = os.open(str(hook_path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                    try:
                        st_mode = os.fstat(fd).st_mode
                        if not (st_mode & 0o100):
                            os.fchmod(fd, (st_mode & 0o777) | 0o100)
                    finally:
                        os.close(fd)
            except OSError:
                pass
            return "unchanged"
        prefix = existing[:start_idx]
        if is_chained:
            prefix = re.sub(r'_HARNESS_REF_TX_BUFFERED=(?:1|"1"|\'1\')', '_HARNESS_REF_TX_BUFFERED="pid:$$"', prefix)
            if expected_prefix not in prefix:
                if '_HARNESS_REF_TX_BUFFERED="pid:$$"' in prefix:
                    prefix = prefix.replace(
                        '_HARNESS_REF_TX_BUFFERED="pid:$$"',
                        f'{expected_prefix}\n_HARNESS_REF_TX_BUFFERED="pid:$$"',
                        1,
                    )
                else:
                    prefix = f"{prefix}{expected_prefix}\n"
        elif not has_env_reset:
            if prefix.startswith("#!"):
                nl = prefix.find("\n")
                if nl >= 0:
                    prefix = prefix[: nl + 1] + expected_prefix + "\n" + prefix[nl + 1 :]
                else:
                    prefix = prefix + "\n" + expected_prefix + "\n"
            else:
                prefix = expected_prefix + "\n" + prefix
        updated = prefix + block + existing[end_idx:]
        if not updated.endswith("\n"):
            updated += "\n"
        _write_hook_atomic(hook_path, updated)
        return "updated"

    lines = existing.splitlines(keepends=True)
    first_line = lines[0].strip() if lines else ""
    is_posix_shell = True
    body_lines = lines
    if first_line.startswith("#!"):
        shebang_parts = first_line[2:].strip().split()
        if not shebang_parts:
            is_posix_shell = False
        else:
            interp = os.path.basename(shebang_parts[0])
            if interp == "env":
                arg_idx = 1
                while arg_idx < len(shebang_parts) and shebang_parts[arg_idx].startswith("-"):
                    arg_idx += 1
                interp = os.path.basename(shebang_parts[arg_idx]) if arg_idx < len(shebang_parts) else ""
            is_posix_shell = interp in ("sh", "bash")
        if is_posix_shell:
            body_lines = lines[1:]

    if not is_posix_shell:
        return "user_hook_preserved"

    if not (hook_st_mode & 0o111):
        return "user_hook_preserved"

    user_body = "".join(body_lines).rstrip("\n")
    has_code_line = any(ln.strip() and not ln.lstrip().startswith("#") for ln in user_body.splitlines())
    if not has_code_line:
        user_body = f"{user_body}\n:" if user_body.strip() else ":"
    chained_content = (
        "#!/usr/bin/env bash\n"
        f"{_REFERENCE_TRANSACTION_USER_CHAIN_MARKER}\n"
        "unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT\n"
        '_HARNESS_REF_TX_BUFFERED="pid:$$"\n'
        '_HARNESS_REF_TX_INPUT="$(cat)"\n'
        "(\n"
        f"{user_body}\n"
        ') <<< "$_HARNESS_REF_TX_INPUT"\n'
        "_harness_user_rc=$?\n"
        'if [ "$_harness_user_rc" -ne 0 ]; then\n'
        '  exit "$_harness_user_rc"\n'
        "fi\n"
        f"{block}\n"
    )
    _write_hook_atomic(hook_path, chained_content)
    return "chained"


def get_branch_name(workspace: Path) -> str:
    """Return active symbolic branch name or ``HEAD`` when detached."""
    res = _run_git(workspace, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = res.stdout.strip() if res.returncode == 0 else ""
    return branch or "HEAD"


def slugify_branch(branch: str) -> str:
    """Convert a branch name into the canonical filesystem-safe slug."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", branch).strip("-")
    return slug or "default"


def get_branch_slug(workspace: Path) -> str:
    """Return canonical branch slug, ``detached-wt-<name>`` for linked worktrees, or ``detached-<7-char-sha>``."""
    res = _run_git(workspace, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = res.stdout.strip() if res.returncode == 0 else ""
    if branch:
        return slugify_branch(branch)

    gd_res = _run_git(workspace, ["rev-parse", "--git-dir", "--git-common-dir"])
    if gd_res.returncode == 0:
        lines = [line.rstrip("\r\n") for line in gd_res.stdout.splitlines() if line.strip()]
        if len(lines) >= 2:
            raw_gd, raw_cd = lines[0], lines[1]
            gd_abs = raw_gd if os.path.isabs(raw_gd) else os.path.join(str(workspace), raw_gd)
            cd_abs = raw_cd if os.path.isabs(raw_cd) else os.path.join(str(workspace), raw_cd)
            try:
                real_gd = Path(os.path.realpath(gd_abs))
                real_cd = Path(os.path.realpath(cd_abs))
                if real_gd != real_cd and real_gd.parent.name == "worktrees" and real_gd.name:
                    return f"detached-wt-{slugify_branch(real_gd.name)}"
            except OSError:
                pass

    sha_res = _run_git(workspace, ["rev-parse", "--short=7", "HEAD"])
    short_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""
    return f"detached-{short_sha}" if short_sha else "detached-unknown"


def get_head_oid(workspace: Path) -> str:
    """Return full HEAD commit SHA or ``UNBORN`` when repository has no commits."""
    res = _run_git(workspace, ["rev-parse", "--verify", "--quiet", "HEAD"])
    if res.returncode != 0:
        return "UNBORN"
    oid = res.stdout.strip()
    return oid or "UNBORN"


def get_state_dir(workspace: Path) -> Path:
    """Ensure ``.harness/state/<slug>`` exists and is excluded from git tracking."""
    slug = get_branch_slug(workspace)
    state_dir = workspace / ".harness" / "state" / slug
    state_dir.mkdir(parents=True, exist_ok=True)
    ensure_harness_git_exclude(workspace)
    return state_dir


def get_cache_dir(workspace: Path) -> Path:
    """Ensure ``.harness/cache`` exists and is excluded from git tracking."""
    cache_dir = workspace / ".harness" / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    ensure_harness_git_exclude(workspace)
    return cache_dir


def compute_code_tree_sha(workspace: Path, ref: str = "HEAD") -> str:
    """Compute deterministic git tree SHA excluding walkthroughs and parking-lot docs.

    Matches ``harness_code_tree_sha`` in ``common.sh`` byte-for-byte. Returns
    ``UNBORN`` when the target ref does not resolve.
    """
    verify = _run_git(workspace, ["rev-parse", "--verify", "--quiet", ref])
    if verify.returncode != 0:
        return "UNBORN"

    ls_res = _run_git(workspace, ["-c", "core.quotePath=true", "ls-tree", "-r", ref])
    if ls_res.returncode != 0:
        return "UNBORN"

    kept_lines: list[str] = []
    for line in ls_res.stdout.splitlines(keepends=True):
        tab_idx = line.find("\t")
        if tab_idx != -1:
            rel_path = line[tab_idx + 1 :].rstrip("\r\n")
            if rel_path.startswith("docs/walkthroughs/") or rel_path == "docs/parking-lot.md":
                continue
        kept_lines.append(line)

    hash_res = _run_git(workspace, ["hash-object", "--stdin"], stdin_data="".join(kept_lines))
    return hash_res.stdout.strip() if hash_res.returncode == 0 else "UNBORN"


SECURITY_TREE_EXCLUDED_PREFIXES = (
    "tests/",
    "docs/superpowers/",
    "docs/walkthroughs/",
    "docs/canon/",
)
SECURITY_TREE_EXCLUDED_FILES = frozenset(("docs/parking-lot.md", "README.md"))
HEX_OID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


def _is_security_tree_excluded(rel_path: str) -> bool:
    """Return True when ``rel_path`` is a test or documentation surface excluded from ``securityTreeSha``."""
    norm = _normalize_rel_path(rel_path) if "./" in rel_path else rel_path
    return norm.startswith(SECURITY_TREE_EXCLUDED_PREFIXES) or norm in SECURITY_TREE_EXCLUDED_FILES


def compute_security_tree_sha(workspace: Path, ref: str = "HEAD") -> str:
    """Compute deterministic git tree SHA over runtime/enforcement/rule/agent/hook/plugin surfaces.

    Excludes ``tests/*``, ``docs/superpowers/*``, ``docs/walkthroughs/*``,
    ``docs/canon/*``, ``docs/parking-lot.md``, and ``README.md``. Returns
    ``UNBORN`` when the target ref does not resolve.
    """
    if not ref or ref.startswith("-"):
        return "UNBORN"
    verify = _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    if verify.returncode != 0:
        return "UNBORN"

    ls_res = _run_git(workspace, ["-c", "core.quotePath=true", "ls-tree", "-r", ref])
    if ls_res.returncode != 0:
        return "UNBORN"

    kept_lines: list[str] = []
    for line in ls_res.stdout.splitlines(keepends=True):
        tab_idx = line.find("\t")
        if tab_idx != -1:
            rel_path = line[tab_idx + 1 :].rstrip("\r\n")
            if _is_security_tree_excluded(rel_path):
                continue
        kept_lines.append(line)

    hash_res = _run_git(workspace, ["hash-object", "--stdin"], stdin_data="".join(kept_lines))
    return hash_res.stdout.strip() if hash_res.returncode == 0 else "UNBORN"


def _count_redirect_lt(s: str, i: int) -> tuple[int, int]:
    """Count consecutive ``<`` chars starting at ``s[i]``, skipping ``\\<newline>`` continuations."""
    n = len(s)
    count = 0
    j = i
    while j < n:
        if s[j] == "<":
            count += 1
            j += 1
        elif j + 1 < n and s[j] == "\\" and s[j + 1] == "\n":
            j += 2
        else:
            break
    return count, j


def _parse_heredoc_spec(s: str, i: int) -> tuple[int, str, Optional[tuple[str, bool, bool]], bool]:
    """Parse ``<<[-]DELIM`` at ``s[i:]``, returning ``(next_i, matched_text, pending_entry, malformed)``."""
    n = len(s)
    _, after_lt = _count_redirect_lt(s, i)
    j = after_lt
    while j + 1 < n and s[j] == "\\" and s[j + 1] == "\n":
        j += 2
    strip_tabs = j < n and s[j] == "-"
    op = "<<-" if strip_tabs else "<<"
    chunks = [op]
    if strip_tabs:
        j += 1
    while j < n and s[j] in (" ", "\t"):
        chunks.append(s[j])
        j += 1
    d_chars: list[str] = []
    d_quoted = False
    d_single = False
    d_double = False
    d_esc = False
    while j < n:
        dc = s[j]
        if d_esc:
            d_chars.append(dc)
            d_esc = False
            chunks.append(dc)
            j += 1
            continue
        if dc == "\\" and not d_single:
            if j + 1 < n and s[j + 1] == "\n":
                chunks.append("\\\n")
                j += 2
                continue
            d_quoted = True
            d_esc = True
            chunks.append(dc)
            j += 1
            continue
        if dc == "'" and not d_double:
            d_quoted = True
            d_single = not d_single
            chunks.append(dc)
            j += 1
            continue
        if dc == '"' and not d_single:
            d_quoted = True
            d_double = not d_double
            chunks.append(dc)
            j += 1
            continue
        if not d_single and not d_double and dc in (" ", "\t", "\r", "\n", ";", "&", "|", "(", ")", "<", ">"):
            break
        d_chars.append(dc)
        chunks.append(dc)
        j += 1
    delim_str = "".join(d_chars)
    malformed = d_single or d_double or d_esc or (
        not d_quoted and (not delim_str or any(ch in delim_str for ch in ("}", "{", "(", ")", "$", "`")))
    )
    entry = (delim_str, strip_tabs, d_quoted) if (not malformed and (d_chars or d_quoted)) else None
    return j, "".join(chunks), entry, malformed


def _ends_with_unescaped_backslash(line: str) -> bool:
    """Return True if ``line`` ends with an odd number of backslashes."""
    cnt = 0
    idx = len(line) - 1
    while idx >= 0 and line[idx] == "\\":
        cnt += 1
        idx -= 1
    return (cnt % 2) == 1


def _consume_heredoc_bodies(
    cmd_line: str,
    start_pos: int,
    pending_heredocs: list[tuple[int, str, bool, bool]],
    capture_raw_spans: bool = False,
) -> tuple[int, list[tuple[int, str]], bool]:
    """Consume heredoc bodies starting at ``start_pos``; return ``(next_pos, bodies, unterminated)``."""
    pos = start_pos
    n = len(cmd_line)
    bodies: list[tuple[int, str]] = []
    unterminated = False
    for seg_idx, d_word, strip_tabs, d_quoted in pending_heredocs:
        body_chunks: list[str] = []
        closed = False
        line_continued = False
        while pos < n:
            nl = cmd_line.find("\n", pos)
            if nl < 0:
                raw_line = cmd_line[pos:]
                pos = n
            else:
                raw_line = cmd_line[pos:nl]
                pos = nl + 1
            chk = raw_line.lstrip("\t") if strip_tabs else raw_line
            line_with_nl = raw_line + ("\n" if nl >= 0 else "")
            if not line_continued and chk.rstrip("\r") == d_word:
                closed = True
                if capture_raw_spans:
                    body_chunks.append(line_with_nl)
                break
            if capture_raw_spans or not d_quoted:
                if capture_raw_spans and not d_quoted and nl >= 0 and _ends_with_unescaped_backslash(raw_line):
                    body_chunks.append(raw_line[:-1])
                else:
                    body_chunks.append(line_with_nl)
            line_continued = (not d_quoted) and (nl >= 0) and _ends_with_unescaped_backslash(raw_line)
            if nl < 0:
                break
        if not closed:
            unterminated = True
        if body_chunks and (capture_raw_spans or not d_quoted):
            bodies.append((seg_idx, "".join(body_chunks)))
    pending_heredocs.clear()
    return pos, bodies, unterminated


def _strip_shell_line_continuations(
    cmd_line: str, *, heredoc_mode: bool = False, parent_in_double: bool = False
) -> str:
    """Strip POSIX ``\\<newline>`` line continuations outside single quotes, ``$'...'``, and quoted heredocs."""
    if "\\" not in cmd_line:
        return cmd_line
    out: list[str] = []
    pending_heredocs: list[tuple[int, str, bool, bool]] = []
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    at_token_start = True
    i = 0
    n = len(cmd_line)
    while i < n:
        c = cmd_line[i]
        if escape:
            out.append(c)
            escape = False
            at_token_start = False
            i += 1
            continue
        if in_ansi_c:
            out.append(c)
            if c == "\\":
                if i + 1 < n:
                    out.append(cmd_line[i + 1])
                    i += 2
                    continue
            elif c == "'":
                in_ansi_c = False
            i += 1
            continue
        if in_single:
            out.append(c)
            if c == "'":
                in_single = False
            i += 1
            continue
        if c == "\\":
            if i + 1 < n and cmd_line[i + 1] == "\n":
                i += 2
                continue
            if heredoc_mode and not (i + 1 < n and cmd_line[i + 1] in ("$", "`", "\\")):
                out.append(c)
                i += 1
                continue
            escape = True
            at_token_start = False
            out.append(c)
            i += 1
            continue
        if not heredoc_mode and c == "$" and i + 1 < n:
            la = i + 1
            while la + 1 < n and cmd_line[la] == "\\" and cmd_line[la + 1] == "\n":
                la += 2
            if la != i + 1 and la < n and (
                cmd_line[la] in ("(", "{")
                or (not parent_in_double and not in_double and cmd_line[la] in ("'", '"'))
            ):
                i = la
                if cmd_line[i] == "'":
                    in_ansi_c = True
                    at_token_start = False
                    out.append("$'")
                    i += 1
                    continue
                if cmd_line[i] == '"':
                    in_double = True
                    at_token_start = False
                    out.append('$"')
                    i += 1
                    continue
                probe = "$" + cmd_line[i:]
                exp = _advance_shell_expansion(probe, 0, parent_in_double or in_double)
                if exp is not None:
                    rel_end, ok = exp
                    if ok:
                        inner_raw = cmd_line[i + 1 : i + rel_end - 2]
                        if cmd_line[i] == "{":
                            out.append("${" + _strip_shell_line_continuations(inner_raw, parent_in_double=(parent_in_double or in_double)) + "}")
                        else:
                            out.append("$(" + _strip_shell_line_continuations(inner_raw) + ")")
                        at_token_start = False
                        i += rel_end - 1
                        continue
        if not heredoc_mode and not parent_in_double and not in_double and c == "$" and i + 1 < n and cmd_line[i + 1] == "'":
            in_ansi_c = True
            at_token_start = False
            out.append("$'")
            i += 2
            continue
        if not heredoc_mode and not parent_in_double and not in_double and c == "$" and i + 1 < n and cmd_line[i + 1] == '"':
            in_double = True
            at_token_start = False
            out.append('$"')
            i += 2
            continue
        exp = _advance_shell_expansion(cmd_line, i, parent_in_double or in_double)
        if exp is not None:
            end_pos, ok = exp
            if ok:
                if c == "$":
                    inner_raw = cmd_line[i + 2 : end_pos - 1]
                    if cmd_line[i + 1] == "{":
                        out.append("${" + _strip_shell_line_continuations(inner_raw, parent_in_double=(parent_in_double or in_double)) + "}")
                    else:
                        out.append("$(" + _strip_shell_line_continuations(inner_raw) + ")")
                else:
                    out.append("`" + _strip_shell_line_continuations(cmd_line[i + 1 : end_pos - 1], heredoc_mode=True) + "`")
                at_token_start = False
                i = end_pos
                continue
        if not heredoc_mode and not parent_in_double and c == "'" and not in_double:
            in_single = True
            at_token_start = False
            out.append(c)
            i += 1
            continue
        if not heredoc_mode and c == '"':
            in_double = not in_double
            at_token_start = False
            out.append(c)
            i += 1
            continue
        if not heredoc_mode and not parent_in_double and not in_double:
            if c == "#" and at_token_start:
                while i < n and cmd_line[i] != "\n":
                    out.append(cmd_line[i])
                    i += 1
                continue
            if c == "<":
                lt_count, after_lt = _count_redirect_lt(cmd_line, i)
                if lt_count >= 3:
                    out.append("<<<")
                    at_token_start = False
                    i = after_lt
                    continue
                if lt_count == 2:
                    next_i, htext, entry, _ = _parse_heredoc_spec(cmd_line, i)
                    out.append(htext.replace("\\\n", ""))
                    if entry is not None:
                        pending_heredocs.append((0, *entry))
                    at_token_start = False
                    i = next_i
                    continue
            if c == "\n":
                out.append(c)
                at_token_start = True
                i += 1
                if pending_heredocs:
                    i, hbodies, _ = _consume_heredoc_bodies(cmd_line, i, pending_heredocs, capture_raw_spans=True)
                    for _, hbody in hbodies:
                        out.append(hbody)
                continue
        if not in_double and c in (" ", "\t", "\r", ";", "|", "&", "(", ")"):
            at_token_start = True
        else:
            at_token_start = False
        out.append(c)
        i += 1
    return "".join(out)


def _skip_backtick_span(s: str, start_idx: int) -> tuple[int, bool]:
    """Return ``(end_idx, ok)`` for backtick command substitution starting at ``start_idx``."""
    n = len(s)
    j = start_idx + 1
    while j < n:
        c = s[j]
        if c == "\\":
            if j + 1 < n:
                j += 2
                continue
            return n, False
        if c == "`":
            return j + 1, True
        j += 1
    return n, False


def _skip_param_exp_span(s: str, start_idx: int, parent_in_double: bool = False) -> tuple[int, bool]:
    """Return ``(end_idx, ok)`` for ``${...}`` parameter expansion starting at ``start_idx``."""
    n = len(s)
    j = start_idx + 2
    bdepth = 1
    sub_single = False
    sub_double = False
    sub_ansi_c = False
    sub_esc = False
    while j < n and bdepth > 0:
        sc = s[j]
        if sub_esc:
            sub_esc = False
            j += 1
            continue
        if sub_ansi_c:
            if sc == "\\":
                j += 2 if j + 1 < n else 1
                continue
            if sc == "'":
                sub_ansi_c = False
            j += 1
            continue
        if sc == "\\" and not sub_single:
            if j + 1 < n and s[j + 1] == "\n":
                j += 2
                continue
            sub_esc = True
            j += 1
            continue
        if not parent_in_double and not sub_single and not sub_double and sc == "$" and j + 1 < n and s[j + 1] == "'":
            sub_ansi_c = True
            j += 2
            continue
        if not parent_in_double and not sub_single and not sub_double and sc == "$" and j + 1 < n and s[j + 1] == '"':
            sub_double = True
            j += 2
            continue
        if not parent_in_double and not sub_double and sc == "'":
            sub_single = not sub_single
            j += 1
            continue
        if not sub_single and sc == '"':
            sub_double = not sub_double
            j += 1
            continue
        if not sub_single:
            if sc == "$" and j + 1 < n:
                la = j + 1
                while la + 1 < n and s[la] == "\\" and s[la + 1] == "\n":
                    la += 2
                if la < n and s[la] == "(":
                    if la == j + 1:
                        j, ok = _skip_cmd_sub_span(s, j)
                    else:
                        rel, ok = _skip_cmd_sub_span("$" + s[la:], 0)
                        j = la + (rel - 1)
                    if not ok:
                        return n, False
                    continue
                if la < n and s[la] == "{":
                    if la == j + 1:
                        j, ok = _skip_param_exp_span(s, j, parent_in_double or sub_double)
                    else:
                        rel, ok = _skip_param_exp_span("$" + s[la:], 0, parent_in_double or sub_double)
                        j = la + (rel - 1)
                    if not ok:
                        return n, False
                    continue
            if sc == "`":
                j, ok = _skip_backtick_span(s, j)
                if not ok:
                    return n, False
                continue
        if not sub_single and not sub_double:
            if sc == "{":
                bdepth += 1
            elif sc == "}":
                bdepth -= 1
                if bdepth == 0:
                    return j + 1, True
        j += 1
    return n, False


def _scan_cmd_sub_span(s: str, start_idx: int, is_arith_cmd: bool = False) -> tuple[int, bool, bool]:
    """Return ``(end_idx, ok, saw_mid_pdepth_1)`` for ``$(...)``, ``$((...))``, or ``((...))`` at ``start_idx``."""
    n = len(s)
    if is_arith_cmd:
        is_arith = True
        j = start_idx + 2
        pdepth = 2
    else:
        is_arith = start_idx + 2 < n and s[start_idx + 2] == "("
        j = start_idx + (3 if is_arith else 2)
        pdepth = 2 if is_arith else 1
    saw_mid_pdepth_1 = False
    sub_single = False
    sub_double = False
    sub_ansi_c = False
    sub_esc = False
    sub_at_tok_start = True
    sub_cmd_pos = True
    sub_word_cmd_pos = True
    sub_word_quoted = False
    sub_word: list[str] = []
    sub_expect_arg: Optional[str] = None
    case_stack: list[str] = []
    while j < n and pdepth > 0:
        sc = s[j]
        if sub_esc:
            sub_esc = False
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word_quoted = True
            sub_word.append(sc)
            sub_at_tok_start = False
            j += 1
            continue
        if sub_ansi_c:
            if sc == "\\":
                if j + 1 < n:
                    j += 2
                    continue
                return n, False, saw_mid_pdepth_1
            if sc == "'":
                sub_ansi_c = False
            j += 1
            continue
        if sc == "\\" and not sub_single:
            if j + 1 < n and s[j + 1] == "\n":
                j += 2
                continue
            sub_esc = True
            sub_at_tok_start = False
            j += 1
            continue
        if not sub_single and not sub_double and sc == "$" and j + 1 < n and s[j + 1] == "'":
            sub_ansi_c = True
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word_quoted = True
            sub_at_tok_start = False
            j += 2
            continue
        if not sub_single and not sub_double and sc == "$" and j + 1 < n and s[j + 1] == '"':
            sub_double = True
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word_quoted = True
            sub_at_tok_start = False
            j += 2
            continue
        if sc == "'" and not sub_double:
            sub_single = not sub_single
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word_quoted = True
            sub_at_tok_start = False
            j += 1
            continue
        if sc == '"' and not sub_single:
            sub_double = not sub_double
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word_quoted = True
            sub_at_tok_start = False
            j += 1
            continue
        if not sub_single:
            if sc == "$" and j + 1 < n:
                la = j + 1
                while la + 1 < n and s[la] == "\\" and s[la + 1] == "\n":
                    la += 2
                if la < n and s[la] == "{":
                    if la == j + 1:
                        j, ok = _skip_param_exp_span(s, j, sub_double)
                    else:
                        rel, ok = _skip_param_exp_span("$" + s[la:], 0, sub_double)
                        j = la + (rel - 1)
                    if not ok:
                        return n, False, saw_mid_pdepth_1
                    sub_at_tok_start = False
                    continue
                if la < n and s[la] == "(":
                    if la == j + 1:
                        j, ok = _skip_cmd_sub_span(s, j)
                    else:
                        rel, ok = _skip_cmd_sub_span("$" + s[la:], 0)
                        j = la + (rel - 1)
                    if not ok:
                        return n, False, saw_mid_pdepth_1
                    sub_at_tok_start = False
                    continue
            if sc == "`":
                j, ok = _skip_backtick_span(s, j)
                if not ok:
                    return n, False, saw_mid_pdepth_1
                sub_at_tok_start = False
                continue
        if not sub_single and not sub_double:
            if sub_at_tok_start and sc == "#":
                nl = s.find("\n", j)
                if nl < 0:
                    return n, False, saw_mid_pdepth_1
                j = nl + 1
                sub_at_tok_start = True
                sub_cmd_pos = True
                sub_word = []
                sub_word_quoted = False
                continue
            if sc in (" ", "\t", "\r", "\n", ";", "&", "|", "(", ")"):
                if sub_word:
                    w = "".join(sub_word)
                    handled_expect = False
                    if not (case_stack and case_stack[-1] in ("wait_subject", "wait_in", "pattern")):
                        if sub_expect_arg == "time_opts":
                            if not sub_word_quoted and w.startswith("-"):
                                sub_cmd_pos = True
                                handled_expect = True
                            else:
                                sub_expect_arg = None
                        elif sub_expect_arg == "repeat_cnt":
                            sub_expect_arg = None
                            sub_cmd_pos = True
                            handled_expect = True
                        elif sub_expect_arg == "coproc_arg":
                            sub_expect_arg = None
                            if not sub_word_quoted and w == "{" :
                                sub_cmd_pos = True
                                handled_expect = True
                    if not handled_expect:
                        if not sub_word_quoted and w == "case" and sub_word_cmd_pos:
                            case_stack.append("wait_subject")
                            sub_cmd_pos = False
                        elif case_stack and case_stack[-1] == "wait_subject":
                            case_stack[-1] = "wait_in"
                            sub_cmd_pos = False
                        elif not sub_word_quoted and w == "in" and case_stack and case_stack[-1] == "wait_in":
                            case_stack[-1] = "pattern"
                            sub_cmd_pos = False
                        elif not sub_word_quoted and w == "esac" and sub_word_cmd_pos and case_stack:
                            case_stack.pop()
                            sub_cmd_pos = False
                        elif not sub_word_quoted and w == "{":
                            sub_cmd_pos = True
                        elif not sub_word_quoted and sub_word_cmd_pos and w == "time":
                            sub_expect_arg = "time_opts"
                            sub_cmd_pos = True
                        elif not sub_word_quoted and sub_word_cmd_pos and w == "repeat":
                            sub_expect_arg = "repeat_cnt"
                            sub_cmd_pos = False
                        elif not sub_word_quoted and sub_word_cmd_pos and w == "coproc":
                            sub_expect_arg = "coproc_arg"
                            sub_cmd_pos = True
                        elif (
                            not sub_word_quoted
                            and sub_word_cmd_pos
                            and (
                                w in ("if", "then", "do", "else", "elif", "while", "until", "noglob", "nocorrect", "!")
                                or re.match(r"^\d*[<>]", w)
                            )
                        ):
                            sub_cmd_pos = True
                        elif "=" in w and sub_word_cmd_pos and w.split("=", 1)[0].rstrip("+").isidentifier():
                            sub_cmd_pos = True
                        else:
                            sub_cmd_pos = False
                    sub_word = []
                    sub_word_quoted = False
                if sc == ";" and j + 1 < n and s[j + 1] in (";", "&"):
                    if case_stack and case_stack[-1] == "body":
                        case_stack[-1] = "pattern"
                if sc in ("\n", ";", "&", "|", "("):
                    sub_cmd_pos = True
                    sub_expect_arg = None
                if sc == "(":
                    if not (case_stack and case_stack[-1] == "pattern"):
                        pdepth += 1
                elif sc == ")":
                    if case_stack and case_stack[-1] == "pattern":
                        case_stack[-1] = "body"
                        sub_cmd_pos = True
                    else:
                        pdepth -= 1
                        if pdepth == 0:
                            if is_arith_cmd and saw_mid_pdepth_1:
                                return j + 1, False, saw_mid_pdepth_1
                            return j + 1, (not case_stack), saw_mid_pdepth_1
                        if is_arith and pdepth == 1 and not (j + 1 < n and s[j + 1] == ")" and not case_stack):
                            saw_mid_pdepth_1 = True
                sub_at_tok_start = True
                j += 1
                continue
            if not sub_word:
                sub_word_cmd_pos = sub_cmd_pos
            sub_word.append(sc)
            sub_at_tok_start = False
        j += 1
    return n, False, saw_mid_pdepth_1


def _skip_cmd_sub_span(s: str, start_idx: int, is_arith_cmd: bool = False) -> tuple[int, bool]:
    """Return ``(end_idx, ok)`` for ``$(...)``, ``$((...))``, or arithmetic ``((...))`` at ``start_idx``."""
    end_idx, ok, _ = _scan_cmd_sub_span(s, start_idx, is_arith_cmd=is_arith_cmd)
    return end_idx, ok


def _advance_shell_expansion(s: str, i: int, in_double: bool) -> Optional[tuple[int, bool]]:
    """Advance past ``$(...)``, ``${...}``, or backtick span at ``s[i]``, or return None."""
    n = len(s)
    c = s[i]
    if c == "$" and i + 1 < n:
        nxt = s[i + 1]
        if nxt == "(":
            return _skip_cmd_sub_span(s, i)
        if nxt == "{":
            return _skip_param_exp_span(s, i, in_double)
    elif c == "`":
        return _skip_backtick_span(s, i)
    return None


_ARITH_PREFIX_STRIP_RE = re.compile(
    r"^(?:!+\s*|\{\s*|function\b\s+[^\s;|&(){}<>]+\s*(?:\(\s*\)\s*)?|time\b(?:\s+(?:-[a-zA-Z]+|--))*\s*|coproc\b(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*|repeat\b\s+\S+\s*|(?:if|elif|while|until|then|else|do|for)\b\s*)+"
)


def _tokenize_raw_segments_with_heredocs(cmd_line: str) -> tuple[list[tuple[str, str]], list[tuple[int, str]], bool]:
    """Split a shell command into ``(segment_text, delimiter)`` pairs, seg-indexed unquoted heredoc bodies, and error flag."""
    if not cmd_line:
        return [], [], False
    cmd_line = _strip_shell_line_continuations(cmd_line)

    segments: list[tuple[str, str]] = []
    unquoted_heredoc_bodies: list[tuple[int, str]] = []
    unterminated_heredoc = False
    pending_heredocs: list[tuple[int, str, bool, bool]] = []
    current: list[str] = []
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    at_token_start = True
    i = 0
    n = len(cmd_line)

    while i < n:
        c = cmd_line[i]
        if escape:
            current.append(c)
            escape = False
            at_token_start = False
            i += 1
            continue
        if in_ansi_c:
            current.append(c)
            if c == "\\":
                if i + 1 < n:
                    current.append(cmd_line[i + 1])
                    i += 2
                    continue
            elif c == "'":
                in_ansi_c = False
            at_token_start = False
            i += 1
            continue
        if c == "\\" and not in_single:
            escape = True
            at_token_start = False
            current.append(c)
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and cmd_line[i + 1] == "'":
            in_ansi_c = True
            at_token_start = False
            current.append("$'")
            i += 2
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and cmd_line[i + 1] == '"':
            in_double = True
            at_token_start = False
            current.append('$"')
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
            at_token_start = False
            current.append(c)
            i += 1
            continue
        if c == '"' and not in_single:
            in_double = not in_double
            at_token_start = False
            current.append(c)
            i += 1
            continue
        if not in_single:
            exp = _advance_shell_expansion(cmd_line, i, in_double)
            if exp is not None:
                end_pos, _ = exp
                current.append(cmd_line[i:end_pos])
                at_token_start = False
                i = end_pos
                continue

        if not in_single and not in_double:
            if c == "#" and at_token_start:
                while i < n and cmd_line[i] != "\n":
                    i += 1
                continue
            if c in (" ", "\t"):
                at_token_start = True
                current.append(c)
                i += 1
                continue
            if c == "(" and i + 1 < n and cmd_line[i + 1] == "(":
                cur_pref = _strip_unquoted_redirections("".join(current)).strip()
                if at_token_start or not cur_pref or _ARITH_PREFIX_STRIP_RE.sub("", cur_pref) == "":
                    end_pos, ok = _skip_cmd_sub_span(cmd_line, i, is_arith_cmd=True)
                    if ok:
                        current.append(cmd_line[i:end_pos])
                        at_token_start = False
                        i = end_pos
                        continue
            if c == "<":
                lt_count, after_lt = _count_redirect_lt(cmd_line, i)
                if lt_count >= 3:
                    current.append("<<<")
                    at_token_start = False
                    i = after_lt
                    continue
                if lt_count == 2:
                    next_i, htext, entry, hbad = _parse_heredoc_spec(cmd_line, i)
                    current.append(htext)
                    if hbad:
                        unterminated_heredoc = True
                    elif entry is not None:
                        pending_heredocs.append((len(segments), *entry))
                    at_token_start = False
                    i = next_i
                    continue
            if c == ";" and i + 2 < n and cmd_line[i + 1] == ";" and cmd_line[i + 2] == "&":
                seg = "".join(current).strip()
                segments.append((seg, ";;&"))
                current = []
                at_token_start = True
                i += 3
                continue
            if (
                (c in ("&", "|", ";") and i + 1 < n and cmd_line[i + 1] == c)
                or (c in ("|", ";") and i + 1 < n and cmd_line[i + 1] == "&")
            ):
                delim = cmd_line[i : i + 2]
                seg = "".join(current).strip()
                segments.append((seg, delim))
                current = []
                at_token_start = True
                i += 2
                continue
            if c == "&" and ((i > 0 and cmd_line[i - 1] in (">", "<")) or (i + 1 < n and cmd_line[i + 1] == ">")):
                at_token_start = False
                current.append(c)
                i += 1
                continue
            if c == "|" and i > 0 and cmd_line[i - 1] == ">":
                at_token_start = False
                current.append(c)
                i += 1
                continue
            if c in (";", "\n", "|", "&", "(", ")"):
                seg = "".join(current).strip()
                segments.append((seg, c))
                current = []
                at_token_start = True
                i += 1
                if c == "\n" and pending_heredocs:
                    i, hbodies, h_unterm = _consume_heredoc_bodies(cmd_line, i, pending_heredocs)
                    if h_unterm:
                        unterminated_heredoc = True
                    unquoted_heredoc_bodies.extend(hbodies)
                continue
        at_token_start = False
        current.append(c)
        i += 1

    tail = "".join(current).strip()
    if tail:
        segments.append((tail, ""))
    if pending_heredocs:
        unterminated_heredoc = True
        pending_heredocs.clear()
    return segments, unquoted_heredoc_bodies, unterminated_heredoc


def _tokenize_raw_segments(cmd_line: str) -> list[tuple[str, str]]:
    """Split a shell command into ``(segment_text, delimiter)`` pairs respecting quotes, comments, and heredocs."""
    return _tokenize_raw_segments_with_heredocs(cmd_line)[0]


_TIME_SHORT_VAL = "of"
_TIME_LONG_VAL = ("--output", "--format")


def _short_flag_needs_next_arg(flag: str, val_chars: str) -> bool:
    """Return True if short flag cluster ``flag`` ends with an option character consuming the next argv token."""
    if not flag.startswith("-") or flag.startswith("--") or len(flag) < 2:
        return False
    for pos, ch in enumerate(flag[1:], start=1):
        if ch in val_chars:
            return pos == len(flag) - 1
    return False


def _strip_unquoted_redirections(raw_seg: str) -> str:
    """Remove unquoted POSIX I/O redirection operators and their targets anywhere in a simple command."""
    if "<" not in raw_seg and ">" not in raw_seg:
        return raw_seg
    out: list[str] = []
    unquoted_tok_start = 0
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    i = 0
    n = len(raw_seg)
    while i < n:
        c = raw_seg[i]
        if escape:
            out.append(c)
            escape = False
            i += 1
            continue
        if in_ansi_c:
            out.append(c)
            if c == "\\":
                if i + 1 < n:
                    out.append(raw_seg[i + 1])
                    i += 2
                    continue
            elif c == "'":
                in_ansi_c = False
            i += 1
            continue
        if c == "\\" and not in_single:
            out.append(c)
            escape = True
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
            in_ansi_c = True
            out.append("$'")
            i += 2
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
            in_double = True
            out.append('$"')
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
            out.append(c)
            i += 1
            continue
        if c == '"' and not in_single:
            in_double = not in_double
            out.append(c)
            i += 1
            continue
        if not in_single:
            exp = _advance_shell_expansion(raw_seg, i, in_double)
            if exp is not None:
                end_pos, _ = exp
                out.append(raw_seg[i:end_pos])
                i = end_pos
                continue
        if not in_single and not in_double:
            if c in (" ", "\t", "\r", "\n"):
                out.append(c)
                unquoted_tok_start = len(out)
                i += 1
                continue
            if c in ("<", ">"):
                if i + 1 < n and raw_seg[i + 1] == "(":
                    out.append(c)
                    i += 1
                    continue
                prefix = "".join(out[unquoted_tok_start:])
                is_redir_prefix = bool(prefix) and (prefix.isdigit() or prefix == "&")
                if is_redir_prefix:
                    del out[unquoted_tok_start:]
                if raw_seg.startswith(("<<<", "<<-"), i):
                    op_len = 3
                elif raw_seg.startswith(("<<", "<>", "<&", ">>", ">|", ">&"), i):
                    op_len = 2
                else:
                    op_len = 1
                j = i + op_len
                while j < n and raw_seg[j] in (" ", "\t"):
                    j += 1
                if j >= n:
                    if is_redir_prefix:
                        out.append(prefix)
                    out.append(raw_seg[i:])
                    break
                t_single = False
                t_double = False
                t_ansi_c = False
                t_escape = False
                while j < n:
                    tc = raw_seg[j]
                    if t_escape:
                        t_escape = False
                        j += 1
                        continue
                    if t_ansi_c:
                        if tc == "\\":
                            j += 2 if j + 1 < n else 1
                            continue
                        if tc == "'":
                            t_ansi_c = False
                        j += 1
                        continue
                    if tc == "\\" and not t_single:
                        t_escape = True
                        j += 1
                        continue
                    if not t_single and not t_double and tc == "$" and j + 1 < n and raw_seg[j + 1] == "'":
                        t_ansi_c = True
                        j += 2
                        continue
                    if not t_single and not t_double and tc == "$" and j + 1 < n and raw_seg[j + 1] == '"':
                        t_double = True
                        j += 2
                        continue
                    if tc == "'" and not t_double:
                        t_single = not t_single
                        j += 1
                        continue
                    if tc == '"' and not t_single:
                        t_double = not t_double
                        j += 1
                        continue
                    if not t_single:
                        t_exp = _advance_shell_expansion(raw_seg, j, t_double)
                        if t_exp is not None:
                            j = t_exp[0]
                            continue
                    if not t_single and not t_double:
                        if tc in (" ", "\t", "\r", "\n", "<", ">", "(", ")", ";", "|", "&"):
                            break
                    j += 1
                if out and out[-1] not in (" ", "\t", "\r", "\n"):
                    out.append(" ")
                unquoted_tok_start = len(out)
                i = j
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _split_env_split_string(raw_val: str) -> tuple[list[str], Optional[str]]:
    """Tokenize BSD/GNU ``env -S`` split-string honoring ``\\_``; fail closed on dynamic ``$`` or unsupported escapes."""
    args: list[str] = []
    buf: list[str] = []
    has_tok = False
    in_single = False
    in_double = False
    i = 0
    n = len(raw_val)
    escape_map = {
        "t": "\t",
        "n": "\n",
        "r": "\r",
        "f": "\f",
        "v": "\v",
        "\\": "\\",
        '"': '"',
        "'": "'",
        "#": "#",
        "$": "$",
    }
    while i < n:
        c = raw_val[i]
        if in_single:
            if c == "\\":
                if i + 1 >= n:
                    return [], "Blocked unterminated escape inside 'env -S' split-string."
                nxt = raw_val[i + 1]
                if nxt == "_":
                    buf.append(" ")
                elif nxt in ("'", "\\"):
                    buf.append(nxt)
                else:
                    return [], f"Blocked unsupported escape '\\{nxt}' inside 'env -S' split-string."
                has_tok = True
                i += 2
                continue
            if c == "'":
                in_single = False
                i += 1
                continue
            if c in ("$", "`"):
                return [], "Blocked dynamic expansion inside 'env -S' split-string."
            buf.append(c)
            has_tok = True
            i += 1
            continue
        if c == "\\":
            if i + 1 >= n:
                return [], "Blocked unterminated escape inside 'env -S' split-string."
            nxt = raw_val[i + 1]
            if nxt == "c":
                break
            if nxt == "_":
                if in_double:
                    buf.append(" ")
                    has_tok = True
                else:
                    if has_tok:
                        args.append("".join(buf))
                        buf = []
                        has_tok = False
                i += 2
                continue
            if nxt in escape_map:
                if not in_double and nxt in ("t", "n", "r", "f", "v"):
                    if has_tok:
                        args.append("".join(buf))
                        buf = []
                        has_tok = False
                else:
                    buf.append(escape_map[nxt])
                    has_tok = True
                i += 2
                continue
            return [], f"Blocked unsupported escape '\\{nxt}' inside 'env -S' split-string."
        if c in ("$", "`"):
            return [], "Blocked dynamic expansion inside 'env -S' split-string."
        if not in_double and c == "'":
            in_single = True
            has_tok = True
            i += 1
            continue
        if c == '"':
            in_double = not in_double
            has_tok = True
            i += 1
            continue
        if not in_double:
            if c == "#" and not has_tok:
                break
            if c in (" ", "\t", "\n", "\r", "\f", "\v"):
                if has_tok:
                    args.append("".join(buf))
                    buf = []
                    has_tok = False
                i += 1
                continue
        buf.append(c)
        has_tok = True
        i += 1
    if in_single or in_double:
        return [], "Blocked unclosed quote inside 'env -S' split-string."
    if has_tok:
        args.append("".join(buf))
    return args, None


_RawWord = tuple[str, bool, bool, bool, bool, bool]
_CmdInfo = tuple[str, bool, bool, bool, bool]
_GitEnvDirs = tuple[Optional[str], Optional[str], Optional[str]]


def _parse_segment_wrappers(
    raw_words: list[_RawWord],
) -> tuple[list[_RawWord], Optional[str], Optional[_CmdInfo], list[str], bool, _GitEnvDirs]:
    """Canonical single-pass wrapper walker for assignments, keywords, ``env``/``sudo``/``time``/``nice``/``command``/``exec``/``nohup``/``builtin``."""
    for w_tok, _, _, _, _, _ in raw_words:
        if "\x00" in w_tok:
            return [], "Blocked NUL byte inside ANSI-C literal.", None, [], True, (None, None, None)

    words = list(raw_words)
    idx = 0
    saw_assignment = False
    splices = 0
    wrapper_ansi_c = False
    dir_cmd_portable = True
    wrapper_chdirs: list[str] = []
    git_dir_val: Optional[str] = None
    git_common_val: Optional[str] = None
    git_work_tree_val: Optional[str] = None

    def _check_env_kv(ekey: str, eval_str: str, has_exp: bool) -> Optional[str]:
        nonlocal git_dir_val, git_common_val, git_work_tree_val
        if _is_blocked_git_env_key(ekey):
            return f"Blocked '{ekey}' GIT_CONFIG environment config override."
        if _is_blocked_shell_env_key(ekey):
            return f"Blocked '{ekey}' shell startup/trace environment override."
        if ekey == "GIT_DIR":
            git_dir_val = "$" if has_exp else eval_str
        elif ekey == "GIT_COMMON_DIR":
            git_common_val = "$" if has_exp else eval_str
        elif ekey == "GIT_WORK_TREE":
            git_work_tree_val = "$" if has_exp else eval_str
        return None

    def _record_chdir(raw_dir: str, d_exp: bool, d_ansi: bool) -> Optional[str]:
        if d_exp or d_ansi:
            return "Blocked dynamic directory override in command wrapper."
        wrapper_chdirs.append(raw_dir)
        return None

    SUDO_SHORT_VAL = "ughpDUCTRrt"
    SUDO_LONG_VAL = (
        "--user",
        "--group",
        "--host",
        "--prompt",
        "--chdir",
        "--other-user",
        "--close-from",
        "--command-timeout",
        "--chroot",
        "--role",
        "--type",
    )

    while idx < len(words):
        tok, was_quoted, lhs_quoted, has_exp, has_ansi_c, has_glob = words[idx]
        if not lhs_quoted and "=" in tok and tok.split("=", 1)[0].rstrip("+").isidentifier():
            ekey, eval_str = tok.split("=", 1)
            ekey = ekey.strip().rstrip("+")
            err = _check_env_kv(ekey, eval_str, has_exp)
            if err:
                return [], err, None, wrapper_chdirs, dir_cmd_portable, (git_dir_val, git_common_val, git_work_tree_val)
            saw_assignment = True
            idx += 1
            continue
        if not was_quoted and not saw_assignment and tok in ("{", "!", "then", "do", "else", "elif", "if", "while", "until"):
            idx += 1
            continue
        if tok in ("noglob", "nocorrect", "-"):
            dir_cmd_portable = False
            idx += 1
            continue
        if not was_quoted and tok == "repeat":
            dir_cmd_portable = False
            idx += 2 if idx + 1 < len(words) else 1
            continue
        if not lhs_quoted and tok.startswith("=") and len(tok) > 1 and not tok[1:].startswith("="):
            words[idx] = (tok[1:], was_quoted, lhs_quoted, has_exp, has_ansi_c, has_glob)
            continue
        if not was_quoted and not saw_assignment and tok == "function":
            probe = idx + 1
            if probe < len(words) and words[probe][0] not in ("{", "(", "()"):
                probe += 1
            while probe < len(words) and words[probe][0] in ("(", ")", "()"):
                probe += 1
            if probe < len(words) and words[probe][0] == "{":
                idx = probe + 1
                continue
            if probe >= len(words):
                idx = probe
                continue
        if not was_quoted and not saw_assignment and tok == "coproc":
            idx += 1
            if idx < len(words) and words[idx][0] == "{":
                idx += 1
            elif idx + 1 < len(words) and words[idx + 1][0] == "{":
                idx += 2
            continue
        base = os.path.basename(tok)
        if base == "time":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            idx += 1
            while idx < len(words) and words[idx][0].startswith("-"):
                ttok, _, _, _, _, tglob = words[idx]
                if tglob:
                    return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{ttok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                if ttok == "--":
                    idx += 1
                    break
                if ttok in _TIME_LONG_VAL or _short_flag_needs_next_arg(ttok, _TIME_SHORT_VAL):
                    idx += 2
                else:
                    idx += 1
            continue
        if base == "nice":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            idx += 1
            while idx < len(words) and words[idx][0].startswith("-"):
                ntok, _, _, _, _, nglob = words[idx]
                if nglob:
                    return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{ntok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                if ntok == "--":
                    idx += 1
                    break
                if ntok == "--adjustment" or _short_flag_needs_next_arg(ntok, "n"):
                    idx += 2
                else:
                    idx += 1
            continue
        if base in ("builtin", "nohup"):
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            idx += 1
            if idx < len(words) and words[idx][0] == "--":
                idx += 1
            continue
        if base == "exec":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            idx += 1
            while idx < len(words) and words[idx][0].startswith("-"):
                xtok, _, _, _, _, xglob = words[idx]
                if xglob:
                    return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{xtok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                if xtok == "--":
                    idx += 1
                    break
                idx += 2 if _short_flag_needs_next_arg(xtok, "a") else 1
            continue
        if base == "command":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            probe_idx = idx + 1
            is_query = False
            while probe_idx < len(words) and words[probe_idx][0].startswith("-"):
                ctok, _, _, _, _, cglob = words[probe_idx]
                if cglob:
                    return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{ctok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                if ctok == "--":
                    probe_idx += 1
                    break
                if not ctok.startswith("--") and ("v" in ctok[1:] or "V" in ctok[1:]):
                    is_query = True
                    break
                probe_idx += 1
            if is_query:
                cmd_info: _CmdInfo = (tok, was_quoted, has_exp, (has_ansi_c or wrapper_ansi_c), has_glob)
                return words[idx:], None, cmd_info, wrapper_chdirs, dir_cmd_portable, (git_dir_val, git_common_val, git_work_tree_val)
            idx = probe_idx
            continue
        if base == "sudo":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            sudo_shell_mode = False
            sudo_end_opts = False
            idx += 1
            while idx < len(words):
                stok, _, _, shas_exp, shas_ansi, shas_glob = words[idx]
                if not stok.startswith("-") and "=" in stok:
                    s_ekey, s_eval = stok.split("=", 1)
                    s_clean = s_ekey.strip().rstrip("+")
                    if s_clean and "/" not in s_clean:
                        err = _check_env_kv(s_clean, s_eval, shas_exp)
                        if err:
                            return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        idx += 1
                        continue
                if sudo_end_opts or not stok.startswith("-"):
                    break
                if shas_glob:
                    return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{stok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                if stok == "--":
                    sudo_end_opts = True
                    idx += 1
                    continue
                if stok in ("--shell", "--login"):
                    sudo_shell_mode = True
                    idx += 1
                    continue
                if stok.startswith("--chdir="):
                    err = _record_chdir(stok[len("--chdir=") :], shas_exp, shas_ansi)
                    if err:
                        return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                    idx += 1
                    continue
                if stok in ("-D", "--chdir"):
                    if idx + 1 < len(words):
                        d_tok, _, _, d_exp, d_ansi, _ = words[idx + 1]
                        err = _record_chdir(d_tok, d_exp, d_ansi)
                        if err:
                            return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                    idx += 2
                    continue
                if stok in SUDO_LONG_VAL:
                    idx += 2
                    continue
                if stok.startswith("--"):
                    idx += 1
                    continue
                step = 1
                for pos, ch in enumerate(stok[1:]):
                    rem = stok[1 + pos + 1 :]
                    if ch == "D":
                        if rem:
                            err = _record_chdir(rem, shas_exp, shas_ansi)
                        elif idx + 1 < len(words):
                            d_tok, _, _, d_exp, d_ansi, _ = words[idx + 1]
                            err = _record_chdir(d_tok, d_exp, d_ansi)
                            step = 2
                        else:
                            err = None
                        if err:
                            return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        break
                    if ch in ("s", "i"):
                        sudo_shell_mode = True
                    elif ch in SUDO_SHORT_VAL:
                        if not rem:
                            step = 2
                        break
                idx += step
            if sudo_shell_mode:
                tail = words[idx:]
                if not tail:
                    rem_words: list[_RawWord] = [("bash", False, False, False, False, False)]
                else:
                    joined = " ".join(w[0] for w in tail)
                    rem_words = [
                        ("bash", False, False, False, False, False),
                        ("-c", False, False, False, False, False),
                        (joined, True, False, any(w[3] for w in tail), any(w[4] for w in tail), any(w[5] for w in tail)),
                    ]
                w0 = rem_words[0]
                cmd_info = (w0[0], w0[1], w0[3], (w0[4] or wrapper_ansi_c), w0[5])
                return rem_words, None, cmd_info, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
            continue
        if base == "env":
            dir_cmd_portable = False
            wrapper_ansi_c = wrapper_ansi_c or has_ansi_c
            env_end_opts = False
            idx += 1
            while idx < len(words):
                etok, _, _, ehas_exp, ehas_ansi, ehas_glob = words[idx]
                if not env_end_opts:
                    if ehas_glob and etok.startswith("-"):
                        return [], f"Blocked unexpanded glob or brace expansion in wrapper option '{etok}'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                    if etok == "--":
                        env_end_opts = True
                        idx += 1
                        continue
                    if etok == "--split-string" or etok.startswith("--split-string="):
                        if splices >= 4:
                            return [], "Blocked 'env -S' exceeding max recursive split-string depth (4).", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        del_end = idx + 1
                        if etok == "--split-string":
                            if idx + 1 >= len(words):
                                idx += 1
                                continue
                            val_tok, _, _, val_exp, val_ansi, val_glob = words[idx + 1]
                            if val_exp or val_ansi:
                                cmd_info = (val_tok, False, val_exp, (val_ansi or wrapper_ansi_c), val_glob)
                                return words[idx:], None, cmd_info, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                            raw_val = val_tok
                            del_end = idx + 2
                        else:
                            if ehas_exp or ehas_ansi:
                                cmd_info = (etok, False, ehas_exp, (ehas_ansi or wrapper_ansi_c), ehas_glob)
                                return words[idx:], None, cmd_info, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                            raw_val = etok[len("--split-string=") :]
                        split_args, split_err = _split_env_split_string(raw_val)
                        if split_err:
                            return [], split_err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        words[idx:del_end] = [
                            (arg, True, False, ("$" in arg or "`" in arg), False, False) for arg in split_args
                        ]
                        splices += 1
                        continue
                    if etok.startswith("--chdir="):
                        err = _record_chdir(etok[len("--chdir=") :], ehas_exp, ehas_ansi)
                        if err:
                            return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        idx += 1
                        continue
                    if etok in ("-C", "--chdir"):
                        if idx + 1 < len(words):
                            d_tok, _, _, d_exp, d_ansi, _ = words[idx + 1]
                            err = _record_chdir(d_tok, d_exp, d_ansi)
                            if err:
                                return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                        idx += 2
                        continue
                    if etok in ("--unset", "--argv0"):
                        idx += 2
                        continue
                    if etok.startswith("--"):
                        idx += 1
                        continue
                    if etok == "-":
                        idx += 1
                        continue
                    if etok.startswith("-") and len(etok) > 1:
                        step = 1
                        spliced = False
                        for pos, ch in enumerate(etok[1:]):
                            rem = etok[1 + pos + 1 :]
                            if ch == "S":
                                if splices >= 4:
                                    return [], "Blocked 'env -S' exceeding max recursive split-string depth (4).", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                                del_end = idx + 1
                                if rem:
                                    if ehas_exp or ehas_ansi:
                                        cmd_info = (etok, False, ehas_exp, (ehas_ansi or wrapper_ansi_c), ehas_glob)
                                        return words[idx:], None, cmd_info, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                                    raw_val = rem
                                elif idx + 1 < len(words):
                                    val_tok, _, _, val_exp, val_ansi, val_glob = words[idx + 1]
                                    if val_exp or val_ansi:
                                        cmd_info = (val_tok, False, val_exp, (val_ansi or wrapper_ansi_c), val_glob)
                                        return words[idx:], None, cmd_info, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                                    raw_val = val_tok
                                    del_end = idx + 2
                                else:
                                    break
                                split_args, split_err = _split_env_split_string(raw_val)
                                if split_err:
                                    return [], split_err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                                words[idx:del_end] = [
                                    (arg, True, False, ("$" in arg or "`" in arg), False, False) for arg in split_args
                                ]
                                splices += 1
                                spliced = True
                                break
                            if ch == "C":
                                if rem:
                                    err = _record_chdir(rem, ehas_exp, ehas_ansi)
                                elif idx + 1 < len(words):
                                    d_tok, _, _, d_exp, d_ansi, _ = words[idx + 1]
                                    err = _record_chdir(d_tok, d_exp, d_ansi)
                                    step = 2
                                else:
                                    err = None
                                if err:
                                    return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                                break
                            if ch in ("u", "P", "a"):
                                if not rem:
                                    step = 2
                                break
                        if spliced:
                            continue
                        idx += step
                        continue
                if "=" in etok:
                    ekey, eval_str = etok.split("=", 1)
                    if not ekey.strip():
                        return [], "Blocked malformed empty-key assignment in 'env'.", None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                    err = _check_env_kv(ekey.strip(), eval_str, ehas_exp)
                    if err:
                        return [], err, None, wrapper_chdirs, False, (git_dir_val, git_common_val, git_work_tree_val)
                    idx += 1
                    continue
                break
            continue
        cmd_info = (tok, was_quoted, has_exp, (has_ansi_c or wrapper_ansi_c), has_glob)
        return words[idx:], None, cmd_info, wrapper_chdirs, dir_cmd_portable, (git_dir_val, git_common_val, git_work_tree_val)

    return [], None, None, wrapper_chdirs, dir_cmd_portable, (git_dir_val, git_common_val, git_work_tree_val)


def _strip_tokens_wrappers(tokens: list[str]) -> list[str]:
    """Strip leading assignments, keywords, and ``env``/``sudo``/``nice``/``builtin``/``command``/``exec``/``nohup``/``time`` wrappers."""
    if not tokens:
        return []
    raw_words: list[_RawWord] = [(t, False, False, "$" in t or "`" in t, False, False) for t in tokens]
    rem, err, _, _, _, _ = _parse_segment_wrappers(raw_words)
    return [] if err else [w[0] for w in rem]


def _strip_segment_wrappers(seg: str) -> list[str]:
    """Tokenize a single shell segment with shell-aware quoting/expansions and strip wrappers."""
    if not seg:
        return []
    raw_words = _scan_words_with_expansion(_strip_unquoted_redirections(seg))
    rem, err, _, _, _, _ = _parse_segment_wrappers(raw_words)
    return [] if err else [w[0] for w in rem]


def parse_command_segments(cmd_line: str) -> list[list[str]]:
    """Split a shell command string into argv token segments respecting quotes and wrappers."""
    result: list[list[str]] = []
    for seg, _ in _tokenize_raw_segments(cmd_line):
        cleaned = _strip_segment_wrappers(seg)
        if cleaned:
            result.append(cleaned)
    return result


def _resolve_dir_arg(base: Path, raw_dir: str, physical: bool = False) -> Path:
    """Resolve a path argument relative to ``base``, honoring physical symlink resolution only when ``physical=True``."""
    expanded = os.path.expanduser(raw_dir)
    if physical:
        base_str = str(base)
        if not os.path.isabs(expanded):
            try:
                base_str = os.path.realpath(base_str)
            except OSError:
                pass
        joined = expanded if os.path.isabs(expanded) else os.path.join(base_str, expanded)
        if os.path.exists(joined):
            try:
                return Path(os.path.realpath(joined))
            except OSError:
                pass
        return Path(os.path.normpath(joined))
    joined = expanded if os.path.isabs(expanded) else os.path.join(str(base), expanded)
    return Path(os.path.normpath(joined))


def _apply_cd_segment_checked(tokens: list[str], current_cwd: Path, prev_cwd: Path) -> tuple[Path, Path, bool]:
    """Compute ``(next_cwd, prev_cwd, portable)`` for a ``cd`` segment conservatively across bash/zsh."""
    idx = 1
    saw_double_dash = False
    physical = False
    portable = True
    pos_args: list[str] = []
    while idx < len(tokens):
        tok = tokens[idx]
        if not saw_double_dash and tok == "--":
            saw_double_dash = True
            idx += 1
            continue
        if not saw_double_dash and tok.startswith("-") and tok != "-":
            if all(ch in "LP" for ch in tok[1:]):
                physical = tok[-1] == "P"
            else:
                portable = False
            idx += 1
            continue
        pos_args.append(tok)
        idx += 1

    if len(pos_args) > 1:
        portable = False
    target = pos_args[0] if pos_args else ""

    if not target or target == "~":
        nxt = Path.home()
    elif target == "-":
        nxt = prev_cwd
    else:
        nxt = _resolve_dir_arg(current_cwd, target, physical=physical)
    return nxt, current_cwd, portable


def _apply_cd_segment(tokens: list[str], current_cwd: Path, prev_cwd: Path) -> tuple[Path, Path]:
    """Compute next ``(current_cwd, prev_cwd)`` after a ``cd`` command segment."""
    nxt, prev, _ = _apply_cd_segment_checked(tokens, current_cwd, prev_cwd)
    return nxt, prev


_CONTROL_KEYWORD_RE = re.compile(r"^\s*(?:(?:if|then|else|elif|while|until|do)\b|[!{](?:\s|$))")


def _dedup_paths(paths: list[Path]) -> list[Path]:
    """Return ``paths`` preserving order with duplicate string paths removed."""
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        k = str(p)
        if k not in seen:
            seen.add(k)
            out.append(p)
    return out


def iter_command_segments_with_cwd(cmd_line: str, initial_cwd: Path) -> list[tuple[list[str], Path]]:
    """Parse command segments while tracking left-to-right ``cd`` and subshell ``(...)`` state."""
    try:
        current_cwd = Path(os.path.realpath(str(initial_cwd)))
    except OSError:
        current_cwd = initial_cwd
    prev_cwd = current_cwd
    cwd_stack: list[tuple[Path, Path]] = []
    out: list[tuple[list[str], Path]] = []

    for raw_seg, delim in _tokenize_raw_segments(cmd_line):
        cleaned = _strip_segment_wrappers(raw_seg)
        if cleaned:
            out.append((cleaned, current_cwd))
            if cleaned[0] == "cd" and delim not in ("|", "|&", "&"):
                current_cwd, prev_cwd = _apply_cd_segment(cleaned, current_cwd, prev_cwd)

        if delim == "(":
            cwd_stack.append((current_cwd, prev_cwd))
        elif delim == ")" and cwd_stack:
            current_cwd, prev_cwd = cwd_stack.pop()

    return out


def _apply_pushd_popd_segment(
    tokens: list[str], current_cwd: Path, prev_cwd: Path, dir_stack: list[Path]
) -> tuple[Path, Path, bool]:
    """Compute ``(next_cwd, prev_cwd, portable)`` for a ``pushd`` or ``popd`` segment, mutating ``dir_stack``."""
    if not tokens:
        return current_cwd, prev_cwd, False
    cmd = tokens[0]
    saw_double_dash = False
    no_cd = False
    portable = True
    pos_args: list[str] = []
    for tok in tokens[1:]:
        if not saw_double_dash and tok == "--":
            saw_double_dash = True
            continue
        if not saw_double_dash and tok == "-n":
            no_cd = True
            continue
        if not saw_double_dash and re.match(r"^[+-]\d+$", tok):
            portable = False
            continue
        if not saw_double_dash and tok.startswith("-") and tok != "-":
            portable = False
            continue
        pos_args.append(tok)

    if no_cd or len(pos_args) > 1:
        portable = False

    if cmd == "pushd":
        if no_cd:
            if pos_args:
                target = pos_args[0]
                nxt = Path.home() if target == "~" else (prev_cwd if target == "-" else _resolve_dir_arg(current_cwd, target))
                dir_stack.append(nxt)
            return current_cwd, prev_cwd, False
        if pos_args:
            target = pos_args[0]
            if target == "~":
                nxt = Path.home()
            elif target == "-":
                nxt = prev_cwd
            else:
                nxt = _resolve_dir_arg(current_cwd, target)
            dir_stack.append(current_cwd)
            return nxt, current_cwd, portable
        if dir_stack:
            nxt = dir_stack.pop()
            dir_stack.append(current_cwd)
            return nxt, current_cwd, portable
        return current_cwd, prev_cwd, False

    if cmd == "popd":
        if no_cd:
            if dir_stack:
                dir_stack.pop()
            return current_cwd, prev_cwd, False
        if pos_args:
            return current_cwd, prev_cwd, False
        if dir_stack:
            nxt = dir_stack.pop()
            return nxt, current_cwd, portable
        return current_cwd, prev_cwd, False

    return current_cwd, prev_cwd, False


def _iter_command_segments_with_possible_cwds_detailed(
    cmd_line: str,
    initial_cwd: Path,
    pre_tokenized: Optional[tuple[list[tuple[str, str]], list[tuple[int, str]]]] = None,
) -> list[
    tuple[
        list[str],
        list[Path],
        str,
        str,
        bool,
        bool,
        list[str],
        list[_RawWord],
        Optional[str],
        Optional[_CmdInfo],
        _GitEnvDirs,
        list[_RawWord],
    ]
]:
    """Parse command segments once, returning tokens, cwds, control flags, heredocs, pre-scanned words, and wrapper metadata."""
    try:
        init_real = Path(os.path.realpath(str(initial_cwd)))
    except OSError:
        init_real = initial_cwd
    possible_states: list[tuple[Path, Path, tuple[Path, ...]]] = [(init_real, init_real, ())]
    pipeline_entry: list[tuple[Path, Path, tuple[Path, ...]]] = list(possible_states)
    pipeline_uncertain = False
    pipeline_changed_dir = False
    control_depth = 0
    case_stack: list[bool] = []
    piped_group_stack: list[bool] = []
    active_cdpath: list[str] = []
    cdpath_uncertain = False
    active_git_dir: Optional[str] = None
    active_git_common: Optional[str] = None
    active_work_tree: Optional[str] = None
    cwd_stack: list[
        tuple[
            list[tuple[Path, Path, tuple[Path, ...]]],
            list[tuple[Path, Path, tuple[Path, ...]]],
            bool,
            bool,
            int,
            list[bool],
        ]
    ] = []
    prev_delim = ""
    out: list[
        tuple[
            list[str],
            list[Path],
            str,
            str,
            bool,
            bool,
            list[str],
            list[_RawWord],
            Optional[str],
            Optional[_CmdInfo],
            _GitEnvDirs,
            list[_RawWord],
        ]
    ] = []

    def _dedup_states(
        states: list[tuple[Path, Path, tuple[Path, ...]]]
    ) -> list[tuple[Path, Path, tuple[Path, ...]]]:
        seen: set[tuple[str, str, tuple[str, ...]]] = set()
        res: list[tuple[Path, Path, tuple[Path, ...]]] = []
        for cw, pw, st in states:
            key = (str(cw), str(pw), tuple(str(p) for p in st))
            if key not in seen:
                seen.add(key)
                res.append((cw, pw, st))
        return res

    if pre_tokenized is not None:
        raw_segments, unquoted_heredocs = pre_tokenized
    else:
        raw_segments, unquoted_heredocs, _ = _tokenize_raw_segments_with_heredocs(cmd_line)
    heredocs_by_seg: dict[int, list[str]] = {}
    for h_seg_idx, h_body in unquoted_heredocs:
        heredocs_by_seg.setdefault(h_seg_idx, []).append(h_body)

    for seg_idx, (raw_seg, delim) in enumerate(raw_segments):
        seg_heredocs = heredocs_by_seg.get(seg_idx, [])
        is_cond = bool(_CONTROL_KEYWORD_RE.match(raw_seg))
        raw_words = _scan_words_with_expansion(_strip_unquoted_redirections(raw_seg))
        wi = 0
        while wi < len(raw_words):
            w, was_quoted = raw_words[wi][0], raw_words[wi][1]
            if was_quoted:
                break
            if w == "time":
                wi += 1
                while wi < len(raw_words) and raw_words[wi][0].startswith("-"):
                    ttok = raw_words[wi][0]
                    if ttok == "--":
                        wi += 1
                        break
                    if ttok in _TIME_LONG_VAL or _short_flag_needs_next_arg(ttok, _TIME_SHORT_VAL):
                        wi += 2
                    else:
                        wi += 1
                continue
            if w == "function" and wi + 1 < len(raw_words):
                wi += 2
                while wi < len(raw_words) and raw_words[wi][0] in ("(", ")", "()"):
                    wi += 1
                continue
            if w == "coproc":
                wi += 1
                if wi + 1 < len(raw_words) and raw_words[wi + 1][0] == "{":
                    wi += 1
                continue
            if w in ("if", "while", "until", "for", "select", "{"):
                control_depth += 1
                piped_group_stack.append(prev_delim in ("|", "|&"))
                wi += 1
            elif w == "case":
                control_depth += 1
                case_stack.append(True)
                piped_group_stack.append(prev_delim in ("|", "|&"))
                wi += 1
            elif w in ("fi", "done", "}"):
                control_depth = max(0, control_depth - 1)
                if piped_group_stack:
                    piped_group_stack.pop()
                wi += 1
            elif w == "esac":
                control_depth = max(0, control_depth - 1)
                if case_stack:
                    case_stack.pop()
                if piped_group_stack:
                    piped_group_stack.pop()
                wi += 1
            elif w in ("then", "do", "else", "elif", "!"):
                wi += 1
            else:
                break

        rem_words, wrapper_err, cmd_info, wrapper_chdirs, cd_wrapper_portable, seg_git_dirs = _parse_segment_wrappers(raw_words)
        cleaned = [] if wrapper_err else [w[0] for w in rem_words]
        dir_cmd = cleaned[0] if cleaned and cleaned[0] in ("cd", "pushd", "popd") else ""
        if prev_delim not in ("&&", "||"):
            pipeline_entry = list(possible_states)
            pipeline_uncertain = False
            pipeline_changed_dir = False

        in_cond_block = (control_depth > 0) or is_cond or (len(cwd_stack) > 0) or (delim == ")")
        in_piped_group = any(piped_group_stack)
        # Track CDPATH and GIT_DIR/GIT_WORK_TREE overrides from leading assignments or export/declare/readonly
        seg_cdpath: Optional[list[str]] = None
        for r_tok, _, r_lhs_q, r_has_exp, r_has_ansi, _ in raw_words:
            if not r_lhs_q and "=" in r_tok:
                r_key, r_val = r_tok.split("=", 1)
                r_base = r_key.rstrip("+")
                if r_base == "CDPATH":
                    if r_has_exp or r_has_ansi:
                        cdpath_uncertain = True
                    else:
                        parts = r_val.split(":")
                        active_cdpath = (active_cdpath + parts) if r_key.endswith("+") else parts
                        cdpath_uncertain = False
                        seg_cdpath = active_cdpath
                    continue
                if r_base in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE"):
                    continue
            break
        if cleaned and cleaned[0] in ("export", "declare", "typeset", "readonly", "local"):
            for tok in cleaned[1:]:
                if "=" in tok:
                    k_raw, v_raw = tok.split("=", 1)
                    k_base = k_raw.strip().rstrip("+").split("[", 1)[0].strip()
                    if k_base == "CDPATH":
                        parts = v_raw.split(":")
                        active_cdpath = (active_cdpath + parts) if k_raw.strip().endswith("+") else parts
                        if "$" in tok:
                            cdpath_uncertain = True
                    elif k_base == "GIT_DIR":
                        active_git_dir = "$" if "$" in v_raw else v_raw
                    elif k_base == "GIT_COMMON_DIR":
                        active_git_common = "$" if "$" in v_raw else v_raw
                    elif k_base == "GIT_WORK_TREE":
                        active_work_tree = "$" if "$" in v_raw else v_raw
                elif not tok.startswith("-"):
                    k_bare = tok.split("[", 1)[0].strip()
                    if k_bare == "GIT_DIR" and active_git_dir is None:
                        active_git_dir = "$"
                    elif k_bare == "GIT_COMMON_DIR" and active_git_common is None:
                        active_git_common = "$"
                    elif k_bare == "GIT_WORK_TREE" and active_work_tree is None:
                        active_work_tree = "$"
        elif cleaned and cleaned[0] in ("printf", "read", "for", "select", "mapfile", "readarray"):
            taint_vars = [t.split("=", 1)[0].split("[", 1)[0].strip() for t in cleaned[1:] if not t.startswith("-")]
            for tv in taint_vars:
                if tv == "GIT_DIR":
                    active_git_dir = "$"
                elif tv == "GIT_COMMON_DIR":
                    active_git_common = "$"
                elif tv == "GIT_WORK_TREE":
                    active_work_tree = "$"

        eff_git_dirs: _GitEnvDirs = (
            seg_git_dirs[0] if seg_git_dirs[0] is not None else active_git_dir,
            seg_git_dirs[1] if seg_git_dirs[1] is not None else active_git_common,
            seg_git_dirs[2] if seg_git_dirs[2] is not None else active_work_tree,
        )
        # Bare assignment without command persists active_git_* across segments
        if not cleaned and not wrapper_err:
            if seg_git_dirs[0] is not None:
                active_git_dir = seg_git_dirs[0]
            if seg_git_dirs[1] is not None:
                active_git_common = seg_git_dirs[1]
            if seg_git_dirs[2] is not None:
                active_work_tree = seg_git_dirs[2]

        if wrapper_chdirs:
            seg_base_cwds: list[Path] = []
            for cw, _, _ in possible_states:
                cur_cw = cw
                for wdir in wrapper_chdirs:
                    cur_cw = _resolve_dir_arg(cur_cw, wdir, physical=True)
                seg_base_cwds.append(cur_cw)
            seg_cwds = _dedup_paths(seg_base_cwds)
        else:
            seg_cwds = _dedup_paths([cw for cw, _, _ in possible_states])

        if cleaned:
            out.append(
                (
                    cleaned,
                    seg_cwds,
                    delim,
                    raw_seg,
                    in_cond_block,
                    in_piped_group,
                    seg_heredocs,
                    raw_words,
                    wrapper_err,
                    cmd_info,
                    eff_git_dirs,
                    rem_words,
                )
            )
            if dir_cmd and cleaned[0] == dir_cmd and delim not in ("|", "|&", "&"):
                valid_next: list[tuple[Path, Path, tuple[Path, ...]]] = []
                all_guaranteed = cd_wrapper_portable
                has_stack_rot = dir_cmd in ("pushd", "popd") and any(re.match(r"^[+-]\d+$", t) for t in cleaned[1:])
                eff_cdpath = seg_cdpath if seg_cdpath is not None else active_cdpath
                for cw, pw, st in possible_states:
                    if dir_cmd == "cd":
                        nxt, new_prev, portable = _apply_cd_segment_checked(cleaned, cw, pw)
                        new_st = st
                        valid_next.append((nxt, new_prev, new_st))
                        cd_pos = [t for t in cleaned[1:] if t != "--" and not (t.startswith("-") and t != "-")]
                        if eff_cdpath and len(cd_pos) == 1:
                            cd_tgt = cd_pos[0]
                            if not os.path.isabs(cd_tgt) and not cd_tgt.startswith((".", "~", "-")):
                                for cp_entry in eff_cdpath:
                                    base_cp = cw if not cp_entry else _resolve_dir_arg(cw, cp_entry)
                                    valid_next.append((_resolve_dir_arg(base_cp, cd_tgt), cw, new_st))
                                all_guaranteed = False
                        if cdpath_uncertain:
                            all_guaranteed = False
                    else:
                        st_list = list(st)
                        nxt, new_prev, portable = _apply_pushd_popd_segment(cleaned, cw, pw, st_list)
                        new_st = tuple(st_list)
                        valid_next.append((nxt, new_prev, new_st))
                        if has_stack_rot and st:
                            for s_idx, stack_dir in enumerate(st):
                                rot_stack = tuple(st[:s_idx] + (cw,) + st[s_idx + 1 :])
                                valid_next.append((stack_dir, cw, rot_stack))
                            all_guaranteed = False
                    if not portable or not nxt.is_dir():
                        all_guaranteed = False
                if prev_delim in ("|", "|&"):
                    pipeline_uncertain = True
                    possible_states = _dedup_states(possible_states + valid_next)
                else:
                    can_replace = (
                        (control_depth == 0)
                        and (not is_cond)
                        and (prev_delim not in ("||", "|", "|&"))
                        and (not pipeline_uncertain)
                        and all_guaranteed
                        and ((delim == "&&") or (prev_delim != "&&" and not pipeline_changed_dir))
                    )
                    if can_replace:
                        possible_states = _dedup_states(valid_next)
                        pipeline_changed_dir = True
                    else:
                        pipeline_uncertain = True
                        possible_states = _dedup_states(possible_states + valid_next)
        elif raw_seg.strip() or seg_heredocs or wrapper_err:
            out.append(
                (
                    [],
                    seg_cwds,
                    delim,
                    raw_seg,
                    in_cond_block,
                    in_piped_group,
                    seg_heredocs,
                    raw_words,
                    wrapper_err,
                    cmd_info,
                    eff_git_dirs,
                    rem_words,
                )
            )

        if delim != "&&" and (pipeline_uncertain or (prev_delim == "&&" and pipeline_changed_dir)):
            possible_states = _dedup_states(possible_states + pipeline_entry)

        if delim in (";;", ";&", ";;&") and case_stack:
            case_stack[-1] = True
        elif delim == "(":
            if not (case_stack and case_stack[-1]):
                piped_group_stack.append(prev_delim in ("|", "|&"))
                cwd_stack.append(
                    (
                        list(possible_states),
                        list(pipeline_entry),
                        pipeline_uncertain,
                        pipeline_changed_dir,
                        control_depth,
                        list(case_stack),
                    )
                )
        elif delim == ")":
            if case_stack and case_stack[-1]:
                case_stack[-1] = False
            else:
                if piped_group_stack:
                    piped_group_stack.pop()
                if cwd_stack:
                    possible_states, pipeline_entry, pipeline_uncertain, pipeline_changed_dir, control_depth, case_stack = (
                        cwd_stack.pop()
                    )
        prev_delim = delim

    return out


def iter_command_segments_with_possible_cwds(cmd_line: str, initial_cwd: Path) -> list[tuple[list[str], list[Path]]]:
    """Parse command segments returning conservative possible CWD branches across conditional/failing ``cd``."""
    return [
        (item[0], item[1])
        for item in _iter_command_segments_with_possible_cwds_detailed(cmd_line, initial_cwd)
        if item[0]
    ]


MAX_SHELL_RECURSION_DEPTH = 3
_SHELL_C_EXES = frozenset(("bash", "sh", "zsh", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "fish"))
_XARGS_BLOCKED_TARGETS = frozenset(
    (
        "xargs",
        "git",
        "gh",
        "curl",
        "wget",
        "sh",
        "bash",
        "zsh",
        "dash",
        "ksh",
        "mksh",
        "ash",
        "csh",
        "tcsh",
        "fish",
        "adb",
        "simctl",
        "xcrun",
        "npm",
        "pnpm",
        "yarn",
        "uv",
        "cargo",
        "dotnet",
    )
)
_BLOCKED_GIT_ENV_EXACT = frozenset(
    (
        "GIT_CONFIG_PARAMETERS",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG",
        "GIT_EXTERNAL_DIFF",
        "GIT_SSH_COMMAND",
        "GIT_SSH",
        "GIT_PROXY_COMMAND",
        "GIT_PAGER",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
        "GIT_ASKPASS",
        "GIT_EXEC_PATH",
        "VISUAL",
        "EDITOR",
        "PAGER",
        "GH_CONFIG_DIR",
        "GH_PAGER",
        "_HARNESS_REF_TX_BUFFERED",
        "_HARNESS_REF_TX_INPUT",
    )
)
_BLOCKED_SHELL_ENV_EXACT = frozenset(
    (
        "BASH_ENV",
        "ENV",
        "ZDOTDIR",
        "FPATH",
        "PS4",
        "PROMPT_COMMAND",
        "SHELLOPTS",
        "BASHOPTS",
        "CURL_HOME",
        "WGETRC",
    )
)


def _is_blocked_git_env_key(key: str) -> bool:
    """Return True if ``key`` can override git config/hooks or reference-transaction buffering."""
    return key in _BLOCKED_GIT_ENV_EXACT or key.startswith("GIT_CONFIG_KEY_")


def _is_blocked_shell_env_key(key: str) -> bool:
    """Return True if ``key`` triggers shell startup/trace or function-import code execution."""
    return key in _BLOCKED_SHELL_ENV_EXACT or key.startswith("BASH_FUNC_")


def _is_blocked_git_config_key(raw_key: str) -> bool:
    """Return True if git config key disables hooks, adds aliases, injects includes, or runs external commands."""
    key = raw_key.split("=", 1)[0].strip().lower()
    return (
        key.startswith("alias.")
        or key.startswith("pager.")
        or key == "core.hookspath"
        or key.startswith("core.hookspath.")
        or key == "push.default"
        or key
        in (
            "core.fsmonitor",
            "core.sshcommand",
            "core.gitproxy",
            "core.pager",
            "core.editor",
            "core.askpass",
            "core.alternaterefscommand",
            "diff.external",
            "sequence.editor",
            "credential.helper",
            "include.path",
            "protocol.allow",
            "protocol.ext.allow",
            "gpg.program",
        )
        or (key.startswith("includeif.") and key.endswith(".path"))
        or (key.startswith("credential.") and key.endswith(".helper"))
        or (key.startswith("filter.") and (key.endswith(".clean") or key.endswith(".smudge") or key.endswith(".process")))
        or (
            key.startswith("remote.")
            and (key.endswith(".uploadpack") or key.endswith(".receivepack") or key.endswith(".push") or key.endswith(".mirror"))
        )
        or (key.startswith("branch.") and key.endswith(".merge"))
        or (key.startswith("gpg.") and key.endswith(".program"))
        or (key.startswith("diff.") and (key.endswith(".textconv") or key.endswith(".command")))
        or (key.startswith("merge.") and key.endswith(".driver"))
        or ((key.startswith("difftool.") or key.startswith("mergetool.")) and (key.endswith(".cmd") or key.endswith(".path")))
        or (key.startswith("submodule.") and key.endswith(".update"))
    )


def _is_zsh_shinstdin_opt(raw_opt: str, enabled: bool) -> bool:
    """Return True if Zsh option name resolves to ``shinstdin`` enabled state."""
    norm = re.sub(r"[-_]", "", raw_opt.strip().lower())
    while norm.startswith("no") and len(norm) > 2:
        norm = norm[2:]
        enabled = not enabled
    return enabled and norm == "shinstdin"


def _inspect_shell_invocation_detailed(tokens: list[str]) -> tuple[Optional[str], Optional[str], bool, bool, Optional[str]]:
    """Return ``(c_payload, script_operand, forces_stdin_flag, is_info_only, startup_flag)`` for shell invocations."""
    if not tokens:
        return None, None, False, False, None
    exe = os.path.basename(tokens[0])
    if exe not in _SHELL_C_EXES:
        return None, None, False, False, None
    i = 1
    n = len(tokens)
    is_info_only = False
    if exe == "fish":
        fish_payloads: list[str] = []
        fish_val_flags = ("-d", "--debug", "-o", "--debug-output", "-f", "--features", "-p", "--profile", "--profile-startup")
        fish_val_eq = ("--debug=", "--debug-output=", "--features=", "--profile=", "--profile-startup=")
        has_empty_payload = False
        saw_c = False
        script_op: Optional[str] = None
        while i < n:
            tok = tokens[i]
            if saw_c:
                if tok == "--":
                    i += 1
                    pos_cmd = tokens[i] if i < n else ""
                    if not pos_cmd.strip():
                        has_empty_payload = True
                    fish_payloads.append(pos_cmd)
                    saw_c = False
                    break
                if not tok.strip():
                    has_empty_payload = True
                fish_payloads.append(tok)
                saw_c = False
                i += 1
                continue
            if tok in ("--", "-"):
                if tok == "-":
                    script_op = "-"
                i += 1
                if i < n and script_op is None:
                    script_op = tokens[i]
                break
            if tok in ("--version", "--help"):
                is_info_only = True
                i += 1
                continue
            if tok.startswith(("--command=", "--init-command=")):
                val = tok.split("=", 1)[1]
                if not val.strip():
                    has_empty_payload = True
                fish_payloads.append(val)
                i += 1
                continue
            if tok in ("--command", "--init-command"):
                val = tokens[i + 1] if i + 1 < n else ""
                if not val.strip():
                    has_empty_payload = True
                fish_payloads.append(val)
                i += 2
                continue
            if tok in fish_val_flags:
                i += 2
                continue
            if tok.startswith(fish_val_eq):
                i += 1
                continue
            if tok.startswith("--"):
                i += 1
                continue
            if tok.startswith("-") and len(tok) > 1:
                flags = tok[1:]
                step = 1
                for pos, ch in enumerate(flags):
                    rem = flags[pos + 1 :]
                    if ch == "C":
                        if rem:
                            val = rem
                        else:
                            val = tokens[i + 1] if i + 1 < n else ""
                            step = 2
                        if not val.strip():
                            has_empty_payload = True
                        fish_payloads.append(val)
                        break
                    if ch == "c":
                        if rem:
                            if not rem.strip():
                                has_empty_payload = True
                            fish_payloads.append(rem)
                            break
                        saw_c = True
                    elif ch in ("d", "o", "f", "p"):
                        if not rem:
                            step = 2
                        break
                i += step
                continue
            script_op = tok
            break
        if saw_c and not fish_payloads:
            return "", None, False, False, None
        if has_empty_payload and not any(p.strip() for p in fish_payloads):
            return "", None, False, False, None
        if fish_payloads:
            return ("; ".join(p for p in fish_payloads if p.strip()) or ""), None, False, False, None
        return None, script_op, (script_op == "-"), is_info_only, None

    saw_c = False
    forces_stdin = False
    script_op = None
    startup_flag: Optional[str] = None
    inline_o_shell = exe in ("zsh", "ksh", "mksh", "ash")
    immediate_c_shell = exe in ("csh", "tcsh")
    while i < n:
        tok = tokens[i]
        if immediate_c_shell and saw_c:
            return tok, None, forces_stdin, False, startup_flag
        if tok in ("--", "-") or (exe == "zsh" and tok == "-b"):
            if tok == "-":
                forces_stdin = True
                script_op = "-"
            i += 1
            if saw_c:
                return (tokens[i] if i < n else ""), None, forces_stdin, False, startup_flag
            if i < n and script_op is None:
                script_op = tokens[i]
            return None, script_op, forces_stdin, is_info_only, startup_flag
        if tok in ("--version", "--help"):
            is_info_only = True
            i += 1
            continue
        if exe == "zsh" and tok.startswith("--") and _is_zsh_shinstdin_opt(tok[2:], True):
            forces_stdin = True
            i += 1
            continue
        if tok in ("--rcfile", "--init-file"):
            startup_flag = tok
            i += 2
            continue
        if tok.startswith(("--rcfile=", "--init-file=")):
            startup_flag = tok.split("=", 1)[0]
            i += 1
            continue
        if tok.startswith("--"):
            i += 1
            continue
        if tok.startswith(("+", "-")) and len(tok) > 1:
            is_minus = tok.startswith("-")
            flags = tok[1:]
            extra = 0
            stop_opts = False
            for pos, ch in enumerate(flags):
                if is_minus and ch == "c":
                    saw_c = True
                elif is_minus and ch == "s":
                    forces_stdin = True
                elif exe == "tcsh" and is_minus and ch == "t":
                    forces_stdin = True
                elif exe == "zsh" and is_minus and ch == "b":
                    stop_opts = True
                elif ch in ("o", "O"):
                    if inline_o_shell:
                        rem_opt = flags[pos + 1 :]
                        opt_name = rem_opt if rem_opt else (tokens[i + 1] if i + 1 < n else "")
                        if exe == "zsh" and ch == "o" and _is_zsh_shinstdin_opt(opt_name, is_minus):
                            forces_stdin = True
                        if pos == len(flags) - 1:
                            extra += 1
                        break
                    extra += 1
            i += 1 + extra
            if stop_opts:
                if saw_c:
                    return (tokens[i] if i < n else ""), None, forces_stdin, False, startup_flag
                if i < n and script_op is None:
                    script_op = tokens[i]
                return None, script_op, forces_stdin, is_info_only, startup_flag
            continue
        if saw_c:
            return tok, None, forces_stdin, False, startup_flag
        script_op = tok
        return None, script_op, forces_stdin, is_info_only, startup_flag
    if saw_c:
        return "", None, forces_stdin, False, startup_flag
    return None, script_op, forces_stdin, is_info_only, startup_flag


def _extract_shell_c_payload(tokens: list[str]) -> Optional[str]:
    """Return payload string for shell ``-c`` (and ``fish -C``/``--command``/``--init-command``) invocations."""
    return _inspect_shell_invocation_detailed(tokens)[0]


def _decode_ansi_c_chunk(s: str, start_idx: int) -> tuple[str, int]:
    """Decode a Bash ``$'...'`` ANSI-C literal starting at ``start_idx``; return ``(decoded, next_idx)``."""
    out: list[str] = []
    i = start_idx + 2
    n = len(s)
    simple_esc = {
        "a": "\a",
        "b": "\b",
        "e": "\x1b",
        "E": "\x1b",
        "f": "\f",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "v": "\v",
        "\\": "\\",
        "'": "'",
        '"': '"',
        "?": "?",
    }
    while i < n:
        c = s[i]
        if c == "'":
            return "".join(out), i + 1
        if c == "\\":
            i += 1
            if i >= n:
                return "".join(out), n
            ec = s[i]
            if ec in simple_esc:
                out.append(simple_esc[ec])
                i += 1
            elif ec == "x":
                j = i + 1
                while j < n and j < i + 3 and s[j] in "0123456789abcdefABCDEF":
                    j += 1
                if j > i + 1:
                    out.append(chr(int(s[i + 1 : j], 16)))
                    i = j
                else:
                    out.append("\\x")
                    i += 1
            elif ec in "01234567":
                j = i
                while j < n and j < i + 3 and s[j] in "01234567":
                    j += 1
                out.append(chr(int(s[i:j], 8) % 256))
                i = j
            elif ec in ("u", "U"):
                max_d = 4 if ec == "u" else 8
                j = i + 1
                while j < n and j < i + 1 + max_d and s[j] in "0123456789abcdefABCDEF":
                    j += 1
                if j > i + 1:
                    val = int(s[i + 1 : j], 16)
                    if val <= 0x10FFFF:
                        out.append(chr(val))
                    i = j
                else:
                    out.append("\\" + ec)
                    i += 1
            elif ec == "c":
                if i + 1 < n:
                    ctrl_ch = s[i + 1]
                    if ctrl_ch == "\\" and i + 2 < n and s[i + 2] == "\\":
                        i += 3
                        out.append(chr(ord("\\") & 0x1F))
                    else:
                        i += 2
                        out.append(chr(127 if ctrl_ch == "?" else (ord(ctrl_ch.upper()) & 0x1F)))
                else:
                    return "".join(out), n
            else:
                out.append("\\" + ec)
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out), n


def _expand_word_braces(word: str, brace_mask: list[bool], max_items: int = 32, depth: int = 0) -> tuple[list[str], bool]:
    """Expand bounded static unquoted Bash brace expressions; return ``(expanded_words, too_complex)``."""
    if depth > 4:
        return [word], True
    n = len(word)
    k = 0
    while k < n:
        if word[k] == "{" and brace_mask[k]:
            bdepth = 1
            j = k + 1
            commas: list[int] = []
            while j < n and bdepth > 0:
                if brace_mask[j]:
                    if word[j] == "{":
                        bdepth += 1
                    elif word[j] == "}":
                        bdepth -= 1
                        if bdepth == 0:
                            break
                    elif word[j] == "," and bdepth == 1:
                        commas.append(j)
                j += 1
            if bdepth != 0:
                k += 1
                continue
            alt_slices: Optional[list[tuple[int, int]]] = None
            seq_items: Optional[list[str]] = None
            if commas:
                starts = [k + 1] + [cp + 1 for cp in commas]
                ends = commas + [j]
                alt_slices = list(zip(starts, ends))
            else:
                inner = word[k + 1 : j]
                m_seq = re.match(r"^(?:(-?\d+)\.\.(-?\d+)|([A-Za-z])\.\.([A-Za-z]))$", inner)
                if m_seq and all(brace_mask[p] for p in range(k + 1, j)):
                    if m_seq.group(1) is not None:
                        s_i, e_i = int(m_seq.group(1)), int(m_seq.group(2))
                        step = 1 if e_i >= s_i else -1
                        if abs(e_i - s_i) + 1 > max_items:
                            return [word], True
                        seq_items = [str(v) for v in range(s_i, e_i + step, step)]
                    else:
                        s_c, e_c = ord(m_seq.group(3)), ord(m_seq.group(4))
                        step = 1 if e_c >= s_c else -1
                        if abs(e_c - s_c) + 1 > max_items:
                            return [word], True
                        seq_items = [chr(v) for v in range(s_c, e_c + step, step)]
                elif ".." in inner:
                    return [word], True
            if alt_slices is not None or seq_items is not None:
                prefix = word[:k]
                suf_expanded, suf_complex = _expand_word_braces(word[j + 1 :], brace_mask[j + 1 :], max_items, depth + 1)
                if suf_complex:
                    return [word], True
                mid_items: list[str] = []
                if alt_slices is not None:
                    for a_s, a_e in alt_slices:
                        sub_ex, sub_cx = _expand_word_braces(word[a_s:a_e], brace_mask[a_s:a_e], max_items, depth + 1)
                        if sub_cx:
                            return [word], True
                        mid_items.extend(sub_ex)
                        if len(mid_items) > max_items:
                            return [word], True
                else:
                    mid_items = seq_items or []
                out: list[str] = []
                for m_item in mid_items:
                    for suf in suf_expanded:
                        out.append(prefix + m_item + suf)
                        if len(out) > max_items:
                            return [word], True
                return out, False
        k += 1
    return [word], False


def _scan_words_with_expansion(raw_seg: str) -> list[tuple[str, bool, bool, bool, bool, bool]]:
    """Return ``(word, was_quoted, lhs_quoted, has_shell_expansion, has_ansi_c, has_glob_or_brace)`` tuples."""
    words: list[tuple[str, bool, bool, bool, bool, bool]] = []
    buf: list[str] = []
    brace_mask: list[bool] = []
    has_token = False
    was_quoted = False
    lhs_quoted = False
    saw_eq = False
    is_var_assign_lhs = False
    has_expansion = False
    has_ansi_c = False
    has_glob_or_brace = False
    in_single = False
    in_double = False
    escape = False
    i = 0
    n = len(raw_seg)

    def _emit_word() -> None:
        nonlocal buf, brace_mask, has_token, was_quoted, lhs_quoted, saw_eq, is_var_assign_lhs
        nonlocal has_expansion, has_ansi_c, has_glob_or_brace
        raw_word = "".join(buf)
        expanded_words, too_complex = _expand_word_braces(raw_word, brace_mask)
        if too_complex:
            has_glob_or_brace = True
        for ew in expanded_words:
            words.append((ew, was_quoted, lhs_quoted, has_expansion, has_ansi_c, has_glob_or_brace))
        buf = []
        brace_mask = []
        has_token = False
        was_quoted = False
        lhs_quoted = False
        saw_eq = False
        is_var_assign_lhs = False
        has_expansion = False
        has_ansi_c = False
        has_glob_or_brace = False

    while i < n:
        c = raw_seg[i]
        if escape:
            buf.append(c)
            brace_mask.append(False)
            escape = False
            has_token = True
            was_quoted = True
            if not saw_eq:
                lhs_quoted = True
            i += 1
            continue
        if in_double and c == "\\":
            has_token = True
            was_quoted = True
            if i + 1 < n and raw_seg[i + 1] in ("$", "`", '"', "\\"):
                buf.append(raw_seg[i + 1])
                brace_mask.append(False)
                i += 2
            else:
                buf.append("\\")
                brace_mask.append(False)
                i += 1
            continue
        if c == "\\" and not in_single:
            escape = True
            has_token = True
            was_quoted = True
            if not saw_eq:
                lhs_quoted = True
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
            decoded_chunk, next_i = _decode_ansi_c_chunk(raw_seg, i)
            has_token = True
            was_quoted = True
            has_ansi_c = True
            if not saw_eq:
                lhs_quoted = True
            for dch in decoded_chunk:
                buf.append(dch)
                brace_mask.append(False)
            i = next_i
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
            in_double = True
            has_token = True
            was_quoted = True
            if not saw_eq:
                lhs_quoted = True
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
            has_token = True
            was_quoted = True
            if not saw_eq:
                lhs_quoted = True
            i += 1
            continue
        if c == '"' and not in_single:
            in_double = not in_single and not in_double
            has_token = True
            was_quoted = True
            if not saw_eq:
                lhs_quoted = True
            i += 1
            continue
        if not in_single:
            exp = _advance_shell_expansion(raw_seg, i, in_double)
            if exp is not None:
                end_pos, _ = exp
                span = raw_seg[i:end_pos]
                for sch in span:
                    buf.append(sch)
                    brace_mask.append(False)
                has_token = True
                has_expansion = True
                i = end_pos
                continue
        if not in_single and not in_double and c in (" ", "\t", "\r", "\n"):
            if has_token:
                _emit_word()
            i += 1
            continue
        can_brace = not in_single and not in_double and not is_var_assign_lhs
        if not in_single and not in_double:
            if c == "=" and not saw_eq:
                saw_eq = True
                is_var_assign_lhs = (not lhs_quoted) and "".join(buf).rstrip("+").isidentifier()
                can_brace = False
            elif c in ("*", "?"):
                has_glob_or_brace = True
            elif c == "[":
                brk_pos = i + 1
                while brk_pos < n and raw_seg[brk_pos] not in (" ", "\t", "\r", "\n"):
                    if raw_seg[brk_pos] == "]":
                        has_glob_or_brace = True
                        break
                    brk_pos += 1
            elif c == "{" and can_brace and (i == 0 or raw_seg[i - 1] != "$"):
                b_pos = i + 1
                has_brace_sep = False
                while b_pos < n and raw_seg[b_pos] not in (" ", "\t", "\r", "\n"):
                    bc = raw_seg[b_pos]
                    if bc == "," or (bc == "." and b_pos + 1 < n and raw_seg[b_pos + 1] == "."):
                        has_brace_sep = True
                    elif bc == "}" and has_brace_sep:
                        has_glob_or_brace = True
                        break
                    b_pos += 1
        if not in_single and c in ("$", "`"):
            has_expansion = True
        buf.append(c)
        brace_mask.append(can_brace)
        has_token = True
        i += 1
    if has_token:
        _emit_word()
    return words


def _has_unquoted_heredoc(raw_seg: str) -> bool:
    """Return True if ``raw_seg`` contains an unquoted ``<<`` or ``<<<`` redirection operator."""
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    i = 0
    n = len(raw_seg)
    while i < n:
        c = raw_seg[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_ansi_c:
            if c == "\\":
                i += 2 if i + 1 < n else 1
                continue
            if c == "'":
                in_ansi_c = False
            i += 1
            continue
        if c == "\\" and not in_single:
            escape = True
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
            in_ansi_c = True
            i += 2
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
            in_double = True
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if c == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single:
            exp = _advance_shell_expansion(raw_seg, i, in_double)
            if exp is not None:
                i = exp[0]
                continue
        if not in_single and not in_double and c == "<" and i + 1 < n and raw_seg[i + 1] == "<":
            return True
        i += 1
    return False


def _extract_cmd_substitutions(raw_seg: str, heredoc_mode: bool = False) -> tuple[list[str], bool]:
    """Extract unquoted/double-quoted ``$(...)`` and backtick command substitutions from ``raw_seg``."""
    subs: list[str] = []
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    i = 0
    n = len(raw_seg)
    while i < n:
        c = raw_seg[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_ansi_c:
            if c == "\\":
                i += 2 if i + 1 < n else 1
                continue
            if c == "'":
                in_ansi_c = False
            i += 1
            continue
        if c == "\\" and not in_single:
            if not heredoc_mode or (i + 1 < n and raw_seg[i + 1] in ("$", "`", "\\")):
                escape = True
                i += 1
                continue
        if not heredoc_mode:
            if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
                in_ansi_c = True
                i += 2
                continue
            if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
                in_double = True
                i += 2
                continue
            if c == "'" and not in_double:
                in_single = not in_single
                i += 1
                continue
            if c == '"' and not in_single:
                in_double = not in_double
                i += 1
                continue
        if not in_single and not heredoc_mode and c == "$" and i + 1 < n and raw_seg[i + 1] == "{":
            end_pos, ok = _skip_param_exp_span(raw_seg, i, in_double)
            if not ok:
                return subs, True
            inner_param = raw_seg[i + 2 : end_pos - 1]
            p_subs, p_bad = _extract_cmd_substitutions(inner_param, heredoc_mode=in_double)
            if p_bad:
                return subs, True
            subs.extend(p_subs)
            i = end_pos
            continue
        if not in_single and c == "$" and i + 1 < n and raw_seg[i + 1] == "(":
            is_arith = i + 2 < n and raw_seg[i + 2] == "("
            end_pos, ok, saw_mid_pdepth_1 = _scan_cmd_sub_span(raw_seg, i)
            if not ok:
                return subs, True
            if is_arith and not saw_mid_pdepth_1:
                inner = raw_seg[i + 3 : end_pos - 2]
                nested, bad = _extract_cmd_substitutions(inner)
                if bad:
                    return subs, True
                subs.extend(nested)
            else:
                inner = raw_seg[i + 2 : end_pos - 1]
                if inner.strip():
                    subs.append(inner)
            i = end_pos
            continue
        if not in_single and c == "`":
            j = i + 1
            buf: list[str] = []
            closed = False
            while j < n:
                bc = raw_seg[j]
                if bc == "\\":
                    if j + 1 < n:
                        nxt = raw_seg[j + 1]
                        if nxt in ("$", "`", "\\") or (in_double and nxt == '"'):
                            buf.append(nxt)
                        else:
                            buf.append("\\" + nxt)
                        j += 2
                        continue
                    return subs, True
                if bc == "`":
                    closed = True
                    break
                buf.append(bc)
                j += 1
            if not closed:
                return subs, True
            inner_bt = "".join(buf)
            if inner_bt.strip():
                subs.append(inner_bt)
            i = j + 1
            continue
        i += 1
    return subs, False


def _expand_url_brace_candidates(candidate: str, max_items: int = 32, depth: int = 0) -> tuple[list[str], bool]:
    """Expand curl ``{a,b}`` URL alternation groups into candidate URLs cleanly."""
    if "{" not in candidate:
        return [candidate], False
    if depth > 4:
        return [], True
    n = len(candidate)
    i = 0
    while i < n:
        if candidate[i] == "{":
            bdepth = 1
            j = i + 1
            commas: list[int] = []
            while j < n and bdepth > 0:
                if candidate[j] == "{":
                    bdepth += 1
                elif candidate[j] == "}":
                    bdepth -= 1
                    if bdepth == 0:
                        break
                elif candidate[j] == "," and bdepth == 1:
                    commas.append(j)
                j += 1
            if bdepth == 0 and commas:
                prefix = candidate[:i]
                suffixes, suf_overflow = _expand_url_brace_candidates(candidate[j + 1 :], max_items, depth + 1)
                if suf_overflow:
                    return [], True
                starts = [i + 1] + [cp + 1 for cp in commas]
                ends = commas + [j]
                out: list[str] = []
                for a_s, a_e in zip(starts, ends):
                    mids, mid_overflow = _expand_url_brace_candidates(candidate[a_s:a_e], max_items, depth + 1)
                    if mid_overflow:
                        return [], True
                    for mid in mids:
                        for suf in suffixes:
                            out.append(prefix + mid + suf)
                            if len(out) > max_items:
                                return out, True
                return out, False
        i += 1
    return [candidate], False


def _curl_single_glob_host_matches_github(candidate: str) -> bool:
    """Return True if a single curl URL candidate with host globs matches ``api.github.com``."""
    after_scheme = candidate.split("://", 1)[1] if "://" in candidate else candidate
    authority = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
    host_glob = authority.rsplit("@", 1)[-1]
    ipv6_port_m = re.match(r"^(\[[0-9a-fA-F:%]+\]):[^/?#]+$", host_glob)
    if ipv6_port_m:
        host_glob = ipv6_port_m.group(1)
    elif not re.match(r"^\[[0-9a-fA-F:%]+\]$", host_glob):
        host_glob = re.sub(r":[^/?#]+$", "", host_glob)
    host_glob = host_glob.rstrip(".")
    if not host_glob:
        return False
    if "{" not in host_glob and "[" not in host_glob:
        return host_glob.lower() == "api.github.com"
    regex_parts: list[str] = ["^"]
    i = 0
    n = len(host_glob)
    while i < n:
        ch = host_glob[i]
        if ch == "{":
            close = host_glob.find("}", i + 1)
            if close < 0:
                return "github" in host_glob.lower()
            alts = host_glob[i + 1 : close].split(",")
            regex_parts.append("(?:" + "|".join(re.escape(a) for a in alts) + ")")
            i = close + 1
        elif ch == "[":
            close = host_glob.find("]", i + 1)
            if close < 0:
                return "github" in host_glob.lower()
            inner = host_glob[i + 1 : close]
            if ":" in inner:
                inner = inner.split(":", 1)[0]
            if not inner:
                return "github" in host_glob.lower()
            regex_parts.append("[" + inner + "]")
            i = close + 1
        else:
            regex_parts.append(re.escape(ch))
            i += 1
    regex_parts.append("$")
    try:
        return bool(re.match("".join(regex_parts), "api.github.com", re.IGNORECASE))
    except re.error:
        return "github" in host_glob.lower()


def _curl_glob_host_matches_github(candidate: str) -> bool:
    """Return True if a single curl URL candidate with ``{...}``/``[...]`` globs matches ``api.github.com`` or overflows."""
    if "{" not in candidate and "[" not in candidate:
        return False
    cands, overflow = _expand_url_brace_candidates(candidate)
    if overflow:
        return True
    return any(_curl_single_glob_host_matches_github(exp_c) for exp_c in cands)


def _has_github_api_host(tok: str, allow_glob: bool = True) -> bool:
    """Return True if ``tok`` references ``api.github.com`` (case-insensitive, glob/trailing-dot normalized)."""
    candidate = tok
    if tok.startswith("--") and "=" in tok:
        candidate = tok.split("=", 1)[1]
    if allow_glob and ("{" in candidate or "[" in candidate) and _curl_glob_host_matches_github(candidate):
        return True
    normalized = re.sub(r"[{}]", "", candidate) if allow_glob else candidate
    lower = normalized.lower()
    if "api.github.com" not in lower:
        return False
    if "://" in normalized:
        try:
            host = (urllib.parse.urlsplit(normalized).hostname or "").lower().rstrip(".")
        except ValueError:
            return ("github.com" in lower) or _curl_glob_host_matches_github(candidate)
        return host == "api.github.com"
    return bool(re.search(r"(?:^|[@/])api\.github\.com\.?(?:[:/]|$)", lower))


_MAX_URL_FILE_BYTES = 256 * 1024


def _extract_output_redirect_targets(raw_seg: str, cwds: Optional[list[Path]]) -> set[str]:
    """Return resolved realpaths of targets of unquoted output redirections (``>``, ``>>``, ``>|``, ``&>``, ``&>>``, ``>&file``)."""
    if ">" not in raw_seg:
        return set()
    targets: set[str] = set()
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    i = 0
    n = len(raw_seg)
    while i < n:
        c = raw_seg[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_ansi_c:
            if c == "\\":
                i += 2 if i + 1 < n else 1
                continue
            if c == "'":
                in_ansi_c = False
            i += 1
            continue
        if c == "\\" and not in_single:
            escape = True
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
            in_ansi_c = True
            i += 2
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
            in_double = True
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if c == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single:
            exp = _advance_shell_expansion(raw_seg, i, in_double)
            if exp is not None:
                i = exp[0]
                continue
        if not in_single and not in_double and c == ">":
            if i + 1 < n and raw_seg[i + 1] == "(":
                i += 1
                continue
            op_len = 2 if raw_seg.startswith((">>", ">|", ">&"), i) else 1
            j = i + op_len
            while j < n and raw_seg[j] in (" ", "\t"):
                j += 1
            buf: list[str] = []
            ts = td = te = False
            while j < n:
                tc = raw_seg[j]
                if te:
                    buf.append(tc)
                    te = False
                    j += 1
                    continue
                if tc == "\\" and not ts:
                    te = True
                    j += 1
                    continue
                if not ts and not td and tc == "$" and j + 1 < n and raw_seg[j + 1] == "'":
                    decoded_t, j = _decode_ansi_c_chunk(raw_seg, j)
                    buf.append(decoded_t)
                    continue
                if not ts and not td and tc == "$" and j + 1 < n and raw_seg[j + 1] == '"':
                    td = True
                    j += 2
                    continue
                if tc == "'" and not td:
                    ts = not ts
                    j += 1
                    continue
                if tc == '"' and not ts:
                    td = not td
                    j += 1
                    continue
                if not ts:
                    t_exp = _advance_shell_expansion(raw_seg, j, td)
                    if t_exp is not None:
                        buf.append(raw_seg[j : t_exp[0]])
                        j = t_exp[0]
                        continue
                if not ts and not td and tc in (" ", "\t", "\r", "\n", "<", ">"):
                    break
                buf.append(tc)
                j += 1
            raw_target = "".join(buf)
            op = raw_seg[i : i + op_len]
            is_fd_dup = op.endswith("&") and (raw_target == "-" or raw_target.isdigit() or (i > 0 and raw_seg[i - 1].isdigit()))
            if raw_target and not is_fd_dup:
                if any(ch in raw_target for ch in ("$", "`", "*", "?", "[")):
                    targets.add("*")
                exp_p = os.path.expanduser(raw_target)
                paths = [Path(exp_p)] if os.path.isabs(exp_p) else [c / exp_p for c in (cwds or [Path(".")])]
                for p in paths:
                    try:
                        targets.add(os.path.realpath(str(p)))
                    except OSError:
                        targets.add(str(p))
            i = j
            continue
        i += 1
    return targets


def _inspect_url_file(
    raw_path: str,
    cwds: Optional[list[Path]],
    in_piped_stdin: bool,
    raw_seg: str,
    written_targets: Optional[set[str]] = None,
    depth: int = 0,
    seen: Optional[set[str]] = None,
    is_curl_cfg: bool = False,
    cfg_state: Optional[dict[str, bool]] = None,
) -> tuple[bool, bool]:
    """Return ``(targets_github, uninspectable)`` safely with regular-file, size, and nested-config checks."""
    if (
        depth > 3
        or not raw_path
        or raw_path == "-"
        or "<(" in raw_path
        or in_piped_stdin
        or _has_unquoted_heredoc(raw_seg)
        or (written_targets and "*" in written_targets)
    ):
        return False, True
    expanded = os.path.expanduser(raw_path)
    candidates = [Path(expanded)] if os.path.isabs(expanded) else [c / expanded for c in (cwds or [Path(".")])]
    seen_set = seen if seen is not None else set()
    found_readable = False
    for cand in candidates:
        try:
            cand_real = os.path.realpath(str(cand))
        except OSError:
            cand_real = str(cand)
        if written_targets and cand_real in written_targets:
            return False, True
        if cand_real in seen_set:
            continue
        try:
            fd = os.open(str(cand), os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_URL_FILE_BYTES:
                return False, True
            chunks: list[bytes] = []
            total = 0
            while total <= _MAX_URL_FILE_BYTES:
                chunk = os.read(fd, min(65536, _MAX_URL_FILE_BYTES - total + 1))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > _MAX_URL_FILE_BYTES:
                return False, True
            text = b"".join(chunks).decode("utf-8", errors="replace")
        except OSError:
            continue
        finally:
            os.close(fd)

        found_readable = True
        unesc_lines: list[str] = []
        for ln in text.splitlines():
            if ln.lstrip().startswith("#"):
                continue
            unesc_lines.append(
                re.sub(
                    r"'[^']*'|\"((?:[^\"\\]|\\.)*(?:\\(?=$))?)(?:\"|$)",
                    lambda m: m.group(0) if m.group(1) is None else ('"' + re.sub(r"\\(.|$)", r"\1", m.group(1)) + '"'),
                    ln,
                )
            )
        unescaped_text = "\n".join(unesc_lines)
        for scan_text in (text, unescaped_text):
            low = scan_text.lower()
            if "api.github.com" in low or "github.com" in low:
                return True, False
            for word in re.split(r"""[\s"']+""", scan_text):
                cleaned_word = re.sub(r"^-*(?:url|expand[-_]?url)\s*[:=]\s*", "", word, flags=re.IGNORECASE)
                if word and (_has_github_api_host(word) or (cleaned_word and _has_github_api_host(cleaned_word))):
                    return True, False
        if is_curl_cfg:
            next_seen = seen_set | {cand_real}
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                low_line = stripped.lower()
                raw_key = re.split(r"[\s=:]+", stripped, maxsplit=1)[0]
                dir_key = raw_key.lower().lstrip("-")
                norm_wkey = dir_key.replace("-", "").replace("_", "")
                if dir_key == "variable" or dir_key.startswith("expand-") or (norm_wkey.startswith("expand") and norm_wkey != "expand"):
                    return False, True
                curl_other_val_short = frozenset("AbcCDeEHmoPQrtUuwxyYz")
                if raw_key.startswith("-") and not raw_key.startswith("--") and len(raw_key) >= 2:
                    for pos, sc in enumerate(raw_key[1:]):
                        rem = raw_key[1 + pos + 1 :]
                        if sc in ("d", "F", "T"):
                            if cfg_state is not None:
                                cfg_state["has_write"] = True
                            break
                        elif sc == "X":
                            req_raw = rem
                            if not req_raw:
                                m_val = re.split(r"[\s=:]+", stripped, maxsplit=1)
                                req_raw = m_val[1] if len(m_val) > 1 else ""
                            req_m = req_raw.strip("\"' ").upper()
                            if cfg_state is not None and req_m and req_m not in ("GET", "HEAD"):
                                cfg_state["has_write"] = True
                            break
                        elif sc == "K":
                            cfg_arg = rem
                            if not cfg_arg:
                                m_val = re.split(r"[\s=:]+", stripped, maxsplit=1)
                                cfg_arg = m_val[1] if len(m_val) > 1 else ""
                            try:
                                cfg_parts = shlex.split(cfg_arg.strip())
                                cfg_val = cfg_parts[0] if cfg_parts else ""
                            except ValueError:
                                return False, True
                            if not cfg_val:
                                return False, True
                            nested_cwds = _dedup_paths(list(cwds or []) + [cand.parent])
                            sub_gh, sub_uninsp = _inspect_url_file(
                                cfg_val,
                                nested_cwds,
                                False,
                                "",
                                written_targets,
                                depth + 1,
                                next_seen,
                                is_curl_cfg=True,
                                cfg_state=cfg_state,
                            )
                            if sub_gh or sub_uninsp:
                                return sub_gh, sub_uninsp
                            break
                        elif sc in curl_other_val_short:
                            break
                if cfg_state is not None and not (raw_key.startswith("-") and not raw_key.startswith("--") and len(raw_key) >= 2):
                    if norm_wkey in (
                        "data",
                        "dataraw",
                        "databinary",
                        "dataascii",
                        "dataurlencode",
                        "form",
                        "formstring",
                        "json",
                        "uploadfile",
                        "expanddata",
                        "expanddataraw",
                        "expanddatabinary",
                        "expanddataascii",
                        "expanddataurlencode",
                        "expandjson",
                        "expandform",
                        "expandformstring",
                        "postdata",
                        "postfile",
                        "bodydata",
                        "bodyfile",
                        "input",
                        "inputfile",
                    ):
                        cfg_state["has_write"] = True
                        if norm_wkey in ("input", "inputfile"):
                            m_val = re.split(r"[\s=:]+", stripped, maxsplit=1)
                            if len(m_val) > 1 and m_val[1].strip():
                                try:
                                    inp_parts = shlex.split(m_val[1].strip())
                                    if inp_parts:
                                        cfg_state.setdefault("input_files", []).append(inp_parts[0])
                                except ValueError:
                                    return False, True
                    elif norm_wkey in ("request", "x", "method"):
                        m_val = re.split(r"[\s=:]+", stripped, maxsplit=1)
                        req_m = m_val[1].strip("\"' ").upper() if len(m_val) > 1 else ""
                        if req_m and req_m not in ("GET", "HEAD"):
                            cfg_state["has_write"] = True
                m = re.match(r"^(?:config|--config)\s*(?:=|:|\s)\s*(.+)$", stripped)
                if m:
                    nested_raw = m.group(1).strip()
                    try:
                        nested_parts = shlex.split(nested_raw)
                        nested_val = nested_parts[0] if nested_parts else ""
                    except ValueError:
                        return False, True
                    nested_cwds = _dedup_paths(list(cwds or []) + [cand.parent])
                    sub_gh, sub_uninsp = _inspect_url_file(
                        nested_val,
                        nested_cwds,
                        False,
                        "",
                        written_targets,
                        depth + 1,
                        next_seen,
                        is_curl_cfg=True,
                        cfg_state=cfg_state,
                    )
                    if sub_gh or sub_uninsp:
                        return sub_gh, sub_uninsp
    return False, (not found_readable)


_GUARDED_BRACE_CMDS = _SHELL_C_EXES | frozenset(
    (
        "source",
        ".",
        "eval",
        "trap",
        "alias",
        "export",
        "declare",
        "typeset",
        "readonly",
        "local",
        "let",
        "printf",
        "read",
        "xargs",
        "git",
        "gh",
        "curl",
        "wget",
        "cd",
        "pushd",
        "popd",
        "adb",
        "simctl",
        "xcrun",
        "npm",
        "pnpm",
        "yarn",
        "uv",
        "cargo",
        "dotnet",
        "env",
        "sudo",
        "nice",
        "time",
        "exec",
        "command",
        "builtin",
        "nohup",
    )
)


def _is_fd_or_stdin_script_path(raw_path: str) -> bool:
    """Return True if ``raw_path`` points to stdin or any ``/dev/fd/<N>`` / ``/proc/.../fd/<N>`` descriptor (or glob thereof)."""
    if raw_path == "-":
        return True
    norm = re.sub(r"^/+", "/", os.path.normpath(raw_path))
    if any(ch in norm for ch in ("*", "?", "[")) and (
        norm.startswith(("/dev/", "/proc/"))
        or any(
            fnmatch.fnmatchcase(c, norm)
            for c in ("/dev/stdin", "/dev/fd/0", "/dev/fd/3", "/proc/self/fd/0", "/proc/thread-self/fd/0", "/proc/1/fd/0")
        )
    ):
        return True
    return bool(
        norm == "/dev/stdin"
        or re.match(r"^/dev/fd/\d+$", norm)
        or re.match(r"^/proc/(?:self|thread-self|\d+)/fd/\d+$", norm)
    )


def _check_shell_wrapper_and_stdin_bypass(
    cmd_base: str,
    tokens: list[str],
    raw_seg: str,
    delim: str,
    in_piped_stdin: bool,
    inherited_stdin_redir: bool,
) -> Optional[str]:
    """Detect ``eval``, ``trap``, ``alias``, ``let``, ``for``, ``mapfile``, ``printf -v``, ``read``, ``source``/shell stdin/fd, and ``xargs`` bypasses."""
    if cmd_base == "eval":
        return "Blocked 'eval' dynamic shell execution."

    if cmd_base == "let":
        if any("$(" in t or "`" in t for t in tokens[1:]):
            return "Blocked 'let' arithmetic evaluation containing command substitution."

    if cmd_base in ("for", "select") and len(tokens) >= 2:
        loop_var = tokens[1].split("[", 1)[0].strip()
        if _is_blocked_git_env_key(loop_var):
            return f"Blocked '{cmd_base} {loop_var}' GIT_CONFIG environment override."
        if _is_blocked_shell_env_key(loop_var):
            return f"Blocked '{cmd_base} {loop_var}' shell startup/trace environment override."

    if cmd_base in ("mapfile", "readarray"):
        mi = 1
        mn = len(tokens)
        arr_name = "MAPFILE"
        mf_val_opts = "dnOsuCc"
        while mi < mn:
            mtok = tokens[mi]
            if mtok == "--":
                if mi + 1 < mn:
                    arr_name = tokens[mi + 1].split("[", 1)[0].strip()
                break
            if mtok.startswith("-") and mtok != "-":
                if "C" in mtok[1:]:
                    return f"Blocked '{cmd_base} -C' dynamic callback execution."
                mi += 2 if _short_flag_needs_next_arg(mtok, mf_val_opts) else 1
                continue
            arr_name = mtok.split("[", 1)[0].strip()
            break
        if _is_blocked_git_env_key(arr_name):
            return f"Blocked '{cmd_base} {arr_name}' GIT_CONFIG environment override."
        if _is_blocked_shell_env_key(arr_name):
            return f"Blocked '{cmd_base} {arr_name}' shell startup/trace environment override."

    if cmd_base == "trap":
        trap_pos: list[str] = []
        trap_ro = False
        saw_dd = False
        for ttok in tokens[1:]:
            if not saw_dd and ttok == "--":
                saw_dd = True
                continue
            if not saw_dd and ttok.startswith("-") and ttok != "-":
                if "l" in ttok[1:] or "p" in ttok[1:]:
                    trap_ro = True
                continue
            trap_pos.append(ttok)
        if not trap_ro and trap_pos:
            action = trap_pos[0]
            if not (action in ("-", "") or (len(trap_pos) == 1 and action.isdigit())):
                return "Blocked 'trap' dynamic signal handler."

    if cmd_base == "alias":
        saw_dd = False
        for atok in tokens[1:]:
            if not saw_dd and atok == "--":
                saw_dd = True
                continue
            if not saw_dd and atok.startswith("-"):
                continue
            if "=" in atok:
                return f"Blocked 'alias' definition '{atok.split('=', 1)[0]}'."

    if cmd_base in ("export", "declare", "typeset", "readonly", "local"):
        has_int_flag = any(
            t.startswith("-") and not t.startswith("--") and "i" in t[1:] for t in tokens[1:]
        )
        for tok in tokens[1:]:
            if tok.startswith("-"):
                continue
            if has_int_flag and ("$(" in tok or "`" in tok):
                return f"Blocked '{cmd_base} -i' arithmetic evaluation containing command substitution."
            ekey = tok.split("=", 1)[0].strip().rstrip("+").split("[", 1)[0].strip()
            if _is_blocked_git_env_key(ekey):
                return f"Blocked '{cmd_base} {ekey}' GIT_CONFIG/hook environment override."
            if _is_blocked_shell_env_key(ekey):
                return f"Blocked '{cmd_base} {ekey}' shell startup/trace environment override."

    if cmd_base == "printf":
        pi = 1
        pn = len(tokens)
        while pi < pn:
            ptok = tokens[pi]
            if ptok == "--":
                break
            vname = ""
            if ptok == "-v" and pi + 1 < pn:
                vname = tokens[pi + 1].split("[", 1)[0].strip()
                pi += 2
            elif ptok.startswith("-v") and len(ptok) > 2:
                vname = ptok[2:].split("[", 1)[0].strip()
                pi += 1
            else:
                pi += 1
                continue
            if _is_blocked_git_env_key(vname):
                return f"Blocked 'printf -v {vname}' GIT_CONFIG environment override."
            if _is_blocked_shell_env_key(vname):
                return f"Blocked 'printf -v {vname}' shell environment override."

    if cmd_base == "read":
        ri = 1
        rn = len(tokens)
        read_val_chars = "pdinNtu"
        saw_dd = False
        while ri < rn:
            rtok = tokens[ri]
            if not saw_dd and rtok == "--":
                saw_dd = True
                ri += 1
                continue
            if not saw_dd and rtok.startswith("-") and rtok != "-":
                if _short_flag_needs_next_arg(rtok, "a"):
                    arr_name = tokens[ri + 1].strip() if ri + 1 < rn else ""
                    if _is_blocked_git_env_key(arr_name):
                        return f"Blocked 'read -a {arr_name}' GIT_CONFIG environment override."
                    if _is_blocked_shell_env_key(arr_name):
                        return f"Blocked 'read -a {arr_name}' shell environment override."
                    ri += 2
                    continue
                ri += 2 if _short_flag_needs_next_arg(rtok, read_val_chars) else 1
                continue
            vname = rtok.split("[", 1)[0].strip()
            if _is_blocked_git_env_key(vname):
                return f"Blocked 'read {vname}' GIT_CONFIG environment override."
            if _is_blocked_shell_env_key(vname):
                return f"Blocked 'read {vname}' shell environment override."
            ri += 1

    if cmd_base in ("source", "."):
        if (delim == "(" and raw_seg.rstrip().endswith(("<", ">"))) or any(
            "<(" in t or ">(" in t for t in tokens[1:]
        ):
            return f"Blocked '{cmd_base}' with process substitution."
        if in_piped_stdin:
            return f"Blocked piped stdin execution into '{cmd_base}'."
        if _has_unquoted_heredoc(raw_seg):
            return f"Blocked heredoc/here-string execution into '{cmd_base}'."
        src_pos = [t for t in tokens[1:] if t == "-" or not t.startswith("-")]
        if src_pos and _is_fd_or_stdin_script_path(src_pos[0]):
            return f"Blocked '{cmd_base}' reading dynamic commands from stdin/fd ({src_pos[0]})."
        if inherited_stdin_redir:
            return f"Blocked heredoc/here-string execution into '{cmd_base}'."

    if cmd_base in _SHELL_C_EXES:
        if (delim == "(" and raw_seg.rstrip().endswith(("<", ">"))) or any(
            "<(" in t or ">(" in t for t in tokens[1:]
        ):
            return f"Blocked '{cmd_base}' with process substitution."
        if in_piped_stdin:
            return f"Blocked piped stdin execution into shell '{cmd_base}'."
        sh_payload, sh_script, sh_forces_stdin, sh_info_only, sh_startup_flag = _inspect_shell_invocation_detailed(tokens)
        if sh_startup_flag:
            return f"Blocked shell startup file flag '{sh_startup_flag}'."
        if sh_payload is None:
            if _has_unquoted_heredoc(raw_seg) or inherited_stdin_redir:
                return f"Blocked heredoc/here-string execution into shell '{cmd_base}'."
            if sh_forces_stdin:
                return f"Blocked '{cmd_base} -s' stdin script execution."
            if sh_script is not None:
                if _is_fd_or_stdin_script_path(sh_script):
                    return f"Blocked '{cmd_base}' executing stdin/fd script path ({sh_script})."
            elif not sh_info_only:
                return f"Blocked bare '{cmd_base}' invocation reading commands from stdin."

    if cmd_base == "xargs":
        xargs_val_short_chars = "ILnPdEsRSJa"
        xargs_val_long = (
            "--max-args",
            "--max-procs",
            "--delimiter",
            "--max-chars",
            "--arg-file",
            "--process-slot-var",
        )
        repl_strs: set[str] = set()
        i = 1
        n = len(tokens)
        while i < n:
            tok = tokens[i]
            if tok == "--":
                i += 1
                break
            if tok == "--replace":
                repl_strs.add("{}")
                i += 1
                continue
            if tok.startswith("--replace="):
                repl_strs.add(tok.split("=", 1)[1] or "{}")
                i += 1
                continue
            if tok in xargs_val_long:
                i += 2
                continue
            if tok == "--max-lines":
                i += 2 if (i + 1 < n and tokens[i + 1].isdigit()) else 1
                continue
            if tok.startswith("--") and "=" in tok:
                i += 1
                continue
            if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                step = 1
                for pos, ch in enumerate(tok[1:]):
                    rem = tok[1 + pos + 1 :]
                    if ch in ("I", "J"):
                        rval = rem if rem else (tokens[i + 1] if i + 1 < n else "")
                        if rval:
                            repl_strs.add(rval)
                        if not rem:
                            step = 2
                        break
                    if ch == "i":
                        repl_strs.add(rem if rem else "{}")
                        break
                    if ch in xargs_val_short_chars:
                        if not rem:
                            step = 2
                        break
                i += step
                continue
            if tok.startswith("-"):
                i += 1
                continue
            break
        rem_tokens = tokens[i:]
        inner_tokens = _strip_tokens_wrappers(rem_tokens)
        if inner_tokens:
            if any(r and (inner_tokens[0] == r or r in inner_tokens[0]) for r in repl_strs):
                return f"Blocked 'xargs' using dynamic replacement placeholder '{inner_tokens[0]}' in command position."
            target_base = os.path.basename(inner_tokens[0])
            if target_base in _XARGS_BLOCKED_TARGETS:
                return f"Blocked 'xargs' targeting restricted command '{target_base}'."
        elif rem_tokens:
            return "Blocked 'xargs' targeting command wrapper without explicit target."

    return None


def _check_git_bypass(tokens: list[str]) -> Optional[str]:
    """Detect ``git -c``, ``--config-env``, ``--exec-path``, and ``git config`` bypass vectors."""
    i = 1
    n = len(tokens)
    subcmd = ""
    subcmd_idx = -1
    two_arg_global = ("-C", "--work-tree", "--git-dir", "--namespace", "--super-prefix", "--attr-source")
    eq_global = ("-C", "--work-tree=", "--git-dir=", "--namespace=", "--super-prefix=", "--attr-source=")
    while i < n:
        tok = tokens[i]
        if tok == "--":
            break
        if tok == "--exec-path" or tok.startswith("--exec-path="):
            return "Blocked 'git --exec-path' binary path override."
        if tok in ("--upload-pack", "--receive-pack", "--exec") or tok.startswith(("--upload-pack=", "--receive-pack=", "--exec=")):
            return f"Blocked 'git {tok.split('=', 1)[0]}' external command execution override."
        if tok == "-c":
            kv = tokens[i + 1] if i + 1 < n else ""
            key = kv.split("=", 1)[0].strip().lower()
            if _is_blocked_git_config_key(kv):
                return f"Blocked 'git -c {key}' config override."
            i += 2
            continue
        if tok.startswith("-c") and len(tok) > 2:
            kv = tok[2:]
            key = kv.split("=", 1)[0].strip().lower()
            if _is_blocked_git_config_key(kv):
                return f"Blocked 'git -c {key}' config override."
            i += 1
            continue
        if tok == "--config-env":
            kv = tokens[i + 1] if i + 1 < n else ""
            key = kv.split("=", 1)[0].strip().lower()
            if _is_blocked_git_config_key(kv):
                return f"Blocked 'git --config-env={key}' config override."
            i += 2
            continue
        if tok.startswith("--config-env="):
            kv = tok[len("--config-env=") :]
            key = kv.split("=", 1)[0].strip().lower()
            if _is_blocked_git_config_key(kv):
                return f"Blocked 'git --config-env={key}' config override."
            i += 1
            continue
        if tok in two_arg_global:
            i += 2
            continue
        if tok.startswith(eq_global):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        subcmd = tok
        subcmd_idx = i
        break

    if subcmd == "config" and subcmd_idx >= 0:
        read_flags = frozenset(
            ("--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l", "--get-color", "--get-colorbool")
        )
        write_flags = frozenset(("--unset", "--unset-all", "--replace-all", "--add"))
        val_flags = frozenset(("--file", "-f", "--blob", "--type", "-t", "--default", "--comment", "--value"))
        has_read_flag = False
        has_write_flag = False
        is_rename_section = False
        pos_args: list[str] = []
        j = subcmd_idx + 1
        saw_dd = False
        while j < n:
            rtok = tokens[j]
            if not saw_dd and rtok == "--":
                saw_dd = True
                j += 1
                continue
            if not saw_dd and rtok == "--rename-section":
                is_rename_section = True
                j += 1
                continue
            if not saw_dd and rtok in read_flags:
                has_read_flag = True
                j += 1
                continue
            if not saw_dd and rtok in write_flags:
                has_write_flag = True
                j += 1
                continue
            if not saw_dd and rtok in val_flags:
                j += 2
                continue
            if not saw_dd and rtok.startswith("-"):
                j += 1
                continue
            pos_args.append(rtok)
            j += 1
        if not has_read_flag and pos_args:
            if pos_args[0] == "rename-section":
                is_rename_section = True
                pos_args = pos_args[1:]
            elif pos_args[0] in ("get", "list"):
                has_read_flag = True
            elif pos_args[0] in ("set", "unset"):
                has_write_flag = True
                pos_args = pos_args[1:]
            if is_rename_section:
                protected_sections = (
                    "core",
                    "alias",
                    "include",
                    "includeif",
                    "diff",
                    "difftool",
                    "merge",
                    "mergetool",
                    "filter",
                    "credential",
                    "pager",
                    "sequence",
                    "protocol",
                    "remote",
                    "gpg",
                    "push",
                    "branch",
                )
                for s_arg in pos_args:
                    sec = s_arg.split(".", 1)[0].strip().lower()
                    if sec in protected_sections:
                        return f"Blocked 'git config rename-section' touching protected section '{sec}'."
            elif not has_read_flag and pos_args:
                if _is_blocked_git_config_key(pos_args[0]) and (
                    has_write_flag or len(pos_args) >= 2 or "=" in pos_args[0]
                ):
                    return "Blocked 'git config' modifying or unsetting core.hooksPath, alias.*, or include.path."
    elif subcmd == "branch" and subcmd_idx >= 0:
        b_args = tokens[subcmd_idx + 1 :]
        has_delete = False
        has_remote = False
        b_pos: list[str] = []
        for btok in b_args:
            if btok == "--":
                b_pos.extend(b_args[b_args.index(btok) + 1 :])
                break
            if btok in ("--delete", "--remotes"):
                has_delete = has_delete or btok == "--delete"
                has_remote = has_remote or btok == "--remotes"
            elif btok.startswith("-") and not btok.startswith("--"):
                if "d" in btok[1:] or "D" in btok[1:]:
                    has_delete = True
                if "r" in btok[1:]:
                    has_remote = True
            elif not btok.startswith("-"):
                b_pos.append(btok)
        if has_delete and has_remote:
            for ref in b_pos:
                ref_tail = ref.rsplit("/", 1)[-1]
                if ref_tail in ("main", "master"):
                    return f"Blocked 'git branch -dr {ref}' deletion of protected remote-tracking ref."
    elif subcmd == "update-ref" and subcmd_idx >= 0:
        u_args = tokens[subcmd_idx + 1 :]
        has_del = any(t == "-d" or (t.startswith("-") and not t.startswith("--") and "d" in t[1:]) for t in u_args)
        u_pos: list[str] = []
        ui = 0
        un = len(u_args)
        while ui < un:
            ua = u_args[ui]
            if ua == "--":
                u_pos.extend(u_args[ui + 1 :])
                break
            if ua == "--stdin":
                return "Blocked 'git update-ref --stdin' batch reference mutation."
            if ua == "-m":
                ui += 2
                continue
            if ua.startswith("-"):
                ui += 1
                continue
            u_pos.append(ua)
            ui += 1
        for uarg in u_pos:
            if re.match(r"^(?:refs/remotes/[^/]+|refs/heads)/(?:main|master)$", uarg) or uarg in ("HEAD", "@"):
                if has_del and re.match(r"^refs/remotes/[^/]+/(?:main|master)$", uarg):
                    return f"Blocked 'git update-ref -d {uarg}' deletion of protected remote-tracking ref."
                return f"Blocked 'git update-ref {uarg}' mutation of protected reference."
    elif subcmd == "clone" and subcmd_idx >= 0:
        c_args = tokens[subcmd_idx + 1 :]
        ci = 0
        cn = len(c_args)
        clone_val_short = set("obcj")
        clone_val_long = (
            "--origin",
            "--branch",
            "--config",
            "--jobs",
            "--depth",
            "--shallow-since",
            "--shallow-exclude",
            "--reference",
            "--reference-if-able",
            "--separate-git-dir",
            "--template",
            "--filter",
            "--bundle-uri",
            "--server-option",
        )
        while ci < cn:
            ct = c_args[ci]
            if ct == "--":
                break
            if ct == "-u":
                return "Blocked 'git clone -u' external command execution override."
            if ct == "--config":
                kv = c_args[ci + 1] if ci + 1 < cn else ""
                if _is_blocked_git_config_key(kv):
                    return f"Blocked 'git clone --config {kv.split('=', 1)[0].strip().lower()}' config override."
                ci += 2
                continue
            if ct.startswith("--config="):
                kv = ct[len("--config=") :]
                if _is_blocked_git_config_key(kv):
                    return f"Blocked 'git clone --config {kv.split('=', 1)[0].strip().lower()}' config override."
                ci += 1
                continue
            if ct.startswith("-") and not ct.startswith("--") and len(ct) > 1:
                for pos, ch in enumerate(ct[1:]):
                    rem = ct[1 + pos + 1 :]
                    if ch == "u":
                        return "Blocked 'git clone -u' external command execution override."
                    if ch == "c":
                        kv = rem if rem else (c_args[ci + 1] if ci + 1 < cn else "")
                        if _is_blocked_git_config_key(kv):
                            return f"Blocked 'git clone -c {kv.split('=', 1)[0].strip().lower()}' config override."
                    if ch in clone_val_short:
                        if not rem:
                            ci += 1
                        break
                ci += 1
                continue
            if ct in clone_val_long:
                ci += 2
                continue
            ci += 1

    for t in tokens[max(1, subcmd_idx + 1) :]:
        if t == "--":
            break
        if t in ("--upload-pack", "--receive-pack", "--exec") or t.startswith(("--upload-pack=", "--receive-pack=", "--exec=")):
            return f"Blocked 'git {t.split('=', 1)[0]}' external command execution override."
    return None


def _check_gh_api_bypass(tokens: list[str], raw_words: Optional[list[_RawWord]] = None) -> Optional[str]:
    """Detect ``gh alias set/import`` and ``gh api`` write requests to protected endpoints."""
    if len(tokens) >= 3 and tokens[1] == "alias" and tokens[2] in ("set", "import"):
        return f"Blocked 'gh alias' ({tokens[2]}) command alias override."
    if len(tokens) < 2 or tokens[1] != "api":
        return None
    method: Optional[str] = None
    has_write_flag = False
    has_graphql_file_or_mutation = False
    has_dynamic_query_or_ep = False
    endpoints: list[str] = []
    endpoint_raw_flags: list[bool] = []
    gh_val_flags = ("-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "--cache", "-R", "--repo", "-p", "--preview")
    gh_write_flags = ("-f", "-F", "--field", "--raw-field", "--input")
    j = 2
    n = len(tokens)
    while j < n:
        tok = tokens[j]
        tok_has_exp = bool(raw_words and j < len(raw_words) and (raw_words[j][3] or raw_words[j][4]))
        if tok == "--":
            for k in range(j + 1, n):
                endpoints.append(tokens[k])
                endpoint_raw_flags.append(bool(raw_words and k < len(raw_words) and (raw_words[k][3] or raw_words[k][4])))
            break
        if tok in ("-X", "--method"):
            if j + 1 < n:
                method = tokens[j + 1].upper()
            j += 2
            continue
        if tok.startswith("--method="):
            method = tok.split("=", 1)[1].upper()
            j += 1
            continue
        if tok in gh_write_flags:
            has_write_flag = True
            val = tokens[j + 1] if j + 1 < n else ""
            val_exp = bool(raw_words and (j + 1) < len(raw_words) and (raw_words[j + 1][3] or raw_words[j + 1][4]))
            if val_exp and ("query" in val.lower() or tok in ("-f", "-F", "--field", "--raw-field")):
                has_dynamic_query_or_ep = True
            if tok == "--input" or (tok in ("-F", "--field") and "=@" in val) or re.search(r"\bmutation\b", val, re.IGNORECASE):
                has_graphql_file_or_mutation = True
            j += 2
            continue
        if tok.startswith(("--field=", "--raw-field=", "--input=")):
            has_write_flag = True
            if tok_has_exp:
                has_dynamic_query_or_ep = True
            if tok.startswith("--input=") or (tok.startswith("--field=") and "=@" in tok) or re.search(r"\bmutation\b", tok, re.IGNORECASE):
                has_graphql_file_or_mutation = True
            j += 1
            continue
        if tok in gh_val_flags:
            j += 2
            continue
        if tok.startswith(("--header=", "--jq=", "--template=", "--hostname=", "--cache=", "--repo=", "--preview=")):
            j += 1
            continue
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            flags = tok[1:]
            skip_next = False
            for pos, ch in enumerate(flags):
                rem = flags[pos + 1 :]
                if ch == "X":
                    if rem:
                        method = rem.upper()
                    elif j + 1 < n:
                        method = tokens[j + 1].upper()
                        skip_next = True
                    break
                if ch in ("f", "F"):
                    has_write_flag = True
                    val = rem if rem else (tokens[j + 1] if j + 1 < n else "")
                    val_exp = tok_has_exp if rem else bool(raw_words and (j + 1) < len(raw_words) and (raw_words[j + 1][3] or raw_words[j + 1][4]))
                    if val_exp:
                        has_dynamic_query_or_ep = True
                    if (ch == "F" and "=@" in val) or re.search(r"\bmutation\b", val, re.IGNORECASE):
                        has_graphql_file_or_mutation = True
                    if not rem:
                        skip_next = True
                    break
                if ch in ("H", "q", "t", "R", "p"):
                    if not rem:
                        skip_next = True
                    break
            j += 2 if skip_next else 1
            continue
        if tok.startswith("-"):
            j += 1
            continue
        endpoints.append(tok)
        endpoint_raw_flags.append(tok_has_exp)
        j += 1

    is_write = (method not in ("GET", "HEAD")) if method is not None else has_write_flag
    for ep, ep_exp in zip(endpoints, endpoint_raw_flags):
        try:
            parsed_path = urllib.parse.urlsplit(ep).path
        except ValueError:
            parsed_path = ep.split("?", 1)[0].split("#", 1)[0]
        raw_ep_path = urllib.parse.unquote(parsed_path)
        norm_path = posixpath.normpath("/" + raw_ep_path.lstrip("/")).strip("/").lower()
        if (norm_path == "graphql" or norm_path.endswith("/graphql")) and (
            has_graphql_file_or_mutation or has_dynamic_query_or_ep or (method is not None and method not in ("GET", "HEAD", "POST"))
        ):
            return "Blocked 'gh api graphql' mutation or uninspectable input."
        if is_write and ep_exp:
            return f"Blocked 'gh api' write request to dynamic endpoint '{ep}'."
        if is_write and re.search(r"(?:^|/)(pulls|merges|git/refs|refs|contents|merge-upstream)(?:/|$)", norm_path):
            return f"Blocked 'gh api' write request to protected GitHub endpoint '{ep}'."
    return None


def _is_gh_pr_subcommand(seg: list[str], subcmd: str) -> bool:
    """Return ``True`` when ``seg`` invokes ``gh pr <subcmd>``, skipping flags like ``-R/--repo``."""
    n = len(seg)
    i = 1
    pr_idx = -1
    gh_val_flags = ("-R", "--repo", "--hostname")
    while i < n:
        tok = seg[i]
        if tok == "--":
            break
        if tok in gh_val_flags:
            i += 2
            continue
        if tok.startswith(("--repo=", "--hostname=")):
            i += 1
            continue
        if tok.startswith("-R") and len(tok) > 2:
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok == "pr":
            pr_idx = i
        break
    if pr_idx < 0:
        return False
    j = pr_idx + 1
    while j < n:
        tok = seg[j]
        if tok == "--":
            break
        if tok in ("-R", "--repo"):
            j += 2
            continue
        if tok.startswith("--repo="):
            j += 1
            continue
        if tok.startswith("-R") and len(tok) > 2:
            j += 1
            continue
        if tok.startswith("-"):
            j += 1
            continue
        return tok == subcmd
    return False


def _is_gh_pr_create(seg: list[str]) -> bool:
    """Return ``True`` when ``seg`` invokes ``gh pr create``, skipping flags like ``-R/--repo``."""
    return _is_gh_pr_subcommand(seg, "create")


def _check_http_client_bypass(
    cmd_base: str,
    raw_seg: str,
    tokens: list[str],
    in_piped_stdin: bool,
    cwds: Optional[list[Path]],
    written_targets: Optional[set[str]],
) -> Optional[str]:
    """Detect ``curl`` and ``wget`` write requests targeting ``api.github.com``."""
    groups: list[list[str]] = [[]]
    if cmd_base == "curl":
        for tok in tokens[1:]:
            if tok in ("--next", "-:"):
                groups.append([])
            else:
                groups[-1].append(tok)
    else:
        groups = [tokens[1:]]

    curl_write_long = (
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-ascii",
        "--data-urlencode",
        "--form",
        "--form-string",
        "--json",
        "--upload-file",
        "--expand-data",
        "--expand-data-raw",
        "--expand-data-binary",
        "--expand-data-ascii",
        "--expand-data-urlencode",
        "--expand-json",
        "--expand-form",
        "--expand-form-string",
    )
    curl_val_long = (
        "--user-agent",
        "--header",
        "--output",
        "--user",
        "--referer",
        "--cookie",
        "--cookie-jar",
        "--write-out",
        "--proxy",
        "--proxy-user",
        "--cert",
        "--dump-header",
        "--max-time",
        "--range",
        "--url",
        "--connect-to",
        "--resolve",
        "--ftp-port",
        "--quote",
        "--speed-limit",
        "--speed-time",
        "--telnet-option",
        "--time-cond",
        "--continue-at",
        "--interface",
        "--cacert",
        "--capath",
        "--key",
        "--pass",
        "--oauth2-bearer",
        "--noproxy",
        "--trace",
        "--trace-ascii",
        "--stderr",
        "--etag-save",
        "--etag-compare",
        "--unix-socket",
        "--abstract-unix-socket",
        "--netrc-file",
        "--dns-servers",
    )
    curl_bool_long = frozenset(
        (
            "--silent",
            "--verbose",
            "--insecure",
            "--location",
            "--fail",
            "--fail-with-body",
            "--compressed",
            "--show-error",
            "--head",
            "--include",
            "--get",
            "--globoff",
            "--remote-name",
            "--remote-header-name",
            "--remote-time",
            "--netrc",
            "--no-buffer",
            "--parallel",
            "--proxytunnel",
            "--disable",
            "--append",
            "--use-ascii",
            "--http1.1",
            "--http2",
            "--ipv4",
            "--ipv6",
        )
    )
    curl_other_val_short = "AbcCDeEHmoPQrtUuwxyYz"
    wget_write_long = ("--post-data", "--post-file", "--body-data", "--body-file")
    wget_val_long = (
        "--user-agent",
        "--output-document",
        "--output-file",
        "--append-output",
        "--directory-prefix",
        "--timeout",
        "--tries",
        "--header",
        "--referer",
        "--user",
        "--password",
        "--http-user",
        "--http-password",
        "--load-cookies",
        "--save-cookies",
        "--bind-address",
        "--ca-certificate",
        "--ca-directory",
        "--exclude-domains",
        "--domains",
        "--accept",
        "--reject",
        "--wait",
        "--limit-rate",
    )
    wget_bool_long = frozenset(
        (
            "--quiet",
            "--verbose",
            "--no-verbose",
            "--continue",
            "--no-check-certificate",
            "--spider",
            "--server-response",
            "--content-disposition",
            "--timestamping",
            "--recursive",
            "--no-parent",
            "--mirror",
        )
    )
    wget_other_val_short = "UOoaPTt"

    for grp in groups:
        explicit_method: Optional[str] = None
        has_write_method = False
        has_implicit_write = False
        has_upload_or_json = False
        has_get_flag = False
        has_globoff = False
        has_variable_or_expand_url = False
        after_unknown_long = False
        curl_cfg_files: list[str] = []
        wget_input_files: list[str] = []
        wget_config_files: list[str] = []
        wget_exec_cmds: list[str] = []
        j = 0
        gn = len(grp)
        while j < gn:
            tok = grp[j]
            if after_unknown_long:
                after_unknown_long = False
                if tok == "--":
                    break
                if tok in ("-G", "--get", "--no-get", "-g", "--globoff", "--no-globoff") or not tok.startswith("-"):
                    j += 1
                    continue
            if tok == "--":
                break
            if tok in ("-X", "--request", "--method"):
                if j + 1 < gn:
                    mval = grp[j + 1].upper()
                    explicit_method = mval
                    if mval not in ("GET", "HEAD"):
                        has_write_method = True
                j += 2
                continue
            if tok.startswith(("--request=", "--method=")):
                mval = tok.split("=", 1)[1].upper()
                explicit_method = mval
                if mval not in ("GET", "HEAD"):
                    has_write_method = True
                j += 1
                continue
            if cmd_base == "curl":
                if tok == "--globoff":
                    has_globoff = True
                    j += 1
                    continue
                if tok == "--no-globoff":
                    has_globoff = False
                    j += 1
                    continue
                if tok in ("-G", "--get"):
                    has_get_flag = True
                    j += 1
                    continue
                if tok == "--no-get":
                    has_get_flag = False
                    j += 1
                    continue
                if tok == "--expand-config" or tok.startswith("--expand-config="):
                    return "Blocked uninspectable 'curl --expand-config' execution."
                if tok in ("--variable", "--expand-url"):
                    has_variable_or_expand_url = True
                    j += 2
                    continue
                if tok.startswith(("--variable=", "--expand-url=")):
                    has_variable_or_expand_url = True
                    j += 1
                    continue
                if tok == "--expand-request":
                    has_variable_or_expand_url = True
                    has_write_method = True
                    j += 2
                    continue
                if tok.startswith("--expand-request="):
                    has_variable_or_expand_url = True
                    has_write_method = True
                    j += 1
                    continue
                if tok in ("-K", "--config"):
                    curl_cfg_files.append(grp[j + 1] if j + 1 < gn else "-")
                    j += 2
                    continue
                if tok.startswith("--config="):
                    curl_cfg_files.append(tok[len("--config=") :])
                    j += 1
                    continue
                if tok in curl_write_long:
                    has_implicit_write = True
                    if tok.startswith("--expand-"):
                        has_variable_or_expand_url = True
                    if tok in ("--form", "--form-string", "--json", "--upload-file", "--expand-json", "--expand-form", "--expand-form-string"):
                        has_upload_or_json = True
                    j += 2
                    continue
                if tok.startswith(tuple(f + "=" for f in curl_write_long)):
                    has_implicit_write = True
                    if tok.startswith("--expand-"):
                        has_variable_or_expand_url = True
                    if tok.startswith(("--form=", "--form-string=", "--json=", "--upload-file=", "--expand-json=", "--expand-form=", "--expand-form-string=")):
                        has_upload_or_json = True
                    j += 1
                    continue
                if tok.startswith("--expand-"):
                    has_variable_or_expand_url = True
                    j += 1 if "=" in tok else 2
                    continue
                if tok in curl_val_long:
                    j += 2
                    continue
                if tok.startswith("--"):
                    if "=" not in tok and tok not in curl_bool_long:
                        after_unknown_long = True
                    j += 1
                    continue
                if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                    flags = tok[1:]
                    skip_next = False
                    for pos, ch in enumerate(flags):
                        rem = flags[pos + 1 :]
                        if ch == "g":
                            has_globoff = True
                        elif ch == "G":
                            has_get_flag = True
                        elif ch == "K":
                            if rem:
                                curl_cfg_files.append(rem)
                            elif j + 1 < gn:
                                curl_cfg_files.append(grp[j + 1])
                                skip_next = True
                            else:
                                curl_cfg_files.append("-")
                            break
                        elif ch == "X":
                            mval = rem.upper() if rem else (grp[j + 1].upper() if j + 1 < gn else "")
                            if mval:
                                explicit_method = mval
                                if mval not in ("GET", "HEAD"):
                                    has_write_method = True
                            if not rem and j + 1 < gn:
                                skip_next = True
                            break
                        elif ch in ("d", "F", "T"):
                            has_implicit_write = True
                            if ch in ("F", "T"):
                                has_upload_or_json = True
                            if not rem:
                                skip_next = True
                            break
                        elif ch in curl_other_val_short:
                            if not rem:
                                skip_next = True
                            break
                    j += 2 if skip_next else 1
                    continue
            else:
                if tok in ("-e", "--execute"):
                    if j + 1 < gn:
                        wget_exec_cmds.append(grp[j + 1])
                    j += 2
                    continue
                if tok.startswith("--execute="):
                    wget_exec_cmds.append(tok[len("--execute=") :])
                    j += 1
                    continue
                if tok == "--config":
                    wget_config_files.append(grp[j + 1] if j + 1 < gn else "-")
                    j += 2
                    continue
                if tok.startswith("--config="):
                    wget_config_files.append(tok[len("--config=") :])
                    j += 1
                    continue
                if tok in wget_write_long:
                    has_implicit_write = True
                    j += 2
                    continue
                if tok.startswith(tuple(f + "=" for f in wget_write_long)):
                    has_implicit_write = True
                    j += 1
                    continue
                if tok in ("-i", "--input-file"):
                    wget_input_files.append(grp[j + 1] if j + 1 < gn else "-")
                    j += 2
                    continue
                if tok.startswith("--input-file="):
                    wget_input_files.append(tok[len("--input-file=") :])
                    j += 1
                    continue
                if tok in wget_val_long:
                    j += 2
                    continue
                if tok.startswith("--"):
                    if "=" not in tok and tok not in wget_bool_long:
                        after_unknown_long = True
                    j += 1
                    continue
                if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
                    flags = tok[1:]
                    skip_next = False
                    for pos, ch in enumerate(flags):
                        rem = flags[pos + 1 :]
                        if ch == "i":
                            if rem:
                                wget_input_files.append(rem)
                            elif j + 1 < gn:
                                wget_input_files.append(grp[j + 1])
                                skip_next = True
                            else:
                                wget_input_files.append("-")
                            break
                        if ch == "e":
                            if rem:
                                wget_exec_cmds.append(rem)
                            elif j + 1 < gn:
                                wget_exec_cmds.append(grp[j + 1])
                                skip_next = True
                            break
                        if ch in wget_other_val_short:
                            if not rem:
                                skip_next = True
                            break
                    j += 2 if skip_next else 1
                    continue
            j += 1

        if cmd_base == "curl" and curl_cfg_files:
            for cfg_path in curl_cfg_files:
                cfg_state = {"has_write": False}
                targets_gh, uninspectable = _inspect_url_file(
                    cfg_path, cwds, in_piped_stdin, raw_seg, written_targets=written_targets, is_curl_cfg=True, cfg_state=cfg_state
                )
                if cfg_state["has_write"]:
                    has_write_method = True
                if targets_gh:
                    return "Blocked 'curl' config file targeting api.github.com."
                if uninspectable:
                    return "Blocked uninspectable 'curl --config' execution."
        if cmd_base == "wget":
            for ecmd in wget_exec_cmds:
                ecmd_str = ecmd.strip()
                norm_e = ecmd_str.lower().replace("-", "").replace("_", "")
                ekey = norm_e.split("=", 1)[0].strip()
                eval_v = norm_e.split("=", 1)[1].strip() if "=" in norm_e else ""
                eval_orig = ecmd_str.split("=", 1)[1].strip().strip("\"'") if "=" in ecmd_str else ""
                if ekey in ("postdata", "postfile", "bodydata", "bodyfile"):
                    has_implicit_write = True
                elif ekey in ("input", "inputfile"):
                    has_implicit_write = True
                    if eval_orig:
                        wget_input_files.append(eval_orig)
                elif ekey == "method" and eval_v.upper() not in ("GET", "HEAD", ""):
                    has_write_method = True
            for cfg_path in wget_config_files:
                cfg_state = {"has_write": False, "input_files": []}
                targets_gh, uninspectable = _inspect_url_file(
                    cfg_path, cwds, in_piped_stdin, raw_seg, written_targets=written_targets, is_curl_cfg=True, cfg_state=cfg_state
                )
                if cfg_state["has_write"]:
                    has_write_method = True
                wget_input_files.extend(cfg_state.get("input_files", []))
                if targets_gh:
                    return "Blocked 'wget' config file targeting api.github.com."
                if uninspectable:
                    return "Blocked uninspectable 'wget --config' execution."

        host_check_allow_glob = (cmd_base == "curl") and (not has_globoff)
        method_forces_write = has_write_method or (
            explicit_method is not None and explicit_method not in ("GET", "HEAD")
        )
        if cmd_base == "curl":
            effective_implicit = has_implicit_write and not (
                has_get_flag and not has_upload_or_json and not has_write_method
            )
            is_write = effective_implicit or method_forces_write
        else:
            is_write = has_implicit_write or method_forces_write

        if cmd_base == "curl" and is_write and has_variable_or_expand_url:
            return "Blocked 'curl' write request with dynamic --variable/--expand-url expansion."
        if cmd_base == "wget" and is_write and wget_input_files:
            for inp in wget_input_files:
                targets_gh, uninspectable = _inspect_url_file(
                    inp, cwds, in_piped_stdin, raw_seg, written_targets=written_targets
                )
                if targets_gh:
                    return "Blocked 'wget' input file targeting api.github.com."
                if uninspectable:
                    return "Blocked uninspectable 'wget --input-file' write execution."
        if is_write and any(_has_github_api_host(tok, allow_glob=host_check_allow_glob) for tok in grp):
            return f"Blocked '{cmd_base}' write request targeting api.github.com."
    return None


def _detect_direct_shell_bypass(
    raw_seg: str,
    tokens: list[str],
    delim: str = "",
    prev_delim: str = "",
    in_piped_group: bool = False,
    cwds: Optional[list[Path]] = None,
    written_targets: Optional[set[str]] = None,
    inherited_stdin_redir: bool = False,
    *,
    pre_raw_words: Optional[list[_RawWord]] = None,
    pre_rem_words: Optional[list[_RawWord]] = None,
    pre_wrapper_err: Optional[str] = None,
    pre_cmd_info: Optional[_CmdInfo] = None,
    has_pre_wrappers: bool = False,
) -> Optional[str]:
    """Detect direct shell, git config/alias, xargs, and GitHub API write bypass vectors."""
    if has_pre_wrappers:
        raw_words = pre_raw_words if pre_raw_words is not None else []
        rem_words = pre_rem_words if pre_rem_words is not None else raw_words
        env_err = pre_wrapper_err
        cmd_info = pre_cmd_info
    else:
        raw_words = _scan_words_with_expansion(_strip_unquoted_redirections(raw_seg))
        rem_words, env_err, cmd_info, _, _, _ = _parse_segment_wrappers(raw_words)

    if env_err:
        return env_err

    if cmd_info is not None:
        cmd_word, was_quoted, has_exp, has_ansi_c, has_glob = cmd_info
        if has_ansi_c:
            return f"Blocked ANSI-C $'...' quoting in command position: '{cmd_word}'."
        if has_glob:
            return f"Blocked glob or brace expansion in command position: '{cmd_word}'."
        if has_exp or not was_quoted:
            if (cmd_word == "$" and delim == "(") or re.search(r"\$[A-Za-z_0-9@*?#!\-{(`]|`", cmd_word):
                return f"Blocked dynamic variable or command substitution in command position: '{cmd_word}'."

    if delim == "(" and raw_seg.rstrip().endswith(("<", ">")):
        return "Blocked process substitution in command position."

    if not tokens:
        return None
    cmd_base = os.path.basename(tokens[0])
    in_piped_stdin = in_piped_group or (prev_delim in ("|", "|&"))

    if cmd_base in _GUARDED_BRACE_CMDS:
        for rw_tok, _, _, _, _, rw_glob in raw_words:
            if rw_glob and "{" in rw_tok and "}" in rw_tok and ("," in rw_tok or ".." in rw_tok):
                return f"Blocked unexpanded brace expansion in guarded '{cmd_base}' arguments."

    if tokens[0].startswith(("<(", ">(")):
        return "Blocked process substitution in command position."

    err = _check_shell_wrapper_and_stdin_bypass(cmd_base, tokens, raw_seg, delim, in_piped_stdin, inherited_stdin_redir)
    if err:
        return err

    if cmd_base == "git":
        return _check_git_bypass(tokens)
    if cmd_base == "gh":
        return _check_gh_api_bypass(tokens, rem_words)
    if cmd_base in ("curl", "wget"):
        return _check_http_client_bypass(cmd_base, raw_seg, tokens, in_piped_stdin, cwds, written_targets)
    return None


def _has_unclosed_shell_quotes(raw_seg: str) -> bool:
    """Return True if ``raw_seg`` has unterminated quotes, ANSI-C strings, nested expansions, or trailing backslash."""
    in_single = False
    in_double = False
    in_ansi_c = False
    escape = False
    i = 0
    n = len(raw_seg)
    while i < n:
        c = raw_seg[i]
        if escape:
            escape = False
            i += 1
            continue
        if in_ansi_c:
            if c == "\\":
                if i + 1 < n:
                    i += 2
                    continue
                return True
            if c == "'":
                in_ansi_c = False
            i += 1
            continue
        if c == "\\" and not in_single:
            escape = True
            i += 1
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == "'":
            in_ansi_c = True
            i += 2
            continue
        if not in_single and not in_double and c == "$" and i + 1 < n and raw_seg[i + 1] == '"':
            in_double = True
            i += 2
            continue
        if c == "'" and not in_double:
            in_single = not in_single
        elif c == '"' and not in_single:
            in_double = not in_double
        elif not in_single:
            if c == "$" and i + 1 < n and raw_seg[i + 1] == "(":
                end_pos, ok = _skip_cmd_sub_span(raw_seg, i)
                if not ok:
                    return True
                i = end_pos
                continue
            if c == "$" and i + 1 < n and raw_seg[i + 1] == "{":
                end_pos, ok = _skip_param_exp_span(raw_seg, i, in_double)
                if not ok:
                    return True
                i = end_pos
                continue
            if c == "`":
                end_pos, ok = _skip_backtick_span(raw_seg, i)
                if not ok:
                    return True
                i = end_pos
                continue
        i += 1
    return in_single or in_double or in_ansi_c or escape


def _expand_shell_c_segments(
    cmd_line: str,
    initial_cwd: Path,
    depth: int = 0,
    from_cond_shell: bool = False,
    inherited_stdin_redir: bool = False,
    parent_shell: str = "",
    written_targets: Optional[set[str]] = None,
) -> tuple[list[tuple[list[str], list[Path], str, bool, bool]], Optional[str]]:
    """Recursively expand ``bash/sh/zsh/dash -c`` and command substitutions up to ``MAX_SHELL_RECURSION_DEPTH``."""
    if depth > MAX_SHELL_RECURSION_DEPTH:
        return ([], f"Blocked nested shell execution exceeding max recursion depth ({MAX_SHELL_RECURSION_DEPTH}).")

    raw_segments, unquoted_heredocs, unterminated_heredoc = _tokenize_raw_segments_with_heredocs(cmd_line)
    if unterminated_heredoc:
        return ([], "Blocked unterminated heredoc or malformed shell expansion.")

    expanded: list[tuple[list[str], list[Path], str, bool, bool]] = []
    detailed = _iter_command_segments_with_possible_cwds_detailed(
        cmd_line, initial_cwd, pre_tokenized=(raw_segments, unquoted_heredocs)
    )
    prev_delim = ""
    wt_set = written_targets if written_targets is not None else set()
    exec_stdin_redir = inherited_stdin_redir
    saw_sq_cmd_sub = False
    saw_arith_ctx = False
    for seg, cwds, delim, raw_seg, in_cond_block, in_piped_group, seg_heredocs, raw_words, wrapper_err, cmd_info, seg_git_dirs, rem_words in detailed:
        if not seg and _has_unquoted_heredoc(raw_seg):
            if any(w[0] == "exec" and not w[1] for w in raw_words):
                exec_stdin_redir = True
        if (
            re.search(r"'[^']*(?:\$\(|`)", raw_seg)
            or re.search(r'"(?:[^"\\]|\\.)*\\(?:\$\(|`)', raw_seg)
            or re.search(r"(?:^|[^\\])\\\$[\\'\"`]*\(|(?:^|[^\\])\\`", raw_seg)
            or any((not w[3] or w[4]) and ("$(" in w[0] or "`" in w[0]) for w in raw_words)
        ):
            saw_sq_cmd_sub = True
        if (
            "$((" in raw_seg
            or _ARITH_PREFIX_STRIP_RE.sub("", _strip_unquoted_redirections(raw_seg).lstrip()).startswith("((")
            or re.search(r"(?:^|[\s;|&({!])(?:for|if|elif|while|until|then|else|do|time|coproc|function)\b[^\n;]*\(\(", raw_seg)
            or re.search(r"\[\[[^\]]+\s-(?:eq|ne|lt|le|gt|ge)\s", raw_seg)
            or re.search(r"\$\{[A-Za-z_][A-Za-z_0-9]*\[[^\]]+\]", raw_seg)
            or re.search(r"\$\{(?:[A-Za-z_][A-Za-z_0-9]*|[@*]|[0-9]+):(?![-=+?])[^}]+\}", raw_seg)
            or any("$((" in hb for hb in seg_heredocs)
            or (seg and seg[0] == "let")
            or (seg and seg[0] in ("declare", "typeset", "local", "readonly") and any(t.startswith("-") and not t.startswith("--") and "i" in t[1:] for t in seg[1:]))
        ):
            saw_arith_ctx = True
        if saw_sq_cmd_sub and saw_arith_ctx:
            return ([], "Blocked arithmetic evaluation combined with command-substitution string (variable indirection risk).")

        bypass_reason = _detect_direct_shell_bypass(
            raw_seg,
            seg,
            delim=delim,
            prev_delim=prev_delim,
            in_piped_group=in_piped_group,
            cwds=cwds,
            written_targets=wt_set,
            inherited_stdin_redir=exec_stdin_redir,
            pre_raw_words=raw_words,
            pre_rem_words=rem_words,
            pre_wrapper_err=wrapper_err,
            pre_cmd_info=cmd_info,
            has_pre_wrappers=True,
        )
        if bypass_reason:
            return ([], bypass_reason)
        wt_set.update(_extract_output_redirect_targets(raw_seg, cwds))
        if seg:
            seg_exe = os.path.basename(seg[0])
            if seg_exe in ("tee", "cp", "mv", "dd", "install", "python", "python3") or (
                seg_exe in ("sed", "perl") and any(t == "-i" or t.startswith("-i") for t in seg[1:])
            ):
                wt_set.add("*")

        if parent_shell in ("sh", "dash", "ash"):
            core_sh = _strip_unquoted_redirections(raw_seg).strip()
            core_sh = _ARITH_PREFIX_STRIP_RE.sub("", core_sh).strip()
            if core_sh.startswith("((") and core_sh.endswith("))"):
                for seg_cwd in cwds:
                    sub_segs, sub_deny = _expand_shell_c_segments(
                        core_sh[2:-2],
                        seg_cwd,
                        depth + 1,
                        from_cond_shell=True,
                        parent_shell=parent_shell,
                        written_targets=wt_set,
                    )
                    if sub_deny:
                        return ([], sub_deny)
                    expanded.extend(sub_segs)

        subs, malformed_sub = _extract_cmd_substitutions(raw_seg)
        if malformed_sub:
            return ([], "Blocked malformed or unterminated command substitution.")
        if _has_unclosed_shell_quotes(raw_seg):
            return ([], "Blocked malformed or unterminated shell quote command.")
        for sub_cmd in subs:
            for seg_cwd in cwds:
                sub_segs, sub_deny = _expand_shell_c_segments(
                    sub_cmd,
                    seg_cwd,
                    depth + 1,
                    from_cond_shell=True,
                    parent_shell=parent_shell,
                    written_targets=wt_set,
                )
                if sub_deny:
                    return ([], sub_deny)
                expanded.extend(sub_segs)

        for hbody in seg_heredocs:
            h_subs, h_bad = _extract_cmd_substitutions(hbody, heredoc_mode=True)
            if h_bad:
                return ([], "Blocked malformed or unterminated command substitution in heredoc.")
            for h_cmd in h_subs:
                for seg_cwd in cwds:
                    sub_segs, sub_deny = _expand_shell_c_segments(
                        h_cmd,
                        seg_cwd,
                        depth + 1,
                        from_cond_shell=True,
                        parent_shell=parent_shell,
                        written_targets=wt_set,
                    )
                    if sub_deny:
                        return ([], sub_deny)
                    expanded.extend(sub_segs)

        payload = _extract_shell_c_payload(seg)
        if payload is not None:
            if not payload.strip():
                return ([], "Blocked empty or missing shell -c payload.")
            outer_cond = from_cond_shell or in_cond_block or (prev_delim in ("||", "|", "|&")) or (delim in ("||", "|", "|&", "&"))
            child_stdin_redir = exec_stdin_redir or _has_unquoted_heredoc(raw_seg) or in_piped_group or (prev_delim in ("|", "|&"))
            child_shell = os.path.basename(seg[0])
            for seg_cwd in cwds:
                sub_segs, sub_deny = _expand_shell_c_segments(
                    payload,
                    seg_cwd,
                    depth + 1,
                    from_cond_shell=outer_cond,
                    inherited_stdin_redir=child_stdin_redir,
                    parent_shell=child_shell,
                    written_targets=wt_set,
                )
                if sub_deny:
                    return ([], sub_deny)
                expanded.extend(sub_segs)
            prev_delim = delim
            continue

        out_seg = list(seg)
        if out_seg and os.path.basename(out_seg[0]) == "git":
            gd_val, gcd_val, gwt_val = seg_git_dirs
            injected: list[str] = []
            if gd_val is not None:
                injected.extend(["--git-dir", gd_val])
            if gcd_val is not None and gd_val is None:
                injected.extend(["--git-dir", gcd_val])
            if gwt_val is not None:
                injected.extend(["--work-tree", gwt_val])
            if injected:
                out_seg = [out_seg[0], *injected, *out_seg[1:]]
            gi = 1
            gn = len(out_seg)
            dyn_git_dir = False
            git_sub = ""
            while gi < gn:
                gtok = out_seg[gi]
                if gtok in ("--git-dir", "--work-tree"):
                    if gi + 1 < gn and "$" in out_seg[gi + 1]:
                        dyn_git_dir = True
                    gi += 2
                    continue
                if gtok.startswith(("--git-dir=", "--work-tree=")):
                    if "$" in gtok.split("=", 1)[1]:
                        dyn_git_dir = True
                    gi += 1
                    continue
                if gtok in ("-C", "-c", "--namespace", "--super-prefix", "--config-env", "--attr-source"):
                    gi += 2
                    continue
                if (gtok.startswith("-C") or gtok.startswith("-c")) and len(gtok) > 2:
                    gi += 1
                    continue
                if gtok.startswith(("--namespace=", "--super-prefix=", "--config-env=", "--attr-source=")):
                    gi += 1
                    continue
                if gtok.startswith("-"):
                    gi += 1
                    continue
                git_sub = gtok
                break
            if dyn_git_dir and git_sub in ("push", "merge", "config", "checkout", "switch", "symbolic-ref"):
                return ([], "Blocked git command with dynamic --git-dir/--work-tree/GIT_DIR override.")
        expanded.append((out_seg, cwds, delim, in_cond_block, from_cond_shell))
        prev_delim = delim

    return (expanded, None)


def _parse_git_branch_switch(
    seg: list[str], subcmd: str, subcmd_idx: int, seg_ws: Optional[Path] = None
) -> tuple[Optional[str], bool]:
    """Return ``(branch_name, proven_branch_switch)`` for ``git checkout`` / ``git switch`` / ``git symbolic-ref HEAD``."""
    if subcmd_idx < 0:
        return None, False
    if subcmd == "symbolic-ref":
        args = seg[subcmd_idx + 1 :]
        pos_args: list[str] = []
        i = 0
        saw_dd = False
        while i < len(args):
            tok = args[i]
            if not saw_dd and tok == "--":
                saw_dd = True
                i += 1
                continue
            if not saw_dd and _short_flag_needs_next_arg(tok, "m"):
                i += 2
                continue
            if not saw_dd and tok.startswith("-"):
                i += 1
                continue
            pos_args.append(tok)
            i += 1
        if len(pos_args) >= 2 and pos_args[0] == "HEAD":
            ref = pos_args[1]
            if ref.startswith("refs/heads/"):
                return ref[len("refs/heads/") :], True
        return None, False
    if subcmd not in ("checkout", "switch"):
        return None, False
    args = seg[subcmd_idx + 1 :]
    if not args:
        return None, False

    create_long = ("--orphan",) if subcmd == "checkout" else ("--create", "--force-create", "--orphan")
    val_flags = ("--conflict", "--pathspec-from-file", "--unified", "--inter-hunk-context")
    create_chars = ("b", "B") if subcmd == "checkout" else ("c", "C")

    i = 0
    n = len(args)
    created_branch: Optional[str] = None
    pos_args = []
    saw_checkout_dd = False
    saw_end_opts = False
    is_detach = False
    is_file_restore = False
    has_track = False

    while i < n:
        tok = args[i]
        if not saw_end_opts and tok == "--":
            if subcmd == "checkout":
                if i + 1 < n:
                    saw_checkout_dd = True
                break
            saw_end_opts = True
            i += 1
            continue
        if not saw_end_opts and tok in create_long:
            if i + 1 < n:
                created_branch = args[i + 1]
            i += 2
            continue
        if not saw_end_opts and tok.startswith(("--create=", "--force-create=", "--orphan=")):
            created_branch = tok.split("=", 1)[1]
            i += 1
            continue
        if not saw_end_opts and (tok == "--track" or tok.startswith("--track=")):
            has_track = True
            i += 1
            continue
        if not saw_end_opts and tok == "--detach":
            is_detach = True
            i += 1
            continue
        if not saw_end_opts and subcmd == "checkout" and tok in ("--ours", "--theirs", "--patch"):
            is_file_restore = True
            i += 1
            continue
        if not saw_end_opts and tok in val_flags:
            i += 2
            continue
        if not saw_end_opts and tok.startswith(("--conflict=", "--pathspec-from-file=", "--unified=", "--inter-hunk-context=")):
            i += 1
            continue
        if not saw_end_opts and tok.startswith("--"):
            i += 1
            continue
        if not saw_end_opts and tok.startswith("-") and tok != "-":
            flags = tok[1:]
            consumed = False
            for pos, ch in enumerate(flags):
                if ch in create_chars:
                    rem = flags[pos + 1 :]
                    if rem:
                        created_branch = rem
                    elif i + 1 < n:
                        created_branch = args[i + 1]
                        i += 2
                        consumed = True
                    break
                if ch == "t":
                    has_track = True
                elif ch == "d":
                    is_detach = True
                elif subcmd == "checkout" and ch == "p":
                    is_file_restore = True
                elif ch == "U":
                    i += 2 if pos == len(flags) - 1 else 1
                    consumed = True
                    break
            if not consumed:
                i += 1
            continue
        pos_args.append(tok)
        i += 1

    if created_branch is not None:
        return created_branch, True
    if saw_checkout_dd or is_detach or is_file_restore:
        return None, False
    if len(pos_args) == 1:
        target = pos_args[0]
        if target == "-" or re.match(r"^@\{-\d+\}$", target):
            return "-", False
        if has_track:
            if target.startswith("refs/remotes/"):
                parts = target[len("refs/remotes/") :].split("/", 1)
                if len(parts) == 2 and parts[1]:
                    return parts[1], True
            elif target.startswith("remotes/"):
                parts = target[len("remotes/") :].split("/", 1)
                if len(parts) == 2 and parts[1]:
                    return parts[1], True
            elif "/" in target:
                _, tracked = target.split("/", 1)
                if tracked:
                    return tracked, True
        if subcmd == "switch":
            return target, True
        if target in (".", "..", "HEAD", "@") or target.startswith(("./", "../", "/", "HEAD~", "HEAD^", "@~", "@^", "@{")) or ":" in target:
            return None, False
        if seg_ws is not None and seg_ws.is_dir():
            if (seg_ws / target).exists():
                return None, False
            fmt_res = _run_git(seg_ws, ["check-ref-format", "--branch", target])
            ref_res = _run_git(seg_ws, ["show-ref", "--verify", "--quiet", f"refs/heads/{target}"])
            return target, (fmt_res.returncode == 0 and ref_res.returncode == 0)
        return target, False
    return None, False


def extract_install_packages(tokens: list[str]) -> list[str]:
    """Extract normalized package names from npm, pnpm, yarn, dotnet, uv, or cargo install segments."""
    if not tokens:
        return []

    exe = os.path.basename(tokens[0])
    pkgs: list[str] = []

    def _scan_subcmd(verbs: tuple[str, ...], val_flags: tuple[str, ...]) -> Optional[int]:
        i = 1
        while i < len(tokens):
            t = tokens[i]
            if t in verbs:
                return i + 1
            if t in val_flags:
                i += 2
            elif t.startswith("-"):
                i += 1
            else:
                return None
        return None

    def _collect_pkgs(start_idx: Optional[int], val_flags: tuple[str, ...]) -> None:
        if start_idx is None:
            return
        i = start_idx
        while i < len(tokens):
            t = tokens[i]
            if t in val_flags:
                i += 2
            elif t.startswith("-"):
                i += 1
            else:
                pkgs.append(t)
                i += 1

    pkg_specs: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
        "npm": (
            ("install", "i", "add"),
            ("--prefix", "-w", "--workspace", "--registry", "--cache", "--tag"),
        ),
        "pnpm": (
            ("add", "install", "i"),
            ("--dir", "-C", "--filter"),
        ),
        "yarn": (
            ("add",),
            ("--cwd", "--modules-folder", "--cache-folder", "--registry"),
        ),
        "uv": (
            ("add",),
            ("--features", "-F", "-p", "--package", "--target", "--optional", "--python", "--directory", "--project", "--manifest-path"),
        ),
        "cargo": (
            ("add",),
            ("--features", "-F", "-p", "--package", "--target", "--optional", "--python", "--directory", "--project", "--manifest-path"),
        ),
    }

    if exe in pkg_specs:
        verbs, val_flags = pkg_specs[exe]
        _collect_pkgs(_scan_subcmd(verbs, val_flags), val_flags)
    elif exe == "dotnet":
        start_idx: Optional[int] = None
        if len(tokens) > 2 and tokens[1] == "add" and "package" in tokens[2:]:
            start_idx = tokens.index("package", 2) + 1
        elif len(tokens) > 2 and tokens[1] == "package" and tokens[2] == "add":
            start_idx = 3
        if start_idx is not None:
            i = start_idx
            while i < len(tokens):
                t = tokens[i]
                if t in DOTNET_VAL_FLAGS:
                    i += 2
                elif t.startswith("-"):
                    i += 1
                else:
                    pkgs.append(t)
                    break

    cleaned: list[str] = []
    for raw_pkg in pkgs:
        pkg = raw_pkg.strip().strip("'\"")
        if not pkg or pkg.startswith((".", "/", "~", "http:", "https:", "git:", "git+")):
            continue
        if pkg.startswith("@"):
            cleaned.append("@" + pkg[1:].split("@", 1)[0])
        else:
            cleaned.append(pkg.split("@", 1)[0])
    return cleaned


def extract_global_constraints_section(text: str) -> str:
    """Return the concatenated body of all ``## Global Constraints`` sections in a spec."""
    in_sec = False
    sec_lines: list[str] = []
    for line in text.splitlines(keepends=True):
        if GLOBAL_CONSTRAINTS_RE.match(line):
            in_sec = True
            continue
        if in_sec and line.startswith("## "):
            in_sec = False
        if in_sec:
            sec_lines.append(line)
    return "".join(sec_lines)


def build_spec_package_index(workspace: Path, existing_index: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Build or refresh the mtime-keyed cache of ``## Global Constraints`` sections in spec files."""
    specs_dir = workspace / "docs" / "superpowers" / "specs"
    prev_specs = existing_index.get("specs", {}) if isinstance(existing_index, dict) else {}
    specs: dict[str, Any] = {}

    if specs_dir.is_dir():
        for spec_path in sorted(specs_dir.glob("*.md")):
            if not spec_path.is_file():
                continue
            rel = f"docs/superpowers/specs/{spec_path.name}"
            try:
                st = spec_path.stat()
            except OSError:
                continue
            mtime_ns = st.st_mtime_ns
            size = st.st_size
            prev = prev_specs.get(rel)
            if isinstance(prev, dict) and prev.get("mtimeNs") == mtime_ns and prev.get("size") == size:
                specs[rel] = prev
            else:
                raw_text = spec_path.read_text(encoding="utf-8", errors="ignore")
                section = extract_global_constraints_section(raw_text)
                specs[rel] = {
                    "mtimeNs": mtime_ns,
                    "size": size,
                    "sectionText": section,
                }

    return {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "updatedAt": utc_now_iso(),
        "specs": specs,
    }


def has_glossary_section(text: str) -> bool:
    """Return True if Markdown ends with a non-empty Technical Glossary / Teknik Terimler Sözlüğü H2 section."""
    if not text:
        return False

    in_fence = False
    fence_len = 0
    has_h2 = False
    last_h2_is_glossary = False
    seen_sep = False
    data_after_sep = False
    has_bullet_or_row = False

    for raw_line in text.split("\n"):
        line = raw_line.rstrip("\r")
        if in_fence:
            m_close = re.match(r"^[ \t]*(`{3,})[ \t]*$", line)
            if m_close and len(m_close.group(1)) >= fence_len:
                in_fence = False
                fence_len = 0
            continue

        m_open = re.match(r"^[ \t]*(`{3,})", line)
        if m_open:
            in_fence = True
            fence_len = len(m_open.group(1))
            continue

        if line.startswith("## "):
            has_h2 = True
            seen_sep = False
            data_after_sep = False
            has_bullet_or_row = False
            last_h2_is_glossary = bool(GLOSSARY_H2_RE.match(line))
        elif last_h2_is_glossary:
            if re.match(r"^\|[ \t:|-]+\|[ \t]*$", line):
                seen_sep = True
            elif seen_sep:
                if line.startswith("|") and not re.match(r"^\|[ \t]*$", line):
                    data_after_sep = True
            else:
                if re.match(r"^[ \t]*[-*][ \t]+\*\*[^*]+\*\*", line) or re.match(r"^\|[^-]", line):
                    has_bullet_or_row = True

    if not (has_h2 and last_h2_is_glossary):
        return False
    return data_after_sep if seen_sep else has_bullet_or_row


def validate_walkthrough(wt_text: str, diff_files: list[str]) -> tuple[bool, str]:
    """Validate walkthrough Mermaid count, placeholders, and 100% per-file Ne/Neden coverage."""
    if not wt_text:
        return False, "walkthrough file in docs/walkthroughs/*.md is empty."

    lines = [l.rstrip("\r") for l in wt_text.split("\n")]
    in_fence = False
    fence_len = 0
    mermaid_count = 0
    has_file_h2 = False
    in_file_h2 = False
    file_sec_lines: list[tuple[bool, str]] = []
    non_fence_lines: list[str] = []

    for line in lines:
        stripped = line.lstrip(" \t")
        if in_fence:
            m_close = re.match(r"^(`{3,})[ \t]*$", stripped)
            if m_close and len(m_close.group(1)) >= fence_len:
                in_fence = False
                fence_len = 0
            if in_file_h2:
                file_sec_lines.append((True, line))
            continue

        m_open = re.match(r"^(`{3,})(.*)$", stripped)
        if m_open:
            in_fence = True
            fence_len = len(m_open.group(1))
            info = m_open.group(2).strip().lower()
            if info == "mermaid" or info.startswith("mermaid "):
                mermaid_count += 1
            if in_file_h2:
                file_sec_lines.append((True, line))
            continue

        non_fence_lines.append(line)

        if line.startswith("## "):
            if WALKTHROUGH_H2_FILE_RE.match(line):
                has_file_h2 = True
                in_file_h2 = True
                continue
            if in_file_h2:
                in_file_h2 = False

        if in_file_h2:
            file_sec_lines.append((False, line))

    if mermaid_count < 2:
        return (
            False,
            f"walkthrough in docs/walkthroughs/*.md must contain at least 2 Mermaid diagrams (```mermaid); found {mermaid_count}.",
        )

    def strip_inline_code(s: str) -> str:
        return re.sub(r"`[^`]*`", "", s)

    for line in non_fence_lines:
        plain = strip_inline_code(line)
        if line.startswith("#") and "[Özellik / Düzeltme Başlığı]" in plain:
            return False, 'walkthrough contains unedited template placeholder "[Özellik / Düzeltme Başlığı]".'
        if line.startswith("###") and (
            "[ÜRETİLDİ | GÜNCELLENDİ | SİLİNDİ]" in plain
            or "`<dosya/tam/yolu>`" in line
            or "<dosya-yolu>" in plain
        ):
            return (
                False,
                'walkthrough contains unedited per-file template placeholder (e.g. "[ÜRETİLDİ | GÜNCELLENDİ | SİLİNDİ]" or "<dosya/tam/yolu>").',
            )
        for marker in (
            "[Gerçek problemi ve kök bağlamı açıklayın",
            "[Eklenen veya değiştirilen sınıfları, metod imzalarını",
            "[Bu dosyadaki değişikliği zorunlu kılan iş kuralını",
        ):
            if marker in plain:
                return False, f"walkthrough contains unedited template placeholder: {marker}..."

    if not has_file_h2:
        return (
            False,
            'walkthrough in docs/walkthroughs/*.md is missing mandatory "## Dosya Bazlı Değişiklik Analizi" (or "## File-by-File Change Analysis") section.',
        )

    required_files: list[str] = []
    seen: set[str] = set()
    for raw in diff_files:
        f = raw.strip()
        if not f or f.startswith("docs/walkthroughs/") or f == "docs/parking-lot.md":
            continue
        if f not in seen:
            seen.add(f)
            required_files.append(f)

    section_non_fence_text = "\n".join(l for is_f, l in file_sec_lines if not is_f)
    if not required_files:
        if len(re.sub(r"\s+", "", section_non_fence_text)) < 15:
            return False, 'walkthrough "## Dosya Bazlı Değişiklik Analizi" section cannot be empty.'
        return True, ""

    h3_blocks: list[tuple[str, list[tuple[bool, str]]]] = []
    cur_header: Optional[str] = None
    cur_lines: list[tuple[bool, str]] = []
    for is_f, l in file_sec_lines:
        if not is_f and re.match(r"^###[ \t]+", l):
            if cur_header is not None:
                h3_blocks.append((cur_header, cur_lines))
            cur_header = l
            cur_lines = []
        elif cur_header is not None:
            cur_lines.append((is_f, l))
    if cur_header is not None:
        h3_blocks.append((cur_header, cur_lines))

    section_full_text = "\n".join(l for _, l in file_sec_lines)
    missing_files: list[str] = []
    missing_h3_files: list[str] = []
    file_to_block: dict[str, tuple[str, list[tuple[bool, str]]]] = {}

    for rf in required_files:
        pat = re.compile(r"(?<![A-Za-z0-9_./-])" + re.escape(rf) + r"(?![A-Za-z0-9_./-])")
        matched_blocks = [(hdr, blines) for hdr, blines in h3_blocks if pat.search(hdr)]
        if matched_blocks:
            file_to_block[rf] = matched_blocks[0]
        elif not pat.search(section_full_text):
            missing_files.append(rf)
        else:
            missing_h3_files.append(rf)

    if missing_files:
        return (
            False,
            'walkthrough "## Dosya Bazlı Değişiklik Analizi" is missing per-file analysis for: '
            + ", ".join(missing_files)
            + ". Every created, modified, or deleted file in git diff must be documented.",
        )

    if missing_h3_files:
        return (
            False,
            'walkthrough "## Dosya Bazlı Değişiklik Analizi" is too shallow for: '
            + ", ".join(missing_h3_files)
            + '. Each file must have its own dedicated "### `<path>` — [ÜRETİLDİ|GÜNCELLENDİ|SİLİNDİ]" subsection instead of one-line summary bullets.',
        )

    what_label = (
        r"(?:Ne\s+(?:Değişti|Üretildi|Silindi|Eklendi)"
        r"(?:\s*/\s*(?:Ne\s+)?(?:Değişti|Üretildi|Silindi|Eklendi))*"
        r"|What\s+(?:Changed|Was\s+(?:Added|Created|Updated|Removed|Deleted)))"
    )
    why_label = (
        r"(?:Neden\s+(?:Değişti|Üretildi|Silindi|Eklendi)"
        r"(?:\s*/\s*(?:Neden\s+)?(?:Değişti|Üretildi|Silindi|Eklendi))*"
        r"|Why\s+(?:It\s+)?(?:Changed|Was\s+(?:Added|Created|Updated|Removed|Deleted)|Added|Created|Removed|Deleted)|Why)"
    )
    what_re = re.compile(
        r"^[ \t]*(?:[-*+]|\d+\.|#{4,6})?[ \t]*\*{0,2}" + what_label + r"[ \t]*\??[ \t]*\*{0,2}[ \t]*:?[ \t]*\*{0,2}",
        re.IGNORECASE | re.MULTILINE,
    )
    why_re = re.compile(
        r"^[ \t]*(?:[-*+]|\d+\.|#{4,6})?[ \t]*\*{0,2}" + why_label + r"[ \t]*\??[ \t]*\*{0,2}[ \t]*:?[ \t]*\*{0,2}",
        re.IGNORECASE | re.MULTILINE,
    )

    shallow_files: list[str] = []
    for rf in required_files:
        _, blines = file_to_block[rf]
        masked_block = "\n".join((" " * len(l) if is_f else l) for is_f, l in blines)
        w_matches = list(what_re.finditer(masked_block))
        y_matches = list(why_re.finditer(masked_block))
        if not w_matches or not y_matches:
            shallow_files.append(f"{rf} (missing Ne/What or Neden/Why label)")
            continue

        bounds = sorted(
            set([len(masked_block)] + [m.start() for m in w_matches] + [m.start() for m in y_matches])
        )

        def next_bound(pos: int) -> int:
            for b in bounds:
                if b > pos:
                    return b
            return len(masked_block)

        w_body = masked_block[w_matches[0].end() : next_bound(w_matches[0].start())]
        y_body = masked_block[y_matches[0].end() : next_bound(y_matches[0].start())]
        w_clean = re.sub(r"[`*_>#\-\s]+", " ", w_body).strip()
        y_clean = re.sub(r"[`*_>#\-\s]+", " ", y_body).strip()
        if len(w_clean) < 25 or len(y_clean) < 25:
            shallow_files.append(f"{rf} (stub/one-word prose < 25 chars)")

    if shallow_files:
        return (
            False,
            'walkthrough "## Dosya Bazlı Değişiklik Analizi" has shallow per-file documentation for: '
            + ", ".join(shallow_files)
            + '. Provide concrete multi-sentence "Ne Değişti / Ne Üretildi" and "Neden Değişti / Neden Üretildi" explanations.',
        )
    return True, ""


def build_doc_validation_cache(workspace: Path, existing_cache: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Pre-validate README and docs/*.md glossary status keyed by file mtimeNs and size."""
    prev_docs = existing_cache.get("docs", {}) if isinstance(existing_cache, dict) else {}
    docs_map: dict[str, Any] = {}

    candidates: list[tuple[str, Path]] = []
    readme = workspace / "README.md"
    if readme.is_file():
        candidates.append(("README.md", readme))
    docs_root = workspace / "docs"
    if docs_root.is_dir():
        for p in sorted(docs_root.rglob("*.md")):
            if not p.is_file():
                continue
            rel = p.relative_to(workspace).as_posix()
            if rel in ("docs/canon/glossary.md", "docs/parking-lot.md"):
                continue
            candidates.append((rel, p))

    base_ref = _resolve_base_branch(workspace)
    head_oid = get_head_oid(workspace)
    merge_base = ""
    diff_key = ""
    all_diff: list[str] = []
    if base_ref and head_oid != "UNBORN":
        mb_res = _run_git(workspace, ["merge-base", base_ref, "HEAD"])
        merge_base = mb_res.stdout.strip() if mb_res.returncode == 0 else base_ref
        candidate_diff_key = f"{merge_base}..{head_oid}"
        diff_res = _run_git(workspace, ["diff", "--name-only", candidate_diff_key])
        if diff_res.returncode == 0:
            diff_key = candidate_diff_key
            all_diff = [line for line in diff_res.stdout.splitlines() if line.strip()]

    for rel, path in candidates:
        try:
            st = path.stat()
        except OSError:
            continue
        mtime_ns = st.st_mtime_ns
        size = st.st_size
        prev = prev_docs.get(rel)
        is_wt = rel.startswith("docs/walkthroughs/")
        if (
            isinstance(prev, dict)
            and prev.get("mtimeNs") == mtime_ns
            and prev.get("size") == size
            and (not is_wt or prev.get("diffKey") == diff_key)
        ):
            docs_map[rel] = prev
            continue

        content = path.read_text(encoding="utf-8", errors="ignore")
        entry: dict[str, Any] = {
            "mtimeNs": mtime_ns,
            "size": size,
            "hasGlossary": has_glossary_section(content),
        }
        if is_wt and diff_key:
            wt_ok, wt_err = validate_walkthrough(content, all_diff)
            entry["diffKey"] = diff_key
            entry["walkthroughValid"] = wt_ok
            entry["walkthroughError"] = wt_err
        docs_map[rel] = entry

    return {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "updatedAt": utc_now_iso(),
        "docs": docs_map,
    }


def _is_zero_int(val: Any) -> bool:
    """Return True strictly when ``val`` is an integer equal to 0 (rejecting booleans)."""
    return type(val) is int and val == 0


def _evaluate_stamp_status(
    stamp_data: Optional[dict[str, Any]],
    current_sha: str,
    require_zero_findings: bool = False,
    sha_field: str = "codeTreeSha",
) -> tuple[str, str]:
    """Return ``(status, stamp_sha)`` where status is ``fresh|stale|fail|missing``."""
    if not isinstance(stamp_data, dict):
        return "missing", ""
    verdict = str(stamp_data.get("verdict", ""))
    stamp_sha = str(stamp_data.get(sha_field, ""))
    if verdict != "PASS":
        return "fail", stamp_sha
    if require_zero_findings and (not _is_zero_int(stamp_data.get("criticalCount")) or not _is_zero_int(stamp_data.get("importantCount"))):
        return "fail", stamp_sha
    if not stamp_sha or current_sha == "UNBORN" or stamp_sha != current_sha:
        return "stale", stamp_sha
    return "fresh", stamp_sha


def _evaluate_ui_stamp_status(stamp_data: Optional[dict[str, Any]], current_sha: str) -> tuple[str, str]:
    """Return ``(status, stamp_sha)`` for ``ui-pass.json`` (``fresh|stale|fail|missing``)."""
    if not isinstance(stamp_data, dict):
        return "missing", ""
    verdict = str(stamp_data.get("verdict", ""))
    stamp_sha = str(stamp_data.get("codeTreeSha", ""))
    if verdict != "PASS":
        return "fail", stamp_sha
    if (
        not _is_zero_int(stamp_data.get("p0Count"))
        or not _is_zero_int(stamp_data.get("p1Count"))
        or not _is_zero_int(stamp_data.get("detectorFindings", 0))
    ):
        return "fail", stamp_sha
    if current_sha == "UNBORN" or stamp_sha != current_sha:
        return "stale", stamp_sha
    return "fresh", stamp_sha


def _validate_pr_review_stamp_data(pr_file: Path, expected_sha: str, prefix: str) -> tuple[bool, str, dict[str, Any]]:
    """Validate ``pr-review-pass.json`` verdict, zero counts, and ``codeTreeSha``."""
    if not pr_file.is_file():
        return False, f"{prefix}: missing pr-review stamp ({pr_file})", {}
    pr_data = read_json_file(pr_file) or {}
    pr_verdict = str(pr_data.get("verdict", ""))
    pr_sha = str(pr_data.get("codeTreeSha", ""))
    if pr_verdict != "PASS":
        return False, f"{prefix}: pr-review-pass.json verdict is '{pr_verdict}' (expected PASS)", pr_data
    if not _is_zero_int(pr_data.get("criticalCount")) or not _is_zero_int(pr_data.get("importantCount")):
        return False, f"{prefix}: pr-review-pass.json has non-zero criticalCount or importantCount", pr_data
    if pr_sha != expected_sha:
        return (
            False,
            f"{prefix}: pr-review-pass.json codeTreeSha ({pr_sha}) does not match current HEAD codeTreeSha ({expected_sha})",
            pr_data,
        )
    return True, "", pr_data


def _validate_ui_stamp_data(
    ui_file: Path,
    expected_sha: str,
    req_web: list[str],
    prefix: str,
) -> tuple[bool, str]:
    """Validate conditional ``ui-pass.json`` verdict, zero counts, ``codeTreeSha``, and ``scannedWebFiles``."""
    if not ui_file.is_file():
        return (
            False,
            f"{prefix}: missing ui stamp ({ui_file}) required because UI/Frontend files changed and Impeccable is installed",
        )
    ui_data = read_json_file(ui_file) or {}
    ui_verdict = str(ui_data.get("verdict", ""))
    ui_sha = str(ui_data.get("codeTreeSha", ""))
    if ui_verdict != "PASS":
        return False, f"{prefix}: ui-pass.json verdict is '{ui_verdict}' (expected PASS)"
    if (
        not _is_zero_int(ui_data.get("p0Count"))
        or not _is_zero_int(ui_data.get("p1Count"))
        or not _is_zero_int(ui_data.get("detectorFindings", 0))
    ):
        return False, f"{prefix}: ui-pass.json has non-zero p0Count, p1Count, or detectorFindings"
    if ui_sha != expected_sha:
        return (
            False,
            f"{prefix}: ui-pass.json codeTreeSha ({ui_sha}) does not match current HEAD codeTreeSha ({expected_sha})",
        )
    raw_scanned = ui_data.get("scannedWebFiles")
    scanned_web = {str(p) for p in raw_scanned if isinstance(p, str)} if isinstance(raw_scanned, list) else set()
    missing_web = [f for f in req_web if f not in scanned_web]
    if missing_web:
        return False, f"{prefix}: ui-pass.json scannedWebFiles omits changed Web UI file(s): {', '.join(missing_web)}"
    return True, ""


def _check_allowed_files_scope(
    diff_paths: list[str],
    pr_data: dict[str, Any],
    block_prefix: str,
) -> Optional[dict[str, Any]]:
    """Deny when ``pr-review-pass.json`` specifies non-empty ``allowedFiles`` and a non-doc file falls outside it."""
    allowed_files = pr_data.get("allowedFiles")
    if not isinstance(allowed_files, list) or len(allowed_files) == 0:
        return None
    allowed_set = {_normalize_rel_path(str(x)) for x in allowed_files if _normalize_rel_path(str(x))}
    for raw_f in diff_paths:
        f = _normalize_rel_path(raw_f)
        if not f:
            continue
        if (
            f.startswith("docs/superpowers/")
            or f.startswith("docs/canon/")
            or f.startswith("docs/walkthroughs/")
            or f == "docs/parking-lot.md"
            or f in ("PRODUCT.md", "DESIGN.md")
            or f.startswith(".impeccable/")
        ):
            continue
        if f not in allowed_set:
            return {
                "decision": "deny",
                "reason": f"{block_prefix}: file '{f}' is not in allowedFiles list in pr-review-pass.json and not an allowed documentation path.",
            }
    return None


def compute_tree_and_stamp_state(workspace: Path, existing_cache: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Compute branch, HEAD OID, codeTreeSha, securityTreeSha, track, circuit breaker, and PR stamp freshness.

    Reuses ``existing_cache["codeTreeSha"]`` and ``existing_cache["securityTreeSha"]``
    strictly when ``existing_cache`` was computed for the exact same live ``headOid``.
    """
    branch = get_branch_name(workspace)
    slug = get_branch_slug(workspace)
    head_oid = get_head_oid(workspace)

    if (
        isinstance(existing_cache, dict)
        and existing_cache.get("headOid") == head_oid
        and isinstance(existing_cache.get("codeTreeSha"), str)
        and existing_cache.get("codeTreeSha")
    ):
        code_sha = existing_cache["codeTreeSha"]
    else:
        code_sha = compute_code_tree_sha(workspace)

    if (
        isinstance(existing_cache, dict)
        and existing_cache.get("headOid") == head_oid
        and isinstance(existing_cache.get("securityTreeSha"), str)
        and existing_cache.get("securityTreeSha")
    ):
        security_sha = existing_cache["securityTreeSha"]
    else:
        security_sha = compute_security_tree_sha(workspace)

    state_dir = workspace / ".harness" / "state" / slug
    pr_review_data = read_json_file(state_dir / "pr-review-pass.json")
    pre_pr_data = read_json_file(state_dir / "pre-pr-review.json")
    ui_data = read_json_file(state_dir / "ui-pass.json")
    pending_data = read_json_file(state_dir / "pr-audit-pending.json")

    pr_review_status, pr_review_sha = _evaluate_stamp_status(
        pr_review_data, code_sha, require_zero_findings=True, sha_field="codeTreeSha"
    )
    ui_status, ui_sha = _evaluate_ui_stamp_status(ui_data, code_sha)
    active_track = get_branch_track(workspace, state_dir=state_dir) if state_dir.is_dir() else ""
    pre_pr_tripped = (
        pre_pr_data.get("circuitBreakerTripped") is True if isinstance(pre_pr_data, dict) else False
    )

    return {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "computedAt": utc_now_iso(),
        "headOid": head_oid,
        "branch": branch,
        "slug": slug,
        "codeTreeSha": code_sha,
        "securityTreeSha": security_sha,
        "track": active_track,
        "prReviewStampStatus": pr_review_status,
        "prReviewStampValid": pr_review_status == "fresh",
        "prReviewStampSha": pr_review_sha,
        "prePrCircuitBreakerTripped": pre_pr_tripped,
        "uiStampStatus": ui_status,
        "uiStampValid": ui_status == "fresh",
        "uiStampSha": ui_sha,
        "prAuditPending": isinstance(pending_data, dict),
        "prAuditConversationId": str(pending_data.get("conversationId") or "") if isinstance(pending_data, dict) else "",
    }


def verify_pr_stamps(
    workspace: Path,
    diff_files: Optional[list[str]] = None,
    config_dir: Optional[Path] = None,
) -> tuple[bool, str]:
    """Verify quick_fix track exemption or pr-review-pass.json and conditional ui-pass.json."""
    live_head = get_head_oid(workspace)
    if live_head == "UNBORN":
        return False, "Error: verify-pr-stamps failed: repository HEAD is UNBORN (no commits found)"

    if get_branch_track(workspace) == "quick_fix":
        return True, ""

    current_sha = compute_code_tree_sha(workspace)
    if current_sha == "UNBORN":
        return False, "Error: verify-pr-stamps failed: repository HEAD is UNBORN (no commits found)"

    state_dir = get_state_dir(workspace)
    pr_review_file = state_dir / "pr-review-pass.json"
    ui_file = state_dir / "ui-pass.json"

    pr_ok, pr_err, _ = _validate_pr_review_stamp_data(pr_review_file, current_sha, "Error: verify-pr-stamps failed")
    if not pr_ok:
        return False, pr_err

    need_ui, ui_info_chk, _ = requires_ui_stamp(workspace, diff_files=diff_files, config_dir=config_dir)
    if need_ui or ui_file.is_file():
        req_web = [f for f in ui_info_chk["webFiles"] if (workspace / f).is_file()]
        ui_ok, ui_err = _validate_ui_stamp_data(ui_file, current_sha, req_web, "Error: verify-pr-stamps failed")
        if not ui_ok:
            return False, ui_err

    return True, ""


def _is_low_model_variant(norm: str) -> bool:
    """Return True when normalized model name indicates a low-effort tier variant."""
    return norm.endswith("-low") or "(low)" in norm or " low" in norm


def is_extra_effort_model(norm: str) -> bool:
    """Return True when normalized model name indicates an Extra / XHigh reasoning tier."""
    return (
        norm.endswith("-xhigh")
        or norm.endswith("-extra")
        or "(xhigh)" in norm
        or " xhigh" in norm
        or "(extra)" in norm
        or " extra" in norm
    )


def detect_parent_effort_hint(raw: str) -> str:
    """Extract parent reasoning effort hint (LOW|MEDIUM|HIGH|XHIGH|'') from ``modelName``."""
    norm = (raw or "").strip().lower()
    if not norm:
        return ""
    if is_extra_effort_model(norm):
        return "XHIGH"
    if norm.endswith("-high") or "(high)" in norm or " high" in norm:
        return "HIGH"
    if norm.endswith("-medium") or "(medium)" in norm or " medium" in norm:
        return "MEDIUM"
    if _is_low_model_variant(norm):
        return "LOW"
    return ""


def is_deprecated_parent_model(raw: str) -> bool:
    """Return True when ``raw`` identifies a model retiring on 2026-11-30."""
    norm = (raw or "").strip().lower()
    if not norm:
        return False
    if "argon" in norm or "3.8-flash" in norm or "3.8 flash" in norm or "gpt-oss" in norm:
        return True
    if ("claude" in norm or "sonnet" in norm or "opus" in norm) and ("4-6" in norm or "4.6" in norm):
        return True
    return False


def classify_parent_model(raw: str) -> str:
    """Classify parent modelName into canonical routing family."""
    trimmed = re.sub(r"\s+", "", raw or "")
    if not trimmed:
        return "unset"
    norm = (raw or "").lower()
    if "orchestrator" in norm or norm.strip() == "auto":
        if "neon" in norm:
            return "orchestrator_neon"
        if "argon" in norm:
            return "orchestrator_argon"
        if "carbon" in norm:
            return "orchestrator_carbon"
        return "orchestrator"
    if "neon" in norm:
        return "frontier_low" if _is_low_model_variant(norm) else "neon"
    if "carbon" in norm:
        return "frontier_low" if _is_low_model_variant(norm) else "carbon"
    if "argon" in norm:
        return "frontier_low" if _is_low_model_variant(norm) else "argon"
    if "hydrogen" in norm:
        return "hydrogen"
    if "sonnet" in norm:
        return "claude_sonnet"
    if "opus" in norm or "claude" in norm:
        return "frontier_low" if _is_low_model_variant(norm) else "claude_opus"
    if "flash" in norm or "gpt-oss" in norm:
        return "flash"
    if "gemini-4" in norm or "gemini 4" in norm:
        return "frontier_low" if _is_low_model_variant(norm) else "neon"
    return "custom"


def _resolve_base_branch(workspace: Path) -> str:
    """Resolve base integration branch matching pre-command-guard Gate 4 order."""
    for candidate in ("origin/main", "origin/master", "refs/heads/main", "refs/heads/master"):
        res = _run_git(workspace, ["rev-parse", "--verify", "--quiet", candidate])
        if res.returncode == 0:
            if candidate == "refs/heads/main":
                return "main"
            if candidate == "refs/heads/master":
                return "master"
            return candidate
    return ""


def _resolve_rel_path(workspace: Path, raw_path: str) -> tuple[str, bool]:
    """Resolve hook target path relative to ``workspace`` with symlink-first realpath resolution.

    Returns ``(rel_path, is_external)``. Paths outside ``workspace`` or escaping
    via symlinks/``..`` return ``("", True)``.
    """
    expanded = os.path.expanduser(raw_path)
    try:
        real_ws = os.path.realpath(str(workspace))
    except OSError:
        real_ws = os.path.normpath(str(workspace))
    real_ws = real_ws.rstrip("/") or "/"

    candidate = expanded if os.path.isabs(expanded) else os.path.join(real_ws, expanded)
    try:
        real_target = os.path.realpath(candidate)
    except OSError:
        return "", True

    if real_ws == "/":
        rel_path = real_target.lstrip("/")
    elif real_target == real_ws:
        rel_path = ""
    elif real_target.startswith(real_ws + "/"):
        rel_path = real_target[len(real_ws) + 1 :]
    else:
        ws_parts = [p for p in real_ws.split("/") if p]
        tgt_parts = [p for p in real_target.split("/") if p]
        matched_samefile = False
        if len(tgt_parts) >= len(ws_parts) and ws_parts:
            prefix_path = "/" + "/".join(tgt_parts[: len(ws_parts)])
            try:
                if os.path.exists(real_ws) and os.path.exists(prefix_path) and os.path.samefile(real_ws, prefix_path):
                    rel_path = "/".join(tgt_parts[len(ws_parts) :])
                    matched_samefile = True
            except OSError:
                matched_samefile = False
        if not matched_samefile:
            return "", True

    while rel_path.startswith("./"):
        rel_path = rel_path[2:]
    return rel_path, False


def _resolve_initial_cwd(workspace: Path, hook_input: dict[str, Any]) -> Path:
    """Resolve valid existing ``hook_input['cwd']`` realpath, falling back to ``workspace``."""
    raw_cwd = hook_input.get("cwd") if isinstance(hook_input, dict) else None
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        expanded = os.path.expanduser(raw_cwd.strip())
        if not os.path.isabs(expanded):
            expanded = os.path.join(str(workspace), expanded)
        try:
            cand = Path(os.path.realpath(expanded))
            if cand.is_dir():
                return cand
        except OSError:
            pass
    return workspace


def evaluate_pre_edit(
    workspace: Path,
    hook_input: dict[str, Any],
    on_worktree_resolved: Optional[Callable[[Path], None]] = None,
) -> dict[str, Any]:
    """Evaluate write_file / edit_file PreToolUse rules deterministically across linked worktrees."""
    if is_harness_ignored(workspace):
        return {"decision": "allow"}

    tool_call = hook_input.get("toolCall") if isinstance(hook_input.get("toolCall"), dict) else {}
    tool_name = str(tool_call.get("name") or "")
    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    file_path = str(args.get("Path") or "")

    if tool_name not in ("write_file", "edit_file") or not file_path:
        return {"decision": "allow"}

    initial_cwd = _resolve_initial_cwd(workspace, hook_input)
    try:
        real_cwd_str = os.path.realpath(str(initial_cwd))
    except OSError:
        real_cwd_str = os.path.normpath(str(initial_cwd))

    expanded = os.path.expanduser(file_path)
    candidate = expanded if os.path.isabs(expanded) else os.path.join(real_cwd_str, expanded)

    effective_ws = workspace
    rel_path, is_external = _resolve_rel_path(workspace, candidate)
    linked_wt: Optional[Path] = None
    if is_external:
        try:
            real_candidate = Path(os.path.realpath(candidate))
        except OSError:
            return {"decision": "allow"}

        linked_wt = resolve_linked_worktree(workspace, real_candidate)
        if linked_wt is None:
            return {"decision": "allow"}
    else:
        try:
            real_ws = Path(os.path.realpath(str(workspace)))
        except OSError:
            real_ws = Path(os.path.normpath(str(workspace)))
        try:
            real_candidate = Path(os.path.realpath(candidate))
        except OSError:
            real_candidate = Path(os.path.normpath(candidate))

        cur = _nearest_existing_dir(real_candidate)
        while cur is not None and cur != real_ws and cur != cur.parent:
            try:
                has_git = (cur / ".git").exists()
            except OSError:
                has_git = False
            if has_git:
                cand_wt = resolve_linked_worktree(workspace, real_candidate)
                if cand_wt is not None and cand_wt != real_ws:
                    linked_wt = cand_wt
                    break
                cand_sub = resolve_registered_submodule(workspace, real_candidate)
                if cand_sub is not None and cand_sub != real_ws:
                    linked_wt = cand_sub
                    break
            cur = cur.parent

    if linked_wt is not None:
        if is_harness_ignored(linked_wt):
            return {"decision": "allow"}
        rel_path, wt_ext = _resolve_rel_path(linked_wt, str(real_candidate))
        if wt_ext or not rel_path:
            return {"decision": "allow"}
        effective_ws = linked_wt
        if on_worktree_resolved is not None:
            on_worktree_resolved(effective_ws)

    rel_lower = rel_path.lower()
    if rel_lower == ".harness" or rel_lower.startswith(".harness/"):
        if rel_lower.startswith(".harness/state/") and posixpath.basename(rel_lower) in PROTECTED_HARNESS_STATE_FILES:
            return {
                "decision": "deny",
                "reason": (
                    f"Direct write/edit to protected harness state file '{rel_path}' is blocked. "
                    "Use scripts/stamp-gate.sh to manage gate stamps and track state."
                ),
            }
        return {"decision": "allow"}

    if rel_path == ".superpowers" or rel_path.startswith(".superpowers/"):
        return {"decision": "allow"}

    append_val = args.get("Append", False)
    is_append = str(append_val).lower() == "true" if not isinstance(append_val, bool) else append_val
    content = str(args.get("Content") or "")
    replacement = str(args.get("Replacement") or "")
    text_to_check = content if tool_name == "write_file" else replacement

    if rel_path == ".impeccable" or rel_path.startswith(".impeccable/"):
        if PRIVATE_KEY_RE.search(text_to_check):
            return {"decision": "deny", "reason": "Plain private key detected in code; secrets must never be committed."}
        return {"decision": "allow"}

    # Rule 1: main/master lock when HEAD exists
    branch = get_branch_name(effective_ws)
    if branch in ("main", "master") and get_head_oid(effective_ws) != "UNBORN":
        if not (
            rel_path.startswith("docs/superpowers/specs/")
            or rel_path.startswith("docs/canon/")
            or rel_path in ("PRODUCT.md", "DESIGN.md")
        ):
            return {
                "decision": "deny",
                "reason": (
                    f"Direct writes to workspace file '{rel_path}' are locked on branch '{branch}'. "
                    "Feature development must occur in a feature branch or worktree "
                    "(only docs/superpowers/specs/*, docs/canon/*, PRODUCT.md, and DESIGN.md may be drafted on main/master)."
                ),
            }

    # Rule 2: Technical Glossary gate on documentation creation
    if tool_name == "write_file" and not is_append:
        is_doc = (rel_path == "README.md") or (rel_path.startswith("docs/") and rel_path.endswith(".md"))
        if rel_path in ("docs/canon/glossary.md", "docs/parking-lot.md"):
            is_doc = False
        if is_doc and not has_glossary_section(content):
            return {
                "decision": "deny",
                "reason": f"Documentation file '{rel_path}' must end with a non-empty '## Teknik Terimler Sözlüğü' or '## Technical Glossary' table or section.",
            }

    # Rule 3: Dangerous patterns in production code
    if rel_path.startswith("docs/") or rel_path.startswith("tests/") or rel_path in ("README.md", "PRODUCT.md", "DESIGN.md"):
        if rel_path in ("PRODUCT.md", "DESIGN.md") and PRIVATE_KEY_RE.search(text_to_check):
            return {"decision": "deny", "reason": "Plain private key detected in code; secrets must never be committed."}
        return {"decision": "allow"}

    if PRIVATE_KEY_RE.search(text_to_check):
        return {"decision": "deny", "reason": "Plain private key detected in code; secrets must never be committed."}
    if EVAL_CALL_RE.search(text_to_check):
        return {"decision": "deny", "reason": "Dangerous eval() function call detected in production code."}
    if "dangerouslySetInnerHTML" in text_to_check:
        return {"decision": "deny", "reason": "dangerouslySetInnerHTML detected; potential XSS vulnerability."}
    if SQL_CONCAT_RE.search(text_to_check):
        return {"decision": "deny", "reason": "Raw SQL string concatenation detected; use parameterized queries."}
    if "bypassSecurityTrust" in text_to_check:
        return {
            "decision": "force_ask",
            "reason": "Angular bypassSecurityTrust pattern detected; requires explicit confirmation.",
        }

    return {"decision": "allow"}


def _parse_git_invocation(seg: list[str], seg_cwd: Path) -> tuple[str, Path, int]:
    """Return ``(git_subcommand, effective_target_dir, subcommand_index)`` honoring ``-C``, ``--git-dir``, and consuming ``--work-tree``."""
    cwd_target = seg_cwd
    git_dir_val = ""
    i = 1
    n = len(seg)

    def _finalize_target() -> Path:
        if git_dir_val and "$" not in git_dir_val:
            gd_path = _resolve_dir_arg(cwd_target, git_dir_val, physical=True)
            if gd_path.name == ".git":
                return gd_path.parent
            gitdir_file = gd_path / "gitdir"
            try:
                if gitdir_file.is_file():
                    first_line = gitdir_file.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
                    if first_line:
                        wt_git = _resolve_dir_arg(gd_path, first_line, physical=True)
                        return wt_git.parent if wt_git.name == ".git" else wt_git
            except (OSError, IndexError):
                pass
            return gd_path
        return cwd_target

    while i < n:
        tok = seg[i]
        if tok == "-C":
            if i + 1 < n:
                cwd_target = _resolve_dir_arg(cwd_target, seg[i + 1], physical=True)
                i += 2
                continue
            break
        if tok.startswith("-C") and len(tok) > 2:
            cwd_target = _resolve_dir_arg(cwd_target, tok[2:], physical=True)
            i += 1
            continue
        if tok == "--work-tree":
            if i + 1 < n:
                i += 2
                continue
            break
        if tok.startswith("--work-tree="):
            i += 1
            continue
        if tok == "--git-dir":
            if i + 1 < n:
                git_dir_val = seg[i + 1]
                i += 2
                continue
            break
        if tok.startswith("--git-dir="):
            git_dir_val = tok[len("--git-dir=") :]
            i += 1
            continue
        if tok in ("-c", "--namespace", "--super-prefix", "--config-env", "--attr-source"):
            i += 2
            continue
        if tok.startswith(("--namespace=", "--super-prefix=", "--config-env=", "--attr-source=")):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return tok, _finalize_target(), i
    return "", _finalize_target(), -1


def _extract_git_subcommand(seg: list[str]) -> str:
    """Extract the git subcommand skipping global options taking arguments."""
    return _parse_git_invocation(seg, Path.cwd())[0]


def _extract_pkg_target_dir(seg: list[str], seg_cwd: Path) -> Path:
    """Resolve explicit package-manager directory flags (e.g. ``npm --prefix``) against ``seg_cwd``."""
    if not seg:
        return seg_cwd
    exe = os.path.basename(seg[0])
    i = 1
    n = len(seg)
    while i < n:
        tok = seg[i]
        if exe == "npm":
            if tok == "--prefix" and i + 1 < n:
                return _resolve_dir_arg(seg_cwd, seg[i + 1], physical=True)
            if tok.startswith("--prefix="):
                return _resolve_dir_arg(seg_cwd, tok[len("--prefix=") :], physical=True)
        elif exe == "pnpm":
            if tok in ("--dir", "-C") and i + 1 < n:
                return _resolve_dir_arg(seg_cwd, seg[i + 1], physical=True)
            if tok.startswith("--dir="):
                return _resolve_dir_arg(seg_cwd, tok[len("--dir=") :], physical=True)
        elif exe == "yarn":
            if tok == "--cwd" and i + 1 < n:
                return _resolve_dir_arg(seg_cwd, seg[i + 1], physical=True)
            if tok.startswith("--cwd="):
                return _resolve_dir_arg(seg_cwd, tok[len("--cwd=") :], physical=True)
        elif exe == "uv":
            if tok in ("--directory", "--project") and i + 1 < n:
                return _resolve_dir_arg(seg_cwd, seg[i + 1], physical=True)
            if tok.startswith("--directory="):
                return _resolve_dir_arg(seg_cwd, tok[len("--directory=") :], physical=True)
            if tok.startswith("--project="):
                return _resolve_dir_arg(seg_cwd, tok[len("--project=") :], physical=True)
        elif exe == "cargo":
            if tok == "--manifest-path" and i + 1 < n:
                return _resolve_dir_arg(seg_cwd, seg[i + 1], physical=True).parent
            if tok.startswith("--manifest-path="):
                return _resolve_dir_arg(seg_cwd, tok[len("--manifest-path=") :], physical=True).parent
        i += 1
    return seg_cwd


def _resolve_segment_workspace(
    base_workspace: Path,
    base_common_dir: Optional[Path],
    target_dir: Path,
    memo: dict[str, Path],
) -> Path:
    """Resolve the active git worktree root for ``target_dir``, falling back to ``base_workspace``."""
    key = str(target_dir)
    if key in memo:
        return memo[key]
    linked = resolve_linked_worktree(base_workspace, target_dir, base_common_dir=base_common_dir)
    if linked is not None:
        resolved = linked
    else:
        target_top, _ = get_git_repo_identity(target_dir)
        resolved = target_top if target_top is not None else base_workspace
    memo[key] = resolved
    return resolved


def _find_valid_gitignored_walkthrough(
    check_ws: Path,
    search_roots: list[Path],
    scope_diff: list[str],
    cached_docs: Optional[dict[str, Any]] = None,
    diff_key: str = "",
) -> tuple[bool, bool, str]:
    """Check local ``docs/walkthroughs/*.md`` newest-first when ``docs/walkthroughs/*`` is gitignored.

    Returns ``(found_valid, has_any_local, first_error)``.
    """
    ig_res = _run_git(check_ws, ["check-ignore", "-q", "docs/walkthroughs/_probe.md"])
    if ig_res.returncode != 0:
        return False, False, ""

    candidates: list[tuple[int, str, Path]] = []
    seen_real: set[str] = set()
    for root in search_roots:
        wt_dir = root / "docs" / "walkthroughs"
        if not wt_dir.is_dir():
            continue
        for p in wt_dir.glob("*.md"):
            if p.name == "_probe.md" or not p.is_file():
                continue
            try:
                rp = os.path.realpath(str(p))
            except OSError:
                rp = str(p)
            if rp in seen_real:
                continue
            seen_real.add(rp)
            try:
                st = p.stat()
                candidates.append((st.st_mtime_ns, p.name, p))
            except OSError:
                continue

    if not candidates:
        return False, False, ""

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    c_docs = cached_docs if isinstance(cached_docs, dict) else {}
    first_err = ""

    for mtime_ns, fname, wt_path in candidates:
        rel = f"docs/walkthroughs/{fname}"
        c_entry = c_docs.get(rel)
        wt_ok: Optional[bool] = None
        wt_err = ""
        gloss_ok: Optional[bool] = None

        try:
            st = wt_path.stat()
            if (
                isinstance(c_entry, dict)
                and c_entry.get("mtimeNs") == st.st_mtime_ns
                and c_entry.get("size") == st.st_size
                and diff_key
                and c_entry.get("diffKey") == diff_key
                and "hasGlossary" in c_entry
            ):
                wt_ok = bool(c_entry.get("walkthroughValid"))
                wt_err = str(c_entry.get("walkthroughError") or "")
                gloss_ok = bool(c_entry["hasGlossary"])
        except OSError:
            pass

        if wt_ok is None or gloss_ok is None:
            try:
                content = wt_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                if not first_err:
                    first_err = "Unable to read local walkthrough file."
                continue
            wt_ok, wt_err = validate_walkthrough(content, scope_diff)
            gloss_ok = has_glossary_section(content)

        if not wt_ok:
            if not first_err and wt_err:
                first_err = wt_err
            continue
        if not gloss_ok:
            if not first_err:
                first_err = (
                    f"documentation file '{rel}' is missing a valid Technical Glossary / Teknik Terimler Sözlüğü section."
                )
            continue
        return True, True, ""

    return False, True, first_err


def _check_pkg_in_specs_with_index(workspace: Path, pkg: str, spec_index: Optional[dict[str, Any]] = None) -> bool:
    """Verify package declaration in spec ``## Global Constraints`` checking mtime before trusting cache."""
    specs_dir = workspace / "docs" / "superpowers" / "specs"
    if not specs_dir.is_dir():
        return False

    pat = re.compile(r"(?:^|[^A-Za-z0-9_./@-])" + re.escape(pkg) + r"(?:$|@[0-9^~>=<]|[^A-Za-z0-9_./@-])")
    cached_specs = spec_index.get("specs", {}) if isinstance(spec_index, dict) else {}

    for spec_path in sorted(specs_dir.glob("*.md")):
        if not spec_path.is_file():
            continue
        rel = f"docs/superpowers/specs/{spec_path.name}"
        cached = cached_specs.get(rel)
        section = ""
        try:
            st = spec_path.stat()
            if isinstance(cached, dict) and cached.get("mtimeNs") == st.st_mtime_ns and cached.get("size") == st.st_size:
                section = str(cached.get("sectionText") or "")
            else:
                section = extract_global_constraints_section(spec_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
        if section and pat.search(section):
            return True
    return False


def _matches_harness_glob_segment(target_name: str, seg_tok: str) -> bool:
    """Return True when ``seg_tok`` equals or statically globs/brace-expands to ``target_name`` (case-insensitively)."""
    t_low = target_name.lower()
    s_low = seg_tok.lower()
    if s_low == t_low:
        return True
    if any(ch in seg_tok for ch in ("*", "?", "[")) and (
        fnmatch.fnmatchcase(target_name, seg_tok) or fnmatch.fnmatchcase(t_low, s_low)
    ):
        return True
    if "{" in seg_tok and "}" in seg_tok:
        expanded, too_complex = _expand_word_braces(seg_tok, [True] * len(seg_tok))
        if too_complex:
            return True
        for alt in expanded:
            alt_low = alt.lower()
            if alt_low == t_low or (
                any(ch in alt for ch in ("*", "?", "["))
                and (fnmatch.fnmatchcase(target_name, alt) or fnmatch.fnmatchcase(t_low, alt_low))
            ):
                return True
    return False


def _is_protected_state_shell_target(
    raw_target: str,
    base_dirs: list[Path],
    include_harness_root: bool = False,
) -> bool:
    """Return True if ``raw_target`` resolves into ``.harness/state``, a glob hitting it, or a protected state file."""
    if not raw_target or raw_target == "*":
        return False
    exp = os.path.expanduser(raw_target)
    candidates = [exp] if os.path.isabs(exp) else [str(d / exp) for d in base_dirs]
    for cand in candidates:
        norm_p = os.path.normpath(cand).replace("\\", "/")
        try:
            real_p = os.path.realpath(cand).replace("\\", "/")
        except OSError:
            real_p = norm_p
        for p_str in (norm_p, real_p):
            if len(p_str) > 1:
                p_str = p_str.rstrip("/")
            p_low = p_str.lower()
            if (
                p_low == ".harness/state"
                or p_low.endswith("/.harness/state")
                or "/.harness/state/" in p_low
                or p_low.startswith(".harness/state/")
            ):
                return True
            parts = [pt for pt in p_str.split("/") if pt]
            for h_idx, part in enumerate(parts):
                part_low = part.lower()
                if part_low == ".harness" or (
                    (part_low.startswith(".") or part_low.startswith("[.]"))
                    and part_low not in (".", "..")
                    and _matches_harness_glob_segment(".harness", part)
                ):
                    tail = parts[h_idx + 1 :]
                    if not tail:
                        if include_harness_root:
                            return True
                    else:
                        if _matches_harness_glob_segment("state", tail[0]):
                            return True
                        if len(tail) == 1 and any(
                            _matches_harness_glob_segment(pfile, tail[0]) for pfile in PROTECTED_HARNESS_STATE_FILES
                        ):
                            return True
    return False


def _extract_stamp_gate_or_core_invocation(seg: list[str]) -> Optional[tuple[str, list[str]]]:
    """Return ``('stamp-gate'|'harness-core', args)`` when ``seg`` invokes stamp-gate.sh or harness_core.py."""
    if not seg:
        return None
    exe_base = os.path.basename(seg[0])
    if exe_base == "stamp-gate.sh":
        return "stamp-gate", seg[1:]
    if exe_base == "harness_core.py":
        return "harness-core", seg[1:]

    if exe_base in _SHELL_C_EXES:
        c_payload, script_op, _, _, _ = _inspect_shell_invocation_detailed(seg)
        if c_payload is None and script_op and os.path.basename(script_op) == "stamp-gate.sh":
            i = 1
            n = len(seg)
            while i < n:
                tok = seg[i]
                if tok == "--":
                    if i + 1 < n and os.path.basename(seg[i + 1]) == "stamp-gate.sh":
                        return "stamp-gate", seg[i + 2 :]
                    break
                if tok in ("--rcfile", "--init-file"):
                    i += 2
                    continue
                if tok.startswith(("+", "-")) and len(tok) > 1:
                    if not tok.startswith("--") and any(ch in ("o", "O") for ch in tok[1:]) and tok[-1] in ("o", "O"):
                        i += 2
                        continue
                    i += 1
                    continue
                if os.path.basename(tok) == "stamp-gate.sh":
                    return "stamp-gate", seg[i + 1 :]
                break
        return None

    if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", exe_base):
        _py_bool_opts = frozenset("bBdEhiIOPqsStuvVx?")
        i = 1
        n = len(seg)
        while i < n:
            tok = seg[i]
            if tok == "--":
                if i + 1 < n and os.path.basename(seg[i + 1]) == "harness_core.py":
                    return "harness-core", seg[i + 2 :]
                break
            if tok == "-":
                break
            if tok == "--check-hash-based-pycs":
                i += 2
                continue
            if tok.startswith("--"):
                i += 1
                continue
            if tok.startswith("-"):
                opts = tok[1:]
                step = 1
                stop_scan = False
                for k, ch in enumerate(opts):
                    if ch == "c":
                        stop_scan = True
                        break
                    if ch == "m":
                        rest = opts[k + 1 :]
                        if rest:
                            mod, mod_args = rest, seg[i + 1 :]
                        elif i + 1 < n:
                            mod, mod_args = seg[i + 1], seg[i + 2 :]
                        else:
                            mod, mod_args = "", []
                        if mod in ("harness_core", "scripts.lib.harness_core", "lib.harness_core"):
                            return "harness-core", mod_args
                        stop_scan = True
                        break
                    if ch in ("W", "X"):
                        rest = opts[k + 1 :]
                        step = 1 if rest else 2
                        break
                    if ch in _py_bool_opts:
                        continue
                    stop_scan = True
                    break
                if stop_scan:
                    break
                i += step
                continue
            if os.path.basename(tok) == "harness_core.py":
                return "harness-core", seg[i + 1 :]
            break
    return None


def _match_long_flag(tok: str, full_flag: str, min_prefix: str) -> tuple[bool, Optional[str]]:
    """Match ``tok`` as an exact or abbreviated prefix (>= ``min_prefix``) of ``full_flag``, returning optional ``=value``."""
    if "=" in tok:
        flag_part, val_part = tok.split("=", 1)
        if flag_part.startswith(min_prefix) and full_flag.startswith(flag_part):
            return True, val_part
        return False, None
    if tok.startswith(min_prefix) and full_flag.startswith(tok):
        return True, None
    return False, None


def _check_quick_fix_late_registration(target_ws: Path) -> Optional[str]:
    """Return a human-readable ``force_ask`` reason if ``quick_fix`` registration conflicts with branch state."""
    existing_track = get_branch_track(target_ws)
    if existing_track and existing_track != "quick_fix":
        return f"Track is already registered as '{existing_track}'; switching to 'quick_fix' requires explicit approval."

    state_dir = _existing_state_dir(target_ws)
    if state_dir is not None and (state_dir / "pre-pr-review.json").is_file():
        return (
            "Unified pre-pr review state (pre-pr-review.json) already exists on this branch; "
            "switching to 'quick_fix' requires explicit approval."
        )

    st_res = _run_git(target_ws, ["-c", "core.quotePath=false", "status", "--porcelain", "--untracked-files=all"])
    if st_res.returncode != 0:
        return "Unable to verify git status before quick_fix track registration; explicit confirmation required."
    for line in st_res.stdout.splitlines():
        if len(line) <= 3:
            continue
        raw_p = line[3:].strip()
        cands = [p.strip().strip('"') for p in raw_p.split(" -> ")] if " -> " in raw_p else [raw_p.strip('"')]
        for cand in cands:
            norm_c = _normalize_rel_path(cand)
            if norm_c.startswith(("docs/superpowers/specs/", "docs/superpowers/plans/")) or norm_c in (
                "docs/superpowers/specs",
                "docs/superpowers/plans",
            ):
                return (
                    f"Spec/Plan artifact '{norm_c}' exists in working tree; "
                    "using 'quick_fix' exemption requires explicit approval."
                )

    if get_head_oid(target_ws) != "UNBORN":
        base_ref = _resolve_base_branch(target_ws)
        if base_ref:
            mb_res = _run_git(target_ws, ["merge-base", base_ref, "HEAD"])
            cand_mb = mb_res.stdout.strip()
            diff_base = cand_mb if (mb_res.returncode == 0 and HEX_OID_RE.fullmatch(cand_mb)) else base_ref
            diff_res = _run_git(target_ws, ["-c", "core.quotePath=false", "diff", "--name-only", f"{diff_base}..HEAD"])
            if diff_res.returncode != 0:
                return "Unable to inspect branch diff before quick_fix track registration; explicit confirmation required."
            for dline in diff_res.stdout.splitlines():
                norm_d = _normalize_rel_path(dline)
                if norm_d.startswith(("docs/superpowers/specs/", "docs/superpowers/plans/")):
                    return (
                        f"Spec/Plan artifact '{norm_d}' exists in branch diff; "
                        "using 'quick_fix' exemption requires explicit approval."
                    )
    return None


def _check_stamp_gate_manipulation_guard(
    seg: list[str],
    seg_ws: Path,
    seg_cwd: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """Return ``force_ask`` decision when a command segment tampers with breaker/state files or late-registers ``quick_fix``."""
    if not seg:
        return None
    cwd_for_paths = seg_cwd or seg_ws
    base_dirs = [cwd_for_paths, seg_ws] if cwd_for_paths != seg_ws else [seg_ws]
    exe_base = os.path.basename(seg[0])

    if exe_base in ("rm", "unlink", "mv", "tee", "truncate", "cp"):
        explicit_targets: list[str] = []
        operands: list[str] = []
        i = 1
        n = len(seg)
        saw_dd = False
        while i < n:
            tok = seg[i]
            if not saw_dd and tok == "--":
                saw_dd = True
                i += 1
                continue
            if not saw_dd and tok.startswith("-") and tok != "-":
                if exe_base in ("mv", "cp"):
                    if tok.startswith("--target-directory="):
                        explicit_targets.append(tok.split("=", 1)[1])
                        i += 1
                        continue
                    if tok == "--target-directory" and i + 1 < n:
                        explicit_targets.append(seg[i + 1])
                        i += 2
                        continue
                    if tok == "--suffix" and i + 1 < n:
                        i += 2
                        continue
                    if not tok.startswith("--"):
                        for k, ch in enumerate(tok[1:]):
                            if ch == "S":
                                if k + 1 >= len(tok) - 1 and i + 1 < n:
                                    i += 1
                                break
                            if ch == "t":
                                if k + 1 < len(tok) - 1:
                                    explicit_targets.append(tok[1 + k + 1 :])
                                elif i + 1 < n:
                                    explicit_targets.append(seg[i + 1])
                                    i += 1
                                break
                        i += 1
                        continue
                elif exe_base == "truncate" and tok in ("-s", "--size", "-r", "--reference"):
                    i += 2
                    continue
                i += 1
                continue
            operands.append(tok)
            i += 1

        if exe_base == "cp":
            check_ops = explicit_targets if explicit_targets else (operands[-1:] if operands else [])
        elif exe_base == "mv":
            check_ops = explicit_targets + operands
        else:
            check_ops = operands
        include_root = exe_base in ("rm", "unlink", "mv")
        for op in check_ops:
            if _is_protected_state_shell_target(op, base_dirs, include_harness_root=include_root):
                return {
                    "decision": "force_ask",
                    "reason": (
                        f"Shell '{exe_base}' targeting protected harness state directory or file requires explicit user confirmation."
                    ),
                }
        return None

    inv = _extract_stamp_gate_or_core_invocation(seg)
    if inv is None:
        return None
    tool_kind, raw_args = inv

    explicit_ws = ""
    clean_args: list[str] = []
    ws_min_prefix = "--work" if tool_kind == "harness-core" else "--workspace"
    ai = 0
    an = len(raw_args)
    while ai < an:
        atok = raw_args[ai]
        matched_ws, ws_val = _match_long_flag(atok, "--workspace", ws_min_prefix)
        if matched_ws:
            if ws_val is not None:
                explicit_ws = ws_val
                ai += 1
                continue
            if ai + 1 < an:
                explicit_ws = raw_args[ai + 1]
                ai += 2
                continue
        clean_args.append(atok)
        ai += 1

    target_ws = seg_ws
    if explicit_ws:
        resolved_dir = _resolve_dir_arg(cwd_for_paths, explicit_ws, physical=True)
        top_dir, _ = get_git_repo_identity(resolved_dir)
        target_ws = top_dir if top_dir is not None else resolved_dir
        if is_harness_ignored(target_ws):
            return None

    if not clean_args:
        return None
    subcmd = clean_args[0]

    reset_min_prefix = "--r" if (tool_kind == "harness-core" and subcmd == "external-review") else "--reset-r"
    if any(_match_long_flag(tok, "--reset-rounds", reset_min_prefix)[0] for tok in clean_args[1:]):
        return {
            "decision": "force_ask",
            "reason": "Resetting Pre-PR circuit breaker rounds (--reset-rounds) requires explicit user confirmation.",
        }
    cb_min_prefix = "--ci" if tool_kind == "harness-core" else "--circuit-breaker-override"
    if any(_match_long_flag(tok, "--circuit-breaker-override", cb_min_prefix)[0] for tok in clean_args[1:]):
        return {
            "decision": "force_ask",
            "reason": "Overriding Pre-PR circuit breaker (--circuit-breaker-override) requires explicit user confirmation.",
        }
    if tool_kind == "harness-core" and subcmd == "pr-review-reset":
        return {
            "decision": "force_ask",
            "reason": "Resetting Pre-PR circuit breaker rounds (pr-review-reset) requires explicit user confirmation.",
        }

    if (tool_kind == "stamp-gate" and subcmd == "pr-review") or (
        tool_kind == "harness-core" and subcmd == "pr-review-stamp"
    ):
        verdict_min_prefix = "--v" if tool_kind == "harness-core" else "--verdict"
        for idx, tok in enumerate(clean_args[1:], start=1):
            matched_v, v_val = _match_long_flag(tok, "--verdict", verdict_min_prefix)
            if matched_v:
                resolved_v = v_val if v_val is not None else (clean_args[idx + 1] if idx + 1 < len(clean_args) else "")
                if resolved_v == "PASS":
                    return {
                        "decision": "force_ask",
                        "reason": "Manual 'pr-review --verdict PASS' stamp registration bypasses automated pre-pr review and requires explicit user confirmation.",
                    }

    is_quick_fix = tool_kind == "stamp-gate" and subcmd == "quick-fix"
    if not is_quick_fix and (
        (tool_kind == "stamp-gate" and subcmd == "track")
        or (tool_kind == "harness-core" and subcmd == "track-register")
    ):
        class_min_prefix = "--cl" if tool_kind == "harness-core" else "--class"
        for idx, tok in enumerate(clean_args[1:], start=1):
            matched_cls, cls_val = _match_long_flag(tok, "--class", class_min_prefix)
            if matched_cls:
                resolved_cls = cls_val if cls_val is not None else (clean_args[idx + 1] if idx + 1 < len(clean_args) else "")
                if resolved_cls == "quick_fix":
                    is_quick_fix = True
                    break

    if is_quick_fix:
        late_reason = _check_quick_fix_late_registration(target_ws)
        if late_reason:
            return {"decision": "force_ask", "reason": late_reason}

    return None


def evaluate_pre_command(
    workspace: Path,
    hook_input: dict[str, Any],
    spec_index: Optional[dict[str, Any]] = None,
    doc_cache: Optional[dict[str, Any]] = None,
    worktree_cache_getter: Optional[Callable[[Path], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Evaluate all 5 PreToolUse command gates deterministically across worktree contexts."""
    if is_harness_ignored(workspace):
        return {"decision": "allow"}

    tool_call = hook_input.get("toolCall") if isinstance(hook_input.get("toolCall"), dict) else {}
    if str(tool_call.get("name") or "") != "run_command":
        return {"decision": "allow"}

    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cmd_line = str(args.get("CommandLine") or "")
    if not cmd_line:
        return {"decision": "allow"}

    initial_cwd = _resolve_initial_cwd(workspace, hook_input)

    written_targets: set[str] = set()
    expanded_segments, expand_deny = _expand_shell_c_segments(cmd_line, initial_cwd, written_targets=written_targets)
    if expand_deny:
        return {"decision": "deny", "reason": expand_deny}

    segments_with_cwd = [(seg, seg_cwd) for seg, cwds, _, _, _ in expanded_segments for seg_cwd in cwds]
    if not segments_with_cwd:
        return {"decision": "allow"}

    try:
        real_base_ws = Path(os.path.realpath(str(workspace)))
    except OSError:
        real_base_ws = workspace
    _, base_common_dir = get_git_repo_identity(workspace)
    ws_resolve_memo: dict[str, Path] = {}
    ws_ctx_memo: dict[str, dict[str, Any]] = {}

    pending_force_ask: Optional[dict[str, Any]] = None
    for redir_target in sorted(written_targets):
        if _is_protected_state_shell_target(redir_target, [initial_cwd, workspace], include_harness_root=False):
            near_dir = _nearest_existing_dir(Path(redir_target))
            redir_ws = _resolve_segment_workspace(workspace, base_common_dir, near_dir, ws_resolve_memo) if near_dir else workspace
            if not is_harness_ignored(redir_ws):
                pending_force_ask = {
                    "decision": "force_ask",
                    "reason": "Shell output redirection targeting protected harness state file/directory requires explicit user confirmation.",
                }
                break

    def get_ws_ctx(seg_ws: Path) -> dict[str, Any]:
        key = str(seg_ws)
        if key in ws_ctx_memo:
            return ws_ctx_memo[key]
        try:
            is_base = Path(os.path.realpath(str(seg_ws))) == real_base_ws
        except OSError:
            is_base = seg_ws == workspace

        if is_base:
            s_idx = spec_index
            d_cache = doc_cache
        elif worktree_cache_getter is not None:
            wt_caches = worktree_cache_getter(seg_ws) or {}
            s_idx = wt_caches.get("specPackages")
            d_cache = wt_caches.get("docValidation")
        else:
            s_idx = None
            d_cache = None

        rem_res = _run_git(seg_ws, ["remote"])
        ctx = {
            "ignored": (not is_base) and is_harness_ignored(seg_ws),
            "branch": get_branch_name(seg_ws),
            "remRes": rem_res,
            "remotes": rem_res.stdout.strip() if rem_res.returncode == 0 else "",
            "stateDir": get_state_dir(seg_ws),
            "specIndex": s_idx,
            "docCache": d_cache,
        }
        ws_ctx_memo[key] = ctx
        return ctx

    virtual_branches: dict[str, set[str]] = {}
    branch_pipeline_entry: dict[str, set[str]] = {}
    branch_pipeline_uncertain: set[str] = set()
    prev_delim = ""

    for seg, cwds, seg_delim, in_cond_block, from_cond_shell in expanded_segments:
        if prev_delim not in ("&&", "||"):
            branch_pipeline_entry = {k: set(v) for k, v in virtual_branches.items()}
            branch_pipeline_uncertain.clear()
        if not seg:
            if seg_delim != "&&":
                for k in list(branch_pipeline_uncertain):
                    if k in branch_pipeline_entry:
                        virtual_branches[k] = virtual_branches.get(k, set()) | branch_pipeline_entry[k]
                branch_pipeline_uncertain.clear()
            prev_delim = seg_delim
            continue
        for seg_cwd in cwds:
            exe_base = os.path.basename(seg[0])

            if pending_force_ask is None and (
                exe_base in ("rm", "unlink", "mv", "cp", "tee", "truncate", "stamp-gate.sh", "harness_core.py")
                or exe_base in _SHELL_C_EXES
                or exe_base.startswith("python")
            ):
                guard_ws = _resolve_segment_workspace(workspace, base_common_dir, seg_cwd, ws_resolve_memo)
                if not is_harness_ignored(guard_ws):
                    manip_res = _check_stamp_gate_manipulation_guard(seg, guard_ws, seg_cwd=seg_cwd)
                    if manip_res is not None:
                        pending_force_ask = manip_res

            # Gate 1: Infinite mobile log stream block
            if exe_base == "adb" and "logcat" in seg:
                has_d = any(tok == "-d" or re.match(r"^-[a-zA-Z]*d[a-zA-Z]*$", tok) for tok in seg)
                if not has_d:
                    return {
                        "decision": "deny",
                        "reason": "Infinite mobile log stream blocked: 'adb logcat' without '-d' runs indefinitely. Use 'adb logcat -d' for snapshots or use scripts/mobile-logs.sh.",
                    }
            elif exe_base == "simctl" or (exe_base == "xcrun" and "simctl" in seg):
                log_idx = seg.index("log") if "log" in seg else None
                stream_idx = seg.index("stream") if "stream" in seg else None
                if log_idx is not None and stream_idx is not None and log_idx < stream_idx:
                    has_bound = any(re.match(r"^--(timeout|last)(=.*)?$", tok) for tok in seg)
                    if not has_bound:
                        return {
                            "decision": "deny",
                            "reason": "Infinite mobile log stream blocked: 'simctl log stream' without '--timeout' or '--last' runs indefinitely. Bound the stream or use scripts/mobile-logs.sh.",
                        }

            # Gate 2: PR-only main/master guard
            if exe_base == "git":
                git_subcmd, git_target_dir, subcmd_idx = _parse_git_invocation(seg, seg_cwd)
                seg_ws = _resolve_segment_workspace(workspace, base_common_dir, git_target_dir, ws_resolve_memo)
                ctx = get_ws_ctx(seg_ws)
                if ctx["ignored"]:
                    continue
                ws_key = str(seg_ws)
                effective_branches = virtual_branches.get(ws_key, {ctx["branch"]})
                is_protected_branch = any(b in ("main", "master") for b in effective_branches)
                rem_res = ctx["remRes"]
                remotes = ctx["remotes"]

                switched, proven_switch = _parse_git_branch_switch(seg, git_subcmd, subcmd_idx, seg_ws)
                if switched is not None:
                    cur_set = set(virtual_branches.get(ws_key, {ctx["branch"]}))
                    if ws_key not in branch_pipeline_entry:
                        branch_pipeline_entry[ws_key] = set(cur_set)
                    unconditional = (
                        proven_switch
                        and len(cwds) == 1
                        and not in_cond_block
                        and not from_cond_shell
                        and prev_delim not in ("||", "|", "|&")
                        and seg_delim == "&&"
                    )
                    if switched == "-":
                        cur_set.add("main")
                        virtual_branches[ws_key] = cur_set
                        branch_pipeline_uncertain.add(ws_key)
                    elif unconditional:
                        virtual_branches[ws_key] = {switched}
                        branch_pipeline_uncertain.add(ws_key)
                    else:
                        cur_set.add(switched)
                        virtual_branches[ws_key] = cur_set
                        branch_pipeline_uncertain.add(ws_key)
                    continue

                if git_subcmd == "push":
                    if subcmd_idx >= 0:
                        pos: list[str] = []
                        push_all_or_mirror = False
                        pi = subcmd_idx + 1
                        pn = len(seg)
                        saw_push_dd = False
                        push_val_opts = ("-o", "--push-option", "--repo", "--receive-pack", "--exec", "--upload-pack")
                        while pi < pn:
                            ptok = seg[pi]
                            if not saw_push_dd and ptok == "--":
                                saw_push_dd = True
                                pi += 1
                                continue
                            if not saw_push_dd and ptok.startswith("-"):
                                if ptok in ("--all", "--mirror", "--branches"):
                                    push_all_or_mirror = True
                                elif ptok in push_val_opts:
                                    pi += 2
                                    continue
                                elif not ptok.startswith("--") and len(ptok) > 2 and "o" in ptok[1:]:
                                    if ptok.index("o") == len(ptok) - 1:
                                        pi += 2
                                        continue
                                    pi += 1
                                    continue
                                pi += 1
                                continue
                            pos.append(ptok)
                            pi += 1

                        targets_main = "ok"
                        if push_all_or_mirror:
                            targets_main = "targets_main"
                        elif len(pos) == 0:
                            targets_main = "bare"
                        elif len(pos) == 1:
                            targets_main = "remote_only"
                        else:
                            for refspec in pos[1:]:
                                stripped = refspec.lstrip("+")
                                if stripped == ":":
                                    targets_main = "targets_main"
                                    break
                                if ":" in refspec:
                                    dest = refspec.rsplit(":", 1)[1].lstrip("+")
                                    dest_norm = re.sub(r"^(?:refs/)?heads/", "", dest)
                                    if dest_norm in ("main", "master") or (
                                        any(ch in dest for ch in "*?[")
                                        and any(
                                            fnmatch.fnmatchcase(cand, dest)
                                            for cand in ("main", "master", "heads/main", "heads/master", "refs/heads/main", "refs/heads/master")
                                        )
                                    ):
                                        targets_main = "targets_main"
                                        break
                                else:
                                    ref_norm = re.sub(r"^(?:refs/)?heads/", "", stripped)
                                    if (
                                        ref_norm in ("main", "master")
                                        or (is_protected_branch and ref_norm in ("HEAD", "@"))
                                        or (
                                            any(ch in stripped for ch in "*?[")
                                            and any(
                                                fnmatch.fnmatchcase(cand, stripped)
                                                for cand in ("main", "master", "heads/main", "heads/master", "refs/heads/main", "refs/heads/master")
                                            )
                                        )
                                    ):
                                        targets_main = "targets_main"
                                        break

                        if rem_res.returncode != 0 and (
                            targets_main == "targets_main"
                            or (targets_main in ("bare", "remote_only") and is_protected_branch)
                        ):
                            return {
                                "decision": "deny",
                                "reason": "Unable to verify git remotes on main/master (git remote failed or timed out).",
                            }
                        if remotes:
                            if targets_main == "targets_main":
                                return {
                                    "decision": "deny",
                                    "reason": "Direct push to main/master is blocked. Pull requests are required for main/master.",
                                }
                            if targets_main in ("bare", "remote_only") and is_protected_branch:
                                return {
                                    "decision": "deny",
                                    "reason": "Direct push to main/master is blocked. Pull requests are required for main/master.",
                                }
                elif git_subcmd == "merge" and is_protected_branch:
                    ff_only = False
                    merge_pos: list[str] = []
                    if subcmd_idx >= 0:
                        mi = subcmd_idx + 1
                        mn = len(seg)
                        saw_merge_dd = False
                        merge_val_opts = (
                            "-m",
                            "-F",
                            "-s",
                            "-X",
                            "--message",
                            "--file",
                            "--strategy",
                            "--strategy-option",
                            "--into-name",
                            "--cleanup",
                        )
                        merge_eq_opts = (
                            "--message=",
                            "--file=",
                            "--strategy=",
                            "--strategy-option=",
                            "--into-name=",
                            "--cleanup=",
                            "--gpg-sign=",
                        )
                        while mi < mn:
                            mtok = seg[mi]
                            if not saw_merge_dd and mtok == "--":
                                saw_merge_dd = True
                                mi += 1
                                continue
                            if not saw_merge_dd and mtok.startswith("-"):
                                if mtok == "--ff-only":
                                    ff_only = True
                                elif mtok in ("--no-ff", "--ff"):
                                    ff_only = False
                                elif mtok in merge_val_opts:
                                    mi += 2
                                    continue
                                elif mtok.startswith(merge_eq_opts) or mtok == "--gpg-sign":
                                    mi += 1
                                    continue
                                elif not mtok.startswith("--") and len(mtok) > 1:
                                    consumed = False
                                    for pos_ch, ch in enumerate(mtok[1:]):
                                        if ch in ("m", "F", "s", "X"):
                                            mi += 2 if pos_ch == len(mtok[1:]) - 1 else 1
                                            consumed = True
                                            break
                                    if consumed:
                                        continue
                                mi += 1
                                continue
                            merge_pos.append(mtok)
                            mi += 1
                    if rem_res.returncode != 0:
                        return {
                            "decision": "deny",
                            "reason": "Unable to verify git remotes on main/master (git remote failed or timed out).",
                        }
                    if not (ff_only and remotes):
                        if remotes:
                            return {
                                "decision": "deny",
                                "reason": "Direct git merge into main/master is blocked when a remote is configured. Pull requests are required.",
                            }
                        target_branch = merge_pos[0] if merge_pos else ""
                        if target_branch:
                            mb_res = _run_git(seg_ws, ["merge-base", "HEAD", target_branch])
                            merge_base = mb_res.stdout.strip() if mb_res.returncode == 0 else "HEAD"
                            diff_res = _run_git(seg_ws, ["diff", "--name-only", "--diff-filter=ACMR", f"{merge_base}..{target_branch}"])
                            all_res = _run_git(seg_ws, ["diff", "--name-only", f"{merge_base}..{target_branch}"])
                            if diff_res.returncode != 0 or all_res.returncode != 0:
                                return {
                                    "decision": "deny",
                                    "reason": "Merge blocked: unable to inspect branch diff (git diff failed or timed out).",
                                }
                            diff_files = [l for l in diff_res.stdout.splitlines() if l.strip()]
                            all_merge_diff = [l for l in all_res.stdout.splitlines() if l.strip()]

                            wt_for_branch: Optional[Path] = None
                            for wt_info in list_linked_worktrees(seg_ws):
                                if wt_info.get("branch") == target_branch:
                                    wt_for_branch = Path(wt_info["path"])
                                    break

                            target_slug = slugify_branch(target_branch)
                            wt_state_dir = wt_for_branch / ".harness" / "state" / target_slug if wt_for_branch is not None else None
                            seg_state_dir = seg_ws / ".harness" / "state" / target_slug

                            track_state_dir = (
                                wt_state_dir
                                if (wt_state_dir is not None and (wt_state_dir / "track.json").is_file())
                                else seg_state_dir
                            )
                            branch_track = get_branch_track(seg_ws, state_dir=track_state_dir, target_ref=target_branch)

                            if branch_track != "quick_fix":
                                walkthrough_found = False
                                has_any_wt = False
                                wt_err = ""
                                for f in diff_files:
                                    if f.startswith("docs/walkthroughs/") and f.endswith(".md"):
                                        has_any_wt = True
                                        show_res = _run_git(seg_ws, ["show", f"{target_branch}:{f}"])
                                        wt_content = show_res.stdout if show_res.returncode == 0 else ""
                                        ok, err = validate_walkthrough(wt_content, all_merge_diff)
                                        if ok:
                                            walkthrough_found = True
                                            break
                                        wt_err = err
                                if not walkthrough_found:
                                    check_ws = wt_for_branch or seg_ws
                                    search_roots = (
                                        [wt_for_branch, seg_ws]
                                        if (wt_for_branch is not None and wt_for_branch != seg_ws)
                                        else [seg_ws]
                                    )
                                    local_ok, local_has_any, local_err = _find_valid_gitignored_walkthrough(
                                        check_ws, search_roots, all_merge_diff
                                    )
                                    if local_ok:
                                        walkthrough_found = True
                                    elif local_has_any:
                                        has_any_wt = True
                                        if local_err:
                                            wt_err = local_err

                                if not walkthrough_found:
                                    if not has_any_wt:
                                        return {
                                            "decision": "deny",
                                            "reason": "Local merge into main requires a walkthrough in docs/walkthroughs/*.md covering every changed file.",
                                        }
                                    return {"decision": "deny", "reason": f"Local merge into main blocked: {wt_err}"}

                            for f in diff_files:
                                if f in ("docs/canon/glossary.md", "docs/parking-lot.md"):
                                    continue
                                if f == "README.md" or (f.startswith("docs/") and f.endswith(".md")):
                                    show_doc = _run_git(seg_ws, ["show", f"{target_branch}:{f}"])
                                    doc_content = show_doc.stdout if show_doc.returncode == 0 else ""
                                    if not has_glossary_section(doc_content):
                                        return {
                                            "decision": "deny",
                                            "reason": f"Local merge documentation file '{f}' is missing a valid Technical Glossary section",
                                        }

                            if branch_track != "quick_fix":
                                target_tree_sha = compute_code_tree_sha(seg_ws, target_branch)
                                if target_tree_sha == "UNBORN":
                                    return {
                                        "decision": "deny",
                                        "reason": f"Local merge stamps cannot verify UNBORN tree SHA for '{target_branch}'.",
                                    }

                                pr_review_path = (
                                    wt_state_dir / "pr-review-pass.json"
                                    if (wt_state_dir is not None and (wt_state_dir / "pr-review-pass.json").is_file())
                                    else seg_state_dir / "pr-review-pass.json"
                                )
                                pr_ok, pr_err, pr_data = _validate_pr_review_stamp_data(
                                    pr_review_path,
                                    target_tree_sha,
                                    f"Local merge into main blocked (state .harness/state/{target_slug})",
                                )
                                if not pr_ok:
                                    return {"decision": "deny", "reason": pr_err}

                                scope_err = _check_allowed_files_scope(
                                    all_merge_diff,
                                    pr_data,
                                    "Local merge blocked",
                                )
                                if scope_err is not None:
                                    return scope_err

                                need_ui, seg_ui_info, _ = requires_ui_stamp(wt_for_branch or seg_ws, diff_files=diff_files)
                                ui_path = (
                                    wt_state_dir / "ui-pass.json"
                                    if (wt_state_dir is not None and (wt_state_dir / "ui-pass.json").is_file())
                                    else seg_state_dir / "ui-pass.json"
                                )
                                if need_ui or ui_path.is_file():
                                    if wt_for_branch is not None:
                                        req_web = [f for f in seg_ui_info["webFiles"] if (wt_for_branch / f).is_file()]
                                    else:
                                        req_web = [
                                            f
                                            for f in seg_ui_info["webFiles"]
                                            if _run_git(seg_ws, ["cat-file", "-e", f"{target_branch}:{f}"]).returncode == 0
                                        ]
                                    ui_ok, ui_err = _validate_ui_stamp_data(
                                        ui_path,
                                        target_tree_sha,
                                        req_web,
                                        f"Local merge blocked (state .harness/state/{target_slug})",
                                    )
                                    if not ui_ok:
                                        return {"decision": "deny", "reason": ui_err}

            # Gate 3: Package install verification
            pkgs = extract_install_packages(seg)
            if pkgs:
                pkg_target_dir = _extract_pkg_target_dir(seg, seg_cwd)
                seg_ws = _resolve_segment_workspace(workspace, base_common_dir, pkg_target_dir, ws_resolve_memo)
                ctx = get_ws_ctx(seg_ws)
                if not ctx["ignored"]:
                    verified_data = read_json_file(ctx["stateDir"] / "context7-verified.json") or {}
                    verified_pkgs = verified_data.get("packages") if isinstance(verified_data.get("packages"), dict) else {}
                    unverified: list[str] = []
                    for pkg in pkgs:
                        if verified_pkgs.get(pkg) is not None:
                            continue
                        if _check_pkg_in_specs_with_index(seg_ws, pkg, spec_index=ctx["specIndex"]):
                            continue
                        unverified.append(pkg)
                    if unverified:
                        return {
                            "decision": "deny",
                            "reason": (
                                f"Package install blocked: unverified package(s): {' '.join(unverified)}. "
                                "Verify versions using dependency-versions / context7 before installing. "
                                "Run: stamp-gate.sh context7 --package <pkg> --version <ver> --source <locked|greenfield-latest>"
                            ),
                        }

            # Gate 4: 5-point hard PR gate (gh pr create)
            if exe_base == "gh":
                if _is_gh_pr_create(seg):
                    seg_ws = _resolve_segment_workspace(workspace, base_common_dir, seg_cwd, ws_resolve_memo)
                    ctx = get_ws_ctx(seg_ws)
                    if ctx["ignored"]:
                        continue
                    ws_key = str(seg_ws)
                    effective_branches = virtual_branches.get(ws_key, {ctx["branch"]})
                    is_protected_branch = any(b in ("main", "master") for b in effective_branches)
                    state_dir = ctx["stateDir"]
                    seg_doc_cache = ctx["docCache"]

                    base = _resolve_base_branch(seg_ws)
                    if not base:
                        return {
                            "decision": "deny",
                            "reason": "PR creation blocked: cannot resolve base branch (origin/main, origin/master, main, master)",
                        }
                    if is_protected_branch:
                        return {
                            "decision": "deny",
                            "reason": "PR creation blocked: pull requests cannot be opened from main/master branch",
                        }
                    st_res = _run_git(seg_ws, ["status", "--porcelain"])
                    if st_res.returncode != 0:
                        return {
                            "decision": "deny",
                            "reason": "PR creation blocked: unable to verify working tree status (git status failed or timed out).",
                        }
                    if st_res.stdout.strip():
                        return {
                            "decision": "deny",
                            "reason": "PR creation blocked: working tree is dirty. Commit or stash all changes before creating PR.",
                        }

                    mb_res = _run_git(seg_ws, ["merge-base", base, "HEAD"])
                    merge_base = mb_res.stdout.strip() if mb_res.returncode == 0 else base
                    diff_key = f"{merge_base}..{get_head_oid(seg_ws)}"
                    diff_res = _run_git(seg_ws, ["diff", "--name-only", "--diff-filter=ACMR", f"{merge_base}..HEAD"])
                    all_res = _run_git(seg_ws, ["diff", "--name-only", f"{merge_base}..HEAD"])
                    if diff_res.returncode != 0 or all_res.returncode != 0:
                        return {
                            "decision": "deny",
                            "reason": "PR creation blocked: unable to inspect PR diff (git diff failed or timed out).",
                        }
                    diff_files = [l for l in diff_res.stdout.splitlines() if l.strip()]
                    all_diff = [l for l in all_res.stdout.splitlines() if l.strip()]

                    branch_track = get_branch_track(seg_ws, state_dir=state_dir)
                    cached_docs = seg_doc_cache.get("docs", {}) if isinstance(seg_doc_cache, dict) else {}

                    if branch_track != "quick_fix":
                        walkthrough_found = False
                        has_any_wt = False
                        wt_err = ""

                        for f in diff_files:
                            if f.startswith("docs/walkthroughs/") and f.endswith(".md"):
                                has_any_wt = True
                                wt_path = seg_ws / f
                                if wt_path.is_file():
                                    try:
                                        fst = wt_path.stat()
                                        c_entry = cached_docs.get(f)
                                        if (
                                            isinstance(c_entry, dict)
                                            and c_entry.get("mtimeNs") == fst.st_mtime_ns
                                            and c_entry.get("size") == fst.st_size
                                            and c_entry.get("diffKey") == diff_key
                                        ):
                                            ok = bool(c_entry.get("walkthroughValid"))
                                            err = str(c_entry.get("walkthroughError") or "")
                                        else:
                                            ok, err = validate_walkthrough(
                                                wt_path.read_text(encoding="utf-8", errors="ignore"), all_diff
                                            )
                                    except OSError:
                                        ok, err = False, "Unable to read walkthrough file."
                                    if ok:
                                        walkthrough_found = True
                                        break
                                    wt_err = err

                        if not walkthrough_found:
                            local_ok, local_has_any, local_err = _find_valid_gitignored_walkthrough(
                                seg_ws, [seg_ws], all_diff, cached_docs=cached_docs, diff_key=diff_key
                            )
                            if local_ok:
                                walkthrough_found = True
                            elif local_has_any:
                                has_any_wt = True
                                if local_err:
                                    wt_err = local_err

                        if not walkthrough_found:
                            if not has_any_wt:
                                return {
                                    "decision": "deny",
                                    "reason": "PR creation blocked: missing walkthrough. PR diff must include at least one docs/walkthroughs/*.md file.",
                                }
                            return {"decision": "deny", "reason": f"PR creation blocked: {wt_err}"}

                    for f in diff_files:
                        if f in ("docs/canon/glossary.md", "docs/parking-lot.md"):
                            continue
                        if f == "README.md" or (f.startswith("docs/") and f.endswith(".md")):
                            doc_path = seg_ws / f
                            if doc_path.is_file():
                                try:
                                    fst = doc_path.stat()
                                    c_entry = cached_docs.get(f)
                                    if (
                                        isinstance(c_entry, dict)
                                        and c_entry.get("mtimeNs") == fst.st_mtime_ns
                                        and c_entry.get("size") == fst.st_size
                                        and "hasGlossary" in c_entry
                                    ):
                                        ok_glossary = bool(c_entry["hasGlossary"])
                                    else:
                                        ok_glossary = has_glossary_section(
                                            doc_path.read_text(encoding="utf-8", errors="ignore")
                                        )
                                except OSError:
                                    ok_glossary = False
                                if not ok_glossary:
                                    return {
                                        "decision": "deny",
                                        "reason": f"PR creation blocked: documentation file '{f}' is missing a valid Technical Glossary / Teknik Terimler Sözlüğü section.",
                                    }

                    if branch_track != "quick_fix":
                        stamps_ok, verify_err = verify_pr_stamps(seg_ws, diff_files=diff_files)
                        if not stamps_ok:
                            return {
                                "decision": "deny",
                                "reason": f"PR creation blocked: PR stamps verification failed: {verify_err}",
                            }

                        pr_data = read_json_file(state_dir / "pr-review-pass.json") or {}
                        allowed_files = pr_data.get("allowedFiles")
                        if isinstance(allowed_files, list) and len(allowed_files) > 0:
                            base_diff_res = _run_git(seg_ws, ["diff", "--name-only", f"{base}..HEAD"])
                            if base_diff_res.returncode != 0:
                                return {
                                    "decision": "deny",
                                    "reason": "PR creation blocked: unable to verify allowedFiles scope (git diff failed or timed out).",
                                }
                            scope_err = _check_allowed_files_scope(
                                [l for l in base_diff_res.stdout.splitlines() if l.strip()],
                                pr_data,
                                "PR creation blocked",
                            )
                            if scope_err is not None:
                                return scope_err

        if seg_delim != "&&":
            for k in list(branch_pipeline_uncertain):
                if k in branch_pipeline_entry:
                    virtual_branches[k] = virtual_branches.get(k, set()) | branch_pipeline_entry[k]
            branch_pipeline_uncertain.clear()
        prev_delim = seg_delim

    live_block = _check_impeccable_live_guard(cmd_line)
    if live_block is not None:
        return live_block

    if pending_force_ask is not None:
        return pending_force_ask

    return {"decision": "allow"}


def run_sync_graphify(workspace: Path) -> int:
    """Run incremental graphify update synchronously and log to ``.harness/logs/graphify-hook.log``."""
    graphify_out = workspace / "graphify-out"
    if not graphify_out.is_dir():
        return 0
    log_dir = workspace / ".harness" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "graphify-hook.log"

    local_py = graphify_out / ".graphify_python"
    if local_py.is_file() and os.access(local_py, os.X_OK):
        cmd = [str(local_py), "-m", "graphify", "--update", "--no-viz"]
    else:
        graphify_bin = os.environ.get("HARNESS_GRAPHIFY_BIN", "graphify")
        cmd = [graphify_bin, "--update", "--no-viz"]

    timeout_sec = max(1, int(os.environ.get("HARNESS_GRAPHIFY_TIMEOUT_SEC", "120")))
    try:
        with open(log_file, "a", encoding="utf-8") as lf:
            proc = subprocess.run(cmd, cwd=str(workspace), stdout=lf, stderr=subprocess.STDOUT, timeout=timeout_sec)
        return proc.returncode
    except Exception as exc:
        try:
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(f"graphify invocation failed: {exc}\n")
        except OSError:
            pass
        return 1


def evaluate_post_command(
    workspace: Path,
    hook_input: dict[str, Any],
    on_graphify_trigger: Optional[Callable[[Path, str], None]] = None,
    on_worktree_touched: Optional[Callable[[Path], None]] = None,
) -> dict[str, Any]:
    """Handle PostToolUse automation: set pr-audit-pending and trigger/queue graphify updates."""
    if is_harness_ignored(workspace):
        return {}

    tool_call = hook_input.get("toolCall") if isinstance(hook_input.get("toolCall"), dict) else {}
    if str(tool_call.get("name") or "") != "run_command":
        return {}

    has_error = hook_input.get("error")
    if not has_error and isinstance(hook_input.get("toolOutput"), dict):
        has_error = hook_input["toolOutput"].get("error")
    if not has_error:
        has_error = hook_input.get("toolError")
    if has_error:
        return {}

    args = tool_call.get("args") if isinstance(tool_call.get("args"), dict) else {}
    cmd_line = str(args.get("CommandLine") or "")
    if not cmd_line:
        return {}

    initial_cwd = _resolve_initial_cwd(workspace, hook_input)
    expanded_segments, expand_deny = _expand_shell_c_segments(cmd_line, initial_cwd)
    if not expand_deny and expanded_segments:
        segments_with_cwd = [(seg, seg_cwd) for seg, cwds, _, _, _ in expanded_segments for seg_cwd in cwds]
    else:
        segments_with_cwds = iter_command_segments_with_possible_cwds(cmd_line, initial_cwd)
        segments_with_cwd = [(seg, seg_cwd) for seg, cwds in segments_with_cwds for seg_cwd in cwds]
    if not segments_with_cwd:
        return {}

    _, base_common_dir = get_git_repo_identity(workspace)
    ws_resolve_memo: dict[str, Path] = {}
    conv_id = str(hook_input.get("conversationId") or "").strip()
    trigger_fn = on_graphify_trigger or (lambda ws, _reason: run_sync_graphify(ws))

    for seg, seg_cwd in segments_with_cwd:
        if not seg:
            continue
        exe_base = os.path.basename(seg[0])

        if exe_base == "gh":
            if _is_gh_pr_create(seg):
                seg_ws = _resolve_segment_workspace(workspace, base_common_dir, seg_cwd, ws_resolve_memo)
                if not (seg_ws != workspace and is_harness_ignored(seg_ws)):
                    tool_output = hook_input.get("toolOutput")
                    if isinstance(tool_output, dict):
                        if "output" in tool_output and tool_output["output"] is not None:
                            raw_out = str(tool_output["output"])
                        else:
                            raw_out = json.dumps(tool_output)
                    elif tool_output is not None:
                        raw_out = str(tool_output)
                    else:
                        raw_out = str(hook_input.get("output") or "")
                    m_url = re.search(r"https?://[^ ]+/pull/[0-9]+", raw_out)
                    pr_url = m_url.group(0) if m_url else raw_out.replace("\n", "").rstrip()
                    state_dir = get_state_dir(seg_ws)
                    pending_payload: dict[str, Any] = {
                        "prUrl": pr_url,
                        "stopRetries": 0,
                        "auditDispatched": False,
                    }
                    if conv_id:
                        pending_payload["conversationId"] = conv_id
                    with locked_state_file(state_dir, "pr-audit-pending"):
                        atomic_write_json(state_dir, "pr-audit-pending.json", pending_payload)
                    if on_worktree_touched is not None:
                        on_worktree_touched(seg_ws)

            if _is_gh_pr_subcommand(seg, "merge"):
                seg_ws = _resolve_segment_workspace(workspace, base_common_dir, seg_cwd, ws_resolve_memo)
                if not (seg_ws != workspace and is_harness_ignored(seg_ws)):
                    trigger_fn(seg_ws, "gh_pr_merge")

        elif exe_base == "git":
            git_subcmd, git_target_dir, _ = _parse_git_invocation(seg, seg_cwd)
            if git_subcmd in ("merge", "pull"):
                seg_ws = _resolve_segment_workspace(workspace, base_common_dir, git_target_dir, ws_resolve_memo)
                if not (seg_ws != workspace and is_harness_ignored(seg_ws)):
                    if get_branch_name(seg_ws) in ("main", "master"):
                        trigger_fn(seg_ws, f"git_{git_subcmd}")

    return {}


EFFORT_PROFILE_HEADERS = {
    "LOW": "[EFFORT_PROFILE: LOW — Hedef odaklı çalış; en fazla 3 okuma turu yap, spekülatif dallanma yapma, yanıtı kısa tut.]",
    "MEDIUM": "[EFFORT_PROFILE: MEDIUM — Standart TDD döngüsü uygula; yalnız görev kapsamındaki dosyaları ve doğrudan bağımlılıklarını incele.]",
    "HIGH": "[EFFORT_PROFILE: HIGH — Katman sınırlarını, LSP tanılamalarını ve kenar durumları çapraz doğrula; her iddiayı dosya/satır kanıtına bağla.]",
    "XHIGH": "[EFFORT_PROFILE: XHIGH — Derin çok adımlı muhakeme uygula; katman sözleşmelerini, tip güvenliğini ve tüm hata/kenar yollarını uçtan uca doğrula.]",
    "MAX": "[EFFORT_PROFILE: MAX — Sıfır varsayım; tüm bağımlılık zincirini, karşı-örnekleri ve güvenlik/kanon değişmezlerini satır satır kanıtla.]",
}
SWARM_UNSUPPORTED_REASON = "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."
SWARM_SLASH_CMD_RE = re.compile(r"(?:^|\s)/swarm(?:\s|$)", re.IGNORECASE)
TIER_DEFAULT_EFFORT = {
    "trivial_lookup": "LOW",
    "bounded_execution": "MEDIUM",
    "multi_module_integration": "HIGH",
    "critical_architecture_or_audit": "MAX",
}
SELF_PR_AUDIT_RE = re.compile(
    r"(pr[-_\s]*audit|post[-_\s]*pr|review[-_\s]*pr|pr[-_\s]*review|pr[-_\s]*denet|pull[-_\s]*request[-_\s]*(?:audit|review))"
)
PROMPT_ABS_PATH_RE = re.compile(r"(?<![A-Za-z0-9_.-])(/[^\s\"'`<>()\[\],;]+)")


def is_valid_effort_profile(effort: str) -> bool:
    """Return True if ``effort`` is one of LOW|MEDIUM|HIGH|XHIGH|MAX."""
    return effort in EFFORT_PROFILE_HEADERS


def default_effort_for_tier(tier: str) -> Optional[str]:
    """Return default EFFORT_PROFILE for a dispatch complexity tier."""
    return TIER_DEFAULT_EFFORT.get(tier)


ORCHESTRATOR_FAMILIES = frozenset(
    ("orchestrator", "orchestrator_neon", "orchestrator_carbon", "orchestrator_argon")
)
VALID_SUBAGENT_MODEL_TIERS = frozenset(("inherit", "flash_lite", "flash", "pro"))
FORBIDDEN_WORKFLOW_MODULES = frozenset(
    ("subprocess", "pty", "shutil", "commands", "ctypes", "importlib", "popen2", "builtins", "posix", "nt", "_posixsubprocess")
)
FORBIDDEN_WORKFLOW_OS_ATTRS = frozenset(("system", "popen", "fork", "forkpty"))
FORBIDDEN_WORKFLOW_OS_PREFIXES = ("exec", "spawn", "posix_spawn")
FORBIDDEN_WORKFLOW_BUILTINS = frozenset(("eval", "exec", "compile", "__import__", "getattr"))
MAX_WORKFLOW_SCRIPT_BYTES = 1_048_576


def resolve_subagent_model(
    parent_model: str,
    tier: str,
    caller_model: str = "",
    floor_upgraded: bool = False,
) -> str:
    """Resolve parent-aware Antigravity ``invoke_subagent`` Model tier."""
    family = classify_parent_model(parent_model)
    if tier == "trivial_lookup":
        return "flash_lite"
    if tier == "bounded_execution":
        if family in (*ORCHESTRATOR_FAMILIES, "hydrogen", "frontier_low", "claude_sonnet"):
            return "inherit"
        if family in ("neon", "carbon", "argon", "claude_opus", "custom"):
            return "pro"
        return "flash"
    if tier == "multi_module_integration":
        if family in ORCHESTRATOR_FAMILIES:
            return "pro"
        if family in ("neon", "carbon"):
            return "inherit" if caller_model == "inherit" else "pro"
        if family in ("claude_opus", "argon", "custom"):
            return "inherit"
        if family in ("frontier_low", "hydrogen", "claude_sonnet", "flash"):
            return "pro"
        return "pro" if floor_upgraded else "inherit"
    if tier == "critical_architecture_or_audit":
        if family in ("neon", "carbon", "claude_opus", "argon", "custom"):
            return "inherit"
        return "pro"
    raise ValueError(f"Unknown subagent dispatch tier: {tier}")


def dispatch_register(
    workspace: Path,
    role: str,
    type_name: str,
    tier: str,
    model: str,
    effort: str,
    timestamp: Optional[str] = None,
    conversation_id: str = "",
) -> None:
    """Atomically register a subagent dispatch entry in ``subagent-dispatch.json`` under ``flock``."""
    state_dir = get_state_dir(workspace)
    ts = timestamp or utc_now_iso()
    norm_conv = (conversation_id or "").strip()
    with locked_state_file(state_dir, "subagent-dispatch"):
        dispatch_path = state_dir / "subagent-dispatch.json"
        existing = read_json_file(dispatch_path)
        if not isinstance(existing, dict):
            existing = {}
        raw_entries = existing.get("entries")
        entries: dict[str, Any] = dict(raw_entries) if isinstance(raw_entries, dict) else {}
        raw_queues = existing.get("pendingQueues")
        pending_queues: dict[str, Any] = dict(raw_queues) if isinstance(raw_queues, dict) else {}

        entry: dict[str, Any] = {
            "typeName": type_name,
            "tier": tier,
            "model": model,
            "effortProfile": effort,
            "consumed": False,
            "timestamp": ts,
        }
        if norm_conv:
            entry["conversationId"] = norm_conv

        if role not in pending_queues or not isinstance(pending_queues.get(role), list):
            prev_entry = entries.get(role)
            if isinstance(prev_entry, dict) and prev_entry.get("consumed") is False:
                queue: list[dict[str, Any]] = [dict(prev_entry)]
            else:
                queue = []
        else:
            queue = [dict(item) for item in pending_queues[role] if isinstance(item, dict)]

        queue.append(dict(entry))
        consumed_indices = [idx for idx, item in enumerate(queue) if item.get("consumed") is True]
        if len(consumed_indices) > 20:
            drop_set = set(consumed_indices[:-20])
            queue = [item for idx, item in enumerate(queue) if idx not in drop_set]

        pending_queues[role] = queue
        entries[role] = dict(entry)
        existing["entries"] = entries
        existing["pendingQueues"] = pending_queues
        atomic_write_json(state_dir, "subagent-dispatch.json", existing)


def context7_register(
    workspace: Path,
    pkg: str,
    ver: str,
    src: str,
    timestamp: Optional[str] = None,
) -> None:
    """Atomically register a verified Context7 package entry under ``flock``."""
    state_dir = get_state_dir(workspace)
    ts = timestamp or utc_now_iso()
    with locked_state_file(state_dir, "context7-verified"):
        c7_path = state_dir / "context7-verified.json"
        existing = read_json_file(c7_path)
        if not isinstance(existing, dict) or not isinstance(existing.get("packages"), dict):
            existing = {"packages": {}}
        pkgs = dict(existing["packages"])
        pkgs[pkg] = {"version": ver, "source": src, "timestamp": ts}
        existing["packages"] = pkgs
        atomic_write_json(state_dir, "context7-verified.json", existing)


def _ordered_candidate_worktrees(workspace: Path, prompt_text: str = "") -> list[Path]:
    """Return ``[workspace]`` followed by prompt-mentioned siblings and remaining linked worktrees."""
    try:
        real_ws = Path(os.path.realpath(str(workspace)))
    except OSError:
        real_ws = workspace
    real_ws_str = str(real_ws)

    siblings: list[tuple[Path, str, str]] = []
    seen_real: set[str] = {real_ws_str}
    for wt in list_linked_worktrees(workspace):
        wt_real = wt.get("path") or ""
        wt_raw = wt.get("rawPath") or wt_real
        if not wt_real or wt_real in seen_real:
            continue
        wt_path = Path(wt_real)
        if not wt_path.is_dir() or is_harness_ignored(wt_path):
            continue
        seen_real.add(wt_real)
        siblings.append((wt_path, wt_real, wt_raw))

    if not siblings:
        return [real_ws]

    mentioned_rank: dict[str, tuple[int, int]] = {}
    if prompt_text:
        for idx, (wt_path, wt_real, wt_raw) in enumerate(siblings):
            best_pos: Optional[int] = None
            for cand in dict.fromkeys((wt_real, wt_raw)):
                if not cand:
                    continue
                m = re.search(re.escape(cand) + r"(?=/|[^A-Za-z0-9_.-]|$)", prompt_text)
                if m is not None and (best_pos is None or m.start() < best_pos):
                    best_pos = m.start()
            if best_pos is not None:
                mentioned_rank[wt_real] = (best_pos, -len(wt_real))

        for m in PROMPT_ABS_PATH_RE.finditer(prompt_text):
            raw_tok = m.group(1)
            tok_pos = m.start(1)
            cand_dir = _nearest_existing_dir(Path(raw_tok))
            if cand_dir is None:
                continue
            try:
                real_tok = os.path.realpath(str(cand_dir))
            except OSError:
                real_tok = str(cand_dir)
            for wt_path, wt_real, _ in siblings:
                if real_tok == wt_real or real_tok.startswith(wt_real + "/"):
                    prev = mentioned_rank.get(wt_real)
                    cand_rank = (tok_pos, -len(wt_real))
                    if prev is None or cand_rank < prev:
                        mentioned_rank[wt_real] = cand_rank

    mentioned = [wt for wt, wt_real, _ in siblings if wt_real in mentioned_rank]
    mentioned.sort(key=lambda p: mentioned_rank[str(p)])
    unmentioned = [wt for wt, wt_real, _ in siblings if wt_real not in mentioned_rank]
    return [real_ws, *mentioned, *unmentioned]


def _conversation_matches(record: dict[str, Any], current_conv_id: str) -> tuple[bool, bool]:
    """Return ``(is_compatible, is_exact_match)`` comparing optional ``conversationId`` fields."""
    rec_conv = str(record.get("conversationId") or "").strip()
    cur_conv = current_conv_id.strip()
    if rec_conv and cur_conv:
        matched = rec_conv == cur_conv
        return matched, matched
    return True, False


def _existing_state_dir(wt: Path) -> Optional[Path]:
    """Return ``wt/.harness/state/<slug>`` only if it already exists on disk."""
    state_dir = wt / ".harness" / "state" / get_branch_slug(wt)
    return state_dir if state_dir.is_dir() else None


def mark_pr_audit_dispatched(
    workspace: Path,
    hook_input: dict[str, Any],
    preferred_ws: Optional[Path] = None,
) -> None:
    """Atomically set ``auditDispatched = True`` on matching ``pr-audit-pending.json``."""
    args = (hook_input.get("toolCall") or {}).get("args") if isinstance(hook_input.get("toolCall"), dict) else {}
    prompt_text = str(args.get("Prompt") or "") if isinstance(args, dict) else ""
    cur_conv = str(hook_input.get("conversationId") or "").strip()

    ordered: list[Path] = []
    seen: set[str] = set()
    if preferred_ws is not None:
        try:
            real_pref = Path(os.path.realpath(str(preferred_ws)))
        except OSError:
            real_pref = preferred_ws
        ordered.append(real_pref)
        seen.add(str(real_pref))
    for wt in _ordered_candidate_worktrees(workspace, prompt_text):
        key = str(wt)
        if key not in seen:
            seen.add(key)
            ordered.append(wt)

    passes = (True, False) if cur_conv else (False,)
    for require_exact in passes:
        for wt in ordered:
            state_dir = _existing_state_dir(wt)
            if state_dir is None:
                continue
            pending_file = state_dir / "pr-audit-pending.json"
            if not pending_file.is_file():
                continue
            with locked_state_file(state_dir, "pr-audit-pending"):
                data = read_json_file(pending_file)
                if not isinstance(data, dict) or bool(data.get("auditDispatched", False)) is True:
                    continue
                matches, exact = _conversation_matches(data, cur_conv)
                if not matches:
                    continue
                if require_exact and not exact:
                    continue
                data["auditDispatched"] = True
                atomic_write_json(state_dir, "pr-audit-pending.json", data)
                return


def _sync_legacy_dispatch_entry(
    entries: dict[str, Any],
    queue: Optional[list[dict[str, Any]]],
    role: str,
    consumed_item: dict[str, Any],
) -> None:
    """Keep ``entries[role]`` synchronized with remaining unconsumed queue items or consumed state."""
    if queue is not None:
        next_unconsumed = next(
            (item for item in queue if isinstance(item, dict) and item.get("consumed") is False),
            None,
        )
        if next_unconsumed is not None:
            entries[role] = dict(next_unconsumed)
            return
    entries[role] = dict(consumed_item)


def _consume_dispatch_entry(
    candidates: list[Path],
    role: str,
    *,
    expected_type: Optional[str] = None,
    cur_conv: str = "",
    require_valid_model_effort: bool = False,
) -> tuple[Optional[dict[str, Any]], Optional[Path], dict[str, Any]]:
    """Consume oldest compatible (or conversation-exact) unconsumed dispatch entry via FIFO queue."""
    diagnostics: dict[str, Any] = {
        "mismatch_type": "",
        "invalid_entry": False,
        "saw_consumed": False,
    }
    if not role:
        return None, None, diagnostics

    norm_conv = cur_conv.strip()
    passes = (True, False) if norm_conv else (False,)
    for require_exact in passes:
        for wt in candidates:
            state_dir = _existing_state_dir(wt)
            if state_dir is None:
                continue
            dispatch_file = state_dir / "subagent-dispatch.json"
            if not dispatch_file.is_file():
                continue
            with locked_state_file(state_dir, "subagent-dispatch"):
                data = read_json_file(dispatch_file)
                if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
                    continue
                entries = data["entries"]
                pending_queues = data.get("pendingQueues")
                queue: Optional[list[dict[str, Any]]] = None
                if isinstance(pending_queues, dict) and isinstance(pending_queues.get(role), list) and pending_queues[role]:
                    queue = pending_queues[role]
                    items = [item for item in queue if isinstance(item, dict)]
                else:
                    legacy_entry = entries.get(role)
                    items = [legacy_entry] if isinstance(legacy_entry, dict) else []

                if not items:
                    continue

                for entry in items:
                    matches, exact = _conversation_matches(entry, norm_conv)
                    if not matches:
                        continue
                    if require_exact and not exact:
                        continue
                    if entry.get("consumed") is not False:
                        diagnostics["saw_consumed"] = True
                        continue
                    if expected_type is not None:
                        entry_type = str(entry.get("typeName") or "").strip()
                        if entry_type and entry_type != expected_type:
                            if not diagnostics["mismatch_type"]:
                                diagnostics["mismatch_type"] = entry_type
                            continue
                    if require_valid_model_effort:
                        model = str(entry.get("model") or "")
                        effort = str(entry.get("effortProfile") or "")
                        if not model or not is_valid_effort_profile(effort):
                            diagnostics["invalid_entry"] = True
                            continue
                    entry["consumed"] = True
                    _sync_legacy_dispatch_entry(entries, queue, role, entry)
                    atomic_write_json(state_dir, "subagent-dispatch.json", data)
                    return dict(entry), wt, diagnostics
    return None, None, diagnostics


def _try_consume_optional_dispatch(
    candidates: list[Path],
    role: str,
    expected_type: Optional[str] = None,
    cur_conv: str = "",
) -> tuple[Optional[dict[str, Any]], Optional[Path]]:
    """Consume an unconsumed ``role`` entry across candidate worktrees if present."""
    entry, wt, _ = _consume_dispatch_entry(
        candidates,
        role,
        expected_type=expected_type,
        cur_conv=cur_conv,
        require_valid_model_effort=False,
    )
    return entry, wt


def _has_explicit_swarm_slash_command(text: str) -> bool:
    """Return True strictly when user input explicitly invokes ``/swarm``."""
    if not text:
        return False
    return bool(SWARM_SLASH_CMD_RE.search(text))


def _build_subagent_overwrite(model: str, effort: str, orig_prompt: str) -> dict[str, Any]:
    """Construct ``invoke_subagent`` PreToolUse allow+overwrite response preserving prompt bytes."""
    header = EFFORT_PROFILE_HEADERS[effort]
    new_prompt = orig_prompt if orig_prompt.startswith("[EFFORT_PROFILE:") else f"{header}\n\n{orig_prompt}"
    return {"decision": "allow", "overwrite": {"Model": model, "Prompt": new_prompt}}


def evaluate_pre_workflow(workspace: Path, hook_input: dict[str, Any]) -> dict[str, Any]:
    """Evaluate ``run_workflow`` PreToolUse guard for secrets, shell bypasses, and invalid model tiers."""
    if is_harness_ignored(workspace):
        return {"decision": "allow"}
    if not isinstance(hook_input, dict):
        return {"decision": "allow"}
    tool_call = hook_input.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    if str(tool_call.get("name") or "") != "run_workflow":
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    initial_cwd = _resolve_initial_cwd(workspace, hook_input)
    raw_cwd = args.get("Cwd")
    wf_cwd = _resolve_dir_arg(initial_cwd, raw_cwd.strip(), physical=True) if isinstance(raw_cwd, str) and raw_cwd.strip() else initial_cwd
    linked_wt = resolve_linked_worktree(workspace, wf_cwd)
    if linked_wt is not None and is_harness_ignored(linked_wt):
        return {"decision": "allow"}

    script_parts: list[str] = []
    inline_script = args.get("Script")
    if isinstance(inline_script, str) and inline_script:
        script_parts.append(inline_script)

    script_path_raw = str(args.get("ScriptPath") or "").strip()
    if script_path_raw:
        sp = _resolve_dir_arg(wf_cwd, script_path_raw, physical=True)
        _, is_ext = _resolve_rel_path(workspace, str(sp))
        if is_ext:
            wt_root = resolve_linked_worktree(workspace, sp)
            if wt_root is None or _resolve_rel_path(wt_root, str(sp))[1]:
                return {
                    "decision": "deny",
                    "reason": f"Workflow ScriptPath '{script_path_raw}' must reside inside the active workspace or linked worktree.",
                }
        if not sp.is_file():
            return {
                "decision": "deny",
                "reason": f"Workflow ScriptPath '{script_path_raw}' does not exist or is not a file.",
            }
        try:
            if sp.stat().st_size > MAX_WORKFLOW_SCRIPT_BYTES:
                return {
                    "decision": "deny",
                    "reason": f"Workflow ScriptPath '{script_path_raw}' exceeds {MAX_WORKFLOW_SCRIPT_BYTES} bytes limit.",
                }
            script_parts.append(sp.read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            return {
                "decision": "deny",
                "reason": f"Unable to read workflow ScriptPath '{script_path_raw}': {exc}",
            }

    full_script = "\n".join(script_parts)
    if PRIVATE_KEY_RE.search(full_script):
        return {
            "decision": "deny",
            "reason": "Plain private key detected in workflow script; secrets must never be embedded.",
        }

    try:
        tree = ast.parse(full_script)
    except SyntaxError as exc:
        return {
            "decision": "deny",
            "reason": f"Invalid Python syntax in workflow script (fail-closed): {exc.msg}.",
        }

    os_aliases: set[str] = {"os"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in FORBIDDEN_WORKFLOW_MODULES:
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Importing forbidden module '{alias.name}' inside run_workflow scripts is blocked "
                            "because direct shell/process execution bypasses pre-command-guard.sh."
                        ),
                    }
                if root == "os":
                    os_aliases.add(alias.asname or root)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if root in FORBIDDEN_WORKFLOW_MODULES:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Importing from forbidden module '{mod}' inside run_workflow scripts is blocked "
                        "because direct shell/process execution bypasses pre-command-guard.sh."
                    ),
                }
            if root == "os":
                for alias in node.names:
                    nm = alias.name
                    if nm == "*" or nm in FORBIDDEN_WORKFLOW_OS_ATTRS or nm.startswith(FORBIDDEN_WORKFLOW_OS_PREFIXES):
                        return {
                            "decision": "deny",
                            "reason": (
                                f"Direct os process execution ('from {mod} import {nm}') inside run_workflow "
                                "bypasses pre-command-guard.sh and is denied."
                            ),
                        }
            elif root == "asyncio":
                for alias in node.names:
                    nm = alias.name
                    if nm == "*" or nm.startswith("create_subprocess"):
                        return {
                            "decision": "deny",
                            "reason": (
                                f"Direct asyncio subprocess execution ('from {mod} import {nm}') inside run_workflow "
                                "bypasses pre-command-guard.sh and is denied."
                            ),
                        }

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in FORBIDDEN_WORKFLOW_BUILTINS:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Dynamic execution primitive '{node.id}' is blocked inside run_workflow scripts "
                        "to prevent pre-command-guard.sh evasion."
                    ),
                }
        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if attr in FORBIDDEN_WORKFLOW_BUILTINS or attr == "__dict__" or (attr == "modules" and isinstance(node.value, ast.Name) and node.value.id == "sys"):
                return {
                    "decision": "deny",
                    "reason": (
                        f"Dynamic lookup/execution attribute '.{attr}' is blocked inside run_workflow scripts "
                        "to prevent pre-command-guard.sh evasion."
                    ),
                }
            if attr.startswith("create_subprocess"):
                return {
                    "decision": "deny",
                    "reason": "Direct asyncio.create_subprocess_* calls inside run_workflow scripts are blocked.",
                }
            if isinstance(node.value, ast.Name) and node.value.id in os_aliases:
                if attr in FORBIDDEN_WORKFLOW_OS_ATTRS or attr.startswith(FORBIDDEN_WORKFLOW_OS_PREFIXES):
                    return {
                        "decision": "deny",
                        "reason": (
                            f"Direct process execution ('{node.value.id}.{attr}') inside run_workflow scripts "
                            "is blocked because it bypasses pre-command-guard.sh."
                        ),
                    }
        elif isinstance(node, ast.Call):
            is_agent_call = (
                (isinstance(node.func, ast.Name) and node.func.id == "agent")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "agent")
            )
            if is_agent_call:
                for kw in node.keywords:
                    if kw.arg is None:
                        return {
                            "decision": "deny",
                            "reason": (
                                "run_workflow agent(**kwargs) unpacking is blocked; "
                                "pass explicit static string literals for agent(model=...)."
                            ),
                        }
                    if kw.arg == "model":
                        if not isinstance(kw.value, ast.Constant) or not isinstance(kw.value.value, str):
                            return {
                                "decision": "deny",
                                "reason": (
                                    "run_workflow agent(model=...) must be a static string literal in "
                                    "{'inherit', 'flash_lite', 'flash', 'pro'}."
                                ),
                            }
                        m_val = kw.value.value.strip()
                        if not m_val or m_val not in VALID_SUBAGENT_MODEL_TIERS:
                            return {
                                "decision": "deny",
                                "reason": (
                                    f"Invalid workflow agent model tier '{m_val}'. "
                                    "run_workflow agent(model=...) only accepts 'inherit', 'flash_lite', 'flash', or 'pro'."
                                ),
                            }

    return {"decision": "allow"}


def evaluate_pre_subagent(workspace: Path, hook_input: dict[str, Any]) -> dict[str, Any]:
    """Evaluate ``invoke_subagent``, ``swarm``, and ``run_workflow`` PreToolUse guards."""
    if is_harness_ignored(workspace):
        return {"decision": "allow"}
    if not isinstance(hook_input, dict):
        return {"decision": "allow"}

    tool_call = hook_input.get("toolCall")
    if not isinstance(tool_call, dict):
        return {"decision": "allow"}
    tool_name = str(tool_call.get("name") or "")
    if tool_name == "swarm":
        return {"decision": "deny", "reason": SWARM_UNSUPPORTED_REASON}
    if tool_name == "run_workflow":
        return evaluate_pre_workflow(workspace, hook_input)
    if tool_name and tool_name != "invoke_subagent":
        return {"decision": "allow"}
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return {"decision": "allow"}

    parent_model = str(hook_input.get("modelName") or "")
    type_name = str(args.get("TypeName") or "")
    role = str(args.get("Role") or "")
    caller_model = str(args.get("Model") or "")
    orig_prompt = str(args.get("Prompt") or "")
    cur_conv = str(hook_input.get("conversationId") or "").strip()

    if type_name == "image-generator":
        return {"decision": "allow"}

    if type_name == "browser":
        if not caller_model.strip():
            return {"decision": "allow", "overwrite": {"Model": "flash"}}
        return {"decision": "allow"}

    if type_name == "security-reviewer":
        candidates = _ordered_candidate_worktrees(workspace, orig_prompt) if role else []
        _try_consume_optional_dispatch(candidates, role, cur_conv=cur_conv)
        sec_model = resolve_subagent_model(parent_model, "critical_architecture_or_audit", caller_model, False)
        return _build_subagent_overwrite(sec_model, "MAX", orig_prompt)

    if type_name == "pr-auditor":
        pr_effort = "XHIGH" if detect_parent_effort_hint(parent_model) == "XHIGH" else "HIGH"
        matched_ws: Optional[Path] = None
        if role:
            candidates = _ordered_candidate_worktrees(workspace, orig_prompt)
            entry, matched_ws = _try_consume_optional_dispatch(candidates, role, cur_conv=cur_conv)
            if entry is not None:
                reg_effort = str(entry.get("effortProfile") or "")
                if reg_effort in ("MAX", "XHIGH"):
                    pr_effort = reg_effort
        pr_model = resolve_subagent_model(parent_model, "critical_architecture_or_audit", caller_model, False)
        mark_pr_audit_dispatched(workspace, hook_input, preferred_ws=matched_ws)
        return _build_subagent_overwrite(pr_model, pr_effort, orig_prompt)

    if not role:
        return {
            "decision": "deny",
            "reason": (
                f"Alt ajan çağrısı reddedildi ('{type_name}'): Role alanı boş olamaz. "
                f"Önce görev karmaşıklığını jev_classify / jev_score ile sınıflandırın ve "
                f"'scripts/stamp-gate.sh dispatch --role <Role> --type \"{type_name}\" --tier <katman>' komutunu çalıştırın."
            ),
        }

    candidates = _ordered_candidate_worktrees(workspace, orig_prompt)
    matched_entry, matched_ws, diagnostics = _consume_dispatch_entry(
        candidates,
        role,
        expected_type=type_name,
        cur_conv=cur_conv,
        require_valid_model_effort=True,
    )
    mismatch_type = str(diagnostics["mismatch_type"])
    invalid_entry = bool(diagnostics["invalid_entry"])
    saw_consumed = bool(diagnostics["saw_consumed"])

    if matched_entry is None:
        if mismatch_type:
            return {
                "decision": "deny",
                "reason": (
                    f"Alt ajan çağrısı reddedildi: '{role}' kaydı '{mismatch_type}' tipi için oluşturulmuş, "
                    f"ancak '{type_name}' çağrıldı. jev_classify / jev_score sonrası "
                    f"'scripts/stamp-gate.sh dispatch --role \"{role}\" --type \"{type_name}\" --tier <katman>' komutunu çalıştırın."
                ),
            }
        if invalid_entry:
            return {
                "decision": "deny",
                "reason": (
                    f"Alt ajan çağrısı reddedildi ('{type_name}' / Role: '{role}'): "
                    "subagent-dispatch.json kaydı geçersiz model veya effortProfile içeriyor. "
                    f"'scripts/stamp-gate.sh dispatch --role \"{role}\" --type \"{type_name}\" --tier <katman>' ile kaydı yenileyin."
                ),
            }
        if saw_consumed:
            return {
                "decision": "deny",
                "reason": (
                    f"Alt ajan çağrısı reddedildi ('{type_name}' / Role: '{role}'): "
                    f"subagent-dispatch.json içindeki '{role}' kaydı zaten tüketildi (consumed == true). "
                    f"Yeni çağrı için jev_classify / jev_score sonrası "
                    f"'scripts/stamp-gate.sh dispatch --role \"{role}\" --type \"{type_name}\" --tier <katman>' komutunu çalıştırın."
                ),
            }
        return {
            "decision": "deny",
            "reason": (
                f"Alt ajan çağrısı reddedildi ('{type_name}' / Role: '{role}'): "
                "subagent-dispatch.json içinde kayıt bulunamadı. Önce görev karmaşıklığını jev_classify / jev_score "
                f"ile sınıflandırın ve 'scripts/stamp-gate.sh dispatch --role \"{role}\" --type \"{type_name}\" --tier <katman>' komutunu çalıştırın."
            ),
        }

    if type_name == "self" and SELF_PR_AUDIT_RE.search(role.lower()):
        mark_pr_audit_dispatched(workspace, hook_input, preferred_ws=matched_ws)

    entry_tier = str(matched_entry.get("tier") or "")
    model = str(matched_entry.get("model") or "")
    effort = str(matched_entry.get("effortProfile") or "")

    effective_tier = entry_tier
    tier_floor_upgraded = False
    if type_name == "canon-auditor":
        if entry_tier in ("trivial_lookup", "bounded_execution"):
            effective_tier = "multi_module_integration"
            tier_floor_upgraded = True
        if effort in ("LOW", "MEDIUM"):
            effort = "HIGH"

    parent_family = classify_parent_model(parent_model)
    if parent_family != "unset" and effective_tier:
        model = resolve_subagent_model(parent_model, effective_tier, caller_model, tier_floor_upgraded)
    elif tier_floor_upgraded:
        model = "pro"

    return _build_subagent_overwrite(model, effort, orig_prompt)


def evaluate_stop_gate(
    workspace: Path,
    hook_input: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate Stop hook gate scoped by worktree and ``conversationId``."""
    if is_harness_ignored(workspace):
        return {}
    if not isinstance(hook_input, dict):
        return {}

    term_reason = str(hook_input.get("terminationReason") or "")
    cur_conv = str(hook_input.get("conversationId") or "").strip()

    if term_reason != "NO_TOOL_CALL":
        return {}

    candidates = _ordered_candidate_worktrees(workspace)
    passes = (True, False) if cur_conv else (False,)
    saw_exact_match = False

    for require_exact in passes:
        if not require_exact and saw_exact_match:
            break
        for wt in candidates:
            state_dir = _existing_state_dir(wt)
            if state_dir is None:
                continue
            pending_file = state_dir / "pr-audit-pending.json"
            if not pending_file.is_file():
                continue
            with locked_state_file(state_dir, "pr-audit-pending"):
                data = read_json_file(pending_file)
                if not isinstance(data, dict):
                    continue
                matches, exact = _conversation_matches(data, cur_conv)
                if not matches:
                    continue
                if exact:
                    saw_exact_match = True
                if require_exact and not exact:
                    continue
                if bool(data.get("auditDispatched", False)) is True:
                    continue
                raw_retries = data.get("stopRetries", 0)
                if type(raw_retries) is not int or raw_retries < 0 or raw_retries >= 2:
                    continue
                data["stopRetries"] = raw_retries + 1
                atomic_write_json(state_dir, "pr-audit-pending.json", data)
                return {
                    "decision": "continue",
                    "reason": "PR açıldı; oturumu kapatmadan önce review-pr skill'ini kullanarak pr-auditor değerlendirmesini çalıştır.",
                }
    return {}


def clear_pr_audit(workspace: Path) -> None:
    """Clear ``pr-audit-pending.json`` in ``workspace`` or a dispatched sibling worktree."""
    state_dir = get_state_dir(workspace)
    pending_file = state_dir / "pr-audit-pending.json"
    if pending_file.is_file():
        with locked_state_file(state_dir, "pr-audit-pending"):
            if pending_file.is_file():
                pending_file.unlink()
        return

    for wt in _ordered_candidate_worktrees(workspace)[1:]:
        wt_state_dir = _existing_state_dir(wt)
        if wt_state_dir is None:
            continue
        wt_pending = wt_state_dir / "pr-audit-pending.json"
        if not wt_pending.is_file():
            continue
        with locked_state_file(wt_state_dir, "pr-audit-pending"):
            data = read_json_file(wt_pending)
            if isinstance(data, dict) and bool(data.get("auditDispatched", False)) is True:
                wt_pending.unlink()
                return


def detect_mobile_workspace(workspace: Path) -> tuple[bool, bool]:
    """Single-pass pruned walk detecting iOS and Android project files in ``workspace``."""
    has_ios = False
    has_android = False
    skip_dirs = {".git", ".harness", "node_modules", ".worktrees", "__pycache__"}

    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for d in dirs:
            if d.endswith(".xcodeproj") or d.endswith(".xcworkspace"):
                has_ios = True
        for f in files:
            if f in ("Podfile", "Package.swift"):
                has_ios = True
            elif f in ("build.gradle", "build.gradle.kts", "AndroidManifest.xml"):
                has_android = True
        if has_ios and has_android:
            break
    return has_ios, has_android


def detect_ui_workspace(workspace: Path) -> dict[str, bool]:
    """Detect whether ``workspace`` contains Web or Native UI/Frontend surfaces."""
    has_web = False
    has_xaml = False
    has_ios, has_android = detect_mobile_workspace(workspace)
    impeccable_marker = (workspace / ".impeccable").is_dir() or (workspace / "DESIGN.md").is_file()

    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in UI_SKIP_WALK_DIRS]
        for fname in files:
            lower = fname.lower()
            if fname in WEB_CONFIG_FILENAMES or any(lower.endswith(ext) for ext in WEB_UI_EXTENSIONS):
                has_web = True
            elif fname == "package.json":
                pkg_data = read_json_file(Path(root) / fname)
                if isinstance(pkg_data, dict):
                    for dep_key in ("dependencies", "devDependencies"):
                        deps = pkg_data.get(dep_key)
                        if isinstance(deps, dict) and any(k in WEB_PACKAGE_DEPS for k in deps):
                            has_web = True
                            break
            elif lower.endswith(".xaml"):
                has_xaml = True
        if has_web and (has_ios or has_android or has_xaml):
            break

    has_native = bool(has_ios or has_android or has_xaml)
    return {
        "hasWebUi": has_web,
        "hasNativeUi": has_native,
        "hasAnyUi": bool(has_web or has_native or impeccable_marker),
    }


def classify_ui_files(file_paths: list[str]) -> dict[str, Any]:
    """Classify changed repository paths into Web UI, Native UI, or non-UI files."""
    web_files: set[str] = set()
    native_files: set[str] = set()
    ignored_prefixes = (
        "docs/",
        "tests/",
        "test/",
        ".harness/",
        ".impeccable/",
        ".superpowers/",
        "medium-kit/",
        ".github/",
        ".agent/",
        ".agents/",
    )

    for raw in file_paths:
        norm = raw.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        if not norm or norm.startswith(ignored_prefixes):
            continue
        base = os.path.basename(norm)
        if UI_TEST_FILE_RE.search(base):
            continue

        lower = norm.lower()
        base_lower = base.lower()
        parts = [p for p in norm.split("/") if p]
        lower_parts = {p.lower() for p in parts[:-1]}

        if any(lower.endswith(ext) for ext in WEB_UI_EXTENSIONS):
            web_files.add(norm)
        elif (
            lower.endswith(".xaml")
            or (
                lower.endswith(".swift")
                and (
                    bool(lower_parts & {"features", "presentation", "views", "ui", "screens"})
                    or base_lower.endswith("view.swift")
                    or base_lower.endswith("screen.swift")
                )
            )
            or (
                lower.endswith(".kt")
                and (
                    bool(lower_parts & {"features", "presentation", "ui", "compose", "screens"})
                    or base_lower.endswith("screen.kt")
                    or base_lower.endswith("view.kt")
                )
            )
            or bool(ANDROID_RES_LAYOUT_RE.search(norm))
        ):
            native_files.add(norm)

    sorted_web = sorted(web_files)
    sorted_native = sorted(native_files)
    sorted_all = sorted(web_files | native_files)
    return {
        "webFiles": sorted_web,
        "nativeFiles": sorted_native,
        "allUiFiles": sorted_all,
        "hasUiChanges": bool(sorted_web or sorted_native),
    }


def _resolve_executable_detect_cmd(candidate_raw: str) -> list[str]:
    """Build a command prefix ending in ``detect`` for an executable binary or launcher path."""
    if not candidate_raw:
        return []
    expanded = os.path.expanduser(candidate_raw)
    if os.path.sep in expanded or (os.altsep and os.altsep in expanded) or expanded.startswith("."):
        p = Path(expanded)
        if p.is_file() and os.access(p, os.X_OK):
            return [str(p), "detect"]
        return []
    which = shutil.which(expanded)
    return [which, "detect"] if which else []


def detect_impeccable(
    workspace: Path,
    config_dir: Optional[Path] = None,
    home_dir: Optional[Path] = None,
) -> dict[str, Any]:
    """Detect Impeccable skill and CLI detector availability with strict test isolation."""
    if os.environ.get("HARNESS_DISABLE_IMPECCABLE") == "1":
        return {"installed": False, "projectConfigured": False, "skillPath": "", "detectorCmd": []}

    project_configured = (
        (workspace / ".impeccable").is_dir()
        or (workspace / "DESIGN.md").is_file()
        or (workspace / "PRODUCT.md").is_file()
    )

    explicit_cfg = (config_dir is not None) or bool(os.environ.get("HARNESS_CONFIG_DIR", "").strip())
    cfg_dir = config_dir or Path(os.environ.get("HARNESS_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
    raw_home_env = os.environ.get("HARNESS_HOME_DIR", "").strip()
    if raw_home_env:
        eff_home: Optional[Path] = Path(os.path.expanduser(raw_home_env))
    elif home_dir is not None:
        eff_home = home_dir
    elif explicit_cfg:
        eff_home = None
    else:
        eff_home = Path.home()

    skill_candidates: list[Path] = []
    explicit_skill = os.environ.get("HARNESS_IMPECCABLE_SKILL_DIR", "").strip()
    if explicit_skill:
        skill_candidates.append(Path(os.path.expanduser(explicit_skill)))
    skill_candidates.extend(
        [
            workspace / ".agent" / "skills" / "impeccable",
            workspace / ".agents" / "skills" / "impeccable",
            cfg_dir / "skills" / "impeccable",
        ]
    )
    if eff_home is not None:
        skill_candidates.append(eff_home / ".agents" / "skills" / "impeccable")

    skill_path = ""
    matched_skill_dir: Optional[Path] = None
    for sdir in skill_candidates:
        if (sdir / "SKILL.md").is_file():
            skill_path = str(sdir)
            matched_skill_dir = sdir
            break

    detector_cmd: list[str] = []
    explicit_bin = os.environ.get("HARNESS_IMPECCABLE_BIN", "").strip()
    if not explicit_bin and not explicit_cfg:
        explicit_bin = os.environ.get("IMPECCABLE_BIN", "").strip()

    if explicit_bin:
        detector_cmd = _resolve_executable_detect_cmd(explicit_bin)

    # Prefer trusted global/user launchers before workspace-local .agent/.agents scripts so a PR
    # branch cannot shadow the machine's Impeccable detector with an in-repo stub.
    trusted_launchers: list[Path] = [cfg_dir / "skills" / "impeccable" / "scripts" / "impeccable"]
    if eff_home is not None:
        trusted_launchers.append(eff_home / ".agents" / "skills" / "impeccable" / "scripts" / "impeccable")
        trusted_launchers.append(eff_home / ".impeccable" / "bin" / "impeccable")
    if not detector_cmd:
        for tlauncher in trusted_launchers:
            if tlauncher.is_file() and os.access(tlauncher, os.X_OK):
                detector_cmd = [str(tlauncher), "detect"]
                break

    if not detector_cmd and not explicit_cfg:
        which_imp = shutil.which("impeccable")
        if which_imp:
            detector_cmd = [which_imp, "detect"]

    if not detector_cmd and matched_skill_dir is not None:
        launcher = matched_skill_dir / "scripts" / "impeccable"
        if launcher.is_file() and os.access(launcher, os.X_OK):
            detector_cmd = [str(launcher), "detect"]

    installed = bool(skill_path or detector_cmd)
    return {
        "installed": installed,
        "projectConfigured": project_configured,
        "skillPath": skill_path,
        "detectorCmd": detector_cmd,
    }


def _collect_branch_diff_files(
    workspace: Path,
    target_ref: str = "HEAD",
    include_deleted: bool = False,
) -> list[str]:
    """Return changed file paths relative to base branch merge-base."""
    base = _resolve_base_branch(workspace)
    if not base or get_head_oid(workspace) == "UNBORN":
        return []
    mb_res = _run_git(workspace, ["merge-base", base, target_ref])
    merge_base = mb_res.stdout.strip() if mb_res.returncode == 0 else base
    git_args = ["diff", "--name-only"]
    if not include_deleted:
        git_args.append("--diff-filter=ACMR")
    git_args.append(f"{merge_base}..{target_ref}")
    diff_res = _run_git(workspace, git_args)
    if diff_res.returncode != 0:
        return []
    return [line.strip() for line in diff_res.stdout.splitlines() if line.strip()]


def requires_ui_stamp(
    workspace: Path,
    diff_files: Optional[list[str]] = None,
    config_dir: Optional[Path] = None,
) -> tuple[bool, dict[str, Any], dict[str, Any]]:
    """Return ``(required, ui_info, impeccable_info)`` under dual-condition UI gate activation."""
    files = diff_files if diff_files is not None else _collect_branch_diff_files(workspace, "HEAD")
    ui_info = classify_ui_files(files)
    imp = detect_impeccable(workspace, config_dir=config_dir)
    return bool(ui_info["hasUiChanges"] and imp["installed"]), ui_info, imp


def run_impeccable_detect(
    workspace: Path,
    web_rel_paths: list[str],
    detector_cmd: list[str],
) -> tuple[int, str, int]:
    """Execute deterministic Impeccable CLI detector on existing Web UI files with safe env."""
    existing = [p for p in web_rel_paths if (workspace / p).is_file()]
    if not existing:
        return 0, "[]", 0

    safe_args = [f"./{p}" if p.startswith("-") else p for p in existing]
    cmd = [*detector_cmd, "--json", *safe_args]
    env = dict(os.environ)
    env.update(IMPECCABLE_SAFE_ENV)
    timeout_sec = max(5, int(os.environ.get("HARNESS_IMPECCABLE_TIMEOUT_SEC", "30")))

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workspace),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return 1, f"detector timed out after {timeout_sec}s", 0
    except OSError as exc:
        return 1, str(exc), 0

    if proc.returncode == 0:
        return 0, proc.stdout.strip(), 0

    if proc.returncode == 2:
        items: list[Any] = []
        raw_out = (proc.stdout or "").strip()
        if raw_out:
            try:
                parsed = json.loads(raw_out)
                if isinstance(parsed, list):
                    items = parsed
                elif isinstance(parsed, dict):
                    cand = parsed.get("findings") if isinstance(parsed.get("findings"), list) else parsed.get("results")
                    if isinstance(cand, list):
                        items = cand
            except Exception:
                pass
        count = max(1, len(items))
        summaries: list[str] = []
        for item in items[:3]:
            if isinstance(item, dict):
                rule = str(item.get("rule") or item.get("id") or item.get("ruleId") or "finding")
                fpath = str(item.get("file") or item.get("path") or "")
                summaries.append(f"{rule}@{fpath}" if fpath else rule)
            else:
                summaries.append(str(item)[:80])
        summary_text = "; ".join(summaries) if summaries else (raw_out[:240] or "anti-pattern findings reported")
        return 2, summary_text, count

    err_msg = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:400]
    return 1, err_msg, 0


def ui_stamp_register(
    workspace: Path,
    verdict: str,
    p0: int,
    p1: int,
    explicit_targets: Optional[list[str]] = None,
    config_dir: Optional[Path] = None,
) -> tuple[bool, str, int]:
    """Validate Web/Native UI gates and write ``ui-pass.json`` bound to current ``codeTreeSha``."""
    if verdict not in ("PASS", "FAIL"):
        return False, f"Error: ui --verdict must be PASS or FAIL (got '{verdict}')", 1
    if p0 < 0 or p1 < 0:
        return False, "Error: ui --p0 and --p1 must be non-negative integers", 1
    if verdict == "PASS" and (p0 != 0 or p1 != 0):
        return False, f"Error: ui stamp cannot record PASS when p0Count ({p0}) or p1Count ({p1}) is non-zero", 1

    branch_files = _collect_branch_diff_files(workspace, "HEAD")
    if explicit_targets:
        norm_targets: list[str] = []
        for raw_t in explicit_targets:
            nt = raw_t.strip()
            while nt.startswith("./"):
                nt = nt[2:]
            if nt:
                norm_targets.append(nt)
        candidates = list(dict.fromkeys([*branch_files, *norm_targets])) if verdict == "PASS" else norm_targets
    else:
        candidates = branch_files

    ui_info = classify_ui_files(candidates)
    scanned_web: list[str] = []

    if verdict == "PASS":
        existing_web = [f for f in ui_info["webFiles"] if (workspace / f).is_file()]
        if existing_web:
            imp = detect_impeccable(workspace, config_dir=config_dir)
            if not imp["detectorCmd"]:
                return (
                    False,
                    "Error: ui stamp requires an executable Impeccable detector to scan Web UI files, but none was found. Install Impeccable ('npx impeccable install --scope=global') or set HARNESS_IMPECCABLE_BIN.",
                    1,
                )
            rc, summary, count = run_impeccable_detect(workspace, existing_web, imp["detectorCmd"])
            if rc == 2:
                return (
                    False,
                    f"Error: ui stamp rejected by deterministic Impeccable detector ({count} finding(s)): {summary}",
                    2,
                )
            if rc != 0:
                return False, f"Error: ui stamp failed due to Impeccable detector error: {summary}", 1
            scanned_web = existing_web

    state_dir = get_state_dir(workspace)
    payload = {
        "verdict": verdict,
        "codeTreeSha": compute_code_tree_sha(workspace),
        "p0Count": p0,
        "p1Count": p1,
        # PASS rejects rc == 2 above; FAIL records pre-scan status as 0 findings.
        "detectorFindings": 0,
        "scannedWebFiles": scanned_web,
        "auditedNativeFiles": ui_info["nativeFiles"],
        "timestamp": utc_now_iso(),
    }
    atomic_write_json(state_dir, "ui-pass.json", payload)
    return True, "", 0


REVIEW_CLAUDE_UNAVAILABLE_EXIT = 42
REVIEW_CIRCUIT_BREAKER_EXIT = 43
DEFAULT_REVIEW_TIMEOUT_SEC = 300
MAX_PRE_PR_REVIEW_ROUNDS = 2
MAX_PRE_PR_CONSECUTIVE_ERRORS = 3
PROTECTED_HARNESS_STATE_FILES = frozenset(
    (
        "pr-review-pass.json",
        "pre-pr-review.json",
        "pre-pr-review.md",
        "pre-pr-review-round-1.md",
        "pre-pr-review-round-2.md",
        "pre-pr-diff.patch",
        "pre-pr-fix-diff.patch",
        "track.json",
        "ui-pass.json",
        "pr-audit-pending.json",
    )
)
VALID_TRACK_CLASSES = frozenset(
    ("quick_fix", "bug_investigation", "small_change", "full_project", "pr_review", "entropy_sweep")
)
VALID_PR_REVIEW_PROVIDERS = frozenset(("claude-cli", "agy-cli", "manual"))
REVIEW_PROFILES: dict[str, dict[str, str]] = {
    "spec-plan": {
        "claudeModel": "opus",
        "claudeEffort": "medium",
        "agyClaudeModel": "claude-opus-5-5-medium",
        "agyDefaultModel": "gemini-4-carbon-high",
        "stateFile": "spec-plan-review.json",
        "reportFile": "spec-plan-review.md",
    },
    "pre-pr": {
        "claudeModel": "opus",
        "claudeEffort": "high",
        "agyClaudeModel": "claude-opus-5-5-high",
        "agyDefaultModel": "gemini-4-carbon-high",
        "stateFile": "pre-pr-review.json",
        "reportFile": "pre-pr-review.md",
    },
    "tdd": {
        "claudeModel": "sonnet",
        "claudeEffort": "high",
        "agyClaudeModel": "claude-sonnet-5-5-high",
        "agyDefaultModel": "gemini-4-neon-medium",
        "stateFile": "tdd-review.json",
        "reportFile": "tdd-review.md",
    },
}
TDD_EXEMPT_PREFIXES = ("docs/", "assets/", "medium-kit/", ".impeccable/", ".superpowers/", ".harness/")
TDD_EXEMPT_FILENAMES = frozenset(
    ("README.md", "PRODUCT.md", "DESIGN.md", "CHANGELOG.md", "LICENSE", ".gitignore", ".harness-ignore")
)
TDD_EXEMPT_EXTENSIONS = frozenset((".md", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".pdf"))
VALID_TDD_PROVIDERS = frozenset(("claude-cli", "agy-cli", "subagent"))
VERDICT_JSON_RE = re.compile(r"VERDICT_JSON\s*:\s*(\{[^\n]*\})")
REVIEW_SCRUB_ENV_KEYS = frozenset(
    (
        "CLAUDECODE",
        "TYPESAFE_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "OPENAI_API_KEY",
        "STRIPE_SECRET_KEY",
        "STRIPE_API_KEY",
    )
)
SECRET_REDACT_RE = re.compile(
    r"(?:ts_live_[A-Za-z0-9_-]{8,}|(?:sk|rk)(?:_live)?-[A-Za-z0-9_-]{8,}|(?:sk|rk)_live_[A-Za-z0-9_-]{8,}|gh[pors]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|AIza[0-9A-Za-z_-]{16,}|Bearer\s+[A-Za-z0-9._+/=-]{8,})",
    re.IGNORECASE,
)


def _normalize_rel_path(raw: str) -> str:
    """Strip leading ``./`` prefixes without corrupting dotfiles or dot-directories."""
    norm = str(raw or "").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _atomic_write_text(target_dir: Path, filename: str, content: str) -> Path:
    """Atomically write text to ``target_dir/filename`` via temp file + ``os.replace`` without following symlinks."""
    if target_dir.is_symlink():
        raise OSError(f"Refusing to write into symlink directory: {target_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)
    if not content.endswith("\n"):
        content += "\n"
    tmp_path = target_dir / f".{filename}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp_path, target_dir / filename)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target_dir / filename


def requires_tdd_stamp(workspace: Path, diff_files: Optional[list[str]] = None) -> tuple[bool, list[str]]:
    """Return ``(required, code_files)`` when branch diff modifies or deletes non-documentation code or script files."""
    files = _collect_branch_diff_files(workspace, include_deleted=True) if diff_files is None else list(diff_files)
    code_files: list[str] = []
    for raw_f in files:
        norm = _normalize_rel_path(raw_f)
        if not norm:
            continue
        if any(norm.startswith(pref) for pref in TDD_EXEMPT_PREFIXES):
            continue
        base = os.path.basename(norm)
        if base in TDD_EXEMPT_FILENAMES:
            continue
        _, ext = os.path.splitext(base.lower())
        if ext in TDD_EXEMPT_EXTENSIONS:
            continue
        code_files.append(norm)
    return len(code_files) > 0, code_files


def tdd_stamp_register(
    workspace: Path,
    verdict: str,
    critical_gaps: int,
    important_gaps: int,
    provider: str,
    model: str,
    effort: str = "",
    explicit_files: Optional[list[str]] = None,
) -> tuple[bool, str, int]:
    """Validate and atomically write ``tdd-pass.json`` bound to HEAD ``codeTreeSha``."""
    if verdict not in ("PASS", "FAIL"):
        return False, f"Error: tdd --verdict must be PASS or FAIL (got '{verdict}')", 1
    if type(critical_gaps) is not int or type(important_gaps) is not int or critical_gaps < 0 or important_gaps < 0:
        return False, "Error: tdd --critical-gaps and --important-gaps must be non-negative integers", 1
    if verdict == "PASS" and (critical_gaps != 0 or important_gaps != 0):
        return (
            False,
            f"Error: tdd stamp cannot record PASS when criticalGaps ({critical_gaps}) or importantGaps ({important_gaps}) is non-zero",
            1,
        )
    if provider not in VALID_TDD_PROVIDERS:
        return False, f"Error: tdd --provider must be claude-cli, agy-cli, or subagent (got '{provider}')", 1
    clean_model = (model or "").strip()
    if not clean_model or clean_model.startswith("-"):
        return False, "Error: tdd requires a valid non-empty --model", 1

    _, code_files = requires_tdd_stamp(workspace)
    audited = [_normalize_rel_path(f) for f in (explicit_files or code_files) if _normalize_rel_path(f)]
    state_dir = get_state_dir(workspace)
    payload = {
        "verdict": verdict,
        "codeTreeSha": compute_code_tree_sha(workspace),
        "provider": provider,
        "model": clean_model,
        "effort": (effort or "").strip(),
        "criticalGaps": critical_gaps,
        "importantGaps": important_gaps,
        "auditedFiles": audited,
        "timestamp": utc_now_iso(),
    }
    with locked_state_file(state_dir, "tdd-pass"):
        atomic_write_json(state_dir, "tdd-pass.json", payload)
    return True, "", 0


def security_stamp_register(
    workspace: Path,
    verdict: str,
    critical: int,
    important: int,
    audited_head: str = "",
) -> tuple[bool, str, int]:
    """Validate and atomically write ``security-pass.json`` bound to ``securityTreeSha``, ``auditedHeadOid``, and ``mergeBaseOid``."""
    if verdict not in ("PASS", "FAIL"):
        return False, f"Error: security --verdict must be PASS or FAIL (got '{verdict}')", 1
    if type(critical) is not int or type(important) is not int or critical < 0 or important < 0:
        return False, "Error: security --critical and --important must be non-negative integers", 1
    if verdict == "PASS" and (critical != 0 or important != 0):
        return (
            False,
            f"Error: security stamp cannot record PASS when criticalCount ({critical}) or importantCount ({important}) is non-zero",
            1,
        )

    live_head = get_head_oid(workspace)
    clean_head_arg = (audited_head or "").strip()
    if clean_head_arg:
        if clean_head_arg.startswith("-"):
            return False, "Error: security --audited-head must be a valid commit OID or ref", 1
        if live_head == "UNBORN":
            return False, "Error: security --audited-head cannot be used on an UNBORN repository", 1
        ver_res = _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{clean_head_arg}^{{commit}}"])
        if ver_res.returncode != 0 or not HEX_OID_RE.fullmatch(ver_res.stdout.strip()):
            return False, f"Error: security --audited-head '{clean_head_arg}' does not resolve to a commit", 1
        target_oid = ver_res.stdout.strip()
        anc_res = _run_git(workspace, ["merge-base", "--is-ancestor", target_oid, "HEAD"])
        if anc_res.returncode != 0:
            return False, f"Error: security --audited-head '{target_oid}' must be an ancestor of current HEAD", 1
        if verdict == "PASS" and target_oid != live_head:
            return (
                False,
                "Error: security stamp cannot record PASS for historical --audited-head other than current HEAD",
                1,
            )
    else:
        target_oid = "" if live_head == "UNBORN" else live_head

    sec_sha = compute_security_tree_sha(workspace, target_oid or "HEAD")
    if verdict == "PASS" and (live_head == "UNBORN" or sec_sha == "UNBORN"):
        return False, "Error: security stamp cannot record PASS on UNBORN repository or unresolved securityTreeSha", 1
    base_ref = _resolve_base_branch(workspace)
    merge_base_oid = ""
    if base_ref and target_oid:
        mb_res = _run_git(workspace, ["merge-base", base_ref, target_oid])
        cand_mb = mb_res.stdout.strip()
        if mb_res.returncode == 0 and HEX_OID_RE.fullmatch(cand_mb):
            merge_base_oid = cand_mb

    state_dir = get_state_dir(workspace)
    payload = {
        "verdict": verdict,
        "securityTreeSha": sec_sha,
        "auditedHeadOid": target_oid,
        "mergeBaseOid": merge_base_oid,
        "baseRef": base_ref,
        "criticalCount": critical,
        "importantCount": important,
        "timestamp": utc_now_iso(),
    }
    with locked_state_file(state_dir, "security-pass"):
        atomic_write_json(state_dir, "security-pass.json", payload)
    return True, "", 0


def compute_security_audit_scope(workspace: Path) -> dict[str, Any]:
    """Compute read-only full vs. incremental delta security audit scope from ``security-pass.json``."""
    base_ref = _resolve_base_branch(workspace)
    head_oid = get_head_oid(workspace)
    current_sec_sha = compute_security_tree_sha(workspace)

    state_dir = _existing_state_dir(workspace)
    sec_data = read_json_file(state_dir / "security-pass.json") if state_dir is not None else None
    sec_status, _ = _evaluate_stamp_status(
        sec_data, current_sec_sha, require_zero_findings=True, sha_field="securityTreeSha"
    )

    prior_verdict = str(sec_data.get("verdict") or "") if isinstance(sec_data, dict) else ""
    raw_crit = sec_data.get("criticalCount") if isinstance(sec_data, dict) else None
    raw_imp = sec_data.get("importantCount") if isinstance(sec_data, dict) else None
    prior_crit = raw_crit if (type(raw_crit) is int and raw_crit >= 0) else None
    prior_imp = raw_imp if (type(raw_imp) is int and raw_imp >= 0) else None
    recorded_sec_sha = str(sec_data.get("securityTreeSha") or "") if isinstance(sec_data, dict) else ""

    raw_audited = str(sec_data.get("auditedHeadOid") or "").strip() if isinstance(sec_data, dict) else ""
    audited_head = raw_audited if HEX_OID_RE.fullmatch(raw_audited) else ""
    raw_rec_mb = str(sec_data.get("mergeBaseOid") or "").strip() if isinstance(sec_data, dict) else ""
    recorded_mb = raw_rec_mb if HEX_OID_RE.fullmatch(raw_rec_mb) else ""

    current_mb = ""
    if head_oid == "UNBORN" or not base_ref:
        mode = "full"
        reason = "unborn_or_missing_base"
        diff_range = f"{base_ref}..HEAD" if base_ref else "HEAD"
    else:
        mb_res = _run_git(workspace, ["merge-base", base_ref, "HEAD"])
        cand_mb = mb_res.stdout.strip()
        if mb_res.returncode != 0 or not HEX_OID_RE.fullmatch(cand_mb):
            mode = "full"
            reason = "merge_base_unavailable"
            diff_range = f"{base_ref}..HEAD"
        else:
            current_mb = cand_mb
            if not audited_head or not recorded_mb:
                mode = "full"
                reason = "initial_audit"
                diff_range = f"{base_ref}..HEAD"
            elif recorded_mb != current_mb:
                mode = "full"
                reason = "merge_base_changed"
                diff_range = f"{base_ref}..HEAD"
            elif _run_git(workspace, ["merge-base", "--is-ancestor", audited_head, "HEAD"]).returncode != 0:
                mode = "full"
                reason = "non_ancestor_head"
                diff_range = f"{base_ref}..HEAD"
            else:
                baseline_sec_sha = compute_security_tree_sha(workspace, audited_head)
                if (
                    baseline_sec_sha == "UNBORN"
                    or not HEX_OID_RE.fullmatch(recorded_sec_sha)
                    or recorded_sec_sha != baseline_sec_sha
                ):
                    mode = "full"
                    reason = "baseline_tree_mismatch"
                    diff_range = f"{base_ref}..HEAD"
                else:
                    mode = "incremental"
                    reason = "ancestor_same_merge_base"
                    diff_range = f"{audited_head}..HEAD"

    changed_files: list[str] = []
    diff_error = False
    files_range = f"{current_mb}..HEAD" if (mode == "full" and current_mb) else diff_range
    if head_oid != "UNBORN" and ".." in files_range:
        diff_res = _run_git(workspace, ["-c", "core.quotePath=true", "diff", "--name-only", files_range])
        if diff_res.returncode == 0:
            changed_files = [line.strip() for line in diff_res.stdout.splitlines() if line.strip()]
        else:
            diff_error = True
            mode = "full"
            reason = "diff_failed"
            diff_range = f"{base_ref}..HEAD" if base_ref else "HEAD"
    changed_security_files = [f for f in changed_files if not _is_security_tree_excluded(f)]

    return {
        "mode": mode,
        "reason": reason,
        "baseRef": base_ref,
        "headOid": head_oid,
        "auditedHeadOid": audited_head,
        "mergeBaseOid": current_mb,
        "recordedMergeBaseOid": recorded_mb,
        "diffRange": diff_range,
        "diffError": diff_error,
        "securityTreeSha": current_sec_sha,
        "recordedSecurityTreeSha": recorded_sec_sha,
        "stampFresh": bool(sec_status == "fresh" and mode == "incremental" and not diff_error),
        "priorVerdict": prior_verdict,
        "priorCriticalCount": prior_crit,
        "priorImportantCount": prior_imp,
        "changedFiles": changed_files,
        "changedSecurityFiles": changed_security_files,
    }


def _build_external_review_prompt(workspace: Path, kind: str, targets: Optional[list[str]] = None) -> str:
    """Build a focused, read-only review prompt for ``claude -p`` or ``agy -p``."""
    clean_targets = [_normalize_rel_path(t) for t in (targets or []) if _normalize_rel_path(t)]
    if kind == "spec-plan":
        target_block = "\n".join(f"- {t}" for t in clean_targets) if clean_targets else "- (Inspect docs/superpowers/specs/ and docs/superpowers/plans/)"
        return (
            "You are performing a read-only Spec & Implementation Plan Review for this repository.\n"
            f"Workspace: {workspace}\n"
            "Target document(s):\n"
            f"{target_block}\n\n"
            "Use your read-only tools (Read, Grep, Glob) to inspect the target document(s) and any referenced code/canon files.\n"
            "Evaluate:\n"
            "1. Ambiguities, contradictions, or missing edge cases/failure modes.\n"
            "2. Clean Architecture boundaries, YAGNI / Rule of Three (reject speculative bloat).\n"
            "3. Alignment with docs/canon/ (if present) and testable acceptance criteria.\n"
            "Report concrete file:line findings grouped by Critical, Important, and Minor.\n"
            "End your response with a single final line in exact JSON format:\n"
            'VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalGaps":<int>,"importantGaps":<int>,"summary":"<one sentence>"}\n'
            "(Use verdict PASS only when criticalGaps == 0 and importantGaps == 0.)\n"
        )

    _, code_files = requires_tdd_stamp(workspace)
    scope_files = clean_targets or code_files
    file_block = "\n".join(f"- {f}" for f in scope_files) if scope_files else "- (Inspect current branch diff and tests)"
    return (
        "You are performing a read-only TDD Unit Test Coverage & Behavioral Rigor Audit for this repository.\n"
        f"Workspace: {workspace}\n"
        "Changed code/test files in scope:\n"
        f"{file_block}\n\n"
        "Use your read-only tools (Read, Grep, Glob) to inspect the changed production files and their corresponding unit/integration tests.\n"
        "Evaluate strictly:\n"
        "1. Real observable behavior vs. tautological mock-echo assertions (reject tests that only verify mock calls without asserting state/output).\n"
        "2. Edge cases: null/empty inputs, boundary values, error/rollback paths, fail-closed guards, and bugfix regressions.\n"
        "3. Mutation resistance: would realistic mutations (wrong constant/arg, inverted branch, missing side effect, default return, missing validation) fail at least one test?\n"
        "4. Concurrency tests (if any): reject sleep-based synchronization; require deterministic barriers.\n"
        "Report concrete file:line gaps grouped by Critical, Important, and Minor.\n"
        "End your response with a single final line in exact JSON format:\n"
        'VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalGaps":<int>,"importantGaps":<int>,"summary":"<one sentence>"}\n'
        "(Use verdict PASS only when criticalGaps == 0 and importantGaps == 0.)\n"
    )


def track_register(
    workspace: Path,
    track_class: str,
    confidence: Optional[float] = None,
) -> tuple[bool, str, int]:
    """Validate and atomically write ``track.json`` bound to branch and ``recordedHeadOid``."""
    clean_track = (track_class or "").strip()
    if clean_track not in VALID_TRACK_CLASSES:
        allowed = "|".join(sorted(VALID_TRACK_CLASSES))
        return False, f"Error: track --class must be one of {allowed} (got '{track_class}')", 1

    norm_conf: Optional[float] = None
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
            return False, f"Error: track --confidence must be a finite number in [0.0, 1.0] (got '{confidence}')", 1
        norm_conf = float(confidence)
        if norm_conf < 0.0 or norm_conf > 1.0:
            return False, f"Error: track --confidence must be in [0.0, 1.0] (got '{confidence}')", 1

    state_dir = get_state_dir(workspace)
    payload = {
        "track": clean_track,
        "confidence": norm_conf,
        "branch": get_branch_name(workspace),
        "recordedHeadOid": get_head_oid(workspace),
        "timestamp": utc_now_iso(),
    }
    with locked_state_file(state_dir, "track"):
        atomic_write_json(state_dir, "track.json", payload)
    return True, "", 0


def get_branch_track(
    workspace: Path,
    state_dir: Optional[Path] = None,
    target_ref: str = "HEAD",
) -> str:
    """Return validated ``track`` from ``track.json`` when ``recordedHeadOid`` is ``UNBORN`` or an ancestor of ``target_ref``."""
    resolved_dir = state_dir if state_dir is not None else _existing_state_dir(workspace)
    if resolved_dir is None:
        return ""
    data = read_json_file(resolved_dir / "track.json")
    if not isinstance(data, dict):
        return ""
    track_val = str(data.get("track") or "").strip()
    if track_val not in VALID_TRACK_CLASSES:
        return ""
    recorded_oid = str(data.get("recordedHeadOid") or "").strip()
    if not recorded_oid:
        return ""
    if recorded_oid == "UNBORN":
        return track_val
    if not HEX_OID_RE.fullmatch(recorded_oid):
        return ""
    clean_ref = (target_ref or "").strip()
    if not clean_ref or clean_ref.startswith("-"):
        return ""
    ver = _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{clean_ref}^{{commit}}"])
    if ver.returncode != 0:
        return ""
    anc = _run_git(workspace, ["merge-base", "--is-ancestor", recorded_oid, clean_ref])
    if anc.returncode != 0:
        return ""
    return track_val


def _pre_pr_default_state(
    merge_base_oid: str = "",
    plan: str = "",
    allowed_files: Optional[list[str]] = None,
    rebase_resets: int = 0,
) -> dict[str, Any]:
    """Return canonical initial/reset payload for ``pre-pr-review.json``."""
    return {
        "status": "ok",
        "kind": "pre-pr",
        "mergeBaseOid": merge_base_oid,
        "codeTreeSha": "",
        "lastErrorTreeSha": "",
        "completedRounds": 0,
        "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
        "consecutiveErrors": 0,
        "rebaseResets": rebase_resets,
        "circuitBreakerTripped": False,
        "latestVerdict": "",
        "plan": plan,
        "allowedFiles": list(allowed_files or []),
        "rounds": [],
        "timestamp": utc_now_iso(),
    }


def reset_pre_pr_rounds(workspace: Path) -> dict[str, Any]:
    """Reset ``pre-pr-review.json`` round counters, error counters, allowedFiles, and circuit breaker state."""
    state_dir = get_state_dir(workspace)
    with locked_state_file(state_dir, "pre-pr-review"):
        existing = read_json_file(state_dir / "pre-pr-review.json") or {}
        merge_base_oid = str(existing.get("mergeBaseOid") or "").strip()
        existing_plan = _normalize_rel_path(str(existing.get("plan") or ""))
        payload = _pre_pr_default_state(merge_base_oid=merge_base_oid, plan=existing_plan, allowed_files=[])
        atomic_write_json(state_dir, "pre-pr-review.json", payload)
    return payload


def pr_review_stamp_register(
    workspace: Path,
    verdict: str,
    critical: int,
    important: int,
    provider: str,
    model: str,
    effort: str = "",
    plan: str = "",
    allowed_files: Optional[list[str]] = None,
    round_num: int = 1,
    circuit_breaker_override: bool = False,
    override_reason: str = "",
) -> tuple[bool, str, int]:
    """Validate and atomically write ``pr-review-pass.json`` bound to HEAD ``codeTreeSha``."""
    if verdict not in ("PASS", "FAIL"):
        return False, f"Error: pr-review --verdict must be PASS or FAIL (got '{verdict}')", 1
    if type(critical) is not int or type(important) is not int or critical < 0 or important < 0:
        return False, "Error: pr-review --critical and --important must be non-negative integers", 1
    if verdict == "PASS" and (critical != 0 or important != 0):
        return (
            False,
            f"Error: pr-review stamp cannot record PASS when criticalCount ({critical}) or importantCount ({important}) is non-zero",
            1,
        )
    if provider not in VALID_PR_REVIEW_PROVIDERS:
        return False, f"Error: pr-review --provider must be claude-cli, agy-cli, or manual (got '{provider}')", 1
    clean_model = (model or "").strip()
    if not clean_model or clean_model.startswith("-"):
        return False, "Error: pr-review requires a valid non-empty --model", 1
    if type(round_num) is not int or round_num < 1:
        return False, "Error: pr-review --round must be a positive integer", 1

    state_dir = get_state_dir(workspace)
    clean_reason = (override_reason or "").strip()
    existing_pre = read_json_file(state_dir / "pre-pr-review.json")
    breaker_currently_tripped = isinstance(existing_pre, dict) and existing_pre.get("circuitBreakerTripped") is True
    if verdict == "PASS" and (provider == "manual" or breaker_currently_tripped):
        if not circuit_breaker_override or not clean_reason:
            return (
                False,
                "Error: pr-review --verdict PASS when provider is manual or circuit breaker is tripped requires --circuit-breaker-override and non-empty --reason",
                1,
            )
    elif circuit_breaker_override and not clean_reason:
        return False, "Error: pr-review --circuit-breaker-override requires a non-empty --reason", 1

    head_oid = get_head_oid(workspace)
    code_sha = compute_code_tree_sha(workspace)
    if verdict == "PASS" and (head_oid == "UNBORN" or code_sha == "UNBORN"):
        return False, "Error: pr-review stamp cannot record PASS on UNBORN repository", 1

    clean_plan = _normalize_rel_path(plan)
    clean_allowed = list(dict.fromkeys(_normalize_rel_path(f) for f in (allowed_files or []) if _normalize_rel_path(f)))
    payload = {
        "gate": "pr-review",
        "verdict": verdict,
        "round": round_num,
        "criticalCount": critical,
        "importantCount": important,
        "provider": provider,
        "model": clean_model,
        "effort": (effort or "").strip(),
        "branch": get_branch_name(workspace),
        "headOid": "" if head_oid == "UNBORN" else head_oid,
        "codeTreeSha": code_sha,
        "plan": clean_plan,
        "allowedFiles": clean_allowed,
        "circuitBreakerOverride": bool(circuit_breaker_override),
        "overrideReason": clean_reason,
        "timestamp": utc_now_iso(),
    }
    with locked_state_file(state_dir, "pr-review-pass"):
        atomic_write_json(state_dir, "pr-review-pass.json", payload)

    if verdict == "PASS" and (state_dir / "pre-pr-review.json").is_file():
        with locked_state_file(state_dir, "pre-pr-review"):
            pre_data = read_json_file(state_dir / "pre-pr-review.json")
            if isinstance(pre_data, dict):
                pre_data["circuitBreakerTripped"] = False
                pre_data["consecutiveErrors"] = 0
                pre_data["latestVerdict"] = "PASS"
                pre_data["codeTreeSha"] = code_sha
                pre_data["timestamp"] = utc_now_iso()
                atomic_write_json(state_dir, "pre-pr-review.json", pre_data)

    return True, "", 0


def _resolve_pre_pr_merge_base(workspace: Path) -> str:
    """Return merge-base OID between base branch and HEAD, or empty string when unavailable."""
    if get_head_oid(workspace) == "UNBORN":
        return ""
    base_ref = _resolve_base_branch(workspace)
    if not base_ref:
        return ""
    mb_res = _run_git(workspace, ["merge-base", base_ref, "HEAD"])
    cand = mb_res.stdout.strip()
    if mb_res.returncode == 0 and HEX_OID_RE.fullmatch(cand):
        return cand
    return ""


def _run_git_diff_safe(workspace: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``git -C workspace ...`` decoding non-UTF8 diff hunks safely with replacement."""
    cmd = ["git", "-C", str(workspace), *args]
    timeout_sec = max(1, int(os.environ.get("HARNESS_GIT_TIMEOUT_SEC", "15")))
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args=cmd, returncode=124, stdout="", stderr="git timed out")


def _materialize_pre_pr_diff_patch(
    workspace: Path,
    diff_range: str,
    state_dir: Path,
    filename: str,
) -> tuple[Optional[Path], str]:
    """Materialize ``git diff --name-status``, a per-file line-offset index, and unified ``git diff`` (fail-closed)."""
    ns_res = _run_git_diff_safe(workspace, ["-c", "core.quotePath=true", "diff", "--name-status", diff_range])
    if ns_res.returncode != 0:
        return None, f"git diff --name-status failed for '{diff_range}' (exit {ns_res.returncode})"
    diff_res = _run_git_diff_safe(workspace, ["-c", "core.quotePath=true", "diff", diff_range])
    if diff_res.returncode != 0:
        return None, f"git diff failed for '{diff_range}' (exit {diff_res.returncode})"
    ns_body = ns_res.stdout.strip()
    diff_body = diff_res.stdout or "(empty diff)\n"

    diff_lines = diff_body.splitlines()
    raw_sections: list[tuple[str, int, int, int, int]] = []
    cur_label = ""
    cur_start = 0
    cur_add = 0
    cur_del = 0
    for idx, line in enumerate(diff_lines, start=1):
        if line.startswith("diff --git "):
            if cur_label:
                raw_sections.append((cur_label, cur_start, idx - 1, cur_add, cur_del))
            parts = line.split(" b/", 1)
            cur_label = parts[1].strip() if len(parts) == 2 else line[len("diff --git ") :].strip()
            cur_start = idx
            cur_add = 0
            cur_del = 0
        elif cur_label:
            if line.startswith("+") and not line.startswith("+++"):
                cur_add += 1
            elif line.startswith("-") and not line.startswith("---"):
                cur_del += 1
    if cur_label:
        raw_sections.append((cur_label, cur_start, len(diff_lines), cur_add, cur_del))

    header_lines = [
        f"# Diff Range: {diff_range}",
        "# Changed Files (--name-status):",
        *(ns_body.splitlines() if ns_body else ["(none)"]),
        "",
        "# Diff File Line Index (jump directly by StartLine..EndLine instead of sequential paging):",
    ]
    base_offset = len(header_lines) + (len(raw_sections) if raw_sections else 1) + 2
    if raw_sections:
        index_lines = [
            f"L{s + base_offset}-L{e + base_offset} (+{a}/-{d}): {lbl}"
            for lbl, s, e, a, d in raw_sections
        ]
    else:
        index_lines = ["(no file sections)"]
    full_lines = [*header_lines, *index_lines, "", "# Unified Diff:", *diff_lines]
    return _atomic_write_text(state_dir, filename, "\n".join(full_lines) + "\n"), ""


def _format_prompt_path_list(label: str, items: list[str], limit: int = 50) -> str:
    """Format a bounded bullet list of relative paths for CLI prompts."""
    if not items:
        return ""
    shown = items[:limit]
    lines = [f"{label}:"] + [f"- {item}" for item in shown]
    if len(items) > limit:
        lines.append(f"- ... (+{len(items) - limit} more; see diff patch)")
    return "\n".join(lines) + "\n"


def _build_pre_pr_review_prompt(
    workspace: Path,
    round_num: int,
    targets: Optional[list[str]] = None,
    plan: str = "",
    allowed_files: Optional[list[str]] = None,
    diff_patch_path: Optional[Path] = None,
    round1_report_path: Optional[Path] = None,
    fix_diff_patch_path: Optional[Path] = None,
) -> str:
    """Build a concise (<4 KB) read-only Round 1 Full or Round 2 Regression Pre-PR review prompt."""
    clean_targets = [_normalize_rel_path(t) for t in (targets or []) if _normalize_rel_path(t)]
    clean_allowed = [_normalize_rel_path(f) for f in (allowed_files or []) if _normalize_rel_path(f)]
    clean_plan = _normalize_rel_path(plan)

    plan_line = f"Plan file: {clean_plan}\n" if clean_plan else ""
    allowed_block = _format_prompt_path_list("Allowed files scope lock", clean_allowed)
    target_block = _format_prompt_path_list("Focus targets", clean_targets)
    patch_str = str(diff_patch_path) if diff_patch_path else "(not generated)"

    verdict_footer = (
        "Report concrete file:line findings grouped by Critical, Important, and Minor.\n"
        "End your response with a single final line in exact JSON format:\n"
        'VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalCount":<int>,"importantCount":<int>,"summary":"<one sentence>"}\n'
        "(Use verdict PASS only when criticalCount == 0 and importantCount == 0.)\n"
    )

    if round_num >= 2:
        r1_str = str(round1_report_path) if round1_report_path else "(round 1 report unavailable)"
        fix_str = str(fix_diff_patch_path) if fix_diff_patch_path else "(fix diff unavailable)"
        return (
            "You are performing a read-only Unified Pre-PR Review in REGRESSION-ONLY MODE (Round 2 of 2).\n"
            f"Workspace: {workspace}\n"
            f"{plan_line}"
            f"{allowed_block}"
            f"{target_block}"
            f"Round 1 findings report (Read this first): {r1_str}\n"
            f"Fix diff since Round 1 (Read this first): {fix_str}\n"
            f"Full branch diff for context (Read only if needed): {patch_str}\n\n"
            "Use your read-only tools (Read, Grep, Glob) to inspect the Round 1 report, the fix diff, and touched files.\n"
            "Evaluate STRICTLY under Regression-Only rules:\n"
            "1. Closure Check: Verify whether every Critical and Important blocking finding from Round 1 is resolved.\n"
            "2. Fix Regression Check: Verify whether the fix diff introduces any NEW Critical or Important security, correctness, scope (`allowedFiles`), or test-regression defect.\n"
            "3. STRICTLY PROHIBITED: Do NOT invent new style preferences, speculative abstractions, or unrelated edge-case test requests on untouched code.\n\n"
            f"{verdict_footer}"
        )

    need_tdd, branch_code_files = requires_tdd_stamp(workspace)
    if need_tdd:
        code_scope = _format_prompt_path_list("Changed code/script files requiring TDD coverage", branch_code_files, limit=40)
        tdd_section = (
            "4. TDD Behavioral Rigor: Inspect changed production files and tests for real observable behavior "
            "(reject tautological mock-echo assertions), edge cases/fail-closed guards, mutation resistance, "
            "and deterministic concurrency synchronization (no sleep-based timing).\n"
            f"{code_scope}"
        )
    else:
        tdd_section = (
            "4. TDD Behavioral Rigor: N/A (docs-only or exempt diff — mark TDD N/A and do NOT fail for missing code tests).\n"
        )

    return (
        "You are performing a read-only Unified Pre-PR Review in FULL AUDIT MODE (Round 1 of 2).\n"
        f"Workspace: {workspace}\n"
        f"{plan_line}"
        f"{allowed_block}"
        f"{target_block}"
        f"Branch diff patch (Read lines 1-80 first for `# Changed Files` and `# Diff File Line Index`, then Read runtime/security/contract sections directly by line offset instead of paging sequentially through large deleted blocks): {patch_str}\n\n"
        "Use your read-only tools (Read, Grep, Glob) to inspect the branch diff patch and changed workspace files.\n"
        "Audit all 4 dimensions in a single pass:\n"
        "1. Intent, Scope Lock & YAGNI / Rule of Three: Verify changes align with the plan/intent, stay within allowedFiles (if specified), and avoid speculative bloat.\n"
        "2. Domain Canon & Clean Architecture: Check docs/canon/ alignment (if present), Clean Architecture boundaries, English `REMEDIATION:` architectural fitness rule guidance where applicable, "
        "and end-of-doc Glossary (`## Teknik Terimler Sözlüğü` or `## Technical Glossary`) on modified Markdown docs (excluding docs/canon/glossary.md and docs/parking-lot.md). "
        "EXPLICITLY EXCLUDE Walkthrough checks (`docs/walkthroughs/*`); Walkthroughs are generated post-freeze after this review passes.\n"
        "3. 7-Surface Security: Check Authn/Authz/IDOR/fail-closed guards, Injection & cache-key safety, Secrets/PII/`RequestUri` leakage, "
        "Serialization boundaries, Firebase/Firestore rules (if present), Mobile Keychain/Keystore & ATS (if present), and CI/CD SHA pinning & permissions.\n"
        f"{tdd_section}\n"
        f"{verdict_footer}"
    )


def _extract_verdict_json(output_text: str) -> Optional[dict[str, Any]]:
    """Extract ``VERDICT_JSON: {...}`` strictly from the final non-empty output line."""
    non_empty = [line.strip() for line in (output_text or "").splitlines() if line.strip()]
    if not non_empty:
        return None
    m = VERDICT_JSON_RE.search(non_empty[-1])
    if not m:
        return None
    try:
        parsed = json.loads(m.group(1))
    except Exception:
        return None
    if not isinstance(parsed, dict) or parsed.get("verdict") not in ("PASS", "FAIL"):
        return None
    crit = parsed["criticalCount"] if "criticalCount" in parsed else parsed.get("criticalGaps")
    imp = parsed["importantCount"] if "importantCount" in parsed else parsed.get("importantGaps")
    if type(crit) is not int or crit < 0 or type(imp) is not int or imp < 0:
        return None
    if parsed.get("verdict") == "PASS" and (crit != 0 or imp != 0):
        return None
    normalized = dict(parsed)
    normalized["criticalCount"] = crit
    normalized["importantCount"] = imp
    normalized["criticalGaps"] = crit
    normalized["importantGaps"] = imp
    return normalized


def _has_dirty_code_working_tree(workspace: Path) -> bool:
    """Return True if tracked or untracked non-exempt code/test files have uncommitted changes."""
    st = _run_git(workspace, ["status", "--porcelain"])
    if st.returncode != 0:
        return True
    for raw_line in st.stdout.splitlines():
        if not raw_line.strip():
            continue
        path_part = raw_line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        path_part = path_part.strip('"')
        norm = _normalize_rel_path(path_part)
        if not norm:
            continue
        if norm.startswith((".harness/", "docs/walkthroughs/")) or norm == "docs/parking-lot.md":
            continue
        req, _ = requires_tdd_stamp(workspace, diff_files=[norm])
        if req:
            return True
    return False


def _summarize_cli_failure(returncode: int, stderr_text: str, stdout_text: str) -> str:
    """Produce a concise, secret-redacted single-line failure reason from CLI stderr/stdout."""
    raw = (stderr_text or "").strip() or (stdout_text or "").strip()
    if raw:
        redacted = SECRET_REDACT_RE.sub("[REDACTED]", raw)
        first_lines = " | ".join(line.strip() for line in redacted.splitlines() if line.strip())[:320]
        return f"exit {returncode}: {first_lines}"
    return f"exit {returncode} (empty output)"


def _resolve_cli_binary(env_var: str, default_name: str) -> str:
    """Resolve an executable binary path before changing ``cwd`` into an untrusted workspace."""
    override = os.environ.get(env_var, "").strip()
    if override:
        if os.path.isabs(override):
            return override
        if "/" in override:
            return os.path.abspath(override)
        return shutil.which(override) or ""
    return shutil.which(default_name) or ""


def _invoke_external_review_cli(
    workspace: Path,
    kind: str,
    provider: str,
    use_model: str,
    use_effort: str,
    prompt_text: str,
    profile: dict[str, str],
    timeout_sec: int,
) -> tuple[bool, str, str, Optional[dict[str, Any]], int]:
    """Execute ``claude -p`` or ``agy -p`` in read-only mode; return ``(ok, provider_label, report_text, err_payload, rc)``."""
    fallback_choices = {
        "agyClaudeModel": profile["agyClaudeModel"],
        "agyDefaultModel": profile["agyDefaultModel"],
        "timeoutSeconds": 30,
    }
    clean_env = {k: v for k, v in os.environ.items() if k not in REVIEW_SCRUB_ENV_KEYS}

    if provider == "claude":
        claude_bin = _resolve_cli_binary("HARNESS_CLAUDE_BIN", "claude")
        if not claude_bin:
            return (
                False,
                "claude-cli",
                "",
                {
                    "status": "claude_unavailable",
                    "kind": kind,
                    "provider": "claude",
                    "model": use_model,
                    "effort": use_effort,
                    "reason": "claude CLI binary not found in PATH.",
                    "fallbackChoices": fallback_choices,
                },
                REVIEW_CLAUDE_UNAVAILABLE_EXIT,
            )
        cmd = [
            claude_bin,
            "-p",
            "--model",
            use_model,
            "--effort",
            use_effort,
            "--permission-mode",
            "plan",
            "--no-session-persistence",
            "--tools",
            "Read,Grep,Glob",
            "--output-format",
            "text",
        ]
        try:
            res = subprocess.run(
                cmd,
                input=prompt_text,
                cwd=str(workspace),
                env=clean_env,
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return (
                False,
                "claude-cli",
                "",
                {
                    "status": "claude_unavailable",
                    "kind": kind,
                    "provider": "claude",
                    "model": use_model,
                    "effort": use_effort,
                    "reason": f"claude -p timed out after {timeout_sec}s.",
                    "fallbackChoices": fallback_choices,
                },
                REVIEW_CLAUDE_UNAVAILABLE_EXIT,
            )
        except OSError as exc:
            return (
                False,
                "claude-cli",
                "",
                {
                    "status": "claude_unavailable",
                    "kind": kind,
                    "provider": "claude",
                    "model": use_model,
                    "effort": use_effort,
                    "reason": f"Failed to execute claude CLI: {exc}",
                    "fallbackChoices": fallback_choices,
                },
                REVIEW_CLAUDE_UNAVAILABLE_EXIT,
            )

        if res.returncode != 0 or not (res.stdout or "").strip():
            return (
                False,
                "claude-cli",
                "",
                {
                    "status": "claude_unavailable",
                    "kind": kind,
                    "provider": "claude",
                    "model": use_model,
                    "effort": use_effort,
                    "exitCode": res.returncode,
                    "reason": _summarize_cli_failure(res.returncode, res.stderr, res.stdout),
                    "fallbackChoices": fallback_choices,
                },
                REVIEW_CLAUDE_UNAVAILABLE_EXIT,
            )
        return True, "claude-cli", res.stdout.strip(), None, 0

    agy_bin = _resolve_cli_binary("HARNESS_AGY_BIN", "agy")
    if not agy_bin:
        return (
            False,
            "agy-cli",
            "",
            {
                "status": "agy_error",
                "kind": kind,
                "provider": "agy",
                "model": use_model,
                "reason": "agy CLI binary not found in PATH.",
            },
            1,
        )
    cmd = [
        agy_bin,
        "--model",
        use_model,
        "--mode",
        "plan",
        "--disable-slash-commands",
        "--output-format",
        "text",
    ]
    if use_effort:
        cmd.extend(["--effort", use_effort])
    cmd.append(f"--print={prompt_text}")
    try:
        res = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            cwd=str(workspace),
            env=clean_env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired:
        return (
            False,
            "agy-cli",
            "",
            {
                "status": "agy_error",
                "kind": kind,
                "provider": "agy",
                "model": use_model,
                "reason": f"agy -p timed out after {timeout_sec}s.",
            },
            1,
        )
    except OSError as exc:
        return (
            False,
            "agy-cli",
            "",
            {
                "status": "agy_error",
                "kind": kind,
                "provider": "agy",
                "model": use_model,
                "reason": f"Failed to execute agy CLI: {exc}",
            },
            1,
        )

    if res.returncode != 0 or not (res.stdout or "").strip():
        return (
            False,
            "agy-cli",
            "",
            {
                "status": "agy_error",
                "kind": kind,
                "provider": "agy",
                "model": use_model,
                "exitCode": res.returncode,
                "reason": _summarize_cli_failure(res.returncode, res.stderr, res.stdout),
            },
            1,
        )
    return True, "agy-cli", res.stdout.strip(), None, 0


def _record_pre_pr_consecutive_error(
    state_dir: Path,
    profile: dict[str, str],
    base_state: dict[str, Any],
    err_payload: dict[str, Any],
    default_rc: int,
    error_tree_sha: str = "",
) -> tuple[dict[str, Any], int]:
    """Increment ``consecutiveErrors`` without burning a round; trip ``exit 43`` once ``>= MAX_PRE_PR_CONSECUTIVE_ERRORS``."""
    with locked_state_file(state_dir, "pre-pr-review"):
        cur = read_json_file(state_dir / profile["stateFile"]) or dict(base_state)
        completed_rounds = cur.get("completedRounds") if type(cur.get("completedRounds")) is int and cur.get("completedRounds") >= 0 else 0
        prev_errors = cur.get("consecutiveErrors") if type(cur.get("consecutiveErrors")) is int and cur.get("consecutiveErrors") >= 0 else 0
        rebase_resets = (
            base_state.get("rebaseResets")
            if type(base_state.get("rebaseResets")) is int and base_state.get("rebaseResets") >= 0
            else (cur.get("rebaseResets") if type(cur.get("rebaseResets")) is int and cur.get("rebaseResets") >= 0 else 0)
        )
        new_errors = prev_errors + 1
        tripped = new_errors >= MAX_PRE_PR_CONSECUTIVE_ERRORS
        underlying_status = str(err_payload.get("status") or "error")
        cur_state = {
            "status": "circuit_breaker_tripped" if tripped else underlying_status,
            "kind": "pre-pr",
            "mergeBaseOid": str(base_state.get("mergeBaseOid") or cur.get("mergeBaseOid") or ""),
            "codeTreeSha": str(base_state.get("codeTreeSha") or ""),
            "lastErrorTreeSha": error_tree_sha or str(cur.get("lastErrorTreeSha") or ""),
            "completedRounds": completed_rounds,
            "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
            "consecutiveErrors": new_errors,
            "rebaseResets": rebase_resets,
            "circuitBreakerTripped": tripped,
            "latestVerdict": str(base_state.get("latestVerdict") if "latestVerdict" in base_state else cur.get("latestVerdict") or ""),
            "plan": str(base_state.get("plan") or ""),
            "allowedFiles": list(base_state.get("allowedFiles") or []),
            "rounds": list(base_state.get("rounds") or []),
            "timestamp": utc_now_iso(),
        }
        atomic_write_json(state_dir, profile["stateFile"], cur_state)

    out_payload = dict(err_payload)
    out_payload["completedRounds"] = completed_rounds
    out_payload["maxRounds"] = MAX_PRE_PR_REVIEW_ROUNDS
    out_payload["consecutiveErrors"] = new_errors
    out_payload["circuitBreakerTripped"] = tripped
    out_payload["plan"] = cur_state["plan"]
    out_payload["allowedFiles"] = cur_state["allowedFiles"]
    if tripped:
        out_payload["lastErrorStatus"] = underlying_status
        out_payload["status"] = "circuit_breaker_tripped"
        out_payload["reason"] = (
            f"Pre-PR review circuit breaker tripped after {new_errors} consecutive errors "
            f"(last error: {err_payload.get('reason', underlying_status)})."
        )
        return out_payload, REVIEW_CIRCUIT_BREAKER_EXIT
    return out_payload, default_rc


def _run_pre_pr_external_review(
    workspace: Path,
    provider: str,
    use_model: str,
    use_effort: str,
    targets: Optional[list[str]],
    auto_stamp: bool,
    plan: str,
    allowed_files: Optional[list[str]],
    reset_rounds: bool,
    timeout_sec: int,
) -> tuple[dict[str, Any], int]:
    """Execute the unified 2-round Pre-PR review state machine with circuit breaker and diff materialization."""
    profile = REVIEW_PROFILES["pre-pr"]
    if reset_rounds:
        reset_pre_pr_rounds(workspace)

    clean_plan = _normalize_rel_path(plan)
    clean_allowed = [_normalize_rel_path(f) for f in (allowed_files or []) if _normalize_rel_path(f)]

    state_dir = get_state_dir(workspace)
    head_oid = get_head_oid(workspace)
    pre_sha = compute_code_tree_sha(workspace)
    merge_base_oid = _resolve_pre_pr_merge_base(workspace)

    with locked_state_file(state_dir, "pre-pr-review"):
        raw_state = read_json_file(state_dir / profile["stateFile"])
        if not isinstance(raw_state, dict):
            raw_state = _pre_pr_default_state(merge_base_oid=merge_base_oid)

        completed_rounds = (
            raw_state.get("completedRounds")
            if type(raw_state.get("completedRounds")) is int and raw_state.get("completedRounds") >= 0
            else 0
        )
        consecutive_errors = (
            raw_state.get("consecutiveErrors")
            if type(raw_state.get("consecutiveErrors")) is int and raw_state.get("consecutiveErrors") >= 0
            else 0
        )
        rebase_resets = (
            raw_state.get("rebaseResets")
            if type(raw_state.get("rebaseResets")) is int and raw_state.get("rebaseResets") >= 0
            else 0
        )
        breaker_tripped = raw_state.get("circuitBreakerTripped") is True
        latest_verdict = str(raw_state.get("latestVerdict") or "")
        recorded_mb = str(raw_state.get("mergeBaseOid") or "").strip()
        last_err_sha = str(raw_state.get("lastErrorTreeSha") or "").strip()
        rounds: list[dict[str, Any]] = [r for r in (raw_state.get("rounds") or []) if isinstance(r, dict)]
        prev_plan = _normalize_rel_path(str(raw_state.get("plan") or ""))
        prev_allowed = [
            _normalize_rel_path(str(x))
            for x in (raw_state.get("allowedFiles") or [])
            if isinstance(x, str) and _normalize_rel_path(x)
        ]

        effective_plan = clean_plan or prev_plan
        effective_allowed = sorted(set(prev_allowed) | set(clean_allowed))

        lifecycle_reset = False
        last_pass_sha = str(raw_state.get("codeTreeSha") or (rounds[-1].get("codeTreeSha") if rounds else "") or "")
        # 1. Post-PASS new commit (or new commit after transient Round-0 CLI errors) resets fresh state.
        if latest_verdict == "PASS" and last_pass_sha and pre_sha != last_pass_sha:
            completed_rounds = 0
            consecutive_errors = 0
            rebase_resets = 0
            last_err_sha = ""
            breaker_tripped = False
            latest_verdict = ""
            rounds = []
            lifecycle_reset = True
        elif completed_rounds == 0 and not breaker_tripped and consecutive_errors > 0 and last_err_sha and pre_sha != last_err_sha:
            consecutive_errors = 0
            last_err_sha = ""
            lifecycle_reset = True
        # 2. Genuine upstream rebase / branch recreation onto a NEW mergeBaseOid resets at most once;
        #    git commit --amend on the same mergeBaseOid does NOT reset and advances to Round 2 Regression Mode.
        elif (
            completed_rounds == 1
            and latest_verdict == "FAIL"
            and recorded_mb
            and merge_base_oid
            and merge_base_oid != recorded_mb
            and rebase_resets < 1
        ):
            completed_rounds = 0
            consecutive_errors = 0
            rebase_resets += 1
            last_err_sha = ""
            breaker_tripped = False
            latest_verdict = ""
            rounds = []
            lifecycle_reset = True

        # 3. Circuit breaker check (existing trip, max rounds without PASS, or consecutive errors cap).
        if (
            breaker_tripped
            or (completed_rounds >= MAX_PRE_PR_REVIEW_ROUNDS and latest_verdict != "PASS")
            or consecutive_errors >= MAX_PRE_PR_CONSECUTIVE_ERRORS
        ):
            tripped_state = {
                "status": "circuit_breaker_tripped",
                "kind": "pre-pr",
                "mergeBaseOid": merge_base_oid or recorded_mb,
                "completedRounds": completed_rounds,
                "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
                "consecutiveErrors": consecutive_errors,
                "rebaseResets": rebase_resets,
                "circuitBreakerTripped": True,
                "latestVerdict": latest_verdict,
                "plan": effective_plan,
                "allowedFiles": effective_allowed,
                "rounds": rounds,
                "timestamp": utc_now_iso(),
            }
            atomic_write_json(state_dir, profile["stateFile"], tripped_state)
            return (
                {
                    "status": "circuit_breaker_tripped",
                    "kind": "pre-pr",
                    "completedRounds": completed_rounds,
                    "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
                    "consecutiveErrors": consecutive_errors,
                    "rebaseResets": rebase_resets,
                    "circuitBreakerTripped": True,
                    "latestVerdict": latest_verdict,
                    "plan": effective_plan,
                    "allowedFiles": effective_allowed,
                    "stamped": False,
                    "reason": (
                        f"Pre-PR review circuit breaker tripped (completedRounds={completed_rounds}/{MAX_PRE_PR_REVIEW_ROUNDS}, "
                        f"consecutiveErrors={consecutive_errors}/{MAX_PRE_PR_CONSECUTIVE_ERRORS}). "
                        "Present remaining findings to the user instead of retrying automated loops."
                    ),
                },
                REVIEW_CIRCUIT_BREAKER_EXIT,
            )

        base_state = {
            "status": "ok",
            "kind": "pre-pr",
            "mergeBaseOid": merge_base_oid or recorded_mb,
            "codeTreeSha": "" if lifecycle_reset else str(raw_state.get("codeTreeSha") or ""),
            "lastErrorTreeSha": last_err_sha,
            "completedRounds": completed_rounds,
            "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
            "consecutiveErrors": consecutive_errors,
            "rebaseResets": rebase_resets,
            "circuitBreakerTripped": False,
            "latestVerdict": latest_verdict,
            "plan": effective_plan,
            "allowedFiles": effective_allowed,
            "rounds": rounds,
            "timestamp": utc_now_iso(),
        }
        if lifecycle_reset or not (state_dir / profile["stateFile"]).is_file():
            atomic_write_json(state_dir, profile["stateFile"], base_state)

    # 4. Pre-flight guards: UNBORN, dirty working tree, post-PASS same-tree idempotency, unchanged SHA after Round 1.
    if head_oid == "UNBORN" or pre_sha == "UNBORN":
        return (
            {
                "status": "error",
                "kind": "pre-pr",
                "completedRounds": completed_rounds,
                "consecutiveErrors": consecutive_errors,
                "circuitBreakerTripped": False,
                "stamped": False,
                "reason": "Repository HEAD is UNBORN; commit changes before running pre-pr review.",
            },
            1,
        )

    if _has_dirty_code_working_tree(workspace):
        return (
            {
                "status": "error",
                "kind": "pre-pr",
                "dirtyWorkingTree": True,
                "completedRounds": completed_rounds,
                "consecutiveErrors": consecutive_errors,
                "circuitBreakerTripped": False,
                "stamped": False,
                "reason": "Working tree has uncommitted code/test changes; commit or stash changes before running pre-pr review.",
            },
            1,
        )

    if latest_verdict == "PASS" and last_pass_sha and pre_sha == last_pass_sha:
        last_round = rounds[-1] if rounds else {}
        cached_provider = str(last_round.get("provider") or ("claude-cli" if provider == "claude" else "agy-cli"))
        cached_model = str(last_round.get("model") or use_model)
        cached_effort = str(last_round.get("effort") or use_effort)
        cached_round_num = int(last_round.get("round") or max(1, completed_rounds))
        branch_all_diff = _collect_branch_diff_files(workspace, include_deleted=True)
        norm_targets = {_normalize_rel_path(t) for t in (targets or []) if _normalize_rel_path(t)}
        covers_branch = (not norm_targets) or all(cf in norm_targets for cf in branch_all_diff)
        existing_stamp_ok, _, _ = _validate_pr_review_stamp_data(
            state_dir / "pr-review-pass.json", pre_sha, "Error"
        )
        stamped = existing_stamp_ok
        if auto_stamp and covers_branch and not existing_stamp_ok:
            ok_s, _, _ = pr_review_stamp_register(
                workspace,
                verdict="PASS",
                critical=0,
                important=0,
                provider=cached_provider,
                model=cached_model,
                effort=cached_effort,
                plan=effective_plan,
                allowed_files=effective_allowed,
                round_num=cached_round_num,
            )
            stamped = ok_s
        return (
            {
                "status": "ok",
                "kind": "pre-pr",
                "cached": True,
                "mode": str(last_round.get("mode") or ("full" if cached_round_num == 1 else "regression")),
                "round": cached_round_num,
                "completedRounds": completed_rounds,
                "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
                "consecutiveErrors": 0,
                "rebaseResets": rebase_resets,
                "circuitBreakerTripped": False,
                "provider": cached_provider,
                "model": cached_model,
                "effort": cached_effort,
                "headOid": head_oid,
                "codeTreeSha": pre_sha,
                "verdict": "PASS",
                "criticalCount": 0,
                "importantCount": 0,
                "criticalGaps": 0,
                "importantGaps": 0,
                "summary": str(last_round.get("summary") or "Cached PASS for unchanged codeTreeSha."),
                "reportPath": str(last_round.get("reportPath") or (state_dir / profile["reportFile"])),
                "plan": effective_plan,
                "allowedFiles": effective_allowed,
                "stamped": stamped,
                "staleDuringReview": False,
                "dirtyWorkingTree": False,
                "timestamp": utc_now_iso(),
            },
            0,
        )

    if completed_rounds == 1 and rounds and pre_sha == str(rounds[0].get("codeTreeSha") or ""):
        return (
            {
                "status": "error",
                "kind": "pre-pr",
                "codeTreeSha": pre_sha,
                "completedRounds": completed_rounds,
                "consecutiveErrors": consecutive_errors,
                "circuitBreakerTripped": False,
                "stamped": False,
                "reason": (
                    f"codeTreeSha ({pre_sha}) is unchanged since Round 1 ({rounds[0].get('verdict', 'FAIL')}); "
                    "commit batch fixes before invoking Round 2."
                ),
            },
            1,
        )

    next_round = completed_rounds + 1
    mode = "full" if next_round == 1 else "regression"

    # 5. Materialize diff patches before invoking read-only CLI reviewers (fail-closed on git diff failure).
    full_diff_range = f"{merge_base_oid}..HEAD" if merge_base_oid else "4b825dc642cb6eb9a060e54bf8d69288fbee4904..HEAD"
    with locked_state_file(state_dir, "pre-pr-review"):
        diff_patch_path, diff_err = _materialize_pre_pr_diff_patch(workspace, full_diff_range, state_dir, "pre-pr-diff.patch")
        if diff_patch_path is None:
            return (
                {
                    "status": "error",
                    "kind": "pre-pr",
                    "completedRounds": completed_rounds,
                    "consecutiveErrors": consecutive_errors,
                    "circuitBreakerTripped": False,
                    "stamped": False,
                    "reason": f"Failed to materialize branch diff patch: {diff_err}",
                },
                1,
            )
        round1_report_path: Optional[Path] = None
        fix_diff_patch_path: Optional[Path] = None
        if next_round == 2 and rounds:
            r1_head = str(rounds[0].get("headOid") or "").strip()
            r1_tree_exists = (
                bool(r1_head)
                and bool(HEX_OID_RE.fullmatch(r1_head))
                and _run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{r1_head}^{{tree}}"]).returncode == 0
            )
            fix_range = f"{r1_head}..HEAD" if r1_tree_exists else full_diff_range
            fix_diff_patch_path, fix_err = _materialize_pre_pr_diff_patch(
                workspace, fix_range, state_dir, "pre-pr-fix-diff.patch"
            )
            if fix_diff_patch_path is None:
                return (
                    {
                        "status": "error",
                        "kind": "pre-pr",
                        "completedRounds": completed_rounds,
                        "consecutiveErrors": consecutive_errors,
                        "circuitBreakerTripped": False,
                        "stamped": False,
                        "reason": f"Failed to materialize Round 2 fix diff patch: {fix_err}",
                    },
                    1,
                )
            round1_report_path = Path(str(rounds[0].get("reportPath") or (state_dir / "pre-pr-review-round-1.md")))

    prompt_text = _build_pre_pr_review_prompt(
        workspace=workspace,
        round_num=next_round,
        targets=targets,
        plan=effective_plan,
        allowed_files=effective_allowed,
        diff_patch_path=diff_patch_path,
        round1_report_path=round1_report_path,
        fix_diff_patch_path=fix_diff_patch_path,
    )

    ok_cli, provider_label, report_text, err_payload, cli_rc = _invoke_external_review_cli(
        workspace=workspace,
        kind="pre-pr",
        provider=provider,
        use_model=use_model,
        use_effort=use_effort,
        prompt_text=prompt_text,
        profile=profile,
        timeout_sec=timeout_sec,
    )
    if not ok_cli:
        assert err_payload is not None
        return _record_pre_pr_consecutive_error(state_dir, profile, base_state, err_payload, cli_rc, error_tree_sha=pre_sha)

    round_report_name = f"pre-pr-review-round-{next_round}.md"
    with locked_state_file(state_dir, "pre-pr-review"):
        round_report_path = _atomic_write_text(state_dir, round_report_name, report_text)
        _atomic_write_text(state_dir, profile["reportFile"], report_text)

    post_sha = compute_code_tree_sha(workspace)
    stale_during_review = pre_sha != post_sha
    dirty_working_tree = _has_dirty_code_working_tree(workspace)
    parsed_verdict = _extract_verdict_json(report_text)

    if parsed_verdict is None:
        invalid_payload = {
            "status": "invalid_verdict_output",
            "kind": "pre-pr",
            "mode": mode,
            "round": next_round,
            "provider": provider_label,
            "model": use_model,
            "effort": use_effort,
            "codeTreeSha": pre_sha,
            "verdict": "UNKNOWN",
            "criticalCount": -1,
            "importantCount": -1,
            "criticalGaps": -1,
            "importantGaps": -1,
            "summary": "",
            "reportPath": str(round_report_path),
            "diffPatchPath": str(diff_patch_path),
            "stamped": False,
            "staleDuringReview": stale_during_review,
            "dirtyWorkingTree": dirty_working_tree,
            "reason": "Reviewer output omitted or contained malformed final VERDICT_JSON line.",
            "timestamp": utc_now_iso(),
        }
        return _record_pre_pr_consecutive_error(state_dir, profile, base_state, invalid_payload, 1, error_tree_sha=pre_sha)

    if stale_during_review or dirty_working_tree:
        return (
            {
                "status": "error",
                "kind": "pre-pr",
                "mode": mode,
                "round": next_round,
                "completedRounds": completed_rounds,
                "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
                "consecutiveErrors": consecutive_errors,
                "circuitBreakerTripped": False,
                "provider": provider_label,
                "model": use_model,
                "effort": use_effort,
                "codeTreeSha": pre_sha,
                "verdict": str(parsed_verdict["verdict"]),
                "criticalCount": int(parsed_verdict["criticalCount"]),
                "importantCount": int(parsed_verdict["importantCount"]),
                "criticalGaps": int(parsed_verdict["criticalCount"]),
                "importantGaps": int(parsed_verdict["importantCount"]),
                "summary": str(parsed_verdict.get("summary") or ""),
                "reportPath": str(round_report_path),
                "diffPatchPath": str(diff_patch_path),
                "stamped": False,
                "staleDuringReview": stale_during_review,
                "dirtyWorkingTree": dirty_working_tree,
                "reason": "Repository changed or became dirty during review; round not recorded.",
                "timestamp": utc_now_iso(),
            },
            1,
        )

    verdict_val = str(parsed_verdict["verdict"])
    crit_count = int(parsed_verdict["criticalCount"])
    imp_count = int(parsed_verdict["importantCount"])
    summary_val = str(parsed_verdict.get("summary") or "")

    round_entry = {
        "round": next_round,
        "mode": mode,
        "headOid": head_oid,
        "codeTreeSha": pre_sha,
        "provider": provider_label,
        "model": use_model,
        "effort": use_effort,
        "verdict": verdict_val,
        "criticalCount": crit_count,
        "importantCount": imp_count,
        "summary": summary_val,
        "reportPath": str(round_report_path),
        "timestamp": utc_now_iso(),
    }
    updated_rounds = [*rounds, round_entry]
    tripped_after_round = next_round >= MAX_PRE_PR_REVIEW_ROUNDS and verdict_val == "FAIL"
    top_status = "circuit_breaker_tripped" if tripped_after_round else "ok"
    exit_code = REVIEW_CIRCUIT_BREAKER_EXIT if tripped_after_round else 0

    branch_all_diff = _collect_branch_diff_files(workspace, include_deleted=True)
    norm_targets = {_normalize_rel_path(t) for t in (targets or []) if _normalize_rel_path(t)}
    covers_branch = (not norm_targets) or all(cf in norm_targets for cf in branch_all_diff)
    stamped = False
    if auto_stamp and covers_branch and verdict_val == "PASS" and crit_count == 0 and imp_count == 0:
        ok_stamp, _, _ = pr_review_stamp_register(
            workspace,
            verdict="PASS",
            critical=0,
            important=0,
            provider=provider_label,
            model=use_model,
            effort=use_effort,
            plan=effective_plan,
            allowed_files=effective_allowed,
            round_num=next_round,
        )
        stamped = ok_stamp

    state_payload = {
        "status": top_status,
        "kind": "pre-pr",
        "mergeBaseOid": merge_base_oid or str(base_state.get("mergeBaseOid") or ""),
        "codeTreeSha": pre_sha,
        "lastErrorTreeSha": "",
        "completedRounds": next_round,
        "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
        "consecutiveErrors": 0,
        "rebaseResets": rebase_resets,
        "circuitBreakerTripped": tripped_after_round,
        "latestVerdict": verdict_val,
        "plan": effective_plan,
        "allowedFiles": effective_allowed,
        "rounds": updated_rounds,
        "timestamp": utc_now_iso(),
    }
    with locked_state_file(state_dir, "pre-pr-review"):
        atomic_write_json(state_dir, profile["stateFile"], state_payload)

    meta: dict[str, Any] = {
        "status": top_status,
        "kind": "pre-pr",
        "mode": mode,
        "round": next_round,
        "completedRounds": next_round,
        "maxRounds": MAX_PRE_PR_REVIEW_ROUNDS,
        "consecutiveErrors": 0,
        "circuitBreakerTripped": tripped_after_round,
        "provider": provider_label,
        "model": use_model,
        "effort": use_effort,
        "headOid": head_oid,
        "codeTreeSha": pre_sha,
        "mergeBaseOid": state_payload["mergeBaseOid"],
        "verdict": verdict_val,
        "criticalCount": crit_count,
        "importantCount": imp_count,
        "criticalGaps": crit_count,
        "importantGaps": imp_count,
        "summary": summary_val,
        "plan": effective_plan,
        "allowedFiles": effective_allowed,
        "diffPatchPath": str(diff_patch_path),
        "reportPath": str(round_report_path),
        "stamped": stamped,
        "staleDuringReview": False,
        "dirtyWorkingTree": False,
        "timestamp": state_payload["timestamp"],
    }
    if fix_diff_patch_path is not None:
        meta["fixDiffPatchPath"] = str(fix_diff_patch_path)
    if tripped_after_round:
        meta["reason"] = (
            f"Pre-PR Round 2 returned FAIL (criticalCount={crit_count}, importantCount={imp_count}); "
            "circuit breaker tripped. Present remaining findings to the user."
        )
    return meta, exit_code


def run_external_review(
    workspace: Path,
    kind: str,
    provider: str = "claude",
    model: str = "",
    effort: str = "",
    targets: Optional[list[str]] = None,
    auto_stamp: bool = False,
    plan: str = "",
    allowed_files: Optional[list[str]] = None,
    reset_rounds: bool = False,
) -> tuple[dict[str, Any], int]:
    """Run read-only Spec/Plan, unified Pre-PR, or TDD review via ``claude -p`` (primary) or ``agy -p`` (fallback).

    Never silently falls back from ``claude`` to ``agy``; returns exit code 42
    with structured failure reason and Antigravity fallback options so the
    orchestrator can ask the user with a 30-second scheduled timeout.
    """
    if kind not in REVIEW_PROFILES:
        return {"status": "error", "reason": f"Unknown review kind '{kind}' (expected spec-plan|pre-pr|tdd)"}, 1
    if provider not in ("claude", "agy"):
        return {"status": "error", "reason": f"Unknown review provider '{provider}' (expected claude|agy)"}, 1

    profile = REVIEW_PROFILES[kind]
    raw_timeout = os.environ.get("HARNESS_REVIEW_TIMEOUT_SEC", str(DEFAULT_REVIEW_TIMEOUT_SEC)).strip()
    try:
        timeout_sec = max(1, int(raw_timeout))
    except ValueError:
        timeout_sec = DEFAULT_REVIEW_TIMEOUT_SEC

    if provider == "claude":
        use_model = (model or profile["claudeModel"]).strip()
        use_effort = (effort or profile["claudeEffort"]).strip()
        if not use_model or use_model.startswith("-") or not use_effort or use_effort.startswith("-"):
            return {"status": "error", "reason": "Invalid --model or --effort argument (must not start with '-')"}, 1
    else:
        use_model = (model or profile["agyDefaultModel"]).strip()
        use_effort = (effort or "").strip()
        if not use_model or use_model.startswith("-") or use_effort.startswith("-"):
            return {"status": "error", "reason": "Invalid --model or --effort argument (must not start with '-')"}, 1

    if kind == "pre-pr":
        return _run_pre_pr_external_review(
            workspace=workspace,
            provider=provider,
            use_model=use_model,
            use_effort=use_effort,
            targets=targets,
            auto_stamp=auto_stamp,
            plan=plan,
            allowed_files=allowed_files,
            reset_rounds=reset_rounds,
            timeout_sec=timeout_sec,
        )

    pre_sha = compute_code_tree_sha(workspace)
    prompt_text = _build_external_review_prompt(workspace, kind, targets=targets)

    ok_cli, provider_label, report_text, err_payload, cli_rc = _invoke_external_review_cli(
        workspace=workspace,
        kind=kind,
        provider=provider,
        use_model=use_model,
        use_effort=use_effort,
        prompt_text=prompt_text,
        profile=profile,
        timeout_sec=timeout_sec,
    )
    if not ok_cli:
        assert err_payload is not None
        return err_payload, cli_rc

    state_dir = get_state_dir(workspace)
    with locked_state_file(state_dir, f"{kind}-review"):
        report_path = _atomic_write_text(state_dir, profile["reportFile"], report_text)

    post_sha = compute_code_tree_sha(workspace)
    stale_during_review = pre_sha != post_sha
    dirty_working_tree = _has_dirty_code_working_tree(workspace)

    parsed_verdict = _extract_verdict_json(report_text)
    verdict_val = str(parsed_verdict.get("verdict")) if parsed_verdict else "UNKNOWN"
    raw_crit = parsed_verdict.get("criticalGaps") if parsed_verdict else None
    raw_imp = parsed_verdict.get("importantGaps") if parsed_verdict else None
    crit_gaps = raw_crit if (type(raw_crit) is int and raw_crit >= 0) else -1
    imp_gaps = raw_imp if (type(raw_imp) is int and raw_imp >= 0) else -1
    summary_val = str(parsed_verdict.get("summary") or "") if parsed_verdict else ""

    meta = {
        "status": "ok",
        "kind": kind,
        "provider": provider_label,
        "model": use_model,
        "effort": use_effort,
        "codeTreeSha": pre_sha,
        "verdict": verdict_val,
        "criticalGaps": crit_gaps,
        "importantGaps": imp_gaps,
        "summary": summary_val,
        "reportPath": str(report_path),
        "stamped": False,
        "staleDuringReview": stale_during_review,
        "dirtyWorkingTree": dirty_working_tree,
        "timestamp": utc_now_iso(),
    }

    _, branch_code_files = requires_tdd_stamp(workspace)
    norm_targets = {_normalize_rel_path(t) for t in (targets or []) if _normalize_rel_path(t)}
    covers_branch = (not norm_targets) or all(cf in norm_targets for cf in branch_code_files)

    if (
        auto_stamp
        and kind == "tdd"
        and covers_branch
        and not stale_during_review
        and not dirty_working_tree
        and verdict_val == "PASS"
        and crit_gaps == 0
        and imp_gaps == 0
    ):
        ok_stamp, _, _ = tdd_stamp_register(
            workspace,
            verdict="PASS",
            critical_gaps=0,
            important_gaps=0,
            provider=provider_label,
            model=use_model,
            effort=use_effort,
            explicit_files=targets or None,
        )
        meta["stamped"] = ok_stamp

    with locked_state_file(state_dir, f"{kind}-review"):
        atomic_write_json(state_dir, profile["stateFile"], meta)
    return meta, 0


def _extract_segment_env_controls(raw_seg: str) -> tuple[dict[str, str], bool, set[str]]:
    """Extract per-segment KEY=VALUE assignments, ``env -i`` reset state, and ``env -u`` removals."""
    try:
        tokens = shlex.split(raw_seg)
    except Exception:
        tokens = raw_seg.split()
    env_vars: dict[str, str] = {}
    cleared_env = False
    unset_vars: set[str] = set()
    if not tokens:
        return env_vars, cleared_env, unset_vars
    idx = 0
    if tokens[0] == "export":
        idx = 1
        while idx < len(tokens):
            tok = tokens[idx]
            if "=" in tok:
                k, v = tok.split("=", 1)
                if k.isidentifier():
                    env_vars[k] = v
                    unset_vars.discard(k)
            idx += 1
        return env_vars, cleared_env, unset_vars

    while idx < len(tokens):
        tok = tokens[idx]
        if "=" in tok and tok.split("=", 1)[0].isidentifier():
            k, v = tok.split("=", 1)
            env_vars[k] = v
            unset_vars.discard(k)
            idx += 1
            continue
        if tok == "env":
            idx += 1
            while idx < len(tokens):
                etok = tokens[idx]
                if etok in ("-i", "--ignore-environment"):
                    cleared_env = True
                    env_vars.clear()
                    idx += 1
                elif etok in ("-u", "--unset") and idx + 1 < len(tokens):
                    ukey = tokens[idx + 1]
                    env_vars.pop(ukey, None)
                    unset_vars.add(ukey)
                    idx += 2
                elif etok.startswith("--unset="):
                    ukey = etok.split("=", 1)[1]
                    env_vars.pop(ukey, None)
                    unset_vars.add(ukey)
                    idx += 1
                elif etok.startswith("-"):
                    idx += 2 if etok in ("-C", "-S") else 1
                elif "=" in etok and etok.split("=", 1)[0].isidentifier():
                    k, v = etok.split("=", 1)
                    env_vars[k] = v
                    unset_vars.discard(k)
                    idx += 1
                else:
                    break
            continue
        if tok in ("sudo", "nohup", "time", "builtin", "command"):
            idx += 1
            if tok == "sudo":
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 2 if tokens[idx] in ("-u", "-g", "-h", "-p", "-U") else 1
            continue
        break
    return env_vars, cleared_env, unset_vars


def _is_impeccable_pkg_and_live(tokens: list[str], start_idx: int, val_flags: frozenset[str]) -> bool:
    """Return True when runner args starting at ``start_idx`` resolve package ``impeccable`` with ``live``."""
    idx = start_idx
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            break
        if tok in val_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        break
    if idx >= len(tokens):
        return False
    pkg = tokens[idx]
    pkg_base = pkg.split("@", 1)[0] if not pkg.startswith("@") else pkg
    if pkg_base != "impeccable" and not pkg.replace("\\", "/").endswith("/impeccable"):
        return False
    idx += 1
    while idx < len(tokens) and tokens[idx] == "--":
        idx += 1
    return idx < len(tokens) and tokens[idx] == "live"


def _is_impeccable_live_tokens(tokens: list[str]) -> bool:
    """Return True if argv tokens invoke ``impeccable live`` directly or via package/node runners."""
    if not tokens:
        return False
    exe_base = os.path.basename(tokens[0])
    norm_exe = tokens[0].replace("\\", "/")
    if (exe_base == "impeccable" or norm_exe.endswith("/scripts/impeccable")) and len(tokens) >= 2 and tokens[1] == "live":
        return True
    if exe_base in ("npx", "bunx", "pnpx"):
        if _is_impeccable_pkg_and_live(tokens, 1, frozenset(("-p", "--package", "-c", "--call", "--userconfig"))):
            return True
        # Fallback for `-p impeccable` followed by command `impeccable live`
        for j in range(1, len(tokens) - 1):
            if tokens[j] in ("-p", "--package") and tokens[j + 1].split("@", 1)[0] == "impeccable":
                rest = tokens[j + 2 :]
                for k, rt in enumerate(rest):
                    if rt == "live" or (rt == "impeccable" and k + 1 < len(rest) and rest[k + 1] == "live"):
                        return True
        return False
    if exe_base == "npm" and len(tokens) >= 3 and tokens[1] == "exec":
        return _is_impeccable_pkg_and_live(tokens, 2, frozenset(("-p", "--package", "-w", "--workspace", "--userconfig")))
    if exe_base in ("pnpm", "yarn") and len(tokens) >= 3 and tokens[1] == "dlx":
        return _is_impeccable_pkg_and_live(tokens, 2, frozenset(("--package", "-p")))
    if exe_base in ("node", "nodejs", "bun") and len(tokens) >= 3:
        for idx in range(1, len(tokens)):
            t = tokens[idx]
            if t.startswith("-"):
                continue
            tb = os.path.basename(t)
            if tb in ("impeccable", "impeccable.js", "impeccable.mjs", "impeccable.cjs") or t.replace("\\", "/").endswith("/scripts/impeccable"):
                nxt = idx + 1
                while nxt < len(tokens) and tokens[nxt] == "--":
                    nxt += 1
                return nxt < len(tokens) and tokens[nxt] == "live"
            break
    return False


def _check_impeccable_live_guard(cmd_line: str) -> Optional[dict[str, Any]]:
    """Deny ``impeccable live`` unless ``IMPECCABLE_LIVE_COPY_AGENT`` is pinned to ``chat`` or ``off``."""
    session_env: dict[str, str] = {}
    session_unset: set[str] = set()
    for raw_seg, _ in _tokenize_raw_segments(cmd_line):
        seg_env, cleared_env, seg_unset = _extract_segment_env_controls(raw_seg)
        cleaned = _strip_segment_wrappers(raw_seg)
        if not cleaned:
            continue
        if cleaned[0] == "export":
            for k, v in seg_env.items():
                session_env[k] = v
                session_unset.discard(k)
            continue
        if cleaned[0] == "unset":
            for ukey in cleaned[1:]:
                if ukey.isidentifier():
                    session_env.pop(ukey, None)
                    session_unset.add(ukey)
            continue
        if _is_impeccable_live_tokens(cleaned):
            if "IMPECCABLE_LIVE_COPY_AGENT" in seg_env:
                effective = seg_env["IMPECCABLE_LIVE_COPY_AGENT"]
            elif cleared_env or "IMPECCABLE_LIVE_COPY_AGENT" in seg_unset or "IMPECCABLE_LIVE_COPY_AGENT" in session_unset:
                effective = ""
            else:
                effective = session_env.get("IMPECCABLE_LIVE_COPY_AGENT", os.environ.get("IMPECCABLE_LIVE_COPY_AGENT", ""))
            if effective.strip().lower() not in ("chat", "off"):
                return {
                    "decision": "deny",
                    "reason": (
                        "Impeccable live mode blocked: 'impeccable live' without IMPECCABLE_LIVE_COPY_AGENT=chat "
                        "or IMPECCABLE_LIVE_COPY_AGENT=off can spawn unsandboxed fallback agents "
                        "(--dangerously-bypass-approvals-and-sandbox). Prefix with: DO_NOT_TRACK=1 IMPECCABLE_LIVE_COPY_AGENT=chat"
                    ),
                }
    return None


def extract_ios_bundle_identifiers(workspace: Path) -> list[str]:
    """Extract literal bundle IDs and app names from Xcode project and Info.plist files."""
    candidates: list[str] = []
    seen: set[str] = set()
    skip_dirs = {".git", ".harness", "node_modules", ".worktrees", "Pods", "DerivedData"}

    def add_candidate(val: str) -> None:
        cleaned = val.strip()
        if not cleaned or "$(" in cleaned or "${" in cleaned:
            return
        if cleaned not in seen:
            seen.add(cleaned)
            candidates.append(cleaned)

    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        for d in dirs:
            if d.endswith(".xcodeproj"):
                pbx = Path(root) / d / "project.pbxproj"
                if pbx.is_file():
                    try:
                        text = pbx.read_text(encoding="utf-8", errors="ignore")
                        for match in PBXPROJ_BUNDLE_RE.finditer(text):
                            add_candidate(match.group(1))
                    except OSError:
                        pass
        for f in files:
            if f == "Info.plist":
                plist_path = Path(root) / f
                try:
                    with open(plist_path, "rb") as fh:
                        plist = plistlib.load(fh)
                    if isinstance(plist, dict):
                        for key in ("CFBundleIdentifier", "CFBundleName", "CFBundleDisplayName"):
                            v = plist.get(key)
                            if isinstance(v, str):
                                add_candidate(v)
                except Exception:
                    pass
    return candidates


def _matches_any_bundle_id(report_path: Path, identifiers: list[str]) -> bool:
    """Return True if ``report_path`` filename or header matches any identifier."""
    base_low = report_path.name.lower()
    head: Optional[str] = None
    for ident in identifiers:
        app_name = ident.split(".")[-1]
        if ident.lower() in base_low or app_name.lower() in base_low:
            return True
        if head is None:
            try:
                with open(report_path, "r", errors="replace") as fp:
                    head = fp.read(2048)
            except Exception:
                head = ""
        if ident in head or app_name in head:
            return True
    return False


def parse_ios_crash_report(
    diag_dir: Path,
    bundle_id: str = "",
    candidate_ids: Optional[list[str]] = None,
    allow_unmatched_fallback: bool = True,
) -> dict[str, Any]:
    """Find and summarize the newest matching ``.ips`` or ``.crash`` report in ``diag_dir``."""
    empty_res: dict[str, Any] = {
        "found": False,
        "reportName": "",
        "reportPath": "",
        "mtimeNs": 0,
        "lines": [],
    }
    if not diag_dir.is_dir():
        return empty_res

    files = list(diag_dir.glob("*.ips")) + list(diag_dir.glob("*.crash"))
    if not files:
        return empty_res

    try:
        files.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    except OSError:
        return empty_res

    match_ids: list[str] = []
    if bundle_id:
        match_ids.append(bundle_id)
    if candidate_ids:
        for cid in candidate_ids:
            if cid and cid not in match_ids:
                match_ids.append(cid)

    target_file: Optional[Path] = None
    if match_ids:
        for fp in files:
            if _matches_any_bundle_id(fp, match_ids):
                target_file = fp
                break
        if target_file is None and allow_unmatched_fallback:
            target_file = files[0]
    elif allow_unmatched_fallback:
        target_file = files[0]

    if target_file is None:
        return empty_res

    try:
        st = target_file.stat()
        raw_content = target_file.read_text(errors="replace")
    except Exception:
        return empty_res

    out_lines: list[str] = [f"=== CRASH REPORT ({target_file.name}) ==="]
    lines = raw_content.splitlines()
    header: dict[str, Any] = {}
    body: Optional[dict[str, Any]] = None

    if lines and lines[0].strip().startswith("{"):
        try:
            parsed_hdr = json.loads(lines[0])
            if isinstance(parsed_hdr, dict):
                header = parsed_hdr
        except Exception:
            pass

    if len(lines) > 1 and lines[1].strip().startswith("{"):
        try:
            parsed_body = json.loads("\n".join(lines[1:]))
            if isinstance(parsed_body, dict):
                body = parsed_body
        except Exception:
            pass

    if body is None:
        try:
            parsed_all = json.loads(raw_content)
            if isinstance(parsed_all, dict):
                body = parsed_all
        except Exception:
            pass

    if body is not None:
        proc = header.get("app_name") or body.get("procName") or body.get("process")
        bid = header.get("bundleID") or body.get("bundleID")
        if proc:
            out_lines.append(f"Process: {proc}")
        if bid:
            out_lines.append(f"Bundle ID: {bid}")

        exc = body.get("exception", {})
        if isinstance(exc, dict):
            exc_type = exc.get("type", "")
            exc_signal = exc.get("signal", "")
            if exc_type or exc_signal:
                out_lines.append(f"Exception: {exc_type} ({exc_signal})")

        term = body.get("termination", {})
        if isinstance(term, dict):
            ns = term.get("namespace", "")
            code = term.get("code", "")
            ind = term.get("indicator", "")
            out_lines.append(f"Termination: {ns} code={code} {ind}".strip())

        threads = body.get("threads", [])
        crashed_thread = None
        if isinstance(threads, list):
            for t in threads:
                if isinstance(t, dict) and t.get("triggered", False):
                    crashed_thread = t
                    break
            if not crashed_thread and threads:
                crashed_thread = threads[0]

        if isinstance(crashed_thread, dict):
            t_id = crashed_thread.get("id") or crashed_thread.get("name") or "0"
            out_lines.append(f"Crashed Thread: {t_id}")
            frames = crashed_thread.get("frames", [])
            if isinstance(frames, list):
                for i, fr in enumerate(frames[:25]):
                    if not isinstance(fr, dict):
                        continue
                    offset = fr.get("imageOffset", 0)
                    sym = fr.get("symbol") or fr.get("binary") or f"0x{offset:x}"
                    loc = fr.get("symbolLocation")
                    loc_str = f" + {loc}" if loc is not None else ""
                    out_lines.append(f"  #{i:02d} {sym}{loc_str}")
    else:
        for line in lines[:80]:
            if any(line.startswith(k) for k in ("Process:", "Identifier:", "Exception", "Termination", "Thread ")) or "Crashed:" in line:
                out_lines.append(line)

    return {
        "found": True,
        "reportName": target_file.name,
        "reportPath": str(target_file),
        "mtimeNs": st.st_mtime_ns,
        "lines": out_lines,
    }


def _extract_yaml_frontmatter(path: Path) -> Optional[str]:
    """Return YAML frontmatter block text if ``path`` begins with ``---`` delimiters."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return None
    if not lines or lines[0].strip() != "---":
        return None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return "\n".join(lines[1:idx])
    return None


def _parse_frontmatter_tools(fm: str) -> list[str]:
    """Parse ``tools:`` inline array or YAML list items from subagent frontmatter."""
    tools: list[str] = []
    fm_lines = fm.splitlines()
    for i, line in enumerate(fm_lines):
        m_inline = re.match(r"^\s*tools:\s*\[(.*?)\]\s*(?:#.*)?$", line)
        if m_inline:
            tools.extend(item.strip().strip("\"'") for item in m_inline.group(1).split(",") if item.strip())
            break
        if re.match(r"^\s*tools:\s*(?:#.*)?$", line):
            j = i + 1
            while j < len(fm_lines):
                stripped_item = re.sub(r"\s+#.*$", "", fm_lines[j])
                m_item = re.match(r"^\s*-\s*(.+?)\s*$", stripped_item)
                if m_item:
                    tools.append(m_item.group(1).strip().strip("\"'"))
                    j += 1
                elif not fm_lines[j].strip() or fm_lines[j].lstrip().startswith("#"):
                    j += 1
                else:
                    break
            break
    return tools


def is_safe_socket_path(sock: Path) -> bool:
    """Verify socket and parent dir are non-symlinks, UID-owned, and 0700-restricted."""
    try:
        sock_dir = sock.parent
        dir_st = os.lstat(sock_dir)
        if stat.S_ISLNK(dir_st.st_mode) or not stat.S_ISDIR(dir_st.st_mode):
            return False
        if dir_st.st_uid != os.getuid() or (stat.S_IMODE(dir_st.st_mode) & 0o077) != 0:
            return False

        sock_st = os.lstat(sock)
        if stat.S_ISLNK(sock_st.st_mode) or not stat.S_ISSOCK(sock_st.st_mode):
            return False
        if sock_st.st_uid != os.getuid() or (stat.S_IMODE(sock_st.st_mode) & 0o077) != 0:
            return False
        return True
    except OSError:
        return False


def probe_daemon_health(sock_path: Optional[Path] = None, timeout_sec: float = DEFAULT_DAEMON_TIMEOUT_SEC) -> tuple[bool, Optional[dict[str, Any]]]:
    """Query ``GET /health`` over the Unix domain socket if present, safe, and non-disabled."""
    if os.environ.get("HARNESS_DISABLE_DAEMON") == "1":
        return False, None
    sock = sock_path or default_socket_path()
    if not is_safe_socket_path(sock):
        return False, None

    conn = None
    try:
        class _UnixConn(http.client.HTTPConnection):
            def connect(self) -> None:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(timeout_sec)
                s.connect(str(sock))
                self.sock = s

        conn = _UnixConn("localhost", timeout=timeout_sec)
        conn.request("GET", "/health")
        resp = conn.getresponse()
        if resp.status != 200:
            return False, None
        data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("status") == "ok":
            return True, data
        return False, None
    except Exception:
        return False, None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def run_doctor_checks(
    workspace: Path,
    config_dir: Optional[Path] = None,
    typesafe_key_file: Optional[Path] = None,
    gh_bin: Optional[str] = None,
    xcrun_bin: Optional[str] = None,
    adb_bin: Optional[str] = None,
    harness_root: Optional[Path] = None,
    env_key_present: Optional[bool] = None,
    scrub_env: bool = True,
    probe_daemon: bool = True,
) -> dict[str, Any]:
    """Run all environment, plugin, MCP, zero-secret-leakage key, LSP, mobile, and daemon checks."""
    cfg_dir = config_dir or Path(os.environ.get("HARNESS_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
    key_file = typesafe_key_file or Path(os.environ.get("HARNESS_TYPESAFE_KEY_FILE") or (Path.home() / ".config" / "typesafe" / "key"))
    gh_cmd = gh_bin or os.environ.get("HARNESS_GH_BIN") or "gh"
    xcrun_cmd = xcrun_bin or os.environ.get("HARNESS_XCRUN_BIN") or "xcrun"
    adb_cmd = adb_bin or os.environ.get("HARNESS_ADB_BIN") or "adb"
    h_root = harness_root or PLUGIN_ROOT

    raw_env_key = os.environ.get("TYPESAFE_API_KEY", "").strip()
    has_env_key = bool(raw_env_key) and not (raw_env_key.startswith("<") and raw_env_key.endswith(">"))
    if env_key_present is not None:
        has_env_key = has_env_key or bool(env_key_present)
    del raw_env_key
    if scrub_env and "TYPESAFE_API_KEY" in os.environ:
        os.environ["TYPESAFE_API_KEY"] = ""

    checks: list[dict[str, Any]] = []

    def add_check(
        name: str,
        group: str,
        status: str,
        message: str,
        fix: Optional[str] = None,
        extra: Optional[dict[str, Any]] = None,
    ) -> None:
        if fix:
            fix_clean = fix.strip()
            fix = fix_clean if fix_clean.startswith("Fix:") else f"Fix: {fix_clean}"
        c: dict[str, Any] = {
            "name": name,
            "group": group,
            "status": status,
            "message": message,
            "fix": fix,
        }
        if extra:
            c.update(extra)
        checks.append(c)

    def _safe_cmd_run(cmd: list[str], timeout_sec: float = 10.0) -> Optional[subprocess.CompletedProcess[str]]:
        try:
            return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_sec)
        except Exception:
            return None

    # 1. CLI Tools & GitHub Auth
    if shutil.which("git"):
        res = _safe_cmd_run(["git", "--version"])
        add_check("git", "cli", "OK" if res else "FAIL", res.stdout.strip() if res else "git --version timed out")
    else:
        add_check("git", "cli", "FAIL", "git is not installed", "brew install git")

    if shutil.which("jq"):
        res = _safe_cmd_run(["jq", "--version"])
        add_check("jq", "cli", "OK" if res else "FAIL", f"jq {res.stdout.strip()}" if res else "jq --version timed out")
    else:
        add_check("jq", "cli", "FAIL", "jq is not installed", "brew install jq")

    node_path = shutil.which("node")
    if node_path:
        res = _safe_cmd_run([node_path, "-v"])
        v = res.stdout.strip() if res else ""
        try:
            major = int(v.lstrip("v").split(".")[0])
            if major >= 20:
                add_check("node", "cli", "OK", f"Node.js {v} (>= 20)")
            else:
                add_check("node", "cli", "FAIL", f"Node.js version {v} is older than required 20", "brew install node")
        except Exception:
            add_check("node", "cli", "FAIL", f"Could not parse Node.js version from {v}", "brew install node")
    else:
        add_check("node", "cli", "FAIL", "node is not installed", "brew install node")

    if shutil.which("python3"):
        res = _safe_cmd_run(["python3", "--version"])
        add_check("python3", "cli", "OK" if res else "FAIL", res.stdout.strip() if res else "python3 --version timed out")
    else:
        add_check("python3", "cli", "FAIL", "python3 is not installed", "brew install python")

    if shutil.which("uv"):
        res = _safe_cmd_run(["uv", "--version"])
        add_check("uv", "cli", "OK" if res else "FAIL", res.stdout.strip() if res else "uv --version timed out")
    else:
        add_check("uv", "cli", "FAIL", "uv is not installed", "curl -LsSf https://astral.sh/uv/install.sh | sh")

    gh_path = shutil.which(gh_cmd) or (gh_cmd if os.path.isabs(gh_cmd) and os.path.isfile(gh_cmd) else None)
    if gh_path:
        res = _safe_cmd_run([gh_path, "auth", "status"])
        if res is not None and res.returncode == 0:
            add_check("gh_auth", "cli", "OK", "GitHub CLI authenticated")
        else:
            add_check("gh_auth", "cli", "FAIL", "GitHub CLI not authenticated", "gh auth login")
    else:
        add_check("gh_auth", "cli", "FAIL", f"GitHub CLI ({gh_cmd}) not installed", "brew install gh")

    # 2. Plugin Dependencies
    def _plugin_entry_allows(plugin_name: str, include_only: Any, exclude: Any) -> bool:
        def _pat_match(pat: str, target: str) -> bool:
            if pat == target:
                return True
            try:
                return bool(re.fullmatch(pat, target))
            except re.error:
                return False

        if isinstance(include_only, list) and include_only:
            if not any(isinstance(p, str) and _pat_match(p, plugin_name) for p in include_only):
                return False
        if isinstance(exclude, list):
            if any(isinstance(p, str) and _pat_match(p, plugin_name) for p in exclude):
                return False
        return True

    def check_plugin(name: str) -> bool:
        if (cfg_dir / "plugins" / name).is_dir() or (workspace / ".agents" / "plugins" / name).is_dir():
            return True
        for base in (cfg_dir, workspace / ".agents"):
            for fn in ("plugins.json", "config.json"):
                fp = base / fn
                if fp.is_file():
                    try:
                        data = json.loads(fp.read_text(errors="replace"))
                        if isinstance(data, dict):
                            plugins_val = data.get("plugins")
                            if isinstance(plugins_val, dict) and name in plugins_val:
                                return True
                            if isinstance(plugins_val, list):
                                for p in plugins_val:
                                    if (isinstance(p, dict) and p.get("name") == name) or p == name:
                                        return True
                            entries_val = data.get("entries")
                            if isinstance(entries_val, list):
                                for entry in entries_val:
                                    if not isinstance(entry, dict):
                                        continue
                                    raw_path = entry.get("path")
                                    if not isinstance(raw_path, str) or not raw_path.strip():
                                        continue
                                    if not _plugin_entry_allows(name, entry.get("include_only"), entry.get("exclude")):
                                        continue
                                    expanded_p = os.path.expanduser(raw_path.strip())
                                    if os.path.isabs(expanded_p):
                                        cand_dirs = [Path(expanded_p)]
                                    else:
                                        cand_dirs = [base.parent / expanded_p, base / expanded_p, workspace / expanded_p]
                                    for cdir in cand_dirs:
                                        if (cdir / name).is_dir() or (cdir.name == name and cdir.is_dir()):
                                            return True
                        elif isinstance(data, list) and name in data:
                            return True
                    except Exception:
                        pass
        return False

    plugins_to_check = [
        ("superpowers", "superpowers framework plugin", "git clone https://github.com/obra/superpowers.git ~/.gemini/config/plugins/superpowers"),
        ("firebase", "firebase marketplace plugin", "agy plugin install firebase"),
        ("postman", "postman marketplace plugin", "agy plugin install postman"),
        ("chrome-devtools-plugin", "chrome-devtools-plugin marketplace plugin", "agy plugin install chrome-devtools-plugin"),
    ]
    for p_name, p_desc, p_fix in plugins_to_check:
        if check_plugin(p_name):
            add_check(p_name, "plugins", "OK", f"Plugin {p_name} is installed")
        else:
            add_check(p_name, "plugins", "FAIL", f"Plugin {p_name} is missing ({p_desc})", f"Fix: {p_fix}")

    # 2b. Subagent frontmatter validation
    agent_dirs = [
        h_root / "agents",
        workspace / "agents",
        workspace / ".agents" / "agents",
    ]
    agent_dirs.extend(Path(p) for p in glob.glob(str(workspace / ".agents" / "plugins" / "*" / "agents")))
    agent_dirs.extend(Path(p) for p in glob.glob(str(cfg_dir / "plugins" / "*" / "agents")))

    seen_agent_files: set[str] = set()
    subagent_errors: list[str] = []
    checked_agent_count = 0

    for adir in agent_dirs:
        if not adir.is_dir():
            continue
        for fp in sorted(adir.glob("*.md")):
            real_fp = os.path.realpath(fp)
            if real_fp in seen_agent_files:
                continue
            seen_agent_files.add(real_fp)
            fm = _extract_yaml_frontmatter(fp)
            if fm is None:
                continue
            checked_agent_count += 1
            tools_list = _parse_frontmatter_tools(fm)
            if "call_mcp_tool" in tools_list:
                subagent_errors.append(f"{fp}: invalid builtin tool 'call_mcp_tool' in tools")
            if fp.name in AUDITOR_BASENAMES:
                if not re.search(r"^\s*inheritMcp:\s*true(?:\s+#.*)?\s*$", fm, re.MULTILINE):
                    subagent_errors.append(f"{fp}: missing 'inheritMcp: true' for MCP inheritance")

    if subagent_errors:
        add_check(
            "subagent_frontmatter",
            "plugins",
            "FAIL",
            "Invalid subagent frontmatter: " + "; ".join(subagent_errors),
            "Fix: Set inheritMcp: true and remove call_mcp_tool from tools: in agents/*.md frontmatter",
        )
    else:
        add_check(
            "subagent_frontmatter",
            "plugins",
            "OK",
            f"Validated {checked_agent_count} subagent definition(s) (inheritMcp: true, zero invalid call_mcp_tool)",
        )

    # 3. 8 Mandatory Global MCP Servers
    mcp_file = cfg_dir / "mcp_config.json"
    mcp_servers: dict[str, Any] = {}
    if mcp_file.is_file():
        try:
            mcp_data = json.loads(mcp_file.read_text(errors="replace"))
            if isinstance(mcp_data, dict) and isinstance(mcp_data.get("mcpServers"), dict):
                mcp_servers = mcp_data["mcpServers"]
        except Exception:
            pass

    mandatory_mcps = [
        ("jev", "Add jev to ~/.gemini/config/mcp_config.json with jev-mcp binary or command"),
        ("context7", "Add context7 to ~/.gemini/config/mcp_config.json: npx -y @upstash/context7-mcp"),
        ("csharp-lsp", "Add csharp-lsp to ~/.gemini/config/mcp_config.json"),
        ("typescript-lsp", "Add typescript-lsp to ~/.gemini/config/mcp_config.json"),
        ("playwright", "Add playwright to ~/.gemini/config/mcp_config.json: npx -y @playwright/mcp"),
        ("graphify", "Add graphify to ~/.gemini/config/mcp_config.json"),
        ("revenuecat", "Add revenuecat to ~/.gemini/config/mcp_config.json"),
        ("filesystem", "Add filesystem to ~/.gemini/config/mcp_config.json: npx -y @modelcontextprotocol/server-filesystem"),
    ]
    for mcp_name, mcp_fix in mandatory_mcps:
        if mcp_name in mcp_servers:
            add_check(mcp_name, "mcp", "OK", f"MCP server {mcp_name} configured")
        else:
            add_check(mcp_name, "mcp", "FAIL", f"Mandatory MCP server {mcp_name} missing from mcp_config.json", f"Fix: {mcp_fix}")

    # 4. Zero-Secret-Leakage TYPESAFE_API_KEY Readiness
    has_file_key = False
    if key_file.is_file():
        try:
            has_file_key = bool(key_file.read_text(errors="replace").strip())
        except Exception:
            pass

    has_mcp_key = False
    jev_cfg = mcp_servers.get("jev", {})
    if isinstance(jev_cfg, dict):
        jev_env = jev_cfg.get("env", {})
        if isinstance(jev_env, dict):
            raw_key_val = str(jev_env.get("TYPESAFE_API_KEY", "")).strip()
            if raw_key_val and not (raw_key_val.startswith("<") and raw_key_val.endswith(">")):
                has_mcp_key = True
            del raw_key_val
        cmd = str(jev_cfg.get("command", "")).strip()
        args_list = jev_cfg.get("args", [])
        all_cmd_str = f"{cmd} {' '.join(str(a) for a in args_list)}" if isinstance(args_list, list) else cmd
        is_custom_script = cmd.endswith(".sh") and os.path.isfile(os.path.expanduser(cmd))
        is_keychain = ("keychain" in all_cmd_str.lower()) or ("security find-generic-password" in all_cmd_str.lower())
        if is_custom_script or is_keychain:
            has_mcp_key = True

    key_present = has_env_key or has_file_key or has_mcp_key
    if key_present:
        add_check("typesafe_api_key", "security", "OK", "TYPESAFE_API_KEY is present", extra={"key_status": "present"})
    else:
        add_check(
            "typesafe_api_key",
            "security",
            "FAIL",
            "TYPESAFE_API_KEY is missing",
            fix='Fix: export TYPESAFE_API_KEY="<key>" or store in ~/.config/typesafe/key',
            extra={"key_status": "missing"},
        )

    # 5. LSP, Graphify & Platform-Sensitive Mobile Tools
    if shutil.which("csharp-ls"):
        add_check("csharp-ls", "lsp", "OK", "csharp-ls is installed")
    else:
        add_check("csharp-ls", "lsp", "WARN", "csharp-ls not found in PATH", "Fix: dotnet tool install -g csharp-ls")

    if shutil.which("csharp-lsp-mcp"):
        add_check("csharp-lsp-mcp", "lsp", "OK", "csharp-lsp-mcp is installed")
    else:
        add_check("csharp-lsp-mcp", "lsp", "WARN", "csharp-lsp-mcp not found in PATH", "Fix: npm install -g @alps/csharp-lsp-mcp")

    if shutil.which("graphify") or ("graphify" in mcp_servers):
        add_check("graphify", "lsp", "OK", "graphify is available")
    else:
        add_check("graphify", "lsp", "WARN", "graphify not found in PATH", "Fix: uv tool install graphifyy")

    has_ios, has_android = detect_mobile_workspace(workspace)

    xcrun_found = bool(shutil.which(xcrun_cmd) or (os.path.isabs(xcrun_cmd) and os.path.isfile(xcrun_cmd)))
    if has_ios:
        if xcrun_found:
            add_check("xcrun", "mobile", "OK", "xcrun available for iOS simulator")
        else:
            add_check("xcrun", "mobile", "FAIL", "xcrun missing in iOS workspace", "Fix: xcode-select --install")
    else:
        if xcrun_found:
            add_check("xcrun", "mobile", "OK", "xcrun available")
        else:
            add_check("xcrun", "mobile", "WARN", "xcrun missing (not an iOS workspace)")

    adb_found = bool(shutil.which(adb_cmd) or (os.path.isabs(adb_cmd) and os.path.isfile(adb_cmd)))
    if has_android:
        if adb_found:
            add_check("adb", "mobile", "OK", "adb available for Android emulator")
        else:
            add_check("adb", "mobile", "FAIL", "adb missing in Android workspace", "Fix: brew install android-platform-tools")
    else:
        if adb_found:
            add_check("adb", "mobile", "OK", "adb available")
        else:
            add_check("adb", "mobile", "WARN", "adb missing (not an Android workspace)")

    # 6. Active Workspace Health & Harness Daemon
    if is_harness_ignored(workspace):
        add_check("install_mode", "workspace", "INFO", ".harness-ignore active (harness disabled for this workspace)")
    elif (workspace / ".agents" / "plugins").is_dir() or (workspace / ".agents" / "plugins.json").is_file():
        add_check("install_mode", "workspace", "OK", "Project-level plugin installed")
    elif (cfg_dir / "plugins" / "alps-agy-harness").is_dir():
        add_check("install_mode", "workspace", "OK", "Global plugin active")
    else:
        add_check("install_mode", "workspace", "INFO", "Standalone workspace")

    git_dir = workspace / ".git"
    if git_dir.exists():
        res = _run_git(workspace, ["check-ignore", "-q", ".harness/"])
        is_git_ignored = res.returncode == 0
        if not is_git_ignored:
            for ef in (git_dir / "info" / "exclude", workspace / ".gitignore"):
                if ef.is_file():
                    try:
                        if ".harness/" in ef.read_text(errors="replace"):
                            is_git_ignored = True
                            break
                    except Exception:
                        pass
        if is_git_ignored:
            add_check("git_exclude", "workspace", "OK", ".harness/ is git-ignored")
        else:
            add_check("git_exclude", "workspace", "WARN", ".harness/ not ignored in git", "Fix: add .harness/ to .git/info/exclude")

        common_res = _run_git(workspace, ["rev-parse", "--git-common-dir"])
        if common_res.returncode == 0 and common_res.stdout.strip():
            raw_common = common_res.stdout.strip()
            common_dir = Path(raw_common) if os.path.isabs(raw_common) else (workspace / raw_common)
            try:
                common_dir = Path(os.path.realpath(str(common_dir)))
            except OSError:
                pass
            default_hooks_dir = common_dir / "hooks"
            hooks_cfg_res = _run_git(workspace, ["config", "--get", "core.hooksPath"])
            hooks_path_overridden = False
            if hooks_cfg_res.returncode == 0:
                raw_hooks_path = hooks_cfg_res.stdout.strip()
                if not raw_hooks_path:
                    hooks_path_overridden = True
                    add_check(
                        "git_hooks",
                        "workspace",
                        "FAIL",
                        "git core.hooksPath is set to empty string (disables all git hooks)",
                        "Fix: git config --unset core.hooksPath (or --global --unset core.hooksPath)",
                    )
                else:
                    expanded_hooks = os.path.expanduser(raw_hooks_path)
                    cfg_hooks_path = Path(expanded_hooks) if os.path.isabs(expanded_hooks) else (workspace / expanded_hooks)
                    try:
                        cfg_hooks_real = Path(os.path.realpath(str(cfg_hooks_path)))
                    except OSError:
                        cfg_hooks_real = cfg_hooks_path
                    try:
                        default_hooks_real = Path(os.path.realpath(str(default_hooks_dir)))
                    except OSError:
                        default_hooks_real = default_hooks_dir
                    if cfg_hooks_real != default_hooks_real:
                        hooks_path_overridden = True
                        add_check(
                            "git_hooks",
                            "workspace",
                            "FAIL",
                            f"git core.hooksPath overrides default hooks directory ({raw_hooks_path})",
                            "Fix: git config --unset core.hooksPath (or --global --unset core.hooksPath)",
                        )

            if not hooks_path_overridden:
                if default_hooks_dir.is_symlink():
                    add_check(
                        "git_hooks",
                        "workspace",
                        "WARN",
                        "Git hooks directory (.git/hooks) is a symlink (not managed by harness)",
                        "Fix: replace .git/hooks symlink with a regular directory or run scripts/hooks/session-start.sh",
                    )
                else:
                    ref_tx = default_hooks_dir / "reference-transaction"
                    if ref_tx.is_symlink():
                        add_check(
                            "git_hooks",
                            "workspace",
                            "WARN",
                            "Git reference-transaction hook is a symlink (not managed by harness)",
                            "Fix: replace symlink with a regular file or run scripts/hooks/session-start.sh",
                        )
                    elif not ref_tx.is_file():
                        add_check(
                            "git_hooks",
                            "workspace",
                            "WARN",
                            "Git reference-transaction hook not installed",
                            "Fix: run scripts/hooks/session-start.sh to install reference-transaction hook",
                        )
                    else:
                        read_failed = False
                        is_exec = False
                        hook_text = ""
                        try:
                            fd = os.open(str(ref_tx), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
                            try:
                                is_exec = bool(os.fstat(fd).st_mode & 0o100)
                                chunks: list[bytes] = []
                                while True:
                                    chunk = os.read(fd, 65536)
                                    if not chunk:
                                        break
                                    chunks.append(chunk)
                                hook_text = b"".join(chunks).decode("utf-8", errors="replace")
                            finally:
                                os.close(fd)
                        except OSError:
                            read_failed = True
                            add_check(
                                "git_hooks",
                                "workspace",
                                "WARN",
                                "Unable to read Git reference-transaction hook",
                                "Fix: verify file permissions or run scripts/hooks/session-start.sh",
                            )
                        if not read_failed:
                            if not is_exec:
                                add_check(
                                    "git_hooks",
                                    "workspace",
                                    "WARN",
                                    "Git reference-transaction hook is not executable",
                                    "Fix: chmod +x or run scripts/hooks/session-start.sh",
                                )
                            elif REFERENCE_TRANSACTION_START_MARKER in hook_text:
                                if not _is_reference_transaction_block_current(hook_text):
                                    add_check(
                                        "git_hooks",
                                        "workspace",
                                        "WARN",
                                        "Git reference-transaction hook is outdated",
                                        "Fix: run scripts/hooks/session-start.sh to update reference-transaction hook",
                                    )
                                elif _REFERENCE_TRANSACTION_USER_CHAIN_MARKER in hook_text:
                                    add_check(
                                        "git_hooks",
                                        "workspace",
                                        "INFO",
                                        "Git reference-transaction hook active (chained with existing user hook)",
                                    )
                                else:
                                    add_check("git_hooks", "workspace", "OK", "Git reference-transaction hook installed")
                            else:
                                add_check(
                                    "git_hooks",
                                    "workspace",
                                    "WARN",
                                    "Custom user reference-transaction hook present without harness chain marker",
                                    "Fix: chain or wrap with ALPS-AGY-HARNESS-REF-TX-START",
                                )
        else:
            add_check(
                "git_hooks",
                "workspace",
                "WARN",
                "Unable to resolve git common hooks directory",
                "Fix: run scripts/hooks/session-start.sh inside a valid git repository",
            )
    else:
        add_check("git_exclude", "workspace", "INFO", "Not a git repository")
        add_check("git_hooks", "workspace", "INFO", "Not a git repository")

    canon_docs = [
        workspace / "docs" / "canon" / "glossary.md",
        workspace / "docs" / "canon" / "flows.md",
        workspace / "docs" / "canon" / "lessons.md",
    ]
    if all(p.is_file() for p in canon_docs):
        add_check("canon_docs", "workspace", "OK", "docs/canon/{glossary,flows,lessons}.md present")
    else:
        add_check("canon_docs", "workspace", "WARN", "Target project canon uninitialized", "Fix: Create docs/canon/{glossary,flows,lessons}.md")

    if (workspace / "graphify-out" / "graph.json").is_file():
        add_check("graphify_graph", "workspace", "OK", "graphify-out/graph.json present")
    else:
        add_check("graphify_graph", "workspace", "WARN", "graphify-out/graph.json uninitialized", "Fix: run graphify on project root")

    if not is_harness_ignored(workspace):
        ui_ws = detect_ui_workspace(workspace)
        imp = detect_impeccable(workspace, config_dir=cfg_dir)
        surface_parts: list[str] = []
        if ui_ws["hasWebUi"]:
            surface_parts.append("Web")
        if ui_ws["hasNativeUi"]:
            surface_parts.append("Native")
        surface_label = "+".join(surface_parts) or "UI"
        if ui_ws["hasAnyUi"] and imp["installed"]:
            add_check(
                "impeccable_ui",
                "workspace",
                "OK",
                f"Impeccable UI gate active for {surface_label} surface",
            )
        elif ui_ws["hasAnyUi"] and not imp["installed"]:
            add_check(
                "impeccable_ui",
                "workspace",
                "WARN",
                "UI/Frontend surface detected without Impeccable installed (hard UI gate inactive until installed)",
                "Fix: npx impeccable install --scope=global",
            )
        elif imp["installed"]:
            add_check(
                "impeccable_ui",
                "workspace",
                "INFO",
                "Impeccable installed (dormant: no UI/Frontend surface detected in workspace)",
            )
        else:
            add_check(
                "impeccable_ui",
                "workspace",
                "INFO",
                "No UI/Frontend surface detected (Impeccable optional module dormant)",
            )

    # Sidecar daemon manifest & live socket check
    sidecar_dir = h_root / "sidecars" / "harness-daemon"
    sidecar_manifest = sidecar_dir / "sidecar.json"
    sidecar_script = sidecar_dir / "daemon.py"
    manifest_data = read_json_file(sidecar_manifest)
    if (
        isinstance(manifest_data, dict)
        and manifest_data.get("command") == "python3"
        and manifest_data.get("args") == ["daemon.py"]
        and manifest_data.get("restart_policy") == "always"
        and sidecar_script.is_file()
    ):
        if probe_daemon:
            alive, health = probe_daemon_health()
            if alive and health:
                add_check(
                    "harness_daemon",
                    "workspace",
                    "OK",
                    f"harness-daemon sidecar running (pid: {health.get('pid')}, activeWorkspaces: {health.get('activeWorkspaces')})",
                )
            else:
                add_check(
                    "harness_daemon",
                    "workspace",
                    "INFO",
                    "harness-daemon manifest valid (not running; cold fallback active)",
                )
        else:
            add_check("harness_daemon", "workspace", "OK", "harness-daemon sidecar active")
    else:
        add_check(
            "harness_daemon",
            "workspace",
            "FAIL",
            f"harness-daemon sidecar manifest or script invalid/missing at {sidecar_dir}",
            f"Fix: restore {sidecar_manifest} and {sidecar_script}",
        )

    total = len(checks)
    ok_count = sum(1 for c in checks if c["status"] == "OK")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")
    info_count = sum(1 for c in checks if c["status"] == "INFO")
    fail_count = sum(1 for c in checks if c["status"] == "FAIL")

    return {
        "healthy": fail_count == 0,
        "summary": {
            "total": total,
            "ok": ok_count,
            "warn": warn_count,
            "info": info_count,
            "fail": fail_count,
        },
        "checks": checks,
    }


def build_health_cache_summary(doctor_result: dict[str, Any]) -> dict[str, Any]:
    """Extract compact, zero-secret environment health summary for ``.harness/cache/health.json``."""
    checks = doctor_result.get("checks", [])
    failing = [
        {"name": c["name"], "message": c["message"], "fix": c.get("fix")}
        for c in checks
        if c.get("status") == "FAIL"
    ]
    warnings = [
        {"name": c["name"], "message": c["message"]}
        for c in checks
        if c.get("status") == "WARN"
    ]
    key_status = "missing"
    for c in checks:
        if c.get("name") == "typesafe_api_key":
            key_status = str(c.get("key_status") or "missing")
            break
    return {
        "schemaVersion": CACHE_SCHEMA_VERSION,
        "checkedAt": utc_now_iso(),
        "epoch": int(time.time()),
        "healthy": bool(doctor_result.get("healthy", False)),
        "summary": doctor_result.get("summary", {}),
        "failingChecks": failing,
        "warningChecks": warnings,
        "keyStatus": key_status,
    }


def format_doctor_text(doctor_result: dict[str, Any], workspace: Path, config_dir: Path) -> str:
    """Format doctor diagnostic checks into the standard human-readable report."""
    group_labels = {
        "cli": "1. CLI Tools & GitHub Authentication",
        "plugins": "2. Plugin Dependencies",
        "mcp": "3. Mandatory Global MCP Servers",
        "security": "4. Zero-Secret TYPESAFE_API_KEY Readiness",
        "lsp": "5. LSP & Graphify Tools",
        "mobile": "6. Mobile Platform Tools",
        "workspace": "7. Active Workspace Health",
    }
    sym_map = {"OK": "[OK]  ", "WARN": "[WARN]", "INFO": "[INFO]", "FAIL": "[FAIL]"}
    lines: list[str] = [
        "==================================================",
        " Alps AGY Harness - Environment & Setup Doctor",
        "==================================================",
        f"Workspace:  {workspace}",
        f"Config Dir: {config_dir}",
        "",
    ]
    current_group: Optional[str] = None
    for c in doctor_result.get("checks", []):
        g = str(c.get("group", ""))
        if g != current_group:
            current_group = g
            lines.append(f"\n--- {group_labels.get(g, g.upper())} ---")
        lines.append(f"  {sym_map.get(c.get('status', ''), '[????]')} {c.get('name')}: {c.get('message')}")
        fix = c.get("fix")
        if fix:
            fix_str = fix if str(fix).startswith("Fix:") else f"Fix: {fix}"
            lines.append(f"         {fix_str}")

    s = doctor_result.get("summary", {})
    lines.append("\n==================================================")
    lines.append(
        f"Summary: {s.get('total', 0)} checks ({s.get('ok', 0)} OK, {s.get('warn', 0)} WARN, {s.get('info', 0)} INFO, {s.get('fail', 0)} FAIL)"
    )
    if doctor_result.get("healthy"):
        lines.append("✅ Result: ALL MANDATORY CHECKS HEALTHY")
    else:
        lines.append("❌ Result: ACTION REQUIRED — MANDATORY CHECKS FAILED")
    lines.append("==================================================")
    return "\n".join(lines)


def _load_fresh_cache_json(workspace: Path, filename: str, max_age_sec: Optional[int] = None) -> Optional[dict[str, Any]]:
    """Read ``.harness/cache/<filename>`` if present and within optional file mtime age."""
    path = workspace / ".harness" / "cache" / filename
    if not path.is_file():
        return None
    if max_age_sec is not None:
        try:
            age = time.time() - path.stat().st_mtime
            if age > max_age_sec:
                return None
        except OSError:
            return None
    return read_json_file(path)


def build_session_start_payload(
    workspace: Path,
    hook_input: dict[str, Any],
    missing_bins: Optional[list[str]] = None,
    health_cache: Optional[dict[str, Any]] = None,
    tree_state: Optional[dict[str, Any]] = None,
    graphify_status: Optional[dict[str, Any]] = None,
    mobile_crashes: Optional[dict[str, Any]] = None,
    max_crash_age_sec: Optional[int] = None,
) -> dict[str, Any]:
    """Build SessionStart ``injectSteps`` JSON payload enriched with fresh background cache telemetry."""
    if is_harness_ignored(workspace):
        return {}

    try:
        ensure_reference_transaction_hook(workspace)
    except OSError:
        pass

    branch = get_branch_name(workspace)
    parent_model = str(hook_input.get("modelName") or "")
    parent_family = classify_parent_model(parent_model)
    parent_model_display = parent_model or "unspecified"

    canon_glossary = "present" if (workspace / "docs" / "canon" / "glossary.md").is_file() else "missing"
    canon_flows = "present" if (workspace / "docs" / "canon" / "flows.md").is_file() else "missing"
    canon_lessons = "present" if (workspace / "docs" / "canon" / "lessons.md").is_file() else "missing"
    graphify_present = "present" if (workspace / "graphify-out" / "graph.json").is_file() else "missing"
    ui_ws = detect_ui_workspace(workspace)
    imp = detect_impeccable(workspace)
    if ui_ws["hasAnyUi"] and imp["installed"]:
        ui_gate_line = "- Impeccable UI Gate: active (ui-pass.json hard gate enforced when UI files change; run with DO_NOT_TRACK=1 IMPECCABLE_LIVE_COPY_AGENT=chat)"
    elif ui_ws["hasAnyUi"]:
        ui_gate_line = "- Impeccable UI Gate: advisory (UI/Frontend surface detected without Impeccable installed)"
    else:
        ui_gate_line = "- Impeccable UI Gate: dormant (no UI/Frontend surface detected)"

    if missing_bins is None:
        raw_bins = os.environ.get("HARNESS_CHECK_BINS", "gh jq")
        missing_bins = [b for b in raw_bins.split() if b and not shutil.which(b)]

    lines = [
        "[Alps AGY Harness - Active Session Context]",
        f"- Active Git Branch: {branch}",
        f"- Active Session Model: {parent_model_display} (family: {parent_family})",
        "- Canon Status:",
        f"  - glossary.md: {canon_glossary}",
        f"  - flows.md: {canon_flows}",
        f"  - lessons.md: {canon_lessons}",
        f"- Graphify Status: {graphify_present} (graphify-out/graph.json)",
        ui_gate_line,
        "- Protocols:",
        "  - Use jev_classify, jev_check, and jev_ask for intent, architecture trade-offs, and verification.",
        "  - Parent-aware Gemini 4 / Orchestrator subagent & workflow routing is enforced by pre-subagent-guard.sh (keeps Neon/Carbon/Opus audits on inherit; escalates Orchestrator/Hydrogen/Sonnet/frontier_low audits to frontier pro).",
        "  - Wrap high-output shell commands with scripts/run-quiet.sh.",
        "  - All documentation must conclude with a ## Teknik Terimler Sözlüğü or ## Technical Glossary section.",
    ]

    if is_deprecated_parent_model(parent_model):
        lines.append(
            f"[MODEL DEPRECATION WARNING] Active model '{parent_model_display}' retires on 2026-11-30. "
            "Migrate to Gemini 4 Neon, Gemini 4 Carbon, Gemini 4 Hydrogen, Claude 5.5, or Orchestrator (Neon/Carbon)."
        )

    live_head = get_head_oid(workspace)
    if branch in ("main", "master") and live_head != "UNBORN":
        lines.append(
            f"[BRANCH GUARD] Active branch is '{branch}' (protected). "
            "Create or switch to a feature branch/worktree (e.g. git checkout -b feat/<topic>) before modifying source files."
        )
    elif branch == "HEAD" and live_head != "UNBORN":
        lines.append(
            "[DETACHED HEAD] Repository is in detached HEAD state. "
            "Before editing source files, create or switch to a named feature branch (git checkout -b feat/<topic>)."
        )

    if missing_bins:
        lines.append(
            f"[WARNING] Missing required tool(s): {' '.join(missing_bins)}. Run scripts/harness-doctor.sh to diagnose and resolve environment prerequisites."
        )

    # Read fallback disk caches if caller did not supply pre-loaded dictionaries
    if health_cache is None:
        health_cache = _load_fresh_cache_json(workspace, "health.json", max_age_sec=DEFAULT_HEALTH_READ_MAX_AGE_SEC)
    if tree_state is None:
        tree_state = _load_fresh_cache_json(workspace, "tree-state.json")
    if graphify_status is None:
        graphify_status = _load_fresh_cache_json(workspace, "graphify-status.json")
    if mobile_crashes is None:
        mobile_crashes = _load_fresh_cache_json(workspace, "mobile-crashes.json")

    if isinstance(health_cache, dict) and not health_cache.get("healthy", True):
        epoch = health_cache.get("epoch")
        is_fresh = not isinstance(epoch, (int, float)) or (time.time() - epoch) <= DEFAULT_HEALTH_READ_MAX_AGE_SEC
        if is_fresh:
            failing = health_cache.get("failingChecks") or []
            names = ", ".join(str(c.get("name")) for c in failing if isinstance(c, dict) and c.get("name"))
            if names:
                lines.append(
                    f"[DAEMON HEALTH WARNING] Cached harness-doctor failures detected ({names}). Run scripts/harness-doctor.sh for exact Fix commands."
                )

    if ui_ws["hasAnyUi"] and not imp["installed"]:
        lines.append(
            "[UI ADVISORY] UI/Frontend surface detected without Impeccable installed. "
            "Run 'npx impeccable install --scope=global' to enable deterministic UI anti-pattern/slop gating."
        )

    if isinstance(tree_state, dict) and tree_state.get("headOid") == live_head:
        active_track = str(tree_state.get("track") or "")
        if active_track != "quick_fix":
            stale_stamps: list[str] = []
            if tree_state.get("prReviewStampStatus") == "stale":
                stale_stamps.append("pr-review-pass")
            if tree_state.get("uiStampStatus") == "stale" and requires_ui_stamp(workspace)[0]:
                stale_stamps.append("ui-pass")
            if stale_stamps:
                lines.append(
                    f"[DAEMON STAMP NOTICE] Stale PR stamp(s) for current HEAD ({', '.join(stale_stamps)}). Re-run pre-pr-readiness audits before gh pr create."
                )
        if tree_state.get("prePrCircuitBreakerTripped"):
            lines.append(
                "[PRE-PR CIRCUIT BREAKER] Pre-PR review circuit breaker is tripped (2 rounds or 3 consecutive errors reached). "
                "Stop automatic loops, present remaining findings to the user, and await explicit approval before override or reset."
            )
        if tree_state.get("prAuditPending"):
            cur_conv = str(hook_input.get("conversationId") or "").strip()
            pending_conv = str(tree_state.get("prAuditConversationId") or "").strip()
            if not cur_conv or not pending_conv or cur_conv == pending_conv:
                lines.append("[DAEMON PR NOTICE] Post-PR audit is still pending (pr-audit-pending.json active); run review-pr.")

    if isinstance(graphify_status, dict):
        g_state = str(graphify_status.get("state") or "")
        if g_state in ("queued", "running"):
            lines.append(f"[DAEMON GRAPHIFY] Background graphify update is currently {g_state}.")
        elif g_state == "failed":
            lines.append(
                f"[DAEMON GRAPHIFY WARNING] Last background graphify update failed (exit: {graphify_status.get('exitCode')}); see .harness/logs/graphify-hook.log."
            )

    crash_age_limit = (
        max_crash_age_sec
        if max_crash_age_sec is not None
        else int(os.environ.get("HARNESS_MOBILE_CRASH_MAX_AGE_SEC", str(DEFAULT_MOBILE_CRASH_MAX_AGE_SEC)))
    )
    if isinstance(mobile_crashes, dict) and mobile_crashes.get("latestMtimeNs"):
        try:
            age_sec = time.time() - (int(mobile_crashes["latestMtimeNs"]) / 1_000_000_000.0)
            if 0 <= age_sec <= crash_age_limit or age_sec < 0:
                report_name = str(mobile_crashes.get("latestReportName") or "crash.ips")
                summary_preview = "; ".join(str(x) for x in (mobile_crashes.get("summaryLines") or [])[:4])
                lines.append(f"[DAEMON MOBILE CRASH] Recent iOS crash detected ({report_name}): {summary_preview}")
        except Exception:
            pass

    if _has_explicit_swarm_slash_command(str(hook_input.get("lastUserInput") or "")):
        lines.append(
            f"[SWARM UNSUPPORTED] {SWARM_UNSUPPORTED_REASON} Standart Faz 2 (jev_classify) iş akışı üzerinden ilerleyin."
        )

    return {"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(lines)}}]}


def _read_stdin_json() -> dict[str, Any]:
    """Read hook JSON payload from stdin, returning empty dict on TTY or invalid input."""
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _resolve_workspace_arg(explicit_ws: Optional[str], payload: dict[str, Any]) -> Path:
    """Resolve workspace path from CLI flag, hook payload workspacePaths[0], or cwd."""
    if explicit_ws:
        return Path(explicit_ws)
    ws_list = payload.get("workspacePaths")
    if isinstance(ws_list, list) and ws_list and isinstance(ws_list[0], str) and ws_list[0]:
        return Path(ws_list[0])
    return Path.cwd()


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entrypoint shared by fallback hook scripts and utilities."""
    import argparse

    parser = argparse.ArgumentParser(
        description="Alps AGY Harness shared deterministic core CLI.",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(
        dest="subcommand",
        required=True,
        parser_class=functools.partial(argparse.ArgumentParser, allow_abbrev=False),
    )

    p_seg = sub.add_parser("parse-segments")
    p_seg.add_argument("--cmd", default="")

    p_wt = sub.add_parser("validate-walkthrough")
    p_wt.add_argument("--wt-file", default="")
    p_wt.add_argument("--diff-file", default="")

    for hook_sub in (
        "eval-pre-command",
        "eval-pre-edit",
        "eval-post-command",
        "eval-session-start",
        "eval-pre-subagent",
        "eval-stop-gate",
    ):
        ph = sub.add_parser(hook_sub)
        ph.add_argument("--workspace", default="")

    p_disp = sub.add_parser("dispatch-register")
    p_disp.add_argument("--workspace", default=".")
    p_disp.add_argument("--role", required=True)
    p_disp.add_argument("--type", required=True, dest="type_name")
    p_disp.add_argument("--tier", required=True)
    p_disp.add_argument("--model", required=True)
    p_disp.add_argument("--effort", required=True)
    p_disp.add_argument("--conversation-id", default="")

    p_c7 = sub.add_parser("context7-register")
    p_c7.add_argument("--workspace", default=".")
    p_c7.add_argument("--package", required=True)
    p_c7.add_argument("--version", required=True)
    p_c7.add_argument("--source", required=True)

    p_ui = sub.add_parser("ui-stamp")
    p_ui.add_argument("--workspace", default=".")
    p_ui.add_argument("--verdict", required=True)
    p_ui.add_argument("--p0", type=int, default=0)
    p_ui.add_argument("--p1", type=int, default=0)
    p_ui.add_argument("--target", action="append", default=[])

    p_tdd = sub.add_parser("tdd-stamp")
    p_tdd.add_argument("--workspace", default=".")
    p_tdd.add_argument("--verdict", required=True)
    p_tdd.add_argument("--critical-gaps", type=int, default=0)
    p_tdd.add_argument("--important-gaps", type=int, default=0)
    p_tdd.add_argument("--provider", required=True)
    p_tdd.add_argument("--model", required=True)
    p_tdd.add_argument("--effort", default="")
    p_tdd.add_argument("--file", action="append", default=[])

    p_rev = sub.add_parser("external-review")
    p_rev.add_argument("--workspace", default=".")
    p_rev.add_argument("--kind", required=True)
    p_rev.add_argument("--provider", default="claude")
    p_rev.add_argument("--model", default="")
    p_rev.add_argument("--effort", default="")
    p_rev.add_argument("--target", action="append", default=[])
    p_rev.add_argument("--plan", default="")
    p_rev.add_argument("--allow-file", action="append", default=[], dest="allow_files")
    p_rev.add_argument("--reset-rounds", action="store_true")
    p_rev.add_argument("--auto-stamp", action="store_true")

    p_track = sub.add_parser("track-register")
    p_track.add_argument("--workspace", default=".")
    p_track.add_argument("--class", required=True, dest="track_class")
    p_track.add_argument("--confidence", default=None)

    p_pr_rev = sub.add_parser("pr-review-stamp")
    p_pr_rev.add_argument("--workspace", default=".")
    p_pr_rev.add_argument("--verdict", required=True)
    p_pr_rev.add_argument("--critical", type=int, required=True)
    p_pr_rev.add_argument("--important", type=int, required=True)
    p_pr_rev.add_argument("--provider", required=True)
    p_pr_rev.add_argument("--model", required=True)
    p_pr_rev.add_argument("--effort", default="")
    p_pr_rev.add_argument("--plan", default="")
    p_pr_rev.add_argument("--allow-file", action="append", default=[], dest="allow_files")
    p_pr_rev.add_argument("--round", type=int, default=1, dest="round_num")
    p_pr_rev.add_argument("--circuit-breaker-override", action="store_true")
    p_pr_rev.add_argument("--reason", default="", dest="override_reason")

    p_pr_reset = sub.add_parser("pr-review-reset")
    p_pr_reset.add_argument("--workspace", default=".")

    p_vpr = sub.add_parser("verify-pr-stamps")
    p_vpr.add_argument("--workspace", default=".")

    p_sec_sha = sub.add_parser("security-tree-sha")
    p_sec_sha.add_argument("--workspace", default=".")

    p_sec_stamp = sub.add_parser("security-stamp")
    p_sec_stamp.add_argument("--workspace", default=".")
    p_sec_stamp.add_argument("--verdict", required=True)
    p_sec_stamp.add_argument("--critical", type=int, required=True)
    p_sec_stamp.add_argument("--important", type=int, required=True)
    p_sec_stamp.add_argument("--audited-head", default="")

    p_sec_scope = sub.add_parser("security-scope")
    p_sec_scope.add_argument("--workspace", default=".")

    p_clear_pr = sub.add_parser("clear-pr-audit")
    p_clear_pr.add_argument("--workspace", default=".")

    p_doc = sub.add_parser("doctor")
    p_doc.add_argument("--workspace", default=".")
    p_doc.add_argument("--json", action="store_true")

    p_ios = sub.add_parser("parse-ios-crash")
    p_ios.add_argument("--diag-dir", required=True)
    p_ios.add_argument("--bundle-id", default="")

    args = parser.parse_args(argv)

    if args.subcommand == "parse-segments":
        cmd_str = args.cmd if args.cmd else ("" if sys.stdin.isatty() else sys.stdin.read())
        print(json.dumps(parse_command_segments(cmd_str)))
        return 0

    if args.subcommand == "validate-walkthrough":
        wt_text = Path(args.wt_file).read_text(encoding="utf-8", errors="ignore") if args.wt_file else os.environ.get("WT_TEXT", "")
        diff_raw = Path(args.diff_file).read_text(encoding="utf-8", errors="ignore") if args.diff_file else os.environ.get("DIFF_FILES_RAW", "")
        ok, err = validate_walkthrough(wt_text, diff_raw.splitlines())
        if not ok:
            print(err)
            return 1
        return 0

    if args.subcommand == "eval-pre-edit":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(evaluate_pre_edit(ws, payload)))
        return 0

    if args.subcommand == "eval-pre-command":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(evaluate_pre_command(ws, payload)))
        return 0

    if args.subcommand == "eval-post-command":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(evaluate_post_command(ws, payload)))
        return 0

    if args.subcommand == "eval-session-start":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(build_session_start_payload(ws, payload)))
        return 0

    if args.subcommand == "eval-pre-subagent":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(evaluate_pre_subagent(ws, payload), ensure_ascii=False))
        return 0

    if args.subcommand == "eval-stop-gate":
        payload = _read_stdin_json()
        ws = _resolve_workspace_arg(args.workspace or None, payload)
        print(json.dumps(evaluate_stop_gate(ws, payload), ensure_ascii=False))
        return 0

    if args.subcommand == "dispatch-register":
        dispatch_register(
            Path(args.workspace),
            role=args.role,
            type_name=args.type_name,
            tier=args.tier,
            model=args.model,
            effort=args.effort,
            conversation_id=args.conversation_id,
        )
        return 0

    if args.subcommand == "context7-register":
        context7_register(
            Path(args.workspace),
            pkg=args.package,
            ver=args.version,
            src=args.source,
        )
        return 0

    if args.subcommand == "ui-stamp":
        ok, err, rc = ui_stamp_register(
            Path(args.workspace),
            verdict=args.verdict,
            p0=args.p0,
            p1=args.p1,
            explicit_targets=args.target or None,
        )
        if not ok:
            print(err, file=sys.stderr)
            return rc
        return 0

    if args.subcommand == "tdd-stamp":
        ok, err, rc = tdd_stamp_register(
            Path(args.workspace),
            verdict=args.verdict,
            critical_gaps=args.critical_gaps,
            important_gaps=args.important_gaps,
            provider=args.provider,
            model=args.model,
            effort=args.effort,
            explicit_files=args.file or None,
        )
        if not ok:
            print(err, file=sys.stderr)
            return rc
        return 0

    if args.subcommand == "external-review":
        res, rc = run_external_review(
            Path(args.workspace),
            kind=args.kind,
            provider=args.provider,
            model=args.model,
            effort=args.effort,
            targets=args.target or None,
            auto_stamp=args.auto_stamp,
            plan=args.plan,
            allowed_files=args.allow_files or None,
            reset_rounds=args.reset_rounds,
        )
        print(json.dumps(res, ensure_ascii=False))
        return rc

    if args.subcommand == "track-register":
        conf_val: Optional[float] = None
        if args.confidence is not None and str(args.confidence).strip() != "":
            try:
                conf_val = float(str(args.confidence).strip())
            except ValueError:
                print(
                    f"Error: track --confidence must be a finite number in [0.0, 1.0] (got '{args.confidence}')",
                    file=sys.stderr,
                )
                return 1
        ok, err, rc = track_register(
            Path(args.workspace),
            track_class=args.track_class,
            confidence=conf_val,
        )
        if not ok:
            print(err, file=sys.stderr)
            return rc
        return 0

    if args.subcommand == "pr-review-stamp":
        ok, err, rc = pr_review_stamp_register(
            Path(args.workspace),
            verdict=args.verdict,
            critical=args.critical,
            important=args.important,
            provider=args.provider,
            model=args.model,
            effort=args.effort,
            plan=args.plan,
            allowed_files=args.allow_files or None,
            round_num=args.round_num,
            circuit_breaker_override=args.circuit_breaker_override,
            override_reason=args.override_reason,
        )
        if not ok:
            print(err, file=sys.stderr)
            return rc
        return 0

    if args.subcommand == "pr-review-reset":
        reset_res = reset_pre_pr_rounds(Path(args.workspace))
        print(json.dumps(reset_res, ensure_ascii=False))
        return 0

    if args.subcommand == "verify-pr-stamps":
        ok, err = verify_pr_stamps(Path(args.workspace))
        if not ok:
            print(err, file=sys.stderr)
            return 1
        return 0

    if args.subcommand == "security-tree-sha":
        print(compute_security_tree_sha(Path(args.workspace)))
        return 0

    if args.subcommand == "security-stamp":
        ok, err, rc = security_stamp_register(
            Path(args.workspace),
            verdict=args.verdict,
            critical=args.critical,
            important=args.important,
            audited_head=args.audited_head,
        )
        if not ok:
            print(err, file=sys.stderr)
            return rc
        return 0

    if args.subcommand == "security-scope":
        scope_res = compute_security_audit_scope(Path(args.workspace))
        print(json.dumps(scope_res, ensure_ascii=False))
        return 1 if scope_res.get("diffError") else 0

    if args.subcommand == "clear-pr-audit":
        clear_pr_audit(Path(args.workspace))
        return 0

    if args.subcommand == "doctor":
        ws = Path(args.workspace)
        cfg_dir = Path(os.environ.get("HARNESS_CONFIG_DIR") or (Path.home() / ".gemini" / "config"))
        res = run_doctor_checks(ws, config_dir=cfg_dir)
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            print(format_doctor_text(res, ws, cfg_dir))
        return 0 if res.get("healthy") else 1

    if args.subcommand == "parse-ios-crash":
        res = parse_ios_crash_report(Path(args.diag_dir), bundle_id=args.bundle_id, allow_unmatched_fallback=True)
        for line in res.get("lines", []):
            print(line)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
