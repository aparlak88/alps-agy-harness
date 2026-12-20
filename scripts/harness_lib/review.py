"""Pre-indexed review context pack, locked maxReviewRounds/providers state machine, and cross-agent provider chain."""
from __future__ import annotations

import fnmatch, hashlib, json, os, re, subprocess, sys, time  # noqa: E401
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from harness_lib import (
    EXIT_AGENT_STEP_REQUIRED, EXIT_CIRCUIT_BREAKER, EXIT_FAIL, EXIT_PROVIDER_UNAVAILABLE,
    GateResult, HarnessContext, REVIEW_KINDS, REVIEW_PROVIDERS, VERDICT_SCHEMA,
    config as config_mod, normalize_rel_path, stamps as stamps_mod, state as state_mod, validate_stamp_payload,
)

OPENROUTER_MAX_PROMPT_BYTES = 400_000
DEFAULT_REVIEW_TIMEOUT_SEC = 180
AGR_RULE_ID_RE = re.compile(r"^AGR-\d{3,}$")
VERDICT_JSON_RE = re.compile(r"VERDICT_JSON\s*:\s*(\{.*\})\s*$")
SYMBOL_DEF_RE = re.compile(r"^\+[\s]*(?:async\s+)?(?:public\s+|private\s+|internal\s+|export\s+)?(?:def|class|function|interface|struct|enum|func|fn)\s+([A-Za-z_][A-Za-z0-9_]{2,})\b")

