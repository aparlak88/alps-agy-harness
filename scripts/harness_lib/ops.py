"""Operational context shields (quiet, mobile-logs), telemetry reports (retro, lessons-suggest), and pre-pr-run."""
from __future__ import annotations

from datetime import datetime, timezone
import os, re, shutil, subprocess, time  # noqa: E401
from pathlib import Path
from typing import Any, Optional, Sequence

from harness_lib import (
    EXIT_AGENT_STEP_REQUIRED, GateResult, HarnessContext,
    dispatch_command, normalize_rel_path, state as state_mod,
)

WARN_LINE_RE = re.compile(r"\b(?:warning|warn)\b|\b(?:CS|TS)\d{4}\b", re.IGNORECASE)
ERR_SLICE_RE = re.compile(r"(?:error|exception|fail|fatal|panic|traceback|assert|syntax|remediation:)", re.IGNORECASE)
AGR_FITNESS_RE = re.compile(r"\b(AGR-\d{3,})\b")
IOS_NOISE_RE = re.compile(r"(?:runningboardd|SpringBoard|mDNSResponder|CoreAnalytics|symptomsd|analyticsd|distnoted|dasd|powerd)", re.IGNORECASE)
ANDROID_NOISE_RE = re.compile(r"(?:WindowManager|SurfaceFlinger|WifiService|ActivityTaskManager|AudioFlinger|InputDispatcher|system_server)", re.IGNORECASE)
ANDROID_KEEP_RE = re.compile(r"(?:FATAL EXCEPTION|ANR|AndroidRuntime|NullPointerException|Crash|Exception|Error|E/|F/)", re.IGNORECASE)
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
def _ensure_local_git_exclude(ctx: HarnessContext) -> None:
    res = state_mod.run_git(ctx.workspace, ["rev-parse", "--git-path", "info/exclude"])
    if res.returncode != 0 or not res.stdout.strip():
        return
    raw = res.stdout.strip()
    ex_path = Path(raw) if os.path.isabs(raw) else (ctx.workspace / raw)
    allowed = [r for r in (ctx.main_project_root, ctx.git_common_dir, ctx.workspace) if r is not None]
    cand = ex_path.parent.resolve() if not ex_path.exists() else ex_path.resolve()
    if ex_path.is_symlink() or not any(state_mod.is_path_within(root, cand) for root in allowed):
        return
    existing = ex_path.read_text(encoding="utf-8", errors="replace") if ex_path.is_file() else ""
    if ".harness/" not in existing.splitlines():
        prefix = "" if (not existing or existing.endswith("\n")) else "\n"
        state_mod.atomic_write_text(ex_path, f"{existing}{prefix}.harness/\n")
def _extract_smart_error_slice(lines: Sequence[str], cap: int = 80) -> list[str]:
    if len(lines) <= cap:
        return list(lines)
    err_idx = [i for i, ln in enumerate(lines) if ERR_SLICE_RE.search(ln)]
    selected: set[int] = set()
    for idx in err_idx[:35]:
        selected.update(i for i in (idx - 1, idx, idx + 1) if 0 <= i < len(lines))
    rem = cap - len(selected)
    if rem > 0:
        selected.update(range(max(0, len(lines) - rem), len(lines)))
    return [lines[i] for i in sorted(selected)[-cap:]]
