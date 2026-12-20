"""Git worktree resolution, cryptographic tree SHAs, AGENTS.md splitter, reference-transaction lock, and telemetry."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
from typing import Any, Callable, Iterator, Mapping, Optional, Union

from harness_lib import (
    HARNESS_EVOLVED_END,
    HARNESS_EVOLVED_START,
    HarnessContext,
    PROTECTED_BRANCHES,
    close_lifecycle,
    config as config_mod,
    validate_metric_payload,
)

HEX_OID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
SECURITY_TREE_EXCLUDED_PREFIXES: tuple[str, ...] = (
    "tests/",
    "docs/superpowers/",
    "docs/walkthroughs/",
    "docs/canon/",
)
SECURITY_TREE_EXCLUDED_FILES: frozenset[str] = frozenset(("docs/parking-lot.md", "README.md", "AGENTS.md"))

REF_TX_START_MARKER = "# >>> ALPS-AGY-HARNESS-REF-TX-START"
REF_TX_END_MARKER = "# <<< ALPS-AGY-HARNESS-REF-TX-END"
REF_TX_CHAIN_MARKER = "# ALPS-AGY-HARNESS-USER-CHAIN"


@dataclass
class AgentsMdSplit:
    """Parsed structure and integrity digest of a project root AGENTS.md file."""

    user_section: str
    evolved_block: str
    evolved_inner: str
    evolved_sha256: str
    evolved_bytes: int
    has_markers: bool
    marker_valid: bool
    error: str = ""


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as ISO-8601 seconds with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    normalized = text.replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_rounds_state_sha256(rounds_data: Mapping[str, Any]) -> str:
    """Compute tamper-detection SHA-256 over review-rounds-<kind>.json excluding roundsStateSha256."""
    filtered = {k: v for k, v in rounds_data.items() if k != "roundsStateSha256"}
    canonical = json.dumps(filtered, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_text(canonical)


@contextlib.contextmanager
def locked_state_file(state_dir: Path, lock_name: str) -> Iterator[None]:
    """Acquire an exclusive fcntl.flock advisory lock strictly inside project state_dir."""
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


def atomic_write_text(target_path: Path, content: str, mode: Optional[int] = None) -> Path:
    """Atomically write text using a sibling temp file in target_path.parent (never /tmp)."""
    parent = target_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path = parent / f".{target_path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
    return target_path


def atomic_write_json(target_dir: Path, filename: str, data: Any) -> Path:
    """Atomically serialize JSON into target_dir/filename without touching /tmp."""
    rendered = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2)
    if not rendered.endswith("\n"):
        rendered += "\n"
    return atomic_write_text(target_dir / filename, rendered)


def read_json_file(path: Path) -> Optional[dict[str, Any]]:
    """Safely parse a JSON object from path, returning None when missing or malformed."""
    try:
        if not path.is_file():
            return None
        parsed = json.loads(path.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def iter_project_files_safe(root: Path) -> Iterator[Path]:
    """Walk root with followlinks=False so self-hosting plugin symlinks never recurse."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [
            d
            for d in sorted(dirnames)
            if d not in (".git", ".harness", ".worktrees", "__pycache__", "node_modules")
            and not os.path.islink(os.path.join(dirpath, d))
        ]
        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if not fpath.is_symlink():
                yield fpath


def run_git(
    workspace: Path,
    args: list[str],
    stdin_data: Optional[str] = None,
    timeout_sec: int = 15,
) -> subprocess.CompletedProcess[str]:
    """Run a bounded git subprocess scoped to workspace."""
    cmd = ["git", "-C", str(workspace), *args]
    try:
        return subprocess.run(
            cmd,
            input=stdin_data,
            capture_output=True,
            text=True,
            timeout=max(1, timeout_sec),
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args=cmd, returncode=124, stdout="", stderr="git timed out")


def _nearest_existing_dir(path: Path) -> Optional[Path]:
    cur = path
    while True:
        try:
            if cur.is_dir():
                return cur
        except OSError:
            pass
        if cur.parent == cur:
            return None
        cur = cur.parent


def _has_git_marker_in_ancestors(start_dir: Path) -> bool:
    cur = start_dir.resolve()
    while True:
        try:
            if (cur / ".git").exists():
                return True
        except OSError:
            pass
        if cur.parent == cur:
            return False
        cur = cur.parent


