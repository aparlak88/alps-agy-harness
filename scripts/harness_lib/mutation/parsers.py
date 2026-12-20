"""Output parsers, weighted mutant score calculators, and compact survivor formatter for 7 languages."""
from __future__ import annotations

import json, re  # noqa: E401
from typing import Any, Optional, Sequence
import xml.etree.ElementTree as ET

_GO_MUTESTING_RE = re.compile(r'^(PASS|FAIL|TIMEOUT)\s+"([^"]+)"(?:\s+\(([^)]+)\))?')
_GO_HUNK_RE = re.compile(r"^@@\s+-(\d+)")
_GO_TMP_PREFIX_RE = re.compile(r"^/tmp/go-mutesting-[^/]+/")


def _new_file_bucket() -> dict[str, Any]:
    return {"killed": 0, "timeout": 0, "survived": 0, "noCoverage": 0, "survivedMutants": []}


def _weighted_score(killed: int, timeout: int, survived_count: int) -> Optional[float]:
    total = killed + timeout + survived_count
    if total <= 0:
        return None
    val = round(100.0 * (killed + timeout) / total, 2)
    return int(val) if val == int(val) else val


def _result(
    tool: str, killed: int, survived: list[dict[str, Any]], timeout: int,
    allow_empty: bool = False, per_file: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    score = _weighted_score(killed, timeout, len(survived))
    if score is None:
        if allow_empty:
            out: dict[str, Any] = {"no_mutants": True, "score": None, "killed": 0, "survived": [], "timeout": 0, "tool": tool, "mode": "tool"}
            if per_file is not None:
                out["per_file"] = per_file
            return out
        return {"error": "report contains no mutants", "tool": tool}
    out = {"score": score, "killed": killed, "survived": survived, "timeout": timeout, "tool": tool, "mode": "tool"}
    if per_file is not None:
        out["per_file"] = per_file
    return out


def parse_stryker(text: str) -> dict[str, Any]:
    """Parse Stryker JSON mutation report (TS/JS, .NET Stryker, and Swift Muter --format stryker)."""
    try:
        data = json.loads(text)
        files = data["files"]
        killed = timeout = bad_statuses = 0
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        for fname, fdata in files.items():
            pf = per_file.setdefault(fname, _new_file_bucket())
            for m in fdata.get("mutants", []):
                st = m.get("status")
                if st == "Killed":
                    killed += 1
                    pf["killed"] += 1
                elif st == "Timeout":
                    timeout += 1
                    pf["timeout"] += 1
                elif st in ("Survived", "NoCoverage"):
                    line_no = int(((m.get("location") or {}).get("start") or {}).get("line") or 0)
                    mut_name = str(m.get("mutatorName") or "unknown")
                    survived.append({"file": fname, "line": line_no, "mutator": mut_name})
                    pf["survived"] += 1
                    entry: dict[str, Any] = {"line": line_no, "mutator": mut_name}
                    if st == "NoCoverage":
                        pf["noCoverage"] += 1
                        entry["noCoverage"] = True
                    pf["survivedMutants"].append(entry)
                elif st not in ("CompileError", "Ignored"):
                    bad_statuses += 1
        return _result("stryker", killed, survived, timeout, allow_empty=(bad_statuses == 0), per_file=per_file)
    except Exception as exc:
        return {"error": f"malformed stryker report: {exc}", "tool": "stryker"}


def _normalize_py_module(cf_norm: str) -> str:
    mod = cf_norm.rsplit(".", 1)[0].replace("/", ".")
    if mod.startswith("src."):
        mod = mod[4:]
    if mod.endswith(".__init__"):
        mod = mod[:-9]
    return mod


def _matches_changed_files(candidate: str, changed_files: Optional[Sequence[str]]) -> bool:
    if changed_files is None:
        return True
    cand = str(candidate or "").replace("\\", "/").strip()
    if not cand:
        return False
    cand_norm = cand.lstrip("./")
    cand_parts = cand.split(".")
    cand_mod = ".".join(cand_parts[:-1] if len(cand_parts) >= 2 else cand_parts)
    for cf in changed_files:
        cf_norm = str(cf).replace("\\", "/").lstrip("./")
        if not cf_norm:
            continue
        cf_base = cf_norm.rsplit("/", 1)[-1]
        cf_stem = cf_base.rsplit(".", 1)[0]
        cf_mod_raw = cf_norm.rsplit(".", 1)[0].replace("/", ".")
        cf_mod_py = _normalize_py_module(cf_norm)
        if cand_norm == cf_norm or cand_norm.endswith("/" + cf_norm) or cf_norm.endswith("/" + cand_norm):
            return True
        if "/" not in cand:
            if ("." in cand and cand == cf_base) or cand in (cf_mod_raw, cf_mod_py) or cand_mod in (cf_mod_raw, cf_mod_py):
                return True
            if len(cand_parts) == 1 and "/" not in cf_norm and cand == cf_stem:
                return True
    return False


def parse_pit(text: str, changed_files: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """Parse Kotlin/Java PIT XML mutations.xml report."""
    try:
        root = ET.fromstring(text)
        if root.tag != "mutations":
            raise ValueError(f"root element is {root.tag}")
        killed = timeout = bad_statuses = 0
        filtered_same_basename = False
        changed_basenames = {str(cf).replace("\\", "/").rsplit("/", 1)[-1] for cf in (changed_files or [])}
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        for m in root.findall("mutation"):
            src = m.findtext("sourceFile", "")
            mut_cls = (m.findtext("mutatedClass", "") or "").split("$", 1)[0]
            pit_cand = f"{mut_cls.rsplit('.', 1)[0].replace('.', '/')}/{src}" if (mut_cls and "." in mut_cls and src) else src
            if not _matches_changed_files(pit_cand, changed_files):
                if src and src in changed_basenames:
                    filtered_same_basename = True
                continue
            pf = per_file.setdefault(pit_cand or src, _new_file_bucket())
            st = (m.get("status") or "").upper()
            if st == "KILLED":
                killed += 1
                pf["killed"] += 1
            elif st == "TIMED_OUT":
                timeout += 1
                pf["timeout"] += 1
            elif st in ("SURVIVED", "NO_COVERAGE"):
                line_no = int(m.findtext("lineNumber", "0") or 0)
                mut_name = (m.findtext("mutator", "") or "unknown").split(".")[-1]
                survived.append({"file": src, "line": line_no, "mutator": mut_name})
                pf["survived"] += 1
                if st == "NO_COVERAGE":
                    pf["noCoverage"] += 1
                pf["survivedMutants"].append({"line": line_no, "mutator": mut_name})
            elif st != "NON_VIABLE":
                bad_statuses += 1
        return _result("pit", killed, survived, timeout, allow_empty=(bad_statuses == 0 and not filtered_same_basename), per_file=per_file)
    except Exception as exc:
        return {"error": f"malformed pit report: {exc}", "tool": "pit"}


def parse_muter(text: str) -> dict[str, Any]:
    """Parse Swift Muter native JSON report."""
    try:
        data = json.loads(text)
        killed = timeout = bad_outcomes = 0
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        for fr in data["fileReports"]:
            for op in fr.get("appliedMutationOperators", []):
                outcome = op.get("testSuiteOutcome")
                mp = op.get("mutationPoint", {})
                fpath = str(mp.get("filePath") or fr.get("fileName") or "")
                pf = per_file.setdefault(fpath, _new_file_bucket())
                if outcome in ("failed", "killed"):
                    killed += 1
                    pf["killed"] += 1
                elif outcome == "passed":
                    line_no = int((mp.get("position") or {}).get("line") or 0)
                    mut_name = str(mp.get("mutationOperatorId") or op.get("mutationOperatorId") or "unknown")
                    survived.append({"file": fpath, "line": line_no, "mutator": mut_name})
                    pf["survived"] += 1
                    pf["survivedMutants"].append({"line": line_no, "mutator": mut_name})
                elif outcome in ("runtimeError", "timeout"):
                    timeout += 1
                    pf["timeout"] += 1
                elif outcome != "buildError":
                    bad_outcomes += 1
        return _result("muter", killed, survived, timeout, allow_empty=(bad_outcomes == 0), per_file=per_file)
    except Exception as exc:
        return {"error": f"malformed muter report: {exc}", "tool": "muter"}


def _parse_mutmut_text(text: str, changed_files: Optional[Sequence[str]] = None) -> dict[str, Any]:
    killed = timeout = 0
    survived: list[dict[str, Any]] = []
    per_file: dict[str, dict[str, Any]] = {}
    section: Optional[str] = None
    saw_header = saw_mutant = False
    v3_re = re.compile(r"^([\w.\-/]+):\s*(killed|survived|timeout|suspicious|no tests)\s*$", re.IGNORECASE)
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m3 = v3_re.match(line)
        if m3:
            saw_mutant = True
            name, st = m3.group(1), m3.group(2).lower()
            if not _matches_changed_files(name, changed_files):
                continue
            f_key = name.rsplit(".", 1)[0].replace(".", "/") + ".py" if "." in name else name
            pf = per_file.setdefault(f_key, _new_file_bucket())
            if st == "killed":
                killed += 1
                pf["killed"] += 1
            elif st == "timeout":
                timeout += 1
                pf["timeout"] += 1
            else:
                survived.append({"file": name.split(".")[0], "line": 0, "mutator": name})
                pf["survived"] += 1
                pf["survivedMutants"].append({"line": 0, "mutator": name})
            continue
        low = line.lower()
        if low.startswith(("survived", "suspicious", "no tests")):
            section, saw_header = "survived", True
        elif low.startswith("killed"):
            section, saw_header = "killed", True
        elif low.startswith("timeout"):
            section, saw_header = "timeout", True
        elif low.startswith("to apply") or low == "0/0" or "0 mutants" in low:
            saw_header = True
        elif not low.startswith("----") and section in ("survived", "killed", "timeout") and ":" in line:
            saw_mutant = True
            fname_raw, ids_part = line.split(":", 1)
            fname = fname_raw.strip()
            if not _matches_changed_files(fname, changed_files):
                continue
            pf = per_file.setdefault(fname, _new_file_bucket())
            for tok in [t.strip() for t in ids_part.split(",") if t.strip()]:
                if section == "killed":
                    killed += 1
                    pf["killed"] += 1
                elif section == "timeout":
                    timeout += 1
                    pf["timeout"] += 1
                else:
                    survived.append({"file": fname, "line": 0, "mutator": f"mutmut#{tok}"})
                    pf["survived"] += 1
                    pf["survivedMutants"].append({"line": 0, "mutator": f"mutmut#{tok}"})
    return _result("mutmut", killed, survived, timeout, allow_empty=(saw_header and not saw_mutant), per_file=per_file)


def parse_mutmut(text: str, changed_files: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """Parse Python mutmut report (v2/v3 text output or JSON format)."""
    try:
        stripped = text.strip() if isinstance(text, str) else ""
        if stripped and not stripped.startswith("{"):
            return _parse_mutmut_text(stripped, changed_files=changed_files)
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("expected JSON object")
        killed = timeout = 0
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        if "mutants" in data:
            for m in data["mutants"]:
                mfile = str(m.get("file") or m.get("filename") or "")
                if not _matches_changed_files(mfile, changed_files):
                    continue
                pf = per_file.setdefault(mfile, _new_file_bucket())
                st = str(m.get("status") or "").lower()
                if st == "killed":
                    killed += 1
                    pf["killed"] += 1
                elif st == "timeout":
                    timeout += 1
                    pf["timeout"] += 1
                elif st in ("survived", "suspicious"):
                    lno = int(m.get("line") or m.get("line_number") or 0)
                    mname = str(m.get("mutator") or m.get("name") or "unknown")
                    survived.append({"file": mfile, "line": lno, "mutator": mname})
                    pf["survived"] += 1
                    pf["survivedMutants"].append({"line": lno, "mutator": mname})
            return _result("mutmut", killed, survived, timeout, per_file=per_file)
        if any(k in data for k in ("killed", "survived", "timeout")):
            k_raw, t_raw = data.get("killed", 0), data.get("timeout", 0)
            killed = len(k_raw) if isinstance(k_raw, list) else int(k_raw)
            timeout = len(t_raw) if isinstance(t_raw, list) else int(t_raw)
            for s in data.get("survived", []) or []:
                sd = s if isinstance(s, dict) else {"mutator": str(s)}
                survived.append({"file": str(sd.get("file") or sd.get("filename") or ""), "line": int(sd.get("line") or sd.get("line_number") or 0), "mutator": str(sd.get("mutator") or sd.get("name") or "unknown")})
            return _result("mutmut", killed, survived, timeout)
        raise ValueError("missing mutants/killed/survived keys")
    except Exception as exc:
        return {"error": f"malformed mutmut report: {exc}", "tool": "mutmut"}


def parse_go_mutesting(text: str) -> dict[str, Any]:
    """Parse Go go-mutesting text output."""
    try:
        if not isinstance(text, str):
            raise ValueError("expected text")
        killed = timeout = 0
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        last_fail: Optional[tuple[dict[str, Any], dict[str, Any]]] = None
        for raw in text.splitlines():
            s = raw.strip()
            m = _GO_MUTESTING_RE.match(s)
            if m:
                last_fail = None
                st, target, mutator = m.group(1), m.group(2), m.group(3)
                fpath = _GO_TMP_PREFIX_RE.sub("", target)
                line_no = 0
                if ":" in fpath:
                    bp, maybe_ln = fpath.rsplit(":", 1)
                    if maybe_ln.isdigit():
                        fpath, line_no = bp, int(maybe_ln)
                elif re.search(r"\.\d+$", fpath):
                    fpath = re.sub(r"\.\d+$", "", fpath)
                pf = per_file.setdefault(fpath, _new_file_bucket())
                if st == "PASS":
                    killed += 1
                    pf["killed"] += 1
                elif st == "TIMEOUT":
                    timeout += 1
                    pf["timeout"] += 1
                elif st == "FAIL":
                    entry = {"file": fpath, "line": line_no, "mutator": mutator or "go-mutesting"}
                    pf_entry = {"line": line_no, "mutator": entry["mutator"]}
                    survived.append(entry)
                    pf["survived"] += 1
                    pf["survivedMutants"].append(pf_entry)
                    last_fail = (entry, pf_entry)
                continue
            if last_fail is not None and last_fail[0]["line"] == 0:
                hm = _GO_HUNK_RE.match(s)
                if hm:
                    last_fail[0]["line"] = last_fail[1]["line"] = int(hm.group(1))
        return _result("go-mutesting", killed, survived, timeout, allow_empty=bool(re.search(r"total is 0\b", text)), per_file=per_file)
    except Exception as exc:
        return {"error": f"malformed go-mutesting report: {exc}", "tool": "go-mutesting"}


def parse_cargo_mutants(text: str) -> dict[str, Any]:
    """Parse Rust cargo-mutants outcomes.json report."""
    try:
        data = json.loads(text)
        if not isinstance(data, dict) or not isinstance(data.get("outcomes"), list):
            raise ValueError("expected object with outcomes list")
        killed = timeout = bad_outcomes = 0
        survived: list[dict[str, Any]] = []
        per_file: dict[str, dict[str, Any]] = {}
        for oc in data["outcomes"]:
            if not isinstance(oc, dict):
                raise ValueError("outcome entry must be an object")
            scen = oc.get("scenario")
            if scen == "Baseline":
                continue
            mut = scen.get("Mutant") if isinstance(scen, dict) else None
            if not isinstance(mut, dict):
                continue
            fpath = str(mut.get("file") or "")
            pf = per_file.setdefault(fpath, _new_file_bucket())
            summary = str(oc.get("summary") or "")
            if summary == "CaughtMutant":
                killed += 1
                pf["killed"] += 1
            elif summary == "Timeout":
                timeout += 1
                pf["timeout"] += 1
            elif summary == "MissedMutant":
                lno = int(((mut.get("span") or {}).get("start") or {}).get("line") or 0)
                mname = str(mut.get("genre") or mut.get("replacement") or "unknown")
                survived.append({"file": fpath, "line": lno, "mutator": mname})
                pf["survived"] += 1
                pf["survivedMutants"].append({"line": lno, "mutator": mname})
            elif summary != "Unviable":
                bad_outcomes += 1
        return _result("cargo-mutants", killed, survived, timeout, allow_empty=(bad_outcomes == 0), per_file=per_file)
    except Exception as exc:
        return {"error": f"malformed cargo-mutants report: {exc}", "tool": "cargo-mutants"}


def parse_llm(text_or_obj: Any) -> dict[str, Any]:
    """Parse agent-supplied LLM fallback mutation report (>= 5 total mutants required)."""
    try:
        data = json.loads(text_or_obj) if isinstance(text_or_obj, str) else text_or_obj
        if not isinstance(data, dict):
            raise ValueError("expected JSON object")
        k_raw = data["killed"]
        if isinstance(k_raw, bool):
            raise ValueError("killed must be integer or list")
        killed = len(k_raw) if isinstance(k_raw, list) else int(k_raw)
        if killed < 0:
            return {"error": "llm report killed count must be >= 0", "tool": "llm"}
        raw_survived = data.get("survived", [])
        if not isinstance(raw_survived, list):
            raise ValueError("survived must be a list")
        survived = [
            {"file": str((s if isinstance(s, dict) else {}).get("file", "")), "line": int((s if isinstance(s, dict) else {}).get("line", 0)), "mutator": str((s if isinstance(s, dict) else {"mutator": str(s)}).get("mutator", "llm"))}
            for s in raw_survived
        ]
        total = killed + len(survived)
        if 0 < total < 5:
            return {"error": f"llm report requires at least 5 mutants (got {total})", "tool": "llm"}
        res = _result("llm", killed, survived, 0)
        if "score" in res:
            res["mode"] = "llm"
        return res
    except Exception as exc:
        return {"error": f"malformed llm report: {exc}", "tool": "llm"}


PARSERS = {
    "stryker": parse_stryker, "pit": parse_pit, "muter": parse_muter,
    "mutmut": parse_mutmut, "go-mutesting": parse_go_mutesting, "cargo-mutants": parse_cargo_mutants,
}


def parse_report(name: str, text: str, changed_files: Optional[Sequence[str]] = None) -> dict[str, Any]:
    """Dispatch report text to one of the 6 registered tool parsers."""
    fn = PARSERS.get(name)
    if fn is None:
        return {"error": f"unknown parser: {name}", "tool": name}
    if changed_files is not None and name in ("pit", "mutmut"):
        return fn(text, changed_files=changed_files)
    return fn(text)


def _match_report_file(name: str, candidates: Sequence[str]) -> Optional[str]:
    norm = name.replace("\\", "/").lstrip("./")
    hits = [c for c in candidates if c == norm or c.endswith("/" + norm) or norm.endswith("/" + c)]
    return hits[0] if len(hits) == 1 else None


def build_entries(
    parsed: dict[str, Any], files: Sequence[str], group: Optional[str] = None, project: Optional[str] = None,
) -> Optional[list[dict[str, Any]]]:
    """Convert parser per-file buckets into schemaVersion-2 workspace-relative fileResults."""
    pf = parsed.get("per_file")
    if pf is None and parsed.get("no_mutants"):
        pf = {}
    if pf is None:
        return None

    def _zero(flist: Sequence[str]) -> dict[str, Any]:
        e: dict[str, Any] = {"files": list(flist), "killed": 0, "timeout": 0, "survived": 0, "noCoverage": 0, "survivedMutants": []}
        if group is not None:
            e["group"] = group
        if project is not None:
            e["project"] = project
        return e

    def _absorb(dst: dict[str, Any], src: dict[str, Any], label: str) -> None:
        for k in ("killed", "timeout", "survived", "noCoverage"):
            dst[k] += int(src.get(k, 0))
        for m in src.get("survivedMutants", []):
            dst["survivedMutants"].append(dict(m, file=label))

    if len(files) == 1:
        single = _zero(files)
        for counts in pf.values():
            _absorb(single, counts, files[0])
        return [single]

    per = {f: _zero([f]) for f in files}
    loose = _zero(files)
    for rname, counts in pf.items():
        matched = _match_report_file(rname, files)
        _absorb(per[matched] if matched else loose, counts, matched or rname.replace("\\", "/").lstrip("./"))
    if loose["killed"] or loose["timeout"] or loose["survived"]:
        agg = _zero(files)
        for e in [*per.values(), loose]:
            for k in ("killed", "timeout", "survived", "noCoverage"):
                agg[k] += e[k]
            agg["survivedMutants"].extend(e["survivedMutants"])
        return [agg]
    return [per[f] for f in files]


def merge_entries(entries: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute weighted mutation score across per-file result entries."""
    killed = sum(int(e.get("killed", 0)) for e in entries)
    timeout = sum(int(e.get("timeout", 0)) for e in entries)
    survived_count = sum(int(e.get("survived", 0)) for e in entries)
    survived: list[dict[str, Any]] = []
    for e in entries:
        for m in e.get("survivedMutants", []):
            survived.append(dict(m, group=e["group"]) if e.get("group") else dict(m))
    total = killed + timeout + survived_count
    return {"killed": killed, "timeout": timeout, "survived": survived, "total": total, "score": _weighted_score(killed, timeout, survived_count)}


def merge_groups(group_results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Compute weighted mutation score across executed/carried project groups."""
    killed = timeout = 0
    survived: list[dict[str, Any]] = []
    for g in group_results:
        if g.get("status") != "ok":
            continue
        killed += int(g.get("killed", 0))
        timeout += int(g.get("timeout", 0))
        for s in g.get("survived", []):
            survived.append(dict(s, group=g["name"]))
    total = killed + timeout + len(survived)
    return {"killed": killed, "timeout": timeout, "survived": survived, "total": total, "score": _weighted_score(killed, timeout, len(survived))}


def entries_as_group_results(entries: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    by: dict[str, dict[str, Any]] = {}
    for e in entries:
        gname = str(e.get("group") or "default")
        g = by.setdefault(gname, {"name": gname, "status": "ok", "killed": 0, "timeout": 0, "survived": []})
        g["killed"] += int(e.get("killed", 0))
        g["timeout"] += int(e.get("timeout", 0))
        g["survived"].extend(dict(m) for m in e.get("survivedMutants", []))
    return list(by.values())


def carried_group_summaries(entries: Sequence[dict[str, Any]], skip: Sequence[str] = ()) -> list[dict[str, Any]]:
    by: dict[str, list[dict[str, Any]]] = {}
    for e in entries:
        if e.get("group") and e["group"] not in skip:
            by.setdefault(str(e["group"]), []).append(e)
    out: list[dict[str, Any]] = []
    for name, ents in sorted(by.items()):
        m = merge_entries(ents)
        out.append({
            "name": name, "status": "carried", "reason": "carried from previous approval",
            "durationSec": 0, "killed": m["killed"], "timeout": m["timeout"],
            "survived": len(m["survived"]), "score": m["score"],
            "carriedFiles": sorted({f for e in ents for f in e.get("files", [])}),
        })
    return out


def format_survivor_table(survived: Sequence[dict[str, Any]], limit: int = 15) -> list[str]:
    """Render compact first-N survived mutant lines for single-turn agent diagnosis."""
    if not survived:
        return []
    shown = list(survived[: max(1, limit)])
    lines = [f"survived_mutants ({len(shown)}/{len(survived)} shown):"]
    for idx, item in enumerate(shown, 1):
        loc = f"{item.get('file') or '<unknown>'}:{item.get('line', 0)}"
        grp = f" [{item['group']}]" if item.get("group") else ""
        lines.append(f"  {idx}. {loc} ({item.get('mutator') or 'unknown'}){grp}")
    if len(survived) > len(shown):
        lines.append(f"  ... +{len(survived) - len(shown)} more survived mutant(s)")
    return lines