LOCKFILE_BASENAMES: frozenset[str] = frozenset({"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "packages.lock.json", "Podfile.lock"})
GENERATED_FILE_GLOBS: tuple[str, ...] = (
    "*.min.js", "*.min.css", "*.bundle.js", "*.map", "*.snap", "*.pb.go", "*.g.cs", "*.designer.cs", "*.generated.*",
    "dist/*", "*/dist/*", "vendor/*", "*/vendor/*", "third_party/*", "__snapshots__/*", "*/__snapshots__/*",
)
SECRET_FILE_GLOBS: tuple[str, ...] = (".env", ".env.*", "*.pem", "*.key", "id_rsa*", "id_ed25519*", ".npmrc", "*credentials*", "*.p12", "*.pfx", "secrets.env")
REVIEW_SCRUB_ENV_KEYS: frozenset[str] = frozenset({
    "CLAUDECODE", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
    "GITHUB_TOKEN", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "STRIPE_SECRET_KEY", "STRIPE_API_KEY",
})
SECRET_REDACT_RE = re.compile(
    r"(?:-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|ts_live_[A-Za-z0-9_-]{8,}|(?:sk|rk)(?:[-_](?:live|test|proj|or|ant))?(?:[-_][A-Za-z0-9_-]{4,})+"
    r"|gh[pors]_[A-Za-z0-9]{12,}|github_pat_[A-Za-z0-9_]{12,}|AIza[0-9A-Za-z_-]{16,}|AKIA[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}"
    r"|Bearer\s+[A-Za-z0-9._+/=-]{8,})",
    re.IGNORECASE,
)
def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mask API keys, tokens, PEM private keys, and caller-provided secret literals."""
    out = text or ""
    for val in extra_secrets:
        clean = (val or "").strip()
        if len(clean) >= 6:
            out = out.replace(clean, "[REDACTED]")
    return SECRET_REDACT_RE.sub("[REDACTED]", out)
def canonical_verdict_sha256(verdict: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 over a validated VERDICT_SCHEMA object."""
    return hashlib.sha256(json.dumps(verdict, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
def validate_verdict_dict(raw: Any, strict_schema: bool = False) -> tuple[Optional[dict[str, Any]], str]:
    """Validate and normalize a verdict object strictly against VERDICT_SCHEMA."""
    if not isinstance(raw, dict):
        return None, "verdict payload is not a JSON object"
    allowed_top = {"verdict", "criticalCount", "importantCount", "summary", "findings"}
    if strict_schema and set(raw.keys()) != allowed_top:
        return None, f"verdict keys mismatch VERDICT_SCHEMA: {sorted(raw.keys())}"
    if not strict_schema and any(k not in (allowed_top | {"criticalGaps", "importantGaps"}) for k in raw):
        return None, "unexpected extra keys in verdict payload"

    verdict = raw.get("verdict")
    if verdict not in ("PASS", "FAIL"):
        return None, f"invalid verdict='{verdict}'"
    crit = raw.get("criticalCount", None if strict_schema else raw.get("criticalGaps"))
    imp = raw.get("importantCount", None if strict_schema else raw.get("importantGaps"))
    if type(crit) is not int or crit < 0 or type(imp) is not int or imp < 0:
        return None, "criticalCount and importantCount must be non-negative integers"
    summary = raw.get("summary")
    if not isinstance(summary, str):
        if strict_schema:
            return None, "summary must be a string"
        summary = str(summary or "")

    raw_findings = [] if (raw.get("findings") is None and not strict_schema) else raw.get("findings")
    if not isinstance(raw_findings, list):
        return None, "findings must be a list"

    allowed_f = {"id", "severity", "file", "line", "ruleId", "dimension", "message"}
    req_f = {"id", "severity", "file", "line", "message"}
    norm_findings: list[dict[str, Any]] = []
    for item in raw_findings:
        if not isinstance(item, dict) or not req_f.issubset(item.keys()) or any(k not in allowed_f for k in item):
            return None, "invalid finding item keys"
        sev, ln = item.get("severity"), item.get("line")
        if sev not in ("Critical", "Important", "Minor") or type(ln) is not int or ln < 0:
            return None, "invalid finding severity or line"
        if not all(isinstance(item.get(k), str) for k in ("id", "file", "message")):
            return None, "finding id/file/message must be strings"
        f_clean: dict[str, Any] = {"id": item["id"], "severity": sev, "file": item["file"], "line": ln, "message": item["message"]}
        for opt_k in ("ruleId", "dimension"):
            if opt_k in item:
                if not isinstance(item[opt_k], str):
                    return None, f"finding {opt_k} must be a string"
                f_clean[opt_k] = item[opt_k]
        norm_findings.append(f_clean)

    if verdict == "PASS" and (crit != 0 or imp != 0 or any(f["severity"] in ("Critical", "Important") for f in norm_findings)):
        return None, "PASS verdict forbidden when critical/important counts or findings are non-zero"
    return {"verdict": verdict, "criticalCount": crit, "importantCount": imp, "summary": summary, "findings": norm_findings}, ""
def extract_verdict_from_text(text: str) -> tuple[Optional[dict[str, Any]], str]:
    """Extract VERDICT_JSON from the final non-empty line or pure JSON output."""
    stripped = (text or "").strip()
    if not stripped:
        return None, "empty reviewer output"
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            v, _ = validate_verdict_dict(json.loads(stripped), strict_schema=False)
            if v is not None:
                return v, ""
        except ValueError:
            pass
    for cand in reversed([ln.strip() for ln in stripped.splitlines() if ln.strip()][-5:]):
        m = VERDICT_JSON_RE.search(cand)
        if m:
            try:
                return validate_verdict_dict(json.loads(m.group(1)), strict_schema=False)
            except ValueError as exc:
                return None, f"malformed VERDICT_JSON: {exc}"
    return None, "missing VERDICT_JSON line"
def _is_secret_file(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path).lower()
    base = os.path.basename(norm)
    return any(fnmatch.fnmatchcase(base, pat) or fnmatch.fnmatchcase(norm, pat) for pat in SECRET_FILE_GLOBS)
def _is_generated_file(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    base = os.path.basename(norm)
    return any(fnmatch.fnmatchcase(norm, pat) or fnmatch.fnmatchcase(base, pat) for pat in GENERATED_FILE_GLOBS)
def _is_non_prod_file(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    return stamps_mod.is_test_file(norm) or norm.startswith(("docs/", "fixtures/", "examples/", ".github/")) or norm.endswith(".md")
def _parse_lockfile_packages(filename: str, content: Optional[str]) -> dict[str, str]:
    if not content:
        return {}
    base, pkgs = os.path.basename(filename), {}
    if base == "package-lock.json":
        try:
            data = json.loads(content)
            for k, v in (data.get("packages") or {}).items():
                if k and isinstance(v, dict) and v.get("version"):
                    name = k.split("node_modules/")[-1].strip("/")
                    if name:
                        pkgs[name] = str(v["version"])
            for k, v in ((data.get("dependencies") or {}).items() if not pkgs else ()):
                if isinstance(v, dict) and v.get("version"):
                    pkgs[k] = str(v["version"])
        except Exception:
            pass
    elif base == "packages.lock.json":
        try:
            for tfm_map in (json.loads(content).get("dependencies") or {}).values():
                if isinstance(tfm_map, dict):
                    for k, v in tfm_map.items():
                        if isinstance(v, dict) and v.get("resolved"):
                            pkgs[k] = str(v["resolved"])
        except Exception:
            pass
    elif base == "Cargo.lock":
        cur = ""
        for ln in content.splitlines():
            s = ln.strip()
            if s == "[[package]]":
                cur = ""
            elif s.startswith('name = "') and s.endswith('"'):
                cur = s[8:-1]
            elif cur and s.startswith('version = "') and s.endswith('"'):
                pkgs[cur], cur = s[11:-1], ""
    elif base == "Podfile.lock":
        for ln in content.splitlines():
            m = re.match(r"^\s*-\s+([A-Za-z0-9_./-]+)\s+\(([^)]+)\)", ln)
            if m:
                pkgs[m.group(1)] = m.group(2)
    else:
        for m in re.finditer(r"^\s*/?['\"]?(@?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@([0-9][A-Za-z0-9_.-]*)", content, re.MULTILINE):
            pkgs[m.group(1)] = m.group(2)
        for m in re.finditer(r"^['\"]?(@?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@[^:\n]+:\s*\n\s+version:?\s+['\"]?([^'\"\s]+)", content, re.MULTILINE):
            pkgs[m.group(1)] = m.group(2)
    return pkgs
def summarize_lockfile_diff(rel_path: str, old_text: Optional[str], new_text: Optional[str]) -> list[str]:
    """Render deterministic pkg@old->new supply-chain summary instead of raw lockfile diff."""
    old_p, new_p = _parse_lockfile_packages(rel_path, old_text), _parse_lockfile_packages(rel_path, new_text)
    deltas = [
        f"+{n}@{new_p[n]}" if n not in old_p else (f"-{n}@{old_p[n]}" if n not in new_p else f"{n}@{old_p[n]}→{new_p[n]}")
        for n in sorted(set(old_p) | set(new_p)) if old_p.get(n) != new_p.get(n)
    ]
    if not deltas:
        return [f"- `{rel_path}`: (metadata-only or unchanged package versions)"]
    extra = f" (+{len(deltas) - 80} more)" if len(deltas) > 80 else ""
    return [f"- `{rel_path}` ({len(deltas)} package delta(s)): {', '.join(deltas[:80])}{extra}"]
def _git_blob_info(workspace: Path, ref: str, rel_path: str) -> tuple[Optional[str], int, str]:
    sha_res = state_mod.run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}:{rel_path}"])
    blob_sha = sha_res.stdout.strip()[:12] if sha_res.returncode == 0 else "none"
    show_res = state_mod.run_git(workspace, ["show", f"{ref}:{rel_path}"])
    return (None, 0, blob_sha) if show_res.returncode != 0 else (show_res.stdout, len(show_res.stdout.splitlines()), blob_sha)
def _parse_glossary_forbidden_aliases(glossary_text: str) -> list[tuple[str, list[str]]]:
    entries: list[tuple[str, list[str]]] = []
    for raw_ln in (glossary_text or "").splitlines():
        ln = raw_ln.strip()
        if not ln.startswith("|") or re.fullmatch(r"[\s|:-]+", ln):
            continue
        cols = [c.strip() for c in ln.strip("|").split("|")]
        if len(cols) < 5:
            continue
        canon = cols[0].strip("` ").strip()
        if not canon or "Canonical" in canon or "İngilizce" in canon or canon.lower() == "term":
            continue
        aliases = [a.strip("` ").strip() for a in re.split(r"[,;/]", cols[-1]) if a.strip("` ").strip()]
        aliases = [a for a in aliases if a and a.lower() not in ("-", "none", "yok", "n/a") and "Alias" not in a]
        if aliases:
            entries.append((canon, aliases))
    return entries
def _scan_added_lines_and_preserve_deletions(diff_text: str) -> tuple[str, list[tuple[str, int, str]], list[str]]:
    """Preserve 100% of production deletion hunks while collecting added lines and changed symbols."""
    out_lines: list[str] = []
    added_lines: list[tuple[str, int, str]] = []
    symbols: list[str] = []
    cur_file, cur_new_line, hunk_has_del = "", 0, False
    hunk_buf: list[str] = []

    def _flush() -> None:
        nonlocal hunk_buf, hunk_has_del
        if not hunk_buf:
            return
        if (cur_file and not _is_non_prod_file(cur_file) and hunk_has_del) or len(hunk_buf) <= 350:
            out_lines.extend(hunk_buf)
        else:
            out_lines.extend([*hunk_buf[:200], f"... (+{len(hunk_buf) - 280} addition-only lines elided; Read {cur_file} if needed)", *hunk_buf[-80:]])
        hunk_buf, hunk_has_del = [], False

    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            _flush()
            parts = line.split(" b/", 1)
            cur_file = normalize_rel_path(parts[1].strip()) if len(parts) == 2 else ""
            out_lines.append(line)
        elif line.startswith("@@ "):
            _flush()
            m = re.search(r"\+(\d+)", line)
            cur_new_line = int(m.group(1)) if m else 1
            hunk_buf.append(line)
        elif hunk_buf:
            hunk_buf.append(line)
            if line.startswith("-") and not line.startswith("---"):
                hunk_has_del = True
            elif line.startswith("+") and not line.startswith("+++"):
                if cur_file:
                    added_lines.append((cur_file, cur_new_line, line[1:]))
                sm = SYMBOL_DEF_RE.match(line)
                if sm and sm.group(1) not in symbols:
                    symbols.append(sm.group(1))
                cur_new_line += 1
            elif not line.startswith("\\"):
                cur_new_line += 1
        else:
            out_lines.append(line)
    _flush()
    return "\n".join(out_lines), added_lines, symbols
def _scan_forbidden_alias_hits(added_lines: Sequence[tuple[str, int, str]], alias_rules: Sequence[tuple[str, list[str]]]) -> list[str]:
    if not alias_rules or not added_lines:
        return []
    compiled = [(c, a, re.compile(rf"(?<![A-Za-z0-9]){re.escape(a)}(?![a-z0-9])")) for c, als in alias_rules for a in als]
    hits: list[str] = []
    for rel_f, ln_no, code in added_lines:
        if rel_f.startswith("docs/canon/"):
            continue
        for canon, alias, pat in compiled:
            if pat.search(code):
                hits.append(f"- `{rel_f}:{ln_no}`: forbidden alias `{alias}` -> use canonical `{canon}` (`{code.strip()[:100]}`)")
                if len(hits) >= 40:
                    return hits
    return hits
def _scan_runtime_semantics_signals(added_lines: Sequence[tuple[str, int, str]]) -> list[str]:
    signals: list[str] = []
    err_re = re.compile(r"\b(?:status(?:_code|Code)?\s*[=:]\s*(?:4\d\d|5\d\d)|JSONResponse\([^)]*(?:4\d\d|5\d\d)|res\.status\(\s*(?:4\d\d|5\d\d))")
    ok_re = re.compile(r"\b(?:status_code\s*==\s*200|IsSuccessStatusCode|\.ok\b)")
    pool_re = re.compile(r"\b(?:SqlConnection|NpgsqlConnection|HttpClient\s*\(|sqlite3\.connect|psycopg2\.connect)\b")
    for rel_f, ln_no, code in added_lines:
        if _is_non_prod_file(rel_f):
            continue
        s = code.strip()
        if err_re.search(s) and "ProblemDetails" not in s and "problem+json" not in s:
            signals.append(f"- [RFC-7807] `{rel_f}:{ln_no}`: HTTP 4xx/5xx surface — verify RFC 7807 ProblemDetails envelope (`{s[:90]}`)")
        if ok_re.search(s):
            signals.append(f"- [HTTP-2xx] `{rel_f}:{ln_no}`: HTTP 2xx check — verify in-body logical error envelope inspection (`{s[:90]}`)")
        if pool_re.search(s) and not any(k in s for k in ("with ", "using ", "defer ")):
            signals.append(f"- [RESOURCE-RELEASE] `{rel_f}:{ln_no}`: pooled handle — verify `using`/`with`/`finally`/`defer` release (`{s[:90]}`)")
        if len(signals) >= 25:
            break
    return signals
def _slice_canon_docs(workspace: Path, touched_files: Sequence[str], symbols: Sequence[str]) -> list[str]:
    canon_dir = workspace / "docs" / "canon"
    if not canon_dir.is_dir():
        return []
    tokens = {tok.lower() for f in touched_files for tok in re.split(r"[/._-]+", normalize_rel_path(f)) if len(tok) >= 3} | {s.lower() for s in symbols if len(s) >= 3}
    slices: list[str] = []
    for name in ("glossary.md", "flows.md", "lessons.md"):
        cpath = canon_dir / name
        if cpath.is_file():
            matched = [ln.strip() for ln in cpath.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip() and not ln.strip().startswith("#") and (not tokens or any(t in ln.lower() for t in tokens))][:15]
            if matched:
                slices.extend([f"### `docs/canon/{name}` (matched {len(matched)} row(s))", *matched])
    return slices
def build_review_context_pack(
    ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str,
    open_findings: Sequence[Mapping[str, Any]] = (), prev_head_oid: str = "",
    targets: Sequence[str] = (), plan_rel: str = "", allowed_files: Sequence[str] = (),
) -> Path:
    """Materialize deterministic pre-indexed .harness/state/<slug>/review-context-pack.md."""
    ws = ctx.workspace
    secrets = config_mod.load_secrets_env(ctx.main_project_root)
    clean_targets = [normalize_rel_path(t) for t in targets if normalize_rel_path(t)]
    sections = [
        f"# Review Context Pack (`kind={kind}`, `round={round_num}/{max_rounds}`, `mode={mode.upper()}`)",
        f"- Branch: `{ctx.branch}` | Head: `{state_mod.get_head_oid(ws)}` | CodeTreeSha: `{state_mod.compute_code_tree_sha(ws)}`",
    ]
    if plan_rel:
        sections.append(f"- Plan: `{normalize_rel_path(plan_rel)}`")
    if allowed_files:
        sections.append(f"- AllowedFiles: `{', '.join(normalize_rel_path(a) for a in allowed_files if normalize_rel_path(a))}`")

    if mode == "regression":
        sections.append("\n## Open Findings From Previous Round (REGRESSION CLOSURE TARGETS)")
        if open_findings:
            for f in open_findings:
                rid = f" ruleId={f['ruleId']}" if f.get("ruleId") else ""
                dim = f" dim={f['dimension']}" if f.get("dimension") else ""
                sections.append(f"- [{f.get('id', 'F')}] [{f.get('severity', 'Important')}]{rid}{dim} `{f.get('file', '?')}:{f.get('line', 0)}` — {f.get('message', '')}")
        else:
            sections.append("- (no structured findings recorded; verify fix diff introduces zero regressions)")

        if kind in ("pre-pr", "tdd"):
            base_ref, cur_head = state_mod.resolve_base_branch(ws), state_mod.get_head_oid(ws)
            has_prev = bool(prev_head_oid and state_mod.HEX_OID_RE.fullmatch(prev_head_oid) and state_mod.get_head_oid(ws, prev_head_oid) != "UNBORN")
            rng = f"{prev_head_oid}..HEAD" if (has_prev and prev_head_oid != cur_head) else (f"{base_ref}...HEAD" if base_ref else "HEAD")
            d_res = state_mod.run_git(ws, ["-c", "core.quotePath=true", "diff", "-U20", "-W", rng, "--", *clean_targets])
            preserved, _, _ = _scan_added_lines_and_preserve_deletions(d_res.stdout if d_res.returncode == 0 else "")
            sections.extend(["\n## Fix Diff (±20 Context Lines, Production Deletions 100% Preserved)", "```diff\n" + (preserved.strip() or "(empty fix diff)") + "\n```"])
        else:
            sections.append("\n## Updated Spec/Plan Excerpts")
            for rel_d in (clean_targets or ([normalize_rel_path(plan_rel)] if plan_rel else ["PLAN.md", "SPEC.md"])):
                dp = (ws / rel_d) if (ws / rel_d).is_file() else (ctx.main_project_root / rel_d)
                if dp.is_file() and (state_mod.is_path_within(ws, dp) or state_mod.is_path_within(ctx.main_project_root, dp)) and not _is_secret_file(rel_d):
                    sections.append(f"### `{rel_d}`\n" + dp.read_text(encoding="utf-8", errors="replace")[:30_000])
        return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))

    g_path = (ws / "docs" / "canon" / "glossary.md") if (ws / "docs" / "canon" / "glossary.md").is_file() else (ctx.main_project_root / "docs" / "canon" / "glossary.md")
    alias_rules = _parse_glossary_forbidden_aliases(g_path.read_text(encoding="utf-8", errors="replace")) if g_path.is_file() else []

    if kind == "spec-plan":
        doc_targets = clean_targets or ([normalize_rel_path(plan_rel)] if plan_rel else [])
        if not doc_targets:
            for rcand in (ws, ctx.main_project_root):
                for sub in ("specs", "plans"):
                    sdir = rcand / "docs" / "superpowers" / sub
                    if sdir.is_dir():
                        doc_targets.extend(sorted(str(p.relative_to(rcand)) for p in sdir.glob("*.md")))
            doc_targets = doc_targets or [d for d in ("SPEC.md", "PLAN.md") if (ws / d).is_file() or (ctx.main_project_root / d).is_file()]
        doc_lines: list[tuple[str, int, str]] = []
        sections.append("\n## Target Spec & Plan Documents")
        for rel_d in dict.fromkeys(doc_targets):
            dp = (ws / rel_d) if (ws / rel_d).is_file() else (ctx.main_project_root / rel_d)
            if dp.is_file() and not _is_secret_file(rel_d) and (state_mod.is_path_within(ws, dp) or state_mod.is_path_within(ctx.main_project_root, dp)):
                txt = dp.read_text(encoding="utf-8", errors="replace")
                doc_lines.extend((rel_d, i, ln) for i, ln in enumerate(txt.splitlines(), start=1))
                sections.append(f"### `{rel_d}`\n{txt[:60_000]}")
        alias_hits = _scan_forbidden_alias_hits(doc_lines, alias_rules)
        if alias_hits:
            sections.extend(["\n## Deterministic Glossary Forbidden-Alias Hits", *alias_hits])
        canon_slices = _slice_canon_docs(ws, doc_targets, ())
        if canon_slices:
            sections.extend(["\n## Matched Canon Slices", *canon_slices])
        return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))

    base_ref = state_mod.resolve_base_branch(ws)
    mb_oid = ""
    if base_ref and state_mod.get_head_oid(ws) != "UNBORN":
        mb_res = state_mod.run_git(ws, ["merge-base", base_ref, "HEAD"])
        if mb_res.returncode == 0 and state_mod.HEX_OID_RE.fullmatch(mb_res.stdout.strip()):
            mb_oid = mb_res.stdout.strip()
    diff_range = f"{mb_oid}..HEAD" if mb_oid else "HEAD"
    entries: list[tuple[str, str]] = []
    if mb_oid:
        ns_res = state_mod.run_git(ws, ["-c", "core.quotePath=true", "diff", "--name-status", diff_range, "--", *clean_targets])
        if ns_res.returncode == 0:
            for raw_ln in ns_res.stdout.splitlines():
                parts = raw_ln.split("\t")
                if len(parts) >= 2 and normalize_rel_path(parts[-1].strip()):
                    entries.append((parts[0].strip(), normalize_rel_path(parts[-1].strip())))

    lock_lines, gen_index, diff_files, touched_all = [], [], [], []
    for st, rel_p in entries:
        touched_all.append(rel_p)
        if _is_secret_file(rel_p):
            gen_index.append(f"- `{rel_p}` (status={st}, skipped=secret-like-filename)")
        elif os.path.basename(rel_p) in LOCKFILE_BASENAMES:
            old_t = _git_blob_info(ws, mb_oid, rel_p)[0] if mb_oid and not st.startswith("A") else None
            new_t = _git_blob_info(ws, "HEAD", rel_p)[0] if not st.startswith("D") else None
            lock_lines.extend(summarize_lockfile_diff(rel_p, old_t, new_t))
        elif _is_generated_file(rel_p) or (st.startswith("D") and _is_non_prod_file(rel_p)):
            _, n_ln, b_sha = _git_blob_info(ws, mb_oid if (st.startswith("D") and mb_oid) else "HEAD", rel_p)
            gen_index.append(f"- `{rel_p}` (status={st}, lines={n_ln}, blobSha={b_sha})")
        else:
            diff_files.append(rel_p)

    if lock_lines:
        sections.extend(["\n## Lockfile Dependency Delta", *lock_lines])
    if gen_index:
        sections.extend(["\n## Generated, Minified & Deleted Non-Production File Index", *gen_index])

    raw_diff = ""
    if mb_oid and diff_files:
        u_res = state_mod.run_git(ws, ["-c", "core.quotePath=true", "diff", "-U5", "-W", diff_range, "--", *diff_files])
        raw_diff = u_res.stdout if u_res.returncode == 0 else ""

    preserved_diff, added_lines, symbols = _scan_added_lines_and_preserve_deletions(raw_diff)
    alias_hits = _scan_forbidden_alias_hits(added_lines, alias_rules)
    if alias_hits:
        sections.extend(["\n## Deterministic Glossary Forbidden-Alias Hits", *alias_hits])
    rt_signals = _scan_runtime_semantics_signals(added_lines)
    if rt_signals:
        sections.extend(["\n## Runtime Error & Resource Semantics Signals", *rt_signals])
    sections.extend(["\n## Function-Context Unified Diff (`git diff -U5 -W`, Production Deletions 100% Preserved)", "```diff\n" + (preserved_diff.strip() or "(no code diff hunks)") + "\n```"])

    small_bodies: list[str] = []
    for rel_p in diff_files[:15]:
        fp = ws / rel_p
        if fp.is_file() and not fp.is_symlink() and state_mod.is_path_within(ws, fp) and not _is_secret_file(rel_p):
            try:
                raw_b = fp.read_bytes()
            except OSError:
                continue
            if b"\x00" not in raw_b[:4096] and len(raw_b) <= 6000:
                f_lines = raw_b.decode("utf-8", errors="replace").splitlines()
                if 0 < len(f_lines) <= 120:
                    numbered = "\n".join(f"{i}: {l}" for i, l in enumerate(f_lines, start=1))
                    small_bodies.append(f"### `{rel_p}` ({len(f_lines)} lines)\n```\n{numbered}\n```")
    if small_bodies:
        sections.extend(["\n## Small Changed File Bodies", *small_bodies])

    grep_snippets: list[str] = []
    for sym in symbols[:10]:
        g_res = state_mod.run_git(ws, ["grep", "-n", "-I", "-w", sym])
        if g_res.returncode == 0:
            hits = [ln.strip() for ln in g_res.stdout.splitlines() if ln.strip()][:4]
            if hits:
                grep_snippets.append(f"- `{sym}`:\n" + "\n".join(f"  - `{h[:160]}`" for h in hits))
    if grep_snippets:
        sections.extend(["\n## Changed Symbol Call-Site Snippets (`git grep`)", *grep_snippets])

    canon_slices = _slice_canon_docs(ws, touched_all, symbols)
    if canon_slices:
        sections.extend(["\n## Matched Canon Slices", *canon_slices])
    return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))
