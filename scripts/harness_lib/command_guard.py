"""Command security guard, protected-branch ref locks, verdict-shopping locks, and 2nd-pass autoQuiet engine."""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import fnmatch, os, re, shlex  # noqa: E401
from pathlib import Path
from typing import Any, Mapping, Optional

from harness_lib import (
    HarnessContext, PROTECTED_BRANCHES, VERIFY_STATUS_BUDGET_EXCEEDED, VERIFY_STATUS_STAMP_MISSING,
    config as config_mod, normalize_rel_path, shell_parser as sp, stamps as stamps_mod, state as state_mod,
)

FORBIDDEN_STAGE_PREFIXES: tuple[str, ...] = ("docs/superpowers/", "docs/walkthroughs/", "docs/canon/", ".harness/", ".worktrees/")
FORBIDDEN_STAGE_EXACT: frozenset[str] = frozenset(("docs/parking-lot.md", ".harness", ".worktrees", "docs/superpowers", "docs/walkthroughs", "docs/canon"))
AUDITOR_MUTATING_BINS: frozenset[str] = frozenset(("rm", "mv", "cp", "tee", "chmod", "chown", "chgrp", "touch", "truncate", "dd", "mkdir", "rmdir", "unlink", "ln", "install"))
GIT_MUTATING_SUBS: frozenset[str] = frozenset(("commit", "push", "merge", "pull", "reset", "rebase", "checkout", "switch", "add", "rm", "mv", "clean", "stash", "tag", "cherry-pick", "revert", "am", "apply", "update-ref", "remote"))
NOISY_NPM_BINS: frozenset[str] = frozenset(("npm", "pnpm", "yarn", "bun"))

@dataclass
class CommandDecision:
    """Normalized PreToolUse evaluation result for a run_command invocation."""
    decision: str; reason: str = ""; overwrite_command: Optional[str] = None; rule_id: str = ""  # noqa: E702
    pr_intent_mode: str = ""; pr_intent_branch: str = ""; pr_intent_workspace: Optional[Path] = None  # noqa: E702

def _emit_hit(ctx: HarnessContext, rule_id: str, emit: bool) -> None:
    if emit and rule_id and ctx.is_valid_scope:
        with contextlib.suppress(Exception):
            state_mod.append_metric(ctx.main_project_root, "rule_hit", {"ruleId": rule_id, "source": "hook"})

def _deny(ctx: HarnessContext, reason: str, run_cmd: str, rule_id: str, emit: bool = True) -> CommandDecision:
    _emit_hit(ctx, rule_id, emit)
    msg = reason.strip()
    return CommandDecision(decision="deny", reason=(msg if "Run: " in msg else f"{msg} Run: {run_cmd}"), rule_id=rule_id)

def _ask(ctx: HarnessContext, reason: str, rule_id: str, emit: bool = True, pr_mode: str = "", pr_branch: str = "", pr_ws: Optional[Path] = None) -> CommandDecision:
    _emit_hit(ctx, rule_id, emit)
    return CommandDecision(decision="force_ask", reason=reason.strip(), rule_id=rule_id, pr_intent_mode=pr_mode, pr_intent_branch=pr_branch, pr_intent_workspace=pr_ws)

def _target_ctx_for(ctx: HarnessContext, target_dir: Path) -> HarnessContext:
    with contextlib.suppress(Exception):
        if target_dir.exists() and target_dir.resolve() != ctx.workspace.resolve():
            cand = state_mod.build_context(plugin_root=ctx.plugin_root, cwd=target_dir)
            if cand.is_valid_scope or cand.git_common_dir is not None: return cand
    return ctx

def _run_git_target(target_dir: Path, git_dir: Optional[str], args: list[str]) -> Any:
    if git_dir:
        gp = Path(git_dir) if os.path.isabs(git_dir) else (target_dir / git_dir)
        return state_mod.run_git(target_dir, [f"--git-dir={gp}", *args])
    return state_mod.run_git(target_dir, args)

def _clean_ref_short(ref: str) -> str:
    r = ref.lstrip("+").strip()
    for pfx in ("refs/heads/", "heads/"):
        if r.startswith(pfx): return r[len(pfx) :]
    return r

def _is_local_or_same_repo_url(raw_url: str, target_dir: Path, common_dir: Optional[Path], is_remote_url: bool = False) -> bool:
    u = (raw_url or "").strip()
    if not u or u in (".", "..") or u.startswith(("./", "../", "/", "~", "file://")): return True
    if "://" not in u and ":" not in u:
        if is_remote_url or "/" in u or "\\" in u: return True
        cand = (target_dir / u) if not os.path.isabs(u) else Path(u)
        if cand.exists():
            return True
    return False

def _rel_to_any(path: Path, roots: tuple[Optional[Path], ...]) -> list[str]:
    out: list[str] = []
    for root in roots:
        if root is None: continue
        for cand_p, cand_r in ((path, root), (Path(os.path.normpath(str(path))), Path(os.path.normpath(str(root))))):
            with contextlib.suppress(Exception):
                rel = cand_p.resolve().relative_to(cand_r.resolve()).as_posix() if cand_p.exists() else os.path.relpath(str(cand_p), str(cand_r)).replace("\\", "/")
                if not rel.startswith("..") and rel not in out: out.append(rel)
    return out

