"""Antigravity protojson lifecycle hook adapters (SessionStart, PreInvocation, PreToolUse, PostToolUse, Stop)."""
from __future__ import annotations

import contextlib, json, os, re, shutil, subprocess, time  # noqa: E401
from pathlib import Path
from typing import Any, Optional

from harness_lib import (
    GateResult, HarnessContext, PLATFORM_IDS, PROTECTED_BRANCHES,
    close_lifecycle, command_guard as cg, config as config_mod, detect_platform_for_path,
    extract_jit_block, normalize_rel_path, plan_guard, shell_parser as sp, stamps as stamps_mod,
    state as state_mod, validate_stamp_payload,
)

READONLY_TOOLS: frozenset[str] = frozenset(("list_resources", "read_resource", "search_web", "update_focus", "update_steps", "ask_question", "manage_task", "manage_subagents", "send_message", "list_plugin_accounts", "search_marketplace"))
AUDITOR_PROFILES: dict[str, tuple[str, str]] = {"canon-auditor": ("auditor", "HIGH"), "security-reviewer": ("auditor", "HIGH"), "pr-auditor": ("pro", "HIGH"), "opus-reviewer": ("pro", "HIGH")}
NON_CODE_EXTS: tuple[str, ...] = (".md", ".json", ".txt", ".gitignore", ".toml", ".yaml", ".yml", ".lock")
PRIV_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
EVAL_CALL_RE = re.compile(r"(?:^|[^A-Za-z0-9_.$])eval\s*\(")
XSS_SINK_RE = re.compile(r"\bdangerouslySetInnerHTML\b")
SQLI_CONCAT_RE = re.compile(r"(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO\s+\w+|UPDATE\s+\w+\s+SET|DELETE\s+FROM\s+\w+)[^;\n]*(?:['\"]\s*\+\s*[A-Za-z_$]|\$\{[^}]+\})", re.IGNORECASE)
SQLI_FSTR_RE = re.compile(r"\bf['\"][^'\"]*(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)[^'\"]*\{[^}]+\}", re.IGNORECASE)
BYPASS_TRUST_RE = re.compile(r"\bbypassSecurityTrust(?:Html|Style|Script|Url|ResourceUrl)?\b")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
def _caps(ctx: HarnessContext) -> dict[str, Any]: return state_mod.read_json_file(ctx.state_root / "runtime-capabilities.json") or {}
def _emit_hit(ctx: HarnessContext, rule_id: str) -> None:
    if rule_id and ctx.is_valid_scope:
        with contextlib.suppress(Exception): state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rule_id, "source": "hook"})
def _emit_latency(ctx: HarnessContext, event: str, tool: str, t0: float) -> None:
    if ctx.is_valid_scope:
        with contextlib.suppress(Exception): state_mod.append_metric(ctx.main_project_root, "hook_latency_ms", {"event": event, "tool": tool or "none", "durationMs": round((time.perf_counter() - t0) * 1000.0, 3)})
def _write_checked_stamp(state_dir: Path, schema_name: str, filename: str, payload: dict[str, Any]) -> None:
    ok, err = validate_stamp_payload(schema_name, payload)
    if not ok: raise ValueError(err)
    with state_mod.locked_state_file(state_dir, schema_name): state_mod.atomic_write_json(state_dir, filename, payload)
def _resolve_file_target(raw_path: str, base_ws: Path) -> tuple[Path, Path]:
    logical = Path(os.path.normpath(str(Path(raw_path) if os.path.isabs(raw_path) else (base_ws / raw_path))))
    try: real = logical.resolve()
    except OSError: real = logical.parent.resolve() / logical.name if logical.parent.exists() else logical
    return logical, real