def cmd_quiet(args: Any, ctx: HarnessContext) -> GateResult:
    """Execute a noisy build/test command quietly, writing .harness/logs/last.log and emitting fitness rule_hits."""
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(getattr(args, "label", "") or "task")).strip("-") or "task"
    cmd_list = list(getattr(args, "cmd", []) or [])
    if cmd_list and cmd_list[0] == "--":
        cmd_list = cmd_list[1:]
    if not cmd_list:
        return GateResult(ok=False, gate="quiet", summary="missing-command")

    _ensure_local_git_exclude(ctx)
    ctx.logs_dir.mkdir(parents=True, exist_ok=True)
    run_log = ctx.logs_dir / f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{label}.log"
    last_log = ctx.logs_dir / "last.log"

    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd_list, cwd=str(ctx.workspace), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        raw_out, rc = proc.stdout or "", proc.returncode
    except OSError as exc:
        raw_out, rc = f"Failed to execute {cmd_list[0]}: {exc}\n", 127
    elapsed = time.monotonic() - t0

    state_mod.atomic_write_text(run_log, raw_out)
    state_mod.atomic_write_text(last_log, raw_out)
    for rid in dict.fromkeys(AGR_FITNESS_RE.findall(raw_out)):
        state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rid, "source": "fitness_test"})

    raw_bytes = len(raw_out.encode("utf-8"))
    if rc == 0:
        warnings = sum(1 for ln in raw_out.splitlines() if WARN_LINE_RE.search(ln))
        summary = f"[{label}] ({elapsed:.1f}s, warnings={warnings}, log=.harness/logs/last.log)"
        state_mod.append_metric(ctx.main_project_root, "context_shield", {"label": label, "rawBytes": raw_bytes, "emittedBytes": len(f"OK quiet {summary}\n".encode("utf-8")), "exitCode": 0})
        return GateResult(ok=True, gate="quiet", summary=summary, data={"label": label, "exitCode": 0, "warnings": warnings, "logPath": str(last_log)})

    slice_80 = _extract_smart_error_slice([ln.rstrip("\r") for ln in raw_out.splitlines()], cap=80)
    summary = f"[{label}] (exit={rc}, log=.harness/logs/last.log)"
    rendered_fail = f"FAIL quiet {summary}\n" + ("\n".join(slice_80) + "\n" if slice_80 else "")
    state_mod.append_metric(ctx.main_project_root, "context_shield", {"label": label, "rawBytes": raw_bytes, "emittedBytes": len(rendered_fail.encode("utf-8")), "exitCode": rc})
    return GateResult(
        ok=False, gate="quiet", exit_code=rc, summary=summary, details=slice_80,
        data={"label": label, "exitCode": rc, "logPath": str(last_log)},
        raw_stdout=None if bool(getattr(args, "json", False)) else rendered_fail,
    )
def _resolve_in_project_screenshot(ctx: HarnessContext, raw_shot: str) -> tuple[Optional[Path], str]:
    cand = Path(raw_shot)
    if cand.is_symlink():
        return None, "screenshot-cannot-target-symlink"
    resolved = cand.resolve() if cand.is_absolute() else (ctx.workspace / cand).resolve()
    if not (state_mod.is_path_within(ctx.workspace, resolved) or state_mod.is_path_within(ctx.main_project_root, resolved)):
        return None, "screenshot-path-outside-project"
    if state_mod.is_path_within(ctx.harness_dir / "state", resolved) or resolved.name == "secrets.env":
        return None, "screenshot-cannot-target-protected-harness-path"
    return resolved, ""