def _resolve_provider_model(provider: str, kind: str, config: Mapping[str, Any]) -> str:
    rev = config["review"]
    if provider == "agy_opus":
        return str(rev["agyOpusModel"])
    if provider == "claude_cli":
        return str(rev["claudeCliModel"])
    return str((rev.get("openrouterModels") or {}).get(kind) or "").strip() or str(rev["openrouterModel"])
def _determine_max_rounds_source(args: Any) -> str:
    return "cli" if getattr(args, "max_rounds", None) is not None else ("env" if os.environ.get("HARNESS_MAX_REVIEW_ROUNDS", "").strip() else "config")
def _load_rounds_state(state_dir: Path, kind: str, config: Mapping[str, Any], source: str = "config") -> dict[str, Any]:
    existing = state_mod.read_json_file(state_dir / f"review-rounds-{kind}.json")
    if isinstance(existing, dict) and existing.get("kind") == kind:
        return existing
    payload: dict[str, Any] = {
        "kind": kind, "currentRound": 0, "maxRoundsLocked": int(config["review"]["maxReviewRounds"]),
        "maxRoundsSource": source, "providersLocked": [], "openFindings": [], "circuitBreakerTripped": False,
        "failedProviders": [], "lastRoundHeadOid": "", "lastRoundCodeTreeSha": "", "archivedCycles": 0, "updatedAt": state_mod.utc_now_iso(),
    }
    payload["roundsStateSha256"] = state_mod.compute_rounds_state_sha256(payload)
    return payload
