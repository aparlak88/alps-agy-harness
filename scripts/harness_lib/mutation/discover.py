"""Language profile discovery, .NET project group planner, and schemaVersion-2 git drift classifier."""
from __future__ import annotations

import glob, hashlib, json, os, re  # noqa: E401
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from harness_lib import normalize_rel_path, state as state_mod

PROFILES_PATH = Path(__file__).resolve().parent / "profiles.json"

SRC_EXT: tuple[str, ...] = (
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".cs", ".kt", ".kts", ".java",
    ".swift", ".py", ".go", ".rs", ".rb", ".php", ".dart", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".scala", ".ex", ".exs", ".sh", ".bash", ".zsh",
)
DOC_EXT: tuple[str, ...] = (".md", ".txt", ".rst")
TEST_DIRS: tuple[str, ...] = ("/test/", "/tests/", "/__tests__/", "/androidtest/", "/uitests/")
TEST_NAME_MARKERS: tuple[str, ...] = (".test.", ".spec.", "_test.", "_spec.")
DEFAULT_TEST_PATTERNS: tuple[str, ...] = (
    "**/test/**", "**/tests/**", "**/__tests__/**", "**/androidTest/**", "**/uitests/**",
    "**/*.Tests/**", "**/*.Test/**", "**/*Tests.cs", "**/*Test.cs", "**/*Spec.cs",
    "**/*.test.*", "**/*.spec.*", "**/*_test.*", "**/*_spec.*", "**/test_*",
)
SKIP_DIRS: frozenset[str] = frozenset({"bin", "obj", "node_modules", ".git", ".harness", ".worktrees", ".agents"})
GROUP_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_GLOB_RX_CACHE: dict[str, re.Pattern[str]] = {}


