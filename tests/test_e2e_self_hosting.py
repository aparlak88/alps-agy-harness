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
        pre_inv_metrics = [m["durationMs"] for m in state_mod.read_metrics(main_ws) if m.get("kind") == "hook_latency_ms" and m.get("event") == "pre-invocation"]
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


if __name__ == "__main__":
    unittest.main()