def cmd_mobile_logs(args: Any, ctx: HarnessContext) -> GateResult:
    """Capture and filter iOS simctl or Android adb logcat strictly in-project without external DiagnosticReports reads."""
    platform = str(getattr(args, "platform", "") or "").strip()
    if platform not in ("ios", "android"):
        return GateResult(ok=False, gate="mobile-logs", summary=f"invalid-platform:{platform}")
    bundle_id = str(getattr(args, "bundle_id", "") or "").strip()
    package = str(getattr(args, "package", "") or "").strip()
    last_dur = str(getattr(args, "last", "5m") or "5m").strip()
    raw_shot = str(getattr(args, "screenshot", "") or "").strip()

    for ident in (bundle_id, package, last_dur):
        if ident and (ident.startswith("-") or not SAFE_ID_RE.fullmatch(ident)):
            return GateResult(ok=False, gate="mobile-logs", summary=f"invalid-identifier:{ident}")

    shot_path: Optional[Path] = None
    if raw_shot:
        shot_path, s_err = _resolve_in_project_screenshot(ctx, raw_shot)
        if shot_path is None:
            return GateResult(ok=False, gate="mobile-logs", summary=s_err)

    ctx.logs_dir.mkdir(parents=True, exist_ok=True)
    if platform == "ios":
        xcrun_bin = os.environ.get("HARNESS_XCRUN_BIN", "").strip() or shutil.which("xcrun") or ""
        if not xcrun_bin:
            return GateResult(ok=False, gate="mobile-logs", summary="xcrun-not-found")
        cmd = [xcrun_bin, "simctl", "spawn", "booted", "log", "show", "--style", "compact", "--last", last_dur]
        if bundle_id:
            cmd.extend(["--predicate", f"subsystem CONTAINS '{bundle_id}' OR processImagePath CONTAINS '{bundle_id}' OR composedMessage CONTAINS '{bundle_id}'"])
        try:
            proc = subprocess.run(cmd, cwd=str(ctx.workspace), capture_output=True, text=True, errors="replace", timeout=20)
            raw_dump = f"{proc.stdout or ''}{proc.stderr or ''}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            return GateResult(ok=False, gate="mobile-logs", summary=f"simctl-failed:{exc}")
        if shot_path is not None:
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([xcrun_bin, "simctl", "io", "booted", "screenshot", str(shot_path)], cwd=str(ctx.workspace), capture_output=True, timeout=15)
        log_path = state_mod.atomic_write_text(ctx.logs_dir / "mobile-ios-last.log", raw_dump)
        filtered = [ln.rstrip("\r") for ln in raw_dump.splitlines() if ln.strip() and (not IOS_NOISE_RE.search(ln) or (bundle_id and bundle_id in ln))][:100]
    else:
        adb_bin = os.environ.get("HARNESS_ADB_BIN", "").strip() or shutil.which("adb") or ""
        if not adb_bin:
            return GateResult(ok=False, gate="mobile-logs", summary="adb-not-found")
        pid = ""
        if package:
            try:
                p_res = subprocess.run([adb_bin, "shell", "pidof", package], cwd=str(ctx.workspace), capture_output=True, text=True, timeout=10)
                tok = (p_res.stdout or "").strip().split()
                pid = tok[0] if (tok and tok[0].isdigit()) else ""
            except (OSError, subprocess.TimeoutExpired):
                pid = ""
        try:
            m_proc = subprocess.run([adb_bin, "logcat", "-d", *([f"--pid={pid}"] if pid else [])], cwd=str(ctx.workspace), capture_output=True, text=True, errors="replace", timeout=20)
            c_proc = subprocess.run([adb_bin, "logcat", "-b", "crash", "-d"], cwd=str(ctx.workspace), capture_output=True, text=True, errors="replace", timeout=15)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return GateResult(ok=False, gate="mobile-logs", summary=f"adb-failed:{exc}")
        crash_txt, main_txt = (c_proc.stdout or "").strip(), (m_proc.stdout or "")
        raw_dump = f"=== CRASH BUFFER ===\n{crash_txt}\n=== MAIN LOGCAT ===\n{main_txt}" if crash_txt else main_txt
        if shot_path is not None:
            shot_path.parent.mkdir(parents=True, exist_ok=True)
            s_proc = subprocess.run([adb_bin, "exec-out", "screencap", "-p"], cwd=str(ctx.workspace), capture_output=True, timeout=15)
            if s_proc.returncode == 0 and s_proc.stdout:
                shot_path.write_bytes(s_proc.stdout)
        log_path = state_mod.atomic_write_text(ctx.logs_dir / "mobile-android-last.log", raw_dump)
        filtered = [ln.rstrip("\r") for ln in crash_txt.splitlines() if ln.strip()]
        filtered.extend(
            ln.rstrip("\r") for ln in main_txt.splitlines()
            if ln.strip() and not ANDROID_NOISE_RE.search(ln) and ((package and package in ln) or ANDROID_KEEP_RE.search(ln))
        )
        filtered = filtered[:100]

    emitted_bytes = sum(len(x.encode("utf-8")) + 1 for x in filtered)
    state_mod.append_metric(ctx.main_project_root, "context_shield", {"label": f"mobile-{platform}", "rawBytes": len(raw_dump.encode("utf-8")), "emittedBytes": emitted_bytes, "exitCode": 0})
    return GateResult(ok=True, gate="mobile-logs", summary=f"platform={platform} lines={len(filtered)} log=.harness/logs/{log_path.name}", data={"platform": platform, "logPath": str(log_path), "lines": filtered})