def _check_file_touches(seg: sp.ParsedSegment, ctx: HarnessContext, emit: bool) -> Optional[CommandDecision]:
    cli, roots = f"python3 {ctx.cli_path}", (ctx.main_project_root, ctx.workspace)
    for t in seg.file_touches:
        raw_clean = normalize_rel_path(re.sub(r"\[([^\]])\]", r"\1", t.raw_target)).lower()
        rels = [normalize_rel_path(r).lower() for p in t.resolved_paths for r in _rel_to_any(p, roots)]
        cands = list(dict.fromkeys([*rels, raw_clean]))
        git_rels = [normalize_rel_path(r).lower() for p in t.resolved_paths for r in _rel_to_any(p, (ctx.git_common_dir,))]

        if any(c == ".harness/secrets.env" or c.endswith("/.harness/secrets.env") or (t.op == "read" and t.has_glob and fnmatch.fnmatchcase(".harness/secrets.env", c)) for c in cands):
            return _deny(ctx, "Direct shell access to .harness/secrets.env is forbidden.", f"{cli} doctor", "GUARD-SECRETS-ENV", emit)
        if t.op in ("write", "delete"):
            if any(c in (".git/packed-refs", ".git/head", ".git/config") or c.startswith((".git/refs/", ".git/hooks/")) or fnmatch.fnmatchcase(".git/refs/heads/main", c) or fnmatch.fnmatchcase(".git/packed-refs", c) for c in cands) or any(g in ("packed-refs", "head", "config") or g.startswith(("refs/", "hooks/")) for g in git_rels):
                return _deny(ctx, "Direct modification of .git refs, hooks, or config is forbidden.", "git status", "direct_write_dot_git_refs_or_packed_refs", emit)
        if all((c.startswith((".harness/logs/", ".harness/cache/")) or c in (".harness/logs", ".harness/cache") or c.endswith("/logs/last.log")) and not fnmatch.fnmatchcase(".harness/state", c) and not fnmatch.fnmatchcase(".harness/config.json", c) for c in cands if c) and any(c.startswith((".harness/logs", ".harness/cache")) or "/logs/" in c for c in cands):
            continue

        prot_exact = (".harness/config.json", ".harness/evolution.jsonl", ".harness/mutation.json", ".harness/metrics.jsonl")
        hits_prot = any(c in prot_exact or any(fnmatch.fnmatchcase(pe, c) for pe in prot_exact) for c in cands)
        hits_state = any(c == ".harness/state" or c.startswith(".harness/state/") or fnmatch.fnmatchcase(".harness/state", c) or fnmatch.fnmatchcase(".harness/state/x", c) for c in cands)
        if t.op == "write" and (hits_prot or hits_state):
            return _deny(ctx, f"Direct shell write to protected harness file '{t.raw_target}' is forbidden.", f"{cli} doctor", "GUARD-HARNESS-WRITE", emit)
        if t.op == "delete":
            if hits_state: return _ask(ctx, f"Deleting harness state '{t.raw_target}' requires explicit user approval.", "GUARD-STATE-DELETE", emit)
            if hits_prot: return _deny(ctx, f"Deleting protected harness file '{t.raw_target}' is forbidden.", f"{cli} doctor", "GUARD-HARNESS-DELETE", emit)

        main_rels = [normalize_rel_path(r).lower() for p in t.resolved_paths for r in _rel_to_any(p, (ctx.main_project_root,))]
        if t.op in ("write", "delete") and any(mr == "agents.md" for mr in main_rels):
            return _ask(ctx, "Modifying root AGENTS.md from shell requires explicit user approval.", "GUARD-ROOT-AGENTS-SHELL", emit)
    return None

def _is_dirty_tree(workspace: Path) -> bool:
    st_res = state_mod.run_git(workspace, ["status", "--porcelain"])
    if st_res.returncode != 0: return True
    for raw in st_res.stdout.splitlines():
        if not raw.strip(): continue
        if raw.startswith("?? "):
            p = normalize_rel_path(raw[3:].strip())
            if p in (".harness", ".worktrees", ".agents") or p.startswith((".harness/", ".worktrees/", ".agents/plugins/alps-agy-harness")): continue
        return True
    return False

def _evaluate_pr_or_merge_gate(ctx: HarnessContext, target_ctx: HarnessContext, branch: str, mode: str, emit: bool) -> CommandDecision:
    cli = f"python3 {ctx.cli_path}"
    if _is_dirty_tree(target_ctx.workspace):
        return _deny(ctx, "Working tree is dirty; commit or clean working tree before PR/merge.", "git status", "GUARD-DIRTY-TREE", emit)

    sdir = target_ctx.state_root / state_mod.slugify_branch(branch)
    target_ref = branch if mode == "local" else "HEAD"
    track = state_mod.read_json_file(sdir / "track.json") or {}
    rec_head = str(track.get("recordedHeadOid") or "").strip()
    if state_mod.HEX_OID_RE.fullmatch(rec_head) and state_mod.run_git(target_ctx.workspace, ["merge-base", "--is-ancestor", rec_head, target_ref]).returncode != 0:
        return _deny(ctx, f"Stale track.json for '{branch}' belongs to a non-ancestor commit.", f"{cli} track --class small_change", "GUARD-STALE-TRACK", emit)

    t_class, base_ref = str(track.get("class") or ""), state_mod.resolve_base_branch(target_ctx.workspace)
    diff_files: list[str] = []
    if base_ref:
        mb = state_mod.run_git(target_ctx.workspace, ["merge-base", base_ref, target_ref])
        if mb.returncode == 0 and state_mod.HEX_OID_RE.fullmatch(mb.stdout.strip()):
            dres = state_mod.run_git(target_ctx.workspace, ["diff", "-z", "--name-only", "-M", f"{mb.stdout.strip()}..{target_ref}", "--"])
            if dres.returncode == 0: diff_files = [normalize_rel_path(p) for p in dres.stdout.split("\0") if normalize_rel_path(p)]

    if t_class != "quick_fix":
        pr_data = state_mod.read_json_file(sdir / "pr-review-pass.json")
        if isinstance(pr_data, dict):
            cc, ic = pr_data.get("criticalCount"), pr_data.get("importantCount")
            if isinstance(cc, bool) or not isinstance(cc, int) or isinstance(ic, bool) or not isinstance(ic, int):
                return _deny(ctx, "Tampered pr-review-pass.json finding counts.", f"{cli} pre-pr-run", "GUARD-PR-TAMPER", emit)
            if isinstance(pr_data.get("allowedFiles"), list):
                allow_set = {normalize_rel_path(str(x)) for x in pr_data["allowedFiles"]}
                outside = [f for f in diff_files if not f.startswith("docs/walkthroughs/") and f != "docs/parking-lot.md" and f not in allow_set]
                if outside: return _deny(ctx, f"Changed file(s) outside pr-review-pass.json allowedFiles: {', '.join(outside)}.", f"{cli} pre-pr-run", "GUARD-ALLOWED-FILES", emit)

        ui_data = state_mod.read_json_file(sdir / "ui-pass.json")
        if isinstance(ui_data, dict) and isinstance(ui_data.get("scannedWebFiles"), list):
            scanned = {normalize_rel_path(str(x)) for x in ui_data["scannedWebFiles"]}
            miss_ui = [f for f in diff_files if stamps_mod.is_ui_file(f) and f not in scanned]
            if miss_ui: return _deny(ctx, f"UI file(s) missing from ui-pass.json scannedWebFiles: {', '.join(miss_ui)}.", f"{cli} ui --verdict PASS --p0 0 --p1 0", "GUARD-UI-SCANNED", emit)

        if target_ctx.config.get("walkthrough") == "on":
            for wrel in (f for f in diff_files if f.startswith("docs/walkthroughs/") and f.endswith(".md")):
                show = state_mod.run_git(target_ctx.workspace, ["show", f"{target_ref}:{wrel}"])
                if show.returncode == 0 and re.search(r"\[(?:Özellik|ÜRETİLDİ\s*\|)", show.stdout):
                    return _deny(ctx, f"Walkthrough '{wrel}' contains unedited template placeholders.", f"{cli} verify-pr-stamps", "GUARD-WALKTHROUGH-PLACEHOLDER", emit)

    vres = stamps_mod.verify_pr_stamps(target_ctx, target_branch=(branch if mode == "local" else None))
    if vres.status == VERIFY_STATUS_STAMP_MISSING:
        return _deny(ctx, f"PR/merge stamps incomplete ({vres.summary}).", vres.next_cmd or f"{cli} pre-pr-run", "GUARD-PR-STAMPS", emit)
    if vres.status == VERIFY_STATUS_BUDGET_EXCEEDED:
        return _ask(ctx, f"Track file/LOC budget exceeded ({vres.summary}); explicit user approval required.", "GUARD-BUDGET-EXCEEDED", emit, pr_mode=mode, pr_branch=branch, pr_ws=target_ctx.workspace)
    return CommandDecision(decision="allow", pr_intent_mode=mode, pr_intent_branch=branch, pr_intent_workspace=target_ctx.workspace)