def resolve_git_roots(path: Union[str, Path]) -> tuple[Optional[Path], Optional[Path], Optional[Path]]:
    """Resolve (worktree_toplevel, main_project_root, git_common_dir) for path."""
    existing = _nearest_existing_dir(Path(path))
    if existing is None or not _has_git_marker_in_ancestors(existing):
        return None, None, None
    real_existing = existing.resolve()
    res = run_git(real_existing, ["rev-parse", "--show-toplevel", "--git-common-dir"])
    if res.returncode != 0:
        return None, None, None
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None, None, None
    wt_top = (
        Path(lines[0]).resolve()
        if os.path.isabs(lines[0])
        else (real_existing / lines[0]).resolve()
    )
    common_dir = (
        Path(lines[1]).resolve()
        if os.path.isabs(lines[1])
        else (real_existing / lines[1]).resolve()
    )
    if common_dir.name == ".git":
        main_root = common_dir.parent.resolve()
    else:
        wt_list = run_git(real_existing, ["worktree", "list", "--porcelain"])
        main_root = wt_top
        if wt_list.returncode == 0:
            for ln in wt_list.stdout.splitlines():
                if ln.startswith("worktree "):
                    main_root = Path(ln[len("worktree ") :].strip()).resolve()
                    break
    return wt_top, main_root, common_dir