def _save_rounds_state(state_dir: Path, kind: str, state_data: dict[str, Any]) -> None:
    payload = {**state_data, "kind": kind, "updatedAt": state_mod.utc_now_iso()}
    payload["roundsStateSha256"] = state_mod.compute_rounds_state_sha256(payload)
    ok, err = validate_stamp_payload(f"review-rounds-{kind}", payload)
    if not ok:
        raise ValueError(err)
    with state_mod.locked_state_file(state_dir, f"review-rounds-{kind}"):
        state_mod.atomic_write_json(state_dir, f"review-rounds-{kind}.json", payload)
def _clear_step_files(state_dir: Path, include_script: bool = True) -> None:
    for fname in ("agent-step.json", "workflow-verdict.json", "workflow-executed.json", *(("agy-opus-workflow.py",) if include_script else ())):
        fpath = state_dir / fname
        try:
            if fpath.is_file() or fpath.is_symlink():
                fpath.unlink()
        except OSError:
            pass
def _build_reviewer_prompt(kind: str, mode: str, round_num: int, max_rounds: int, pack_path: Path, inline_pack: bool) -> str:
    verdict_line = (
        'End your response with a single final line in exact JSON format:\n'
        'VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalCount":<int>,"importantCount":<int>,'
        '"summary":"<one sentence>","findings":[{"id":"F1","severity":"Critical"|"Important"|"Minor",'
        '"file":"<path>","line":<int>,"ruleId":"<optional AGR-NNN>","dimension":"<optional d1..d7>","message":"<evidence & fix>"}]}\n'
        '(Use "PASS" ONLY when criticalCount == 0 and importantCount == 0 and zero Critical/Important findings exist.)'
    )
    if mode == "regression":
        scope = (
            f"REGRESSION-ONLY AUDIT (Round {round_num} of {max_rounds}, kind={kind}): "
            "Verify closure of every open Critical/Important finding in the pack and check the ±20 fix diff for newly introduced defects. Do NOT invent new style/scope requests."
        )
    elif kind == "spec-plan":
        scope = "FULL SPEC & PLAN AUDIT (Round 1): Verify Intent, 3-level hierarchy (no sub-phases), 1-to-1 createFiles justifications, vertical-slice Clean Architecture, minimum-footprint ADR, and glossary alias hits."
    elif kind == "tdd":
        scope = "FULL TDD BEHAVIORAL RIGOR AUDIT (Round 1): Reject mock-echo tests; require observable output/state/boundary/error assertions, mutation resistance, and deterministic concurrency barriers."
    else:
        scope = (
            f"UNIFIED PRE-PR FULL AUDIT (Round 1 of {max_rounds}): Audit (a) Intent, modifyFiles/createFiles & budget, "
            "(b) Domain Canon, Clean Architecture vertical-slice co-location, English boundary docstrings & glossary alias hits, "
            "(c) 7-Surface Security, (d) Runtime error/resource semantics (RFC 7807 ProblemDetails, HTTP 2xx in-body error checks, deterministic `using`/`with`/`finally`/`defer` release), "
            "and (e) TDD behavioral coverage (inspecting 100%-preserved production deletion hunks)."
        )
    rule_note = 'Include `ruleId: "AGR-NNN"` when a project AGENTS.md rule matches.'
    if inline_pack:
        return f"{scope}\n{rule_note}\n\n{pack_path.read_text(encoding='utf-8', errors='replace')}\n\n{verdict_line}\n"
    return f"{scope}\n{rule_note}\nPre-indexed review context pack (complete): {pack_path}\nRead the pack first; use Read/Grep/Glob ONLY for external callers outside the pack.\n\n{verdict_line}\n"
