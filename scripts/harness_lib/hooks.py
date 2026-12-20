"""Antigravity protojson lifecycle hook adapters (SessionStart, PreInvocation, PreToolUse, PostToolUse, Stop)."""
from __future__ import annotations
import contextlib, json, os, re, shlex, shutil, subprocess, time  # noqa: E401
from pathlib import Path
from typing import Any, Mapping, Optional
from harness_lib import (
    GateResult, HarnessContext, PLATFORM_IDS, PROTECTED_BRANCHES,
    close_lifecycle, command_guard as cg, config as config_mod, detect_platform_for_path,
    extract_jit_block, normalize_rel_path, plan_guard, shell_parser as sp, stamps as stamps_mod,
    state as state_mod, validate_stamp_payload,
); READONLY_TOOLS: frozenset[str] = frozenset(("list_resources", "read_resource", "search_web", "update_focus", "update_steps", "ask_question", "manage_task", "manage_subagents", "send_message", "list_plugin_accounts", "search_marketplace")); JEV_TOOLS: frozenset[str] = frozenset(("jev_classify", "jev_ask", "jev_triage", "jev_check", "jev_score")); C7_TOOLS: frozenset[str] = frozenset(("resolve-library-id", "get-library-docs", "query-docs")); ALLOWED_READONLY_MCP: dict[str, frozenset[str]] = {"alps-jev": JEV_TOOLS, "alps-agy-harness_alps-jev": JEV_TOOLS, "plugin:alps-agy-harness:alps-jev": JEV_TOOLS, "context7": C7_TOOLS, "context7_context7": C7_TOOLS, "plugin:context7:context7": C7_TOOLS}; AUDITOR_PROFILES: dict[str, tuple[str, str]] = {"canon-auditor": ("auditor", "HIGH"), "security-reviewer": ("auditor", "HIGH"), "pr-auditor": ("pro", "HIGH"), "opus-reviewer": ("pro", "HIGH")}; NON_CODE_EXTS: tuple[str, ...] = (".md", ".json", ".txt", ".gitignore", ".toml", ".yaml", ".yml", ".lock"); PRIV_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"); EVAL_CALL_RE = re.compile(r"(?:^|[^A-Za-z0-9_.$])eval\s*\("); XSS_SINK_RE = re.compile(r"\bdangerouslySetInnerHTML\b")
SQLI_CONCAT_RE = re.compile(r"(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO\s+\w+|UPDATE\s+\w+\s+SET|DELETE\s+FROM\s+\w+)[^;\n]*(?:['\"]\s*\+\s*[A-Za-z_$]|\$\{[^}]+\})", re.IGNORECASE); SQLI_FSTR_RE = re.compile(r"\bf['\"][^'\"]*(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)[^'\"]*\{[^}]+\}", re.IGNORECASE); BYPASS_TRUST_RE = re.compile(r"\bbypassSecurityTrust(?:Html|Style|Script|Url|ResourceUrl)?\b"); HEX64_FIND_RE = re.compile(r"\b([0-9a-f]{64})\b"); INFLIGHT_TTL_SEC = 600.0
def compute_verdict_sha256(verdict_obj: Mapping[str, Any]) -> str:
    """Compute canonical tamper-proof SHA-256 digest of a VERDICT_SCHEMA object."""
    return state_mod.sha256_text(json.dumps(dict(verdict_obj), sort_keys=True, separators=(",", ":"), ensure_ascii=False))
def _verdict_sha256_candidates(verdict_obj: Mapping[str, Any]) -> set[str]:
    d = dict(verdict_obj); return {
        compute_verdict_sha256(d),
        state_mod.sha256_text(json.dumps(d, sort_keys=True, ensure_ascii=False)),
        state_mod.sha256_text(json.dumps(d, sort_keys=True)),
    }
def _caps(ctx: HarnessContext) -> dict[str, Any]: return state_mod.read_json_file(ctx.state_root / "runtime-capabilities.json") or {}
def _emit_hit(ctx: HarnessContext, rule_id: str) -> None:
    if rule_id and ctx.is_valid_scope:
        with contextlib.suppress(Exception): state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rule_id, "source": "hook"})
def _emit_latency(ctx: HarnessContext, event: str, tool: str, t0: float) -> None:
    if ctx.is_valid_scope:
        with contextlib.suppress(Exception): state_mod.append_metric(ctx.main_project_root, "hook_latency_ms", {"event": event, "tool": tool or "none", "durationMs": round((time.perf_counter() - t0) * 1000.0, 3)})
def _emit_ledger(ctx: HarnessContext, conv: Mapping[str, Any], extra: Mapping[str, Any]) -> None:
    if ctx.is_valid_scope:
        with contextlib.suppress(Exception):
            state_mod.append_metric(ctx.main_project_root, "token_ledger", {
                "branch": ctx.branch, "modelCalls": int(conv.get("modelCalls", 0)), "toolCalls": int(conv.get("toolCalls", 0)),
                "denyCount": int(conv.get("denyCount", 0)), "denyRetryTurns": int(conv.get("denyRetryTurns", 0)),
                "fixedContextTokensEst": int(conv.get("fixedContextTokensEst", 0)), "toolResultBytesEst": int(conv.get("toolResultBytesEst", 0)),
                **extra,
            })
def _write_checked_stamp(state_dir: Path, schema_name: str, filename: str, payload: dict[str, Any]) -> None:
    ok, err = validate_stamp_payload(schema_name, payload)
    if not ok: raise ValueError(err)
    with state_mod.locked_state_file(state_dir, schema_name): state_mod.atomic_write_json(state_dir, filename, payload)
def _resolve_file_target(raw_path: str, base_ws: Path) -> tuple[Path, Path]:
    rp = str(Path.home()) + raw_path[1:] if (raw_path == "~" or raw_path.startswith("~/")) else (os.path.expanduser(raw_path) if re.match(r"^~[A-Za-z0-9_.-]+(?:/|$)", raw_path) else raw_path)
    if rp.startswith("~"): rp = "/nonexistent_home/" + rp[1:]
    logical = Path(os.path.normpath(str(Path(rp) if os.path.isabs(rp) else (base_ws / rp))))
    try: real = logical.resolve()
    except OSError:
        try: real = logical.parent.resolve() / logical.name if cg._safe_exists(logical.parent) else logical
        except OSError: real = logical
    return logical, real