def load_profiles() -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Load consolidated 7-language profile definitions and priority order from profiles.json."""
    raw = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
    profiles = {str(k): dict(v) for k, v in (raw.get("profiles") or {}).items() if isinstance(v, dict)}
    order = [str(x) for x in (raw.get("order") or []) if str(x) in profiles]
    return profiles, order


def _matches_markers(directory: Path, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        if any(not Path(p).is_symlink() for p in glob.glob(str(directory / pat))):
            return True
    return False


def _subdirs(workspace: Path) -> list[Path]:
    try:
        entries = sorted(workspace.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    return [
        p for p in entries
        if not p.name.startswith(".") and p.name not in SKIP_DIRS and not p.is_symlink() and p.is_dir()
    ]


def _locate_root(workspace: Path, profile: dict[str, Any]) -> tuple[Optional[Path], Optional[dict[str, str]]]:
    pats = [str(x) for x in (profile.get("detect") or []) if isinstance(x, str)]
    if _matches_markers(workspace, pats):
        return workspace, None
    hits = [d for d in _subdirs(workspace) if _matches_markers(d, pats)]
    if len(hits) > 1:
        names = ", ".join(h.relative_to(workspace).as_posix() for h in hits)
        return None, {"_error": f"profile {profile.get('id', 'custom')} matches multiple directories ({names}); set 'root' in .harness/mutation.json"}
    return (hits[0] if hits else None), None


def _resolve_override_root(workspace: Path, merged: dict[str, Any]) -> tuple[Optional[Path], Optional[dict[str, str]]]:
    raw_root = merged.get("root")
    if raw_root is not None:
        if not isinstance(raw_root, str) or not raw_root.strip():
            return None, {"_error": ".harness/mutation.json 'root' must be a non-empty string"}
        if os.path.isabs(raw_root):
            return None, {"_error": ".harness/mutation.json 'root' must be relative to the repo root"}
        cand = workspace / raw_root
        if cand.is_symlink():
            return None, {"_error": f".harness/mutation.json 'root' cannot be a symlink: {raw_root}"}
        target = cand.resolve()
        if not state_mod.is_path_within(workspace, target):
            return None, {"_error": f".harness/mutation.json 'root' escapes the repo root: {raw_root}"}
        if not target.is_dir():
            return None, {"_error": f".harness/mutation.json 'root' is not a directory: {raw_root}"}
        return target, None
    if isinstance(merged.get("detect"), list) and merged["detect"]:
        found, err = _locate_root(workspace, merged)
        if err:
            return None, err
        if found is not None:
            return found, None
    return workspace, None


def _load_override(workspace: Path, main_project_root: Optional[Path], profiles: dict[str, dict[str, Any]]) -> Optional[dict[str, Any]]:
    candidates = [workspace / ".harness" / "mutation.json"]
    if main_project_root is not None and main_project_root.resolve() != workspace.resolve():
        candidates.append(main_project_root / ".harness" / "mutation.json")
    ov_path = next((p for p in candidates if p.is_file() and not p.is_symlink()), None)
    if ov_path is None:
        return None
    try:
        ov = json.loads(ov_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_error": f"malformed .harness/mutation.json: {exc}"}
    if not isinstance(ov, dict):
        return {"_error": ".harness/mutation.json must be a JSON object"}
    for str_key in ("profile", "id"):
        if ov.get(str_key) is not None and not isinstance(ov.get(str_key), str):
            return {"_error": f".harness/mutation.json '{str_key}' must be a string"}
    base = profiles.get(str(ov.get("profile") or ov.get("id") or ""), {})
    merged = dict(base)
    merged.update({k: v for k, v in ov.items() if k != "profile"})
    for req in ("run", "parser", "report"):
        if not isinstance(merged.get(req), str) or not str(merged[req]).strip():
            return {"_error": f".harness/mutation.json missing or invalid required field '{req}'"}
    merged.setdefault("id", "custom")
    merged.setdefault("check", "true")
    root_dir, err = _resolve_override_root(workspace, merged)
    if err:
        return err
    assert root_dir is not None
    merged["_root"] = str(root_dir)
    merged["_source"] = "override"
    return merged


def detect_profile(workspace: Union[str, Path], main_project_root: Optional[Path] = None) -> Optional[dict[str, Any]]:
    """Resolve active mutation profile from .harness/mutation.json override or project markers."""
    ws = Path(workspace).resolve()
    profiles, order = load_profiles()
    ov = _load_override(ws, main_project_root, profiles)
    if ov is not None:
        return ov
    ordered = [profiles[i] for i in order if i in profiles] + [p for k, p in profiles.items() if k not in order]
    subs = _subdirs(ws)
    for d in [ws, *subs]:
        for prof in ordered:
            pats = [str(x) for x in (prof.get("detect") or []) if isinstance(x, str)]
            if _matches_markers(d, pats):
                if d != ws:
                    hits = [x for x in subs if _matches_markers(x, pats)]
                    if len(hits) > 1:
                        names = ", ".join(h.relative_to(ws).as_posix() for h in hits)
                        return {"_error": f"profile {prof['id']} matches multiple directories ({names}); set 'root' in .harness/mutation.json"}
                res = dict(prof)
                res["_root"] = str(d)
                res["_source"] = "marker"
                return res
    return None


def is_source_file(rel_path: str) -> bool:
    """Return True when rel_path is a non-test source file eligible for mutation."""
    norm = "/" + normalize_rel_path(rel_path)
    low = norm.lower()
    if not low.endswith(SRC_EXT) or "/node_modules/" in low or any(d in low for d in TEST_DIRS):
        return False
    base_orig = norm.rsplit("/", 1)[-1]
    base_low = base_orig.lower()
    if base_low.startswith("test_") or any(m in base_low for m in TEST_NAME_MARKERS):
        return False
    return not base_orig.rsplit(".", 1)[0].endswith(("Test", "Tests", "Spec"))


def changed_source_files(workspace: Path, base_ref: str) -> tuple[Optional[list[str]], str]:
    """List existing changed production source files in base_ref...HEAD."""
    if not base_ref:
        return None, "missing base branch"
    res = state_mod.run_git(workspace, ["-c", "core.quotePath=false", "diff", "--name-only", f"{base_ref}...HEAD"])
    if res.returncode != 0:
        return None, (res.stderr or "git diff failed").strip()
    files = [
        normalize_rel_path(f) for f in res.stdout.splitlines()
        if normalize_rel_path(f) and is_source_file(f) and (workspace / normalize_rel_path(f)).is_file()
    ]
    return files, ""


def filter_profile_files(workspace: Path, files: Sequence[str], prof: dict[str, Any]) -> list[str]:
    """Filter workspace-relative files to those under prof['_root'] matching prof['extensions']."""
    root_path = Path(str(prof["_root"])).resolve()
    ws_path = workspace.resolve()
    in_root = [f for f in files if state_mod.is_path_within(root_path, (ws_path / f).resolve())]
    exts = prof.get("extensions")
    if not isinstance(exts, list) or not exts:
        return in_root
    ext_tuple = tuple(str(e).lower() for e in exts if isinstance(e, str) and e)
    return [f for f in in_root if f.lower().endswith(ext_tuple)] if ext_tuple else in_root


def workdir_relative(workspace: Path, root: Path, files: Sequence[str]) -> list[str]:
    root_abs, ws_abs = root.resolve(), workspace.resolve()
    return [
        os.path.relpath(str((ws_abs / f).resolve()), str(root_abs)).replace(os.sep, "/")
        for f in files if state_mod.is_path_within(root_abs, (ws_abs / f).resolve())
    ]


def config_fingerprint(workspace: Path, prof: dict[str, Any]) -> str:
    """Compute 16-hex configuration fingerprint excluding threshold so threshold checks stay dynamic."""
    cfg = {k: v for k, v in prof.items() if not k.startswith("_")}
    cfg["_root"] = os.path.relpath(str(prof["_root"]), str(workspace)).replace(os.sep, "/")
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def grouping_enabled(prof: dict[str, Any]) -> bool:
    return bool(prof.get("groups")) or bool(prof.get("projects")) or bool(prof.get("excludeProjects")) or prof.get("skipTrivialProjects") is True


def all_csproj(root: Path) -> list[str]:
    res: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".") and not os.path.islink(os.path.join(dirpath, d)))
        for fn in sorted(filenames):
            if fn.endswith(".csproj") and not os.path.islink(os.path.join(dirpath, fn)):
                res.append(os.path.relpath(os.path.join(dirpath, fn), str(root)).replace(os.sep, "/"))
    return res


def owner_projects(root: Path, rel_path: str) -> list[str]:
    by_dir: dict[str, list[str]] = {}
    for p in all_csproj(root):
        by_dir.setdefault(os.path.dirname(p), []).append(p)
    cur = os.path.dirname(rel_path.replace("\\", "/"))
    while True:
        if cur in by_dir:
            return by_dir[cur]
        if not cur:
            return []
        cur = os.path.dirname(cur)


def _expand_globs(root: Path, patterns: Sequence[str]) -> list[str]:
    out: set[str] = set()
    real_root = root.resolve()
    for pat in patterns:
        for p_str in glob.glob(str(real_root / pat), recursive=True):
            p = Path(p_str)
            if p.is_file() and not p.is_symlink():
                if not state_mod.is_path_within(real_root, p.resolve()):
                    raise ValueError(f"path resolves outside working directory: {pat}")
                out.add(os.path.relpath(str(p.resolve()), str(real_root)).replace(os.sep, "/"))
    return sorted(out)


def _str_list(value: Any, label: str) -> tuple[Optional[list[str]], Optional[str]]:
    if value is None:
        return [], None
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        return None, f"{label} must be a list of non-empty strings"
    cleaned: list[str] = []
    for x in value:
        norm = x.strip().replace("\\", "/")
        if os.path.isabs(x) or ".." in norm.split("/"):
            return None, f"{label} entry must be relative without '..': {x}"
        cleaned.append(norm[2:] if norm.startswith("./") else norm)
    return cleaned, None


# --- Conservative C# trivial-project heuristic (DTOs / records / constants / interfaces) ---
_LIT = r'(?:"S"|\'C\'|-?\d[\w.]*|true|false|null|default|string\.Empty|(?:typeof|nameof)\([\w.<>,\s?]*\))'
_MODS = r"(?:(?:public|internal|private|protected|static|sealed|abstract|partial|readonly|unsafe|file|new|ref)\s+)*"
_TYPE_START = re.compile(r"^" + _MODS + r"(?:class|struct|interface|record(?:\s+(?:class|struct))?|enum|namespace)\b")
_ACC = rf"(?:(?:private|protected|internal)\s+)*(?:get|set|init)\s*(?:;|=>\s*{_LIT}\s*;|\{{\s*(?:return\s+{_LIT}\s*;)?\s*\}})"
_ACC_BODY = re.compile(rf"(?:{_ACC}\s*)+")
_EXPR_LIT = re.compile(rf"^[\w<>\[\],.?\s]+?\s*(?:\([^()]*\))?\s*=>\s*{_LIT}$")
_FIELD = re.compile(rf"^(?:[\w<>\[\],.?]+\s+)+\w+(?:\s*=\s*{_LIT})?$")
_SIGNATURE = re.compile(r"^(?:[\w<>\[\],.?]+\s+)+\w+(?:<[^>]*>)?\([^()]*\)(?:\s+where\s+.+)?$")
_INIT_LIT = re.compile(rf"^=\s*{_LIT}$")
_DIRECTIVE = re.compile(r"^(?:global\s+)?(?:using|extern)\b")


def _lex_csharp(src: str) -> Optional[str]:
    src = re.sub(r"(?m)^[ \t]*#.*$", "", src)
    out: list[str] = []
    i, n = 0, len(src)
    while i < n:
        two = src[i : i + 2]
        if two == "//":
            while i < n and src[i] != "\n":
                i += 1
        elif two == "/*":
            j = src.find("*/", i + 2)
            if j < 0:
                return None
            i = j + 2
        elif src.startswith('"""', i):
            return None
        elif src[i] in '@$"':
            j = i
            while j < n and src[j] in "@$" and j - i < 3:
                j += 1
            if j < n and src[j] == '"':
                verbatim = "@" in src[i:j]
                i = j + 1
                while i < n:
                    if verbatim and src[i : i + 2] == '""':
                        i += 2
                    elif not verbatim and src[i] == "\\":
                        i += 2
                    elif src[i] == '"':
                        i += 1
                        break
                    else:
                        i += 1
                out.append('"S"')
            else:
                out.append(src[i])
                i += 1
        elif src[i] == "'":
            i += 1
            while i < n and src[i] != "'":
                i += 2 if src[i] == "\\" else 1
            i += 1
            out.append("'C'")
        else:
            out.append(src[i])
            i += 1
    return "".join(out)