def _sanitize_md(val: Any) -> str: return re.sub(r"[\r\n`]+", " ", str(val or "")).strip()
def _percentile(vals: Sequence[float], pct: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(s[min(len(s) - 1, max(0, int(round((pct / 100.0) * (len(s) - 1)))))], 2)
def _collect_lesson_candidates(records: Sequence[dict[str, Any]]) -> list[str]:
    escapes, rule_counts, survivors, catch_branches = [], {}, {}, {}
    for rec in records:
        kind = str(rec.get("kind") or rec.get("gate") or "")
        if kind == "escapeCount":
            c, im = int(rec.get("postPrCritical") or 0), int(rec.get("postPrImportant") or 0)
            dims = ",".join(_sanitize_md(d) for d in (rec.get("escapedDimensions") or [])) or "unspecified"
            if c + im > 0 or rec.get("escapedDimensions"):
                escapes.append(f"- [escape] branch={_sanitize_md(rec.get('branch'))} dims={dims} (critical={c}, important={im}) — promote check into Pre-PR / TDD fitness test.")
        elif kind == "rule_hit" and _sanitize_md(rec.get("ruleId")):
            rid = _sanitize_md(rec.get("ruleId"))
            rule_counts[rid] = rule_counts.get(rid, 0) + 1
        elif kind == "pre_pr_catch" and (int(rec.get("criticalCount") or 0) + int(rec.get("importantCount") or 0) > 0):
            br = _sanitize_md(rec.get("branch") or "branch")
            catch_branches[br] = catch_branches.get(br, 0) + 1
        elif kind in ("mutation_efficiency", "mutation"):
            for s in rec.get("survived") or []:
                if isinstance(s, dict) and s.get("file"):
                    key = (_sanitize_md(s.get("mutator") or "unknown"), _sanitize_md(s["file"]))
                    survivors[key] = survivors.get(key, 0) + 1
    out = list(escapes)
    out.extend(f"- [mutation] {fp}: `{m}` mutant survived x{n} — pin exact boundary/branch values in unit tests." for (m, fp), n in sorted(survivors.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2)
    out.extend(f"- [rule_hit] {r} triggered x{n} — codify as a deterministic CI architectural fitness test." for r, n in sorted(rule_counts.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2)
    out.extend(f"- [pre-pr] {b}: {n} blocking Pre-PR rounds — add recurring failure pattern to TDD checklist." for b, n in sorted(catch_branches.items(), key=lambda kv: (-kv[1], kv[0])) if n >= 2)
    return out
def _validate_retro_out(ctx: HarnessContext, raw_out: str) -> tuple[Optional[Path], str]:
    cand = Path(raw_out)
    if cand.is_symlink():
        return None, "retro-out-cannot-target-symlink"
    resolved = cand.resolve() if cand.is_absolute() else (ctx.main_project_root / cand).resolve()
    allowed_dirs = {(ctx.main_project_root / ".harness" / "state").resolve(), (ctx.workspace / ".harness" / "state").resolve()}
    if resolved.parent not in allowed_dirs or not resolved.name.lower().endswith(".md"):
        return None, "retro-out-must-be-md-inside-harness-state"
    return resolved, ""
def cmd_retro(args: Any, ctx: HarnessContext) -> GateResult:
    """Render read-only quality, latency, mutation, and context-shield telemetry report from .harness/metrics.jsonl."""
    last = int(getattr(args, "last", 10) or 0)
    if last < 0:
        return GateResult(ok=False, gate="retro", summary="invalid-last-count")
    raw_out = str(getattr(args, "out", "") or "").strip()
    out_path: Optional[Path] = None
    if raw_out:
        out_path, err = _validate_retro_out(ctx, raw_out)
        if out_path is None:
            return GateResult(ok=False, gate="retro", summary=err)

    records = state_mod.read_metrics(ctx.main_project_root)
    window = records[-last:] if last > 0 else records
    escapes = [r for r in window if r.get("kind") == "escapeCount"]
    total_escaped = sum(int(r.get("postPrCritical") or 0) + int(r.get("postPrImportant") or 0) for r in escapes)
    muts = [r for r in window if r.get("kind") == "mutation_efficiency"]
    avg_mut = round(sum(float(r.get("score") or 0.0) for r in muts) / len(muts), 1) if muts else None
    hooks = [float(r.get("durationMs") or 0.0) for r in window if r.get("kind") == "hook_latency_ms"]
    shields = [r for r in window if r.get("kind") == "context_shield"]
    saved_b = sum(max(0, int(r.get("rawBytes") or 0) - int(r.get("emittedBytes") or 0)) for r in shields)
    hints = _collect_lesson_candidates(window)

    report = "\n".join([
        "# Harness Telemetry Retro",
        f"- Records analyzed: {len(window)} (total={len(records)})",
        f"- Post-PR escapes: {total_escaped} across {len(escapes)} audit(s)",
        f"- Mutation runs: {len(muts)}" + (f" (avg score={avg_mut}%)" if avg_mut is not None else ""),
        f"- Hook latency: p50={_percentile(hooks, 50)}ms, p95={_percentile(hooks, 95)}ms ({len(hooks)} sample(s))",
        f"- Context shield bytes saved: {saved_b}B across {len(shields)} command(s)",
        "", "## Proposed Improvements (Read-Only)", *(hints or ["- (no anomalies or recurring failures detected)"]),
    ]) + "\n"
    if out_path is not None:
        state_mod.atomic_write_text(out_path, report)
    return GateResult(
        ok=True, gate="retro", summary=f"records={len(window)} escapes={total_escaped} savedBytes={saved_b}" + (f" out={out_path.name}" if out_path else ""),
        data={"records": len(window), "postPrEscapes": total_escaped, "avgMutationScore": avg_mut, "savedBytes": saved_b, "report": report},
    )
def cmd_lessons_suggest(args: Any, ctx: HarnessContext) -> GateResult:
    """Propose read-only docs/canon/lessons.md rules from recurring metrics without modifying files."""
    records = state_mod.read_metrics(ctx.main_project_root)
    suggestions = _collect_lesson_candidates(records)
    return GateResult(ok=True, gate="lessons-suggest", summary=f"records={len(records)} suggestions={len(suggestions)}", data={"records": len(records), "suggestions": suggestions})
def _has_dirty_code_tree(workspace: Path) -> bool:
    st = state_mod.run_git(workspace, ["status", "--porcelain"])
    if st.returncode != 0:
        return True
    exempt_prefixes = (".harness/", "docs/walkthroughs/", "docs/canon/", "docs/superpowers/", ".agents/")
    exempt_files = {"docs/parking-lot.md", "PLAN.md", "SPEC.md", "harness_analysis.md"}
    for raw in st.stdout.splitlines():
        if not raw.strip():
            continue
        part = raw[3:].strip()
        norm = normalize_rel_path((part.split(" -> ", 1)[1] if " -> " in part else part).strip('"'))
        if norm and not norm.startswith(exempt_prefixes) and norm not in exempt_files:
            return True
    return False
def cmd_pre_pr_run(args: Any, ctx: HarnessContext) -> GateResult:
    """Orchestrate pre-PR quality gates honoring quick_fix exemption and agy_opus exit-44 --resume continuation."""
    is_resume = bool(getattr(args, "resume", False))
    targets = [normalize_rel_path(t) for t in (getattr(args, "target", None) or []) if normalize_rel_path(t)]
    plan_arg, as_json = getattr(args, "plan", None), bool(getattr(args, "json", False))

    if not is_resume and _has_dirty_code_tree(ctx.workspace):
        return GateResult(ok=False, gate="pre-pr-run", summary="dirty-working-tree:commit-or-stash-changes-first")

    t_class = str((state_mod.read_json_file(ctx.branch_state_dir / "track.json") or {}).get("class") or "")
    if t_class == "pr_review":
        return GateResult(ok=False, gate="pre-pr-run", summary="pr_review-track-is-read-only")
    if t_class == "quick_fix":
        v_res = dispatch_command("verify-pr-stamps", type("VArgs", (), {"branch": None})(), ctx)
        if not v_res.ok:
            return GateResult(ok=False, gate="pre-pr-run", exit_code=v_res.exit_code, status=v_res.status, summary=v_res.summary, next_cmd=v_res.next_cmd, details=v_res.details, data=v_res.data)
        return GateResult(ok=True, gate="pre-pr-run", summary=f"quick_fix-exempt ({v_res.summary})", data={"track": "quick_fix", "exempt": True, "verify": v_res.data})

    state_dir = ctx.branch_state_dir
    has_pending = isinstance(state_mod.read_json_file(state_dir / "agent-step.json"), dict) or isinstance(state_mod.read_json_file(state_dir / "workflow-executed.json"), dict)
    if has_pending and not is_resume:
        return GateResult(ok=False, gate="pre-pr-run", summary="pending-agent-step-use-resume", next_cmd=f"python3 {ctx.cli_path} pre-pr-run --resume")

    cur_sha = state_mod.compute_code_tree_sha(ctx.workspace)
    pr_stamp = state_mod.read_json_file(state_dir / "pr-review-pass.json") or {}
    stamp_fresh = (
        not is_resume and not has_pending and not targets and pr_stamp.get("verdict") == "PASS"
        and pr_stamp.get("criticalCount") == 0 and pr_stamp.get("importantCount") == 0
        and pr_stamp.get("codeTreeSha") == cur_sha and cur_sha != "UNBORN"
    )
    rev_data: dict[str, Any] = pr_stamp if stamp_fresh else {}
    if not stamp_fresh:
        rev_ns = type("RevArgs", (), {
            "kind": "pre-pr", "provider": None, "model": None, "max_rounds": None, "plan": plan_arg,
            "allow_file": [], "target": targets, "auto_stamp": True, "reset_rounds": False,
            "prepare": False, "resume": is_resume, "record_file": None, "record_stdin": False,
            "agent_step_failed": None, "json": as_json,
        })()
        rev_res = dispatch_command("review", rev_ns, ctx)
        if rev_res.exit_code == EXIT_AGENT_STEP_REQUIRED:
            return GateResult(ok=False, gate="pre-pr-run", exit_code=EXIT_AGENT_STEP_REQUIRED, status="AGENT_STEP_REQUIRED", summary=rev_res.summary, next_cmd=f"python3 {ctx.cli_path} pre-pr-run --resume", data=rev_res.data)
        if not rev_res.ok:
            return GateResult(ok=False, gate="pre-pr-run", exit_code=rev_res.exit_code, status=rev_res.status, summary=f"review:{rev_res.summary}", next_cmd=rev_res.next_cmd, details=rev_res.details, data=rev_res.data)
        rev_data = rev_res.data

    mut_ns = type("MutArgs", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False, "json": as_json})()
    mut_res = dispatch_command("mutation", mut_ns, ctx)
    if not mut_res.ok:
        return GateResult(ok=False, gate="pre-pr-run", exit_code=mut_res.exit_code, status=mut_res.status, summary=f"mutation:{mut_res.summary}", next_cmd=mut_res.next_cmd, details=mut_res.details, data={"review": rev_data, "mutation": mut_res.data})

    v_res = dispatch_command("verify-pr-stamps", type("VArgs", (), {"branch": None})(), ctx)
    if not v_res.ok:
        return GateResult(ok=False, gate="pre-pr-run", exit_code=v_res.exit_code, status=v_res.status, summary=f"verify-pr-stamps:{v_res.summary}", next_cmd=v_res.next_cmd, details=v_res.details, data={"review": rev_data, "mutation": mut_res.data, "verify": v_res.data})
    return GateResult(ok=True, gate="pre-pr-run", summary=f"all-gates-passed ({v_res.summary})", data={"review": rev_data, "mutation": mut_res.data, "verify": v_res.data})