def _rel_under(path: Path, root: Optional[Path]) -> Optional[str]:
    if root is None: return None
    with contextlib.suppress(Exception): rp = path.resolve() if cg._safe_exists(path) else (path.parent.resolve() / path.name if cg._safe_exists(path.parent) else Path(os.path.normpath(str(path)))); return rp.relative_to(root.resolve()).as_posix()
    return None
def _collect_strings(obj: Any, out: list[str]) -> None:
    if isinstance(obj, str): out.append(obj)
    elif isinstance(obj, Mapping):
        for v in obj.values(): _collect_strings(v, out)
    elif isinstance(obj, (list, tuple)):
        for it in obj: _collect_strings(it, out)
def _is_under_any_root(path: Path, roots: tuple[Path, ...]) -> bool:
    p_norm = os.path.normpath(str(path)); return any(p_norm == str(r) or p_norm.startswith(str(r).rstrip(os.sep) + os.sep) for r in roots)
def _resolve_run_command_cwd(tool_args: Mapping[str, Any], ctx: HarnessContext) -> tuple[Optional[Path], str]:
    raw_v = next((tool_args[k] for k in ("Cwd", "cwd", "WorkingDirectory", "working_directory") if k in tool_args and tool_args[k] is not None), None)
    if raw_v is None or (isinstance(raw_v, str) and not raw_v.strip()): return ctx.workspace, ""
    if not isinstance(raw_v, str): return None, "run_command Cwd must be a valid string path."
    logical_c, real_c = _resolve_file_target(raw_v.strip(), ctx.workspace); allowed = cg.resolve_allowed_project_roots(ctx)
    if not (_is_under_any_root(logical_c, allowed) and _is_under_any_root(real_c, allowed)): return None, f"run_command Cwd '{raw_v}' is outside allowed project/worktree roots."
    if ctx.git_common_dir is not None and _is_under_any_root(real_c, (ctx.git_common_dir.resolve(),)): return None, f"run_command Cwd '{raw_v}' inside .git directory is forbidden."
    return real_c, ""
def _result_failed(err_s: str, raw_res: Any) -> bool:
    if err_s: return True
    if isinstance(raw_res, dict) and (raw_res.get("exitCode") not in (None, 0) or raw_res.get("returncode") not in (None, 0) or raw_res.get("isError") or raw_res.get("error")): return True
    txt = raw_res if isinstance(raw_res, str) else json.dumps(raw_res or "", ensure_ascii=False); return bool(re.search(r"(?:command exited with code|exit code:?)\s+[1-9]\d*", txt, re.IGNORECASE) or re.search(r"(?:^|\n)\s*(?:npm ERR!|ERR_PNPM|error NU\d+|fatal:)", txt))
def _pin_local_merge_command(cmd_str: str, cmd_cwd: Path, h_oid: str) -> str:
    if not state_mod.HEX_OID_RE.fullmatch(h_oid): return ""
    try: parsed = sp.analyze_shell_command(cmd_str, cmd_cwd)
    except Exception: return ""
    if len(parsed.segments) != 1 or parsed.segments[0].wrappers or parsed.segments[0].redirects: return ""
    argv = list(parsed.segments[0].argv)
    if not argv or os.path.basename(argv[0]) != "git": return ""
    gi, sub_i = 1, -1
    while gi < len(argv):
        if argv[gi] == "--": sub_i = gi + 1 if gi + 1 < len(argv) else -1; break
        mm = sp._match_opt(argv, gi, ("-C", "-c"), (*sp._pfx_longs("--config-env", 3), *sp._pfx_longs("--git-dir", 3), *sp._pfx_longs("--work-tree", 3), "--namespace", "--super-prefix", "--attr-source"))
        if mm: gi = mm[2]; continue
        if argv[gi].startswith("-"): gi += 1; continue
        sub_i = gi; break
    if sub_i < 0 or sub_i >= len(argv) or argv[sub_i] != "merge": return ""
    mi, stop, pos_idx = sub_i + 1, False, []
    while mi < len(argv):
        a = argv[mi]
        if not stop and a == "--": stop, mi = True, mi + 1; continue
        if not stop:
            mo = sp._match_opt(argv, mi, ("-m", "-s", "-X", "-F"), ("--message", "--strategy", "--strategy-option", "--file"))
            if mo: mi = mo[2]; continue
            if a.startswith("-"): mi += 1; continue
        pos_idx.append(mi); mi += 1
    if len(pos_idx) != 1: return ""
    argv[pos_idx[0]] = h_oid; return " ".join(shlex.quote(x) for x in argv)
def _is_valid_verdict_obj(obj: Any) -> bool:
    if not isinstance(obj, dict) or set(obj.keys()) != {"verdict", "criticalCount", "importantCount", "summary", "findings"}: return False
    v, cc, ic, sm, fnds = obj.get("verdict"), obj.get("criticalCount"), obj.get("importantCount"), obj.get("summary"), obj.get("findings")
    if v not in ("PASS", "FAIL") or any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in (cc, ic)) or not isinstance(sm, str) or not isinstance(fnds, list): return False
    if v == "PASS" and (cc != 0 or ic != 0): return False
    req_f, allow_f = {"id", "severity", "file", "line", "message"}, {"id", "severity", "file", "line", "ruleId", "dimension", "message"}
    for item in fnds:
        if not isinstance(item, dict) or not req_f.issubset(item.keys()) or not set(item.keys()).issubset(allow_f): return False
        if item.get("severity") not in ("Critical", "Important", "Minor") or isinstance(item.get("line"), bool) or not isinstance(item.get("line"), int) or item["line"] < 0: return False
    return True