def _rel_under(path: Path, root: Optional[Path]) -> Optional[str]:
    if root is None: return None
    with contextlib.suppress(Exception):
        rp = path.resolve() if path.exists() else (path.parent.resolve() / path.name if path.parent.exists() else Path(os.path.normpath(str(path))))
        return rp.relative_to(root.resolve()).as_posix()
    return None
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
    closed = state_mod.detect_merged_lifecycles(ctx)
    refreshed = plan_guard.refresh_phase_brief_if_stale(ctx)
    has_agents = (ctx.main_project_root / "AGENTS.md").is_file()
    track = state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}
    t_cls = str(track.get("class") or "unset")
    brief_rel = f".harness/state/{ctx.branch_slug}/phase-brief.md" if (ctx.branch_state_dir / "phase-brief.md").is_file() else ""
    cli = f"python3 {ctx.cli_path}"

    warns: list[str] = []
    if not has_agents: warns.append(f"AGENTS.md missing (Run: {cli} doctor --fix --only agents-md)")
    if (ctx.branch_state_dir / "pr-audit-pending.json").is_file(): warns.append("pending Post-PR audit")
    if ctx.git_common_dir is not None and ref_st not in ("installed", "unchanged", "updated", "chained"): warns.append(f"ref-tx={ref_st}")

    parts = [f"[alps-agy-harness] cli={cli}", f"branch={ctx.branch}", f"track={t_cls}"]
    if brief_rel: parts.append(f"brief={brief_rel}")
    if warns: parts.append("WARN: " + "; ".join(warns))
    sys_msg = " | ".join(parts)

    fixed_bytes = sum(len(p.read_bytes()) for p in (ctx.plugin_root / "rules" / "AGENTS.md", ctx.main_project_root / "AGENTS.md") if p.is_file())
    if conv_id:
        state_mod.update_conv_state(ctx.main_project_root, conv_id, lambda d: d.__setitem__("fixedContextTokensEst", max(1, fixed_bytes // 4)))

    msg_obj: dict[str, Any] = {"systemMessage": sys_msg}
    if _caps(ctx).get("sessionStartUserMarkdownSupported") is not False:
        ready = config_mod.provider_readiness(ctx.main_project_root, config=ctx.config, conv_id=conv_id)
        prov_md = ", ".join(f"`{k}`={'OK' if v.get('ready') else 'OFF'} ({v.get('model')})" for k, v in ready.items())
        extra = [f"- Providers: {prov_md}", f"- Modes: `routing={ctx.config.get('routingProfile')}`, `walkthrough={ctx.config.get('walkthrough')}`, `glossary={ctx.config.get('glossary')}`"]
        if closed: extra.append(f"- Closed merged PR lifecycles: `{', '.join(closed)}`")
        if refreshed: extra.append(f"- Refreshed stale `{brief_rel}`")
        msg_obj["metadata"] = {"user_markdown": "### Alps Antigravity Harness\n" + "\n".join(extra)}
    return {"injectSteps": [{"systemMessage": msg_obj}]}

def _handle_pre_invocation(ctx: HarnessContext, conv_id: str) -> dict[str, Any]:
    cid = conv_id or "default"
    conv = state_mod.load_conv_state(ctx.main_project_root, cid)
    injected_prev = list(conv.get("injectedPlatforms") or [])
    pending = [p for p in (conv.get("pendingPlatforms") or []) if p in PLATFORM_IDS and p not in injected_prev]
    blocks: list[str] = []
    newly_inj: list[str] = []
    if pending:
        pfile = ctx.plugin_root / "skills" / "spec-governance" / "references" / "platform-contracts.md"
        if not pfile.is_file(): pfile = ctx.workspace / "skills" / "spec-governance" / "references" / "platform-contracts.md"
        if pfile.is_file():
            md_txt = pfile.read_text(encoding="utf-8", errors="replace")
            for pid in pending:
                blk = extract_jit_block(md_txt, pid)
                if blk: blocks.append(blk); newly_inj.append(pid)

    def _upd(d: dict[str, Any]) -> None:
        d["modelCalls"] = int(d.get("modelCalls", 0)) + 1
        if newly_inj: d["injectedPlatforms"] = list(dict.fromkeys([*(d.get("injectedPlatforms") or []), *newly_inj]))

    state_mod.update_conv_state(ctx.main_project_root, cid, _upd)
    if blocks and _caps(ctx).get("preInvocationInjectSupported") is not False:
        return {"injectSteps": [{"systemMessage": {"systemMessage": "\n\n".join(blocks)}}]}
    return {}

def _extract_call(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    tc = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else {}
    name = str(tc.get("name") or payload.get("tool_name") or "").strip()
    targs = tc.get("args") if isinstance(tc.get("args"), dict) else (payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {})
    return name, targs

def _handle_pre_tool(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> tuple[str, dict[str, Any]]:
    tool_name, tool_args = _extract_call(payload)
    cid, cli = (conv_id or "default"), f"python3 {ctx.cli_path}"
    conv = state_mod.load_conv_state(ctx.main_project_root, cid)
    detected_plat: Optional[str] = None
    in_flight_nonce: Optional[str] = None

    def _finalize(decision: str, out: dict[str, Any], rule_id: str = "") -> tuple[str, dict[str, Any]]:
        if rule_id: _emit_hit(ctx, rule_id)
        def _upd(d: dict[str, Any]) -> None:
            d["toolCalls"] = int(d.get("toolCalls", 0)) + 1
            if decision == "deny":
                if d.get("lastToolDenied"): d["denyRetryTurns"] = int(d.get("denyRetryTurns", 0)) + 1
                d["denyCount"] = int(d.get("denyCount", 0)) + 1
                d["lastToolDenied"] = True
            else:
                d["lastToolDenied"] = False
            if detected_plat and detected_plat not in (d.get("pendingPlatforms") or []):
                d["pendingPlatforms"] = [*(d.get("pendingPlatforms") or []), detected_plat]
            if in_flight_nonce is not None: d["workflowInFlightNonce"] = in_flight_nonce
        state_mod.update_conv_state(ctx.main_project_root, cid, _upd)
        return tool_name, out

    def _deny_t(reason: str, run_cmd: str, rule_id: str, emit_r: bool = True) -> tuple[str, dict[str, Any]]:
        msg = reason.strip()
        if "Run: " not in msg: msg = f"{msg} Run: {run_cmd}"
        return _finalize("deny", {"decision": "deny", "reason": msg}, (rule_id if emit_r else ""))

    def _ask_t(reason: str, rule_id: str, emit_r: bool = True) -> tuple[str, dict[str, Any]]:
        return _finalize("force_ask", {"decision": "force_ask", "reason": reason.strip()}, (rule_id if emit_r else ""))

    if tool_name in READONLY_TOOLS:
        return _finalize("allow", {})

    if tool_name == "call_mcp_tool":
        srv, tnm = str(tool_args.get("ServerName") or ""), str(tool_args.get("ToolName") or "")
        if srv.endswith("alps-jev") or tnm.startswith(("jev_", "get_", "list_", "read_", "search_", "query_")):
            return _finalize("allow", {})
        return _ask_t(f"External mutating MCP tool '{srv}:{tnm}' requires explicit user approval.", "HOOK-MCP-MUTATE")

    if tool_name in ("read_file", "write_file", "edit_file"):
        raw_p = str(tool_args.get("Path") or "").strip()
        if not raw_p: return _deny_t(f"{tool_name} missing Path.", f"{cli} doctor", "HOOK-FILE-PATH")
        logical_p, real_p = _resolve_file_target(raw_p, ctx.workspace)
        rels_low = [normalize_rel_path(r).lower() for p in (logical_p, real_p) for root in (ctx.main_project_root, ctx.workspace) for r in (_rel_under(p, root),) if r]
        git_rels = [normalize_rel_path(r).lower() for p in (logical_p, real_p) for r in (_rel_under(p, ctx.git_common_dir),) if r]
        ws_rel = _rel_under(real_p, ctx.workspace) or _rel_under(logical_p, ctx.workspace) or normalize_rel_path(raw_p)
        main_rel = _rel_under(real_p, ctx.main_project_root) or _rel_under(logical_p, ctx.main_project_root) or ""
        detected_plat = detect_platform_for_path(ws_rel)

        if any(r == ".harness/secrets.env" or r.endswith("/.harness/secrets.env") for r in rels_low):
            return _deny_t("Agent access to .harness/secrets.env is strictly forbidden.", f"{cli} doctor", "HOOK-SECRETS-ENV")
        if tool_name == "read_file":
            return _finalize("allow", {})

        if conv.get("subagentTier") == "auditor" or str(conv.get("activeSubagentRole") or "").endswith(("auditor", "reviewer")):
            return _deny_t(f"Read-only auditor cannot invoke '{tool_name}'.", "git status", "HOOK-AUDITOR-READONLY")

        if any(r in (".harness/config.json", ".harness/evolution.jsonl", ".harness/mutation.json", ".harness/metrics.jsonl", ".harness/state") or r.startswith(".harness/state/") for r in rels_low):
            return _deny_t(f"Direct agent modification of protected harness file '{raw_p}' is forbidden.", f"{cli} doctor", "HOOK-HARNESS-WRITE")
        if any(r in (".git/packed-refs", ".git/head", ".git/config") or r.startswith((".git/refs/", ".git/hooks/")) for r in rels_low) or any(g in ("packed-refs", "head", "config") or g.startswith(("refs/", "hooks/")) for g in git_rels):
            return _deny_t("Direct modification of .git refs, hooks, or config is forbidden.", "git status", "direct_write_dot_git_refs_or_packed_refs")

        before_txt = real_p.read_text(encoding="utf-8", errors="replace") if real_p.is_file() else ""
        added_frags: list[str] = []
        if tool_name == "write_file":
            cnt = str(tool_args.get("Content") or "")
            after_txt, added_frags = ((before_txt + cnt) if tool_args.get("Append") is True else cnt), [cnt]
        else:
            after_txt = before_txt
            if isinstance(tool_args.get("Edits"), list):
                for ed in tool_args["Edits"]:
                    if isinstance(ed, dict):
                        ts, rs = str(ed.get("Target") or ""), str(ed.get("Replacement") or "")
                        after_txt = after_txt.replace(ts, rs) if ts else (after_txt + rs)
                        added_frags.append(rs)
            else:
                ts, rs = str(tool_args.get("Target") or ""), str(tool_args.get("Replacement") or "")
                after_txt, added_frags = (after_txt.replace(ts, rs) if ts else (after_txt + rs)), [rs]

        # Root <main_project_root>/AGENTS.md HARNESS_EVOLVED sha256 lock
        if normalize_rel_path(main_rel) == "AGENTS.md":
            sp_b, sp_a = state_mod.split_agents_md(before_txt), state_mod.split_agents_md(after_txt)
            if not sp_a.marker_valid or (sp_b.has_markers and (not sp_a.has_markers or sp_a.evolved_sha256 != sp_b.evolved_sha256)) or (not sp_b.has_markers and sp_a.has_markers):
                return _deny_t("HARNESS_EVOLVED block is sha256-locked; markers and evolved rules can only be updated via harness evolve.", f"{cli} evolve --propose", "HOOK-EVOLVED-SHA256-LOCK")

        # Protected branch write lock & pr_review read-only track lock
        t_track = (state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}).get("class")
        if t_track == "pr_review":
            return _deny_t("Track 'pr_review' is strictly read-only.", f"{cli} track --class small_change", "HOOK-PR-REVIEW-READONLY")
        wt_top, _, _ = state_mod.resolve_git_roots(real_p.parent)
        eff_branch = state_mod.get_branch_name(wt_top) if wt_top is not None else ctx.branch
        if eff_branch in PROTECTED_BRANCHES:
            n_ws, n_main = normalize_rel_path(ws_rel), normalize_rel_path(main_rel)
            is_allowed_on_main = (n_main == "AGENTS.md" and n_ws == "AGENTS.md") or n_ws in ("PRODUCT.md", "DESIGN.md") or n_ws.startswith(("docs/superpowers/specs/", "docs/canon/"))
            if not is_allowed_on_main:
                return _deny_t(f"Direct writes to '{n_ws}' on protected branch '{eff_branch}' are forbidden.", "git switch -c feat/topic", "HOOK-PROTECTED-BRANCH-WRITE")

        if ctx.config.get("glossary") == "on" and stamps_mod.is_glossary_scoped_doc(ws_rel) and not stamps_mod.has_glossary_section(after_txt):
            return _deny_t(f"Document '{ws_rel}' must end with a non-empty Technical Glossary / Teknik Terimler Sözlüğü section.", f"{cli} verify-pr-stamps", "HOOK-GLOSSARY-REQUIRED")

        norm_ws = normalize_rel_path(ws_rel)
        if not stamps_mod.is_test_file(norm_ws) and not norm_ws.lower().endswith(NON_CODE_EXTS):
            before_lines = set(before_txt.splitlines())
            delta_lines = "\n".join(ln for ln in after_txt.splitlines() if ln not in before_lines)
            scan_blob = "\n".join([*added_frags, delta_lines])
            if PRIV_KEY_RE.search(scan_blob) or (PRIV_KEY_RE.search(after_txt) and not PRIV_KEY_RE.search(before_txt)):
                return _deny_t("Hardcoded private key PEM block detected in production file.", "git status", "HOOK-SEC-PRIVATE-KEY")
            if EVAL_CALL_RE.search(scan_blob):
                return _deny_t("Dynamic eval() detected in production code.", "git status", "HOOK-SEC-EVAL")
            if XSS_SINK_RE.search(scan_blob):
                return _deny_t("Unsafe dangerouslySetInnerHTML sink detected in production code.", "git status", "HOOK-SEC-XSS")
            if SQLI_CONCAT_RE.search(scan_blob) or SQLI_FSTR_RE.search(scan_blob):
                return _deny_t("Raw SQL string concatenation/interpolation detected; use parameterized queries.", "git status", "HOOK-SEC-SQLI")
            if BYPASS_TRUST_RE.search(scan_blob):
                return _ask_t("Angular DomSanitizer bypassSecurityTrust* requires explicit user security review.", "HOOK-SEC-BYPASS-TRUST")
        return _finalize("allow", {})

    if tool_name == "run_command":
        cmd_str = str(tool_args.get("CommandLine") or tool_args.get("command") or "")
        dec = cg.evaluate_command(cmd_str, ctx, conv_state=conv)
        if dec.pr_intent_mode in ("remote", "local") and dec.decision in ("allow", "force_ask"):
            p_ws = dec.pr_intent_workspace or ctx.workspace
            p_br = dec.pr_intent_branch or ctx.branch
            p_ref = p_br if dec.pr_intent_mode == "local" else "HEAD"
            p_dir = ctx.state_root / state_mod.slugify_branch(p_br)
            now, h_oid, c_sha = state_mod.utc_now_iso(), state_mod.get_head_oid(p_ws, p_ref), state_mod.compute_code_tree_sha(p_ws, p_ref)
            if "UNBORN" not in (h_oid, c_sha):
                _write_checked_stamp(p_dir, "pr-create-intent", "pr-create-intent.json", {"branch": p_br, "headOid": h_oid, "codeTreeSha": c_sha, "mode": dec.pr_intent_mode, "conversationId": cid, "timestamp": now})
                _write_checked_stamp(p_dir, "pr-lifecycle", "pr-lifecycle.json", {"branch": p_br, "headOid": h_oid, "mode": dec.pr_intent_mode, "status": "open", "timestamp": now})
        if dec.decision == "deny":
            return _deny_t(dec.reason, "git status", dec.rule_id, emit_r=False)
        if dec.decision == "force_ask":
            return _ask_t(dec.reason, dec.rule_id, emit_r=False)
        if dec.overwrite_command:
            return _finalize("allow", {"decision": "allow", "overwrite": {"CommandLine": dec.overwrite_command}})
        return _finalize("allow", {})

    if tool_name == "invoke_subagent":
        if str(tool_args.get("Workspace") or tool_args.get("workspace") or "").strip().lower() == "branch":
            return _deny_t("Subagent Workspace='branch' is forbidden; use init-worktrees linked worktrees.", f"{cli} init-worktrees --plan PLAN.md", "HOOK-WORKSPACE-BRANCH")
        tnm = str(tool_args.get("TypeName") or "").strip()
        short_t = tnm.split(":", 1)[-1].split("_", 1)[-1] if ("_" in tnm or ":" in tnm) else tnm
        if short_t not in AUDITOR_PROFILES and tnm in AUDITOR_PROFILES: short_t = tnm
        prompt = str(tool_args.get("Prompt") or "")
        if short_t in AUDITOR_PROFILES:
            tier, eff = AUDITOR_PROFILES[short_t]
            if short_t == "pr-auditor" and ctx.config.get("review", {}).get("prAuditorMode") == "hybrid" and (ctx.branch_state_dir / "pr-review-pass.json").is_file():
                eff = "HYBRID"
            hdr = f"[TIER: {tier}] [EFFORT_PROFILE: {eff}]"
            if not prompt.startswith(hdr) and _caps(ctx).get("preToolUseOverwriteSupported") is not False:
                return _finalize("allow", {"decision": "allow", "overwrite": {"Prompt": f"{hdr}\n{prompt}"}})
            return _finalize("allow", {})
        if short_t not in ("browser", "image-generator") and not re.search(r"\[TIER:\s*[A-Za-z0-9_-]+\]", prompt):
            return _deny_t("Dynamic subagent invocation requires an explicit '[TIER: ...]' header in Prompt.", f"{cli} doctor", "HOOK-SUBAGENT-TIER")
        return _finalize("allow", {})

    if tool_name == "run_workflow":
        if str(tool_args.get("Workspace") or tool_args.get("workspace") or "").strip().lower() == "branch":
            return _deny_t("Workflow Workspace='branch' is forbidden.", f"{cli} init-worktrees --plan PLAN.md", "HOOK-WORKSPACE-BRANCH")
        a_step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        if isinstance(a_step, dict):
            kind = str(a_step.get("kind") or "pre-pr")
            if tool_args.get("Script"):
                return _deny_t("Inline run_workflow 'Script' is forbidden while agent-step.json is pending; pass ScriptPath.", f"{cli} review --kind {kind} --resume", "HOOK-WORKFLOW-INLINE")
            if conv.get("workflowInFlightNonce") and conv.get("workflowInFlightNonce") == a_step.get("nonce"):
                return _deny_t("Concurrent second run_workflow call is forbidden while agent-step is in flight.", f"{cli} review --kind {kind} --resume", "HOOK-WORKFLOW-CONCURRENT")
            raw_sp, exp_sp = str(tool_args.get("ScriptPath") or "").strip(), str(a_step.get("scriptPath") or "").strip()
            if not raw_sp or not exp_sp:
                return _deny_t("run_workflow missing ScriptPath for pending agent-step.json.", f"{cli} review --kind {kind} --prepare", "HOOK-WORKFLOW-PATH")
            _, real_sp = _resolve_file_target(raw_sp, ctx.workspace)
            _, real_exp = _resolve_file_target(exp_sp, ctx.workspace)
            if real_sp != real_exp or not real_sp.is_file() or state_mod.sha256_bytes(real_sp.read_bytes()) != a_step.get("scriptSha256"):
                return _deny_t("run_workflow ScriptPath or scriptSha256 does not match pending agent-step.json.", f"{cli} review --kind {kind} --prepare", "HOOK-WORKFLOW-SHA256")
            in_flight_nonce = str(a_step.get("nonce") or "")
        return _finalize("allow", {})

    return _ask_t(f"Unrecognized mutating tool '{tool_name}' requires explicit user approval.", "HOOK-UNKNOWN-TOOL")

def _handle_post_tool(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> tuple[str, dict[str, Any]]:
    tool_name, tool_args = _extract_call(payload)
    cid, err_s = (conv_id or "default"), str(payload.get("error") or "").strip()
    raw_res = payload.get("result") if "result" in payload else payload.get("tool_response")
    res_bytes = len(raw_res.encode("utf-8")) if isinstance(raw_res, str) else len(json.dumps(raw_res or "", ensure_ascii=False).encode("utf-8"))
    state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("toolResultBytesEst", int(d.get("toolResultBytesEst", 0)) + res_bytes))

    if tool_name == "run_workflow":
        state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.pop("workflowInFlightNonce", None))
        a_step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        raw_sp, exp_sp = str(tool_args.get("ScriptPath") or "").strip(), str((a_step or {}).get("scriptPath") or "").strip()
        if isinstance(a_step, dict) and raw_sp and exp_sp:
            _, real_sp = _resolve_file_target(raw_sp, ctx.workspace)
            _, real_exp = _resolve_file_target(exp_sp, ctx.workspace)
            if real_sp == real_exp:
                sha_ok = real_sp.is_file() and state_mod.sha256_bytes(real_sp.read_bytes()) == a_step.get("scriptSha256")
                wv_path = ctx.branch_state_dir / "workflow-verdict.json"
                wv = state_mod.read_json_file(wv_path)
                step_idx = payload.get("stepIdx")
                wv_ok = (
                    not err_s and sha_ok and isinstance(wv, dict) and validate_stamp_payload("workflow-verdict", wv)[0]
                    and wv.get("nonce") == a_step.get("nonce") and wv.get("stepIndex") == step_idx
                    and _is_valid_verdict_obj(wv.get("verdict")) and HEX64_RE.fullmatch(str(wv.get("resultSha256") or "")) is not None
                )
                now = state_mod.utc_now_iso()
                if not wv_ok:
                    state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastAgentStep", {"status": "failed", "reason": "insufficient_evidence", "error": err_s or "invalid_workflow_verdict", "nonce": a_step.get("nonce"), "updatedAt": now}))
                else:
                    assert isinstance(wv, dict)
                    wf_exec = {"kind": str(a_step.get("kind") or "pre-pr"), "nonce": str(a_step["nonce"]), "stepIdx": int(step_idx), "scriptSha256": str(a_step["scriptSha256"]), "verdict": wv["verdict"], "resultSha256": str(wv["resultSha256"]), "verifiedAt": now}
                    _write_checked_stamp(ctx.branch_state_dir, "workflow-executed", "workflow-executed.json", wf_exec)
                    with contextlib.suppress(OSError): wv_path.unlink()
                    state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastAgentStep", {"status": "ok", "nonce": a_step["nonce"], "updatedAt": now}))
        return tool_name, {}

    if tool_name == "run_command" and not err_s:
        cmd_str = str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip()
        try: parsed = sp.analyze_shell_command(cmd_str, ctx.workspace) if cmd_str else None
        except sp.ShellSecurityError: parsed = None
        segs = parsed.segments if parsed else []
        res_txt = raw_res if isinstance(raw_res, str) else json.dumps(raw_res or "", ensure_ascii=False)
        m_url = re.search(r"https://github\.com/[^\s\"']+/pull/\d+", res_txt)

        for seg in segs:
            if not seg.argv: continue
            cb = os.path.basename(seg.argv[0])
            gh_kind = sp.parse_gh_invocation(seg.argv, seg.arg_dynamic).get("kind") if cb == "gh" else ""
            git_inv = sp.parse_git_invocation(seg)
            is_local_ff = bool(git_inv and git_inv.subcommand == "merge" and "--ff-only" in git_inv.subcommand_args)

            if gh_kind == "pr_create" or is_local_ff:
                promoted = False
                if ctx.state_root.is_dir():
                    for entry in sorted(ctx.state_root.iterdir()):
                        ip = entry / "pr-create-intent.json"
                        intent = state_mod.read_json_file(ip) if (entry.is_dir() and not entry.is_symlink()) else None
                        if isinstance(intent, dict) and intent.get("conversationId") in (cid, ""):
                            pend = {**intent, "stopRetries": 0, "auditDispatched": False, **({"prUrl": m_url.group(0)} if m_url else {})}
                            _write_checked_stamp(entry, "pr-audit-pending", "pr-audit-pending.json", pend)
                            with contextlib.suppress(OSError): ip.unlink()
                            promoted = True
                if not promoted and gh_kind == "pr_create":
                    now, h_oid, c_sha = state_mod.utc_now_iso(), state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
                    if "UNBORN" not in (h_oid, c_sha):
                        pend = {"branch": ctx.branch, "headOid": h_oid, "codeTreeSha": c_sha, "mode": "remote", "conversationId": cid, "timestamp": now, "stopRetries": 0, "auditDispatched": False, **({"prUrl": m_url.group(0)} if m_url else {})}
                        _write_checked_stamp(ctx.branch_state_dir, "pr-audit-pending", "pr-audit-pending.json", pend)
                        _write_checked_stamp(ctx.branch_state_dir, "pr-lifecycle", "pr-lifecycle.json", {"branch": ctx.branch, "headOid": h_oid, "mode": "remote", "status": "open", "timestamp": now})

            elif gh_kind == "pr_merge":
                cres = close_lifecycle(ctx, branch=ctx.branch, mode="remote")
                if cres.ok or cres.summary == "module-not-loaded":
                    if cres.summary == "module-not-loaded":
                        state_mod.append_metric(ctx.main_project_root, "lifecycle_closed", {"branch": ctx.branch, "mode": "remote", "escapeCount": 0})
                    lc = state_mod.read_json_file(ctx.branch_state_dir / "pr-lifecycle.json")
                    if isinstance(lc, dict) and lc.get("status") != "closed":
                        lc["status"], lc["closedAt"] = "closed", state_mod.utc_now_iso()
                        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-lifecycle.json", lc)
                g_bin = os.environ.get("HARNESS_GRAPHIFY_BIN") or shutil.which("graphify")
                if g_bin and (ctx.workspace / "graphify-out").is_dir():
                    with contextlib.suppress(Exception):
                        ctx.logs_dir.mkdir(parents=True, exist_ok=True)
                        gp = subprocess.run([g_bin, "--update", "--no-viz"], cwd=ctx.workspace, capture_output=True, text=True, timeout=15)
                        with open(ctx.logs_dir / "graphify-hook.log", "a", encoding="utf-8") as lfh:
                            lfh.write(f"[{state_mod.utc_now_iso()}] rc={gp.returncode}\n{gp.stdout}{gp.stderr}\n")

        if len(segs) == 1 and segs[0].argv and _caps(ctx).get("postToolUseOverwriteResultSupported") is not False:
            a0, rest_a = os.path.basename(segs[0].argv[0]), segs[0].argv[1:]
            pkgs, _ = sp.extract_install_packages(segs[0].argv, segs[0].cwd)
            is_comp = (a0 in ("npm", "pnpm", "yarn", "bun") and rest_a[:1] in (["install"], ["ci"], ["i"]) and not pkgs) or (a0 == "dotnet" and rest_a[:1] == ["restore"]) or (a0 == "git" and rest_a[:1] == ["fetch"])
            if is_comp:
                return tool_name, {"overwriteResult": f"OK ({' '.join(segs[0].argv[:2])})"}
    return tool_name, {}

def _handle_stop(payload: dict[str, Any], ctx: HarnessContext, conv_id: str) -> dict[str, Any]:
    cid = conv_id or "default"
    term = str(payload.get("terminationReason") or "").strip()
    cont = bool(payload.get("continuationActive", False))
    conv = state_mod.update_conv_state(ctx.main_project_root, cid, lambda d: d.__setitem__("lastTerminationReason", term))

    if ctx.is_valid_scope:
        with contextlib.suppress(Exception):
            state_mod.append_metric(ctx.main_project_root, "token_ledger", {
                "branch": ctx.branch, "modelCalls": int(conv.get("modelCalls", 0)), "toolCalls": int(conv.get("toolCalls", 0)),
                "denyCount": int(conv.get("denyCount", 0)), "denyRetryTurns": int(conv.get("denyRetryTurns", 0)),
                "fixedContextTokensEst": int(conv.get("fixedContextTokensEst", 0)), "toolResultBytesEst": int(conv.get("toolResultBytesEst", 0)),
                "terminationReason": term or "UNKNOWN", "tokenBudgetExceeded": (term == "MAX_TOKEN_BUDGET_EXCEEDED"),
            })

    if not cont and term in ("NO_TOOL_CALL", "TERMINAL_STEP_TYPE", "") and _caps(ctx).get("stopContinueSupported") is not False and ctx.state_root.is_dir():
        for entry in sorted(ctx.state_root.iterdir()):
            pp = entry / "pr-audit-pending.json"
            pend = state_mod.read_json_file(pp) if (entry.is_dir() and not entry.is_symlink()) else None
            if isinstance(pend, dict) and pend.get("conversationId") in (cid, "") and int(pend.get("stopRetries", 0)) < 2:
                pend["stopRetries"] = int(pend.get("stopRetries", 0)) + 1
                _write_checked_stamp(entry, "pr-audit-pending", "pr-audit-pending.json", pend)
                return {"decision": "continue", "reason": "PR açıldı; oturumu kapatmadan önce review-pr skill'i ile pr-auditor denetimini tamamla."}
    return {}

def cmd_hook(args: Any, ctx: HarnessContext) -> GateResult:
    """Dispatch Antigravity lifecycle hook event and serialize strict protojson response."""
    event = str(getattr(args, "event", "pre-tool") or "pre-tool")
    payload = getattr(args, "hook_payload", None)
    p_dict = payload if isinstance(payload, dict) else {}
    conv_id = str(p_dict.get("conversationId") or "").strip()
    t0 = time.perf_counter()

    if event == "pre-invocation":
        out = _handle_pre_invocation(ctx, conv_id)
    elif event == "session-start":
        out = _handle_session_start(p_dict, ctx, conv_id)
        _emit_latency(ctx, event, "session", t0)
    elif event == "pre-tool":
        t_name, out = _handle_pre_tool(p_dict, ctx, conv_id)
        _emit_latency(ctx, event, t_name, t0)
    elif event == "post-tool":
        t_name, out = _handle_post_tool(p_dict, ctx, conv_id)
        _emit_latency(ctx, event, t_name, t0)
    elif event == "stop":
        out = _handle_stop(p_dict, ctx, conv_id)
        _emit_latency(ctx, event, "stop", t0)
    else:
        out = {"decision": "deny", "reason": f"Unknown hook event '{event}'"}
    return GateResult(ok=True, gate="hook", summary=event, raw_stdout=json.dumps(out, ensure_ascii=False))