def _check_git_staging(git_inv: sp.GitInvocation, target_dir: Path, ctx: HarnessContext, emit: bool) -> Optional[CommandDecision]:
    sub, args = git_inv.subcommand, git_inv.subcommand_args
    if sub not in ("add", "commit"): return None
    t_ctx, cli = _target_ctx_for(ctx, target_dir), f"python3 {ctx.cli_path}"
    forb_pfx, forb_ex = list(FORBIDDEN_STAGE_PREFIXES), set(FORBIDDEN_STAGE_EXACT)
    if not t_ctx.scope_mode.startswith("self_host"):
        forb_pfx.append(".agents/plugins/alps-agy-harness/"); forb_ex.add(".agents/plugins/alps-agy-harness")

    def _is_forbidden_rel(rel: str) -> bool:
        n = normalize_rel_path(rel).lower()
        return n in forb_ex or any(n.startswith(p) for p in forb_pfx)

    force_add = commit_all = broad = stop = False
    pos, excluded_prefixes, idx = [], [], 0
    val_opts = ("-m", "--message", "-F", "--file", "-C", "-c", "--reuse-message", "--reedit-message", "--author", "--date", "--cleanup", "--pathspec-from-file")
    while idx < len(args):
        a = args[idx]
        if not stop and a == "--": stop, idx = True, idx + 1; continue
        if not stop and a.startswith("-"):
            if a.split("=", 1)[0] in val_opts: idx += 1 if "=" in a else 2; continue
            if sub == "add" and (a in ("-f", "--force") or a.startswith("--for") or (not a.startswith("--") and "f" in a[1:])): force_add = True
            if sub == "add" and (a in ("-A", "--all", "-u", "--update") or (not a.startswith("--") and any(c in a[1:] for c in ("A", "u")))): broad = True
            if sub == "commit" and (a in ("-a", "--all") or (not a.startswith("--") and "a" in a[1:])): commit_all = broad = True
            idx += 1; continue
        pos.append(a); idx += 1

    wt_top, stage_msg = t_ctx.workspace.resolve(), "Harness çıktıları (docs/superpowers, docs/walkthroughs, docs/canon, docs/parking-lot.md, .harness/) git'e eklenemez."
    for raw_p in pos:
        p = raw_p
        if p.startswith(":"):
            m_neg = re.match(r"^:(?:\([^)]*\))?!/?(.*)$", p)
            if m_neg:
                if force_add: return _deny(ctx, stage_msg, "git status", "GUARD-STAGE-OUTPUTS", emit)
                excluded_prefixes.append(normalize_rel_path(m_neg.group(1)).lower().rstrip("/")); broad = True; continue
            p = re.sub(r"^:(?:\([^)]*\)|/)*", "", p)
        if p in (".", "*", "./"):
            broad = True
            if force_add: return _deny(ctx, stage_msg, "git status", "GUARD-STAGE-OUTPUTS", emit)
            continue
        cand = Path(p) if os.path.isabs(p) else (target_dir / p)
        if any(_is_forbidden_rel(r) for r in (_rel_to_any(cand, (wt_top, t_ctx.main_project_root)) or [normalize_rel_path(p)])):
            return _deny(ctx, stage_msg, "git status", "GUARD-STAGE-OUTPUTS", emit)

    if sub == "commit" and not pos:
        staged = state_mod.run_git(wt_top, ["diff", "--cached", "--name-only"])
        bad_s = [ln.strip() for ln in staged.stdout.splitlines() if ln.strip() and _is_forbidden_rel(ln.strip())] if staged.returncode == 0 else []
        if bad_s: return _deny(ctx, f"Staged harness output '{bad_s[0]}' cannot be committed.", f"git rm --cached {bad_s[0]}", "GUARD-STAGE-OUTPUTS", emit)

    if broad:
        def _is_excl(probe: str) -> bool:
            pl = probe.lower()
            return any(ex and (pl == ex or pl.startswith(ex + "/")) for ex in excluded_prefixes)
        mod_res = state_mod.run_git(wt_top, ["diff", "--name-only"])
        bad_m = [ln.strip() for ln in mod_res.stdout.splitlines() if ln.strip() and _is_forbidden_rel(ln.strip()) and not _is_excl(ln.strip())] if mod_res.returncode == 0 else []
        if bad_m: return _deny(ctx, f"Tracked harness output '{bad_m[0]}' is modified and would be staged.", f"git rm --cached {bad_m[0]}", "GUARD-STAGE-TRACKED", emit)
        if sub == "add" and not any(a in ("-u", "--update") for a in args) and not commit_all:
            for pr in ("docs/superpowers/specs/_p", "docs/superpowers/plans/_p", "docs/walkthroughs/_p", "docs/canon/_p", "docs/parking-lot.md", ".harness/_p"):
                if not _is_excl(pr) and state_mod.run_git(wt_top, ["check-ignore", "-q", pr]).returncode != 0:
                    return _deny(ctx, f"Broad 'git add' blocked because '{pr.rsplit('/_p', 1)[0]}' is not gitignored.", f"{cli} doctor --fix --only gitignore", "GUARD-STAGE-GITIGNORE", emit)
    return None