def file_triviality(src: str) -> tuple[bool, str]:
    """Return (True, '') when a C# file contains only declarations/DTOs/constant accessors."""
    lexed = _lex_csharp(src)
    if lexed is None:
        return False, "unsupported syntax"
    prev = None
    while prev != lexed:
        prev, lexed = lexed, re.sub(r"\[[^\[\]]*\]", " ", lexed)
    stack: list[str] = []
    buf: list[str] = []
    i, n = 0, len(lexed)

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip()

    def _match_brace(open_idx: int) -> int:
        depth = 0
        for k in range(open_idx, n):
            depth += (1 if lexed[k] == "{" else (-1 if lexed[k] == "}" else 0))
            if depth == 0:
                return k
        return -1

    while i < n:
        ch = lexed[i]
        if ch == ";":
            s = _norm("".join(buf))
            buf = []
            top = stack[-1] if stack else None
            if s and not (_DIRECTIVE.match(s) or _TYPE_START.match(s) or _INIT_LIT.match(s) or (top in ("type", "interface") and (_EXPR_LIT.match(s) or _FIELD.match(s) or _SIGNATURE.match(s)))):
                return False, f"statement: {s[:60]}"
        elif ch == "{":
            hdr = _norm("".join(buf))
            buf = []
            hdr_no_base = re.split(r"\s*:\s*", re.sub(r"\([^()]*\)", "", hdr), maxsplit=1)[0].strip()
            m = _TYPE_START.match(hdr_no_base)
            if m:
                kw = m.group(0).split()[-1]
                if kw == "enum":
                    end = _match_brace(i)
                    if end < 0:
                        return False, "unbalanced braces"
                    i = end
                else:
                    stack.append("ns" if kw == "namespace" else ("interface" if kw == "interface" else "type"))
            else:
                if (stack[-1] if stack else None) not in ("type", "interface") or "=" in hdr:
                    return False, f"block outside type: {hdr[:60]}"
                end = _match_brace(i)
                if end < 0:
                    return False, "unbalanced braces"
                body = _norm(lexed[i + 1 : end])
                if body and not _ACC_BODY.fullmatch(body):
                    return False, f"member with logic: {hdr[:60]}"
                i = end
        elif ch == "}":
            if _norm("".join(buf)) or not stack:
                return False, "unbalanced braces"
            stack.pop()
            buf = []
        else:
            buf.append(ch)
        i += 1
    return (False, "unbalanced or trailing code") if (stack or _norm("".join(buf))) else (True, "")