def _generate_agy_opus_workflow(ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str, pack_path: Path, agy_model: str) -> tuple[Path, dict[str, Any]]:
    nonce = hashlib.sha256(f"{os.getpid()}:{time.time_ns()}:{time.perf_counter_ns()}:{id(ctx)}:{kind}:{round_num}".encode("utf-8")).hexdigest()[:32]
    state_dir = ctx.branch_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    script_path = state_dir / "agy-opus-workflow.py"
    if script_path.exists():
        try:
            os.chmod(script_path, 0o644)
        except OSError:
            pass
    prompt_hdr = _build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=False)
    code_lines = [
        "import hashlib, json, os", "from pathlib import Path",
        f"STATE_DIR, PACK_PATH, NONCE = Path({str(state_dir)!r}), Path({str(pack_path)!r}), {nonce!r}",
        f"VERDICT_SCHEMA, PROMPT_HEADER = {VERDICT_SCHEMA!r}, {prompt_hdr!r}",
        "pack_body = PACK_PATH.read_text(encoding='utf-8', errors='replace') if PACK_PATH.is_file() else ''",
        "step_idx = int(globals().get('STEP_INDEX', 0))",
        "verdict = await agent(PROMPT_HEADER + '\\n\\n' + pack_body, schema=VERDICT_SCHEMA, role='Opus Cross-Agent Reviewer [TIER: critical_architecture_or_audit]', type_name='opus-reviewer', workspace='inherit', model='pro')",
        "result_sha = hashlib.sha256(json.dumps(verdict, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()",
        "payload = {'nonce': NONCE, 'stepIndex': step_idx, 'verdict': verdict, 'resultSha256': result_sha}",
        "STATE_DIR.mkdir(parents=True, exist_ok=True)",
        "tmp_p = STATE_DIR / f'.workflow-verdict.json.tmp.{os.getpid()}'",
        "tmp_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\\n', encoding='utf-8')",
        "os.replace(tmp_p, STATE_DIR / 'workflow-verdict.json')",
        "print(f'OK workflow-verdict nonce={NONCE} stepIndex={step_idx} resultSha256={result_sha}')",
    ]
    state_mod.atomic_write_text(script_path, "\n".join(code_lines) + "\n", mode=0o444)
    step_payload: dict[str, Any] = {
        "kind": kind, "nonce": nonce, "scriptPath": str(script_path), "scriptSha256": state_mod.sha256_bytes(script_path.read_bytes()),
        "round": round_num, "mode": mode, "model": agy_model, "createdAt": state_mod.utc_now_iso(),
    }
    ok, err = validate_stamp_payload("agent-step", step_payload)
    if not ok:
        raise ValueError(err)
    with state_mod.locked_state_file(state_dir, "agent-step"):
        state_mod.atomic_write_json(state_dir, "agent-step.json", step_payload)
    return script_path, step_payload
def _invoke_claude_cli(ctx: HarnessContext, kind: str, mode: str, round_num: int, max_rounds: int, model: str, pack_path: Path, claude_bin: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    rev_cfg = ctx.config["review"]
    is_reg = mode == "regression" or kind == "spec-plan"
    effort = str(rev_cfg["claudeCliEffortRegression"] if is_reg else rev_cfg["claudeCliEffort"])
    max_turns = int(rev_cfg["claudeCliMaxTurnsRegression"] if is_reg else rev_cfg["claudeCliMaxTurnsFull"])
    try:
        help_p = subprocess.run([claude_bin, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        if "--max-turns" not in f"{help_p.stdout}\n{help_p.stderr}":
            return None, {"provider": "claude_cli", "model": model, "status": "unavailable", "reason": "missing_flag:--max-turns"}
    except OSError as exc:
        return None, {"provider": "claude_cli", "model": model, "status": "unavailable", "reason": str(exc)}

    prompt = _build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=False)
    cmd = [
        claude_bin, "-p", "--model", model, "--effort", effort, "--max-turns", str(max_turns),
        "--output-format", "json", "--safe-mode", "--no-session-persistence",
        "--tools", "Read,Grep,Glob", "--permission-mode", "plan", "--permission-prompts", "none", prompt,
    ]
    clean_env = {k: v for k, v in os.environ.items() if k not in REVIEW_SCRUB_ENV_KEYS}
    timeout_sec = max(5, int(os.environ.get("HARNESS_REVIEW_TIMEOUT_SEC", str(DEFAULT_REVIEW_TIMEOUT_SEC))))
    t0 = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=str(ctx.workspace), env=clean_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout_sec)
    except (OSError, subprocess.TimeoutExpired) as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "claude_cli", "model": model, "status": "unavailable", "reason": redact_secrets(str(exc))}

    ms, raw_out = round((time.monotonic() - t0) * 1000, 1), (proc.stdout or "").strip()
    usage_meta, inner_text, hit_max_turns = {}, raw_out, False
    if raw_out.startswith("{"):
        try:
            env_json = json.loads(raw_out)
            if isinstance(env_json, dict) and ("subtype" in env_json or "result" in env_json or "num_turns" in env_json):
                sub, nt = str(env_json.get("subtype") or ""), env_json.get("num_turns")
                hit_max_turns = "max_turns" in sub.lower() or (isinstance(nt, int) and nt > max_turns)
                u = env_json.get("usage") if isinstance(env_json.get("usage"), dict) else {}
                usage_meta = {
                    "prompt": int(u.get("input_tokens") or u.get("prompt_tokens") or 0),
                    "completion": int(u.get("output_tokens") or u.get("completion_tokens") or 0),
                    "cached": int(u.get("cache_read_input_tokens") or 0),
                    "cost": float(env_json.get("total_cost_usd") or 0.0), "readTurns": int(nt or 0),
                }
                res_f = env_json.get("result")
                inner_text = json.dumps(res_f, ensure_ascii=False) if isinstance(res_f, dict) else (res_f if isinstance(res_f, str) else inner_text)
                if env_json.get("is_error") is True and not inner_text:
                    hit_max_turns = True
        except ValueError:
            pass

    verdict, v_err = extract_verdict_from_text(inner_text)
    if verdict is None:
        st = "insufficient_evidence" if (hit_max_turns or proc.returncode == 0) else "unavailable"
        rsn = f"max_turns ({max_turns}) exceeded without VERDICT_JSON" if hit_max_turns else (v_err if proc.returncode == 0 else redact_secrets(f"rc={proc.returncode} {(proc.stderr or raw_out)[:200]}"))
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": st, "durationMs": ms, "reviewTokens": usage_meta})
        return None, {"provider": "claude_cli", "model": model, "status": st, "reason": rsn}

    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": "ok", "durationMs": ms, "reviewTokens": usage_meta})
    return verdict, {"provider": "claude_cli", "model": model, "status": "ok", "usage": usage_meta}
