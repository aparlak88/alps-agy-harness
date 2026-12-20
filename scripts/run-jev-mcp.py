#!/usr/bin/env python3
"""Zero-leak project-scoped jev-mcp stdio launcher with JSON-RPC tools/list schema compression."""
from __future__ import annotations
import os, sys  # noqa: E401
from pathlib import Path
_PLUG = Path(__file__).resolve().parents[1]
_IS_MOUNTED = len(_PLUG.parts) >= 4 and _PLUG.parts[-3:] == (".agents", "plugins", "alps-agy-harness")
_CAND = _PLUG.parents[2] if _IS_MOUNTED else (_PLUG if (_PLUG / "plugin.json").is_file() else None)
_MAIN_ROOT = None
if _CAND is not None:
    _gm = _CAND / ".git"
    if _gm.is_dir(): _MAIN_ROOT = _CAND
    elif _gm.is_file():
        try:
            _raw = _gm.read_text(encoding="utf-8", errors="replace").strip()
            if _raw.startswith("gitdir:"):
                _gd = Path(_raw[7:].strip())
                _gd = _gd.resolve() if _gd.is_absolute() else (_CAND / _gd).resolve()
                _MAIN_ROOT = _gd.parents[2] if (_gd.parent.name == "worktrees" and _gd.parents[1].name == ".git") else _CAND
        except OSError: _MAIN_ROOT = _CAND
if _MAIN_ROOT is not None: sys.pycache_prefix = str(_MAIN_ROOT / ".harness" / "cache" / "pycache")
else: sys.dont_write_bytecode = True
if str(_PLUG / "scripts") not in sys.path: sys.path.insert(0, str(_PLUG / "scripts"))
import contextlib, copy, json, re, shlex, shutil, subprocess, threading  # noqa: E401, E402
from typing import Any, BinaryIO, Optional, Sequence  # noqa: E402
from harness_lib import config as config_mod, state as state_mod  # noqa: E402
MAX_TOOLS_LIST_BYTES = 3500
DROPPED_JEV_TOOLS: frozenset[str] = frozenset({"jev_models"})
ACTIVE_JEV_TOOL_DESCRIPTIONS: dict[str, str] = {
    "jev_classify": "Classify a query into candidate classes with calibrated probability and act_above threshold.",
    "jev_ask": "Evaluate multiple typed check, score, or classify questions in one batched call.",
    "jev_triage": "Batch-screen items (by path or text) against typed risk questions with calibrated scores.",
    "jev_check": "Evaluate a yes/no grounding or invariant check with calibrated probability threshold.",
    "jev_score": "Calibrate a finding or option onto an ordered severity or quality levels scale."}
_ALLOWED_PARENT_ENV_KEYS: frozenset[str] = frozenset({
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "SYSTEMROOT", "USER", "LOGNAME", "SHELL", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy"})
_SCHEMA_MAP_KEYS: frozenset[str] = frozenset({"properties", "patternProperties", "$defs", "definitions"})
_SCHEMA_LIST_KEYS: frozenset[str] = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})
_SCHEMA_NODE_KEYS: frozenset[str] = frozenset({"not", "if", "then", "else", "propertyNames", "additionalItems"})
_SCHEMA_SCALAR_KEYS: frozenset[str] = frozenset({
    "type", "required", "items", "enum", "$ref", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "multipleOf", "minItems", "maxItems", "uniqueItems", "minLength", "maxLength", "minProperties",
    "maxProperties", "pattern", "format", "default", "const", "additionalProperties", "nullable"})
_SENTENCE_SPLIT_RE = re.compile(r"(?<!\be\.g)(?<!\bi\.e)\.\s+|;\s+|\s+—\s+")
def _condense_sentence(text: str, max_chars: int = 56) -> str:
    clean = " ".join((text or "").split()).strip()
    if not clean: return ""
    m = _SENTENCE_SPLIT_RE.search(clean)
    if m and 0 < m.start() <= max_chars: clean = clean[: m.start()] + ("." if clean[m.start() : m.start() + 1] == "." else "")
    if len(clean) <= max_chars: return clean
    clipped = clean[: max_chars - 1].rsplit(" ", 1)[0] or clean[: max_chars - 1]
    return clipped.rstrip(".,;:") + "."