def _handle_session_start(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> dict[str, Any]:
    ref_st = state_mod.install_reference_transaction(ctx.workspace, strict=False) if ctx.git_common_dir is not None else "not_git"
    if ctx.git_common_dir is not None and not (ctx.state_root / "pinned-origin.json").is_file():
        u_res = state_mod.run_git(ctx.workspace, ["remote", "get-url", "origin"])
        if u_res.returncode == 0 and u_res.stdout.strip() and not cg._is_local_or_same_repo_url(u_res.stdout.strip(), ctx.workspace, ctx.git_common_dir, is_remote_url=True): state_mod.atomic_write_json(ctx.state_root, "pinned-origin.json", {"originUrl": u_res.stdout.strip(), "pinnedAt": state_mod.utc_now_iso()})
    closed = state_mod.detect_merged_lifecycles(ctx); refreshed = plan_guard.refresh_phase_brief_if_stale(ctx); has_agents = (ctx.main_project_root / "AGENTS.md").is_file(); track = state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}; t_cls = str(track.get("class") or "unset"); brief_rel = f".harness/state/{ctx.branch_slug}/phase-brief.md" if (ctx.branch_state_dir / "phase-brief.md").is_file() else ""; cli = f"python3 {ctx.cli_path}"; warns: list[str] = []
    if not has_agents: warns.append(f"AGENTS.md missing (Run: {cli} doctor --fix --only agents-md)")
    if (ctx.branch_state_dir / "pr-audit-pending.json").is_file(): warns.append("pending Post-PR audit")
    if ctx.git_common_dir is not None and ref_st not in ("installed", "unchanged", "updated", "chained"): warns.append(f"ref-tx={ref_st}")
    parts = [f"[alps-agy-harness] cli={cli}", f"branch={ctx.branch}", f"track={t_cls}"]
    if brief_rel: parts.append(f"brief={brief_rel}")
    if warns: parts.append("WARN: " + "; ".join(warns))
    sys_msg = " | ".join(parts); fixed_bytes = sum(len(p.read_bytes()) for p in (ctx.plugin_root / "rules" / "AGENTS.md", ctx.main_project_root / "AGENTS.md") if p.is_file())
    if conv_id: state_mod.update_conv_state(ctx.main_project_root, conv_id, lambda d: d.__setitem__("fixedContextTokensEst", max(1, fixed_bytes // 4)))
    msg_obj: dict[str, Any] = {"systemMessage": sys_msg}
    if _caps(ctx).get("sessionStartUserMarkdownSupported") is not False:
        ready = config_mod.provider_readiness(ctx.main_project_root, config=ctx.config, conv_id=conv_id); prov_md = ", ".join(f"`{k}`={'OK' if v.get('ready') else 'OFF'} ({v.get('model')})" for k, v in ready.items()); extra = [f"- Providers: {prov_md}", f"- Modes: `routing={ctx.config.get('routingProfile')}`, `walkthrough={ctx.config.get('walkthrough')}`, `glossary={ctx.config.get('glossary')}`"]
        if closed: extra.append(f"- Closed merged PR lifecycles: `{', '.join(closed)}`")
        if refreshed: extra.append(f"- Refreshed stale `{brief_rel}`")
        msg_obj["metadata"] = {"user_markdown": "### Alps Antigravity Harness\n" + "\n".join(extra)}
    return {"injectSteps": [{"systemMessage": msg_obj}]}
def _handle_pre_invocation(ctx: HarnessContext, conv_id: str) -> dict[str, Any]:
    cid = conv_id or "default"; conv = state_mod.load_conv_state(ctx.main_project_root, cid); injected_prev = list(conv.get("injectedPlatforms") or []); pending = [p for p in (conv.get("pendingPlatforms") or []) if p in PLATFORM_IDS and p not in injected_prev]; blocks, newly_inj = [], []
    if pending:
        pfile = ctx.plugin_root / "skills" / "spec-governance" / "references" / "platform-contracts.md"
        if pfile.is_file():
            md_txt = pfile.read_text(encoding="utf-8", errors="replace")
            for pid in pending:
                blk = extract_jit_block(md_txt, pid)
                if blk: blocks.append(blk); newly_inj.append(pid)
    def _upd(d: dict[str, Any]) -> None:
        d["modelCalls"] = int(d.get("modelCalls", 0)) + 1
        if newly_inj: d["injectedPlatforms"] = list(dict.fromkeys([*(d.get("injectedPlatforms") or []), *newly_inj]))
    state_mod.update_conv_state(ctx.main_project_root, cid, _upd)
    if blocks and _caps(ctx).get("preInvocationInjectSupported") is not False: return {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(blocks)}}]}
    return {}