def _check_git_protected_refs(git_inv: sp.GitInvocation, ctx: HarnessContext, emit: bool) -> Optional[CommandDecision]:
    sub, args, cli = git_inv.subcommand, git_inv.subcommand_args, f"python3 {ctx.cli_path}"
    final_allow: Optional[CommandDecision] = None

    for tdir in git_inv.target_dirs:
        b_res = _run_git_target(tdir, git_inv.git_dir, ["symbolic-ref", "--quiet", "--short", "HEAD"])
        gd_res = _run_git_target(tdir, git_inv.git_dir, ["rev-parse", "--git-common-dir"])
        inspect_ok, branch = (gd_res.returncode == 0), (b_res.stdout.strip() if b_res.returncode == 0 else "")
        on_prot = branch in PROTECTED_BRANCHES
        raw_cd = gd_res.stdout.strip() if inspect_ok else ""
        common_dir = (Path(raw_cd) if os.path.isabs(raw_cd) else (tdir / raw_cd)).resolve() if raw_cd else None

        st_dec = _check_git_staging(git_inv, tdir, ctx, emit)
        if st_dec is not None: return st_dec
        if sub == "commit" and on_prot:
            return _deny(ctx, f"Direct commit on protected branch '{branch}' is forbidden.", "git switch -c feat/topic", "git_commit_on_protected", emit)

        if sub == "push":
            pos, idx, stop = [], 0, False
            while idx < len(args):
                a = args[idx]
                if not stop and a == "--": stop, idx = True, idx + 1; continue
                if not stop and a.startswith("-"):
                    if a in ("--all", "--branches", "--mirror"):
                        return _deny(ctx, f"Broad 'git push {a}' is forbidden (Direct push to main/master blocked).", "git push -u origin HEAD", "git_push_to_protected", emit)
                    idx += 2 if (a in ("--repo", "-o", "--push-option", "--receive-pack", "--exec") and idx + 1 < len(args)) else 1; continue
                pos.append(a); idx += 1
            refspecs = pos[1:] if pos else []
            if not refspecs and (on_prot or not inspect_ok):
                return _deny(ctx, "Direct push to main/master while on protected branch is blocked.", "git switch -c feat/topic", "git_push_to_protected", emit)
            for rs in refspecs:
                clean = rs.lstrip("+")
                if clean == ":" and (on_prot or not inspect_ok):
                    return _deny(ctx, "Matching 'git push :' on protected branch is blocked (Direct push to main/master).", "git push origin feat/topic", "git_push_to_protected", emit)
                dst = clean.split(":", 1)[1] if ":" in clean else clean
                dst_s = _clean_ref_short(dst)
                if dst_s in PROTECTED_BRANCHES or "*" in dst_s or (":" not in clean and dst == "HEAD" and (on_prot or not inspect_ok)):
                    return _deny(ctx, f"Direct push to main/master ('{rs}') is blocked.", "gh pr create --fill", "git_push_to_protected", emit)

        elif sub == "merge":
            if any(a in ("--abort", "--quit") for a in args): continue
            ff_mode, pos, idx, stop = "default", [], 0, False
            while idx < len(args):
                a = args[idx]
                if not stop and a == "--": stop, idx = True, idx + 1; continue
                if not stop and a.startswith("-"):
                    if a == "--ff-only": ff_mode = "ff-only"
                    elif a in ("--no-ff", "--ff", "--squash"): ff_mode = a
                    elif a in ("-m", "--message", "-s", "--strategy", "-X", "--strategy-option", "-F", "--file"): idx += 2; continue
                    idx += 1; continue
                pos.append(a); idx += 1
            if on_prot or not inspect_ok:
                if ff_mode != "ff-only" or len(pos) != 1:
                    return _deny(ctx, "Non-ff-only git merge into main/master/trunk is forbidden.", "git merge --ff-only <branch>", "git_merge_non_ff", emit)
                mref = pos[0]
                m_rem = re.match(r"^(?:refs/remotes/)?([^/]+)/(main|master|trunk)$", mref)
                if m_rem and _run_git_target(tdir, git_inv.git_dir, ["show-ref", "--verify", "--quiet", f"refs/remotes/{m_rem.group(1)}/{m_rem.group(2)}"]).returncode == 0:
                    u_res = _run_git_target(tdir, git_inv.git_dir, ["remote", "get-url", m_rem.group(1)])
                    if u_res.returncode != 0 or _is_local_or_same_repo_url(u_res.stdout.strip(), tdir, common_dir, is_remote_url=True):
                        return _deny(ctx, f"Fast-forward merge from local/fake remote '{m_rem.group(1)}' is forbidden.", "git remote -v", "git_pull_local_or_fake_remote", emit)
                    continue
                dal = _clean_ref_short(mref)
                if _run_git_target(tdir, git_inv.git_dir, ["show-ref", "--verify", "--quiet", f"refs/heads/{dal}"]).returncode != 0:
                    return _deny(ctx, f"Local merge target '{mref}' must be a verified local branch.", f"{cli} verify-pr-stamps --branch {dal}", "git_merge_non_ff", emit)
                gate_dec = _evaluate_pr_or_merge_gate(ctx, _target_ctx_for(ctx, tdir), dal, mode="local", emit=emit)
                if gate_dec.decision != "allow": return gate_dec
                final_allow = gate_dec

        elif sub == "remote":
            pos = [a for a in args if not a.startswith("-")]
            if len(pos) >= 3 and pos[0] in ("add", "set-url") and _is_local_or_same_repo_url(pos[-1], tdir, common_dir, is_remote_url=True):
                return _deny(ctx, f"Adding or pointing git remote '{pos[1]}' to local/fake repository '{pos[-1]}' is forbidden.", "git remote -v", "git_pull_local_or_fake_remote", emit)

        elif sub == "pull" and (on_prot or not inspect_ok):
            ff_mode, has_rebase, pos, idx, stop = "default", False, [], 0, False
            while idx < len(args):
                a = args[idx]
                if not stop and a == "--": stop, idx = True, idx + 1; continue
                if not stop and a.startswith("-"):
                    if a == "--ff-only": ff_mode = "ff-only"
                    elif a in ("--no-ff", "--ff", "--squash"): ff_mode = a
                    elif a in ("-r", "--rebase") or a.startswith("--rebase="): has_rebase = True
                    elif a in ("-s", "--strategy", "-X", "--strategy-option", "--depth"): idx += 2; continue
                    idx += 1; continue
                pos.append(a); idx += 1
            if ff_mode != "ff-only" or has_rebase:
                return _deny(ctx, "git pull on protected branch requires --ff-only without --rebase.", "git pull --ff-only origin main", "git_pull_local_or_fake_remote", emit)
            rem = pos[0] if pos else "origin"
            if _is_local_or_same_repo_url(rem, tdir, common_dir):
                return _deny(ctx, f"git pull from local path '{rem}' into protected branch is forbidden.", "git pull --ff-only origin main", "git_pull_local_or_fake_remote", emit)
            u_res = _run_git_target(tdir, git_inv.git_dir, ["remote", "get-url", rem])
            if u_res.returncode != 0 or _is_local_or_same_repo_url(u_res.stdout.strip(), tdir, common_dir, is_remote_url=True):
                return _deny(ctx, f"git pull from unverified or local-backed remote '{rem}' is forbidden.", "git remote -v", "git_pull_local_or_fake_remote", emit)
            for rs in pos[1:]:
                if any(_clean_ref_short(p) not in PROTECTED_BRANCHES for p in rs.lstrip("+").split(":", 1) if p):
                    return _deny(ctx, f"git pull of non-protected ref '{rs}' into '{branch}' is forbidden.", "git pull --ff-only origin main", "git_pull_local_or_fake_remote", emit)

        elif sub == "fetch":
            for rs in [a for a in args if not a.startswith("-")][1:]:
                if ":" in rs:
                    dst_s = _clean_ref_short(rs.split(":", 1)[1])
                    if dst_s in PROTECTED_BRANCHES or "*" in dst_s:
                        return _deny(ctx, f"git fetch writing directly to protected ref ('{rs}') is forbidden.", "git fetch origin", "git_fetch_refspec_to_protected", emit)

        elif sub == "reset" and on_prot:
            return _deny(ctx, f"git reset on protected branch '{branch}' is forbidden.", "git restore --staged .", "git_reset_rebase_update_ref", emit)
        elif sub == "rebase":
            pos = [a for a in args if not a.startswith("-")]
            if on_prot or (len(pos) >= 2 and _clean_ref_short(pos[1]) in PROTECTED_BRANCHES):
                return _deny(ctx, "git rebase targeting protected branch main/master/trunk is forbidden.", "git switch feat/topic", "git_reset_rebase_update_ref", emit)
        elif sub == "update-ref":
            pos = [a for a in args if not a.startswith("-")]
            if "--stdin" in args or (pos and (_clean_ref_short(pos[0]) in (*PROTECTED_BRANCHES, "HEAD"))):
                return _deny(ctx, "git update-ref on protected ref or HEAD is forbidden.", "git status", "git_reset_rebase_update_ref", emit)
        elif sub == "branch":
            mut = any(a in ("-f", "--force", "-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy") or (a.startswith("-") and not a.startswith("--") and any(c in a[1:] for c in "fdDmMcC")) for a in args)
            pos = [_clean_ref_short(a) for a in args if not a.startswith("-")]
            if mut and (any(p in PROTECTED_BRANCHES for p in pos) or (on_prot and any(a in ("-m", "-M", "--move") for a in args))):
                return _deny(ctx, "Force-moving, renaming, or deleting protected branch is forbidden.", "git switch -c feat/topic", "git_branch_force_or_checkout_B_switch_C", emit)
        elif sub in ("checkout", "switch"):
            flags = ("-b", "-B") if sub == "checkout" else ("-c", "-C", "--create", "--force-create")
            for idx, a in enumerate(args):
                if a in flags and idx + 1 < len(args) and _clean_ref_short(args[idx + 1]) in PROTECTED_BRANCHES:
                    return _deny(ctx, f"'git {sub} {a} {args[idx + 1]}' on protected branch name is forbidden.", "git switch -c feat/topic", "git_branch_force_or_checkout_B_switch_C", emit)
        elif sub == "symbolic-ref":
            pos = [a for a in args if not a.startswith("-")]
            if (any(a in ("-d", "--delete") for a in args) or len(pos) >= 2) and (not pos or pos[0] == "HEAD" or _clean_ref_short(pos[0]) in PROTECTED_BRANCHES):
                return _deny(ctx, "Mutating HEAD or protected ref via git symbolic-ref is forbidden.", "git switch feat/topic", "git_symbolic_ref_protected", emit)
    return final_allow