def project_triviality(root: Path, csproj_rel: str) -> tuple[bool, str]:
    pdir = (root / csproj_rel).parent
    cs_files: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(pdir, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not os.path.islink(os.path.join(dirpath, d)))
        for fn in sorted(filenames):
            low = fn.lower()
            if low.endswith((".razor", ".cshtml", ".fs", ".vb")):
                return False, f"contains {os.path.splitext(fn)[1]} files"
            if low.endswith(".cs"):
                cs_files.append(Path(dirpath) / fn)
    if not cs_files:
        return True, "no .cs files"
    for cpath in cs_files:
        try:
            ok, why = file_triviality(cpath.read_text(encoding="utf-8-sig"))
        except Exception:
            return False, f"unreadable file {cpath.name}"
        if not ok:
            return False, f"{cpath.name}: {why}"
    return True, f"only declarations in {len(cs_files)} file(s)"


def plan_groups(root: Path, prof: dict[str, Any], rel_files: Sequence[str]) -> dict[str, Any]:
    """Build .NET project group execution plan with trivial-project skipping."""
    try:
        inc, err1 = _str_list(prof.get("projects"), "'projects'")
        exc, err2 = _str_list(prof.get("excludeProjects"), "'excludeProjects'")
        top_tests, err3 = _str_list(prof.get("testProjects"), "'testProjects'")
        for err in (err1, err2, err3):
            if err:
                return {"error": err}
        assert inc is not None and exc is not None and top_tests is not None
        if prof.get("skipTrivialProjects") not in (None, True, False):
            return {"error": "'skipTrivialProjects' must be true or false"}
        skip_trivial = prof.get("skipTrivialProjects") is True
        csprojs = all_csproj(root)
        raw_groups = prof.get("groups")
        if raw_groups is None:
            is_test_dir = lambda r: any(seg.lower() in ("test", "tests") for seg in r.split("/")[:-1])  # noqa: E731
            sel = _expand_globs(root, inc) if inc else [p for p in csprojs if not is_test_dir(p)]
            if inc and not sel:
                return {"error": f"'projects' matched no .csproj under {root}"}
            raw_groups = [{"name": "default", "projects": None, "_resolved": sel, "testProjects": None}]
        elif not isinstance(raw_groups, list) or not raw_groups:
            return {"error": "'groups' must be a non-empty list"}

        inc_set = set(_expand_globs(root, inc)) if inc else None
        exc_set = set(_expand_globs(root, exc)) if exc else set()
        triv_cache: dict[str, tuple[bool, str]] = {}
        groups, skipped, seen_names, claimed = [], [], set(), set()

        for g in raw_groups:
            if not isinstance(g, dict):
                return {"error": "each group must be an object"}
            name = g.get("name")
            if not isinstance(name, str) or not GROUP_NAME_RE.match(name) or name in seen_names:
                return {"error": f"invalid or duplicate group name: {name!r}"}
            seen_names.add(name)
            if "_resolved" in g:
                resolved = list(g["_resolved"])
            else:
                pats, g_err = _str_list(g.get("projects"), f"group {name} 'projects'")
                if g_err or not pats:
                    return {"error": g_err or f"group {name} needs a non-empty 'projects' list"}
                resolved = [p for p in _expand_globs(root, pats) if p.endswith(".csproj")]
                if not resolved:
                    return {"error": f"group {name}: 'projects' matched no .csproj"}
            t_pats, t_err = _str_list(g.get("testProjects"), f"group {name} 'testProjects'")
            if t_err:
                return {"error": t_err}
            eff_tests = t_pats or top_tests
            if not eff_tests:
                return {"error": f"group {name} has no 'testProjects'"}
            tests_resolved = [t for t in _expand_globs(root, eff_tests) if t.endswith(".csproj")]
            if not tests_resolved:
                return {"error": f"group {name}: 'testProjects' matched no .csproj"}

            kept: list[str] = []
            for p in resolved:
                if inc_set is not None and "_resolved" not in g and p not in inc_set:
                    skipped.append({"project": p, "group": name, "reason": "not in top-level 'projects'"})
                elif p in exc_set:
                    skipped.append({"project": p, "group": name, "reason": "matched 'excludeProjects'"})
                elif skip_trivial:
                    is_triv, why = triv_cache.setdefault(p, project_triviality(root, p))
                    if is_triv:
                        skipped.append({"project": p, "group": name, "reason": f"trivial: {why}"})
                    else:
                        kept.append(p)
                else:
                    kept.append(p)

            units: list[dict[str, Any]] = []
            for p in kept:
                pdir = os.path.dirname(p)
                mine = [f for f in rel_files if p in owner_projects(root, f)]
                if mine:
                    claimed.update(mine)
                    prefix = f"{pdir}/" if pdir else ""
                    units.append({"project": p, "files": mine, "mutate": [f"**/{f[len(prefix):] if f.startswith(prefix) else f}" for f in mine]})
            reason = "all projects skipped (trivial/excluded)" if not kept else ("no changed files in group projects" if not units else "")
            groups.append({"name": name, "projects": kept, "testProjects": tests_resolved, "units": units, "reason": reason})

        skipped_map = {s["project"]: s["reason"] for s in skipped}
        unmapped = [
            {"file": f, "reason": next((skipped_map[p] for p in owner_projects(root, f) if p in skipped_map), None) or ("no project" if not owner_projects(root, f) else "project not in any group")}
            for f in rel_files if f not in claimed
        ]
        return {"groups": groups, "skippedProjects": skipped, "unmappedFiles": unmapped}
    except ValueError as exc:
        return {"error": str(exc)}