def _extract_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}; name = str(tc.get("name") or payload.get("tool_name") or "").strip(); targs = tc.get("args") if isinstance(tc.get("args"), dict) else (payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}); return name, targs
def _handle_pre_tool(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> tuple[str, dict[str, Any]]:
    tool_name, tool_args = _extract_call(payload); cid, cli = (conv_id or "default"), f"python3 {ctx.cli_path}"; conv = state_mod.load_conv_state(ctx.main_project_root, cid); detected_plat: Optional[str] = None
    def _finalize(decision: str, out: dict[str, Any], rule_id: str = "") -> tuple[str, dict[str, Any]]:
        if rule_id: _emit_hit(ctx, rule_id)
        def _upd(d: dict[str, Any]) -> None:
            d["toolCalls"] = int(d.get("toolCalls", 0)) + 1
            if decision == "deny":
                if d.get("lastToolDenied"): d["denyRetryTurns"] = int(d.get("denyRetryTurns", 0)) + 1
                d["denyCount"], d["lastToolDenied"] = int(d.get("denyCount", 0)) + 1, True
            else: d["lastToolDenied"] = False
            if decision != "deny" and detected_plat and detected_plat not in (d.get("pendingPlatforms") or []): d["pendingPlatforms"] = [*(d.get("pendingPlatforms") or []), detected_plat]
        updated = state_mod.update_conv_state(ctx.main_project_root, cid, _upd); _emit_ledger(ctx, updated, {"event": "pre-tool", "tool": tool_name or "unknown", "decision": decision}); return tool_name, out
    def _deny_t(reason: str, run_cmd: str, rule_id: str, emit_r: bool = True) -> tuple[str, dict[str, Any]]:
        msg = reason.strip()
        if "Run: " not in msg: msg = f"{msg} Run: {run_cmd}"
        return _finalize("deny", {"decision": "deny", "reason": msg}, (rule_id if emit_r else ""))
    def _ask_t(reason: str, rule_id: str, emit_r: bool = True) -> tuple[str, dict[str, Any]]:
        return _finalize("force_ask", {"decision": "force_ask", "reason": reason.strip()}, (rule_id if emit_r else ""))
    if tool_name in READONLY_TOOLS: return _finalize("allow", {})
    if tool_name == "call_mcp_tool":
        srv, tnm = str(tool_args.get("ServerName") or "").strip(), str(tool_args.get("ToolName") or "").strip()
        if tnm in ALLOWED_READONLY_MCP.get(srv, frozenset()): return _finalize("allow", {})
        return _ask_t(f"External mutating MCP tool '{srv}:{tnm}' requires explicit user approval.", "HOOK-MCP-MUTATE")
    if tool_name in ("read_file", "write_file", "edit_file"):
        raw_p = str(tool_args.get("Path") or "").strip()
        if not raw_p: return _deny_t(f"{tool_name} missing Path.", f"{cli} doctor", "HOOK-FILE-PATH")
        logical_p, real_p = _resolve_file_target(raw_p, ctx.workspace); rels_low = [normalize_rel_path(r).lower() for p in (logical_p, real_p) for root in (ctx.main_project_root, ctx.workspace) for r in (_rel_under(p, root),) if r]; git_rels = [normalize_rel_path(r).lower() for p in (logical_p, real_p) for r in (_rel_under(p, ctx.git_common_dir),) if r]; ws_rel = _rel_under(real_p, ctx.workspace) or _rel_under(logical_p, ctx.workspace) or normalize_rel_path(raw_p); main_rel = _rel_under(real_p, ctx.main_project_root) or _rel_under(logical_p, ctx.main_project_root) or ""; detected_plat = detect_platform_for_path(ws_rel, project_root=ctx.workspace) or (detect_platform_for_path(ws_rel, project_root=ctx.main_project_root) if ctx.workspace != ctx.main_project_root else None)
        if any(r == ".harness/secrets.env" or r.endswith("/.harness/secrets.env") for r in rels_low) or logical_p.name.lower() == "secrets.env" and ".harness" in [x.lower() for x in logical_p.parts]: return _deny_t("Agent access to .harness/secrets.env is strictly forbidden.", f"{cli} doctor", "HOOK-SECRETS-ENV")
        if tool_name == "read_file": return _finalize("allow", {})
        if conv.get("subagentTier") == "auditor" or str(conv.get("activeSubagentRole") or "").endswith(("auditor", "reviewer")): return _deny_t(f"Read-only auditor cannot invoke '{tool_name}'.", "git status", "HOOK-AUDITOR-READONLY")
        hook_dirs = cg.resolve_git_hooks_dirs(ctx); hits_hook_dir = any(_is_under_any_root(p, hook_dirs) for p in (logical_p, real_p)) if hook_dirs else False
        if hits_hook_dir or any(cg.is_global_git_or_shell_config(p, raw_p) for p in (logical_p, real_p)) or any(r in (".git/packed-refs", ".git/head", ".git/config") or r.startswith((".git/refs/", ".git/hooks/", ".git/worktrees/")) for r in rels_low) or any(g in ("packed-refs", "head", "config") or g.startswith(("refs/", "hooks/", "worktrees/")) for g in git_rels): return _deny_t("Direct modification of git refs, active hooks directory, or git config is forbidden.", "git status", "direct_write_dot_git_refs_or_packed_refs")
        allowed_roots = cg.resolve_allowed_project_roots(ctx); is_artifact_write = False
        if isinstance(tool_args.get("ArtifactMetadata"), dict): brain_root = Path(os.path.normpath(os.path.expanduser("~/.gemini/antigravity/brain"))); is_artifact_write = _is_under_any_root(logical_p, (brain_root,)) and _is_under_any_root(real_p, (brain_root,))
        if not is_artifact_write and not (_is_under_any_root(logical_p, allowed_roots) and _is_under_any_root(real_p, allowed_roots)): return _deny_t(f"Direct file write outside allowed project/worktree roots ('{raw_p}') is forbidden.", "git status", "HOOK-WRITE-OUTSIDE-PROJECT")
        if any(r in (".harness", ".harness/config.json", ".harness/evolution.jsonl", ".harness/mutation.json", ".harness/metrics.jsonl", ".harness/state") or r.startswith(".harness/state/") for r in rels_low): return _deny_t(f"Direct agent modification of protected harness file '{raw_p}' is forbidden.", f"{cli} doctor", "HOOK-HARNESS-WRITE")
        before_txt = real_p.read_text(encoding="utf-8", errors="replace") if real_p.is_file() else ""; added_frags: list[str] = []
        if tool_name == "write_file":
            if not set(tool_args.keys()).issubset({"Path", "Content", "Overwrite", "Append", "ArtifactMetadata"}) or not isinstance(tool_args.get("Content"), str): return _deny_t("write_file requires strict {Path, Content, ...} schema without ambiguous content keys.", f"{cli} doctor", "HOOK-FILE-SCHEMA")
            cnt = tool_args["Content"]; after_txt = (before_txt + cnt) if tool_args.get("Append") is True else cnt; added_frags.append(cnt)
        else:
            after_txt = before_txt
            if not set(tool_args.keys()).issubset({"Path", "Edits", "Target", "Replacement", "ArtifactMetadata"}): return _deny_t("edit_file contains unrecognized or ambiguous schema keys.", f"{cli} doctor", "HOOK-FILE-SCHEMA")
            has_edits, has_tr = ("Edits" in tool_args), ("Target" in tool_args or "Replacement" in tool_args)
            if has_edits == has_tr: return _deny_t("edit_file must specify exclusively either 'Edits' or ('Target' and 'Replacement').", f"{cli} doctor", "HOOK-FILE-SCHEMA")
            if has_edits:
                eds = tool_args.get("Edits")
                if not isinstance(eds, list) or not eds or not all(isinstance(e, dict) and set(e.keys()) == {"Target", "Replacement"} and isinstance(e.get("Target"), str) and isinstance(e.get("Replacement"), str) for e in eds): return _deny_t("edit_file 'Edits' must be a non-empty list of strict {Target, Replacement} string pairs.", f"{cli} doctor", "HOOK-FILE-SCHEMA")
                for ed in eds: ts, rs = ed["Target"], ed["Replacement"]; after_txt = after_txt.replace(ts, rs) if ts else (after_txt + rs); added_frags.append(rs)
            elif isinstance(tool_args.get("Target"), str) and isinstance(tool_args.get("Replacement"), str): ts, rs = tool_args["Target"], tool_args["Replacement"]; after_txt = after_txt.replace(ts, rs) if ts else (after_txt + rs); added_frags.append(rs)
            else: return _deny_t("edit_file missing valid string Target/Replacement fields.", f"{cli} doctor", "HOOK-FILE-SCHEMA")
        for k_ex, v_ex in tool_args.items():
            if k_ex != "Path": _collect_strings(v_ex, added_frags)
        if normalize_rel_path(main_rel).lower() == "agents.md":
            sp_b, sp_a = state_mod.split_agents_md(before_txt), state_mod.split_agents_md(after_txt)
            if not sp_a.marker_valid or (sp_b.has_markers and (not sp_a.has_markers or sp_a.evolved_sha256 != sp_b.evolved_sha256)) or (not sp_b.has_markers and sp_a.has_markers): return _deny_t("HARNESS_EVOLVED block is sha256-locked; markers and evolved rules can only be updated via harness evolve.", f"{cli} evolve --propose", "HOOK-EVOLVED-SHA256-LOCK")
        t_track = (state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}).get("class")
        if t_track == "pr_review": return _deny_t("Track 'pr_review' is strictly read-only.", f"{cli} track --class small_change", "HOOK-PR-REVIEW-READONLY")
        wt_top, _, _ = state_mod.resolve_git_roots(real_p.parent); eff_branch = state_mod.get_branch_name(wt_top) if wt_top is not None else ctx.branch
        if eff_branch.lower() in PROTECTED_BRANCHES:
            n_ws, n_main = normalize_rel_path(ws_rel).lower(), normalize_rel_path(main_rel).lower(); is_allowed_on_main = (n_main == "agents.md" and n_ws == "agents.md") or n_ws in ("product.md", "design.md") or n_ws.startswith(("docs/superpowers/specs/", "docs/canon/"))
            if not is_allowed_on_main: return _deny_t(f"Direct writes to '{normalize_rel_path(ws_rel)}' on protected branch '{eff_branch}' are forbidden.", "git switch -c feat/topic", "HOOK-PROTECTED-BRANCH-WRITE")
        if ctx.config.get("glossary") == "on" and stamps_mod.is_glossary_scoped_doc(ws_rel) and not stamps_mod.has_glossary_section(after_txt): return _deny_t(f"Document '{ws_rel}' must end with a non-empty Technical Glossary / Teknik Terimler Sözlüğü section.", f"{cli} verify-pr-stamps", "HOOK-GLOSSARY-REQUIRED")
        norm_ws = normalize_rel_path(ws_rel)
        if not stamps_mod.is_test_file(norm_ws):
            before_lines = set(before_txt.splitlines()); delta_lines = "\n".join(ln for ln in after_txt.splitlines() if ln not in before_lines); scan_blob = "\n".join([*added_frags, delta_lines])
            if PRIV_KEY_RE.search(scan_blob) or (PRIV_KEY_RE.search(after_txt) and not PRIV_KEY_RE.search(before_txt)): return _deny_t("Hardcoded private key PEM block detected in non-test file.", "git status", "HOOK-SEC-PRIVATE-KEY")
            if not norm_ws.lower().endswith(NON_CODE_EXTS):
                if EVAL_CALL_RE.search(scan_blob): return _deny_t("Dynamic eval() detected in production code.", "git status", "HOOK-SEC-EVAL")
                if XSS_SINK_RE.search(scan_blob): return _deny_t("Unsafe dangerouslySetInnerHTML sink detected in production code.", "git status", "HOOK-SEC-XSS")
                if SQLI_CONCAT_RE.search(scan_blob) or SQLI_FSTR_RE.search(scan_blob): return _deny_t("Raw SQL string concatenation/interpolation detected; use parameterized queries.", "git status", "HOOK-SEC-SQLI")
                if BYPASS_TRUST_RE.search(scan_blob): return _ask_t("Angular DomSanitizer bypassSecurityTrust* requires explicit user security review.", "HOOK-SEC-BYPASS-TRUST")
        return _finalize("allow", {})
    if tool_name == "run_command":
        cmd_cwd, cwd_err = _resolve_run_command_cwd(tool_args, ctx)
        if cmd_cwd is None: return _deny_t(cwd_err, "git status", "HOOK-CWD-OUTSIDE-PROJECT")
        cmd_str = str(tool_args.get("CommandLine") or tool_args.get("command") or ""); dec = cg.evaluate_command(cmd_str, ctx, conv_state=conv, base_cwd=cmd_cwd)
        if dec.decision == "deny": return _deny_t(dec.reason, "git status", dec.rule_id, emit_r=False)
        if dec.decision == "force_ask": return _ask_t(dec.reason, dec.rule_id, emit_r=False)
        if dec.pr_intent_mode in ("remote", "local"):
            p_ws = dec.pr_intent_workspace or cmd_cwd; p_br = dec.pr_intent_branch or ctx.branch; p_ref = p_br if dec.pr_intent_mode == "local" else "HEAD"; p_dir = ctx.state_root / state_mod.slugify_branch(p_br); now, h_oid, c_sha = state_mod.utc_now_iso(), (dec.pr_intent_head_oid or state_mod.get_head_oid(p_ws, p_ref)), state_mod.compute_code_tree_sha(p_ws, p_ref)
            if "UNBORN" not in (h_oid, c_sha):
                _write_checked_stamp(p_dir, "pr-create-intent", "pr-create-intent.json", {"branch": p_br, "headOid": h_oid, "codeTreeSha": c_sha, "mode": dec.pr_intent_mode, "conversationId": cid, "timestamp": now}); _write_checked_stamp(p_dir, "pr-lifecycle", "pr-lifecycle.json", {"branch": p_br, "headOid": h_oid, "mode": dec.pr_intent_mode, "status": "open", "timestamp": now})
                if dec.pr_intent_mode == "local" and _caps(ctx).get("preToolUseOverwriteSupported") is not False:
                    pin_cmd = _pin_local_merge_command(cmd_str.strip(), cmd_cwd, h_oid)
                    if not pin_cmd or pin_cmd == cmd_str.strip() or cg.evaluate_command(pin_cmd, ctx, conv_state=conv, is_second_pass=True, base_cwd=cmd_cwd).decision != "allow": return _deny_t("Failed to bind local fast-forward merge to verified commit OID.", "git status", "HOOK-MERGE-PIN-FAILED")
                    cmd_key = "command" if ("command" in tool_args and "CommandLine" not in tool_args) else "CommandLine"; return _finalize("allow", {"decision": "allow", "overwrite": {**tool_args, cmd_key: pin_cmd}})
        if dec.overwrite_command: cmd_key = "command" if ("command" in tool_args and "CommandLine" not in tool_args) else "CommandLine"; return _finalize("allow", {"decision": "allow", "overwrite": {**tool_args, cmd_key: dec.overwrite_command}})
        return _finalize("allow", {})
    if tool_name == "invoke_subagent":
        if str(tool_args.get("Workspace") or tool_args.get("workspace") or "").strip().lower() == "branch": return _deny_t("Subagent Workspace='branch' is forbidden; use init-worktrees linked worktrees.", f"{cli} init-worktrees --plan PLAN.md", "HOOK-WORKSPACE-BRANCH")
        tnm = str(tool_args.get("TypeName") or "").strip(); short_t = tnm.split(":", 1)[-1].split("_", 1)[-1] if ("_" in tnm or ":" in tnm) else tnm
        if short_t not in AUDITOR_PROFILES and tnm in AUDITOR_PROFILES: short_t = tnm
        prompt = str(tool_args.get("Prompt") or "")
        if short_t in AUDITOR_PROFILES:
            tier, eff = AUDITOR_PROFILES[short_t]
            if short_t == "pr-auditor" and ctx.config.get("review", {}).get("prAuditorMode") == "hybrid" and (ctx.branch_state_dir / "pr-review-pass.json").is_file(): eff = "HYBRID"
            hdr = f"[TIER: {tier}] [EFFORT_PROFILE: {eff}]"
            if not prompt.startswith(hdr) and _caps(ctx).get("preToolUseOverwriteSupported") is not False: return _finalize("allow", {"decision": "allow", "overwrite": {**tool_args, "Prompt": f"{hdr}\n{prompt}"}})
            return _finalize("allow", {})
        if short_t not in ("browser", "image-generator") and not re.search(r"\[TIER:\s*[A-Za-z0-9_-]+\]", prompt): return _deny_t("Dynamic subagent invocation requires an explicit '[TIER: ...]' header in Prompt.", f"{cli} doctor", "HOOK-SUBAGENT-TIER")
        return _finalize("allow", {})
    if tool_name == "run_workflow":
        if str(tool_args.get("Workspace") or tool_args.get("workspace") or "").strip().lower() == "branch": return _deny_t("Workflow Workspace='branch' is forbidden.", f"{cli} init-worktrees --plan PLAN.md", "HOOK-WORKSPACE-BRANCH")
        wf_cwd, wf_cwd_err = _resolve_run_command_cwd(tool_args, ctx)
        if wf_cwd is None: return _deny_t(wf_cwd_err, "git status", "HOOK-CWD-OUTSIDE-PROJECT")
        t_ctx = cg._target_ctx_for(ctx, wf_cwd); a_step = state_mod.read_json_file(t_ctx.branch_state_dir / "agent-step.json")
        if isinstance(a_step, dict):
            kind = str(a_step.get("kind") or "pre-pr")
            if tool_args.get("Script"): return _deny_t("Inline run_workflow 'Script' is forbidden while agent-step.json is pending; pass ScriptPath.", f"{cli} review --kind {kind} --resume", "HOOK-WORKFLOW-INLINE")
            inflight_p = t_ctx.branch_state_dir / "workflow-inflight.json"; inflight = state_mod.read_json_file(inflight_p); now_ep = time.time()
            if isinstance(inflight, dict) and inflight.get("nonce") == a_step.get("nonce") and (now_ep - float(inflight.get("startedAtEpoch") or 0.0)) < INFLIGHT_TTL_SEC: return _deny_t("Concurrent second run_workflow call is forbidden while agent-step is in flight.", f"{cli} review --kind {kind} --resume", "HOOK-WORKFLOW-CONCURRENT")
            raw_sp, exp_sp = str(tool_args.get("ScriptPath") or "").strip(), str(a_step.get("scriptPath") or "").strip()
            if not raw_sp or not exp_sp: return _deny_t("run_workflow missing ScriptPath for pending agent-step.json.", f"{cli} review --kind {kind} --prepare", "HOOK-WORKFLOW-PATH")
            _, real_sp = _resolve_file_target(raw_sp, wf_cwd); _, real_exp = _resolve_file_target(exp_sp, t_ctx.workspace)
            if real_sp != real_exp or not real_sp.is_file() or state_mod.sha256_bytes(real_sp.read_bytes()) != a_step.get("scriptSha256"): return _deny_t("run_workflow ScriptPath or scriptSha256 does not match pending agent-step.json.", f"{cli} review --kind {kind} --prepare", "HOOK-WORKFLOW-SHA256")
            with contextlib.suppress(OSError): (t_ctx.branch_state_dir / "workflow-verdict.json").unlink()
            state_mod.atomic_write_json(t_ctx.branch_state_dir, "workflow-inflight.json", {"nonce": str(a_step.get("nonce") or ""), "conversationId": cid, "stepIdx": payload.get("stepIdx"), "startedAtEpoch": now_ep})
        return _finalize("allow", {})
    return _ask_t(f"Unrecognized mutating tool '{tool_name}' requires explicit user approval.", "HOOK-UNKNOWN-TOOL")
