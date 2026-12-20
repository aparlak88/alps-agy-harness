"""End-to-end self-hosting lifecycle and SPEC §11 acceptance criteria certification suite."""
from __future__ import annotations

import asyncio, io, json, os, shutil, subprocess, sys, time, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        **os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Harness E2E", "GIT_AUTHOR_EMAIL": "e2e@harness.local",
        "GIT_COMMITTER_NAME": "Harness E2E", "GIT_COMMITTER_EMAIL": "e2e@harness.local",
    }
    if extra:
        env.update(extra)
    return env


def _copy_plugin_tree(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for fname in ("plugin.json", "hooks.json", "mcp_config.json", "README.md"):
        if (REPO_ROOT / fname).is_file():
            shutil.copy2(REPO_ROOT / fname, dest / fname)
    for dname in ("rules", "agents", "skills", "scripts"):
        if (REPO_ROOT / dname).is_dir():
            shutil.copytree(REPO_ROOT / dname, dest / dname, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


class FullLifecycleSelfHostingTests(unittest.TestCase):
    """Faz 5 Task 1: Isolated per-worktree self-hosting activation and full PR/local-ff-merge lifecycle."""

    def setUp(self) -> None:
        self._cleanup: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for p in reversed(self._cleanup):
            shutil.rmtree(p, ignore_errors=True)

    def _new_self_hosted_repo_with_worktree(self) -> tuple[Path, Path]:
        base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
        base.mkdir(parents=True, exist_ok=True)
        main_ws = base / f"e2e-self-{uuid.uuid4().hex[:8]}"
        self._cleanup.append(main_ws)
        main_ws.mkdir(parents=True, exist_ok=True)
        env = _git_env()
        subprocess.run(["git", "init", "-b", "main"], cwd=main_ws, env=env, check=True, capture_output=True)
        shutil.copy2(REPO_ROOT / ".gitignore", main_ws / ".gitignore")
        _copy_plugin_tree(main_ws)
        subprocess.run(["git", "add", "-A"], cwd=main_ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: seed full plugin on main"], cwd=main_ws, env=env, check=True, capture_output=True)

        plan_md = (
            "# Self-Host Mini Plan\n\n## Mimari Karar Özeti (ADR — Minimum-Footprint)\n- Selected Minimum-Footprint.\n\n"
            "## Faz 0: Core\n```json\n"
            '{"phase":0,"slug":"core","dependsOn":[],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["plugin.json"]}\n'
            "```\n| `plugin.json` | Yok | Root plugin manifest required by Antigravity loader. |\n### Görev 1: Base\n\n"
            "## Faz 1: E2E Feature\n```json\n"
            '{"phase":1,"slug":"e2e-slice","dependsOn":[0],"parallelWith":[],"maxNewFiles":2,"maxNetLoc":300,"modifyFiles":[],"createFiles":["src/OrderSlice.cs","tests/OrderSliceTests.cs"]}\n'
            "```\n"
            "| `src/OrderSlice.cs` | `plugin.json` | Vertical slice domain+handler module for order creation. |\n"
            "| `tests/OrderSliceTests.cs` | `plugin.json` | Behavioral unit test suite for order vertical slice. |\n"
            "### Görev 1: Implement vertical slice\n"
        )
        (main_ws / "PLAN.md").write_text(plan_md, encoding="utf-8")
        (main_ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        (main_ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-or-v1-e2etestkey1234567890\nTYPESAFE_API_KEY=ts_live_e2etestkey123456\n", encoding="utf-8")
        (main_ws / ".harness" / "state" / "runtime-capabilities.json").write_text(
            json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}),
            encoding="utf-8",
        )

        from harness_lib import plan_guard as pg, state as state_mod
        state_mod.install_reference_transaction(main_ws, strict=True)
        ctx_main = state_mod.build_context(plugin_root=main_ws, cwd=main_ws)
        iw = pg.cmd_init_worktrees(type("IW", (), {"plan": "PLAN.md", "phase": 1, "refresh": False, "check_assets": True})(), ctx_main)
        self.assertTrue(iw.ok, msg=f"{iw.summary} {iw.details}")

        wt = main_ws / ".worktrees" / "faz-1-e2e-slice"
        (wt / ".agents" / "plugins").mkdir(parents=True, exist_ok=True)
        (wt / ".agents" / "plugins" / "alps-agy-harness").symlink_to(wt)
        return main_ws, wt

    def _call_hook(self, plugin_root: Path, cwd: Path, event: str, payload: dict) -> dict:
        from harness_lib import hooks as hooks_mod, state as state_mod
        ctx = state_mod.build_context(plugin_root=plugin_root, cwd=cwd)
        res = hooks_mod.cmd_hook(type("H", (), {"event": event, "hook_payload": payload, "hook_raw_stdin": json.dumps(payload)})(), ctx)
        self.assertTrue(res.ok)
        return json.loads(res.raw_stdout or "{}")

    def test_worktree_self_hosting_symlink_and_complete_lifecycle(self) -> None:
        from harness_lib import (
            EXIT_AGENT_STEP_REQUIRED, EXIT_CIRCUIT_BREAKER, command_guard as cg,
            doctor as doctor_mod, evolve as evolve_mod, ops as ops_mod,
            review as rev_mod, stamps as stamps_mod, state as state_mod,
        )

        main_ws, wt = self._new_self_hosted_repo_with_worktree()
        env = _git_env()
        sym_plug = wt / ".agents" / "plugins" / "alps-agy-harness"
        self.assertTrue(sym_plug.is_symlink())

        # followlinks=False cycle safety + self_host_worktree scope recognition
        walked = list(state_mod.iter_project_files_safe(wt))
        self.assertGreater(len(walked), 30)
        self.assertFalse(any(".agents/plugins/alps-agy-harness" in p.relative_to(wt).as_posix() for p in walked))
        ctx_wt = state_mod.build_context(plugin_root=sym_plug, cwd=wt)
        self.assertEqual(ctx_wt.scope_mode, "self_host_worktree")

        # 1. doctor --fix --only agents-md from inside worktree writes canonical (non-.worktrees) CLI path to <main>/AGENTS.md
        doc_fix = doctor_mod.cmd_doctor(type("D", (), {"fix": True, "dry_run": False, "yes": True, "only": "agents-md", "json": False})(), ctx_wt)
        self.assertTrue(doc_fix.ok, msg=f"{doc_fix.summary} {doc_fix.details}")
        agents_md = (main_ws / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("## Proje Temel Kuralları", agents_md)
        self.assertNotIn(".worktrees/", agents_md)

        # 2. SessionStart -> reference-transaction verified, user_markdown present, concise <=120-token systemMessage with brief
        ss = self._call_hook(sym_plug, wt, "session-start", {"conversationId": "conv-e2e", "cwd": str(wt)})
        sm_obj = ss["injectSteps"][0]["systemMessage"]
        self.assertIn("brief=.harness/state/faz-1-e2e-slice/phase-brief.md", sm_obj["systemMessage"])
        self.assertLessEqual(len(sm_obj["systemMessage"].split()), 120)
        self.assertIn("user_markdown", sm_obj["metadata"])
        self.assertTrue(state_mod.is_reference_transaction_installed(main_ws))

        # 3. PreToolUse: Faz 0 live MCP namespace allow, HARNESS_EVOLVED sha256 lock, autoQuiet 2nd-pass, and ref-move blocks
        mcp_ok = self._call_hook(sym_plug, wt, "PreToolUse" if False else "pre-tool", {
            "conversationId": "conv-e2e", "cwd": str(wt),
            "toolCall": {"name": "call_mcp_tool", "args": {"ServerName": "alps-agy-harness_alps-jev", "ToolName": "jev_ask", "Arguments": {}}},
        })
        self.assertEqual(mcp_ok, {})

        tamper_evo = self._call_hook(sym_plug, main_ws, "pre-tool", {
            "conversationId": "conv-e2e", "cwd": str(main_ws),
            "toolCall": {"name": "edit_file", "args": {"Path": str(main_ws / "AGENTS.md"), "Target": "<!-- HARNESS_EVOLVED_END -->", "Replacement": ""}},
        })
        self.assertEqual(tamper_evo.get("decision"), "deny")

        quiet_ovr = self._call_hook(sym_plug, wt, "pre-tool", {
            "conversationId": "conv-e2e", "cwd": str(wt),
            "toolCall": {"name": "run_command", "args": {"CommandLine": "pytest -q"}},
        })
        rewritten_cmd = quiet_ovr["overwrite"]["CommandLine"]
        self.assertIn("quiet test -- pytest -q", rewritten_cmd)
        self.assertEqual(cg.evaluate_command(rewritten_cmd, ctx_wt, is_second_pass=True).decision, "allow")

        # Create vertical slice C# files in worktree -> triggers dotnet JIT platform detection
        (wt / "src").mkdir(parents=True, exist_ok=True)
        w_cs = self._call_hook(sym_plug, wt, "pre-tool", {
            "conversationId": "conv-e2e", "cwd": str(wt),
            "toolCall": {"name": "write_file", "args": {"Path": str(wt / "src/OrderSlice.cs"), "Content": "namespace Domain;\n/// <summary>Order slice.</summary>\npublic sealed record CreateOrder(string Id);\n"}},
        })
        self.assertEqual(w_cs, {})
        (wt / "src" / "OrderSlice.cs").write_text("namespace Domain;\n/// <summary>Order slice.</summary>\npublic sealed record CreateOrder(string Id);\n", encoding="utf-8")
        (wt / "tests").mkdir(parents=True, exist_ok=True)
        (wt / "tests" / "OrderSliceTests.cs").write_text("namespace Tests;\npublic sealed class OrderSliceTests {}\n", encoding="utf-8")
        subprocess.run(["git", "add", "src/OrderSlice.cs", "tests/OrderSliceTests.cs"], cwd=wt, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: add order vertical slice"], cwd=wt, env=env, check=True, capture_output=True)

        # 4. PreInvocation idempotent JIT injection from real Faz 4 platform-contracts.md + in-process p95 < 30ms latency metric
        pi1 = self._call_hook(sym_plug, wt, "pre-invocation", {"conversationId": "conv-e2e", "cwd": str(wt)})
        self.assertIn(".NET", pi1["injectSteps"][0]["systemMessage"]["systemMessage"])
        from harness_lib import hooks as hooks_mod
        ctx_pre_inv = state_mod.build_context(plugin_root=sym_plug, cwd=wt)
        inv_payload = {"conversationId": "conv-e2e", "cwd": str(wt)}
        inv_args = type("H", (), {"event": "pre-invocation", "hook_payload": inv_payload, "hook_raw_stdin": json.dumps(inv_payload)})()
        samples = []
        for _ in range(25):
            t0 = time.perf_counter()
            pi_res = hooks_mod.cmd_hook(inv_args, ctx_pre_inv)
            samples.append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(json.loads(pi_res.raw_stdout or "{}"), {})
        self.assertLess(sorted(samples)[int(len(samples) * 0.95)], 30.0)
        self.assertEqual(ops_mod._num_int(None, 900), 900)
        pre_inv_metrics = [m["durationMs"] for m in state_mod.read_metrics(main_ws) if m.get("kind") == "hook_latency_ms" and m.get("event") == "PreInvocation"]
        self.assertGreaterEqual(len(pre_inv_metrics), 26)
        self.assertLess(sorted(pre_inv_metrics)[int(len(pre_inv_metrics) * 0.95)], 30.0)

        # 5. Unstamped local --ff-only merge & protected-branch ref movement denials
        for blocked in (
            f"git -C {main_ws} merge --ff-only faz-1-e2e-slice",
            f"git -C {main_ws} reset --hard faz-1-e2e-slice",
            f"git -C {main_ws} pull --ff-only . faz-1-e2e-slice",
            "git push . faz-1-e2e-slice:main",
            f"git -C {main_ws} update-ref refs/heads/main faz-1-e2e-slice",
            f"git -C {main_ws} checkout -B main faz-1-e2e-slice",
        ):
            self.assertEqual(cg.evaluate_command(blocked, state_mod.build_context(plugin_root=sym_plug, cwd=wt)).decision, "deny", msg=blocked)

        # 6. Parametric maxReviewRounds (1, 2, 3) circuit breaker (exit 43) + providersLocked verdict-shopping guard
        fail_json = json.dumps({"verdict": "FAIL", "criticalCount": 0, "importantCount": 1, "summary": "Gap", "findings": [{"id": "F1", "severity": "Important", "file": "src/OrderSlice.cs", "line": 2, "ruleId": "AGR-001", "dimension": "d1", "message": "Fix doc"}]})
        for max_r in (1, 2, 3):
            (main_ws / ".harness" / "config.json").write_text(json.dumps({"review": {"maxReviewRounds": max_r}}), encoding="utf-8")
            c_loop = state_mod.build_context(plugin_root=sym_plug, cwd=wt)
            rev_mod.cmd_review(type("R", (), {"kind": "tdd", "provider": None, "model": None, "max_rounds": None, "plan": None, "allow_file": [], "target": [], "auto_stamp": False, "reset_rounds": True, "prepare": False, "resume": False, "record_file": None, "record_stdin": False, "agent_step_failed": None})(), c_loop)
            for r_idx in range(1, max_r + 1):
                with mock.patch.object(sys, "stdin", io.StringIO(fail_json)):
                    rr = rev_mod.cmd_review(type("R", (), {"kind": "tdd", "provider": None, "model": None, "max_rounds": None, "plan": None, "allow_file": [], "target": [], "auto_stamp": False, "reset_rounds": False, "prepare": False, "resume": False, "record_file": None, "record_stdin": True, "agent_step_failed": None})(), c_loop)
                if r_idx < max_r:
                    self.assertEqual(rr.exit_code, 1)
                    shop = rev_mod.cmd_review(type("R", (), {"kind": "tdd", "provider": "openrouter", "model": None, "max_rounds": None, "plan": None, "allow_file": [], "target": [], "auto_stamp": False, "reset_rounds": False, "prepare": False, "resume": False, "record_file": None, "record_stdin": False, "agent_step_failed": None})(), state_mod.build_context(plugin_root=sym_plug, cwd=wt, cli_overrides={"provider": "openrouter"}))
                    self.assertIn("locked", shop.summary)
                else:
                    self.assertEqual(rr.exit_code, EXIT_CIRCUIT_BREAKER)
            rev_mod.cmd_review(type("R", (), {"kind": "tdd", "provider": None, "model": None, "max_rounds": None, "plan": None, "allow_file": [], "target": [], "auto_stamp": False, "reset_rounds": True, "prepare": False, "resume": False, "record_file": None, "record_stdin": False, "agent_step_failed": None})(), c_loop)

        # 7. pre-pr-run (exit 44) -> agy-opus-workflow.py direct disk write -> PreToolUse/PostToolUse witness -> pre-pr-run --resume
        (main_ws / ".harness" / "config.json").write_text(json.dumps({"review": {"maxReviewRounds": 2}}), encoding="utf-8")
        stryker_rep = main_ws / ".harness" / "cache" / "stryker-pass.json"
        stryker_rep.parent.mkdir(parents=True, exist_ok=True)
        stryker_rep.write_text(json.dumps({"files": {"src/OrderSlice.cs": {"mutants": [{"status": "Killed", "mutatorName": "Arith", "location": {"start": {"line": 2}}}] * 9 + [{"status": "Survived", "mutatorName": "Cond", "location": {"start": {"line": 3}}}]}}}), encoding="utf-8")
        (main_ws / ".harness" / "mutation.json").write_text(json.dumps({
            "profile": "dotnet-stryker", "check": "true",
            "run": f"mkdir -p StrykerOutput/r && cp '{stryker_rep}' StrykerOutput/r/mutation-report.json",
        }), encoding="utf-8")

        ctx_wt = state_mod.build_context(plugin_root=sym_plug, cwd=wt)
        captured_cmds: list[list[str]] = []
        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "usage": {}, "result": 'VERDICT_JSON: {"verdict":"PASS","criticalCount":0,"importantCount":0,"summary":"ok","findings":[]}'}), stderr="")
        pack_tmp = rev_mod.build_review_context_pack(ctx_wt, kind="pre-pr", round_num=1, max_rounds=2, mode="full")
        with mock.patch("subprocess.run", side_effect=lambda c, **kw: (captured_cmds.append(list(c)), fake_proc)[1]):
            rev_mod._invoke_claude_cli(ctx_wt, "pre-pr", "full", 1, 2, "claude-opus-5-5", pack_tmp, "/usr/local/bin/claude")
        add_dirs = [captured_cmds[0][i + 1] for i, tok in enumerate(captured_cmds[0][:-1]) if tok == "--add-dir"]
        self.assertEqual(add_dirs, [str(ctx_wt.branch_state_dir)])
        self.assertNotIn(str(main_ws), add_dirs)
        ppr1 = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": "PLAN.md", "target": [], "resume": False, "json": False})(), ctx_wt)
        self.assertEqual(ppr1.exit_code, EXIT_AGENT_STEP_REQUIRED, msg=f"{ppr1.summary} {ppr1.details}")
        a_step = state_mod.read_json_file(ctx_wt.branch_state_dir / "agent-step.json")
        wf_script = Path(a_step["scriptPath"])

        pre_wf = self._call_hook(sym_plug, wt, "pre-tool", {"conversationId": "conv-e2e", "cwd": str(wt), "stepIdx": 21, "toolCall": {"name": "run_workflow", "args": {"ScriptPath": str(wf_script)}}})
        self.assertEqual(pre_wf, {})
        wf_stdout: list[str] = []
        async def _mock_opus(*_a, **_kw): return {"verdict": "PASS", "criticalCount": 0, "importantCount": 0, "summary": "Clean vertical slice.", "findings": []}
        ns = {"STEP_INDEX": 21, "agent": _mock_opus, "print": lambda *a: wf_stdout.append(" ".join(str(x) for x in a))}
        exec(compile("async def __wf():\n" + "\n".join("    " + ln for ln in wf_script.read_text(encoding="utf-8").splitlines()), str(wf_script), "exec"), ns)
        asyncio.run(ns["__wf"]())
        self._call_hook(sym_plug, wt, "post-tool", {"conversationId": "conv-e2e", "cwd": str(wt), "stepIdx": 21, "error": "", "result": wf_stdout[0], "toolCall": {"name": "run_workflow", "args": {"ScriptPath": str(wf_script)}}})
        self.assertTrue((ctx_wt.branch_state_dir / "workflow-executed.json").is_file())

        ppr2 = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": "PLAN.md", "target": [], "resume": True, "json": False})(), state_mod.build_context(plugin_root=sym_plug, cwd=wt))
        self.assertTrue(ppr2.ok, msg=f"{ppr2.summary} {ppr2.details}")

        # 8. Stamped local git -C <main> merge --ff-only -> OID-pinned PreToolUse -> physical ref-tx pass -> PostToolUse -> Stop -> clear-pr-audit ratchet
        merge_cmd = f"git -C {main_ws} merge --ff-only faz-1-e2e-slice"
        pre_m = self._call_hook(sym_plug, wt, "pre-tool", {"conversationId": "conv-e2e", "cwd": str(wt), "toolCall": {"name": "run_command", "args": {"CommandLine": merge_cmd}}})
        pinned_cmd = pre_m["overwrite"]["CommandLine"]
        feat_oid = state_mod.get_head_oid(wt)
        self.assertIn(feat_oid, pinned_cmd)
        subprocess.run(["git", "-C", str(main_ws), "merge", "--ff-only", feat_oid], env=env, check=True, capture_output=True)
        self._call_hook(sym_plug, wt, "post-tool", {"conversationId": "conv-e2e", "cwd": str(wt), "error": "", "result": "Fast-forward", "toolCall": {"name": "run_command", "args": {"CommandLine": pinned_cmd}}})
        self.assertTrue((ctx_wt.branch_state_dir / "pr-audit-pending.json").is_file())

        stop1 = self._call_hook(sym_plug, wt, "stop", {"conversationId": "conv-e2e", "cwd": str(wt), "terminationReason": "NO_TOOL_CALL", "continuationActive": False})
        self.assertEqual(stop1.get("decision"), "continue")

        ctx_main = state_mod.build_context(plugin_root=main_ws, cwd=main_ws)
        cr = stamps_mod.cmd_clear_pr_audit(type("C", (), {"verdict": "CHANGES_REQUESTED", "critical": 0, "important": 1, "dimensions": "d2", "branch": "faz-1-e2e-slice"})(), ctx_main)
        self.assertFalse(cr.ok)
        self.assertTrue((ctx_wt.branch_state_dir / "pr-audit-pending.json").is_file())
        cl_ok = stamps_mod.cmd_clear_pr_audit(type("C", (), {"verdict": "PASS", "critical": 0, "important": 0, "dimensions": "", "branch": "faz-1-e2e-slice"})(), state_mod.build_context(plugin_root=main_ws, cwd=main_ws))
        self.assertTrue(cl_ok.ok, msg=cl_ok.summary)
        self.assertFalse((ctx_wt.branch_state_dir / "pr-audit-pending.json").is_file())
        self.assertEqual(state_mod.read_json_file(ctx_wt.branch_state_dir / "pr-lifecycle.json")["status"], "closed")
        live_cfg = state_mod.read_json_file(main_ws / ".harness" / "config.json") or {}
        self.assertIn(2, live_cfg["review"]["prAuditorFullDimensions"])

        # 9. Post-merge evolve on tracked root AGENTS.md: clean harness/evolve-<id> branch ff-merge (add + prune) & --rollback
        gi_lines = [ln for ln in (main_ws / ".gitignore").read_text(encoding="utf-8").splitlines() if ln.strip() != "/AGENTS.md"]
        (main_ws / ".gitignore").write_text("\n".join(gi_lines) + "\n", encoding="utf-8")
        seeded_agents = state_mod.render_agents_md(
            state_mod.split_agents_md((main_ws / "AGENTS.md").read_text(encoding="utf-8")).user_section,
            "- [AGR-050] [review] Obsolete rule referencing deleted `src/RemovedLegacy.cs` module.",
        )
        (main_ws / "AGENTS.md").write_text(seeded_agents, encoding="utf-8")
        subprocess.run(["git", "switch", "-c", "seed-tracked-agents"], cwd=main_ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "add", ".gitignore", "AGENTS.md"], cwd=main_ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: track root AGENTS.md"], cwd=main_ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "main"], cwd=main_ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "merge", "--ff-only", "seed-tracked-agents"], cwd=main_ws, env=env, check=True, capture_output=True)

        ctx_evo = state_mod.build_context(plugin_root=main_ws, cwd=main_ws)
        prop_res = evolve_mod.cmd_evolve(type("E", (), {"check": False, "propose": True, "apply": None, "rollback": None, "close_branch": None, "json": False})(), ctx_evo)
        self.assertTrue(prop_res.ok)
        ag_prop = next(p for p in prop_res.data["proposals"] if p["target"] == "AGENTS.md")
        self.assertTrue(ag_prop["addedRules"] and ag_prop["removedRules"])

        app_res = evolve_mod.cmd_evolve(type("E", (), {"check": False, "propose": False, "apply": ag_prop["proposalId"], "rollback": None, "close_branch": None, "json": False})(), state_mod.build_context(plugin_root=main_ws, cwd=main_ws))
        self.assertTrue(app_res.ok, msg=app_res.summary)
        self.assertTrue(str(app_res.data["applyMode"]).startswith("ff_merged:harness/evolve-"))
        self.assertEqual(subprocess.run(["git", "status", "--porcelain", "--", "AGENTS.md"], cwd=main_ws, env=env, capture_output=True, text=True).stdout.strip(), "")
        evolved_after = (main_ws / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn("AGR-050", evolved_after)
        self.assertIn(ag_prop["addedRules"][0]["ruleId"], evolved_after)

        rb_res = evolve_mod.cmd_evolve(type("E", (), {"check": False, "propose": False, "apply": None, "rollback": app_res.data["evolutionId"], "close_branch": None, "json": False})(), state_mod.build_context(plugin_root=main_ws, cwd=main_ws))
        self.assertTrue(rb_res.ok, msg=rb_res.summary)
        self.assertIn("AGR-050", (main_ws / "AGENTS.md").read_text(encoding="utf-8"))
        subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=main_ws, env=env, check=True)


class AcceptanceCriteriaCertificationTests(unittest.TestCase):
    """Faz 5 Task 2: Automated certification of all 10 acceptance criteria in SPEC.md §11."""

    def setUp(self) -> None:
        self._cleanup: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for p in reversed(self._cleanup):
            shutil.rmtree(p, ignore_errors=True)

    def _new_target_project(self, prefix: str = "cert") -> tuple[Path, Path]:
        base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
        base.mkdir(parents=True, exist_ok=True)
        ws = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
        self._cleanup.append(ws)
        ws.mkdir(parents=True, exist_ok=True)
        env = _git_env()
        subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".gitignore").write_text(".agents/plugins/\n.harness/\n.worktrees/\ndocs/canon/\ndocs/superpowers/\ndocs/walkthroughs/\ndocs/parking-lot.md\n", encoding="utf-8")
        (ws / "README.md").write_text("# Target Project\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: init target project"], cwd=ws, env=env, check=True, capture_output=True)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        _copy_plugin_tree(mount)
        return ws, mount

    def test_ac01_to_ac03_live_golden_replay_zero_external_io_and_global_scope_rejection(self) -> None:
        from harness_lib import doctor as doctor_mod, hooks as hooks_mod, state as state_mod
        from test_core_and_plan import GOLDEN_RUNTIME_FIXTURES
        from test_review_mcp_and_ops import _build_bloated_jev_tools

        ws, mount = self._new_target_project("ac123")
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat/golden"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "a.py").write_text("x = 1\n", encoding="utf-8")
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-or-v1-certkey1234567890\nTYPESAFE_API_KEY=ts_live_certkey123456\n", encoding="utf-8")
        state_mod.install_reference_transaction(ws, strict=True)

        # AC1: Replay Faz 0 golden hook payloads against integrated hooks.py + Faz 4 assets
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        hp = json.loads(json.dumps(GOLDEN_RUNTIME_FIXTURES["hookPayloads"]).replace("<workspace>", str(ws)))
        for ev, key in (("session-start", "SessionStart"), ("pre-invocation", "PreInvocation"), ("pre-tool", "PreToolUse_read_file"), ("pre-tool", "PreToolUse_write_file"), ("pre-tool", "PreToolUse_edit_file"), ("pre-tool", "PreToolUse_call_mcp_tool"), ("stop", "Stop_initial"), ("stop", "Stop_continued")):
            out = json.loads(hooks_mod.cmd_hook(type("H", (), {"event": ev, "hook_payload": hp[key], "hook_raw_stdin": json.dumps(hp[key])})(), ctx).raw_stdout or "{}")
            self.assertNotEqual(out.get("decision"), "deny", msg=key)
            self.assertNotEqual(out.get("decision"), "force_ask", msg=key)

        # AC3: Global / external plugin path rejected across doctor, SessionStart, and PreToolUse
        ext_plug = REPO_ROOT / ".harness" / "cache" / "test-workspaces" / f"global-ext-{uuid.uuid4().hex[:8]}"
        self._cleanup.append(ext_plug)
        _copy_plugin_tree(ext_plug)
        bad_ctx = state_mod.build_context(plugin_root=ext_plug, cwd=ws)
        bad_doc = doctor_mod.cmd_doctor(type("D", (), {"fix": False, "dry_run": False, "yes": False, "only": None, "json": False})(), bad_ctx)
        self.assertFalse(bad_doc.ok)
        self.assertEqual({c["name"]: c["status"] for c in bad_doc.data["checks"]}["project_scope"], "FAIL")
        ss_ext = subprocess.run([sys.executable, str(ext_plug / "scripts" / "harness.py"), "hook", "session-start"], cwd=ws, env=env, input=json.dumps({"cwd": str(ws)}), capture_output=True, text=True, check=True)
        self.assertIn("Global or external installation rejected", ss_ext.stdout)
        pt_ext = subprocess.run([sys.executable, str(ext_plug / "scripts" / "harness.py"), "hook", "pre-tool"], cwd=ws, env=env, input=json.dumps({"cwd": str(ws), "toolCall": {"name": "write_file", "args": {"Path": "a.py", "Content": "y"}}}), capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(pt_ext.stdout)["decision"], "deny")

        # AC2: Provable zero outside-project file access under sys.addaudithook for both harness.py and run-jev-mcp.py
        fake_jev = ws / ".harness" / "cache" / "fake_jev.py"
        fake_jev.parent.mkdir(parents=True, exist_ok=True)
        fake_jev.write_text(
            f"import json, sys\nTOOLS = {_build_bloated_jev_tools()!r}\n"
            "for ln in sys.stdin:\n"
            "    if ln.strip(): m = json.loads(ln); sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'tools':TOOLS} if m.get('method')=='tools/list' else {'ok':True}})+'\\n'); sys.stdout.flush()\n",
            encoding="utf-8",
        )
        shome, stmp, snpm = ws / ".harness" / "cache" / "home", ws / ".harness" / "cache" / "tmp", ws / ".harness" / "cache" / "npm"
        for d in (shome, stmp, snpm):
            d.mkdir(parents=True, exist_ok=True)
        audit_script = (
            "import importlib.util, io, json, os, sys\n"
            f"WS = {str(ws.resolve())!r}\n"
            "ALLOWED = (WS, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _audit(ev, args):\n"
            "    if ev in EVENTS and args and not isinstance(args[0], int):\n"
            "        raw = os.fsdecode(args[0])\n"
            "        rp = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw))\n"
            "        if not any(rp == a or rp.startswith(a.rstrip('/') + '/') for a in ALLOWED): VIOLATIONS.append((ev, rp))\n"
            "sys.addaudithook(_audit)\n"
            f"sys.path.insert(0, {str((mount / 'scripts').resolve())!r})\n"
            "import harness\n"
            "assert harness.main(['doctor', '--fix', '--only', 'agents-md', '--json']) == 0\n"
            "assert harness.main(['track', '--class', 'small_change', '--json']) == 0\n"
            "assert harness.main(['security-scope', '--json']) == 0\n"
            "assert harness.main(['evolve', '--propose', '--json']) == 0\n"
            "assert harness.main(['retro', '--json']) == 0\n"
            "for ev, pl in [('session-start', {'conversationId':'c0','cwd':WS}), ('pre-invocation', {'conversationId':'c0','cwd':WS}), ('pre-tool', {'conversationId':'c0','cwd':WS,'toolCall':{'name':'read_file','args':{'Path':'README.md'}}}), ('stop', {'conversationId':'c0','cwd':WS,'terminationReason':'TERMINAL_STEP_TYPE'})]:\n"
            "    sys.stdin, sys.stdout = io.StringIO(json.dumps(pl)), io.StringIO()\n"
            "    assert harness.main(['hook', ev]) == 0\n"
            f"spec = importlib.util.spec_from_file_location('rjm', {str((mount / 'scripts' / 'run-jev-mcp.py').resolve())!r})\n"
            "rjm = importlib.util.module_from_spec(spec); spec.loader.exec_module(rjm)\n"
            "in_b = io.BytesIO(b'{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/list\"}\\n{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"jev_check\"}}\\n')\n"
            "out_b = io.BytesIO()\n"
            f"assert rjm.run_bridge(stdin_buf=in_b, stdout_buf=out_b, cmd_override=[sys.executable, {str(fake_jev.resolve())!r}]) == 0\n"
            "lines = [x for x in out_b.getvalue().splitlines() if x.strip()]\n"
            "assert len(lines[0]) <= 3500 and not VIOLATIONS, (len(lines[0]), VIOLATIONS)\n"
        )
        sandbox_env = _git_env({
            "HOME": str(shome), "TMPDIR": str(stmp), "NPM_CONFIG_CACHE": str(snpm),
            "NPM_CONFIG_USERCONFIG": str(snpm / "npmrc"), "PATH": "/usr/bin:/bin",
        })
        ap = subprocess.run([sys.executable, "-c", audit_script], cwd=ws, env=sandbox_env, capture_output=True, text=True, timeout=20)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")

    def test_ac04_to_ac10_ceremonies_budgets_anti_bloat_nano_files_and_token_economy(self) -> None:
        import importlib.util
        from harness_lib import (
            EXIT_PROVIDER_UNAVAILABLE, command_guard as cg, config as cfg_mod,
            doctor as doctor_mod, evolve as evolve_mod, hooks as hooks_mod,
            plan_guard as pg, review as rev_mod, stamps as stamps_mod, state as state_mod,
        )
        from harness_lib.mutation import discover as mut_discover
        from test_review_mcp_and_ops import _build_bloated_jev_tools

        # AC4: Default provider chain, OpenRouter model, force_ask on upward --max-rounds / --provider, and exit 42 when none ready
        self.assertEqual(cfg_mod.DEFAULT_CONFIG["review"]["providers"], ["agy_opus", "claude_cli", "openrouter"])
        self.assertEqual(cfg_mod.DEFAULT_CONFIG["review"]["openrouterModel"], "nvidia/nemotron-3-ultra-550b-a55b:free")
        self.assertEqual(cfg_mod.DEFAULT_CONFIG["review"]["maxReviewRounds"], 2)

        ws, mount = self._new_target_project("ac410")
        env = _git_env()
        state_mod.install_reference_transaction(ws, strict=True)
        subprocess.run(["git", "switch", "-c", "feat/cert"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "README.md").write_text("# Updated Without Glossary\n\nBody text.\n", encoding="utf-8")
        (ws / "domain.py").write_text("def calc_tier() -> str:\n    return 'PackageType'\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md", "domain.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: update readme and domain"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "docs" / "canon").mkdir(parents=True, exist_ok=True)
        (ws / "docs" / "canon" / "glossary.md").write_text("# Glossary\n| Term | TR | Context | Invariant | Forbidden Aliases |\n|---|---|---|---|---|\n| `SubscriptionTier` | Seviye | Billing | VO | `PackageType` |\n", encoding="utf-8")

        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin", "OPENROUTER_API_KEY": ""}):
            ctx0 = state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": "/usr/bin:/bin", "OPENROUTER_API_KEY": ""})
            self.assertFalse(doctor_mod.cmd_doctor(type("D", (), {"fix": False, "dry_run": False, "yes": False, "only": None, "json": False})(), ctx0).ok)
            r42 = rev_mod.cmd_review(type("R", (), {"kind": "pre-pr", "provider": None, "model": None, "max_rounds": None, "plan": None, "allow_file": [], "target": [], "auto_stamp": False, "reset_rounds": False, "prepare": False, "resume": False, "record_file": None, "record_stdin": False, "agent_step_failed": None})(), ctx0)
            self.assertEqual(r42.exit_code, EXIT_PROVIDER_UNAVAILABLE)

        cli = f"python3 {mount / 'scripts' / 'harness.py'}"
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --max-rounds 3", ctx).decision, "force_ask")
        self.assertEqual(cg.evaluate_command(f"{cli} review --kind pre-pr --provider openrouter", ctx).decision, "force_ask")

        # AC5: glossary & walkthrough default "off" non-blocking (while forbiddenAliases stays active), "on" strictly enforced
        self.assertEqual((ctx.config["glossary"], ctx.config["walkthrough"]), ("off", "off"))
        pack_p = rev_mod.build_review_context_pack(ctx, kind="pre-pr", round_num=1, max_rounds=2, mode="full")
        self.assertIn("forbidden alias `PackageType` -> use canonical `SubscriptionTier`", pack_p.read_text(encoding="utf-8"))
        sha, h_oid, now = state_mod.compute_code_tree_sha(ws), state_mod.get_head_oid(ws), state_mod.utc_now_iso()
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 1.0})(), ctx)
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", {"verdict": "PASS", "codeTreeSha": sha, "headOid": h_oid, "provider": "openrouter", "model": "m", "criticalCount": 0, "importantCount": 0, "timestamp": now})
        state_mod.atomic_write_json(ctx.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": sha, "score": 95.0, "threshold": 70, "timestamp": now})
        self.assertTrue(stamps_mod.verify_pr_stamps(ctx).ok)

        (ws / ".harness" / "config.json").write_text(json.dumps({"glossary": "on", "walkthrough": "on"}), encoding="utf-8")
        ctx_on = state_mod.build_context(plugin_root=mount, cwd=ws)
        w_deny = json.loads(hooks_mod.cmd_hook(type("H", (), {"event": "pre-tool", "hook_payload": {"conversationId": "c5", "toolCall": {"name": "write_file", "args": {"Path": str(ws / "README.md"), "Content": "# Missing Glossary\n"}}}, "hook_raw_stdin": "{}"})(), ctx_on).raw_stdout or "{}")
        self.assertEqual(w_deny.get("decision"), "deny")
        self.assertIn("missing-glossary", stamps_mod.verify_pr_stamps(ctx_on).summary)
        (ws / ".harness" / "config.json").write_text(json.dumps({"glossary": "off", "walkthrough": "on"}), encoding="utf-8")
        self.assertIn("walkthrough", stamps_mod.verify_pr_stamps(state_mod.build_context(plugin_root=mount, cwd=ws)).summary)

        # AC6, AC7, AC8: 7-language consolidated mutation profiles & untouchable security floor
        profs, order = mut_discover.load_profiles()
        self.assertEqual(len(order), 7)
        for untouchable in ("hooks.json", "scripts/harness_lib/command_guard.py", "scripts/harness_lib/shell_parser.py", ".harness/secrets.env"):
            self.assertFalse(evolve_mod.validate_proposal_security_floor({"target": untouchable, "kind": "file"}, ctx.config)[0])
        self.assertFalse(evolve_mod.validate_proposal_security_floor({"target": ".harness/config.json", "kind": "config", "patch": {"mutationThreshold": 65}}, ctx.config)[0])
        self.assertFalse(evolve_mod.validate_proposal_security_floor({"target": ".harness/config.json", "kind": "config", "patch": {"review": {"maxReviewRounds": 0}}}, ctx.config)[0])

        # AC9 & AC10: Self-validate real PLAN.md + all Faz 4 assets, nanoFileCount == 0, <= 3500B MCP schema, and < 8000-token fixed budget
        _, main_repo_root, _ = state_mod.resolve_git_roots(REPO_ROOT)
        eff_main_repo = main_repo_root or REPO_ROOT
        ctx_self = state_mod.build_context(plugin_root=REPO_ROOT, cwd=REPO_ROOT)
        if (eff_main_repo / "PLAN.md").is_file():
            vp = pg.cmd_validate_plan(type("VP", (), {"plan": "PLAN.md", "check_assets": True})(), ctx_self)
            self.assertTrue(vp.ok, msg=f"{vp.summary} {vp.details}")
        else:
            self.assertEqual(pg.validate_repository_assets(REPO_ROOT), [])

        py_prod_files = sorted((REPO_ROOT / "scripts").rglob("*.py"))
        self.assertGreaterEqual(len(py_prod_files), 17)
        nano_files = [str(p.relative_to(REPO_ROOT)) for p in py_prod_files if len(p.read_text(encoding="utf-8").splitlines()) < 35]
        self.assertEqual(nano_files, [], msg=f"Production nano-files (<35 lines) detected: {nano_files}")

        plat_txt = (REPO_ROOT / "skills" / "spec-governance" / "references" / "platform-contracts.md").read_text(encoding="utf-8")
        self.assertTrue("co-locat" in plat_txt.lower() and "docstring" in plat_txt.lower())

        spec = importlib.util.spec_from_file_location("run_jev_mcp_cert", REPO_ROOT / "scripts" / "run-jev-mcp.py")
        assert spec is not None and spec.loader is not None
        rjm_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rjm_mod)
        compressed = rjm_mod.compress_tools_list_response({"jsonrpc": "2.0", "id": 1, "result": {"tools": _build_bloated_jev_tools(extra_props=10)}})
        compressed_bytes = len(json.dumps(compressed, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        self.assertLessEqual(compressed_bytes, 3500)
        self.assertNotIn("alps-graphify", json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"])

        rules_bytes = len((REPO_ROOT / "rules" / "AGENTS.md").read_bytes())
        self.assertLessEqual(rules_bytes, 3072)
        if (eff_main_repo / "AGENTS.md").is_file():
            raw_root_ag = (eff_main_repo / "AGENTS.md").read_bytes()
            self.assertLessEqual(len(raw_root_ag), 6144)
            self.assertLessEqual(state_mod.split_agents_md(raw_root_ag.decode("utf-8")).evolved_bytes, 3072)

        for smd in sorted((REPO_ROOT / "skills").glob("*/SKILL.md")):
            fm, err = pg._parse_frontmatter(smd.read_text(encoding="utf-8"))
            self.assertIsNotNone(fm, msg=f"{smd}: {err}")
            self.assertLessEqual(len(str(fm["description"])), 140, msg=str(smd))

        budget = doctor_mod.compute_fixed_context_budget(ctx_self)
        self.assertEqual(budget["status"], "OK")
        self.assertLess(budget["estimatedTokens"], 8000)
        self.assertLess(budget["estimatedTokens"], 20000)


if __name__ == "__main__":
    unittest.main()