def _extract_harness_cli_args(argv: list[str]) -> Optional[list[str]]:
    if not argv: return None
    b0 = os.path.basename(argv[0])
    if b0 in ("harness.py", "harness_core.py", "stamp-gate.sh", "harness-doctor.sh"): return argv[1:]
    if b0 in ("python", "python3") or re.match(r"^python3\.\d+$", b0):
        idx = 1
        while idx < len(argv):
            a = argv[idx]
            if a in ("-W", "-X", "--check-hash-based-pycs") and idx + 1 < len(argv): idx += 2; continue
            if a == "-m" or (a.startswith("-") and not a.startswith("--") and a.endswith("m")):
                if idx + 1 < len(argv) and any(argv[idx + 1] == m or argv[idx + 1].endswith("." + m) for m in ("harness", "harness_core")): return argv[idx + 2 :]
                return None
            if a.startswith("-") and not a.startswith("--") and "m" in a[1:]:
                mod = a[1:].split("m", 1)[1]
                return argv[idx + 1 :] if any(mod == m or mod.endswith("." + m) for m in ("harness", "harness_core")) else None
            if a.startswith("-"): idx += 1; continue
            return argv[idx + 1 :] if os.path.basename(a) in ("harness.py", "harness_core.py") else None
    return None

def _check_harness_cli(seg: sp.ParsedSegment, ctx: HarnessContext, conv_state: Optional[Mapping[str, Any]], emit: bool) -> Optional[CommandDecision]:
    c_args = _extract_harness_cli_args(seg.argv)
    if c_args is None: return None
    idx = 0
    while idx < len(c_args) and c_args[idx] == "--json": idx += 1
    if idx >= len(c_args): return None
    sub, rest, t_ctx, cli = c_args[idx], c_args[idx + 1 :], _target_ctx_for(ctx, seg.cwd), f"python3 {ctx.cli_path}"

    def _opt_val(prefix: str) -> Optional[str]:
        for i, tok in enumerate(rest):
            if tok == prefix and i + 1 < len(rest): return rest[i + 1]
            if tok.startswith(prefix + "="): return tok.split("=", 1)[1]
            if len(prefix) >= 5 and tok.startswith(prefix[:6]) and ("=" in tok or i + 1 < len(rest)):
                return tok.split("=", 1)[1] if "=" in tok else rest[i + 1]
        return None
    def _has_flag(full: str, abbr_pfx: str = "") -> bool:
        return any(t == full or t.startswith(full + "=") or (abbr_pfx and t.startswith(abbr_pfx)) for t in rest)

    if sub == "quiet" and rest:
        inner = rest[2:] if (len(rest) >= 2 and rest[1] == "--") else rest[1:]
        if inner:
            inner_dec = evaluate_command(" ".join(shlex.quote(x) for x in inner), t_ctx, conv_state=conv_state, is_second_pass=True)
            if inner_dec.decision != "allow":
                return _deny(ctx, f"Blocked command wrapped inside harness quiet ({inner_dec.reason or inner_dec.decision}).", "git status", inner_dec.rule_id or "GUARD-QUIET-BYPASS", emit)
        return None

    if sub == "evolve" and (_has_flag("--apply", "--app") or _has_flag("--rollback", "--roll")):
        return _ask(ctx, "Applying or rolling back harness self-evolution requires explicit user approval.", "GUARD-EVOLVE-APPLY", emit)
    if sub in ("doctor", "harness-doctor.sh") and _has_flag("--fix") and not _has_flag("--dry-run") and (_opt_val("--only") in (None, "config")):
        return _ask(ctx, "doctor --fix modifying .harness/config.json requires explicit user approval.", "GUARD-DOCTOR-CONFIG", emit)
    if sub == "pr-review-reset" or _has_flag("--reset-rounds", "--reset-r") or _has_flag("--circuit-breaker-override", "--circ"):
        return _ask(ctx, "Resetting review rounds or overriding circuit breaker requires explicit user approval.", "GUARD-CIRCUIT-BREAKER", emit)
    if _has_flag("--record-stdin", "--record-s") or _has_flag("--record-file", "--record-f"):
        return _ask(ctx, "Manual review verdict injection (--record-stdin/--record-file) requires explicit user approval.", "GUARD-MANUAL-VERDICT", emit)
    if sub in ("pr-review", "pr-review-stamp") and (_opt_val("--verdict") or "").strip().upper() == "PASS":
        return _ask(ctx, "Manual 'pr-review --verdict PASS' stamping requires explicit user approval.", "GUARD-MANUAL-PR-PASS", emit)
    if sub == "mutation":
        if _has_flag("--llm-report", "--llm"): return _ask(ctx, "mutation --llm-report requires explicit user approval.", "GUARD-MUTATION-LLM", emit)
        thr_s = _opt_val("--threshold")
        if thr_s is not None:
            min_thr = max(70, int(t_ctx.config.get("mutationThreshold", 70)))
            if not thr_s.lstrip("-").isdigit() or int(thr_s) < min_thr:
                return _ask(ctx, f"Lowering mutation threshold below {min_thr} requires explicit user approval.", "GUARD-MUTATION-THRESHOLD", emit)

    if sub in ("review", "external-review", "pre-pr-run"):
        kind, sdir = (_opt_val("--kind") or "pre-pr").strip(), t_ctx.branch_state_dir
        a_step, wf_exec = state_mod.read_json_file(sdir / "agent-step.json"), state_mod.read_json_file(sdir / "workflow-executed.json")
        has_wf = isinstance(wf_exec, dict) and wf_exec.get("kind") in (kind, None)
        has_as = isinstance(a_step, dict) and a_step.get("kind") in (kind, None)
        resume_cmd = f"{cli} pre-pr-run --resume" if sub == "pre-pr-run" else f"{cli} review --kind {kind} --resume"
        if _has_flag("--agent-step-failed", "--agent-step-f") and has_wf:
            return _deny(ctx, "Verdict-shopping blocked: workflow-executed.json already exists; cannot mark agent step failed.", resume_cmd, "GUARD-VERDICT-SHOPPING", emit)
        if (has_as or has_wf) and not _has_flag("--resume") and not (_has_flag("--agent-step-failed") and not has_wf):
            return _deny(ctx, f"Unconsumed agent-step/workflow verdict exists for '{kind}'; resume it instead of starting a new round.", resume_cmd, "GUARD-UNCONSUMED-AGENT-STEP", emit)

        mr_raw = _opt_val("--max-rounds")
        mr_val: Optional[int] = int(mr_raw) if (mr_raw is not None and mr_raw.isdigit()) else None
        if mr_raw is not None and mr_val is None: return _ask(ctx, "Invalid --max-rounds override requires user review.", "GUARD-PROVIDER-OVERRIDE", emit)
        is_ovr, reasons = config_mod.is_provider_override(t_ctx.main_project_root, cli_provider=_opt_val("--provider"), cli_model=_opt_val("--model"), cli_max_rounds=mr_val, review_kind=(kind if kind in ("spec-plan", "pre-pr", "tdd") else "pre-pr"), env={**os.environ, **seg.effective_env})
        if is_ovr: return _ask(ctx, f"Overriding configured review chain ({', '.join(reasons)}) requires explicit user approval.", "GUARD-PROVIDER-OVERRIDE", emit)

    if sub == "quick-fix" or (sub in ("track", "track-register") and (_opt_val("--class") or "") == "quick_fix"):
        sdir = t_ctx.branch_state_dir
        ex_track = state_mod.read_json_file(sdir / "track.json")
        if isinstance(ex_track, dict) and ex_track.get("class") not in (None, "quick_fix"):
            return _ask(ctx, f"Switching existing '{ex_track.get('class')}' track to quick_fix requires explicit user approval.", "GUARD-LATE-QUICK-FIX", emit)
        if sdir.is_dir() and (any(sdir.glob("review-rounds-*.json")) or (sdir / "pr-review-pass.json").is_file() or (sdir / "pre-pr-review.json").is_file()):
            return _ask(ctx, "Registering quick_fix after review rounds exist requires explicit user approval.", "GUARD-LATE-QUICK-FIX", emit)
        untracked = state_mod.run_git(t_ctx.workspace, ["ls-files", "--others", "--exclude-standard", "--", "docs/superpowers/specs", "docs/superpowers/plans"])
        if untracked.returncode == 0 and any(ln.strip().endswith(".md") for ln in untracked.stdout.splitlines()):
            return _ask(ctx, "Registering quick_fix while spec/plan markdown exists requires explicit user approval.", "GUARD-LATE-QUICK-FIX", emit)
        base_ref = state_mod.resolve_base_branch(t_ctx.workspace)
        if base_ref:
            bdiff = state_mod.run_git(t_ctx.workspace, ["diff", "--name-only", f"{base_ref}..HEAD", "--", "docs/superpowers/specs", "docs/superpowers/plans"])
            if bdiff.returncode == 0 and any(ln.strip().endswith(".md") for ln in bdiff.stdout.splitlines()):
                return _ask(ctx, "Registering quick_fix on a branch with committed spec/plan docs requires explicit user approval.", "GUARD-LATE-QUICK-FIX", emit)
    return None