def _handle_post_tool(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> tuple[str, dict[str, Any]]:
    tool_name, tool_args = _extract_call(payload); cid, err_s = (conv_id or "default"), str(payload.get("error") or "").strip(); raw_res = payload.get("result") if "result" in payload else payload.get("tool_response"); res_txt = raw_res if isinstance(raw_res, str) else json.dumps(raw_res or "", ensure_ascii=False); res_bytes = len(res_txt.encode("utf-8")); state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("toolResultBytesEst", int(d.get("toolResultBytesEst", 0)) + res_bytes))
    if tool_name == "run_workflow":
        wf_cwd, _ = _resolve_run_command_cwd(tool_args, ctx); eff_wf_cwd = wf_cwd or ctx.workspace; t_ctx = cg._target_ctx_for(ctx, eff_wf_cwd); inflight_p = t_ctx.branch_state_dir / "workflow-inflight.json"; inflight = state_mod.read_json_file(inflight_p)
        with contextlib.suppress(OSError): inflight_p.unlink()
        a_step = state_mod.read_json_file(t_ctx.branch_state_dir / "agent-step.json"); raw_sp, exp_sp = str(tool_args.get("ScriptPath") or "").strip(), str((a_step or {}).get("scriptPath") or "").strip()
        if isinstance(a_step, dict) and raw_sp and exp_sp:
            _, real_sp = _resolve_file_target(raw_sp, eff_wf_cwd); _, real_exp = _resolve_file_target(exp_sp, t_ctx.workspace)
            if real_sp == real_exp:
                sha_ok = real_sp.is_file() and state_mod.sha256_bytes(real_sp.read_bytes()) == a_step.get("scriptSha256"); wv_path = t_ctx.branch_state_dir / "workflow-verdict.json"; wv = state_mod.read_json_file(wv_path); pack_match = not (isinstance(wv, dict) and "packSha256" in wv and "packSha256" in a_step and wv.get("packSha256") != a_step.get("packSha256")); step_idx = payload.get("stepIdx"); step_ok = not isinstance(step_idx, bool) and isinstance(step_idx, int) and step_idx >= 0 and isinstance(wv, dict) and not isinstance(wv.get("stepIndex"), bool) and isinstance(wv.get("stepIndex"), int) and wv.get("stepIndex") == step_idx; started_ep = float(inflight.get("startedAtEpoch") or 0.0) if (isinstance(inflight, dict) and inflight.get("nonce") == a_step.get("nonce")) else None; mtime_ok = started_ep is not None and wv_path.is_file() and wv_path.stat().st_mtime >= (started_ep - 1.0); verdict_obj = wv.get("verdict") if isinstance(wv, dict) else None; r_sha = str((wv or {}).get("resultSha256") or ""); m_stdout_sha = HEX64_FIND_RE.search(res_txt); stdout_sha_ok = m_stdout_sha is not None and m_stdout_sha.group(1) == r_sha; wv_ok = (
                    not _result_failed(err_s, raw_res) and sha_ok and step_ok and mtime_ok and pack_match and isinstance(wv, dict)
                    and validate_stamp_payload("workflow-verdict", wv)[0] and wv.get("nonce") == a_step.get("nonce")
                    and _is_valid_verdict_obj(verdict_obj) and r_sha in _verdict_sha256_candidates(verdict_obj) and stdout_sha_ok
                ); now = state_mod.utc_now_iso()
                with contextlib.suppress(OSError): wv_path.unlink()
                if not wv_ok: state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastAgentStep", {"status": "failed", "reason": "insufficient_evidence", "error": err_s or "invalid_workflow_verdict", "nonce": a_step.get("nonce"), "updatedAt": now}))
                else:
                    assert isinstance(wv, dict) and isinstance(step_idx, int)
                    wf_exec = {"kind": str(a_step.get("kind") or "pre-pr"), "nonce": str(a_step["nonce"]), "stepIdx": step_idx, "scriptSha256": str(a_step["scriptSha256"]), "verdict": wv["verdict"], "resultSha256": r_sha, "verifiedAt": now, **({"round": int(a_step["round"])} if type(a_step.get("round")) is int else {}), **({"packSha256": str(a_step["packSha256"])} if a_step.get("packSha256") else {})}
                    _write_checked_stamp(t_ctx.branch_state_dir, "workflow-executed", "workflow-executed.json", wf_exec); state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastAgentStep", {"status": "ok", "nonce": a_step["nonce"], "updatedAt": now}))
        return tool_name, {}
    if tool_name == "run_command" and not _result_failed(err_s, raw_res):
        cmd_cwd, _ = _resolve_run_command_cwd(tool_args, ctx); eff_cmd_cwd = cmd_cwd or ctx.workspace; cmd_str = str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip()
        try: parsed = sp.analyze_shell_command(cmd_str, eff_cmd_cwd) if cmd_str else None
        except Exception: parsed = None
        segs = parsed.segments if parsed else []; m_url = re.search(r"https://github\.com/[^\s\"']+/pull/\d+", res_txt)
        for seg in segs:
            if not seg.argv: continue
            cb = os.path.basename(seg.argv[0]); gh_kind = sp.parse_gh_invocation(seg.argv, seg.arg_dynamic).get("kind") if cb == "gh" else ""; git_inv = sp.parse_git_invocation(seg)
            if gh_kind == "pr_create":
                t_ctx = cg._target_ctx_for(ctx, seg.cwd); p_dir = ctx.state_root / state_mod.slugify_branch(t_ctx.branch); ip = p_dir / "pr-create-intent.json"; intent = state_mod.read_json_file(ip); now, h_oid, c_sha = state_mod.utc_now_iso(), state_mod.get_head_oid(t_ctx.workspace), state_mod.compute_code_tree_sha(t_ctx.workspace)
                if isinstance(intent, dict) and intent.get("headOid") != h_oid: _emit_hit(ctx, "HOOK-PR-OID-DRIFT"); base_int = None
                else: base_int = intent if (isinstance(intent, dict) and intent.get("conversationId") in (cid, "")) else ({"branch": t_ctx.branch, "headOid": h_oid, "codeTreeSha": c_sha, "mode": "remote", "conversationId": cid, "timestamp": now} if (intent is None and "UNBORN" not in (h_oid, c_sha)) else None)
                with contextlib.suppress(OSError): ip.unlink()
                if base_int is not None: _write_checked_stamp(p_dir, "pr-audit-pending", "pr-audit-pending.json", {**base_int, "stopRetries": 0, "auditDispatched": False, **({"prUrl": m_url.group(0)} if m_url else {})}); _write_checked_stamp(p_dir, "pr-lifecycle", "pr-lifecycle.json", {"branch": t_ctx.branch, "headOid": h_oid, "mode": "remote", "status": "open", "timestamp": now})
            elif git_inv and git_inv.subcommand == "merge" and "--ff-only" in git_inv.subcommand_args:
                m_pos = cg._git_pos(git_inv.subcommand_args, ("-m", "-s", "-X", "-F"), ("--message", "--strategy", "--strategy-option", "--file"))
                if len(m_pos) == 1:
                    dal = cg._clean_ref_short(m_pos[0])
                    if state_mod.HEX_OID_RE.fullmatch(dal) and ctx.state_root.is_dir():
                        for entry in sorted(ctx.state_root.iterdir()):
                            cand_int = state_mod.read_json_file(entry / "pr-create-intent.json") if (entry.is_dir() and not entry.is_symlink()) else None
                            if isinstance(cand_int, dict) and cand_int.get("headOid") == dal and cand_int.get("branch"): dal = str(cand_int["branch"]); break
                    for tdir in git_inv.target_dirs:
                        b_res = cg._run_git_target(tdir, git_inv.git_dir, ["symbolic-ref", "--quiet", "--short", "HEAD"])
                        if b_res.returncode == 0 and b_res.stdout.strip().lower() in PROTECTED_BRANCHES and dal.lower() not in PROTECTED_BRANCHES:
                            p_dir = ctx.state_root / state_mod.slugify_branch(dal); ip = p_dir / "pr-create-intent.json"; intent = state_mod.read_json_file(ip); t_ctx = cg._target_ctx_for(ctx, tdir); now, h_oid, c_sha = state_mod.utc_now_iso(), state_mod.get_head_oid(t_ctx.workspace, dal), state_mod.compute_code_tree_sha(t_ctx.workspace, dal)
                            if isinstance(intent, dict) and intent.get("headOid") != h_oid: _emit_hit(ctx, "HOOK-PR-OID-DRIFT"); base_int = None
                            else: base_int = intent if (isinstance(intent, dict) and intent.get("conversationId") in (cid, "")) else ({"branch": dal, "headOid": h_oid, "codeTreeSha": c_sha, "mode": "local", "conversationId": cid, "timestamp": now} if (intent is None and "UNBORN" not in (h_oid, c_sha)) else None)
                            with contextlib.suppress(OSError): ip.unlink()
                            if base_int is not None: _write_checked_stamp(p_dir, "pr-audit-pending", "pr-audit-pending.json", {**base_int, "stopRetries": 0, "auditDispatched": False}); _write_checked_stamp(p_dir, "pr-lifecycle", "pr-lifecycle.json", {"branch": dal, "headOid": h_oid, "mode": "local", "status": "open", "timestamp": now})
            elif gh_kind == "pr_merge":
                t_ctx = cg._target_ctx_for(ctx, seg.cwd); cres = close_lifecycle(t_ctx, branch=t_ctx.branch, mode="remote")
                if cres.ok or cres.summary == "module-not-loaded":
                    if cres.summary == "module-not-loaded": state_mod.append_metric(ctx.main_project_root, "lifecycle_closed", {"branch": t_ctx.branch, "mode": "remote", "escapeCount": 0})
                    lc = state_mod.read_json_file(t_ctx.branch_state_dir / "pr-lifecycle.json")
                    if isinstance(lc, dict) and lc.get("status") != "closed": lc["status"], lc["closedAt"] = "closed", state_mod.utc_now_iso(); state_mod.atomic_write_json(t_ctx.branch_state_dir, "pr-lifecycle.json", lc)
                g_bin = os.environ.get("HARNESS_GRAPHIFY_BIN") or shutil.which("graphify")
                if g_bin and (t_ctx.workspace / "graphify-out").is_dir():
                    with contextlib.suppress(Exception):
                        ctx.logs_dir.mkdir(parents=True, exist_ok=True); gp = subprocess.run([g_bin, "--update", "--no-viz"], cwd=t_ctx.workspace, capture_output=True, text=True, timeout=15)
                        with open(ctx.logs_dir / "graphify-hook.log", "a", encoding="utf-8") as lfh: lfh.write(f"[{state_mod.utc_now_iso()}] rc={gp.returncode}\n{gp.stdout}{gp.stderr}\n")
        if len(segs) == 1 and segs[0].argv and _caps(ctx).get("postToolUseOverwriteResultSupported") is not False:
            a0, rest_a = os.path.basename(segs[0].argv[0]), segs[0].argv[1:]; pkgs, _ = sp.extract_install_packages(segs[0].argv, segs[0].cwd); is_comp = (a0 in ("npm", "pnpm", "yarn", "bun") and rest_a[:1] in (["install"], ["ci"], ["i"]) and not pkgs) or (a0 == "dotnet" and rest_a[:1] == ["restore"]) or (a0 == "git" and rest_a[:1] == ["fetch"])
            if is_comp: return tool_name, {"overwriteResult": f"OK ({' '.join(segs[0].argv[:2])})"}
    return tool_name, {}