def slugify_branch(branch: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", branch).strip("-")
    return slug or "default"


def get_branch_name(workspace: Path) -> str:
    res = run_git(workspace, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = res.stdout.strip() if res.returncode == 0 else ""
    return branch or "HEAD"


def get_branch_slug(workspace: Path, branch: Optional[str] = None) -> str:
    active = branch if branch is not None else get_branch_name(workspace)
    if active and active != "HEAD":
        return slugify_branch(active)

    gd_res = run_git(workspace, ["rev-parse", "--git-dir", "--git-common-dir"])
    if gd_res.returncode == 0:
        lines = [ln.strip() for ln in gd_res.stdout.splitlines() if ln.strip()]
        if len(lines) >= 2:
            gd_abs = Path(lines[0]).resolve() if os.path.isabs(lines[0]) else (workspace / lines[0]).resolve()
            cd_abs = Path(lines[1]).resolve() if os.path.isabs(lines[1]) else (workspace / lines[1]).resolve()
            if gd_abs != cd_abs and gd_abs.parent.name == "worktrees" and gd_abs.name:
                return f"detached-wt-{slugify_branch(gd_abs.name)}"

    sha_res = run_git(workspace, ["rev-parse", "--short=7", "HEAD"])
    short_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""
    return f"detached-{short_sha}" if short_sha else "detached-unknown"


def get_head_oid(workspace: Path, ref: str = "HEAD") -> str:
    if not ref or ref.startswith("-"):
        return "UNBORN"
    res = run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
    oid = res.stdout.strip() if res.returncode == 0 else ""
    return oid if HEX_OID_RE.fullmatch(oid) else "UNBORN"


def resolve_base_branch(workspace: Path) -> str:
    for cand in (
        "refs/heads/main",
        "refs/heads/master",
        "refs/heads/trunk",
        "origin/main",
        "origin/master",
        "origin/trunk",
    ):
        res = run_git(workspace, ["rev-parse", "--verify", "--quiet", cand])
        if res.returncode == 0:
            return cand[len("refs/heads/") :] if cand.startswith("refs/heads/") else cand
    return ""


def is_security_tree_excluded(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    return norm.startswith(SECURITY_TREE_EXCLUDED_PREFIXES) or norm in SECURITY_TREE_EXCLUDED_FILES


def compute_code_tree_sha(workspace: Path, ref: str = "HEAD") -> str:
    """Compute deterministic git tree SHA excluding docs/walkthroughs/* and docs/parking-lot.md."""
    if get_head_oid(workspace, ref) == "UNBORN":
        return "UNBORN"
    ls_res = run_git(workspace, ["-c", "core.quotePath=true", "ls-tree", "-r", ref])
    if ls_res.returncode != 0:
        return "UNBORN"
    kept: list[str] = []
    for line in ls_res.stdout.splitlines(keepends=True):
        tab_idx = line.find("\t")
        if tab_idx != -1:
            rel_path = line[tab_idx + 1 :].rstrip("\r\n")
            if rel_path.startswith("docs/walkthroughs/") or rel_path == "docs/parking-lot.md":
                continue
        kept.append(line)
    hash_res = run_git(workspace, ["hash-object", "--stdin"], stdin_data="".join(kept))
    return hash_res.stdout.strip() if hash_res.returncode == 0 else "UNBORN"


def compute_security_tree_sha(workspace: Path, ref: str = "HEAD") -> str:
    """Compute deterministic git tree SHA over security-sensitive production/runtime surfaces."""
    if get_head_oid(workspace, ref) == "UNBORN":
        return "UNBORN"
    ls_res = run_git(workspace, ["-c", "core.quotePath=true", "ls-tree", "-r", ref])
    if ls_res.returncode != 0:
        return "UNBORN"
    kept: list[str] = []
    for line in ls_res.stdout.splitlines(keepends=True):
        tab_idx = line.find("\t")
        if tab_idx != -1:
            rel_path = line[tab_idx + 1 :].rstrip("\r\n")
            if is_security_tree_excluded(rel_path):
                continue
        kept.append(line)
    hash_res = run_git(workspace, ["hash-object", "--stdin"], stdin_data="".join(kept))
    return hash_res.stdout.strip() if hash_res.returncode == 0 else "UNBORN"


def split_agents_md(text: str) -> AgentsMdSplit:
    """Parse root AGENTS.md into user section + HARNESS_EVOLVED block with strict marker integrity."""
    normalized = text.replace("\r\n", "\n")
    start_count = normalized.count(HARNESS_EVOLVED_START)
    end_count = normalized.count(HARNESS_EVOLVED_END)

    if start_count == 0 and end_count == 0:
        return AgentsMdSplit(
            user_section=normalized,
            evolved_block="",
            evolved_inner="",
            evolved_sha256="",
            evolved_bytes=0,
            has_markers=False,
            marker_valid=True,
        )

    if start_count != 1 or end_count != 1:
        return AgentsMdSplit(
            user_section=normalized,
            evolved_block="",
            evolved_inner="",
            evolved_sha256="",
            evolved_bytes=0,
            has_markers=True,
            marker_valid=False,
            error=f"Expected exactly 1 HARNESS_EVOLVED start/end pair, found start={start_count}, end={end_count}",
        )

    start_idx = normalized.find(HARNESS_EVOLVED_START)
    end_idx = normalized.find(HARNESS_EVOLVED_END)
    if end_idx < start_idx:
        return AgentsMdSplit(
            user_section=normalized,
            evolved_block="",
            evolved_inner="",
            evolved_sha256="",
            evolved_bytes=0,
            has_markers=True,
            marker_valid=False,
            error="HARNESS_EVOLVED_END appears before HARNESS_EVOLVED_START",
        )

    block_end = end_idx + len(HARNESS_EVOLVED_END)
    evolved_block = normalized[start_idx:block_end]
    evolved_inner = normalized[start_idx + len(HARNESS_EVOLVED_START) : end_idx].strip()
    before = normalized[:start_idx].rstrip("\n")
    after = normalized[block_end:].lstrip("\n")
    user_section = f"{before}\n\n{after}".strip() if (before and after) else (before or after)
    evolved_bytes = len(evolved_block.encode("utf-8"))
    return AgentsMdSplit(
        user_section=user_section,
        evolved_block=evolved_block,
        evolved_inner=evolved_inner,
        evolved_sha256=sha256_text(evolved_block),
        evolved_bytes=evolved_bytes,
        has_markers=True,
        marker_valid=True,
    )


def render_agents_md(user_section: str, evolved_inner: str, max_evolved_bytes: int = 3072) -> str:
    """Combine user rules section (never truncated) with a capped HARNESS_EVOLVED block."""
    parsed_user = split_agents_md(user_section)
    clean_user = (parsed_user.user_section if parsed_user.marker_valid else user_section).rstrip()
    inner = evolved_inner.strip() or "<!-- Managed by harness evolve (AGR-NNN rules) -->"
    evolved_block = f"{HARNESS_EVOLVED_START}\n{inner}\n{HARNESS_EVOLVED_END}"
    block_bytes = len(evolved_block.encode("utf-8"))
    if block_bytes > max_evolved_bytes:
        raise ValueError(
            f"HARNESS_EVOLVED block size ({block_bytes} bytes) exceeds hard cap ({max_evolved_bytes} bytes)"
        )
    if clean_user:
        return f"{clean_user}\n\n{evolved_block}\n"
    return f"{evolved_block}\n"


def sanitize_conv_id(conversation_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (conversation_id or "").strip()).strip("-")
    return cleaned or "default"


def load_conv_state(main_project_root: Path, conversation_id: str) -> dict[str, Any]:
    cid = sanitize_conv_id(conversation_id)
    state_path = main_project_root / ".harness" / "state" / f"conv-{cid}.json"
    existing = read_json_file(state_path)
    if existing is not None:
        return existing
    return {
        "conversationId": cid,
        "injectedPlatforms": [],
        "pendingPlatforms": [],
        "modelCalls": 0,
        "toolCalls": 0,
        "denyCount": 0,
        "denyRetryTurns": 0,
        "toolResultBytesEst": 0,
        "stopRetries": 0,
        "lastAgentStep": None,
        "updatedAt": utc_now_iso(),
    }


def update_conv_state(
    main_project_root: Path,
    conversation_id: str,
    updater: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    cid = sanitize_conv_id(conversation_id)
    state_dir = main_project_root / ".harness" / "state"
    filename = f"conv-{cid}.json"
    with locked_state_file(state_dir, f"conv-{cid}"):
        current = load_conv_state(main_project_root, cid)
        updater(current)
        current["updatedAt"] = utc_now_iso()
        atomic_write_json(state_dir, filename, current)
        return current


def append_metric(main_project_root: Path, kind: str, payload: Mapping[str, Any]) -> Path:
    """Validate and atomically append a JSONL telemetry record to .harness/metrics.jsonl."""
    record = dict(payload)
    ok, err = validate_metric_payload(kind, record)
    if not ok:
        raise ValueError(err)
    record["kind"] = kind
    record.setdefault("ts", utc_now_iso())
    harness_dir = main_project_root / ".harness"
    metrics_path = harness_dir / "metrics.jsonl"
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with locked_state_file(harness_dir, "metrics"):
        with open(metrics_path, "a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
    return metrics_path


def read_metrics(main_project_root: Path) -> list[dict[str, Any]]:
    metrics_path = main_project_root / ".harness" / "metrics.jsonl"
    if not metrics_path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for raw in metrics_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                items.append(parsed)
        except Exception:
            continue
    return items


def _build_reference_transaction_block() -> str:
    """Build POSIX/Bash compatible reference-transaction guard enforcing branch-tip fast-forward on main|master|trunk."""
    return "\n".join(
        [
            REF_TX_START_MARKER,
            'if [ "${1:-}" = "prepared" ]; then',
            '  if [ "${_AGY_REF_TX_BUFFERED:-}" = "pid:$$" ]; then',
            '    _agy_tx_lines="${_AGY_REF_TX_INPUT:-}"',
            "  else",
            '    _agy_tx_lines="$(cat)"',
            "  fi",
            '  printf "%s\\n" "$_agy_tx_lines" | {',
            '    while IFS=" " read -r _agy_old_oid _agy_new_oid _agy_ref_name || [ -n "${_agy_ref_name:-}" ]; do',
            '      [ -z "${_agy_ref_name:-}" ] && continue',
            '      case "$_agy_ref_name" in',
            "        refs/heads/main|refs/heads/master|refs/heads/trunk)",
            '          [ "$_agy_old_oid" = "$_agy_new_oid" ] && continue',
            '          _agy_short="${_agy_ref_name#refs/heads/}"',
            '          case "$_agy_new_oid" in',
            "            0000000000000000000000000000000000000000|0000000000000000000000000000000000000000000000000000000000000000)",
            '              echo "[alps-agy-harness] Blocked deletion of protected branch \'$_agy_short\'." >&2',
            "              exit 1",
            "              ;;",
            "          esac",
            '          case "$_agy_old_oid" in',
            "            0000000000000000000000000000000000000000|0000000000000000000000000000000000000000000000000000000000000000)",
            '              _agy_existing_refs="$(git for-each-ref --format=\'%(refname)\' refs/heads refs/remotes 2>/dev/null || true)"',
            '              if [ -z "$_agy_existing_refs" ]; then',
            "                continue",
            "              fi",
            "              ;;",
            "            *)",
            '              if ! git merge-base --is-ancestor "$_agy_old_oid" "$_agy_new_oid" >/dev/null 2>&1; then',
            '                echo "[alps-agy-harness] Blocked non-fast-forward update to protected branch \'$_agy_short\'." >&2',
            "                exit 1",
            "              fi",
            "              ;;",
            "          esac",
            "          _agy_tip_match=0",
            '          for _agy_pair in $(git for-each-ref --format="%(refname):%(objectname)" refs/heads refs/remotes 2>/dev/null || true); do',
            '            _agy_cand_ref="${_agy_pair%%:*}"',
            '            _agy_cand_oid="${_agy_pair#*:}"',
            '            [ "$_agy_cand_oid" != "$_agy_new_oid" ] && continue',
            '            case "$_agy_cand_ref" in',
            "              refs/heads/*)",
            '                if [ "$_agy_cand_ref" != "$_agy_ref_name" ]; then',
            "                  _agy_tip_match=1",
            "                  break",
            "                fi",
            "                ;;",
            '              refs/remotes/*/"$_agy_short")',
            "                _agy_tip_match=1",
            "                break",
            "                ;;",
            "            esac",
            "          done",
            '          if [ "$_agy_tip_match" -ne 1 ]; then',
            '            echo "[alps-agy-harness] Blocked direct commit or unmerged ref update on protected branch \'$_agy_short\' (use git merge --ff-only <branch>)." >&2',
            "            exit 1",
            "          fi",
            "          ;;",
            "      esac",
            "    done",
            "  } || exit 1",
            "fi",
            REF_TX_END_MARKER,
        ]
    )


def _resolve_git_hooks_dir(workspace: Path) -> Optional[Path]:
    res = run_git(workspace, ["rev-parse", "--git-path", "hooks"])
    if res.returncode != 0 or not res.stdout.strip():
        return None
    raw = res.stdout.strip()
    hooks_dir = Path(raw) if os.path.isabs(raw) else (workspace / raw)
    return hooks_dir


def is_reference_transaction_installed(workspace: Union[str, Path]) -> bool:
    """Return True if an active executable reference-transaction hook contains the current harness block."""
    ws = Path(workspace).resolve()
    hooks_dir = _resolve_git_hooks_dir(ws)
    if hooks_dir is None:
        return False
    hook_path = hooks_dir / "reference-transaction"
    if not hook_path.is_file() or hook_path.is_symlink():
        return False
    try:
        if not (hook_path.stat().st_mode & 0o100):
            return False
        text = hook_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _build_reference_transaction_block() in text


def install_reference_transaction(workspace: Union[str, Path]) -> str:
    """Idempotently install or chain the branch-tip-verified reference-transaction hook via git-path hooks."""
    ws = Path(workspace).resolve()
    hooks_dir = _resolve_git_hooks_dir(ws)
    if hooks_dir is None:
        return "not_git"
    if hooks_dir.is_symlink() or (hooks_dir.exists() and not hooks_dir.is_dir()):
        return "user_hook_preserved"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook_path = hooks_dir / "reference-transaction"
    if hook_path.is_symlink() or hook_path.is_dir():
        return "user_hook_preserved"

    block = _build_reference_transaction_block()
    env_reset = "unset _AGY_REF_TX_BUFFERED _AGY_REF_TX_INPUT"
    if not hook_path.exists():
        content = f"#!/bin/sh\n{env_reset}\n{block}\n"
        atomic_write_text(hook_path, content, mode=0o755)
        return "installed"

    try:
        raw_bytes = hook_path.read_bytes()
        st_mode = hook_path.stat().st_mode
    except OSError:
        return "user_hook_preserved"
    if b"\x00" in raw_bytes:
        return "user_hook_preserved"
    existing = raw_bytes.decode("utf-8", errors="replace")

    start_idx = existing.find(REF_TX_START_MARKER)
    end_idx = existing.find(REF_TX_END_MARKER)
    if start_idx >= 0 and end_idx > start_idx:
        end_pos = end_idx + len(REF_TX_END_MARKER)
        if existing[start_idx:end_pos] == block and env_reset in existing[:start_idx]:
            if not (st_mode & 0o100):
                os.chmod(hook_path, (st_mode & 0o777) | 0o100)
            return "unchanged"
        updated = existing[:start_idx] + block + existing[end_pos:]
        if env_reset not in updated[: updated.find(REF_TX_START_MARKER)]:
            lines = updated.splitlines(keepends=True)
            if lines and lines[0].startswith("#!"):
                updated = lines[0] + env_reset + "\n" + "".join(lines[1:])
            else:
                updated = env_reset + "\n" + updated
        if not updated.endswith("\n"):
            updated += "\n"
        atomic_write_text(hook_path, updated, mode=0o755)
        return "updated"

    # Chain existing POSIX shell / bash user hook safely
    lines = existing.splitlines(keepends=True)
    first = lines[0].strip() if lines else ""
    body_lines = lines
    if first.startswith("#!"):
        tokens = first[2:].strip().split()
        interp = os.path.basename(tokens[0]) if tokens else ""
        if interp == "env" and len(tokens) >= 2:
            interp = os.path.basename(tokens[-1])
        if interp not in ("sh", "bash"):
            return "user_hook_preserved"
        body_lines = lines[1:]
    if not (st_mode & 0o111):
        return "user_hook_preserved"
    user_body = "".join(body_lines).rstrip("\n") or ":"
    chained = (
        "#!/bin/sh\n"
        f"{REF_TX_CHAIN_MARKER}\n"
        f"{env_reset}\n"
        '_AGY_REF_TX_BUFFERED="pid:$$"\n'
        '_AGY_REF_TX_INPUT="$(cat)"\n'
        'printf "%s\\n" "$_AGY_REF_TX_INPUT" | (\n'
        f"{user_body}\n"
        ")\n"
        "_agy_user_rc=$?\n"
        'if [ "$_agy_user_rc" -ne 0 ]; then\n'
        '  exit "$_agy_user_rc"\n'
        "fi\n"
        f"{block}\n"
    )
    atomic_write_text(hook_path, chained, mode=0o755)
    return "chained"


def detect_merged_lifecycles(ctx: HarnessContext) -> list[str]:
    """Detect remote PR branches merged via GitHub Web UI without pending pr-audit-pending.json."""
    state_root = ctx.state_root
    if not state_root.is_dir():
        return []
    base_ref = resolve_base_branch(ctx.workspace)
    if not base_ref or get_head_oid(ctx.workspace, base_ref) == "UNBORN":
        return []

    closed_branches: list[str] = []
    for entry in sorted(state_root.iterdir()):
        if not entry.is_dir() or entry.is_symlink():
            continue
        lifecycle_file = entry / "pr-lifecycle.json"
        pending_audit_file = entry / "pr-audit-pending.json"
        if not lifecycle_file.is_file() or pending_audit_file.is_file():
            continue
        lc = read_json_file(lifecycle_file)
        if not isinstance(lc, dict):
            continue
        if lc.get("mode") != "remote" or lc.get("status") == "closed":
            continue
        head_oid = str(lc.get("headOid") or "").strip()
        branch = str(lc.get("branch") or entry.name).strip()
        if not HEX_OID_RE.fullmatch(head_oid):
            continue
        anc = run_git(ctx.workspace, ["merge-base", "--is-ancestor", head_oid, base_ref])
        if anc.returncode == 0:
            res = close_lifecycle(ctx, branch=branch, mode="remote")
            if res.ok or res.summary == "module-not-loaded":
                lc["status"] = "closed"
                lc["closedAt"] = utc_now_iso()
                with locked_state_file(entry, "pr-lifecycle"):
                    atomic_write_json(entry, "pr-lifecycle.json", lc)
                closed_branches.append(branch)
    return closed_branches


def build_context(
    plugin_root: Path,
    cwd: Optional[Path] = None,
    cli_overrides: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> HarnessContext:
    """Build a complete HarnessContext resolving linked worktrees, config inheritance, and install scope."""
    raw_cwd = (cwd or Path.cwd()).resolve()
    wt_top, main_root, common_dir = resolve_git_roots(raw_cwd)
    effective_ws = wt_top or raw_cwd
    effective_main = main_root or effective_ws

    plug_wt_top, _, plug_common = resolve_git_roots(plugin_root)
    _, scope_mode, scope_reason = config_mod.validate_install_scope(
        plugin_root=plugin_root,
        workspace=effective_ws,
        main_project_root=effective_main,
        git_common_dir=common_dir,
        plugin_git_common_dir=plug_common,
        plugin_worktree_top=plug_wt_top,
    )

    cfg, cfg_sha = config_mod.load_config(effective_main, cli_overrides=cli_overrides, env=env)
    branch = get_branch_name(effective_ws) if common_dir is not None else "HEAD"
    branch_slug = get_branch_slug(effective_ws, branch) if common_dir is not None else "default"
    return HarnessContext(
        plugin_root=plugin_root.resolve(),
        workspace=effective_ws,
        main_project_root=effective_main,
        git_common_dir=common_dir,
        scope_mode=scope_mode,
        scope_reason=scope_reason,
        config=cfg,
        config_sha256=cfg_sha,
        branch=branch,
        branch_slug=branch_slug,
        cli_path=(plugin_root.resolve() / "scripts" / "harness.py"),
    )
