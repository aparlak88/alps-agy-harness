"""Pre-indexed review context pack, locked maxReviewRounds/providers/scope state machine, and cross-agent provider chain."""
from __future__ import annotations
import codecs, contextlib, fnmatch, hashlib, json, os, re, subprocess, sys, time  # noqa: E401
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from harness_lib import (
    EXIT_AGENT_STEP_REQUIRED, EXIT_CIRCUIT_BREAKER, EXIT_FAIL, EXIT_PROVIDER_UNAVAILABLE,
    GateResult, HarnessContext, REVIEW_KINDS, REVIEW_PROVIDERS, VERDICT_SCHEMA,
    config as config_mod, normalize_rel_path, stamps as stamps_mod, state as state_mod, validate_stamp_payload)
OPENROUTER_MAX_PROMPT_BYTES, DEFAULT_REVIEW_TIMEOUT_SEC = 400_000, 180
AGR_RULE_ID_RE = re.compile(r"^AGR-\d{3,}$")
VERDICT_JSON_RE = re.compile(r"VERDICT_JSON\s*:\s*(\{.*\})\s*$")
SYMBOL_DEF_RE = re.compile(r"^\+[\s]*(?:async\s+)?(?:public\s+|private\s+|internal\s+|export\s+)?(?:def|class|function|interface|struct|enum|func|fn)\s+([A-Za-z_][A-Za-z0-9_]{2,})\b")
LOCKFILE_BASENAMES: frozenset[str] = frozenset({"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.lock", "packages.lock.json", "Podfile.lock"})
GENERATED_FILE_GLOBS: tuple[str, ...] = (
    "*.min.js", "*.min.css", "*.bundle.js", "*.map", "*.snap", "*.pb.go", "*.g.cs", "*.designer.cs", "*.generated.*",
    "dist/*", "*/dist/*", "vendor/*", "*/vendor/*", "third_party/*", "__snapshots__/*", "*/__snapshots__/*")
SOURCE_CODE_EXTS: frozenset[str] = frozenset({
    ".py", ".cs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".kt", ".kts", ".java", ".swift", ".go", ".rs",
    ".rb", ".php", ".c", ".cc", ".cpp", ".h", ".hpp", ".sql", ".graphql", ".proto", ".md", ".html", ".css",
    ".scss", ".csproj", ".sln", ".yml", ".yaml", ".toml", ".xml"})
EXACT_SECRET_BASENAMES: frozenset[str] = frozenset({
    ".env", "secrets.env", ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "credentials", "credentials.json", "client_secret.json"})
SECRET_DATA_GLOBS: tuple[str, ...] = (
    ".env.*", "*.pem", "*.p12", "*.pfx", "*.jks", "*.keystore", "*.mobileprovision", "*.key",
    "id_rsa.*", "id_ed25519.*", "*service-account*.json", "*client_secret*.json")
SAFE_ENV_TEMPLATES: frozenset[str] = frozenset({".env.example", ".env.sample", ".env.template"})
CANON_STOPWORDS: frozenset[str] = frozenset({"src", "lib", "app", "pkg", "cmd", "test", "tests", "spec", "specs", "docs", "main", "init", "index", "core", "base", "util", "utils"})
# Note: ANTHROPIC_API_KEY is intentionally retained for claude_cli API-key auth while scrubbed from outputs/verdicts.
REVIEW_SCRUB_ENV_KEYS: frozenset[str] = frozenset({
    "CLAUDECODE", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY",
    "GITHUB_TOKEN", "GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_ACCESS_KEY_ID", "STRIPE_SECRET_KEY", "STRIPE_API_KEY"})
SECRET_REDACT_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:(?!-----BEGIN )[\s\S])*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
    r"|(?<![A-Za-z0-9_-])(?:"
    r"ts_(?:live|test)_[A-Za-z0-9_-]{8,}"
    r"|(?:sk|rk)-(?:(?:or-v1-|ant-[A-Za-z0-9_-]+-|proj-|live-|test-)[A-Za-z0-9_-]{12,}|(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{20,})"
    r"|(?:sk|rk)_(?:live|test)_[A-Za-z0-9_-]{12,}"
    r"|gh[pors]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|AIza[0-9A-Za-z_-]{20,}"
    r"|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{12,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,})"
    r"|\b[Bb]earer\s+(?:eyJ[A-Za-z0-9._-]+|(?=[A-Za-z0-9._+/=-]*[0-9/_+=-])[A-Za-z0-9._+/=-]{20,})"
)
def _safe_int(val: Any, default: int = 0) -> int:
    try: return default if isinstance(val, bool) else int(val)
    except (TypeError, ValueError): return default
def _safe_float(val: Any, default: float = 0.0) -> float:
    try: return default if isinstance(val, bool) else float(val)
    except (TypeError, ValueError): return default