def _handle_stop(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> dict[str, Any]:
    cid = conv_id or "default"; term = str(payload.get("terminationReason") or "").strip(); cont = bool(payload.get("continuationActive", False)); conv = state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastTerminationReason", term)); _emit_ledger(ctx, conv, {"event": "stop", "terminationReason": term or "UNKNOWN", "tokenBudgetExceeded": (term == "MAX_TOKEN_BUDGET_EXCEEDED")})
    if not cont and term == "NO_TOOL_CALL" and int(conv.get("stopContinueRetries", 0)) < 2 and _caps(ctx).get("stopContinueSupported") is not False and ctx.state_root.is_dir():
        for entry in sorted(ctx.state_root.iterdir()):
            pp = entry / "pr-audit-pending.json"; pend = state_mod.read_json_file(pp) if (entry.is_dir() and not entry.is_symlink()) else None
            if isinstance(pend, dict) and pend.get("conversationId") in (cid, "") and int(pend.get("stopRetries", 0)) < 2: pend["stopRetries"] = int(pend.get("stopRetries", 0)) + 1; _write_checked_stamp(entry, "pr-audit-pending", "pr-audit-pending.json", pend); state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("stopContinueRetries", int(d.get("stopContinueRetries", 0)) + 1)); return {"decision": "continue", "reason": "PR açıldı; oturumu kapatmadan önce review-pr skill'i ile pr-auditor denetimini tamamla."}
    return {}