def _invoke_openrouter(ctx: HarnessContext, kind: str, mode: str, round_num: int, max_rounds: int, model: str, pack_path: Path) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    import http.client, urllib.error, urllib.request  # noqa: E401

    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
            return None

    secrets = config_mod.load_secrets_env(ctx.main_project_root)
    api_key = (secrets.get("OPENROUTER_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not api_key:
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": "OPENROUTER_API_KEY missing"}

    safe_prompt = redact_secrets(_build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=True), [*secrets.values(), api_key])
    p_bytes = len(safe_prompt.encode("utf-8"))
    if p_bytes > OPENROUTER_MAX_PROMPT_BYTES:
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "insufficient_evidence", "durationMs": 0.0})
        return None, {"provider": "openrouter", "model": model, "status": "insufficient_evidence", "reason": f"prompt ({p_bytes}B) exceeds {OPENROUTER_MAX_PROMPT_BYTES}B cap"}

    base_url = (os.environ.get("HARNESS_OPENROUTER_BASE_URL", "").strip() or "https://openrouter.ai/api/v1").rstrip("/")
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": safe_prompt}]}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(f"{base_url}/chat/completions", data=body, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
    timeout_sec = max(5, int(os.environ.get("HARNESS_REVIEW_TIMEOUT_SEC", str(DEFAULT_REVIEW_TIMEOUT_SEC))))
    t0 = time.monotonic()
    try:
        with urllib.request.build_opener(_NoRedirectHandler).open(req, timeout=timeout_sec) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": redact_secrets(str(exc), [api_key])[:240]}

    ms = round((time.monotonic() - t0) * 1000, 1)
    try:
        payload = json.loads(raw_resp)
    except ValueError:
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "insufficient_evidence", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "insufficient_evidence", "reason": "non-JSON OpenRouter response"}
    if isinstance(payload.get("error"), dict):
        msg = redact_secrets(str(payload["error"].get("message") or "OpenRouter error"), [api_key])[:240]
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": msg}

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        content = ""
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    u = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    usage_meta = {"prompt": int(u.get("prompt_tokens") or 0), "completion": int(u.get("completion_tokens") or 0), "cached": 0, "cost": float(u.get("cost") or 0.0), "readTurns": 0}
    verdict, v_err = extract_verdict_from_text(str(content or ""))
    st = "ok" if verdict is not None else "insufficient_evidence"
    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": st, "durationMs": ms, "reviewTokens": usage_meta})
    return (verdict, {"provider": "openrouter", "model": model, "status": "ok", "usage": usage_meta}) if verdict is not None else (None, {"provider": "openrouter", "model": model, "status": st, "reason": v_err})
def _write_pr_review_stamp(ctx: HarnessContext, verdict: str, crit: int, imp: int, provider: str, model: str, override: bool = False, reason: str = "") -> dict[str, Any]:
    head_oid, code_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    payload: dict[str, Any] = {
        "verdict": verdict, "codeTreeSha": code_sha, "headOid": "" if head_oid == "UNBORN" else head_oid,
        "provider": provider, "model": model, "criticalCount": crit, "importantCount": imp,
        "circuitBreakerOverride": bool(override), "overrideReason": reason.strip(), "timestamp": state_mod.utc_now_iso(),
    }
    ok, err = validate_stamp_payload("pr-review-pass", payload)
    if not ok:
        raise ValueError(err)
    with state_mod.locked_state_file(ctx.branch_state_dir, "pr-review-pass"):
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", payload)
    return payload
def _finalize_round_verdict(
    ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str,
    provider: str, model: str, verdict_obj: dict[str, Any], rounds_state: dict[str, Any],
    auto_stamp: bool, targets: Sequence[str],
) -> GateResult:
    verdict, crit, imp = str(verdict_obj["verdict"]), int(verdict_obj["criticalCount"]), int(verdict_obj["importantCount"])
    findings = list(verdict_obj.get("findings") or [])
    for f in findings:
        rid = str(f.get("ruleId") or "").strip()
        if AGR_RULE_ID_RE.fullmatch(rid):
            state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rid, "source": "review"})
    if kind == "pre-pr":
        state_mod.append_metric(ctx.main_project_root, "pre_pr_catch", {"branch": ctx.branch, "round": round_num, "criticalCount": crit, "importantCount": imp})

    state_mod.atomic_write_json(ctx.branch_state_dir, f"{kind}-review-round-{round_num}.json", {
        "kind": kind, "round": round_num, "mode": mode, "provider": provider, "model": model, "verdict": verdict_obj, "timestamp": state_mod.utc_now_iso(),
    })

    head_oid, code_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    if verdict == "PASS":
        stamped = False
        if auto_stamp and kind == "pre-pr" and "UNBORN" not in (head_oid, code_sha) and not targets:
            _write_pr_review_stamp(ctx, "PASS", 0, 0, provider, model)
            stamped = True
        _save_rounds_state(ctx.branch_state_dir, kind, {
            "kind": kind, "currentRound": 0, "maxRoundsLocked": int(ctx.config["review"]["maxReviewRounds"]),
            "maxRoundsSource": str(rounds_state.get("maxRoundsSource") or "config"), "providersLocked": [], "openFindings": [],
            "circuitBreakerTripped": False, "failedProviders": [], "lastRoundHeadOid": head_oid, "lastRoundCodeTreeSha": code_sha,
            "archivedCycles": int(rounds_state.get("archivedCycles") or 0) + 1,
        })
        return GateResult(
            ok=True, gate="review", summary=f"kind={kind} round={round_num}/{max_rounds} verdict=PASS provider={provider} stamped={stamped}",
            data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "verdict": verdict_obj, "stamped": stamped},
        )

    blocking = [f for f in findings if f.get("severity") in ("Critical", "Important")] or findings
    tripped = round_num >= max_rounds
    _save_rounds_state(ctx.branch_state_dir, kind, {
        **rounds_state, "currentRound": round_num, "maxRoundsLocked": max_rounds, "openFindings": blocking,
        "circuitBreakerTripped": tripped, "failedProviders": [], "lastRoundHeadOid": head_oid, "lastRoundCodeTreeSha": code_sha,
    })
    detail_lines = [f"[{f.get('severity')}] {f.get('file')}:{f.get('line')} ({f.get('id')}) — {f.get('message')}" for f in blocking[:60]]
    if tripped:
        return GateResult(
            ok=False, gate="review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER",
            summary=f"kind={kind} round={round_num}/{max_rounds} verdict=FAIL critical={crit} important={imp} circuit-breaker-tripped",
            details=detail_lines, data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "verdict": verdict_obj, "circuitBreakerTripped": True},
        )
    return GateResult(
        ok=False, gate="review", exit_code=EXIT_FAIL,
        summary=f"kind={kind} round={round_num}/{max_rounds} verdict=FAIL critical={crit} important={imp}",
        next_cmd=f"python3 {ctx.cli_path} review --kind {kind}" + (" --auto-stamp" if auto_stamp else ""),
        details=detail_lines, data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "verdict": verdict_obj, "circuitBreakerTripped": False},
    )