def _glob_regex(pattern: str) -> re.Pattern[str]:
    cached = _GLOB_RX_CACHE.get(pattern)
    if cached is not None:
        return cached
    pat = pattern.replace("\\", "/")
    out, idx = [], 0
    while idx < len(pat):
        if pat.startswith("**/", idx):
            out.append("(?:.*/)?")
            idx += 3
        elif pat.startswith("**", idx):
            out.append(".*")
            idx += 2
        elif pat[idx] == "*":
            out.append("[^/]*")
            idx += 1
        elif pat[idx] == "?":
            out.append("[^/]")
            idx += 1
        else:
            out.append(re.escape(pat[idx]))
            idx += 1
    rx = re.compile("^" + "".join(out) + "$", re.IGNORECASE)
    _GLOB_RX_CACHE[pattern] = rx
    return rx


def is_test_path(rel_path: str, patterns: Optional[Sequence[str]] = None) -> bool:
    norm = normalize_rel_path(rel_path)
    return any(_glob_regex(p).match(norm) for p in (patterns or DEFAULT_TEST_PATTERNS))


def classify_drift(workspace: Path, base_head: str, patterns: Optional[Sequence[str]] = None, head: str = "HEAD") -> dict[str, Any]:
    """Classify git changes in base_head..head into unchanged/test-only/test-removed/production/unknown."""
    res: dict[str, Any] = {
        "state": "unknown", "baseHeadOid": base_head, "reason": "",
        "prodAdded": [], "prodModified": [], "prodDeleted": [],
        "testAdded": [], "testModified": [], "testDeleted": [], "docChanged": [], "configChanged": [],
    }
    if not isinstance(base_head, str) or not state_mod.HEX_OID_RE.fullmatch(base_head):
        res["reason"] = "stamp has no valid headOid (legacy stamp)"
        return res
    if state_mod.run_git(workspace, ["cat-file", "-e", f"{base_head}^{{commit}}"]).returncode != 0:
        res["reason"] = f"stamp commit {base_head[:12]} is not in repository"
        return res
    if state_mod.run_git(workspace, ["merge-base", "--is-ancestor", base_head, head]).returncode != 0:
        res["reason"] = f"stamp commit {base_head[:12]} is not an ancestor of {head}"
        return res
    diff_res = state_mod.run_git(workspace, ["-c", "core.quotePath=false", "diff", "--name-status", "--no-renames", "-z", base_head, head])
    if diff_res.returncode != 0:
        res["reason"] = (diff_res.stderr or "git diff failed").strip()[:200]
        return res
    toks = diff_res.stdout.split("\0")
    idx = 0
    while idx + 1 < len(toks):
        st, raw_p = toks[idx][:1], normalize_rel_path(toks[idx + 1])
        idx += 2
        if not raw_p or raw_p.startswith("docs/walkthroughs/") or raw_p == "docs/parking-lot.md":
            continue
        low = raw_p.lower()
        cat = "test" if is_test_path(raw_p, patterns) else ("prod" if low.endswith(SRC_EXT) else ("doc" if low.endswith(DOC_EXT) else "config"))
        if cat == "test":
            res["testDeleted" if st == "D" else ("testAdded" if st == "A" else "testModified")].append(raw_p)
        elif cat == "prod":
            res["prodDeleted" if st == "D" else ("prodAdded" if st == "A" else "prodModified")].append(raw_p)
        elif cat == "doc":
            res["docChanged"].append(raw_p)
        else:
            res["configChanged"].append(raw_p)
    if res["prodAdded"] or res["prodModified"] or res["prodDeleted"] or res["configChanged"]:
        res["state"] = "production"
    elif res["testDeleted"]:
        res["state"] = "test-removed"
    elif res["testAdded"] or res["testModified"]:
        res["state"] = "test-only"
    else:
        res["state"] = "unchanged"
    return res