def _review_timeout_sec() -> int: return max(5, _safe_int(os.environ.get("HARNESS_REVIEW_TIMEOUT_SEC", "").strip(), DEFAULT_REVIEW_TIMEOUT_SEC))
def redact_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mask API keys, tokens, PEM blocks, and caller-provided secret literals without mangling code identifiers."""
    out = text or ""
    for val in extra_secrets:
        clean = (val or "").strip()
        if len(clean) >= 12: out = out.replace(clean, "[REDACTED]")
    return SECRET_REDACT_RE.sub("[REDACTED]", out)
def _scrub_verdict_secrets(verdict_obj: dict[str, Any], extra_secrets: Iterable[str]) -> dict[str, Any]:
    return {
        **verdict_obj, "summary": redact_secrets(str(verdict_obj.get("summary") or ""), extra_secrets),
        "findings": [{**f, "message": redact_secrets(str(f.get("message") or ""), extra_secrets)} for f in (verdict_obj.get("findings") or [])]}
def canonical_verdict_sha256(verdict: Any) -> str:
    """Compute canonical SHA-256 over a JSON-serializable verdict payload."""
    return hashlib.sha256(json.dumps(verdict, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
def _coerce_fail_verdict(raw: Any) -> Optional[dict[str, Any]]:
    """Coerce a malformed FAIL (or non-zero-finding PASS) into a valid FAIL verdict so rounds cannot be laundered."""
    if not isinstance(raw, dict): return None
    v_str = str(raw.get("verdict") or "").strip().upper()
    c_val = max(0, _safe_int(raw.get("criticalCount", raw.get("criticalGaps")), 0))
    i_val = max(0, _safe_int(raw.get("importantCount", raw.get("importantGaps")), 0))
    raw_f = raw.get("findings") if isinstance(raw.get("findings"), list) else []
    minor_tags = ("minor", "low", "nit", "info", "note", "p2", "p3")
    has_block = any(isinstance(x, dict) and str(x.get("severity") or "Important").strip().lower() not in minor_tags for x in raw_f)
    if not (v_str == "FAIL" or (v_str == "PASS" and (c_val > 0 or i_val > 0 or has_block))): return None
    norm_f: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_f, start=1):
        if not isinstance(item, dict): continue
        rs = str(item.get("severity") or "Important").strip().lower()
        sev = "Critical" if rs in ("critical", "blocker", "p0", "fatal") else ("Minor" if rs in minor_tags else "Important")
        fc: dict[str, Any] = {
            "id": str(item.get("id") or f"F{idx}"), "severity": sev, "file": str(item.get("file") or "(general)"),
            "line": max(0, _safe_int(item.get("line"), 0)), "message": str(item.get("message") or item.get("summary") or "Reviewer finding")}
        for ok_k in ("ruleId", "dimension"):
            if isinstance(item.get(ok_k), str): fc[ok_k] = item[ok_k]
        norm_f.append(fc)
    crit = max(c_val, sum(1 for f in norm_f if f["severity"] == "Critical"))
    imp = max(i_val, sum(1 for f in norm_f if f["severity"] == "Important"))
    if crit == 0 and imp == 0: imp = 1
    return {"verdict": "FAIL", "criticalCount": crit, "importantCount": imp, "summary": str(raw.get("summary") or "Reviewer reported FAIL verdict"), "findings": norm_f}
def validate_verdict_dict(raw: Any, strict_schema: bool = False) -> tuple[Optional[dict[str, Any]], str]:
    """Validate and normalize a verdict object strictly against VERDICT_SCHEMA."""
    if not isinstance(raw, dict): return None, "verdict payload is not a JSON object"
    allowed_top = {"verdict", "criticalCount", "importantCount", "summary", "findings"}
    if strict_schema and set(raw.keys()) != allowed_top: return None, f"verdict keys mismatch VERDICT_SCHEMA: {sorted(raw.keys())}"
    if not strict_schema and any(k not in (allowed_top | {"criticalGaps", "importantGaps"}) for k in raw): return None, "unexpected extra keys in verdict payload"
    verdict = raw.get("verdict")
    if verdict not in ("PASS", "FAIL"): return None, f"invalid verdict='{verdict}'"
    crit = raw.get("criticalCount", None if strict_schema else raw.get("criticalGaps"))
    imp = raw.get("importantCount", None if strict_schema else raw.get("importantGaps"))
    if type(crit) is not int or crit < 0 or type(imp) is not int or imp < 0: return None, "criticalCount and importantCount must be non-negative integers"
    summary = raw.get("summary")
    if not isinstance(summary, str):
        if strict_schema: return None, "summary must be a string"
        summary = str(summary or "")
    raw_findings = [] if (raw.get("findings") is None and not strict_schema) else raw.get("findings")
    if not isinstance(raw_findings, list): return None, "findings must be a list"
    allowed_f, req_f = {"id", "severity", "file", "line", "ruleId", "dimension", "message"}, {"id", "severity", "file", "line", "message"}
    norm_findings: list[dict[str, Any]] = []
    for item in raw_findings:
        if not isinstance(item, dict) or not req_f.issubset(item.keys()) or any(k not in allowed_f for k in item): return None, "invalid finding item keys"
        sev, ln = item.get("severity"), item.get("line")
        if sev not in ("Critical", "Important", "Minor") or type(ln) is not int or ln < 0: return None, "invalid finding severity or line"
        if not all(isinstance(item.get(k), str) for k in ("id", "file", "message")): return None, "finding id/file/message must be strings"
        f_clean: dict[str, Any] = {"id": item["id"], "severity": sev, "file": item["file"], "line": ln, "message": item["message"]}
        for opt_k in ("ruleId", "dimension"):
            if opt_k in item:
                if not isinstance(item[opt_k], str): return None, f"finding {opt_k} must be a string"
                f_clean[opt_k] = item[opt_k]
        norm_findings.append(f_clean)
    if verdict == "PASS" and (crit != 0 or imp != 0 or any(f["severity"] in ("Critical", "Important") for f in norm_findings)):
        return None, "PASS verdict forbidden when critical/important counts or findings are non-zero"
    return {"verdict": verdict, "criticalCount": crit, "importantCount": imp, "summary": summary, "findings": norm_findings}, ""
def extract_verdict_from_text(text: str, coerce_fail: bool = False) -> tuple[Optional[dict[str, Any]], str]:
    """Extract VERDICT_JSON from the final non-empty line or pure JSON output."""
    stripped = (text or "").strip()
    if not stripped: return None, "empty reviewer output"
    def _parse_obj(raw_json: str) -> tuple[Optional[dict[str, Any]], str]:
        try: parsed = json.loads(raw_json)
        except ValueError as exc: return None, f"malformed VERDICT_JSON: {exc}"
        v, err = validate_verdict_dict(parsed, strict_schema=False)
        if v is not None: return v, ""
        if coerce_fail:
            coerced = _coerce_fail_verdict(parsed)
            if coerced is not None: return coerced, ""
        return None, err
    if stripped.startswith("{") and stripped.endswith("}"):
        v, _ = _parse_obj(stripped)
        if v is not None: return v, ""
    for cand in reversed([ln.strip() for ln in stripped.splitlines() if ln.strip()][-5:]):
        m = VERDICT_JSON_RE.search(cand)
        if m: return _parse_obj(m.group(1))
    if coerce_fail and '"verdict"' in stripped:
        dec = json.JSONDecoder()
        for pos in [m.start() for m in re.finditer(r"\{", stripped)][-40:][::-1]:
            with contextlib.suppress(ValueError):
                obj, _ = dec.raw_decode(stripped, pos)
                if isinstance(obj, dict) and "verdict" in obj:
                    v, _ = _parse_obj(json.dumps(obj, ensure_ascii=False))
                    if v is not None and v["verdict"] == "FAIL": return v, ""
    return None, "missing VERDICT_JSON line"
def _unquote_git_path(raw: str) -> str:
    s = (raw or "").strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try: s = codecs.escape_decode(s[1:-1].encode("utf-8"))[0].decode("utf-8", errors="replace")
        except Exception: s = s[1:-1]
    return normalize_rel_path(s)
def _is_secret_file(rel_path: str) -> bool:
    """Identify true secret data files without ever excluding source code files like CredentialsService.cs."""
    base_low = os.path.basename(normalize_rel_path(rel_path)).lower()
    if base_low in SAFE_ENV_TEMPLATES: return False
    if base_low in EXACT_SECRET_BASENAMES: return True
    _, ext = os.path.splitext(base_low)
    if ext in SOURCE_CODE_EXTS and not base_low.startswith(".env."): return False
    return any(fnmatch.fnmatchcase(base_low, pat) for pat in SECRET_DATA_GLOBS)
def _is_generated_file(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    base = os.path.basename(norm)
    return any(fnmatch.fnmatchcase(norm, pat) or fnmatch.fnmatchcase(base, pat) for pat in GENERATED_FILE_GLOBS)
def _is_non_prod_file(rel_path: str) -> bool:
    norm = normalize_rel_path(rel_path)
    return stamps_mod.is_test_file(norm) or norm.startswith(("docs/", "fixtures/", "examples/")) or norm.endswith(".md")
def has_dirty_code_tree(workspace: Path) -> bool:
    st = state_mod.run_git(workspace, ["status", "--porcelain", "-uall"])
    if st.returncode != 0: return True
    exempt_prefixes = (".harness/", "docs/walkthroughs/", "docs/superpowers/", ".agents/")
    exempt_files = {"docs/parking-lot.md", "PLAN.md", "SPEC.md", "harness_analysis.md"}
    for raw in st.stdout.splitlines():
        if not raw.strip(): continue
        part = raw[3:].strip()
        norm = _unquote_git_path(part.split(" -> ", 1)[1] if " -> " in part else part)
        if not norm or (norm.startswith("docs/canon/") and raw[:2] == "??"): continue
        if not norm.startswith(exempt_prefixes) and norm not in exempt_files: return True
    return False
def _short_hash(text: str) -> str: return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8] if text else ""
def _short_integrity(meta: Mapping[str, Any]) -> str:
    raw = f"{meta.get('resolved', '')}|{meta.get('integrity', '')}"
    return _short_hash(raw) if raw != "|" else ""
def _parse_lockfile_packages(filename: str, content: Optional[str]) -> tuple[dict[str, list[tuple[str, str]]], bool]:
    if not content: return {}, True
    base, pkgs = os.path.basename(filename), {}
    def _add(k: str, ver: str, sig: str) -> None:
        if k and ver: pkgs.setdefault(k, []).append((ver, sig))
    if base == "package-lock.json":
        try:
            data = json.loads(content)
            if not isinstance(data, dict): return {}, False
            for k, v in (data.get("packages") or {}).items():
                if k and isinstance(v, dict) and v.get("version"):
                    chain = ">".join(p.strip("/") for p in k.split("node_modules/") if p.strip("/"))
                    _add(chain, str(v["version"]), _short_integrity(v))
            for k, v in ((data.get("dependencies") or {}).items() if not pkgs else ()):
                if isinstance(v, dict) and v.get("version"): _add(k, str(v["version"]), _short_integrity(v))
        except Exception: return {}, False
    elif base == "packages.lock.json":
        try:
            data = json.loads(content)
            if not isinstance(data, dict): return {}, False
            for tfm, tfm_map in (data.get("dependencies") or {}).items():
                if isinstance(tfm_map, dict):
                    for k, v in tfm_map.items():
                        if isinstance(v, dict) and v.get("resolved"): _add(f"{k}[{tfm}]" if len(data.get("dependencies") or {}) > 1 else k, str(v["resolved"]), str(v.get("contentHash") or "")[:8])
        except Exception: return {}, False
    elif base == "Cargo.lock":
        cur = ver = src = ""
        for ln in content.splitlines():
            s = ln.strip()
            if s == "[[package]]":
                _add(cur, ver, _short_hash(src))
                cur = ver = src = ""
            elif s.startswith('name = "') and s.endswith('"'): cur = s[8:-1]
            elif s.startswith('version = "') and s.endswith('"'): ver = s[11:-1]
            elif s.startswith(('source = "', 'checksum = "')): src += s
        _add(cur, ver, _short_hash(src))
    elif base == "Podfile.lock":
        pod_vers, checksums, in_chk = [], {}, False
        for ln in content.splitlines():
            if not ln.startswith(" ") and ln.strip().endswith(":"): in_chk = ln.strip() == "SPEC CHECKSUMS:"
            elif in_chk and ":" in ln:
                k, v = ln.strip().split(":", 1)
                checksums[k.strip(" '\"")] = v.strip(" '\"'")[:8]
            else:
                m = re.match(r"^\s{2}-\s+([A-Za-z0-9_./-]+)\s+\(([^)]+)\)", ln)
                if m: pod_vers.append((m.group(1), m.group(2)))
        for k, ver in pod_vers: _add(k, ver, checksums.get(k.split("/", 1)[0], ""))
    elif base == "pnpm-lock.yaml":
        hdr_re = re.compile(r"^(\s{0,4})['\"]?/?(@?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)[@/]([0-9][A-Za-z0-9_.-]*)(?:\([^:\n]*\))?['\"]?:\s*$")
        cur_k, cur_v, cur_ind, sig_lns = "", "", -1, []
        for ln in content.splitlines():
            if not ln.strip(): continue
            ind = len(ln) - len(ln.lstrip(" "))
            m = hdr_re.match(ln)
            if m and not ln.strip().startswith(("packages:", "snapshots:", "importers:", "dependencies:", "devDependencies:")):
                _add(cur_k, cur_v, _short_hash("\n".join(sig_lns)))
                cur_ind, cur_k, cur_v, sig_lns = len(m.group(1)), m.group(2), m.group(3), []
            elif cur_k and ind > cur_ind:
                s = ln.strip()
                if any(tok in s for tok in ("resolution:", "integrity:", "tarball:", "directory:", "commit:")): sig_lns.append(s)
            elif cur_k and ind <= cur_ind:
                _add(cur_k, cur_v, _short_hash("\n".join(sig_lns)))
                cur_k, cur_v, cur_ind, sig_lns = "", "", -1, []
        _add(cur_k, cur_v, _short_hash("\n".join(sig_lns)))
    else:
        hdr_re = re.compile(r"^['\"]?(@?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@(?:npm:|workspace:|patch:|file:|link:)?[^:\n]+:\s*$")
        ver_re = re.compile(r"^version:?\s+['\"]?([^'\"\s]+)")
        cur_k, cur_v, sig_lns = "", "", []
        for ln in content.splitlines():
            if not ln.strip() or ln.lstrip().startswith("#"): continue
            if not ln.startswith((" ", "\t")):
                _add(cur_k, cur_v, _short_hash("\n".join(sig_lns)))
                first_desc = ln.split(",", 1)[0].strip().rstrip(":") + ":"
                m = hdr_re.match(first_desc)
                cur_k, cur_v, sig_lns = (m.group(1) if m else ""), "", []
            elif cur_k:
                s = ln.strip()
                vm = ver_re.match(s)
                if vm: cur_v = vm.group(1)
                elif s.startswith(("resolved", "resolution", "integrity", "checksum")): sig_lns.append(s)
        _add(cur_k, cur_v, _short_hash("\n".join(sig_lns)))
    for k in pkgs: pkgs[k].sort()
    return pkgs, True
def summarize_lockfile_diff(rel_path: str, old_text: Optional[str], new_text: Optional[str]) -> list[str]:
    """Render deterministic multiset pkg@old->new (plus integrity/tarball swap) summary instead of raw lockfile diff."""
    (old_p, ok_old), (new_p, ok_new) = _parse_lockfile_packages(rel_path, old_text), _parse_lockfile_packages(rel_path, new_text)
    if not (ok_old and ok_new): return [f"- `{rel_path}`: (lockfile parse failed — inspect raw lockfile directly with Read)"]
    deltas: list[str] = []
    for n in sorted(set(old_p) | set(new_p)):
        rem_o, rem_n = list(old_p.get(n, ())), []
        for item in new_p.get(n, ()):
            if item in rem_o: rem_o.remove(item)
            else: rem_n.append(item)
        still_o, still_n = [], list(rem_n)
        for ov in rem_o:
            same_v = next((nv for nv in still_n if nv[0] == ov[0]), None)
            if same_v is not None:
                still_n.remove(same_v)
                deltas.append(f"{n}@{ov[0]}[integrity/source-changed]")
            else: still_o.append(ov)
        paired = min(len(still_o), len(still_n))
        for i in range(paired): deltas.append(f"{n}@{still_o[i][0]}→{still_n[i][0]}")
        for nv in still_n[paired:]: deltas.append(f"+{n}@{nv[0]}")
        for ov in still_o[paired:]: deltas.append(f"-{n}@{ov[0]}")
    if not deltas:
        if (old_text or "") != (new_text or ""):
            return [f"- `{rel_path}`: content changed ({len((new_text or '').splitlines())} lines) — no version/integrity delta parsed; inspect raw lockfile"]
        return [f"- `{rel_path}`: (unchanged lockfile content)"]
    extra = f" (+{len(deltas) - 80} more)" if len(deltas) > 80 else ""
    return [f"- `{rel_path}` ({len(deltas)} package delta(s)): {', '.join(deltas[:80])}{extra}"]
def _git_blob_info(workspace: Path, ref: str, rel_path: str) -> tuple[Optional[str], int, str]:
    sha_res = state_mod.run_git(workspace, ["rev-parse", "--verify", "--quiet", f"{ref}:{rel_path}"])
    blob_sha = sha_res.stdout.strip()[:12] if sha_res.returncode == 0 else "none"
    show_res = state_mod.run_git(workspace, ["show", f"{ref}:{rel_path}"])
    return (None, 0, blob_sha) if show_res.returncode != 0 else (show_res.stdout, len(show_res.stdout.splitlines()), blob_sha)
def _parse_glossary_forbidden_aliases(glossary_text: str) -> list[tuple[str, list[str]]]:
    entries, alias_col = [], -1
    for raw_ln in (glossary_text or "").splitlines():
        ln = raw_ln.strip()
        if not ln.startswith("|") or re.fullmatch(r"[\s|:-]+", ln): continue
        cols = [c.strip() for c in ln.strip("|").split("|")]
        if len(cols) < 2: continue
        if any("forbidden" in c.lower() or "kaçınılacak" in c.lower() or "alias" in c.lower() for c in cols):
            alias_col = next((i for i, c in enumerate(cols) if "forbidden" in c.lower() or "kaçınılacak" in c.lower() or "alias" in c.lower()), -1)
            continue
        canon = cols[0].strip("` ").strip()
        if not canon or "Canonical" in canon or "İngilizce" in canon or canon.lower() in ("term", "terim") or (alias_col < 0 and len(cols) < 5): continue
        raw_aliases = cols[alias_col] if 0 <= alias_col < len(cols) else cols[-1]
        aliases = [a.strip("` ").strip() for a in re.split(r"[,;/]", raw_aliases) if a.strip("` ").strip()]
        aliases = [a for a in aliases if a and a.lower() not in ("-", "none", "yok", "n/a") and "alias" not in a.lower()]
        if aliases: entries.append((canon, aliases))
    return entries
def _scan_added_lines_and_preserve_deletions(diff_text: str) -> tuple[str, list[tuple[str, int, str]], list[str]]:
    """Preserve 100% of production deletion hunks (including '--' lines) while collecting added lines and symbols."""
    out_lines, added_lines, symbols = [], [], []
    cur_file, cur_new_line, hunk_has_del, hunk_buf = "", 0, False, []
    def _flush() -> None:
        nonlocal hunk_buf, hunk_has_del
        if not hunk_buf: return
        is_prod = bool(cur_file and not _is_non_prod_file(cur_file))
        if (is_prod and hunk_has_del) or len(hunk_buf) <= (1000 if is_prod else 350): out_lines.extend(hunk_buf)
        elif is_prod: out_lines.extend([*hunk_buf[:500], f"... (+{len(hunk_buf) - 650} lines elided; Read {cur_file} if needed)", *hunk_buf[-150:]])
        else: out_lines.extend([*hunk_buf[:200], f"... (+{len(hunk_buf) - 280} lines elided; Read {cur_file} if needed)", *hunk_buf[-80:]])
        hunk_buf, hunk_has_del = [], False
    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            _flush()
            cur_file = ""
            out_lines.append(line)
        elif not hunk_buf and line.startswith("--- ") and line[4:].strip() != "/dev/null":
            unq = _unquote_git_path(line[4:].strip())
            cur_file = unq[2:] if unq.startswith("a/") else unq
            out_lines.append(line)
        elif not hunk_buf and line.startswith("+++ ") and line[4:].strip() != "/dev/null":
            unq = _unquote_git_path(line[4:].strip())
            cur_file = unq[2:] if unq.startswith("b/") else unq
            out_lines.append(line)
        elif line.startswith("@@ "):
            _flush()
            m = re.search(r"\+(\d+)", line)
            cur_new_line = int(m.group(1)) if m else 1
            hunk_buf.append(line)
        elif hunk_buf:
            hunk_buf.append(line)
            if line.startswith("-"): hunk_has_del = True
            elif line.startswith("+"):
                if cur_file: added_lines.append((cur_file, cur_new_line, line[1:]))
                sm = SYMBOL_DEF_RE.match(line)
                if sm and sm.group(1) not in symbols: symbols.append(sm.group(1))
                cur_new_line += 1
            elif not line.startswith("\\"): cur_new_line += 1
        else: out_lines.append(line)
    _flush()
    return "\n".join(out_lines), added_lines, symbols
def _scan_forbidden_alias_hits(added_lines: Sequence[tuple[str, int, str]], alias_rules: Sequence[tuple[str, list[str]]]) -> list[str]:
    if not alias_rules or not added_lines: return []
    compiled = [(c, a, re.compile(rf"(?<![A-Za-z0-9]){re.escape(a)}(?![a-z0-9])")) for c, als in alias_rules for a in als]
    hits: list[str] = []
    for rel_f, ln_no, code in added_lines:
        if rel_f.startswith("docs/canon/") or stamps_mod.is_test_file(rel_f): continue
        for canon, alias, pat in compiled:
            if pat.search(code):
                hits.append(f"- `{rel_f}:{ln_no}`: forbidden alias `{alias}` -> use canonical `{canon}` (`{code.strip()[:100]}`)")
                if len(hits) >= 40: return hits
    return hits
def _scan_runtime_semantics_signals(added_lines: Sequence[tuple[str, int, str]]) -> list[str]:
    signals: list[str] = []
    err_re = re.compile(r"\b(?:status(?:_code|Code)?\s*[=:]\s*(?:4\d\d|5\d\d)|JSONResponse\([^)]*(?:4\d\d|5\d\d)|res\.status\(\s*(?:4\d\d|5\d\d))")
    ok_re = re.compile(r"(?<![.\w-])(?:[A-Za-z_][A-Za-z0-9_]*\.ok\b|status_code\s*==\s*200|IsSuccessStatusCode)")
    pool_re = re.compile(r"\b(?:SqlConnection|NpgsqlConnection|HttpClient\s*\(|sqlite3\.connect|psycopg2\.connect)\b")
    for rel_f, ln_no, code in added_lines:
        if _is_non_prod_file(rel_f) or rel_f.lower().endswith((".css", ".scss", ".sass", ".less")): continue
        s = code.strip()
        if err_re.search(s) and "ProblemDetails" not in s and "problem+json" not in s:
            signals.append(f"- [RFC-7807] `{rel_f}:{ln_no}`: HTTP 4xx/5xx surface — verify RFC 7807 ProblemDetails envelope (`{s[:90]}`)")
        if ok_re.search(s): signals.append(f"- [HTTP-2xx] `{rel_f}:{ln_no}`: HTTP 2xx check — verify in-body logical error envelope inspection (`{s[:90]}`)")
        if pool_re.search(s) and not any(k in s for k in ("with ", "using ", "defer ")):
            signals.append(f"- [RESOURCE-RELEASE] `{rel_f}:{ln_no}`: pooled handle — verify `using`/`with`/`finally`/`defer` release (`{s[:90]}`)")
        if len(signals) >= 25: break
    return signals
def _read_canon_text(ctx: HarnessContext, rel_canon: str) -> str:
    head_txt = _git_blob_info(ctx.workspace, "HEAD", rel_canon)[0]
    if head_txt is not None: return head_txt
    for root in (ctx.workspace, ctx.main_project_root):
        cp = root / rel_canon
        if cp.is_file() and not cp.is_symlink() and state_mod.is_path_within(root, cp): return cp.read_text(encoding="utf-8", errors="replace")
    return ""
def _slice_canon_docs(ctx: HarnessContext, touched_files: Sequence[str], symbols: Sequence[str]) -> list[str]:
    tokens = {tok.lower() for f in touched_files for tok in re.split(r"[/._-]+", os.path.splitext(normalize_rel_path(f))[0]) if len(tok) >= 4 and tok.lower() not in CANON_STOPWORDS} | {s.lower() for s in symbols if len(s) >= 4 and s.lower() not in CANON_STOPWORDS}
    slices: list[str] = []
    for name in ("glossary.md", "flows.md", "lessons.md"):
        txt = _read_canon_text(ctx, f"docs/canon/{name}")
        if not txt: continue
        rows = [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("#") and not re.fullmatch(r"[\s|:-]+", ln.strip())]
        matched = [ln for ln in rows if any(t in ln.lower() for t in tokens)][:15] if tokens else rows[:10]
        if matched: slices.extend([f"### `docs/canon/{name}` (matched {len(matched)} row(s))", *matched])
    return slices
def _collect_hygienic_diff(
    ws: Path, base_oid: str, diff_range: str, clean_targets: Sequence[str], context_lines: int, func_context: bool,
) -> tuple[list[str], list[str], str, list[tuple[str, int, str]], list[str], list[str], list[str]]:
    # Pass --no-renames so renamed/copied production files emit explicit D + A hunks, preserving 100% of deleted lines.
    entries: list[tuple[str, str]] = []
    if ".." in diff_range:
        ns_res = state_mod.run_git(ws, ["-c", "core.quotePath=true", "diff", "--no-renames", "--name-status", diff_range, "--", *clean_targets])
        if ns_res.returncode == 0:
            for raw_ln in ns_res.stdout.splitlines():
                parts = raw_ln.split("\t")
                if len(parts) >= 2 and _unquote_git_path(parts[-1]): entries.append((parts[0].strip(), _unquote_git_path(parts[-1])))
    lock_lines, gen_index, diff_files, touched_all = [], [], [], []
    for st, rel_p in entries:
        touched_all.append(rel_p)
        if _is_secret_file(rel_p): gen_index.append(f"- `{rel_p}` (status={st}, skipped=secret-data-file)")
        elif os.path.basename(rel_p) in LOCKFILE_BASENAMES:
            old_t = _git_blob_info(ws, base_oid, rel_p)[0] if (base_oid and not st.startswith("A")) else None
            new_t = _git_blob_info(ws, "HEAD", rel_p)[0] if not st.startswith("D") else None
            lock_lines.extend(summarize_lockfile_diff(rel_p, old_t, new_t))
        elif _is_generated_file(rel_p) or (st.startswith("D") and _is_non_prod_file(rel_p)):
            _, n_ln, b_sha = _git_blob_info(ws, base_oid if (st.startswith("D") and base_oid) else "HEAD", rel_p)
            gen_index.append(f"- `{rel_p}` (status={st}, lines={n_ln}, blobSha={b_sha})")
        else: diff_files.append(rel_p)
    raw_diff = ""
    if diff_files and ".." in diff_range:
        u_res = state_mod.run_git(ws, ["-c", "core.quotePath=true", "diff", "--no-renames", f"-U{context_lines}", *(["-W"] if func_context else []), diff_range, "--", *diff_files])
        raw_diff = u_res.stdout if u_res.returncode == 0 else ""
    preserved_diff, added_lines, symbols = _scan_added_lines_and_preserve_deletions(raw_diff)
    return lock_lines, gen_index, preserved_diff, added_lines, symbols, diff_files, touched_all
def build_review_context_pack(
    ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str,
    open_findings: Sequence[Mapping[str, Any]] = (), prev_head_oid: str = "",
    targets: Sequence[str] = (), plan_rel: str = "", allowed_files: Sequence[str] = ()) -> Path:
    """Materialize deterministic pre-indexed .harness/state/<slug>/review-context-pack.md."""
    ws, secrets = ctx.workspace, config_mod.load_secrets_env(ctx.main_project_root)
    clean_targets = [normalize_rel_path(t) for t in targets if normalize_rel_path(t)]
    sections = [
        f"# Review Context Pack (`kind={kind}`, `round={round_num}/{max_rounds}`, `mode={mode.upper()}`)",
        f"- Branch: `{ctx.branch}` | Head: `{state_mod.get_head_oid(ws)}` | CodeTreeSha: `{state_mod.compute_code_tree_sha(ws)}`",
    ]
    if plan_rel: sections.append(f"- Plan: `{normalize_rel_path(plan_rel)}`")
    if allowed_files: sections.append(f"- AllowedFiles: `{', '.join(normalize_rel_path(a) for a in allowed_files if normalize_rel_path(a))}`")
    alias_rules = _parse_glossary_forbidden_aliases(_read_canon_text(ctx, "docs/canon/glossary.md"))
    if mode == "regression":
        sections.append("\n## Open Findings From Previous Round (REGRESSION CLOSURE TARGETS)")
        if open_findings:
            for f in open_findings:
                rid = f" ruleId={f['ruleId']}" if f.get("ruleId") else ""
                dim = f" dim={f['dimension']}" if f.get("dimension") else ""
                sections.append(f"- [{f.get('id', 'F')}] [{f.get('severity', 'Important')}]{rid}{dim} `{f.get('file', '?')}:{f.get('line', 0)}` — {f.get('message', '')}")
        else: sections.append("- (no structured findings recorded; verify fix diff introduces zero regressions)")
        if kind in ("pre-pr", "tdd"):
            base_ref, cur_head = state_mod.resolve_base_branch(ws), state_mod.get_head_oid(ws)
            has_prev = bool(prev_head_oid and state_mod.HEX_OID_RE.fullmatch(prev_head_oid) and state_mod.get_head_oid(ws, prev_head_oid) != "UNBORN")
            if has_prev and prev_head_oid != cur_head: base_oid, rng = prev_head_oid, f"{prev_head_oid}..HEAD"
            elif has_prev and prev_head_oid == cur_head: base_oid, rng = prev_head_oid, ""
            else:
                mb = state_mod.run_git(ws, ["merge-base", base_ref, "HEAD"]).stdout.strip() if base_ref else ""
                base_oid = mb if state_mod.HEX_OID_RE.fullmatch(mb) else ""
                rng = f"{base_oid}..HEAD" if base_oid else ""
            lock_lines, gen_index, preserved, added_lns, _, _, _ = _collect_hygienic_diff(ws, base_oid, rng, clean_targets, context_lines=20, func_context=False)
            if lock_lines: sections.extend(["\n## Lockfile Dependency Delta", *lock_lines])
            if gen_index: sections.extend(["\n## Generated, Secret & Deleted Non-Production File Index", *gen_index])
            alias_hits = _scan_forbidden_alias_hits(added_lns, alias_rules)
            if alias_hits: sections.extend(["\n## Deterministic Glossary Forbidden-Alias Hits", *alias_hits])
            no_commit_msg = "(no new commits since previous round)" if (has_prev and prev_head_oid == cur_head) else "(empty fix diff)"
            sections.extend(["\n## Fix Diff (±20 Context Lines, Production Deletions 100% Preserved)", "```diff\n" + (preserved.strip() or no_commit_msg) + "\n```"])
        else:
            sections.append("\n## Updated Spec/Plan Excerpts")
            for rel_d in (clean_targets or ([normalize_rel_path(plan_rel)] if plan_rel else ["PLAN.md", "SPEC.md"])):
                dp = (ws / rel_d) if (ws / rel_d).is_file() else (ctx.main_project_root / rel_d)
                if dp.is_file() and not dp.is_symlink() and not _is_secret_file(rel_d) and (state_mod.is_path_within(ws, dp) or state_mod.is_path_within(ctx.main_project_root, dp)):
                    sections.append(f"### `{rel_d}`\n" + dp.read_text(encoding="utf-8", errors="replace")[:30_000])
        return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))
    if kind == "spec-plan":
        doc_targets = clean_targets or ([normalize_rel_path(plan_rel)] if plan_rel else [])
        if not doc_targets:
            for rcand in (ws, ctx.main_project_root):
                for sub in ("specs", "plans"):
                    sdir = rcand / "docs" / "superpowers" / sub
                    if sdir.is_dir(): doc_targets.extend(sorted(str(p.relative_to(rcand)) for p in sdir.glob("*.md")))
            doc_targets = doc_targets or [d for d in ("SPEC.md", "PLAN.md") if (ws / d).is_file() or (ctx.main_project_root / d).is_file()]
        doc_lines: list[tuple[str, int, str]] = []
        sections.append("\n## Target Spec & Plan Documents")
        for rel_d in dict.fromkeys(doc_targets):
            dp = (ws / rel_d) if (ws / rel_d).is_file() else (ctx.main_project_root / rel_d)
            if dp.is_file() and not dp.is_symlink() and not _is_secret_file(rel_d) and (state_mod.is_path_within(ws, dp) or state_mod.is_path_within(ctx.main_project_root, dp)):
                txt = dp.read_text(encoding="utf-8", errors="replace")
                doc_lines.extend((rel_d, i, ln) for i, ln in enumerate(txt.splitlines(), start=1))
                sections.append(f"### `{rel_d}`\n{txt[:60_000]}")
        alias_hits = _scan_forbidden_alias_hits(doc_lines, alias_rules)
        if alias_hits: sections.extend(["\n## Deterministic Glossary Forbidden-Alias Hits", *alias_hits])
        canon_slices = _slice_canon_docs(ctx, doc_targets, ())
        if canon_slices: sections.extend(["\n## Matched Canon Slices", *canon_slices])
        return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))
    base_ref, mb_oid = state_mod.resolve_base_branch(ws), ""
    if base_ref and state_mod.get_head_oid(ws) != "UNBORN":
        mb_res = state_mod.run_git(ws, ["merge-base", base_ref, "HEAD"])
        if mb_res.returncode == 0 and state_mod.HEX_OID_RE.fullmatch(mb_res.stdout.strip()): mb_oid = mb_res.stdout.strip()
    lock_lines, gen_index, preserved_diff, added_lines, symbols, diff_files, touched_all = _collect_hygienic_diff(
        ws, mb_oid, f"{mb_oid}..HEAD" if mb_oid else "", clean_targets, context_lines=5, func_context=True,
    )
    if lock_lines: sections.extend(["\n## Lockfile Dependency Delta", *lock_lines])
    if gen_index: sections.extend(["\n## Generated, Minified & Deleted Non-Production File Index", *gen_index])
    alias_hits = _scan_forbidden_alias_hits(added_lines, alias_rules)
    if alias_hits: sections.extend(["\n## Deterministic Glossary Forbidden-Alias Hits", *alias_hits])
    rt_signals = _scan_runtime_semantics_signals(added_lines)
    if rt_signals: sections.extend(["\n## Runtime Error & Resource Semantics Signals", *rt_signals])
    sections.extend(["\n## Function-Context Unified Diff (`git diff --no-renames -U5 -W`, Production Deletions 100% Preserved)", "```diff\n" + (preserved_diff.strip() or "(no code diff hunks)") + "\n```"])
    small_bodies: list[str] = []
    for rel_p in diff_files[:15]:
        if _is_secret_file(rel_p): continue
        blob_txt = _git_blob_info(ws, "HEAD", rel_p)[0]
        if blob_txt is not None and "\x00" not in blob_txt[:4096] and len(blob_txt.encode("utf-8")) <= 6000:
            f_lines = blob_txt.splitlines()
            if 0 < len(f_lines) <= 120:
                numbered = "\n".join(f"{i}: {l}" for i, l in enumerate(f_lines, start=1))
                small_bodies.append(f"### `{rel_p}` ({len(f_lines)} lines)\n```\n{numbered}\n```")
    if small_bodies: sections.extend(["\n## Small Changed File Bodies", *small_bodies])
    grep_snippets: list[str] = []
    for sym in symbols[:10]:
        g_res = state_mod.run_git(ws, ["grep", "-n", "-I", "-w", sym, "HEAD"])
        if g_res.returncode == 0:
            hits = []
            for ln in g_res.stdout.splitlines():
                clean_ln = ln[5:] if ln.startswith("HEAD:") else ln
                hit_file = clean_ln.split(":", 1)[0]
                if hit_file and not _is_secret_file(hit_file): hits.append(clean_ln.strip())
                if len(hits) >= 4: break
            if hits: grep_snippets.append(f"- `{sym}`:\n" + "\n".join(f"  - `{h[:160]}`" for h in hits))
    if grep_snippets: sections.extend(["\n## Changed Symbol Call-Site Snippets (`git grep`)", *grep_snippets])
    canon_slices = _slice_canon_docs(ctx, touched_all, symbols)
    if canon_slices: sections.extend(["\n## Matched Canon Slices", *canon_slices])
    return state_mod.atomic_write_text(ctx.branch_state_dir / "review-context-pack.md", redact_secrets("\n".join(sections) + "\n", secrets.values()))
def _resolve_provider_model(provider: str, kind: str, config: Mapping[str, Any]) -> str:
    rev = config["review"]
    if provider == "agy_opus": return str(rev["agyOpusModel"])
    if provider == "claude_cli": return str(rev["claudeCliModel"])
    return str((rev.get("openrouterModels") or {}).get(kind) or "").strip() or str(rev["openrouterModel"])
def _determine_max_rounds_source(args: Any) -> str:
    return "cli" if getattr(args, "max_rounds", None) is not None else ("env" if os.environ.get("HARNESS_MAX_REVIEW_ROUNDS", "").strip() else "config")
def _fresh_rounds_state(kind: str, config: Mapping[str, Any], source: str = "config", archived_cycles: int = 0) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": kind, "currentRound": 0, "maxRoundsLocked": int(config["review"]["maxReviewRounds"]),
        "maxRoundsSource": source, "providersLocked": [], "scopeLocked": None, "openFindings": [],
        "circuitBreakerTripped": False, "failedProviders": [], "lastRoundHeadOid": "", "lastRoundCodeTreeSha": "",
        "archivedCycles": archived_cycles, "updatedAt": state_mod.utc_now_iso()}
    payload["roundsStateSha256"] = state_mod.compute_rounds_state_sha256(payload)
    return payload
def _load_rounds_state(state_dir: Path, kind: str, config: Mapping[str, Any], source: str = "config") -> tuple[Optional[dict[str, Any]], str]:
    rpath = state_dir / f"review-rounds-{kind}.json"
    if not rpath.exists(): return _fresh_rounds_state(kind, config, source=source), ""
    existing = state_mod.read_json_file(rpath)
    if not isinstance(existing, dict) or existing.get("kind") != kind: return None, f"tampered-rounds-state:{rpath.name}"
    ok_schema, _ = validate_stamp_payload(f"review-rounds-{kind}", existing)
    if not ok_schema or existing.get("roundsStateSha256") != state_mod.compute_rounds_state_sha256(existing): return None, f"tampered-rounds-state:{rpath.name}"
    provs = existing.get("providersLocked")
    if not isinstance(provs, list) or any(not isinstance(p, dict) or p.get("provider") not in REVIEW_PROVIDERS or not str(p.get("model") or "").strip() for p in provs):
        return None, f"tampered-rounds-state:{rpath.name}"
    return existing, ""
def _save_rounds_state(state_dir: Path, kind: str, state_data: dict[str, Any]) -> None:
    payload = {**state_data, "kind": kind, "updatedAt": state_mod.utc_now_iso()}
    payload["roundsStateSha256"] = state_mod.compute_rounds_state_sha256(payload)
    ok, err = validate_stamp_payload(f"review-rounds-{kind}", payload)
    if not ok: raise ValueError(err)
    with state_mod.locked_state_file(state_dir, f"review-rounds-{kind}"):
        state_mod.atomic_write_json(state_dir, f"review-rounds-{kind}.json", payload)
def _clear_step_files(state_dir: Path, include_script: bool = True) -> None:
    for fname in ("agent-step.json", "workflow-verdict.json", "workflow-executed.json", *(("agy-opus-workflow.py",) if include_script else ())):
        fpath = state_dir / fname
        with contextlib.suppress(OSError):
            if fpath.is_file() or fpath.is_symlink(): fpath.unlink()
def _revoke_pr_review_stamp_if_present(state_dir: Path) -> None:
    stamp_file = state_dir / "pr-review-pass.json"
    if stamp_file.is_file() or stamp_file.is_symlink():
        with state_mod.locked_state_file(state_dir, "pr-review-pass"), contextlib.suppress(OSError): stamp_file.unlink()
def _resolve_in_project_record_file(ctx: HarnessContext, raw_file: str) -> Optional[Path]:
    if not raw_file or "\x00" in raw_file: return None
    norm = os.path.normpath(raw_file if os.path.isabs(raw_file) else os.path.join(str(ctx.workspace), raw_file))
    roots = [os.path.normpath(str(ctx.workspace)), os.path.normpath(str(ctx.main_project_root))]
    matched = next((Path(r) for r in roots if norm == r or norm.startswith(r.rstrip(os.sep) + os.sep)), None)
    if matched is None or matched.is_symlink(): return None
    cur = matched
    for part in Path(norm).relative_to(matched).parts:
        cur = cur / part
        if cur.is_symlink(): return None
    resolved = cur.resolve()
    return None if (_is_secret_file(str(resolved.relative_to(matched.resolve()))) or not resolved.is_file()) else resolved
def _build_reviewer_prompt(kind: str, mode: str, round_num: int, max_rounds: int, pack_path: Path, inline_pack: bool, omit_body: bool = False) -> str:
    verdict_line = (
        'End your response with a single final line in exact JSON format:\n'
        'VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalCount":<int>,"importantCount":<int>,'
        '"summary":"<one sentence>","findings":[{"id":"F1","severity":"Critical"|"Important"|"Minor",'
        '"file":"<path>","line":<int>,"ruleId":"<optional AGR-NNN>","dimension":"<optional d1..d7>","message":"<evidence & fix>"}]}\n'
        '(Use "PASS" ONLY when criticalCount == 0 and importantCount == 0 and zero Critical/Important findings exist.)')
    if mode == "regression":
        scope = f"REGRESSION-ONLY AUDIT (Round {round_num} of {max_rounds}, kind={kind}): Verify closure of every open Critical/Important finding in the pack and check the ±20 fix diff for newly introduced defects. Do NOT invent new style/scope requests."
    elif kind == "spec-plan":
        scope = "FULL SPEC & PLAN AUDIT (Round 1): Verify Intent, 3-level hierarchy (no sub-phases), 1-to-1 createFiles justifications, vertical-slice Clean Architecture, minimum-footprint ADR, and glossary alias hits."
    elif kind == "tdd":
        scope = "FULL TDD BEHAVIORAL RIGOR AUDIT (Round 1): Reject mock-echo tests; require observable output/state/boundary/error assertions, mutation resistance, and deterministic concurrency barriers."
    else:
        scope = (
            f"UNIFIED PRE-PR FULL AUDIT (Round 1 of {max_rounds}): Audit (a) Intent, modifyFiles/createFiles & budget, "
            "(b) Domain Canon, Clean Architecture vertical-slice co-location, English boundary docstrings & glossary alias hits, "
            "(c) 7-Surface Security, (d) Runtime error/resource semantics (RFC 7807 ProblemDetails, HTTP 2xx in-body error checks, deterministic `using`/`with`/`finally`/`defer` release), "
            "and (e) TDD behavioral coverage (inspecting 100%-preserved production deletion hunks).")
    rule_note = 'Include `ruleId: "AGR-NNN"` when a project AGENTS.md rule matches.'
    budget_note = "STRICT TURN BUDGET: The complete pre-indexed context pack is already inlined below — do NOT re-read diffed files; use at most 3 Read/Grep calls ONLY for external callers, then emit VERDICT_JSON immediately."
    if omit_body: return f"{scope}\n{rule_note}\nUse Read/Grep/Glob ONLY for external callers outside the inlined context pack below.\n\n{verdict_line}"
    if inline_pack: return f"{scope}\n{rule_note}\n{budget_note}\n\n{pack_path.read_text(encoding='utf-8', errors='replace')}\n\n{budget_note}\n{verdict_line}\n"
    return f"{scope}\n{rule_note}\nPre-indexed review context pack (complete): {pack_path}\nRead the pack first; use Read/Grep/Glob ONLY for external callers outside the pack.\n\n{verdict_line}\n"
def _generate_agy_opus_workflow(
    ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str,
    pack_path: Path, agy_model: str, targets: Sequence[str], allowed_files: Sequence[str], plan_rel: str, auto_stamp: bool,
    head_oid: str = "", code_sha: str = "") -> tuple[Path, dict[str, Any]]:
    state_dir = ctx.branch_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    head_oid = head_oid or state_mod.get_head_oid(ctx.workspace)
    code_sha = code_sha or state_mod.compute_code_tree_sha(ctx.workspace)
    pack_sha = state_mod.sha256_bytes(pack_path.read_bytes())
    # Note: macOS Xcode Python 3.9 os.urandom()/secrets triggers open('/dev/urandom') under workspace-only sys.addaudithook; PostToolUse witnessing provides integrity.
    nonce = hashlib.sha256(f"{os.getpid()}:{time.time_ns()}:{time.perf_counter_ns()}:{head_oid}:{pack_sha}:{kind}:{round_num}".encode("utf-8")).hexdigest()[:32]
    script_path = state_dir / "agy-opus-workflow.py"
    if script_path.exists():
        with contextlib.suppress(OSError): os.chmod(script_path, 0o644)
    prompt_hdr = _build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=True, omit_body=True)
    code_lines = [
        "import hashlib, json, os", "from pathlib import Path",
        f"STATE_DIR, PACK_PATH, NONCE, EXPECTED_PACK_SHA256 = Path({str(state_dir)!r}), Path({str(pack_path)!r}), {nonce!r}, {pack_sha!r}",
        f"VERDICT_SCHEMA, PROMPT_HEADER = {VERDICT_SCHEMA!r}, {prompt_hdr!r}",
        "raw_pack = PACK_PATH.read_bytes() if PACK_PATH.is_file() else b''",
        "if hashlib.sha256(raw_pack).hexdigest() != EXPECTED_PACK_SHA256: raise RuntimeError('review-context-pack.md changed or missing since exit 44')",
        "step_idx = int(globals().get('STEP_INDEX', 0))",
        # run_workflow SDK uses model='pro' tier selector to route to the host's configured agyOpusModel.
        "verdict = await agent(PROMPT_HEADER + '\\n\\n' + raw_pack.decode('utf-8', errors='replace'), schema=VERDICT_SCHEMA, role='Opus Cross-Agent Reviewer [TIER: critical_architecture_or_audit]', type_name='opus-reviewer', workspace='inherit', model='pro')",
        "result_sha = hashlib.sha256(json.dumps(verdict, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()",
        "payload = {'nonce': NONCE, 'stepIndex': step_idx, 'packSha256': EXPECTED_PACK_SHA256, 'verdict': verdict, 'resultSha256': result_sha}",
        "STATE_DIR.mkdir(parents=True, exist_ok=True); tmp_p = STATE_DIR / f'.workflow-verdict.json.tmp.{os.getpid()}'",
        "tmp_p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\\n', encoding='utf-8'); os.replace(tmp_p, STATE_DIR / 'workflow-verdict.json')",
        "print(f'OK workflow-verdict nonce={NONCE} stepIndex={step_idx} resultSha256={result_sha}')",
    ]
    state_mod.atomic_write_text(script_path, "\n".join(code_lines) + "\n", mode=0o444)
    step_payload: dict[str, Any] = {
        "kind": kind, "nonce": nonce, "scriptPath": str(script_path), "scriptSha256": state_mod.sha256_bytes(script_path.read_bytes()),
        "round": round_num, "mode": mode, "model": agy_model, "workflowModelTier": "pro", "headOid": head_oid, "codeTreeSha": code_sha,
        "packSha256": pack_sha, "targets": list(targets), "allowedFiles": list(allowed_files), "plan": plan_rel, "autoStamp": bool(auto_stamp),
        "createdAt": state_mod.utc_now_iso()}
    ok, err = validate_stamp_payload("agent-step", step_payload)
    if not ok: raise ValueError(err)
    with state_mod.locked_state_file(state_dir, "agent-step"):
        state_mod.atomic_write_json(state_dir, "agent-step.json", step_payload)
    return script_path, step_payload
def _invoke_claude_cli(ctx: HarnessContext, kind: str, mode: str, round_num: int, max_rounds: int, model: str, pack_path: Path, claude_bin: str) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    rev_cfg, secrets = ctx.config["review"], config_mod.load_secrets_env(ctx.main_project_root)
    scrub_vals = [*secrets.values(), os.environ.get("ANTHROPIC_API_KEY", "")]
    is_reg = mode == "regression" or kind == "spec-plan"
    effort = str(rev_cfg["claudeCliEffortRegression"] if is_reg else rev_cfg["claudeCliEffort"])
    max_turns = int(rev_cfg["claudeCliMaxTurnsRegression"] if is_reg else rev_cfg["claudeCliMaxTurnsFull"])
    inline_ok = pack_path.is_file() and pack_path.stat().st_size <= 120_000
    cmd = [
        claude_bin, "-p", "--model", model, "--effort", effort, "--max-turns", str(max_turns),
        "--output-format", "json", "--safe-mode", "--no-session-persistence", "--add-dir", str(ctx.branch_state_dir), "--tools", "Read,Grep,Glob",
        "--disallowed-tools", "Read(**/.harness/secrets.env),Read(.harness/secrets.env),Read(**/.env),Read(**/.env.*),Read(**/*.pem),Read(**/*.key),Grep(**/.harness/**)",
        "--permission-mode", "plan", "--permission-prompts", "none", "--",
        _build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=inline_ok)]
    clean_env = {k: v for k, v in os.environ.items() if k not in REVIEW_SCRUB_ENV_KEYS}
    if not clean_env.get("ANTHROPIC_API_KEY") and secrets.get("ANTHROPIC_API_KEY"): clean_env["ANTHROPIC_API_KEY"] = secrets["ANTHROPIC_API_KEY"]
    t0 = time.monotonic()
    try: proc = subprocess.run(cmd, cwd=str(ctx.workspace), env=clean_env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=_review_timeout_sec())
    except (OSError, subprocess.TimeoutExpired) as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "claude_cli", "model": model, "status": "unavailable", "reason": redact_secrets(str(exc), scrub_vals)[:240]}
    ms, raw_out = round((time.monotonic() - t0) * 1000, 1), (proc.stdout or "").strip()
    usage_meta, inner_text, hit_max_turns = {}, raw_out, False
    if raw_out.startswith("{"):
        with contextlib.suppress(ValueError):
            env_json = json.loads(raw_out)
            if isinstance(env_json, dict) and ("subtype" in env_json or "result" in env_json or "num_turns" in env_json):
                sub, nt = str(env_json.get("subtype") or ""), env_json.get("num_turns")
                hit_max_turns = "max_turns" in sub.lower() or (type(nt) is int and nt > max_turns)
                u = env_json.get("usage") if isinstance(env_json.get("usage"), dict) else {}
                usage_meta = {
                    "prompt": _safe_int(u.get("input_tokens") or u.get("prompt_tokens")),
                    "completion": _safe_int(u.get("output_tokens") or u.get("completion_tokens")),
                    "cached": _safe_int(u.get("cache_read_input_tokens")), "cost": _safe_float(env_json.get("total_cost_usd")), "readTurns": _safe_int(nt),
                }
                res_f = env_json.get("result")
                inner_text = json.dumps(res_f, ensure_ascii=False) if isinstance(res_f, dict) else (res_f if isinstance(res_f, str) else inner_text)
                if env_json.get("is_error") is True and not inner_text: hit_max_turns = True
    verdict, v_err = extract_verdict_from_text(inner_text, coerce_fail=True)
    if verdict is None:
        st = "insufficient_evidence" if (hit_max_turns or proc.returncode == 0) else "unavailable"
        rsn = f"max_turns ({max_turns}) exceeded without VERDICT_JSON" if hit_max_turns else (v_err if proc.returncode == 0 else redact_secrets(f"rc={proc.returncode} {proc.stderr or raw_out}", scrub_vals)[:200])
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": st, "durationMs": ms, "reviewTokens": usage_meta})
        return None, {"provider": "claude_cli", "model": model, "status": st, "reason": rsn}
    clean_v = _scrub_verdict_secrets(verdict, scrub_vals)
    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "claude_cli", "model": model, "status": "ok", "durationMs": ms, "reviewTokens": usage_meta})
    return clean_v, {"provider": "claude_cli", "model": model, "status": "ok", "usage": usage_meta}
def _validate_openrouter_base_url(raw_url: str) -> tuple[Optional[str], str]:
    import urllib.parse
    url = (raw_url or "https://openrouter.ai/api/v1").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "openrouter.ai" or host.endswith(".openrouter.ai")):
        return None, f"untrusted-or-non-https-openrouter-url:{parsed.scheme}://{host}"
    return url, ""
def _invoke_openrouter(ctx: HarnessContext, kind: str, mode: str, round_num: int, max_rounds: int, model: str, pack_path: Path) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    # Outbound HTTPS uses stdlib ssl system CA bundle strictly to openrouter.ai (same read-only system trust exception as claude/gh).
    import http.client, urllib.error, urllib.request  # noqa: E401
    class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl): return None  # noqa: ANN001
    secrets = config_mod.load_secrets_env(ctx.main_project_root)
    api_key = (secrets.get("OPENROUTER_API_KEY") or os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if not api_key: return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": "OPENROUTER_API_KEY missing"}
    base_url, url_err = _validate_openrouter_base_url(os.environ.get("HARNESS_OPENROUTER_BASE_URL", ""))
    if base_url is None:
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "unavailable", "durationMs": 0.0})
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": url_err}
    all_secrets = [*secrets.values(), api_key]
    safe_prompt = redact_secrets(_build_reviewer_prompt(kind, mode, round_num, max_rounds, pack_path, inline_pack=True), all_secrets)
    p_bytes = len(safe_prompt.encode("utf-8"))
    if p_bytes > OPENROUTER_MAX_PROMPT_BYTES:
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "insufficient_evidence", "durationMs": 0.0})
        return None, {"provider": "openrouter", "model": model, "status": "insufficient_evidence", "reason": f"prompt ({p_bytes}B) exceeds {OPENROUTER_MAX_PROMPT_BYTES}B cap"}
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": safe_prompt}]}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(f"{base_url}/chat/completions", data=body, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.build_opener(_NoRedirectHandler).open(req, timeout=_review_timeout_sec()) as resp:
            raw_resp = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
        ms = round((time.monotonic() - t0) * 1000, 1)
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": redact_secrets(str(exc), all_secrets)[:240]}
    ms, payload = round((time.monotonic() - t0) * 1000, 1), None
    with contextlib.suppress(ValueError): payload = json.loads(raw_resp)
    if not isinstance(payload, dict):
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "insufficient_evidence", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "insufficient_evidence", "reason": "non-object OpenRouter JSON response"}
    if isinstance(payload.get("error"), dict):
        msg = redact_secrets(str(payload["error"].get("message") or "OpenRouter error"), all_secrets)[:240]
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": "unavailable", "durationMs": ms})
        return None, {"provider": "openrouter", "model": model, "status": "unavailable", "reason": msg}
    try: content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError): content = ""
    if isinstance(content, list): content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    u = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    usage_meta = {"prompt": _safe_int(u.get("prompt_tokens")), "completion": _safe_int(u.get("completion_tokens")), "cached": 0, "cost": _safe_float(u.get("cost")), "readTurns": 0}
    verdict, v_err = extract_verdict_from_text(str(content or ""), coerce_fail=True)
    st = "ok" if verdict is not None else "insufficient_evidence"
    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "openrouter", "model": model, "status": st, "durationMs": ms, "reviewTokens": usage_meta})
    if verdict is None: return None, {"provider": "openrouter", "model": model, "status": st, "reason": v_err}
    return _scrub_verdict_secrets(verdict, all_secrets), {"provider": "openrouter", "model": model, "status": "ok", "usage": usage_meta}
def _write_pr_review_stamp(
    ctx: HarnessContext, verdict: str, crit: int, imp: int, provider: str, model: str,
    head_oid: str = "", code_sha: str = "", override: bool = False, reason: str = "", record_source: str = "provider") -> dict[str, Any]:
    eff_head = head_oid or state_mod.get_head_oid(ctx.workspace)
    eff_sha = code_sha or state_mod.compute_code_tree_sha(ctx.workspace)
    eff_ovr = bool(override and verdict == "PASS")
    payload: dict[str, Any] = {
        "verdict": verdict, "codeTreeSha": eff_sha, "headOid": "" if eff_head == "UNBORN" else eff_head,
        "provider": provider, "model": model, "recordSource": record_source,
        "criticalCount": crit, "importantCount": imp, "circuitBreakerOverride": eff_ovr,
        "overrideReason": reason.strip() if eff_ovr else "", "timestamp": state_mod.utc_now_iso()}
    ok, err = validate_stamp_payload("pr-review-pass", payload)
    if not ok: raise ValueError(err)
    with state_mod.locked_state_file(ctx.branch_state_dir, "pr-review-pass"):
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", payload)
    return payload
def _has_branch_diff_from_base(workspace: Path, head_oid: str) -> bool:
    base_ref = state_mod.resolve_base_branch(workspace)
    if not base_ref or head_oid == "UNBORN": return False
    mb = state_mod.run_git(workspace, ["merge-base", base_ref, head_oid])
    return mb.returncode == 0 and state_mod.HEX_OID_RE.fullmatch(mb.stdout.strip()) is not None and mb.stdout.strip() != head_oid
def _finalize_round_verdict(
    ctx: HarnessContext, kind: str, round_num: int, max_rounds: int, mode: str,
    provider: str, model: str, verdict_obj: dict[str, Any], rounds_state: dict[str, Any],
    auto_stamp: bool, targets: Sequence[str], rev_head: str, rev_sha: str, record_source: str = "provider") -> GateResult:
    verdict, crit, imp = str(verdict_obj["verdict"]), int(verdict_obj["criticalCount"]), int(verdict_obj["importantCount"])
    findings = list(verdict_obj.get("findings") or [])
    prior_rule_ids = {str(f.get("ruleId") or "").strip() for f in (rounds_state.get("openFindings") or []) if isinstance(f, dict)}
    for rid in dict.fromkeys(str(f.get("ruleId") or "").strip() for f in findings):
        if AGR_RULE_ID_RE.fullmatch(rid) and rid not in prior_rule_ids:
            state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rid, "source": "review"})
    if kind == "pre-pr": state_mod.append_metric(ctx.main_project_root, "pre_pr_catch", {"branch": ctx.branch, "round": round_num, "criticalCount": crit, "importantCount": imp})
    cycle_idx = int(rounds_state.get("archivedCycles") or 0) + 1
    round_doc = {
        "kind": kind, "cycle": cycle_idx, "round": round_num, "mode": mode, "provider": provider,
        "model": model, "recordSource": record_source, "reviewedHeadOid": rev_head, "verdict": verdict_obj, "timestamp": state_mod.utc_now_iso()}
    state_mod.atomic_write_json(ctx.branch_state_dir, f"{kind}-review-round-{round_num}.json", round_doc)
    state_mod.atomic_write_json(ctx.branch_state_dir, f"{kind}-cycle-{cycle_idx}-round-{round_num}.json", round_doc)
    live_head, live_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    if verdict == "PASS":
        stamped, skip_rsn = False, ""
        if auto_stamp and kind == "pre-pr" and not targets:
            if "UNBORN" in (rev_head, rev_sha) or not _has_branch_diff_from_base(ctx.workspace, rev_head): skip_rsn = "empty-or-base-branch"
            elif rev_head != live_head or rev_sha != live_sha or has_dirty_code_tree(ctx.workspace): skip_rsn = "head-or-tree-moved"
            else:
                _write_pr_review_stamp(ctx, "PASS", 0, 0, provider, model, head_oid=rev_head, code_sha=rev_sha, record_source=record_source)
                stamped = True
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {
            "kind": kind, "provider": provider, "model": model, "status": "cycle_passed",
            "durationMs": 0.0, "completedRounds": round_num, "cycleIndex": cycle_idx, "recordSource": record_source})
        reset_st = _fresh_rounds_state(kind, ctx.config, source=str(rounds_state.get("maxRoundsSource") or "config"), archived_cycles=cycle_idx)
        reset_st["lastRoundHeadOid"], reset_st["lastRoundCodeTreeSha"] = rev_head, rev_sha
        _save_rounds_state(ctx.branch_state_dir, kind, reset_st)
        extra_s = f" stampSkipped={skip_rsn}" if skip_rsn else ""
        return GateResult(
            ok=True, gate="review", summary=f"kind={kind} round={round_num}/{max_rounds} verdict=PASS provider={provider} stamped={stamped}{extra_s}",
            data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "recordSource": record_source, "verdict": verdict_obj, "stamped": stamped},
        )
    if kind == "pre-pr": _revoke_pr_review_stamp_if_present(ctx.branch_state_dir)
    blocking = [f for f in findings if f.get("severity") in ("Critical", "Important")] or findings
    tripped = round_num >= max_rounds
    cleaned_st = {k: v for k, v in rounds_state.items() if k not in ("pendingFallbackResume", "pendingStepScope")}
    _save_rounds_state(ctx.branch_state_dir, kind, {
        **cleaned_st, "currentRound": round_num, "maxRoundsLocked": max_rounds, "openFindings": blocking,
        "circuitBreakerTripped": tripped, "failedProviders": [], "lastRoundHeadOid": rev_head, "lastRoundCodeTreeSha": rev_sha})
    detail_lines = [f"[{f.get('severity')}] {f.get('file')}:{f.get('line')} ({f.get('id')}) — {f.get('message')}" for f in blocking[:60]]
    if tripped:
        ovr_hint = f" (or pr-review --circuit-breaker-override --reason ...)" if kind == "pre-pr" else ""
        return GateResult(
            ok=False, gate="review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER",
            summary=f"kind={kind} round={round_num}/{max_rounds} verdict=FAIL critical={crit} important={imp} circuit-breaker-tripped{ovr_hint}",
            next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds",
            details=detail_lines, data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "verdict": verdict_obj, "circuitBreakerTripped": True},
        )
    return GateResult(
        ok=False, gate="review", exit_code=EXIT_FAIL,
        summary=f"kind={kind} round={round_num}/{max_rounds} verdict=FAIL critical={crit} important={imp}",
        next_cmd=f"python3 {ctx.cli_path} review --kind {kind}" + (" --auto-stamp" if auto_stamp else ""),
        details=detail_lines, data={"kind": kind, "round": round_num, "maxRounds": max_rounds, "provider": provider, "model": model, "verdict": verdict_obj, "circuitBreakerTripped": False},
    )
def _check_mid_cycle_lock(args: Any, ctx: HarnessContext, kind: str, rounds_state: Mapping[str, Any], has_pending_step: bool, cur_scope: Mapping[str, Any], is_resume: bool) -> Optional[GateResult]:
    locked_provs = rounds_state.get("providersLocked") or []
    if not (locked_provs and (int(rounds_state.get("currentRound") or 0) >= 1 or has_pending_step)): return None
    cli_reset = f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds"
    locked_sc = rounds_state.get("scopeLocked")
    if not is_resume and isinstance(locked_sc, dict) and dict(cur_scope) != locked_sc:
        return GateResult(ok=False, gate="review", summary="scope-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    req_prov, req_model, req_max = getattr(args, "provider", None), getattr(args, "model", None), getattr(args, "max_rounds", None)
    locked_names = [p.get("provider") for p in locked_provs if isinstance(p, dict)]
    if req_prov and [req_prov] != locked_names: return GateResult(ok=False, gate="review", summary="providers-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    if req_model:
        t_prov = req_prov or locked_names[0]
        locked_m = next((p.get("model") for p in locked_provs if isinstance(p, dict) and p.get("provider") == t_prov), None)
        if locked_m and req_model.strip() != locked_m: return GateResult(ok=False, gate="review", summary="model-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    if req_max is not None and int(req_max) != int(rounds_state.get("maxRoundsLocked") or 0):
        return GateResult(ok=False, gate="review", summary="max-rounds-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    env_p = os.environ.get("HARNESS_REVIEW_PROVIDERS", "").strip()
    if env_p and [x.strip() for x in env_p.split(",") if x.strip()] != locked_names:
        return GateResult(ok=False, gate="review", summary="env-providers-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    env_or = os.environ.get("HARNESS_OPENROUTER_MODEL", "").strip()
    locked_or = next((p.get("model") for p in locked_provs if isinstance(p, dict) and p.get("provider") == "openrouter"), None)
    if env_or and locked_or and env_or != locked_or:
        return GateResult(ok=False, gate="review", summary="env-openrouter-model-locked-mid-cycle:use-reset-rounds", next_cmd=cli_reset)
    return None
def _iso_epoch(ts: str) -> Optional[float]:
    if not ts: return None
    try: return datetime.fromisoformat(ts[:-1] + "+00:00" if ts.endswith("Z") else ts).timestamp()
    except ValueError: return None
def _validate_witness_binding(kind: str, agent_step: Any, wf_exec: Any, next_round: int) -> tuple[bool, str]:
    if not isinstance(agent_step, dict) or not isinstance(wf_exec, dict) or agent_step.get("kind") != kind or wf_exec.get("kind") != kind:
        return False, "tampered-or-orphan-workflow-executed"
    ok_stamp, s_err = validate_stamp_payload("workflow-executed", wf_exec)
    if not ok_stamp or type(wf_exec.get("stepIdx")) is not int or wf_exec["stepIdx"] < 0:
        return False, f"invalid-workflow-executed:{s_err or 'invalid-stepIdx'}"
    c_ep, v_ep = _iso_epoch(str(agent_step.get("createdAt") or "")), _iso_epoch(str(wf_exec.get("verifiedAt") or ""))
    if (
        wf_exec.get("nonce") != agent_step.get("nonce") or wf_exec.get("scriptSha256") != agent_step.get("scriptSha256")
        or _safe_int(agent_step.get("round")) != next_round or ("round" in wf_exec and _safe_int(wf_exec.get("round")) != next_round)
        or ("packSha256" in wf_exec and wf_exec.get("packSha256") != agent_step.get("packSha256"))
        or v_ep is None or (c_ep is not None and v_ep + 1.0 < c_ep)):
        return False, "tampered-workflow-executed:nonce-script-or-round-mismatch"
    if wf_exec.get("verdict") != "insufficient_evidence" and wf_exec.get("status") != "insufficient_evidence" and not wf_exec.get("error"):
        computed_sha = ""
        with contextlib.suppress(TypeError, ValueError): computed_sha = canonical_verdict_sha256(wf_exec.get("verdict"))
        if computed_sha != wf_exec.get("resultSha256"): return False, "invalid-or-tampered-workflow-executed:resultSha256-mismatch"
    return True, ""
def cmd_review(args: Any, ctx: HarnessContext) -> GateResult:
    """Execute parametric cross-agent review state machine with pre-indexed context pack and hook-witnessed agy_opus."""
    kind = str(getattr(args, "kind", "") or "").strip()
    if kind not in REVIEW_KINDS: return GateResult(ok=False, gate="review", summary=f"invalid-kind:{kind}")
    state_dir = ctx.branch_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    with state_mod.locked_state_file(state_dir, "review-cycle"): return _cmd_review_locked(args, ctx, kind, state_dir)
def _cmd_review_locked(args: Any, ctx: HarnessContext, kind: str, state_dir: Path) -> GateResult:
    source = _determine_max_rounds_source(args)
    reset_rounds, auto_stamp = bool(getattr(args, "reset_rounds", False)), bool(getattr(args, "auto_stamp", False))
    targets = list(dict.fromkeys(normalize_rel_path(t) for t in (getattr(args, "target", None) or []) if normalize_rel_path(t)))
    allowed_files = list(dict.fromkeys(normalize_rel_path(a) for a in (getattr(args, "allow_file", None) or []) if normalize_rel_path(a)))
    plan_rel = normalize_rel_path(str(getattr(args, "plan", "") or ""))
    cur_scope = {"targets": sorted(targets), "allowedFiles": sorted(allowed_files), "plan": "" if kind == "pre-pr" else plan_rel}
    agent_step, wf_exec = state_mod.read_json_file(state_dir / "agent-step.json"), state_mod.read_json_file(state_dir / "workflow-executed.json")
    inconsistent_pair = isinstance(agent_step, dict) and isinstance(wf_exec, dict) and agent_step.get("kind") != wf_exec.get("kind")
    other_pending = (isinstance(agent_step, dict) and agent_step.get("kind") != kind) or (isinstance(wf_exec, dict) and wf_exec.get("kind") != kind)
    if other_pending and not (reset_rounds and inconsistent_pair):
        p_kind = (agent_step if (isinstance(agent_step, dict) and agent_step.get("kind") != kind) else wf_exec or {}).get("kind", "unknown")
        return GateResult(ok=False, gate="review", summary=f"pending-agent-step-for-{p_kind}", next_cmd=f"python3 {ctx.cli_path} review --kind {p_kind} --resume")
    witness_has_verdict = (
        isinstance(wf_exec, dict) and wf_exec.get("kind") == kind
        and wf_exec.get("verdict") != "insufficient_evidence" and wf_exec.get("status") != "insufficient_evidence" and not wf_exec.get("error"))
    if reset_rounds:
        valid_prior, _ = _load_rounds_state(state_dir, kind, ctx.config, source=source)
        prev_cycles, abandoned_r = _safe_int((valid_prior or {}).get("archivedCycles")), _safe_int((valid_prior or {}).get("currentRound"))
        w_valid, _ = _validate_witness_binding(kind, agent_step, wf_exec, abandoned_r + 1) if wf_exec is not None else (False, "")
        if witness_has_verdict and w_valid and valid_prior is not None and isinstance(agent_step, dict):
            ex_pack = state_dir / "review-context-pack.md"
            p_same = ex_pack.is_file() and state_mod.sha256_bytes(ex_pack.read_bytes()) == agent_step.get("packSha256")
            t_same = True if kind == "spec-plan" else (not has_dirty_code_tree(ctx.workspace) and state_mod.get_head_oid(ctx.workspace) == agent_step.get("headOid") and state_mod.compute_code_tree_sha(ctx.workspace) == agent_step.get("codeTreeSha"))
            if p_same and t_same:
                return GateResult(ok=False, gate="review", summary="cannot-reset-unconsumed-witnessed-verdict:use-resume", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
        if abandoned_r > 0 or wf_exec is not None:
            rst_rsn = "invalid-witness" if (wf_exec is not None and not w_valid) else "drift-or-user-reset"
            state_mod.append_metric(ctx.main_project_root, "provider_attempt", {
                "kind": kind, "provider": "manual_reset", "model": "reset-rounds", "status": "cycle_reset", "durationMs": 0.0,
                "abandonedRound": abandoned_r, "reason": rst_rsn, "discardedResultSha256": str((wf_exec or {}).get("resultSha256") or "")})
        if kind == "pre-pr": _revoke_pr_review_stamp_if_present(state_dir)
        raw_cid_rst = os.environ.get("HARNESS_CONVERSATION_ID", "").strip()
        if raw_cid_rst: state_mod.update_conv_state(ctx.main_project_root, raw_cid_rst, lambda d: d.__setitem__("lastAgentStep", None))
        _clear_step_files(state_dir)
        _save_rounds_state(state_dir, kind, _fresh_rounds_state(kind, ctx.config, source=source, archived_cycles=prev_cycles))
        agent_step, wf_exec, witness_has_verdict = None, None, False
        if not (getattr(args, "prepare", False) or getattr(args, "record_file", None) or getattr(args, "record_stdin", False)):
            return GateResult(ok=True, gate="review", summary=f"rounds-reset kind={kind}")
    rounds_state, load_err = _load_rounds_state(state_dir, kind, ctx.config, source=source)
    if rounds_state is None: return GateResult(ok=False, gate="review", summary=load_err, next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds")
    has_pending = (isinstance(agent_step, dict) and agent_step.get("kind") == kind) or (isinstance(wf_exec, dict) and wf_exec.get("kind") == kind)
    is_resume = bool(getattr(args, "resume", False))
    failed_reason = getattr(args, "agent_step_failed", None)
    if failed_reason is not None:
        if witness_has_verdict: return GateResult(ok=False, gate="review", summary="verdict-shopping-blocked:workflow-already-executed", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
        if not isinstance(agent_step, dict) or agent_step.get("kind") != kind: return GateResult(ok=False, gate="review", summary="no-pending-agent-step")
        raw_wf_v = state_mod.read_json_file(state_dir / "workflow-verdict.json")
        unprom_sha = str(raw_wf_v.get("resultSha256") or "") if (isinstance(raw_wf_v, dict) and raw_wf_v.get("nonce") == agent_step.get("nonce")) else ""
        _clear_step_files(state_dir)
        secrets = config_mod.load_secrets_env(ctx.main_project_root)
        clean_rsn = redact_secrets(str(failed_reason), secrets.values())[:200]
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {
            "kind": kind, "provider": "agy_opus", "model": str(agent_step.get("model") or ctx.config["review"]["agyOpusModel"]),
            "status": "insufficient_evidence", "durationMs": 0.0, "reason": clean_rsn, "unpromotedVerdictSha256": unprom_sha})
        raw_cid = os.environ.get("HARNESS_CONVERSATION_ID", "").strip()
        if raw_cid: state_mod.update_conv_state(ctx.main_project_root, raw_cid, lambda d: d.__setitem__("lastAgentStep", {"status": "failed", "reason": clean_rsn}))
        failed_list = list(rounds_state.get("failedProviders") or [])
        if "agy_opus" not in failed_list: failed_list.append("agy_opus")
        rounds_state["failedProviders"], rounds_state["pendingFallbackResume"] = failed_list, True
        rounds_state["pendingStepScope"] = {k: agent_step.get(k) for k in ("targets", "allowedFiles", "plan", "autoStamp")}
        _save_rounds_state(state_dir, kind, rounds_state)
        return GateResult(ok=True, gate="review", summary=f"kind={kind} agent-step-failed recorded=insufficient_evidence round={rounds_state.get('currentRound', 0)}", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
    lock_err = _check_mid_cycle_lock(args, ctx, kind, rounds_state, has_pending, cur_scope, is_resume)
    if lock_err is not None: return lock_err
    rec_file, rec_stdin, is_prepare = getattr(args, "record_file", None), bool(getattr(args, "record_stdin", False)), bool(getattr(args, "prepare", False))
    if (rec_file or rec_stdin) and witness_has_verdict:
        return GateResult(ok=False, gate="review", summary="verdict-shopping-blocked:workflow-already-executed", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
    if has_pending and not (is_resume or rec_file or rec_stdin):
        return GateResult(ok=False, gate="review", summary="pending-agent-step-use-resume", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --resume")
    if not is_resume:
        rounds_state.pop("pendingFallbackResume", None)
        rounds_state.pop("pendingStepScope", None)
    if rounds_state.get("circuitBreakerTripped") is True:
        cur_r, max_r = int(rounds_state.get("currentRound") or 0), int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])
        return GateResult(ok=False, gate="review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary=f"kind={kind} round={cur_r}/{max_r} circuit-breaker-tripped", next_cmd=f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds")
    cur_round, locked_provs = int(rounds_state.get("currentRound") or 0), list(rounds_state.get("providersLocked") or [])
    if not locked_provs:
        max_rounds = int(ctx.config["review"]["maxReviewRounds"])
        locked_provs = [{"provider": p, "model": _resolve_provider_model(p, kind, ctx.config)} for p in ctx.config["review"]["providers"]]
        rounds_state["maxRoundsLocked"], rounds_state["maxRoundsSource"], rounds_state["scopeLocked"] = max_rounds, source, cur_scope
    else:
        max_rounds = int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])
        if rounds_state.get("scopeLocked") is None: rounds_state["scopeLocked"] = cur_scope
    next_round, mode = cur_round + 1, ("full" if cur_round == 0 else "regression")
    if rec_file or rec_stdin:
        if rec_file:
            rp = _resolve_in_project_record_file(ctx, str(rec_file))
            if rp is None: return GateResult(ok=False, gate="review", summary=f"invalid-or-outside-project-record-file:{rec_file}")
            raw_rec = rp.read_text(encoding="utf-8", errors="replace")
        else: raw_rec = sys.stdin.read()
        v_obj, v_err = extract_verdict_from_text(raw_rec, coerce_fail=False)
        if v_obj is None: return GateResult(ok=False, gate="review", summary=f"invalid-recorded-verdict:{v_err}")
        _clear_step_files(state_dir)
        rounds_state["providersLocked"] = locked_provs
        secrets = config_mod.load_secrets_env(ctx.main_project_root)
        rec_p, rec_m = str(getattr(args, "provider", None) or "manual"), str(getattr(args, "model", None) or "manual-record")
        rev_head, rev_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
        return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, rec_p, rec_m, _scrub_verdict_secrets(v_obj, secrets.values()), rounds_state, auto_stamp, targets, rev_head, rev_sha, record_source="manual")
    failed_providers = set(rounds_state.get("failedProviders") or [])
    if is_resume:
        resume_cmd = f"python3 {ctx.cli_path} review --kind {kind} --resume"
        reset_cmd = f"python3 {ctx.cli_path} review --kind {kind} --reset-rounds"
        if wf_exec is not None:
            w_ok, w_err = _validate_witness_binding(kind, agent_step, wf_exec, next_round)
            if not w_ok: return GateResult(ok=False, gate="review", summary=w_err, next_cmd=reset_cmd)
            assert isinstance(agent_step, dict)
            rec_targets, rec_allowed = list(agent_step.get("targets") or []), list(agent_step.get("allowedFiles") or [])
            rec_plan, rec_auto = str(agent_step.get("plan") or ""), bool(agent_step.get("autoStamp"))
            if (targets and sorted(targets) != sorted(rec_targets)) or (allowed_files and sorted(allowed_files) != sorted(rec_allowed)) or (plan_rel and plan_rel != rec_plan) or (auto_stamp and not rec_auto):
                return GateResult(ok=False, gate="review", summary="scope-changed-on-resume", next_cmd=resume_cmd)
            targets, allowed_files, plan_rel, auto_stamp = rec_targets, rec_allowed, rec_plan, rec_auto
            existing_pack = state_dir / "review-context-pack.md"
            cur_head, cur_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
            pack_ok = existing_pack.is_file() and state_mod.sha256_bytes(existing_pack.read_bytes()) == agent_step.get("packSha256")
            tree_ok = True if kind == "spec-plan" else (not has_dirty_code_tree(ctx.workspace) and cur_head == agent_step.get("headOid") and cur_sha == agent_step.get("codeTreeSha"))
            if not (pack_ok and tree_ok):
                return GateResult(ok=False, gate="review", summary="code-or-pack-drifted-during-agent-step:use-reset-rounds", next_cmd=reset_cmd)
            agy_model = str(agent_step.get("model") or _resolve_provider_model("agy_opus", kind, ctx.config))
            if wf_exec.get("verdict") == "insufficient_evidence" or wf_exec.get("status") == "insufficient_evidence" or wf_exec.get("error"):
                _clear_step_files(state_dir)
                failed_providers.add("agy_opus")
                state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "agy_opus", "model": agy_model, "status": "insufficient_evidence", "durationMs": 0.0})
            else:
                raw_v = wf_exec.get("verdict")
                v_obj, _ = validate_verdict_dict(raw_v, strict_schema=True)
                if v_obj is None: v_obj = _coerce_fail_verdict(raw_v)
                if v_obj is None:
                    _clear_step_files(state_dir)
                    failed_providers.add("agy_opus")
                    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "agy_opus", "model": agy_model, "status": "insufficient_evidence", "durationMs": 0.0})
                else:
                    _clear_step_files(state_dir)
                    raw_cid_ok = os.environ.get("HARNESS_CONVERSATION_ID", "").strip()
                    if raw_cid_ok: state_mod.update_conv_state(ctx.main_project_root, raw_cid_ok, lambda d: d.__setitem__("lastAgentStep", None))
                    secrets = config_mod.load_secrets_env(ctx.main_project_root)
                    state_mod.append_metric(ctx.main_project_root, "provider_attempt", {"kind": kind, "provider": "agy_opus", "model": agy_model, "status": "ok", "durationMs": 0.0})
                    rounds_state["providersLocked"] = locked_provs
                    rounds_state.pop("pendingFallbackResume", None)
                    rounds_state.pop("pendingStepScope", None)
                    return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "agy_opus", agy_model, _scrub_verdict_secrets(v_obj, secrets.values()), rounds_state, auto_stamp, targets, str(agent_step.get("headOid") or cur_head), str(agent_step.get("codeTreeSha") or cur_sha))
        elif rounds_state.get("pendingFallbackResume"):
            saved_sc = rounds_state.get("pendingStepScope")
            if isinstance(saved_sc, dict):
                rec_targets, rec_allowed = list(saved_sc.get("targets") or []), list(saved_sc.get("allowedFiles") or [])
                rec_plan, rec_auto = str(saved_sc.get("plan") or ""), bool(saved_sc.get("autoStamp"))
                if (targets and sorted(targets) != sorted(rec_targets)) or (allowed_files and sorted(allowed_files) != sorted(rec_allowed)) or (plan_rel and plan_rel != rec_plan) or (auto_stamp and not rec_auto):
                    return GateResult(ok=False, gate="review", summary="scope-changed-on-resume", next_cmd=resume_cmd)
                targets, allowed_files, plan_rel, auto_stamp = rec_targets, rec_allowed, rec_plan, rec_auto
            rounds_state.pop("pendingStepScope", None)
            rounds_state.pop("pendingFallbackResume", None)
            failed_providers.add("agy_opus")
        else: return GateResult(ok=False, gate="review", summary="missing-witnessed-workflow-executed")
    if kind in ("pre-pr", "tdd") and not is_prepare and has_dirty_code_tree(ctx.workspace):
        return GateResult(ok=False, gate="review", summary="dirty-working-tree:commit-or-stash-changes-first")
    rev_head, rev_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    pack_path = build_review_context_pack(
        ctx, kind=kind, round_num=next_round, max_rounds=max_rounds, mode=mode,
        open_findings=rounds_state.get("openFindings") or [], prev_head_oid=str(rounds_state.get("lastRoundHeadOid") or ""),
        targets=targets, plan_rel=plan_rel, allowed_files=allowed_files)
    if is_prepare:
        return GateResult(ok=True, gate="review", summary=f"prepared kind={kind} round={next_round}/{max_rounds} mode={mode} pack={pack_path.name}", data={"kind": kind, "round": next_round, "maxRounds": max_rounds, "mode": mode, "packPath": str(pack_path)})
    raw_cid = os.environ.get("HARNESS_CONVERSATION_ID", "").strip()
    readiness = config_mod.provider_readiness(ctx.main_project_root, ctx.config, conv_id=state_mod.sanitize_conv_id(raw_cid) if raw_cid else "")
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
            script_path, step_meta = _generate_agy_opus_workflow(ctx, kind, next_round, max_rounds, mode, pack_path, model, targets, allowed_files, plan_rel, auto_stamp, head_oid=rev_head, code_sha=rev_sha)
            return GateResult(
                ok=False, gate="review", exit_code=EXIT_AGENT_STEP_REQUIRED, status="AGENT_STEP_REQUIRED",
                summary=f"kind={kind} round={next_round}/{max_rounds} provider=agy_opus run_workflow={script_path}",
                next_cmd=f"run_workflow(ScriptPath='{script_path}') then python3 {ctx.cli_path} review --kind {kind} --resume",
                data={"agentStep": step_meta, "packPath": str(pack_path)})
        if prov == "claude_cli":
            if not p_ready.get("ready") or not p_ready.get("binary"):
                attempts.append({"provider": "claude_cli", "model": model, "status": "unavailable", "reason": str(p_ready.get("reason") or "not_ready")})
                continue
            v_obj, att = _invoke_claude_cli(ctx, kind, mode, next_round, max_rounds, model, pack_path, str(p_ready["binary"]))
            attempts.append(att)
            if v_obj is not None:
                rounds_state["providersLocked"] = locked_provs
                return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "claude_cli", model, v_obj, rounds_state, auto_stamp, targets, rev_head, rev_sha)
        elif prov == "openrouter":
            if not p_ready.get("ready"):
                attempts.append({"provider": "openrouter", "model": model, "status": "unavailable", "reason": str(p_ready.get("reason") or "not_ready")})
                continue
            v_obj, att = _invoke_openrouter(ctx, kind, mode, next_round, max_rounds, model, pack_path)
            attempts.append(att)
            if v_obj is not None:
                rounds_state["providersLocked"] = locked_provs
                return _finalize_round_verdict(ctx, kind, next_round, max_rounds, mode, "openrouter", model, v_obj, rounds_state, auto_stamp, targets, rev_head, rev_sha)
    if cur_round == 0: rounds_state["providersLocked"], rounds_state["scopeLocked"] = [], None
    rounds_state["failedProviders"] = []
    _save_rounds_state(state_dir, kind, rounds_state)
    reasons = "; ".join(f"{a['provider']}:{a.get('reason', a['status'])}" for a in attempts) or "no_providers"
    return GateResult(
        ok=False, gate="review", exit_code=EXIT_PROVIDER_UNAVAILABLE, status="PROVIDER_UNAVAILABLE",
        summary=f"kind={kind} round={cur_round}/{max_rounds} providers-unavailable ({reasons})",
        data={"kind": kind, "currentRound": cur_round, "maxRounds": max_rounds, "attempts": attempts})
def cmd_pr_review(args: Any, ctx: HarnessContext) -> GateResult:
    """Record or override Pre-PR review stamp (guarded at runtime by PreToolUse force_ask user approval; no --round flag)."""
    state_dir = ctx.branch_state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    with state_mod.locked_state_file(state_dir, "review-cycle"): return _cmd_pr_review_locked(args, ctx, state_dir)
def _cmd_pr_review_locked(args: Any, ctx: HarnessContext, state_dir: Path) -> GateResult:
    verdict = str(getattr(args, "verdict", "") or "").strip()
    crit, imp = getattr(args, "critical", None), getattr(args, "important", None)
    provider, model = str(getattr(args, "provider", "") or "").strip(), str(getattr(args, "model", "") or "").strip()
    override, reason = bool(getattr(args, "circuit_breaker_override", False)), str(getattr(args, "reason", "") or "").strip()
    if verdict not in ("PASS", "FAIL"): return GateResult(ok=False, gate="pr-review", summary=f"invalid-verdict:{verdict}")
    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in (crit, imp)): return GateResult(ok=False, gate="pr-review", summary="invalid-finding-counts")
    if provider not in REVIEW_PROVIDERS or not model or model.startswith("-"): return GateResult(ok=False, gate="pr-review", summary="invalid-provider-or-model")
    if override and (verdict != "PASS" or not reason): return GateResult(ok=False, gate="pr-review", summary="circuit-breaker-override-requires-pass-and-reason")
    if verdict == "PASS" and not override and (crit != 0 or imp != 0): return GateResult(ok=False, gate="pr-review", summary="pass-requires-zero-findings")
    if isinstance(state_mod.read_json_file(state_dir / "agent-step.json"), dict) or isinstance(state_mod.read_json_file(state_dir / "workflow-executed.json"), dict):
        return GateResult(ok=False, gate="pr-review", summary="pending-agent-step-use-resume", next_cmd=f"python3 {ctx.cli_path} review --kind pre-pr --resume")
    head_oid, code_sha = state_mod.get_head_oid(ctx.workspace), state_mod.compute_code_tree_sha(ctx.workspace)
    if verdict == "PASS" and ("UNBORN" in (head_oid, code_sha) or has_dirty_code_tree(ctx.workspace)):
        return GateResult(ok=False, gate="pr-review", summary="unborn-head-or-dirty-working-tree")
    source = _determine_max_rounds_source(args)
    rounds_state, load_err = _load_rounds_state(state_dir, "pre-pr", ctx.config, source=source)
    if rounds_state is None: return GateResult(ok=False, gate="pr-review", summary=load_err)
    is_tripped = rounds_state.get("circuitBreakerTripped") is True
    if override and not is_tripped: return GateResult(ok=False, gate="pr-review", summary="circuit-breaker-override-requires-tripped-breaker")
    if is_tripped:
        if verdict == "PASS" and not (override and reason):
            return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary="circuit-breaker-tripped:override-and-reason-required")
        if verdict == "FAIL":
            return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER, status="CIRCUIT_BREAKER", summary="circuit-breaker-already-tripped")
    locked_provs, cur_round = list(rounds_state.get("providersLocked") or []), int(rounds_state.get("currentRound") or 0)
    eff_source = str(rounds_state.get("maxRoundsSource") or source) if locked_provs else source
    if locked_provs and cur_round >= 1:
        if not any(p.get("provider") == provider and p.get("model") == model for p in locked_provs if isinstance(p, dict)):
            return GateResult(ok=False, gate="pr-review", summary="providers-locked-mid-cycle")
        req_max = getattr(args, "max_rounds", None)
        if req_max is not None and int(req_max) != int(rounds_state.get("maxRoundsLocked") or 0):
            return GateResult(ok=False, gate="pr-review", summary="max-rounds-locked-mid-cycle")
    if not locked_provs:
        req_max = getattr(args, "max_rounds", None)
        max_rounds = int(req_max) if req_max is not None else int(ctx.config["review"]["maxReviewRounds"])
        if max_rounds < 1 or max_rounds > 5: return GateResult(ok=False, gate="pr-review", summary=f"invalid-max-rounds:{max_rounds}")
        # Lock the full configured provider chain so a manual pr-review FAIL never downgrades later review rounds.
        locked_provs = [{"provider": p, "model": _resolve_provider_model(p, "pre-pr", ctx.config)} for p in ctx.config["review"]["providers"]]
    else: max_rounds = int(rounds_state.get("maxRoundsLocked") or ctx.config["review"]["maxReviewRounds"])
    round_num = cur_round if (override and is_tripped) else (cur_round + 1)
    if verdict == "PASS":
        stamp = _write_pr_review_stamp(ctx, "PASS", int(crit), int(imp), provider, model, head_oid=head_oid, code_sha=code_sha, override=override, reason=reason, record_source="manual")
        cycle_idx = int(rounds_state.get("archivedCycles") or 0) + 1
        state_mod.append_metric(ctx.main_project_root, "pre_pr_catch", {"branch": ctx.branch, "round": max(1, round_num), "criticalCount": int(crit), "importantCount": int(imp)})
        state_mod.append_metric(ctx.main_project_root, "provider_attempt", {
            "kind": "pre-pr", "provider": provider, "model": model, "status": "cycle_passed",
            "durationMs": 0.0, "completedRounds": max(1, round_num), "cycleIndex": cycle_idx, "recordSource": "manual"})
        reset_st = _fresh_rounds_state("pre-pr", ctx.config, source=eff_source, archived_cycles=cycle_idx)
        reset_st["lastRoundHeadOid"], reset_st["lastRoundCodeTreeSha"] = head_oid, code_sha
        _save_rounds_state(state_dir, "pre-pr", reset_st)
        return GateResult(ok=True, gate="pr-review", summary=f"verdict=PASS provider={provider} override={override}", data=stamp)
    _revoke_pr_review_stamp_if_present(state_dir)
    tripped = round_num >= max_rounds
    eff_scope = rounds_state.get("scopeLocked") if isinstance(rounds_state.get("scopeLocked"), dict) else {"targets": [], "allowedFiles": [], "plan": ""}
    _save_rounds_state(state_dir, "pre-pr", {
        **rounds_state, "currentRound": round_num, "maxRoundsLocked": max_rounds, "maxRoundsSource": eff_source,
        "providersLocked": locked_provs, "scopeLocked": eff_scope, "circuitBreakerTripped": tripped,
        "lastRoundHeadOid": head_oid, "lastRoundCodeTreeSha": code_sha})
    return GateResult(ok=False, gate="pr-review", exit_code=EXIT_CIRCUIT_BREAKER if tripped else EXIT_FAIL, status="CIRCUIT_BREAKER" if tripped else "FAIL", summary=f"verdict=FAIL round={round_num}/{max_rounds} critical={crit} important={imp}")
