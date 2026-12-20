"""Vertical slice for track, quick-fix, context7, ui, security(-scope), verify-pr-stamps, and clear-pr-audit."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Optional

from harness_lib import (
    GateResult,
    HarnessContext,
    PR_AUDIT_DIMENSIONS,
    TRACK_CLASSES,
    VERIFY_STATUS_BUDGET_EXCEEDED,
    VERIFY_STATUS_OK,
    VERIFY_STATUS_STAMP_MISSING,
    close_lifecycle,
    config as config_mod,
    state as state_mod,
    validate_stamp_payload,
)

GLOSSARY_H2_RE = re.compile(
    r"^##\s+(?:\d+\.\s+)?(?:Teknik Terimler Sözlüğü|Technical Glossary)\s*$",
    re.IGNORECASE,
)
WALKTHROUGH_H2_FILE_RE = re.compile(
    r"^##\s+(?:\d+\.\s+)?(?:Dosya Bazlı(?: Tam)? Değişiklik Analizi|File-by-File Change Analysis)\s*$",
    re.IGNORECASE,
)
UI_TEST_FILE_RE = re.compile(
    r"(?:^tests?/|/tests?/|\.(?:spec|test)\.[A-Za-z0-9]+$|(?:^|/)test_[^/]+\.py$|_test\.(?:py|go)$|(?:Tests?|Specs?)\.(?:cs|kt|swift)$)",
    re.IGNORECASE,
)
WEB_UI_SUFFIXES: tuple[str, ...] = (
    ".html",
    ".htm",
    ".tsx",
    ".jsx",
    ".vue",
    ".svelte",
    ".astro",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".component.ts",
)
ANDROID_LAYOUT_RE = re.compile(r"(?:^|/)res/layout/[^/]+\.xml$", re.IGNORECASE)


def _norm_rel(path_str: str) -> str:
    norm = (path_str or "").replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_test_file(rel_path: str) -> bool:
    return bool(UI_TEST_FILE_RE.search(_norm_rel(rel_path)))


def is_ui_file(rel_path: str) -> bool:
    norm = _norm_rel(rel_path)
    if not norm or is_test_file(norm) or norm.startswith(("docs/", ".harness/", ".agents/")):
        return False
    lower = norm.lower()
    if ANDROID_LAYOUT_RE.search(lower):
        return True
    return any(lower.endswith(sfx) for sfx in WEB_UI_SUFFIXES)


def is_glossary_exempt_doc(rel_path: str) -> bool:
    norm = _norm_rel(rel_path)
    return norm in ("AGENTS.md", "rules/AGENTS.md", "docs/canon/glossary.md", "docs/parking-lot.md")


def is_glossary_scoped_doc(rel_path: str) -> bool:
    norm = _norm_rel(rel_path)
    if is_glossary_exempt_doc(norm):
        return False
    return norm == "README.md" or (norm.startswith("docs/") and norm.endswith(".md"))


def has_glossary_section(markdown_text: str) -> bool:
    """Verify trailing non-empty '## Teknik Terimler Sözlüğü' or '## Technical Glossary' section."""
    lines = [ln.rstrip("\r") for ln in (markdown_text or "").split("\n")]
    in_fence = False
    last_h2_idx = -1
    last_h2_is_glossary = False
    for idx, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("## "):
            last_h2_idx = idx
            last_h2_is_glossary = bool(GLOSSARY_H2_RE.match(line.strip()))
    if last_h2_idx < 0 or not last_h2_is_glossary:
        return False
    tail = [
        ln.strip()
        for ln in lines[last_h2_idx + 1 :]
        if ln.strip() and not ln.strip().startswith("<!--")
    ]
    if not tail:
        return False
    # Require either at least one data table row (beyond header/separator) or bullet definition
    table_rows = [ln for ln in tail if "|" in ln and not re.fullmatch(r"[\s|:-]+", ln)]
    if len(table_rows) >= 2:
        return True
    bullet_rows = [ln for ln in tail if ln.startswith(("-", "*", "1.")) and len(ln) >= 10]
    return len(bullet_rows) >= 1


def validate_walkthrough(wt_text: str, diff_files: list[str]) -> tuple[bool, str]:
    """Validate >=2 Mermaid diagrams and 100% per-file Ne/Neden coverage in walkthrough markdown."""
    if not wt_text or not wt_text.strip():
        return False, "walkthrough markdown is empty"

    lines = [ln.rstrip("\r") for ln in wt_text.split("\n")]
    in_fence = False
    fence_ticks = 0
    mermaid_count = 0
    has_file_h2 = False
    in_file_h2 = False
    file_sec: list[tuple[bool, str]] = []

    for line in lines:
        stripped = line.lstrip(" \t")
        if in_fence:
            m_close = re.match(r"^(`{3,})[ \t]*$", stripped)
            if m_close and len(m_close.group(1)) >= fence_ticks:
                in_fence = False
                fence_ticks = 0
            if in_file_h2:
                file_sec.append((True, line))
            continue
        m_open = re.match(r"^(`{3,})(.*)$", stripped)
        if m_open:
            in_fence = True
            fence_ticks = len(m_open.group(1))
            lang = m_open.group(2).strip().lower()
            if lang == "mermaid" or lang.startswith("mermaid "):
                mermaid_count += 1
            if in_file_h2:
                file_sec.append((True, line))
            continue
        if line.startswith("## "):
            if WALKTHROUGH_H2_FILE_RE.match(line.strip()):
                has_file_h2 = True
                in_file_h2 = True
                continue
            if in_file_h2:
                in_file_h2 = False
        if in_file_h2:
            file_sec.append((False, line))

    if mermaid_count < 2:
        return False, f"walkthrough requires >= 2 Mermaid diagrams (found {mermaid_count})"
    if not has_file_h2:
        return False, "walkthrough missing '## Dosya Bazlı Değişiklik Analizi' / '## File-by-File Change Analysis'"

    required = []
    seen: set[str] = set()
    for raw in diff_files:
        norm = _norm_rel(raw)
        if not norm or norm.startswith("docs/walkthroughs/") or norm == "docs/parking-lot.md":
            continue
        if norm not in seen:
            seen.add(norm)
            required.append(norm)

    if not required:
        return True, ""

    h3_blocks: list[tuple[str, list[str]]] = []
    cur_hdr: Optional[str] = None
    cur_body: list[str] = []
    for is_f, ln in file_sec:
        if not is_f and re.match(r"^###[ \t]+", ln):
            if cur_hdr is not None:
                h3_blocks.append((cur_hdr, cur_body))
            cur_hdr = ln
            cur_body = []
        elif cur_hdr is not None and not is_f:
            cur_body.append(ln)
    if cur_hdr is not None:
        h3_blocks.append((cur_hdr, cur_body))

    what_re = re.compile(
        r"(?:Ne\s+(?:Değişti|Üretildi|Silindi|Eklendi)|What\s+(?:Changed|Was\s+(?:Added|Created|Updated|Removed|Deleted)))",
        re.IGNORECASE,
    )
    why_re = re.compile(
        r"(?:Neden(?:\s+(?:Değişti|Üretildi|Silindi|Eklendi))?|Why(?:\s+(?:It\s+)?(?:Changed|Added|Created|Removed|Deleted))?)",
        re.IGNORECASE,
    )

    missing: list[str] = []
    shallow: list[str] = []
    for req in required:
        pat = re.compile(r"(?<![A-Za-z0-9_./-])" + re.escape(req) + r"(?![A-Za-z0-9_./-])")
        matched = [body for hdr, body in h3_blocks if pat.search(hdr)]
        if not matched:
            missing.append(req)
            continue
        block_text = "\n".join(matched[0])
        if not what_re.search(block_text) or not why_re.search(block_text) or len(block_text.strip()) < 50:
            shallow.append(req)

    if missing:
        return False, f"walkthrough missing H3 per-file section for: {', '.join(missing)}"
    if shallow:
        return False, f"walkthrough has shallow Ne/Neden explanation for: {', '.join(shallow)}"
    return True, ""


def _write_stamp(state_dir: Path, stamp_name: str, payload: dict[str, Any]) -> None:
    ok, err = validate_stamp_payload(stamp_name, payload)
    if not ok:
        raise ValueError(err)
    filename = f"{stamp_name}.json"
    with state_mod.locked_state_file(state_dir, stamp_name):
        state_mod.atomic_write_json(state_dir, filename, payload)


def _track_budget_defaults(track_class: str, config: dict[str, Any]) -> tuple[int, int, Optional[int]]:
    budgets = config.get("budgets", {})
    spec = budgets.get(track_class, {}) if isinstance(budgets, dict) else {}
    if track_class == "full_project":
        return 20, 3500, None
    max_new = int(spec.get("maxNewProdFiles", 2))
    max_loc = int(spec.get("maxNetProdLoc", 250))
    max_touched = spec.get("maxTouchedFiles")
    return max_new, max_loc, (int(max_touched) if max_touched is not None else None)


def cmd_track(args: Any, ctx: HarnessContext) -> GateResult:
    track_class = str(getattr(args, "track_class", "") or "").strip()
    if track_class not in TRACK_CLASSES:
        return GateResult(ok=False, gate="track", summary=f"invalid-class:{track_class}")
    conf = getattr(args, "confidence", None)
    confidence = 1.0 if conf is None else float(conf)
    if confidence < 0.0 or confidence > 1.0:
        return GateResult(ok=False, gate="track", summary="confidence-out-of-range:0..1")

    max_new, max_loc, max_touched = _track_budget_defaults(track_class, ctx.config)
    payload: dict[str, Any] = {
        "class": track_class,
        "confidence": round(confidence, 4),
        "maxNewFiles": max_new,
        "maxNetLoc": max_loc,
        "timestamp": state_mod.utc_now_iso(),
    }
    if max_touched is not None:
        payload["maxTouchedFiles"] = max_touched
    _write_stamp(ctx.branch_state_dir, "track", payload)
    return GateResult(
        ok=True,
        gate="track",
        summary=f"class={track_class} maxNewFiles={max_new} maxNetLoc={max_loc}",
        data=payload,
    )


def cmd_quick_fix(args: Any, ctx: HarnessContext) -> GateResult:
    class _QuickArgs:
        track_class = "quick_fix"
        confidence = getattr(args, "confidence", 1.0)

    res = cmd_track(_QuickArgs(), ctx)
    res.gate = "quick-fix"
    return res


def cmd_context7(args: Any, ctx: HarnessContext) -> GateResult:
    pkg = str(getattr(args, "package", "") or "").strip()
    ver = str(getattr(args, "version", "") or "").strip()
    src = str(getattr(args, "source", "") or "").strip()
    if not pkg or pkg.startswith("-"):
        return GateResult(ok=False, gate="context7", summary="invalid-package")
    if not ver or ver.startswith("-"):
        return GateResult(ok=False, gate="context7", summary="invalid-version")
    if src not in ("locked", "greenfield-latest"):
        return GateResult(ok=False, gate="context7", summary=f"invalid-source:{src}")

    state_dir = ctx.branch_state_dir
    existing = state_mod.read_json_file(state_dir / "context7-verified.json") or {}
    packages = dict(existing.get("packages")) if isinstance(existing.get("packages"), dict) else {}
    now = state_mod.utc_now_iso()
    packages[pkg] = {"version": ver, "source": src, "verifiedAt": now}
    payload = {"packages": packages, "updatedAt": now}
    _write_stamp(state_dir, "context7-verified", payload)
    return GateResult(
        ok=True,
        gate="context7",
        summary=f"verified={pkg}@{ver} source={src}",
        data=payload,
    )


def cmd_ui(args: Any, ctx: HarnessContext) -> GateResult:
    verdict = str(getattr(args, "verdict", "") or "").strip()
    p0 = getattr(args, "p0", None)
    p1 = getattr(args, "p1", None)
    targets = [_norm_rel(t) for t in (getattr(args, "target", None) or []) if _norm_rel(t)]
    if verdict not in ("PASS", "FAIL"):
        return GateResult(ok=False, gate="ui", summary=f"invalid-verdict:{verdict}")
    if not isinstance(p0, int) or isinstance(p0, bool) or not isinstance(p1, int) or isinstance(p1, bool) or p0 < 0 or p1 < 0:
        return GateResult(ok=False, gate="ui", summary="invalid-p0-p1-counts")
    if verdict == "PASS" and (p0 != 0 or p1 != 0):
        return GateResult(ok=False, gate="ui", summary=f"pass-requires-zero-p0-p1:p0={p0},p1={p1}")

    head_oid = state_mod.get_head_oid(ctx.workspace)
    code_sha = state_mod.compute_code_tree_sha(ctx.workspace)
    if verdict == "PASS" and (head_oid == "UNBORN" or code_sha == "UNBORN"):
        return GateResult(ok=False, gate="ui", summary="unborn-head")

    payload = {
        "verdict": verdict,
        "codeTreeSha": code_sha,
        "headOid": head_oid,
        "p0Count": p0,
        "p1Count": p1,
        "targets": targets,
        "timestamp": state_mod.utc_now_iso(),
    }
    _write_stamp(ctx.branch_state_dir, "ui-pass", payload)
    return GateResult(
        ok=(verdict == "PASS"),
        gate="ui",
        summary=f"verdict={verdict} p0={p0} p1={p1}",
        data=payload,
    )


def compute_security_scope(workspace: Path, state_dir: Path) -> dict[str, Any]:
    """Compute full vs incremental security audit scope from security-pass.json."""
    base_ref = state_mod.resolve_base_branch(workspace)
    head_oid = state_mod.get_head_oid(workspace)
    current_sec_sha = state_mod.compute_security_tree_sha(workspace)
    sec_data = state_mod.read_json_file(state_dir / "security-pass.json")

    prior_verdict = str(sec_data.get("verdict") or "") if isinstance(sec_data, dict) else ""
    recorded_sec_sha = str(sec_data.get("securityTreeSha") or "") if isinstance(sec_data, dict) else ""
    raw_audited = str(sec_data.get("auditedHeadOid") or "").strip() if isinstance(sec_data, dict) else ""
    audited_head = raw_audited if state_mod.HEX_OID_RE.fullmatch(raw_audited) else ""
    raw_mb = str(sec_data.get("mergeBaseOid") or "").strip() if isinstance(sec_data, dict) else ""
    recorded_mb = raw_mb if state_mod.HEX_OID_RE.fullmatch(raw_mb) else ""

    current_mb = ""
    if head_oid == "UNBORN" or not base_ref:
        mode, reason = "full", "unborn_or_missing_base"
        diff_range = f"{base_ref}..HEAD" if base_ref else "HEAD"
    else:
        mb_res = state_mod.run_git(workspace, ["merge-base", base_ref, "HEAD"])
        cand_mb = mb_res.stdout.strip() if mb_res.returncode == 0 else ""
        if not state_mod.HEX_OID_RE.fullmatch(cand_mb):
            mode, reason, diff_range = "full", "merge_base_unavailable", f"{base_ref}..HEAD"
        else:
            current_mb = cand_mb
            if not audited_head or not recorded_mb:
                mode, reason, diff_range = "full", "initial_audit", f"{base_ref}..HEAD"
            elif recorded_mb != current_mb:
                mode, reason, diff_range = "full", "merge_base_changed", f"{base_ref}..HEAD"
            elif state_mod.run_git(workspace, ["merge-base", "--is-ancestor", audited_head, "HEAD"]).returncode != 0:
                mode, reason, diff_range = "full", "non_ancestor_head", f"{base_ref}..HEAD"
            else:
                baseline_sha = state_mod.compute_security_tree_sha(workspace, audited_head)
                if baseline_sha == "UNBORN" or recorded_sec_sha != baseline_sha:
                    mode, reason, diff_range = "full", "baseline_tree_mismatch", f"{base_ref}..HEAD"
                else:
                    mode, reason, diff_range = "incremental", "ancestor_same_merge_base", f"{audited_head}..HEAD"

    changed_files: list[str] = []
    files_range = f"{current_mb}..HEAD" if (mode == "full" and current_mb) else diff_range
    if head_oid != "UNBORN" and ".." in files_range:
        dres = state_mod.run_git(workspace, ["-c", "core.quotePath=true", "diff", "--name-only", files_range])
        if dres.returncode == 0:
            changed_files = [ln.strip() for ln in dres.stdout.splitlines() if ln.strip()]

    changed_sec = [f for f in changed_files if not state_mod.is_security_tree_excluded(f)]
    stamp_fresh = (
        prior_verdict == "PASS"
        and sec_data is not None
        and sec_data.get("criticalCount") == 0
        and sec_data.get("importantCount") == 0
        and recorded_sec_sha == current_sec_sha
        and current_sec_sha != "UNBORN"
    )
    return {
        "mode": mode,
        "reason": reason,
        "baseRef": base_ref,
        "headOid": head_oid,
        "auditedHeadOid": audited_head,
        "mergeBaseOid": current_mb,
        "diffRange": diff_range,
        "securityTreeSha": current_sec_sha,
        "stampFresh": stamp_fresh,
        "changedFiles": changed_files,
        "changedSecurityFiles": changed_sec,
    }


def cmd_security_scope(args: Any, ctx: HarnessContext) -> GateResult:
    scope = compute_security_scope(ctx.workspace, ctx.branch_state_dir)
    return GateResult(
        ok=True,
        gate="security-scope",
        summary=f"mode={scope['mode']} range={scope['diffRange']} files={len(scope['changedSecurityFiles'])} fresh={scope['stampFresh']}",
        data=scope,
    )


def cmd_security(args: Any, ctx: HarnessContext) -> GateResult:
    verdict = str(getattr(args, "verdict", "") or "").strip()
    critical = getattr(args, "critical", None)
    important = getattr(args, "important", None)
    audited_arg = str(getattr(args, "audited_head", "") or "").strip()

    if verdict not in ("PASS", "FAIL"):
        return GateResult(ok=False, gate="security", summary=f"invalid-verdict:{verdict}")
    if (
        not isinstance(critical, int)
        or isinstance(critical, bool)
        or not isinstance(important, int)
        or isinstance(important, bool)
        or critical < 0
        or important < 0
    ):
        return GateResult(ok=False, gate="security", summary="invalid-finding-counts")
    if verdict == "PASS" and (critical != 0 or important != 0):
        return GateResult(ok=False, gate="security", summary="pass-requires-zero-findings")

    live_head = state_mod.get_head_oid(ctx.workspace)
    if audited_arg:
        target_oid = state_mod.get_head_oid(ctx.workspace, audited_arg)
        if target_oid == "UNBORN":
            return GateResult(ok=False, gate="security", summary=f"unresolved-audited-head:{audited_arg}")
        anc = state_mod.run_git(ctx.workspace, ["merge-base", "--is-ancestor", target_oid, "HEAD"])
        if anc.returncode != 0:
            return GateResult(ok=False, gate="security", summary="audited-head-not-ancestor")
        if verdict == "PASS" and target_oid != live_head:
            return GateResult(ok=False, gate="security", summary="pass-requires-current-head")
    else:
        target_oid = "" if live_head == "UNBORN" else live_head

    sec_sha = state_mod.compute_security_tree_sha(ctx.workspace, target_oid or "HEAD")
    if verdict == "PASS" and (live_head == "UNBORN" or sec_sha == "UNBORN"):
        return GateResult(ok=False, gate="security", summary="unborn-head")

    base_ref = state_mod.resolve_base_branch(ctx.workspace)
    merge_base = ""
    if base_ref and target_oid:
        mb_res = state_mod.run_git(ctx.workspace, ["merge-base", base_ref, target_oid])
        if mb_res.returncode == 0 and state_mod.HEX_OID_RE.fullmatch(mb_res.stdout.strip()):
            merge_base = mb_res.stdout.strip()

    payload = {
        "verdict": verdict,
        "securityTreeSha": sec_sha,
        "auditedHeadOid": target_oid,
        "mergeBaseOid": merge_base,
        "baseRef": base_ref,
        "criticalCount": critical,
        "importantCount": important,
        "timestamp": state_mod.utc_now_iso(),
    }
    _write_stamp(ctx.branch_state_dir, "security-pass", payload)
    return GateResult(
        ok=(verdict == "PASS"),
        gate="security",
        summary=f"verdict={verdict} critical={critical} important={important}",
        data=payload,
    )


def _read_git_blob_text(workspace: Path, ref: str, rel_path: str) -> Optional[str]:
    if ref == "HEAD":
        disk = workspace / rel_path
        if disk.is_file():
            return disk.read_text(encoding="utf-8", errors="replace")
    res = state_mod.run_git(workspace, ["show", f"{ref}:{rel_path}"])
    return res.stdout if res.returncode == 0 else None


def _compute_branch_diff_stats(
    workspace: Path,
    base_ref: str,
    target_ref: str,
) -> tuple[list[str], list[str], dict[str, tuple[int, int]]]:
    mb_res = state_mod.run_git(workspace, ["merge-base", base_ref, target_ref])
    mb = mb_res.stdout.strip() if mb_res.returncode == 0 and mb_res.stdout.strip() else base_ref
    diff_range = f"{mb}..{target_ref}"

    names_res = state_mod.run_git(workspace, ["-c", "core.quotePath=false", "diff", "--name-only", "-M", diff_range])
    diff_files = [_norm_rel(ln) for ln in names_res.stdout.splitlines() if _norm_rel(ln)] if names_res.returncode == 0 else []

    added_res = state_mod.run_git(
        workspace, ["-c", "core.quotePath=false", "diff", "--name-only", "--diff-filter=A", diff_range]
    )
    added_files = [_norm_rel(ln) for ln in added_res.stdout.splitlines() if _norm_rel(ln)] if added_res.returncode == 0 else []

    numstat_res = state_mod.run_git(workspace, ["-c", "core.quotePath=false", "diff", "--numstat", "-M", diff_range])
    per_file_loc: dict[str, tuple[int, int]] = {}
    if numstat_res.returncode == 0:
        for line in numstat_res.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            raw_add, raw_del, raw_path = parts[0], parts[1], parts[2]
            if "=>" in raw_path:
                # Normalize rename notation e.g. a/{old => new}/b.py
                raw_path = re.sub(r"\{[^{}]*=>\s*([^{}]*)\}", r"\1", raw_path)
                if "=>" in raw_path:
                    raw_path = raw_path.split("=>")[-1].strip()
            add_n = int(raw_add) if raw_add.isdigit() else 0
            del_n = int(raw_del) if raw_del.isdigit() else 0
            per_file_loc[_norm_rel(raw_path)] = (add_n, del_n)
    return diff_files, added_files, per_file_loc


def verify_pr_stamps(ctx: HarnessContext, target_branch: Optional[str] = None) -> GateResult:
    """Verify PR/merge stamps, rounds integrity, parametric glossary/walkthrough, and numstat budgets."""
    branch = (target_branch or ctx.branch or "HEAD").strip()
    target_ref = branch if branch != "HEAD" else "HEAD"
    slug = state_mod.slugify_branch(branch) if target_branch else ctx.branch_slug
    state_dir = ctx.state_root / slug
    cli_str = f"python3 {ctx.cli_path}"

    head_oid = state_mod.get_head_oid(ctx.workspace, target_ref)
    code_sha = state_mod.compute_code_tree_sha(ctx.workspace, target_ref)
    if head_oid == "UNBORN" or code_sha == "UNBORN":
        return GateResult(
            ok=False,
            gate="verify-pr-stamps",
            status=VERIFY_STATUS_STAMP_MISSING,
            summary="unborn-head",
        )

    # Block subsequent merges if any unclosed pr-audit-pending.json exists
    if ctx.state_root.is_dir():
        for entry in sorted(ctx.state_root.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and (entry / "pr-audit-pending.json").is_file():
                return GateResult(
                    ok=False,
                    gate="verify-pr-stamps",
                    status=VERIFY_STATUS_STAMP_MISSING,
                    summary=f"pending-post-pr-audit:{entry.name}",
                    next_cmd=f"{cli_str} clear-pr-audit --verdict PASS --critical 0 --important 0",
                )

    # Verify review-rounds-*.json tamper digest if present
    if state_dir.is_dir():
        for rounds_file in sorted(state_dir.glob("review-rounds-*.json")):
            rdata = state_mod.read_json_file(rounds_file)
            if not isinstance(rdata, dict):
                return GateResult(
                    ok=False,
                    gate="verify-pr-stamps",
                    status=VERIFY_STATUS_STAMP_MISSING,
                    summary=f"corrupt-rounds-state:{rounds_file.name}",
                )
            expected_sha = state_mod.compute_rounds_state_sha256(rdata)
            if rdata.get("roundsStateSha256") != expected_sha:
                return GateResult(
                    ok=False,
                    gate="verify-pr-stamps",
                    status=VERIFY_STATUS_STAMP_MISSING,
                    summary=f"tampered-rounds-state:{rounds_file.name}",
                )

    track_data = state_mod.read_json_file(state_dir / "track.json")
    if not isinstance(track_data, dict) or track_data.get("class") not in TRACK_CLASSES:
        return GateResult(
            ok=False,
            gate="verify-pr-stamps",
            status=VERIFY_STATUS_STAMP_MISSING,
            summary="missing-track-stamp",
            next_cmd=f"{cli_str} track --class small_change",
        )
    track_class = str(track_data["class"])

    base_ref = state_mod.resolve_base_branch(ctx.workspace)
    diff_files: list[str] = []
    added_files: list[str] = []
    per_file_loc: dict[str, tuple[int, int]] = {}
    if base_ref:
        diff_files, added_files, per_file_loc = _compute_branch_diff_stats(ctx.workspace, base_ref, target_ref)

    if track_class != "quick_fix":
        pr_pass = state_mod.read_json_file(state_dir / "pr-review-pass.json")
        override_ok = bool(
            isinstance(pr_pass, dict)
            and pr_pass.get("circuitBreakerOverride") is True
            and str(pr_pass.get("overrideReason") or "").strip()
            and pr_pass.get("codeTreeSha") == code_sha
        )
        normal_pr_ok = bool(
            isinstance(pr_pass, dict)
            and pr_pass.get("verdict") == "PASS"
            and pr_pass.get("criticalCount") == 0
            and pr_pass.get("importantCount") == 0
            and pr_pass.get("codeTreeSha") == code_sha
        )
        if not (normal_pr_ok or override_ok):
            return GateResult(
                ok=False,
                gate="verify-pr-stamps",
                status=VERIFY_STATUS_STAMP_MISSING,
                summary="missing-or-stale-pr-review-stamp",
                next_cmd=f"{cli_str} pre-pr-run",
            )

        mut_pass = state_mod.read_json_file(state_dir / "mutation.json")
        threshold = int(ctx.config.get("mutationThreshold", 70))
        mut_ok = bool(
            isinstance(mut_pass, dict)
            and mut_pass.get("verdict") == "PASS"
            and mut_pass.get("codeTreeSha") == code_sha
            and float(mut_pass.get("score", 0)) >= float(mut_pass.get("threshold", threshold))
        )
        if not mut_ok:
            return GateResult(
                ok=False,
                gate="verify-pr-stamps",
                status=VERIFY_STATUS_STAMP_MISSING,
                summary="missing-or-stale-mutation-stamp",
                next_cmd=f"{cli_str} mutation --auto-stamp",
            )

        ui_touched = [f for f in diff_files if is_ui_file(f)]
        ui_file = state_dir / "ui-pass.json"
        if ui_touched or ui_file.is_file():
            ui_pass = state_mod.read_json_file(ui_file)
            ui_ok = bool(
                isinstance(ui_pass, dict)
                and ui_pass.get("verdict") == "PASS"
                and ui_pass.get("p0Count") == 0
                and ui_pass.get("p1Count") == 0
                and ui_pass.get("codeTreeSha") == code_sha
            )
            if not ui_ok:
                return GateResult(
                    ok=False,
                    gate="verify-pr-stamps",
                    status=VERIFY_STATUS_STAMP_MISSING,
                    summary="missing-or-stale-ui-stamp",
                    next_cmd=f"{cli_str} ui --verdict PASS --p0 0 --p1 0",
                )

    # Parametric glossary check (AGENTS.md and rules/AGENTS.md always exempt)
    if ctx.config.get("glossary") == "on":
        for doc_rel in diff_files:
            if not is_glossary_scoped_doc(doc_rel):
                continue
            doc_text = _read_git_blob_text(ctx.workspace, target_ref, doc_rel)
            if doc_text is not None and not has_glossary_section(doc_text):
                return GateResult(
                    ok=False,
                    gate="verify-pr-stamps",
                    status=VERIFY_STATUS_STAMP_MISSING,
                    summary=f"missing-glossary:{doc_rel}",
                )

    # Parametric walkthrough check
    if ctx.config.get("walkthrough") == "on":
        wt_dir = ctx.workspace / "docs" / "walkthroughs"
        wt_candidates = sorted(wt_dir.glob("*.md"), key=lambda p: p.stat().st_mtime_ns, reverse=True) if wt_dir.is_dir() else []
        if not wt_candidates:
            return GateResult(
                ok=False,
                gate="verify-pr-stamps",
                status=VERIFY_STATUS_STAMP_MISSING,
                summary="missing-walkthrough-file",
            )
        wt_ok, wt_err = validate_walkthrough(wt_candidates[0].read_text(encoding="utf-8", errors="replace"), diff_files)
        if not wt_ok:
            return GateResult(
                ok=False,
                gate="verify-pr-stamps",
                status=VERIFY_STATUS_STAMP_MISSING,
                summary=f"invalid-walkthrough:{wt_err}",
            )

    # Budget gate (full-path budgetExcludeGlobs matching)
    budget_diff = [f for f in diff_files if not config_mod.is_budget_excluded(f, ctx.config)]
    budget_added = [f for f in added_files if not config_mod.is_budget_excluded(f, ctx.config)]

    if track_class == "full_project":
        counted_added = budget_added
        counted_loc_files = budget_diff
    else:
        counted_added = [f for f in budget_added if not is_test_file(f)]
        counted_loc_files = [f for f in budget_diff if not is_test_file(f)]

    net_loc = sum(max(0, per_file_loc.get(f, (0, 0))[0] - per_file_loc.get(f, (0, 0))[1]) for f in counted_loc_files)
    max_new = int(track_data.get("maxNewFiles", _track_budget_defaults(track_class, ctx.config)[0]))
    max_loc = int(track_data.get("maxNetLoc", _track_budget_defaults(track_class, ctx.config)[1]))
    max_touched = track_data.get("maxTouchedFiles")

    breaches: list[str] = []
    if len(counted_added) > max_new:
        breaches.append(f"newFiles={len(counted_added)}>{max_new}")
    if net_loc > max_loc:
        breaches.append(f"netLoc={net_loc}>{max_loc}")
    if max_touched is not None and len(budget_diff) > int(max_touched):
        breaches.append(f"touchedFiles={len(budget_diff)}>{int(max_touched)}")

    stats_data = {
        "branch": branch,
        "track": track_class,
        "codeTreeSha": code_sha,
        "newFilesCount": len(counted_added),
        "maxNewFiles": max_new,
        "netLoc": net_loc,
        "maxNetLoc": max_loc,
        "touchedFilesCount": len(budget_diff),
    }
    if breaches:
        return GateResult(
            ok=False,
            gate="verify-pr-stamps",
            status=VERIFY_STATUS_BUDGET_EXCEEDED,
            summary=f"budget-exceeded:{','.join(breaches)}",
            data=stats_data,
        )
    return GateResult(
        ok=True,
        gate="verify-pr-stamps",
        status=VERIFY_STATUS_OK,
        summary=f"branch={branch} track={track_class} newFiles={len(counted_added)}/{max_new} netLoc={net_loc}/{max_loc}",
        data=stats_data,
    )


def cmd_verify_pr_stamps(args: Any, ctx: HarnessContext) -> GateResult:
    target_branch = getattr(args, "branch", None)
    return verify_pr_stamps(ctx, target_branch=target_branch)


def cmd_clear_pr_audit(args: Any, ctx: HarnessContext) -> GateResult:
    verdict = str(getattr(args, "verdict", "PASS") or "PASS").strip()
    if verdict not in ("PASS", "CHANGES_REQUESTED"):
        return GateResult(ok=False, gate="clear-pr-audit", summary=f"invalid-verdict:{verdict}")
    critical = int(getattr(args, "critical", 0) or 0)
    important = int(getattr(args, "important", 0) or 0)
    if critical < 0 or important < 0:
        return GateResult(ok=False, gate="clear-pr-audit", summary="negative-finding-counts")
    if verdict == "PASS" and (critical != 0 or important != 0):
        return GateResult(ok=False, gate="clear-pr-audit", summary="pass-requires-zero-findings")

    raw_dims = str(getattr(args, "dimensions", "") or "").strip()
    dims: list[str] = []
    if raw_dims:
        for item in raw_dims.split(","):
            d = item.strip().lower()
            if not d:
                continue
            if d not in PR_AUDIT_DIMENSIONS:
                return GateResult(ok=False, gate="clear-pr-audit", summary=f"invalid-dimension:{d}")
            if d not in dims:
                dims.append(d)

    # Locate pending audit target dir (explicit --branch, active branch, or sole pending branch)
    explicit_branch = str(getattr(args, "branch", "") or "").strip()
    target_dir = ctx.state_root / state_mod.slugify_branch(explicit_branch) if explicit_branch else ctx.branch_state_dir
    if not (target_dir / "pr-audit-pending.json").is_file() and ctx.state_root.is_dir():
        for entry in sorted(ctx.state_root.iterdir()):
            if entry.is_dir() and not entry.is_symlink() and (entry / "pr-audit-pending.json").is_file():
                target_dir = entry
                break

    pending = state_mod.read_json_file(target_dir / "pr-audit-pending.json") or {}
    branch_name = str(pending.get("branch") or explicit_branch or ctx.branch)

    # Count any post-PR fix commits since recorded headOid
    fix_commits = 0
    rec_head = str(pending.get("headOid") or "").strip()
    if state_mod.HEX_OID_RE.fullmatch(rec_head):
        cnt_res = state_mod.run_git(ctx.workspace, ["rev-list", "--count", f"{rec_head}..HEAD"])
        if cnt_res.returncode == 0 and cnt_res.stdout.strip().isdigit():
            fix_commits = int(cnt_res.stdout.strip())

    metric_payload = {
        "branch": branch_name,
        "verdict": verdict,
        "postPrCritical": critical,
        "postPrImportant": important,
        "escapedDimensions": dims,
        "postPrFixCommits": fix_commits,
    }
    state_mod.append_metric(ctx.main_project_root, "escapeCount", metric_payload)

    if verdict != "PASS":
        return GateResult(
            ok=False,
            gate="clear-pr-audit",
            summary=f"changes-requested:critical={critical},important={important},dims={','.join(dims) or 'none'}",
            data=metric_payload,
        )

    pending_path = target_dir / "pr-audit-pending.json"
    if pending_path.is_file():
        with state_mod.locked_state_file(target_dir, "pr-audit-pending"):
            if pending_path.is_file():
                pending_path.unlink()

    lc_path = target_dir / "pr-lifecycle.json"
    lc = state_mod.read_json_file(lc_path)
    if isinstance(lc, dict) and lc.get("mode") == "local" and lc.get("status") != "closed":
        close_res = close_lifecycle(ctx, branch=branch_name, mode="local")
        if close_res.ok or close_res.summary == "module-not-loaded":
            lc["status"] = "closed"
            lc["closedAt"] = state_mod.utc_now_iso()
            with state_mod.locked_state_file(target_dir, "pr-lifecycle"):
                state_mod.atomic_write_json(target_dir, "pr-lifecycle.json", lc)

    return GateResult(
        ok=True,
        gate="clear-pr-audit",
        summary=f"cleared branch={branch_name} escapedDims={','.join(dims) or 'none'}",
        data=metric_payload,
    )
