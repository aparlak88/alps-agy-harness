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
    if _gm.is_dir():
        _MAIN_ROOT = _CAND
    elif _gm.is_file():
        try:
            _raw = _gm.read_text(encoding="utf-8", errors="replace").strip()
            if _raw.startswith("gitdir:"):
                _gd = Path(_raw[7:].strip())
                _gd = _gd.resolve() if _gd.is_absolute() else (_CAND / _gd).resolve()
                _MAIN_ROOT = _gd.parents[2] if (_gd.parent.name == "worktrees" and _gd.parents[1].name == ".git") else _CAND
        except OSError:
            _MAIN_ROOT = _CAND
if _MAIN_ROOT is not None:
    sys.pycache_prefix = str(_MAIN_ROOT / ".harness" / "cache" / "pycache")
else:
    sys.dont_write_bytecode = True
if str(_PLUG / "scripts") not in sys.path:
    sys.path.insert(0, str(_PLUG / "scripts"))

import copy, json, shlex, shutil, subprocess, threading  # noqa: E401, E402
from typing import Any, BinaryIO, Optional, Sequence  # noqa: E402

from harness_lib import config as config_mod, state as state_mod  # noqa: E402

MAX_TOOLS_LIST_BYTES = 3500
DROPPED_JEV_TOOLS: frozenset[str] = frozenset({"jev_models"})
ACTIVE_JEV_TOOL_DESCRIPTIONS: dict[str, str] = {
    "jev_classify": "Classify a query into candidate classes with calibrated probability and act_above threshold.",
    "jev_ask": "Evaluate multiple typed check, score, or classify questions in one batched call.",
    "jev_triage": "Batch-screen items (by path or text) against typed risk questions with calibrated scores.",
    "jev_check": "Evaluate a yes/no grounding or invariant check with calibrated probability threshold.",
    "jev_score": "Calibrate a finding or option onto an ordered severity or quality levels scale.",
}
_SCHEMA_STRUCTURAL_KEYS: frozenset[str] = frozenset({
    "type", "properties", "required", "items", "enum", "anyOf", "oneOf", "allOf",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems",
    "minLength", "maxLength", "pattern", "format", "default", "const", "additionalProperties",
})


def _condense_sentence(text: str, max_chars: int = 56) -> str:
    clean = " ".join((text or "").split()).strip()
    if not clean:
        return ""
    for sep in (". ", "; ", " — ", " (e.g."):
        idx = clean.find(sep)
        if 0 < idx <= max_chars:
            clean = clean[:idx] + ("." if sep == ". " else "")
            break
    if len(clean) <= max_chars:
        return clean
    clipped = clean[: max_chars - 1].rsplit(" ", 1)[0] or clean[: max_chars - 1]
    return clipped.rstrip(".,;:") + "."


def _compact_schema_node(node: Any, depth: int = 0, max_desc_depth: int = 2) -> Any:
    if not isinstance(node, dict):
        return copy.deepcopy(node)
    out: dict[str, Any] = {}
    for key in _SCHEMA_STRUCTURAL_KEYS:
        if key not in node:
            continue
        val = node[key]
        if key == "properties" and isinstance(val, dict):
            out[key] = {
                pk: _compact_schema_node(pv, depth=depth + 1, max_desc_depth=max_desc_depth)
                for pk, pv in val.items()
            }
        elif key == "items":
            if isinstance(val, dict):
                out[key] = _compact_schema_node(val, depth=depth + 1, max_desc_depth=max_desc_depth)
            elif isinstance(val, list):
                out[key] = [_compact_schema_node(x, depth=depth + 1, max_desc_depth=max_desc_depth) for x in val]
        elif key in ("anyOf", "oneOf", "allOf") and isinstance(val, list):
            out[key] = [_compact_schema_node(x, depth=depth + 1, max_desc_depth=max_desc_depth) for x in val]
        else:
            out[key] = copy.deepcopy(val)
    if 0 < depth <= max_desc_depth and isinstance(node.get("description"), str):
        short = _condense_sentence(node["description"], max_chars=48)
        if short:
            out["description"] = short
    return out


