"""7-language incremental mutation gate orchestrator, Stryker unitCwd guard, and stamp writer."""
from __future__ import annotations

import contextlib, glob, os, re, shlex, shutil, signal, subprocess, time  # noqa: E401
from pathlib import Path
from typing import Any, Optional, Sequence

from harness_lib import (
    EXIT_CIRCUIT_BREAKER, EXIT_FAIL, EXIT_OK, GateResult, HarnessContext,
    normalize_rel_path, state as state_mod, validate_stamp_payload,
)
from harness_lib.mutation import discover, parsers

MAX_MUTATION_ROUNDS = 2
MAX_CONSECUTIVE_ERRORS = 3
MUTATION_SCHEMA_VERSION = 2
MAX_MUTATION_CHAIN = 25
MUTATION_STAMP_FILE = "mutation.json"
MUTATION_ROUNDS_FILE = "mutation-rounds.json"

_PLACEHOLDER_RE = re.compile(
    r"\{changed_files_space\}|\{changed_files\}|\{repeat:([^}]+)\}"
    r"|\{solution(?::([^}]+))?\}|\{exclude:([^}]+)\}"
    r"|\{project:([^}]+)\}|\{test_project:([^}]+)\}|\{output\}"
)


def _rel_posix(path: Path, start: Path) -> str:
    return os.path.relpath(str(path), str(start)).replace(os.sep, "/")


def solution_files(directory: Path) -> list[str]:
    return sorted(Path(p).name for pat in ("*.slnx", "*.sln") for p in glob.glob(str(directory / pat)) if Path(p).is_file())