def _check_mid_cycle_lock(args: Any, ctx: HarnessContext, kind: str, rounds_state: Mapping[str, Any], has_pending_step: bool) -> Optional[GateResult]:
    locked_provs = rounds_state.get("providersLocked") or []
    if not (locked_provs and (int(rounds_state.get("currentRound") or 0) >= 1 or has_pending_step)):
        return None
    cli_reset = f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds"
    req_prov = getattr(args, "provider", None)
    locked_names = [p.get("provider") for p in locked_provs if isinstance(p, dict)]
    if req_prov and [req_prov] != locked_names:
        return GateResult(ok=False, gate="review", summary="providers-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    req_model = getattr(args, "model", None)
    if req_model:
        t_prov = req_prov or locked_names[0]
        locked_m = next((p.get("model") for p in locked_provs if isinstance(p, dict) and p.get("provider") == t_prov), None)
        if locked_m and req_model.strip() != locked_m:
            return GateResult(ok=False, gate="review", summary="model-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    req_max = getattr(args, "max_rounds", None)
    if req_max is not None and int(req_max) != int(rounds_state.get("maxRoundsLocked") or 0):
        return GateResult(ok=False, gate="review", summary="max-rounds-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    env_p = os.environ.get("HARNESS_REVIEW_PROVIDERS", "").strip()
    if env_p and [x.strip() for x in env_p.split(",") if x.strip()] != locked_names:
        return GateResult(ok=False, gate="review", summary="env-providers-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    return None
def cmd_review(args: Any, ctx: HarnessContext) -> GateResult:
    """Execute parametric cross-agent review state machine with pre-indexed context pack and hook-witnessed agy_opus."""
    kind = str(getattr(args, "kind", "") or "").strip()
    if kind not in REVIEW_KINDS:
        return GateResult(ok=False, gate="review", summary=f"invalid-kind:{kind}")

    state_dir = ctx.branch_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    source = _determine_max_rounds_source(args)
    reset_rounds, auto_stamp = bool(getattr(args, "reset_rounds", False)), bool(getattr(args, "auto_stamp", False))
    targets = [normalize_rel_path(t) for t in (getattr(args, "target", None) or []) if normalize_rel_path(t)]
    allowed_files = [normalize_rel_path(a) for a in (getattr(args, "allow_file", None) or []) if normalize_rel_path(a)]
    plan_rel = normalize_rel_path(str(getattr(args, "plan", "") or ""))

    if reset_rounds:
        _clear_step_files(state_dir)
        _save_rounds_state(state_dir, kind, {
            "kind": kind, "currentRound": 0, "maxRoundsLocked": int(ctx.config["review"]["maxReviewRounds"]),
            "maxRoundsSource": source, "providersLocked": [], "openFindings": [], "circuitBreakerTripped": False,
            "failedProviders": [], "lastRoundHeadOid": "", "lastRoundCodeTreeSha": "", "archivedCycles": 0,
        })

    rounds_state = _load_rounds_state(state_dir, kind, ctx.config, source=source)
    agent_step, wf_exec = state_mod.read_json_file(state_dir / "agent-step.json"), state_mod.read_json_file(state_dir / "workflow-executed.json")
    has_pending = (isinstance(agent_step, dict) and agent_step.get("kind") == kind) or (isinstance(wf_exec, dict) and wf_exec.get("kind") == kind)
    if ((isinstance(agent_step, dict) and agent_step.get("kind") != kind) or (isinstance(wf_exec, dict) and wf_exec.get("kind") != kind)) and not reset_rounds:
        p_kind = (agent_step or wf_exec or {}).get("kind", "unknown")
        return GateResult(ok=False, gate="review", summary=f"pending-agent-step-for-{p_kind}", next_cmd=f"python3 {ctx.cli_path} review --kind {p_kind} --resume")

    if getattr(args, "agent_step_failed", None) is not None:
        if isinstance(wf_exec, dict) and wf_exec.get("kind") == kind and wf_exec.get("verdict") != "insufficient_evidence" and not wf_exec.get("error"):
            return GateResult(ok=False, gate="review", summary="verdict-shopping-blocked:workflow-already-executed", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
        if not isinstance(agent_step, dict) or agent_step.get("kind") != kind:
            return GateResult(ok=False, gate="review", summary="no-pending-agent-step")
        _clear_step_files(state_dir)
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {
            "kind": kind, "provider": "agy_opus", "model": str(agent_step.get("model") or ctx.config["review"]["agyOpusModel"]),
            "status": "insufficient_evidence", "durationMs": 0.0,
        })
        failed_list = list(rounds_state.get("failedProviders") or [])
        if "agy_opus" not in failed_list:
            failed_list.append("agy_opus")
        rounds_state["failedProviders"], rounds_state["pendingFallbackResume"] = failed_list, True
        _save_rounds_state(state_dir, kind, rounds_state)
        return GateResult(ok=True, gate="review", summary=f"kind={kind} agent-step-failed recorded=insufficient_evidence round={rounds_state.get('currentRound', 0)}", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")

    lock_err = _check_mid_cycle_lock(args, ctx, kind, rounds_state, has_pending)
    if lock_err is not None:
        return lock_err

    is_resume, rec_file = bool(getattr(args, "resume", False)), getattr(args, "record_file", None)
    rec_stdin, is_prepare = bool(getattr(args, "record_stdin", False)), bool(getattr(args, "prepare", False))
    if has_pending and not (is_resume or rec_file or rec_stdin):
        return GateResult(ok=False, gate="review", summary="pending-agent-step-use-resume", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")

    if rounds_state.get("circuitBreakerTripped") is True:
        cur_r, max_r = int(rounds_state.get("currentRound") or 0), int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])
        return GateResult(ok=False, gate="review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary=f"kind={kind} round={cur_r}/{max_r} circuit-breaker-tripped", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds")

    cur_round, locked_provs = int(rounds_state.get("currentRound") or 0), list(rounds_state.get("providersLocked") or [])
    if not locked_provs:
        max_rounds = int(ctx.config["review"]["maxReviewRounds"])
        locked_provs = [{"provider": p, "model": _resolve_provider_model(p, kind, ctx.config)} for p in ctx.config["review"]["providers"]]
        rounds_state["maxRoundsLocked"], rounds_state["maxRoundsSource"] = max_rounds, source
    else:
        max_rounds = int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])
    next_round = cur_round + 1
    mode = "full" if next_round == 1 else "regression"

    if rec_file or rec_stdin:
        if rec_file:
            rp = Path(rec_file).resolve() if os.path.isabs(rec_file) else (ctx.workspace / rec_file).resolve()
            if not (state_mod.is_path_within(ctx.workspace, rp) or state_mod.is_path_within(ctx.main_project_root, rp)) or not rp.is_file():
                return GateResult(ok=False, gate="review", summary=f"invalid-or-outside-project-record-file:{rec_file}")
            raw_rec = rp.read_text(encoding="utf-8", errors="replace")
        else:
            raw_rec = sys.stdin.read()
        v_obj, v_err = extract_verdict_from_text(raw_rec)
        if v_obj is None:
            return GateResult(ok=False, gate="review", summary=f"invalid-recorded-verdict:{v_err}")
        _clear_step_files(state_dir)
        rounds_state["providersLocked"] = locked_provs
        return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, str(locked_provs[0]["provider"]), str(locked_provs[0]["model"]), v_obj, rounds_state, auto_stamp, targets)

    pack_path = build_review_context_pack(
        ctx, kind=kind, round_num=next_round, max_rounds=max_rounds, mode=mode,
        open_findings=rounds_state.get("openFindings") or [], prev_head_oid=str(rounds_state.get("lastRoundHeadOid") or ""),
        targets=targets, plan_rel=plan_rel, allowed_files=allowed_files,
    )
    if is_prepare:
        return GateResult(ok=True, gate="review", summary=f"prepared kind={kind} round={next_round}/{max_rounds} mode={mode} pack={pack_path.name}", data={"kind": kind, "round": next_round, "maxRounds": max_rounds, "mode": mode, "packPath": str(pack_path)})

    failed_providers = set(rounds_state.get("failedProviders") or [])
    if is_resume:
        if isinstance(wf_exec, dict) and wf_exec.get("kind") == kind:
            ok_stamp, s_err = validate_stamp_payload("workflow-executed", wf_exec)
            if not ok_stamp:
                return GateResult(ok=False, gate="review", summary=f"invalid-workflow-executed:{s_err}")
            if isinstance(agent_step, dict) and (wf_exec.get("nonce") != agent_step.get("nonce") or wf_exec.get("scriptSha256") != agent_step.get("scriptSha256")):
                return GateResult(ok=False, gate="review", summary="tampered-workflow-executed:nonce-or-script-mismatch")
            agy_model = str((agent_step or {}).get("model") or _resolve_provider_model("agy_opus", kind, ctx.config))
            if wf_exec.get("verdict") == "insufficient_evidence" or wf_exec.get("status") == "insufficient_evidence" or wf_exec.get("error"):
                _clear_step_files(state_dir)
                failed_providers.add("agy_opus")
                state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "agy_opus", "model": agy_model, "status": "insufficient_evidence", "durationMs": 0.0})
            else:
                v_obj, v_err = validate_verdict_dict(wf_exec.get("verdict"), strict_schema=True)
                if v_obj is None or canonical_verdict_sha256(v_obj) != wf_exec.get("resultSha256"):
                    return GateResult(ok=False, gate="review", summary=f"invalid-or-tampered-workflow-executed:{v_err or 'resultSha256-mismatch'}")
                _clear_step_files(state_dir)
                state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "agy_opus", "model": agy_model, "status": "ok", "durationMs": 0.0})
                rounds_state["providersLocked"] = locked_provs
                rounds_state.pop("pendingFallbackResume", None)
                return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "agy_opus", agy_model, v_obj, rounds_state, auto_stamp, targets)
        elif rounds_state.get("pendingFallbackResume"):
            rounds_state.pop("pendingFallbackResume", None)
            failed_providers.add("agy_opus")
        else:
            return GateResult(ok=False, gate="review", summary="missing-witnessed-workflow-executed")

    readiness = config_mod.provider_readiness(ctx.main_project_root, ctx.config)
    attempts: list[dict[str, Any]] = []
    for entry in locked_provs:
        prov, model = str(entry["provider"]), str(entry["model"])
        if prov in failed_providers:
            attempts.append({"provider": prov, "model": model, "status": "insufficient_evidence", "reason": "prior_step_failed"})
            continue
        p_ready = readiness.get(prov, {})
        if prov == "agy_opus":
            if not p_ready.get("ready"):
                attempts.append({"provider": "agy_opus", "model": model, "status": "unavailable", "reason": str(p_ready.get("reason") or "not_ready")})
                continue
            rounds_state["providersLocked"] = locked_provs
            _save_rounds_state(state_dir, kind, rounds_state)
            script_path, step_meta = _generate_agy_opus_workflow(ctx, kind, next_round, max_rounds, mode, pack_path, model)
            return GateResult(
                ok=False, gate="review", exit_code=EXIT_AGENT_STEP_REQUIRED, status="AGENT_STEP_REQUIRED",
                summary=f"kind={kind} round={next_round}/{max_rounds} provider=agy_opus script={script_path}",
                next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume", data={"agentStep": step_meta, "packPath": str(pack_path)},
            )
        if prov == "claude_cli":
            if not p_ready.get("ready") or not p_ready.get("binary"):
                attempts.append({"provider": "claude_cli", "model": model, "status": "unavailable", "reason": str(p_ready.get("reason") or "not_ready")})
                continue
            v_obj, att = _invoke_claude_cli(ctx, kind, mode, next_round, max_rounds, model, pack_path, str(p_ready["binary"]))
            attempts.append(att)
            if v_obj is not None:
                rounds_state["providersLocked"] = locked_provs
                return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "claude_cli", model, v_obj, rounds_state, auto_stamp, targets)
        elif prov == "openrouter":
            if not p_ready.get("ready"):
                attempts.append({"provider": "openrouter", "model": model, "status": "unavailable", "reason": str(p_ready.get("reason") or "not_ready")})
                continue
            v_obj, att = _invoke_openrouter(ctx, kind, mode, next_round, max_rounds, model, pack_path)
            attempts.append(att)
            if v_obj is not None:
                rounds_state["providersLocked"] = locked_provs
                return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "openrouter", model, v_obj, rounds_state, auto_stamp, targets)

    if cur_round == 0:
        rounds_state["providersLocked"] = []
    rounds_state["failedProviders"] = []
    _save_rounds_state(state_dir, kind, rounds_state)
    reasons = "; ".join(f"{a['provider']}:{a.get('reason', a['status'])}" for a in attempts) or "no_providers"
    return GateResult(
        ok=False, gate="review", exit_code=EXIT_PROVIDER_UNAVAILABLE, status="PROVIDER_UNAVAILABLE",
        summary=f"kind={kind} round={cur_round}/{max_rounds} providers-unavailable ({reasons})",
        data={"kind": kind, "currentRound": cur_round, "maxRounds": max_rounds, "attempts": attempts},
    )