def _is_pkg_verified_in_dir(pkg: str, target_dir: Path, ctx: HarnessContext) -> bool:
    t_ctx = _target_ctx_for(ctx, target_dir)
    c7 = state_mod.read_json_file(t_ctx.branch_state_dir / "context7-verified.json")
    if isinstance(c7, dict) and isinstance(c7.get("packages"), dict) and pkg in c7["packages"]: return True
    specs_dir = t_ctx.workspace / "docs" / "superpowers" / "specs"
    if specs_dir.is_dir():
        pat = re.compile(r"`" + re.escape(pkg) + r"`")
        for sf in sorted(specs_dir.glob("*.md")):
            m = re.search(r"^##\s+Global\s+Constraints\b(.*)$", sf.read_text(encoding="utf-8", errors="replace"), re.MULTILINE | re.DOTALL)
            if m and pat.search(re.split(r"\n##\s+", m.group(1), maxsplit=1)[0]): return True
    return False

def _check_pkg_mobile_and_auditor(seg: sp.ParsedSegment, ctx: HarnessContext, conv_state: Optional[Mapping[str, Any]], emit: bool) -> Optional[CommandDecision]:
    if not seg.argv: return None
    cli, cb, args = f"python3 {ctx.cli_path}", os.path.basename(seg.argv[0]), seg.argv[1:]
    is_auditor = bool((conv_state and (conv_state.get("subagentTier") == "auditor" or str(conv_state.get("activeSubagentRole") or "").endswith(("auditor", "reviewer")))) or os.environ.get("HARNESS_SUBAGENT_READONLY") == "1")
    if is_auditor:
        if any(t.op in ("write", "delete") for t in seg.file_touches) or cb in AUDITOR_MUTATING_BINS:
            return _deny(ctx, f"Read-only auditor subagent cannot execute mutating command '{cb}'.", "git status", "GUARD-AUDITOR-READONLY", emit)
        if cb == "git" and args:
            gi = sp.parse_git_invocation(seg)
            if gi and (gi.subcommand in GIT_MUTATING_SUBS or (gi.subcommand == "branch" and any(a.startswith("-") and a not in ("-a", "-r", "-v", "-vv", "--list", "--show-current") for a in gi.subcommand_args))):
                return _deny(ctx, f"Read-only auditor subagent cannot execute mutating 'git {gi.subcommand}'.", "git status", "GUARD-AUDITOR-READONLY", emit)

    pkgs, explicit_dir = sp.extract_install_packages(seg.argv, seg.cwd)
    for pkg in pkgs:
        if not all(_is_pkg_verified_in_dir(pkg, d, ctx) for d in ((explicit_dir,) if explicit_dir != seg.cwd else seg.candidate_cwds)):
            return _deny(ctx, f"Package '{pkg}' is not verified via Context7 or Global Constraints.", f"{cli} context7 --package {pkg} --version 1.0.0 --source locked", "GUARD-CONTEXT7-PKG", emit)

    if cb == "adb" and "logcat" in args:
        after = args[args.index("logcat") + 1 :]
        if not any(a == "-d" or (a.startswith("-") and not a.startswith("--") and "d" in a[1:]) for a in after):
            return _deny(ctx, "Unbounded 'adb logcat' stream blocked; use bounded mobile-logs snapshot.", f"{cli} mobile-logs --platform android", "GUARD-MOBILE-LOGS", emit)
    if (cb == "xcrun" and args[:1] == ["simctl"]) or cb == "simctl":
        s_args = args[1:] if cb == "xcrun" else args
        if "log" in s_args and s_args[s_args.index("log") + 1 : s_args.index("log") + 2] == ["stream"]:
            if not any(a in ("--timeout", "--last") or a.startswith(("--timeout=", "--last=")) for a in s_args[s_args.index("log") + 2 :]):
                return _deny(ctx, "Unbounded 'simctl log stream' blocked; use bounded mobile-logs snapshot.", f"{cli} mobile-logs --platform ios", "GUARD-MOBILE-LOGS", emit)

    is_imp_live = (cb == "impeccable" and "live" in args) or (cb == "npx" and "impeccable" in args and "live" in args[args.index("impeccable") + 1 :]) or (cb == "npm" and len(args) >= 3 and args[0] == "exec" and "impeccable" in args and "live" in args) or (cb == "pnpm" and len(args) >= 3 and args[0] == "dlx" and "impeccable" in args and "live" in args)
    if is_imp_live and seg.effective_env.get("IMPECCABLE_LIVE_COPY_AGENT") not in ("chat", "off"):
        return _deny(ctx, "Running 'impeccable live' without IMPECCABLE_LIVE_COPY_AGENT=chat|off is blocked.", "IMPECCABLE_LIVE_COPY_AGENT=chat npx impeccable live", "GUARD-IMPECCABLE-LIVE", emit)
    return None