def incremental_decision(
    workspace: Path, prof: dict[str, Any], tool_files: Sequence[str],
    baseline: Optional[dict[str, Any]], baseline_rejected: str = "", force_full: bool = False,
) -> dict[str, Any]:
    """Determine full vs incremental vs carried mutation scope against a schemaVersion-2 baseline."""
    out: dict[str, Any] = {
        "runKind": "full", "fullReason": "", "carried": [], "rerunFiles": list(tool_files),
        "droppedFiles": [], "rerunGroups": [], "basedOn": None, "classification": None,
    }
    if force_full:
        out["fullReason"] = "forced by --full"
        return out
    if baseline is None:
        out["fullReason"] = baseline_rejected or "no previous mutation approval (baseline)"
        return out
    entries = baseline.get("fileResults")
    if not isinstance(entries, list) or not isinstance(baseline.get("headOid"), str) or not isinstance(baseline.get("configHash"), str):
        out["fullReason"] = "baseline lacks schemaVersion-2 per-file results"
        return out
    if baseline["configHash"] != config_fingerprint(workspace, prof):
        out["fullReason"] = "mutation profile/group configuration changed since baseline"
        return out

    pats = prof.get("testPatterns") if isinstance(prof.get("testPatterns"), list) and prof.get("testPatterns") else list(DEFAULT_TEST_PATTERNS)
    cls = classify_drift(workspace, baseline["headOid"], pats)
    out["classification"] = {k: cls[k] for k in ("state", "prodAdded", "prodModified", "prodDeleted", "testAdded", "testModified", "testDeleted", "docChanged", "configChanged")}
    if cls["state"] == "unknown":
        out["fullReason"] = "baseline cannot be related to HEAD: " + cls.get("reason", "unknown")
        return out
    if cls["configChanged"]:
        out["fullReason"] = "build/config files changed since baseline: " + ", ".join(cls["configChanged"][:8])
        return out

    root = Path(str(prof["_root"])).resolve()
    grouped = grouping_enabled(prof)
    cur = set(tool_files)
    changed_prod = set(cls["prodAdded"]) | set(cls["prodModified"])
    removed = cls["prodDeleted"] + cls["testDeleted"]
    group_info: dict[str, dict[str, Any]] = {}
    if grouped:
        pl = plan_groups(root, prof, workdir_relative(workspace, root, tool_files))
        if "error" in pl:
            out["fullReason"] = "group plan error: " + pl["error"]
            return out
        cur_pairs = {(g["name"], normalize_rel_path(os.path.relpath(str((root / f).resolve()), str(workspace)))) for g in pl["groups"] for u in g["units"] for f in u["files"]}
        group_info = {g["name"]: g for g in pl["groups"]}
    else:
        cur_pairs = {(None, f) for f in tool_files}

    rerun_groups: set[str] = set()
    if removed:
        if not grouped:
            out["fullReason"] = "production/test file deleted or renamed without groups: " + ", ".join(removed[:8])
            return out
        base_group_of = {f: e.get("group") for e in entries for f in e.get("files", [])}
        for path in removed:
            is_t = path in cls["testDeleted"]
            root_rel = os.path.relpath(str(workspace / path), str(root)).replace(os.sep, "/")
            owners = owner_projects(root, root_rel)
            hit = {gname for gname, g in group_info.items() if any(o in (g["testProjects"] if is_t else g["projects"]) for o in owners)}
            if not is_t and base_group_of.get(path):
                hit.add(str(base_group_of[path]))
            if not hit:
                if is_t:
                    hit = set(group_info.keys())
                else:
                    out["fullReason"] = f"deleted production file {path} cannot be mapped to a group"
                    return out
            rerun_groups |= hit

    def _affected(e: dict[str, Any]) -> bool:
        return e.get("group") in rerun_groups or any(f in changed_prod or f not in cur for f in e.get("files", []))

    covered = {(e.get("group"), f) for e in entries for f in e.get("files", [])}
    need = set(cur_pairs - covered) | {p for p in cur_pairs if p[0] in rerun_groups}
    for e in entries:
        if _affected(e):
            need |= {(e.get("group"), f) for f in e.get("files", []) if (e.get("group"), f) in cur_pairs}
    rerun = {f for _, f in need}
    expanded = True
    while expanded:
        expanded = False
        for e in entries:
            efiles = e.get("files", [])
            if len(efiles) > 1 and any(f in rerun for f in efiles):
                extra = {f for f in efiles if f in cur and f not in rerun}
                if extra:
                    rerun |= extra
                    expanded = True

    carried = [e for e in entries if not _affected(e) and not any(f in rerun for f in e.get("files", []))]
    out.update(
        runKind="incremental" if rerun else "carried",
        carried=carried,
        rerunFiles=sorted(rerun),
        droppedFiles=sorted({f for e in entries for f in e.get("files", [])} - cur),
        rerunGroups=sorted({g for g, _ in need if g} | rerun_groups),
        basedOn={"codeTreeSha": baseline.get("codeTreeSha"), "headOid": baseline["headOid"], "runKind": baseline.get("runKind", "full"), "timestamp": baseline.get("timestamp")},
    )
    return out