def compress_tools_list_response(msg: dict[str, Any], byte_budget: int = MAX_TOOLS_LIST_BYTES) -> dict[str, Any]:
    """Drop jev_models/outputSchema and compact tool descriptions within <= 3,500 bytes preserving types/required."""
    result = msg.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        return msg
    raw_tools = [t for t in result["tools"] if isinstance(t, dict) and str(t.get("name") or "") not in DROPPED_JEV_TOOLS]

    for desc_depth in (1, 0):
        compacted_tools: list[dict[str, Any]] = []
        for tool in raw_tools:
            t_name = str(tool.get("name") or "").strip()
            t_desc = ACTIVE_JEV_TOOL_DESCRIPTIONS.get(t_name) or _condense_sentence(str(tool.get("description") or ""), 96)
            entry: dict[str, Any] = {"name": t_name, "description": t_desc}
            if isinstance(tool.get("inputSchema"), dict):
                entry["inputSchema"] = _compact_schema_node(tool["inputSchema"], depth=0, max_desc_depth=desc_depth)
            compacted_tools.append(entry)
        candidate = dict(msg)
        new_res = {k: v for k, v in result.items() if k != "tools"}
        new_res["tools"] = compacted_tools
        candidate["result"] = new_res
        encoded = json.dumps(candidate, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if len(encoded) <= byte_budget or desc_depth == 0:
            return candidate
    return msg


def resolve_launcher_scope(plugin_root: Optional[Path] = None, cwd: Optional[Path] = None) -> tuple[bool, Path, str]:
    """Resolve main_project_root from __file__ and --git-common-dir without waiting for stdin."""
    real_plug = (plugin_root or _PLUG).resolve()
    is_mounted = len(real_plug.parts) >= 4 and real_plug.parts[-3:] == (".agents", "plugins", "alps-agy-harness")
    if is_mounted:
        anchor = real_plug.parents[2]
        wt_top, main_root, common_dir = state_mod.resolve_git_roots(anchor)
        eff_ws = wt_top or anchor
        eff_main = main_root or eff_ws
        plug_wt, _, plug_common = state_mod.resolve_git_roots(real_plug)
    else:
        plug_wt, plug_main, plug_common = state_mod.resolve_git_roots(real_plug)
        if plug_common is None:
            return False, real_plug, "Global or non-project installation rejected"
        probe_cwd = (cwd or Path.cwd()).resolve()
        _, _, cwd_common = state_mod.resolve_git_roots(probe_cwd)
        if cwd_common is not None and cwd_common.resolve() != plug_common.resolve():
            return False, real_plug, "Global or external repository installation rejected"
        eff_ws = plug_wt or real_plug
        eff_main = plug_main or eff_ws
        common_dir = plug_common

    ok, _, reason = config_mod.validate_install_scope(real_plug, eff_ws, eff_main, common_dir, plug_common, plug_wt)
    return ok, eff_main, reason


def _build_child_env_and_cmd(
    main_project_root: Path, cmd_override: Optional[Sequence[str]] = None
) -> tuple[list[str], dict[str, str], str]:
    secrets = config_mod.load_secrets_env(main_project_root)
    ts_key = (secrets.get("TYPESAFE_API_KEY") or os.environ.get("TYPESAFE_API_KEY") or "").strip()

    npm_cache = main_project_root / ".harness" / "cache" / "npm"
    npm_cache.mkdir(parents=True, exist_ok=True)
    npmrc = npm_cache / "npmrc"
    if not npmrc.is_file():
        state_mod.atomic_write_text(npmrc, "")

    env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
    if ts_key:
        env["TYPESAFE_API_KEY"] = ts_key
    env["NPM_CONFIG_CACHE"] = env["npm_config_cache"] = str(npm_cache)
    env["NPM_CONFIG_USERCONFIG"] = env["npm_config_userconfig"] = str(npmrc)
    env["NPM_CONFIG_UPDATE_NOTIFIER"] = "false"
    env["NO_UPDATE_NOTIFIER"] = "1"
    env["GIT_CONFIG_NOSYSTEM"] = "1"

    if cmd_override:
        return [str(x) for x in cmd_override], env, ts_key
    raw_env_cmd = os.environ.get("HARNESS_JEV_MCP_CMD", "").strip()
    if raw_env_cmd:
        try:
            parsed = json.loads(raw_env_cmd)
            if isinstance(parsed, list) and parsed:
                return [str(x) for x in parsed], env, ts_key
        except ValueError:
            pass
        return shlex.split(raw_env_cmd), env, ts_key

    path_val = env.get("PATH", "")
    jev_bin = shutil.which("jev-mcp", path=path_val)
    if jev_bin:
        return [jev_bin], env, ts_key
    npx_bin = shutil.which("npx", path=path_val)
    if npx_bin:
        return [npx_bin, "-y", "jev-mcp"], env, ts_key
    raise FileNotFoundError("Neither 'jev-mcp' nor 'npx' was found on PATH")


def _read_rpc_frame(stream: BinaryIO) -> Optional[tuple[bytes, str]]:
    while True:
        line = stream.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stream.readline()
                if not hdr or not hdr.strip():
                    break
            body = stream.read(length)
            return (body, "content_length") if body else None
        return stripped, "line"


def _write_rpc_frame(stream: BinaryIO, payload_bytes: bytes, framing: str) -> None:
    if framing == "content_length":
        header = f"Content-Length: {len(payload_bytes)}\r\n\r\n".encode("ascii")
        stream.write(header + payload_bytes)
    else:
        stream.write(payload_bytes + (b"" if payload_bytes.endswith(b"\n") else b"\n"))
    stream.flush()


def run_bridge(
    stdin_buf: Optional[BinaryIO] = None,
    stdout_buf: Optional[BinaryIO] = None,
    stderr_buf: Optional[BinaryIO] = None,
    plugin_root: Optional[Path] = None,
    cmd_override: Optional[Sequence[str]] = None,
) -> int:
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
        proc = subprocess.Popen(
            cmd,
            cwd=str(main_root),
            env=child_env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError as exc:
        err_s.write(f"[alps-agy-harness] failed to start jev-mcp: {exc}\n".encode("utf-8"))
        err_s.flush()
        return 1

    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    pending_lock = threading.Lock()
    pending_tools_list_ids: set[Any] = set()

    def _pump_stdout() -> None:
        while True:
            try:
                frame = _read_rpc_frame(proc.stdout)
            except ValueError:
                break
            if frame is None:
                break
            raw_bytes, framing = frame
            out_bytes = raw_bytes
            try:
                decoded = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(decoded, dict) and "id" in decoded:
                    with pending_lock:
                        is_tl = decoded["id"] in pending_tools_list_ids
                        if is_tl:
                            pending_tools_list_ids.discard(decoded["id"])
                    if is_tl:
                        comp = compress_tools_list_response(decoded)
                        out_bytes = json.dumps(comp, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                elif isinstance(decoded, list):
                    changed = False
                    updated: list[Any] = []
                    for item in decoded:
                        if isinstance(item, dict) and "id" in item:
                            with pending_lock:
                                is_tl = item["id"] in pending_tools_list_ids
                                if is_tl:
                                    pending_tools_list_ids.discard(item["id"])
                            if is_tl:
                                item = compress_tools_list_response(item)
                                changed = True
                        updated.append(item)
                    if changed:
                        out_bytes = json.dumps(updated, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            except Exception:
                out_bytes = raw_bytes
            try:
                _write_rpc_frame(out_s, out_bytes, framing)
            except OSError:
                break

    def _pump_stderr() -> None:
        for raw_err in iter(proc.stderr.readline, b""):
            txt = raw_err.decode("utf-8", errors="replace")
            if ts_key:
                txt = txt.replace(ts_key, "[REDACTED]")
            try:
                err_s.write(txt.encode("utf-8"))
                err_s.flush()
            except OSError:
                break

    t_out = threading.Thread(target=_pump_stdout, daemon=True)
    t_err = threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()

    try:
        while True:
            frame = _read_rpc_frame(in_s)
            if frame is None:
                break
            raw_bytes, framing = frame
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
                items = parsed if isinstance(parsed, list) else [parsed]
                for item in items:
                    if isinstance(item, dict) and item.get("method") == "tools/list" and item.get("id") is not None:
                        with pending_lock:
                            pending_tools_list_ids.add(item["id"])
            except Exception:
                pass
            try:
                _write_rpc_frame(proc.stdin, raw_bytes, framing)
            except BrokenPipeError:
                break
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        t_out.join(timeout=5.0)
        t_err.join(timeout=2.0)
        try:
            rc = proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                rc = proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = proc.wait()
    return rc


def main() -> int:
    return run_bridge()


if __name__ == "__main__":
    raise SystemExit(main())