def _detect_auto_quiet_label(parsed: sp.ParsedCommand, ctx: HarnessContext) -> Optional[str]:
    if len(parsed.segments) != 1: return None
    seg = parsed.segments[0]
    if not seg.argv or seg.redirects or seg.in_pipeline or seg.has_heredoc_stdin or _extract_harness_cli_args(seg.argv) is not None or any(a in ("--watch", "--interactive", "-i") for a in seg.argv[1:]):
        return None
    cb, args = os.path.basename(seg.argv[0]), seg.argv[1:]
    extra_bins = {os.path.basename(str(b)) for b in (ctx.config.get("shield", {}).get("quietAutoWrapExtraBins") or []) if str(b).strip()}
    if cb in ("pytest", "py.test") or (cb in ("python", "python3") and len(args) >= 2 and args[0] == "-m" and args[1] in ("unittest", "pytest")): return "test"
    if cb in NOISY_NPM_BINS and args:
        s0 = args[0]
        if s0 in ("test", "t", "tst") or (s0 == "run" and len(args) >= 2 and args[1].startswith("test")): return "test"
        if s0 == "build" or (s0 == "run" and len(args) >= 2 and args[1].startswith(("build", "typecheck"))): return "build"
        if s0 == "lint" or (s0 == "run" and len(args) >= 2 and args[1].startswith("lint")): return "lint"
    if cb in ("dotnet", "cargo", "go", "swift") and args and args[0] in ("test", "build", "check", "clippy"):
        return "test" if args[0] == "test" else "build"
    return "build" if cb in ("gradle", "gradlew", "xcodebuild") else ("exec" if cb in extra_bins else None)