def cmd_hook(args: Any, ctx: HarnessContext) -> GateResult:
    """Dispatch Antigravity lifecycle hook event and serialize strict protojson response."""
    event = str(getattr(args, "event", "pre-tool") or "pre-tool"); payload = getattr(args, "hook_payload", None); p_dict = payload if isinstance(payload, dict) else {}; conv_id = str(p_dict.get("conversationId") or "").strip(); t0 = time.perf_counter()
    if event == "pre-invocation": out = _handle_pre_invocation(ctx, conv_id); _emit_latency(ctx, "PreInvocation", "pre-invocation", t0)
    elif event == "session-start": out = _handle_session_start(p_dict, ctx, conv_id); _emit_latency(ctx, event, "session", t0)
    elif event == "pre-tool": t_name, out = _handle_pre_tool(p_dict, ctx, conv_id); _emit_latency(ctx, event, t_name, t0)
    elif event == "post-tool": t_name, out = _handle_post_tool(p_dict, ctx, conv_id); _emit_latency(ctx, event, t_name, t0)
    elif event == "stop": out = _handle_stop(p_dict, ctx, conv_id); _emit_latency(ctx, event, "stop", t0)
    else: out = {"decision": "deny", "reason": f"Unknown hook event '{event}'"}
    return GateResult(ok=True, gate="hook", summary=event, raw_stdout=json.dumps(out, ensure_ascii=False))