def cmd_pr_review(args: Any, ctx: HarnessContext) -> GateResult:
    """Record or override Pre-PR review stamp using locked review-rounds-pre-pr.json (no --round flag)."""
    verdict = str(getattr(args, "verdict", "") or "").strip()
    crit, imp = getattr(args, "critical", None), getattr(args, "important", None)
    provider = str(getattr(args, "provider", "") or "").strip()
    model = str(getattr(args, "model", "") or "").strip()
    override, reason = bool(getattr(args, "circuit_breaker_override", False)), str(getattr(args, "reason", "") or "").strip()

    if verdict not in ("PASS", "FAIL"):
        return GateResult(ok=False, gate="pr-review", summary=f"invalid-verdict:{verdict}")
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in (crit, imp)):
        return GateResult(ok=False, gate="pr-review", summary="invalid-finding-counts")
    if provider not in REVIEW_PROVIDERS or not model or model.startswith("-"):
        return GateResult(ok=False, gate="pr-review", summary="invalid-provider-or-model")
    if verdict == "PASS" and not override and (crit != 0 or imp != 0):
        return GateResult(ok=False, gate="pr-review", summary="pass-requires-zero-findings")
    if override and not reason:
        return GateResult(ok=False, gate="pr-review", summary="circuit-breaker-override-requires-reason")

    head_oid, code_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    if verdict == "PASS" and ("UNBORN" in (head_oid, code_sha)):
        return GateResult(ok=False, gate="pr-review", summary="unborn-head")

    state_dir, source = ctx.branch_state_dir, _determine_max_rounds_source(args)
    state_dir.mkdir(parents=True, exist_ok=True)
    rounds_state = _load_rounds_state(state_dir, "pre-pr", ctx.config, source=source)

    if rounds_state.get("circuitBreakerTripped") is True:
        if verdict == "PASS" and not (override and reason):
            return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary="circuit-breaker-tripped:override-and-reason-required")
        if verdict == "FAIL":
            return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary="circuit-breaker-already-tripped")

    locked_provs, cur_round = list(rounds_state.get("providersLocked") or []), int(rounds_state.get("currentRound") or 0)
    if locked_provs and cur_round >= 1 and not override:
        if not any(p.get("provider") == provider and p.get("model") == model for p in locked_provs if isinstance(p, dict)):
            return GateResult(ok=False, gate="pr-review", summary="providers-locked-mid-cycle")
        req_max = getattr(args, "max_rounds", None)
        if req_max is not None and int(req_max) != int(rounds_state.get("maxRoundsLocked") or 0):
            return GateResult(ok=False, gate="pr-review", summary="max-rounds-locked-mid-cycle")

    if not locked_provs:
        req_max = getattr(args, "max_rounds", None)
        max_rounds = int(req_max) if req_max is not None else int(ctx.config["review"]["maxReviewRounds"])
        if max_rounds < 1 or max_rounds > 5:
            return GateResult(ok=False, gate="pr-review", summary=f"invalid-max-rounds:{max_rounds}")
        locked_provs = [{"provider": provider, "model": model}]
    else:
        max_rounds = int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])

    stamp = _write_pr_review_stamp(ctx, verdict, int(crit), int(imp), provider, model, override=override, reason=reason)
    round_num = cur_round if (override and rounds_state.get("circuitBreakerTripped")) else (cur_round + 1)
    if verdict == "PASS":
        state_mod.append_metric(ctx.main_project_root, "pre_pr_catch", {"branch": ctx.branch, "round": max(1, round_num), "criticalCount": int(crit), "importantCount": int(imp)})
        _save_rounds_state(state_dir, "pre-pr", {
            "kind": "pre-pr", "currentRound": 0, "maxRoundsLocked": int(ctx.config["review"]["maxReviewRounds"]),
            "maxRoundsSource": source, "providersLocked": [], "openFindings": [], "circuitBreakerTripped": False,
            "failedProviders": [], "lastRoundHeadOid": head_oid, "lastRoundCodeTreeSha": code_sha,
            "archivedCycles": int(rounds_state.get("archivedCycles") or 0) + 1,
        })
        return GateResult(ok=True, gate="pr-review", summary=f"verdict=PASS provider={provider} override={override}", data=stamp)

    tripped = round_num >= max_rounds
    _save_rounds_state(state_dir, "pre-pr", {
        **rounds_state, "currentRound": round_num, "maxRoundsLocked": max_rounds, "maxRoundsSource": source,
        "providersLocked": locked_provs, "circuitBreakerTripped": tripped, "lastRoundHeadOid": head_oid, "lastRoundCodeTreeSha": code_sha,
    })
    return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER if tripped else EXIT_FAIL, status="CIRCUIT_BREAKER" if tripped else "FAIL", summary=f"verdict=FAIL round={round_num}/{max_rounds} critical={crit} important={imp}", data=stamp)