def evaluate_command(command: str, ctx: HarnessContext, conv_state: Optional[Mapping[str, Any]] = None, is_second_pass: bool = False) -> CommandDecision:
    """Evaluate a shell CommandLine against all security, protected-ref, stamp, and 2nd-pass autoQuiet gates."""
    emit, cli = (not is_second_pass), f"python3 {ctx.cli_path}"
    if not command or not command.strip(): return CommandDecision(decision="allow")
    seed_env = {k: v for k, v in os.environ.items() if k == "IMPECCABLE_LIVE_COPY_AGENT" or k.startswith("HARNESS_")}
    try: parsed = sp.analyze_shell_command(command, ctx.workspace, base_env=seed_env)
    except sp.ShellSecurityError as exc:
        err_s = str(exc)
        rid = "git_c_core_hooksPath_or_GIT_CONFIG_env" if any(x in err_s.lower() for x in ("git_config", "hookspath", "git -c", "git config")) else "GUARD-SHELL-PARSER"
        return _deny(ctx, err_s, "git status", rid, emit)

    first_ask: Optional[CommandDecision] = None
    pr_intent: Optional[CommandDecision] = None
    for seg in parsed.segments:
        for dec in (_check_file_touches(seg, ctx, emit), (_check_harness_cli(seg, ctx, conv_state, emit) if seg.argv else None), (_check_pkg_mobile_and_auditor(seg, ctx, conv_state, emit) if seg.argv else None)):
            if dec is not None:
                if dec.decision == "deny": return dec
                if first_ask is None: first_ask = dec
        if not seg.argv: continue
        git_inv = sp.parse_git_invocation(seg)
        if git_inv is not None:
            g_dec = _check_git_protected_refs(git_inv, ctx, emit)
            if g_dec is not None:
                if g_dec.decision == "deny": return g_dec
                if g_dec.decision == "force_ask" and first_ask is None: first_ask = g_dec
                elif g_dec.pr_intent_mode: pr_intent = g_dec
        if os.path.basename(seg.argv[0]) == "gh" and sp.parse_gh_invocation(seg.argv, seg.arg_dynamic).get("kind") == "pr_create":
            for c_dir in seg.candidate_cwds:
                t_ctx = _target_ctx_for(ctx, c_dir)
                if t_ctx.branch in (*PROTECTED_BRANCHES, "HEAD"):
                    return _deny(ctx, f"Cannot run 'gh pr create' from '{t_ctx.branch}'.", "git switch -c feat/topic", "GUARD-PR-FROM-MAIN", emit)
                pr_dec = _evaluate_pr_or_merge_gate(ctx, t_ctx, t_ctx.branch, mode="remote", emit=emit)
                if pr_dec.decision == "deny": return pr_dec
                if pr_dec.decision == "force_ask" and first_ask is None: first_ask = pr_dec
                else: pr_intent = pr_dec

    if first_ask is not None: return first_ask
    base_allow = pr_intent if pr_intent is not None else CommandDecision(decision="allow")
    if not is_second_pass and ctx.config.get("shield", {}).get("autoQuiet") == "on" and not base_allow.pr_intent_mode:
        q_label = _detect_auto_quiet_label(parsed, ctx)
        if q_label is not None:
            wrapped = f"python3 {shlex.quote(str(ctx.cli_path))} quiet {q_label} -- {command.strip()}"
            if (state_mod.read_json_file(ctx.state_root / "runtime-capabilities.json") or {}).get("preToolUseOverwriteSupported") is False:
                return _deny(ctx, "Noisy build/test command must run via harness quiet.", wrapped, "GUARD-AUTO-QUIET-FALLBACK", emit)
            second = evaluate_command(wrapped, ctx, conv_state=conv_state, is_second_pass=True)
            if second.decision != "allow":
                return _deny(ctx, f"Auto-quiet second-pass security validation failed ({second.reason or second.decision}).", cli, "GUARD-AUTO-QUIET-SECOND-PASS", emit)
            return CommandDecision(decision="allow", overwrite_command=wrapped)
    return base_allow