def _compact_schema_node(node: Any, depth: int = 0, max_desc_depth: int = 1) -> Any:
    if not isinstance(node, dict): return copy.deepcopy(node)
    out: dict[str, Any] = {}
    for key in _SCHEMA_MAP_KEYS:
        if isinstance(node.get(key), dict): out[key] = {pk: _compact_schema_node(pv, depth + 1, max_desc_depth) for pk, pv in node[key].items()}
    for key in _SCHEMA_LIST_KEYS:
        if isinstance(node.get(key), list): out[key] = [_compact_schema_node(x, depth + 1, max_desc_depth) for x in node[key]]
    for key in _SCHEMA_NODE_KEYS:
        if isinstance(node.get(key), dict): out[key] = _compact_schema_node(node[key], depth + 1, max_desc_depth)
    for key in _SCHEMA_SCALAR_KEYS:
        if key not in node: continue
        val = node[key]
        if key in ("items", "additionalProperties") and isinstance(val, dict): out[key] = _compact_schema_node(val, depth + 1, max_desc_depth)
        elif key == "items" and isinstance(val, list): out[key] = [_compact_schema_node(x, depth + 1, max_desc_depth) for x in val]
        else: out[key] = copy.deepcopy(val)
    if 0 < depth <= max_desc_depth and isinstance(node.get("description"), str):
        short = _condense_sentence(node["description"], max_chars=44)
        if short: out["description"] = short
    return out