def find_solution(root: Path, prof: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
    explicit = prof.get("solution")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip(), None
    names = solution_files(root)
    if len(names) > 1:
        return None, f"multiple solution files in {root} ({', '.join(names)}); set 'solution' in .harness/mutation.json"
    return (names[0] if names else None), None


def render_command(
    template: str, rel_files: Sequence[str], solution: Optional[str] = None,
    exclude: Optional[Sequence[str]] = None, project: Optional[str] = None,
    test_projects: Optional[Sequence[str]] = None, output: Optional[str] = None,
) -> str:
    """Substitute declarative profile placeholders with shell-quoted relative paths."""
    quoted = [shlex.quote(f) for f in rel_files]
    excl = list(exclude or ())
    joined_comma, joined_space = shlex.quote(",".join(rel_files)), " ".join(quoted)

    def _sub(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok == "{changed_files}":
            return joined_comma
        if tok == "{changed_files_space}":
            return joined_space
        if tok.startswith("{solution"):
            if not solution:
                return ""
            flag = (match.group(2) or "").strip()
            return f"{flag} {shlex.quote(solution)}" if flag else shlex.quote(solution)
        if tok.startswith("{project:"):
            return f"{match.group(4).strip()} {shlex.quote(project)}" if project else ""
        if tok.startswith("{test_project:"):
            flag = match.group(5).strip()
            return " ".join(f"{flag} {shlex.quote(t)}" for t in (test_projects or ()))
        if tok == "{output}":
            return shlex.quote(output or "")
        if tok.startswith("{exclude:"):
            flag = match.group(3).strip()
            return " ".join(f"{flag} {shlex.quote(str(x))}" for x in excl)
        flag = match.group(1).strip()
        return " ".join(f"{flag} {q}" for q in quoted)

    return _PLACEHOLDER_RE.sub(_sub, template)


def _run_proc(cmd: str, cwd: Path, timeout_sec: float) -> tuple[Optional[int], bool, str]:
    proc = subprocess.Popen(
        cmd, shell=True, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=max(1.0, float(timeout_sec)))
        return proc.returncode, False, out or ""
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return None, True, out or ""


def _resolve_report_path(root: Path, report_pattern: str) -> Optional[Path]:
    full = str(root / report_pattern)
    if any(ch in report_pattern for ch in ("*", "?", "[")):
        hits = [Path(p) for p in glob.glob(full, recursive=True) if Path(p).is_file()]
        return max(hits, key=lambda p: p.stat().st_mtime) if hits else None
    cand = Path(full)
    return cand if cand.is_file() else None


def _clean_stale_reports(root: Path, report_pattern: str) -> None:
    full = str(root / report_pattern)
    targets = [Path(p) for p in glob.glob(full, recursive=True)] if any(ch in report_pattern for ch in ("*", "?", "[")) else [Path(full)]
    for p in targets:
        if p.is_file() and state_mod.is_path_within(root, p):
            with contextlib.suppress(OSError):
                p.unlink()


def _clean_artifact_paths(root: Path, rel_paths: Sequence[str]) -> None:
    real_root = root.resolve()
    for rel in rel_paths:
        if not rel or os.path.isabs(rel):
            continue
        cand = real_root / rel
        if cand == real_root:
            continue
        with contextlib.suppress(OSError):
            if cand.is_symlink() or cand.is_file():
                cand.unlink()
            elif cand.is_dir() and state_mod.is_path_within(real_root, cand.resolve()):
                shutil.rmtree(cand)


def _save_failure_log(ctx: HarnessContext, sub_group: str, unit_label: str, cwd: Path, cmd: str, output: str) -> str:
    safe_g = re.sub(r"[^A-Za-z0-9._-]+", "_", sub_group) or "default"
    safe_u = re.sub(r"[^A-Za-z0-9._-]+", "_", unit_label) or "run"
    dest = ctx.harness_dir / "mutation-logs" / ctx.branch_slug / safe_g / f"{safe_u}.log"
    state_mod.atomic_write_text(dest, f"$ (cwd: {cwd})\n$ {cmd}\n\n{output}")
    return _rel_posix(dest, ctx.main_project_root)


def _has_dirty_code_tree(workspace: Path) -> bool:
    res = state_mod.run_git(workspace, ["status", "--porcelain", "-z", "--untracked-files=normal"])
    if res.returncode != 0:
        return True
    toks = res.stdout.split("\0")
    idx = 0
    while idx < len(toks):
        entry = toks[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy, path_part = entry[:2], normalize_rel_path(entry[3:])
        if "R" in xy or "C" in xy:
            idx += 1
        if path_part and not path_part.startswith("docs/walkthroughs/") and path_part != "docs/parking-lot.md":
            return True
    return False


def _load_rounds_state(state_dir: Path) -> dict[str, Any]:
    rpath = state_dir / MUTATION_ROUNDS_FILE
    exists = rpath.exists() or rpath.is_symlink()
    raw = state_mod.read_json_file(rpath)
    if exists and not isinstance(raw, dict):
        return {"completedRounds": MAX_MUTATION_ROUNDS, "consecutiveErrors": MAX_CONSECUTIVE_ERRORS, "circuitBreakerTripped": True}
    raw = raw or {}
    comp = raw.get("completedRounds")
    errs = raw.get("consecutiveErrors")
    return {
        "completedRounds": comp if type(comp) is int and comp >= 0 else 0,
        "consecutiveErrors": errs if type(errs) is int and errs >= 0 else 0,
        "circuitBreakerTripped": raw.get("circuitBreakerTripped") is True,
    }


def _write_rounds_state(state_dir: Path, branch: str, st: dict[str, Any], latest_status: str) -> None:
    state_mod.atomic_write_json(state_dir, MUTATION_ROUNDS_FILE, {
        "branch": branch, "maxRounds": MAX_MUTATION_ROUNDS, "completedRounds": st["completedRounds"],
        "consecutiveErrors": st["consecutiveErrors"], "circuitBreakerTripped": st["circuitBreakerTripped"],
        "latestStatus": latest_status, "timestamp": state_mod.utc_now_iso(),
    })


def _resolve_baseline(workspace: Path, state_dir: Path, branch: str) -> tuple[Optional[dict[str, Any]], str]:
    spath = state_dir / MUTATION_STAMP_FILE
    if not spath.is_file():
        return None, "no previous mutation approval (baseline)"
    data = state_mod.read_json_file(spath)
    if not isinstance(data, dict):
        return None, "previous mutation approval is unreadable/corrupt"
    if data.get("verdict") != "PASS" or data.get("status") != "pass" or data.get("mode") != "tool":
        return None, f"previous approval is not a tool-mode pass stamp (status={data.get('status')}, mode={data.get('mode')})"
    if type(data.get("schemaVersion")) is not int or data["schemaVersion"] < MUTATION_SCHEMA_VERSION:
        return None, "previous approval is a legacy (<2) stamp without per-file results"
    if data.get("branch") != branch:
        return None, f"previous approval belongs to another branch ({data.get('branch')})"
    head_oid, rec_sha = str(data.get("headOid") or ""), str(data.get("codeTreeSha") or "")
    if not state_mod.HEX_OID_RE.fullmatch(head_oid) or state_mod.compute_code_tree_sha(workspace, head_oid) != rec_sha:
        return None, "previous approval is not bound to its recorded commit (chain broken)"
    return data, ""


def _unit_spec(root: Path, prof: dict[str, Any], group: dict[str, Any], idx: int, unit: dict[str, Any], exclude: Sequence[str]) -> dict[str, Any]:
    unit_cwd_mode = prof.get("unitCwd", "project")
    cwd = root if unit_cwd_mode == "root" else (root / os.path.dirname(unit["project"]))
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.splitext(os.path.basename(unit["project"]))[0])
    unit_out = f"{prof['outputDir']}/{group['name']}/{idx}-{stem}"
    cmd = render_command(
        prof["groupRun"], unit["mutate"], exclude=exclude,
        project=_rel_posix(root / unit["project"], cwd),
        test_projects=[_rel_posix(root / t, cwd) for t in group["testProjects"]],
        output=_rel_posix(root / unit_out, cwd),
    )
    return {"cwd": cwd, "command": cmd, "outputDir": unit_out}


def _execute_grouped(
    ctx: HarnessContext, prof: dict[str, Any], root: Path, tool_files: list[str],
    inc: dict[str, Any], threshold: float, dry_run: bool,
) -> dict[str, Any]:
    run_files = inc["rerunFiles"] if inc["runKind"] == "incremental" else tool_files
    rel_files = discover.workdir_relative(ctx.workspace, root, run_files)
    total_timeout = int(prof.get("timeout", 1800))
    group_timeout = int(prof["groupTimeout"]) if prof.get("groupTimeout") else None
    template, out_dir = prof.get("groupRun"), prof.get("outputDir")
    if not (isinstance(template, str) and template.strip() and isinstance(out_dir, str) and out_dir.strip() and str(prof.get("report", "")).startswith(out_dir + "/")):
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": "groups require 'groupRun' and 'outputDir'"}
    if prof.get("unitCwd", "project") not in ("project", "root"):
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": "'unitCwd' must be 'project' or 'root'"}

    pl = discover.plan_groups(root, prof, rel_files)
    if "error" in pl:
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": pl["error"]}

    exclude = [str(x) for x in (prof.get("exclude") or [])] if isinstance(prof.get("exclude"), list) else []
    allowed = prof.get("allowedExitCodes") if isinstance(prof.get("allowedExitCodes"), list) else [0, 1]
    specs: dict[tuple[str, int], dict[str, Any]] = {}
    for g in pl["groups"]:
        for idx, u in enumerate(g["units"], 1):
            sp = _unit_spec(root, prof, g, idx, u, exclude)
            sols = solution_files(sp["cwd"])
            if sols:
                where = _rel_posix(sp["cwd"], ctx.workspace) or "."
                return {
                    "status": "error", "mode": "error", "errorKind": "config",
                    "reason": f"group {g['name']}, project {u['project']}: unitCwd '{where}' contains solution file {', '.join(sols)} (Stryker 5.x rejects --project/--test-project in solution mode)",
                }
            specs[(g["name"], idx)] = sp

    total_units = sum(len(g["units"]) for g in pl["groups"]) + len(inc["carried"])
    if dry_run:
        return {
            "status": "dry_run", "mode": "dry_run", "tool": prof["id"], "threshold": threshold,
            "runKind": inc["runKind"], "fullReason": inc["fullReason"], "incremental": inc if inc["runKind"] != "full" else None,
            "configHash": discover.config_fingerprint(ctx.workspace, prof), "changedFiles": tool_files,
            "totalUnits": total_units, "executedUnits": 0,
            "groups": [{"name": g["name"], "status": "run" if g["units"] else "skipped", "units": [{"project": u["project"], "cwd": _rel_posix(specs[(g["name"], i)]["cwd"], ctx.workspace), "command": specs[(g["name"], i)]["command"]} for i, u in enumerate(g["units"], 1)]} for g in pl["groups"]],
        }

    cleanup_cands = [str(p) for p in (prof.get("cleanupPaths") or []) if isinstance(p, str) and p and not (root / p).exists()]
    _clean_stale_reports(root, prof["report"])
    started = time.monotonic()
    summaries, results, new_entries = [], [], []
    entries_complete, executed_units = True, 0
    try:
        for g in pl["groups"]:
            summ: dict[str, Any] = {"name": g["name"], "status": "skipped", "reason": g["reason"], "killed": 0, "survived": 0, "timeout": 0, "score": None}
            summaries.append(summ)
            if not g["units"]:
                continue
            g_start = time.monotonic()
            gr: dict[str, Any] = {"name": g["name"], "status": "ok", "killed": 0, "timeout": 0, "survived": []}
            for idx, u in enumerate(g["units"], 1):
                rem_tot = total_timeout - (time.monotonic() - started)
                rem_grp = (group_timeout - (time.monotonic() - g_start)) if group_timeout else rem_tot
                if rem_tot <= 0:
                    gr.update(status="error", reason=f"total timeout ({total_timeout}s) exhausted")
                    break
                sp = specs[(g["name"], idx)]
                executed_units += 1
                rc, timed_out, out_txt = _run_proc(sp["command"], sp["cwd"], min(rem_tot, rem_grp))
                fail_msg: Optional[str] = None
                parsed: dict[str, Any] = {}
                if timed_out:
                    fail_msg = f"timeout exceeded while mutating {u['project']}"
                elif rc not in allowed:
                    fail_msg = f"mutation tool exited with {rc} on {u['project']} (allowed: {allowed})"
                else:
                    rep = _resolve_report_path(root, sp["outputDir"] + prof["report"][len(out_dir) :])
                    if rep is None:
                        fail_msg = f"report not produced for {u['project']}"
                    else:
                        parsed = parsers.parse_report(prof["parser"], rep.read_text(encoding="utf-8", errors="replace"))
                        if "error" in parsed:
                            fail_msg = f"{u['project']}: {parsed['error']}"
                if fail_msg:
                    log_rel = _save_failure_log(ctx, g["name"], os.path.basename(sp["outputDir"]), sp["cwd"], sp["command"], out_txt)
                    gr.update(status="error", reason=fail_msg, logFile=log_rel)
                    break
                unit_ws_files = [normalize_rel_path(_rel_posix(root / f, ctx.workspace)) for f in u["files"]]
                ents = parsers.build_entries(parsed, unit_ws_files, group=g["name"], project=u["project"])
                if ents is None:
                    entries_complete = False
                else:
                    new_entries.extend(ents)
                if not parsed.get("no_mutants"):
                    gr["killed"] += parsed["killed"]
                    gr["timeout"] += parsed["timeout"]
                    gr["survived"].extend(parsed["survived"])
            summ["status"], summ["reason"] = gr["status"], gr.get("reason", "")
            if gr["status"] == "error":
                summ["logFile"] = gr.get("logFile")
            elif gr["status"] == "ok":
                mg = parsers.merge_groups([gr])
                summ.update(killed=mg["killed"], timeout=mg["timeout"], survived=len(mg["survived"]), score=mg["score"])
            results.append(gr)
    finally:
        _clean_stale_reports(root, prof["report"])
        _clean_artifact_paths(root, cleanup_cands)

    carried_res = parsers.entries_as_group_results(inc["carried"]) if inc["runKind"] == "incremental" else []
    if carried_res:
        ran = {s["name"] for s in summaries}
        for s_item in summaries:
            if s_item["status"] in ("ok", "skipped"):
                own = [e for e in inc["carried"] if e.get("group") == s_item["name"]]
                if own:
                    mm = parsers.merge_groups([r for r in results if r["name"] == s_item["name"]] + parsers.entries_as_group_results(own))
                    s_item.update(killed=mm["killed"], timeout=mm["timeout"], survived=len(mm["survived"]), score=mm["score"])
                    if s_item["status"] == "skipped":
                        s_item.update(status="carried", reason="carried from previous approval")
        summaries.extend(parsers.carried_group_summaries(inc["carried"], skip=list(ran)))

    failed = [s for s in summaries if s["status"] == "error"]
    merged = parsers.merge_groups(results + carried_res)
    all_entries = (inc["carried"] + new_entries) if (entries_complete and not failed) else None
    carried_files = sorted({f for e in inc["carried"] for f in e.get("files", [])})
    inc_meta = None if inc["runKind"] == "full" else {
        "basedOn": inc["basedOn"], "classification": inc["classification"], "rerunFiles": inc["rerunFiles"],
        "carriedFiles": carried_files, "droppedFiles": inc["droppedFiles"], "rerunGroups": inc["rerunGroups"],
        "carriedGroups": sorted({str(e["group"]) for e in inc["carried"] if e.get("group")} - set(inc["rerunGroups"])),
    }
    base_out: dict[str, Any] = {
        "tool": prof["id"], "mode": "tool", "threshold": threshold, "changedFiles": tool_files, "groups": summaries,
        "killed": merged["killed"], "timeout": merged["timeout"], "survived": merged["survived"], "score": merged["score"],
        "runKind": inc["runKind"], "fullReason": inc["fullReason"], "configHash": discover.config_fingerprint(ctx.workspace, prof),
        "mutatedFiles": inc["rerunFiles"] if inc["runKind"] != "carried" else [], "incremental": inc_meta,
        "fileResults": all_entries, "totalUnits": max(1, total_units), "executedUnits": executed_units,
    }
    if failed:
        base_out.update(status="error", mode="error", score=None, reason="group(s) failed: " + "; ".join(f"{s['name']}: {s['reason']}" for s in failed))
        return base_out
    if not merged["total"]:
        base_out.update(status="skipped", mode="skipped", score=None, reason="no mutatable code in changed files (0 mutants)")
        return base_out
    ok = float(merged["score"]) >= threshold
    reason = f"weighted score {merged['score']:.2f} {'>=' if ok else '<'} threshold {threshold}"
    if inc["runKind"] == "incremental":
        reason += f"; incremental: {len(inc['rerunFiles'])} file(s) re-run, {len(carried_files)} carried"
    base_out.update(status="pass" if ok else "fail", reason=reason)
    return base_out


def _execute_mutation_plan(args: Any, ctx: HarnessContext, threshold: float, baseline: Optional[dict[str, Any]], baseline_why: str) -> dict[str, Any]:
    ws = ctx.workspace
    base_ref = state_mod.resolve_base_branch(ws)
    files, diff_err = discover.changed_source_files(ws, base_ref)
    if files is None:
        return {"status": "error", "mode": "error", "reason": f"cannot compute changed files: {diff_err}", "totalUnits": 0, "executedUnits": 0}
    dry_run = bool(getattr(args, "dry_run", False))
    llm_report = str(getattr(args, "llm_report", "") or "").strip()

    if llm_report:
        lpath = Path(llm_report).resolve() if os.path.isabs(llm_report) else (ws / llm_report).resolve()
        if not (state_mod.is_path_within(ctx.main_project_root, lpath) or state_mod.is_path_within(ws, lpath)):
            return {"status": "error", "mode": "error", "errorKind": "config", "reason": "--llm-report must reside inside project root", "totalUnits": 0, "executedUnits": 0}
        prof = discover.detect_profile(ws, ctx.main_project_root)
        if isinstance(prof, dict) and "_error" in prof:
            return {"status": "error", "mode": "error", "errorKind": "config", "reason": prof["_error"], "totalUnits": 0, "executedUnits": 0}
        if prof is not None and files:
            t_files = discover.filter_profile_files(ws, files, prof)
            if t_files and len(t_files) == len(files):
                chk_rc, _, _ = _run_proc(str(prof.get("check", "true")), Path(str(prof["_root"])), 30)
                if chk_rc == 0:
                    return {"status": "error", "mode": "error", "reason": f"real mutation tool is available ({prof['id']}); --llm-report forbidden", "totalUnits": len(files), "executedUnits": 0}
        try:
            parsed = parsers.parse_llm(lpath.read_text(encoding="utf-8"))
        except OSError as exc:
            return {"status": "error", "mode": "error", "reason": f"cannot read llm report: {exc}", "totalUnits": len(files), "executedUnits": 0}
        if "error" in parsed:
            return {"status": "error", "mode": "error", "reason": parsed["error"], "tool": "llm", "totalUnits": len(files), "executedUnits": 0}
        ok = float(parsed["score"]) >= threshold
        return {
            "status": "pass" if ok else "fail", "mode": "llm", "tool": "llm", "score": parsed["score"], "threshold": threshold,
            "killed": parsed["killed"], "timeout": 0, "survived": parsed["survived"], "changedFiles": files,
            "runKind": "full", "fullReason": "llm-report", "totalUnits": max(1, len(files)), "executedUnits": max(1, len(files)),
            "reason": f"llm score {parsed['score']:.2f} {'>=' if ok else '<'} threshold {threshold}",
        }

    if not files:
        return {"status": "skipped", "mode": "skipped", "tool": None, "score": None, "threshold": threshold, "survived": [], "changedFiles": [], "runKind": "full", "reason": "no changed source files", "totalUnits": 0, "executedUnits": 0}

    prof = discover.detect_profile(ws, ctx.main_project_root)
    if isinstance(prof, dict) and "_error" in prof:
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": prof["_error"], "changedFiles": files, "totalUnits": len(files), "executedUnits": 0}
    if prof is None:
        return {"status": "needs_llm", "mode": "llm", "tool": None, "score": None, "threshold": threshold, "survived": [], "changedFiles": files, "reason": "no mutation profile matched", "totalUnits": len(files), "executedUnits": 0}

    tool_files = discover.filter_profile_files(ws, files, prof)
    if not tool_files or len(tool_files) < len(files):
        why = f"no changed files match profile {prof['id']}" if not tool_files else f"mixed-language files uncovered by {prof['id']}"
        return {"status": "needs_llm", "mode": "llm", "tool": prof["id"], "score": None, "threshold": threshold, "survived": [], "changedFiles": files, "reason": why, "totalUnits": len(files), "executedUnits": 0}

    inc = discover.incremental_decision(ws, prof, tool_files, baseline, baseline_rejected=baseline_why, force_full=bool(getattr(args, "full", False)))
    if getattr(args, "incremental", False) and inc["runKind"] == "full":
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": "--incremental requested but full run would be needed: " + inc["fullReason"], "changedFiles": tool_files, "totalUnits": len(tool_files), "executedUnits": 0}

    if inc["runKind"] == "carried" and not dry_run:
        m = parsers.merge_entries(inc["carried"])
        carried_files = sorted({f for e in inc["carried"] for f in e.get("files", [])})
        inc_meta = {"basedOn": inc["basedOn"], "classification": inc["classification"], "rerunFiles": [], "carriedFiles": carried_files, "droppedFiles": inc["droppedFiles"], "rerunGroups": [], "carriedGroups": sorted({str(e["group"]) for e in inc["carried"] if e.get("group")})}
        if not m["total"]:
            return {"status": "skipped", "mode": "skipped", "tool": prof["id"], "score": None, "threshold": threshold, "survived": [], "changedFiles": tool_files, "runKind": "carried", "configHash": discover.config_fingerprint(ws, prof), "incremental": inc_meta, "fileResults": inc["carried"], "mutatedFiles": [], "reason": "no mutatable code (carried)", "totalUnits": len(tool_files), "executedUnits": 0}
        ok = float(m["score"]) >= threshold
        return {
            "status": "pass" if ok else "fail", "mode": "tool", "tool": prof["id"], "score": m["score"], "threshold": threshold,
            "killed": m["killed"], "timeout": m["timeout"], "survived": m["survived"], "changedFiles": tool_files,
            "groups": parsers.carried_group_summaries(inc["carried"]), "runKind": "carried",
            "configHash": discover.config_fingerprint(ws, prof), "mutatedFiles": [], "incremental": inc_meta,
            "fileResults": inc["carried"], "totalUnits": len(tool_files), "executedUnits": 0,
            "reason": f"weighted score {m['score']:.2f} {'>=' if ok else '<'} threshold {threshold} (carried)",
        }

    root = Path(str(prof["_root"])).resolve()
    if not dry_run:
        chk_rc, chk_to, _ = _run_proc(str(prof.get("check", "true")), root, 30)
        if chk_to or chk_rc != 0:
            return {"status": "needs_llm", "mode": "llm", "tool": prof["id"], "score": None, "threshold": threshold, "survived": [], "changedFiles": files, "reason": f"tool not available for profile {prof['id']}", "totalUnits": len(tool_files), "executedUnits": 0}

    if discover.grouping_enabled(prof):
        return _execute_grouped(ctx, prof, root, tool_files, inc, threshold, dry_run)

    run_files = inc["rerunFiles"] if inc["runKind"] == "incremental" else tool_files
    rel_files = discover.workdir_relative(ws, root, run_files)
    sol, sol_err = find_solution(root, prof)
    if sol_err and "{solution" in str(prof["run"]):
        return {"status": "error", "mode": "error", "errorKind": "config", "reason": sol_err, "changedFiles": tool_files, "totalUnits": len(tool_files), "executedUnits": 0}
    exclude = [str(x) for x in (prof.get("exclude") or [])] if isinstance(prof.get("exclude"), list) else []
    cmd = render_command(str(prof["run"]), rel_files, solution=sol, exclude=exclude)
    if dry_run:
        return {"status": "dry_run", "mode": "dry_run", "tool": prof["id"], "threshold": threshold, "runKind": inc["runKind"], "fullReason": inc["fullReason"], "incremental": inc if inc["runKind"] != "full" else None, "changedFiles": tool_files, "units": [{"cwd": _rel_posix(root, ws), "command": cmd}], "totalUnits": len(tool_files), "executedUnits": 0}

    cleanup_cands = [str(p) for p in (prof.get("cleanupPaths") or []) if isinstance(p, str) and p and not (root / p).exists()]
    _clean_stale_reports(root, str(prof["report"]))
    try:
        rc, timed_out, out_txt = _run_proc(cmd, root, float(prof.get("timeout", 1800)))
        allowed = prof.get("allowedExitCodes") if isinstance(prof.get("allowedExitCodes"), list) else [0, 1]
        if timed_out or rc not in allowed:
            log_rel = _save_failure_log(ctx, prof["id"], "single", root, cmd, out_txt)
            why = "mutation tool timed out" if timed_out else f"mutation tool crashed with exit code {rc} (allowed: {allowed})"
            return {"status": "error", "mode": "error", "tool": prof["id"], "reason": f"{why} (log: {log_rel})", "logFile": log_rel, "totalUnits": len(tool_files), "executedUnits": len(run_files)}
        rep = _resolve_report_path(root, str(prof["report"]))
        if rep is None:
            log_rel = _save_failure_log(ctx, prof["id"], "missing-report", root, cmd, out_txt)
            return {"status": "error", "mode": "error", "tool": prof["id"], "reason": f"report not produced: {prof['report']} (log: {log_rel})", "logFile": log_rel, "totalUnits": len(tool_files), "executedUnits": len(run_files)}
        parsed = parsers.parse_report(str(prof["parser"]), rep.read_text(encoding="utf-8", errors="replace"), changed_files=rel_files if prof.get("filterReportToChanged") else None)
    finally:
        _clean_stale_reports(root, str(prof["report"]))
        _clean_artifact_paths(root, cleanup_cands)

    if "error" in parsed:
        return {"status": "error", "mode": "error", "tool": prof["id"], "reason": parsed["error"], "totalUnits": len(tool_files), "executedUnits": len(run_files)}

    new_ents = parsers.build_entries(parsed, run_files)
    all_entries: Optional[list[dict[str, Any]]] = new_ents
    carried_files = sorted({f for e in inc["carried"] for f in e.get("files", [])})
    if inc["runKind"] == "incremental":
        if new_ents is None:
            return {"status": "error", "mode": "error", "tool": prof["id"], "reason": "incremental run: parser returned no per-file results", "totalUnits": len(tool_files), "executedUnits": len(run_files)}
        all_entries = inc["carried"] + new_ents
        m = parsers.merge_entries(all_entries)
        parsed = {"no_mutants": True, "tool": prof["id"]} if not m["total"] else {"score": m["score"], "tool": prof["id"], "mode": "tool", "survived": m["survived"], "killed": m["killed"], "timeout": m["timeout"]}

    inc_meta = None if inc["runKind"] == "full" else {"basedOn": inc["basedOn"], "classification": inc["classification"], "rerunFiles": inc["rerunFiles"], "carriedFiles": carried_files, "droppedFiles": inc["droppedFiles"], "rerunGroups": [], "carriedGroups": []}
    if parsed.get("no_mutants"):
        return {"status": "skipped", "mode": "skipped", "tool": prof["id"], "score": None, "threshold": threshold, "survived": [], "changedFiles": tool_files, "runKind": inc["runKind"], "configHash": discover.config_fingerprint(ws, prof), "mutatedFiles": run_files, "incremental": inc_meta, "fileResults": all_entries, "reason": "no mutatable code in changed files (0 mutants)", "totalUnits": len(tool_files), "executedUnits": len(run_files)}
    ok = float(parsed["score"]) >= threshold
    reason = f"score {parsed['score']:.2f} {'>=' if ok else '<'} threshold {threshold}"
    if inc["runKind"] == "incremental":
        reason += f"; incremental: {len(inc['rerunFiles'])} file(s) re-run, {len(carried_files)} carried"
    return {
        "status": "pass" if ok else "fail", "mode": "tool", "tool": prof["id"], "score": parsed["score"], "threshold": threshold,
        "killed": parsed["killed"], "timeout": parsed["timeout"], "survived": parsed["survived"], "changedFiles": tool_files,
        "runKind": inc["runKind"], "fullReason": inc["fullReason"], "configHash": discover.config_fingerprint(ws, prof),
        "mutatedFiles": run_files, "incremental": inc_meta, "fileResults": all_entries, "reason": reason,
        "totalUnits": len(tool_files), "executedUnits": len(run_files),
    }


def cmd_mutation(args: Any, ctx: HarnessContext) -> GateResult:
    """Execute 7-language incremental mutation gate, circuit breaker, and schemaVersion-2 stamping."""
    if getattr(args, "full", False) and getattr(args, "incremental", False):
        return GateResult(ok=False, gate="mutation", summary="mutually-exclusive-flags:full,incremental")
    raw_thr = getattr(args, "threshold", None)
    threshold = int(raw_thr) if raw_thr is not None else int(ctx.config.get("mutationThreshold", 70))
    if threshold < 1 or threshold > 100:
        return GateResult(ok=False, gate="mutation", summary=f"invalid-threshold:{threshold}")

    state_dir = ctx.branch_state_dir
    if getattr(args, "reset_rounds", False):
        with state_mod.locked_state_file(state_dir, "mutation"):
            _write_rounds_state(state_dir, ctx.branch, {"completedRounds": 0, "consecutiveErrors": 0, "circuitBreakerTripped": False}, "reset")
        return GateResult(ok=True, gate="mutation", summary="rounds-reset")

    if getattr(args, "dry_run", False):
        base_data, base_why = _resolve_baseline(ctx.workspace, state_dir, ctx.branch)
        res = _execute_mutation_plan(args, ctx, float(threshold), base_data, base_why)
        res.pop("fileResults", None)
        ok_dry = res.get("status") == "dry_run"
        return GateResult(ok=ok_dry, gate="mutation", summary=f"dry-run status={res.get('status')} runKind={res.get('runKind', 'n/a')}", details=[str(res.get("reason") or "")] if not ok_dry else [], data=res)

    if state_mod.get_head_oid(ctx.workspace) == "UNBORN":
        return GateResult(ok=False, gate="mutation", summary="unborn-head")

    track = state_mod.read_json_file(state_dir / "track.json") or {}
    if track.get("class") == "quick_fix":
        return GateResult(ok=True, gate="mutation", summary="exempt track=quick_fix", data={"status": "exempt", "track": "quick_fix"})

    if _has_dirty_code_tree(ctx.workspace):
        return GateResult(ok=False, gate="mutation", summary="dirty-working-tree:commit-before-mutation")

    with state_mod.locked_state_file(state_dir, "mutation"):
        st = _load_rounds_state(state_dir)
        if st["circuitBreakerTripped"]:
            return GateResult(
                ok=False, gate="mutation", exit_code=EXIT_CIRCUIT_BREAKER,
                summary=f"circuit-breaker-tripped rounds={st['completedRounds']}/{MAX_MUTATION_ROUNDS} errors={st['consecutiveErrors']}/{MAX_CONSECUTIVE_ERRORS}",
            )
        head_before = state_mod.get_head_oid(ctx.workspace)
        prior_stamp = state_mod.read_json_file(state_dir / MUTATION_STAMP_FILE)
        b_data, b_why = (None, "llm-report runs are full") if getattr(args, "llm_report", None) else _resolve_baseline(ctx.workspace, state_dir, ctx.branch)
        t0 = time.monotonic()
        res = _execute_mutation_plan(args, ctx, float(threshold), b_data, b_why)
        duration_sec = round(time.monotonic() - t0, 2)
        file_results = res.pop("fileResults", None)
        status = str(res.get("status") or "error")

        if status in ("pass", "skipped") and (_has_dirty_code_tree(ctx.workspace) or state_mod.get_head_oid(ctx.workspace) != head_before):
            status = "error"
            res["status"], res["reason"] = "error", "working tree dirtied or HEAD moved during mutation run"

        survived = res.get("survived") if isinstance(res.get("survived"), list) else []
        tree_sha = state_mod.compute_code_tree_sha(ctx.workspace)
        stamped, exit_code = False, EXIT_OK

        if status in ("pass", "skipped"):
            st.update(completedRounds=0, consecutiveErrors=0)
            if getattr(args, "auto_stamp", False):
                inc_info = res.get("incremental") if isinstance(res.get("incremental"), dict) else None
                based_on = inc_info.get("basedOn") if inc_info else None
                prev_chain = (prior_stamp.get("chain") if isinstance(prior_stamp, dict) and isinstance(prior_stamp.get("chain"), list) else []) if based_on else []
                eff_score = 100.0 if status == "skipped" else res.get("score")
                stamp: dict[str, Any] = {
                    "schemaVersion": MUTATION_SCHEMA_VERSION, "verdict": "PASS", "status": status,
                    "codeTreeSha": tree_sha, "headOid": head_before, "score": eff_score, "rawScore": res.get("score"),
                    "threshold": threshold, "tool": res.get("tool"), "mode": res.get("mode"),
                    "reason": str(res.get("reason") or ""), "survivedCount": len(survived), "branch": ctx.branch,
                    "runKind": res.get("runKind") or "full", "basedOn": based_on,
                    "chain": (prev_chain + [based_on])[-MAX_MUTATION_CHAIN:] if based_on else [],
                    "fullReason": str(res.get("fullReason") or ""), "configHash": str(res.get("configHash") or ""),
                    "mutatedFiles": list(res.get("mutatedFiles") or []),
                    "carriedFiles": list((inc_info or {}).get("carriedFiles") or []),
                    "incremental": inc_info, "durationSec": duration_sec, "timestamp": state_mod.utc_now_iso(),
                }
                if isinstance(file_results, list):
                    stamp["fileResults"] = file_results
                v_ok, v_err = validate_stamp_payload("mutation", stamp)
                if not v_ok:
                    raise ValueError(v_err)
                state_mod.atomic_write_json(state_dir, MUTATION_STAMP_FILE, stamp)
                stamped = True
        elif status == "fail":
            st["completedRounds"] += 1
            st["consecutiveErrors"] = 0
            if st["completedRounds"] >= MAX_MUTATION_ROUNDS:
                st["circuitBreakerTripped"] = True
                exit_code = EXIT_CIRCUIT_BREAKER
            else:
                exit_code = EXIT_FAIL
        elif status == "error" and res.get("errorKind") == "config":
            exit_code = EXIT_FAIL
        elif status == "error":
            st["consecutiveErrors"] += 1
            if st["consecutiveErrors"] >= MAX_CONSECUTIVE_ERRORS:
                st["circuitBreakerTripped"] = True
                exit_code = EXIT_CIRCUIT_BREAKER
            else:
                exit_code = EXIT_FAIL

        _write_rounds_state(state_dir, ctx.branch, st, status)

    eff_metric_score = 100.0 if status == "skipped" else (res.get("score") if res.get("score") is not None else 0.0)
    with contextlib.suppress(Exception):
        state_mod.append_metric(ctx.main_project_root, "mutation_efficiency", {
            "mode": str(res.get("runKind") or res.get("mode") or status),
            "totalUnits": int(res.get("totalUnits", 0)),
            "executedUnits": int(res.get("executedUnits", 0)),
            "score": eff_metric_score,
            "verdict": status,
            "branch": ctx.branch,
            "tool": res.get("tool"),
            "survivedCount": len(survived),
            "survived": [{k: s.get(k) for k in ("file", "line", "mutator")} for s in survived[:20] if isinstance(s, dict)],
            "circuitBreakerTripped": st["circuitBreakerTripped"],
            "durationSec": duration_sec,
        })

    out_data = dict(res, stamped=stamped, circuitBreakerTripped=st["circuitBreakerTripped"], durationSec=duration_sec)
    ok_gate = status in ("pass", "skipped", "needs_llm")
    details: list[str] = []
    if not ok_gate:
        if res.get("reason"):
            details.append(str(res["reason"]))
        details.extend(parsers.format_survivor_table(survived, limit=15))
    summary = f"status={status} score={res.get('score')} threshold={threshold} runKind={res.get('runKind', 'n/a')} stamped={stamped}"
    return GateResult(ok=ok_gate, gate="mutation", summary=summary, exit_code=exit_code, details=details, data=out_data)