def compress_tools_list_response(msg: dict[str, Any], byte_budget: int = MAX_TOOLS_LIST_BYTES) -> dict[str, Any]:
    """Drop jev_models/outputSchema and compact tool schemas within byte_budget preserving types/refs/required."""
    result = msg.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list): return msg
    raw_tools = [t for t in result["tools"] if isinstance(t, dict) and str(t.get("name") or "") not in DROPPED_JEV_TOOLS]
    candidate = msg
    for desc_depth, tool_desc_cap, keep_meta in ((1, 100, True), (0, 96, True), (0, 28, False), (0, 0, False)):
        compacted: list[dict[str, Any]] = []
        for tool in raw_tools:
            t_name = str(tool.get("name") or "").strip()
            base_desc = ACTIVE_JEV_TOOL_DESCRIPTIONS.get(t_name) or str(tool.get("description") or "")
            t_desc = "" if tool_desc_cap == 0 else _condense_sentence(base_desc, max_chars=tool_desc_cap)
            entry: dict[str, Any] = {"name": t_name, "description": t_desc}
            if keep_meta:
                for mk in ("title", "annotations"):
                    if mk in tool: entry[mk] = tool[mk]
            if isinstance(tool.get("inputSchema"), dict): entry["inputSchema"] = _compact_schema_node(tool["inputSchema"], depth=0, max_desc_depth=desc_depth)
            compacted.append(entry)
        candidate = {**msg, "result": {**{k: v for k, v in result.items() if k != "tools"}, "tools": compacted}}
        if len(json.dumps(candidate, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) <= byte_budget: return candidate
    sys.stderr.write("[alps-agy-harness] warning: tools/list schema exceeded 3500B budget after maximal compaction\n")
    return candidate
def resolve_launcher_scope(plugin_root: Optional[Path] = None, cwd: Optional[Path] = None) -> tuple[bool, Path, str]:
    """Resolve main_project_root from __file__ and --git-common-dir without waiting for stdin."""
    real_plug = (plugin_root or _PLUG).resolve()
    is_mounted = len(real_plug.parts) >= 4 and real_plug.parts[-3:] == (".agents", "plugins", "alps-agy-harness")
    if is_mounted:
        anchor = real_plug.parents[2]
        wt_top, main_root, common_dir = state_mod.resolve_git_roots(anchor)
        eff_ws, eff_main = wt_top or anchor, main_root or (wt_top or anchor)
        plug_wt, _, plug_common = state_mod.resolve_git_roots(real_plug)
    else:
        plug_wt, plug_main, plug_common = state_mod.resolve_git_roots(real_plug)
        if plug_common is None: return False, real_plug, "Global or non-project installation rejected"
        _, _, cwd_common = state_mod.resolve_git_roots((cwd or Path.cwd()).resolve())
        if cwd_common is not None and cwd_common.resolve() != plug_common.resolve(): return False, real_plug, "Global or external repository installation rejected"
        eff_ws, eff_main, common_dir = plug_wt or real_plug, plug_main or (plug_wt or real_plug), plug_common
    ok, _, reason = config_mod.validate_install_scope(real_plug, eff_ws, eff_main, common_dir, plug_common, plug_wt)
    return ok, eff_main, reason
def _build_child_env_and_cmd(main_project_root: Path, cmd_override: Optional[Sequence[str]] = None) -> tuple[list[str], dict[str, str], str]:
    secrets = config_mod.load_secrets_env(main_project_root)
    ts_key = (secrets.get("TYPESAFE_API_KEY") or os.environ.get("TYPESAFE_API_KEY") or "").strip()
    cache_root = main_project_root / ".harness" / "cache"
    npm_cache, tmp_dir, xdg_dir, home_dir = cache_root / "npm", cache_root / "tmp", cache_root / "xdg", cache_root / "home"
    for d in (npm_cache, tmp_dir, xdg_dir, home_dir): d.mkdir(parents=True, exist_ok=True)
    npmrc, global_npmrc = npm_cache / "npmrc", npm_cache / "global-npmrc"
    for rc_f in (npmrc, global_npmrc):
        if not rc_f.is_file(): state_mod.atomic_write_text(rc_f, "")
    env = {k: v for k, v in os.environ.items() if k in _ALLOWED_PARENT_ENV_KEYS}
    if ts_key: env["TYPESAFE_API_KEY"] = ts_key
    env["HOME"] = str(home_dir)
    env["NPM_CONFIG_CACHE"] = env["npm_config_cache"] = str(npm_cache)
    env["NPM_CONFIG_USERCONFIG"] = env["npm_config_userconfig"] = str(npmrc)
    env["NPM_CONFIG_GLOBALCONFIG"] = env["npm_config_globalconfig"] = str(global_npmrc)
    env.update({
        "NPM_CONFIG_PREFIX": str(npm_cache / "prefix"), "COREPACK_HOME": str(npm_cache / "corepack"),
        "XDG_CACHE_HOME": str(xdg_dir / "cache"), "XDG_CONFIG_HOME": str(xdg_dir / "config"),
        "TMPDIR": str(tmp_dir), "NPM_CONFIG_UPDATE_NOTIFIER": "false", "NO_UPDATE_NOTIFIER": "1", "GIT_CONFIG_NOSYSTEM": "1"})
    if cmd_override: return [str(x) for x in cmd_override], env, ts_key
    raw_env_cmd = os.environ.get("HARNESS_JEV_MCP_CMD", "").strip()
    if raw_env_cmd:
        with contextlib.suppress(ValueError):
            parsed = json.loads(raw_env_cmd)
            if isinstance(parsed, list) and parsed: return [str(x) for x in parsed], env, ts_key
        return shlex.split(raw_env_cmd), env, ts_key
    path_val = env.get("PATH", "")
    jev_bin = shutil.which("jev-mcp", path=path_val)
    if jev_bin: return [jev_bin], env, ts_key
    npx_bin = shutil.which("npx", path=path_val)
    if npx_bin: return [npx_bin, "-y", "jev-mcp"], env, ts_key
    raise FileNotFoundError("Neither 'jev-mcp' nor 'npx' was found on PATH")
def _read_rpc_frame(stream: BinaryIO) -> Optional[tuple[bytes, str]]:
    while True:
        line = stream.readline()
        if not line: return None
        stripped = line.strip()
        if not stripped: continue
        if stripped.lower().startswith((b"content-length:", b"content-type:")):
            length: Optional[int] = None
            cur = stripped
            while cur:
                if cur.lower().startswith(b"content-length:"):
                    try: length = int(cur.split(b":", 1)[1].strip())
                    except ValueError: return None
                nxt = stream.readline()
                if not nxt: return None
                cur = nxt.strip()
            if length is None or length < 0: return None
            if length == 0: continue
            body = stream.read(length)
            return (body, "content_length") if len(body) == length else None
        return stripped, "line"
def _write_rpc_frame(stream: BinaryIO, payload_bytes: bytes, framing: str) -> None:
    if framing == "content_length": stream.write(f"Content-Length: {len(payload_bytes)}\r\n\r\n".encode("ascii") + payload_bytes)
    else: stream.write(payload_bytes + (b"" if payload_bytes.endswith(b"\n") else b"\n"))
    stream.flush()
def run_bridge(
    stdin_buf: Optional[BinaryIO] = None, stdout_buf: Optional[BinaryIO] = None,
    stderr_buf: Optional[BinaryIO] = None, plugin_root: Optional[Path] = None, cmd_override: Optional[Sequence[str]] = None) -> int:
    """Launch jev-mcp under in-project sandbox and proxy stdio JSON-RPC with tools/list compression."""
    in_s = sys.stdin.buffer if stdin_buf is None else stdin_buf
    out_s = sys.stdout.buffer if stdout_buf is None else stdout_buf
    err_s = sys.stderr.buffer if stderr_buf is None else stderr_buf
    ok_scope, main_root, reason = resolve_launcher_scope(plugin_root=plugin_root)
    if not ok_scope:
        err_s.write(f"[alps-agy-harness] run-jev-mcp scope rejected: {reason}\n".encode("utf-8"))
        err_s.flush()
        return 1
    try:
        cmd, child_env, ts_key = _build_child_env_and_cmd(main_root, cmd_override=cmd_override)
        proc = subprocess.Popen(cmd, cwd=str(main_root), env=child_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        err_s.write(f"[alps-agy-harness] failed to start jev-mcp: {exc}\n".encode("utf-8"))
        err_s.flush()
        return 1
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    pending_lock, pending_ids, ts_bytes = threading.Lock(), set(), (ts_key.encode("utf-8") if ts_key else b"")
    def _maybe_compress(item: Any) -> tuple[Any, bool]:
        if isinstance(item, dict) and "id" in item and "method" not in item:
            with pending_lock:
                hit = item["id"] in pending_ids
                pending_ids.discard(item["id"])
            if hit: return compress_tools_list_response(item), True
        return item, False
    def _pump_stdout() -> None:
        try:
            while True:
                frame = _read_rpc_frame(proc.stdout)
                if frame is None: break
                raw_bytes, framing = frame
                out_bytes = raw_bytes
                with contextlib.suppress(Exception):
                    decoded = json.loads(raw_bytes.decode("utf-8"))
                    if isinstance(decoded, dict):
                        comp, chg = _maybe_compress(decoded)
                        if chg: out_bytes = json.dumps(comp, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                    elif isinstance(decoded, list):
                        pairs = [_maybe_compress(x) for x in decoded]
                        if any(c for _, c in pairs): out_bytes = json.dumps([x for x, _ in pairs], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                if ts_bytes and ts_bytes in out_bytes: out_bytes = out_bytes.replace(ts_bytes, b"[REDACTED]")
                try: _write_rpc_frame(out_s, out_bytes, framing)
                except OSError: break
        finally:
            with contextlib.suppress(OSError): proc.stdin.close()
    def _pump_stderr() -> None:
        for raw_err in iter(proc.stderr.readline, b""):
            txt = raw_err.decode("utf-8", errors="replace")
            if ts_key: txt = txt.replace(ts_key, "[REDACTED]")
            try:
                err_s.write(txt.encode("utf-8"))
                err_s.flush()
            except OSError: break
    t_out, t_err = threading.Thread(target=_pump_stdout, daemon=True), threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()
    try:
        while proc.poll() is None:
            frame = _read_rpc_frame(in_s)
            if frame is None: break
            raw_bytes, framing = frame
            with contextlib.suppress(Exception):
                parsed = json.loads(raw_bytes.decode("utf-8"))
                for item in (parsed if isinstance(parsed, list) else [parsed]):
                    if isinstance(item, dict) and item.get("method") == "tools/list" and item.get("id") is not None:
                        with pending_lock: pending_ids.add(item["id"])
            try: _write_rpc_frame(proc.stdin, raw_bytes, framing)
            except (BrokenPipeError, OSError): break
    finally:
        with contextlib.suppress(OSError): proc.stdin.close()
        t_out.join(timeout=5.0)
        t_err.join(timeout=2.0)
        try: rc = proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try: rc = proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
    return (128 + abs(rc)) if rc < 0 else rc
def main() -> int: return run_bridge()
if __name__ == "__main__": raise SystemExit(main())
