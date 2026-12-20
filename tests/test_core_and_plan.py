from __future__ import annotations

import io, json, os, shutil, subprocess, sys, time, types, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

GOLDEN_RUNTIME_FIXTURES = {
    "runtimeCapabilities": {
        "schemaVersion": 1, "verifiedAt": "2026-12-20T00:55:00Z", "pluginAgentsDiscoverySupported": True,
        "agentFrontmatterAllowedKeys": ["name", "description", "subagent", "mainAgent", "enableMcpTools", "tools"],
        "agentFrontmatterRejectedKeys": ["model", "mcpServers", "color"], "mcpServerNamespacePattern": "<pluginDir>_<serverName>",
        "agyOpusSupported": False, "workflowDirectWriteSupported": True, "postToolUseSeesWorkflowFiles": True,
        "preToolUseOverwriteSupported": True, "preInvocationInjectSupported": True, "sessionStartUserMarkdownSupported": True,
        "postToolUseOverwriteResultSupported": True, "stopContinueSupported": True, "mcpDisabledFieldSupported": True,
        "worktreeSymlinkPluginSupported": True,
        "toolNames": {"write": "write_file", "edit": "edit_file", "read": "read_file", "command": "run_command", "subagent": "invoke_subagent", "workflow": "run_workflow", "mcp": "call_mcp_tool"},
    },
    "goNoGoMatrix": {
        "surface1_agentsDiscoveryAndMcp": {"status": "GO", "decision": "Use strict agents/*.md keys (enableMcpTools: true); omit model/mcpServers."},
        "surface2_runWorkflowOpusSelection": {"status": "FALLBACK", "decision": "run_workflow rejects claude-opus-5-5; lock agyOpusSupported=false -> claude_cli -> openrouter."},
        "surface3_runWorkflowDirectWriteAndPostToolTiming": {"status": "GO", "decision": "Workflow python3 writes workflow-verdict.json before synchronous PostToolUse fires (STEP_INDEX == stepIdx)."},
        "surface4_preToolUseOverwrite": {"status": "GO", "decision": "PreToolUse shallow overwrite on CommandLine executes modified command."},
        "surface5_preInvocationSystemMessage": {"status": "GO", "decision": "PreInvocation injectSteps[].systemMessage with invocationNum works idempotently."},
        "surface6_sessionStartUserMarkdown": {"status": "GO", "decision": "SessionStart injectSteps[].systemMessage.metadata.user_markdown renders zero-token UI markdown."},
        "surface7_postToolUseOverwriteResult": {"status": "GO", "decision": "PostToolUse overwriteResult replaces tool output when error is empty."},
        "surface8_stopContinueAndStdinFields": {"status": "GO", "decision": "Stop receives conversationId/executionNum/terminationReason/continuationActive and honors decision=continue."},
        "surface9_strictManifestsAndWorktreeSymlink": {"status": "GO", "decision": "Logo-free plugin.json, mcp_config.json disabled:true, and worktree symlink plugin mount load cleanly."},
    },
    "hookPayloads": {
        "SessionStart": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "SessionStart", "modelName": "gemini-3.5-flash-lite", "workspacePaths": ["<workspace>"]},
        "PreInvocation": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreInvocation", "initialNumSteps": 1, "invocationNum": 0, "workspacePaths": ["<workspace>"]},
        "PreToolUse_run_command": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 4, "toolCall": {"id": "call_1", "name": "run_command", "args": {"CommandLine": "pytest -q"}}, "workspacePaths": ["<workspace>"]},
        "PreToolUse_write_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 5, "toolCall": {"id": "call_2", "name": "write_file", "args": {"Content": "x", "Overwrite": True, "Path": "<workspace>/a.py"}}, "workspacePaths": ["<workspace>"]},
        "PreToolUse_edit_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 6, "toolCall": {"id": "call_3", "name": "edit_file", "args": {"Path": "<workspace>/a.py", "Target": "x", "Replacement": "y"}}, "workspacePaths": ["<workspace>"]},
        "PreToolUse_read_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 7, "toolCall": {"id": "call_4", "name": "read_file", "args": {"Path": "<workspace>/a.py"}}, "workspacePaths": ["<workspace>"]},
        "PreToolUse_run_workflow": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 10, "toolCall": {"id": "call_5", "name": "run_workflow", "args": {"ScriptPath": "<workspace>/.harness/state/feat/agy-opus-workflow.py"}}, "workspacePaths": ["<workspace>"]},
        "PreToolUse_call_mcp_tool": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "hookEventName": "PreToolUse", "stepIdx": 11, "toolCall": {"id": "call_6", "name": "call_mcp_tool", "args": {"ServerName": "alps-agy-harness_alps-jev", "ToolName": "jev_ask", "Arguments": {}}}, "workspacePaths": ["<workspace>"]},
        "PostToolUse_run_workflow": {"conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "error": "", "hookEventName": "PostToolUse", "stepIdx": 10, "toolCall": {"id": "call_5", "name": "run_workflow", "args": {"ScriptPath": "<workspace>/.harness/state/feat/agy-opus-workflow.py"}}, "workspacePaths": ["<workspace>"]},
        "Stop_initial": {"continuationActive": False, "conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "executionNum": 0, "fullyIdle": True, "hookEventName": "Stop", "terminationReason": "TERMINAL_STEP_TYPE", "workspacePaths": ["<workspace>"]},
        "Stop_continued": {"continuationActive": True, "conversationId": "00000000-0000-4000-8000-000000000001", "cwd": "<workspace>", "executionNum": 1, "fullyIdle": True, "hookEventName": "Stop", "terminationReason": "TERMINAL_STEP_TYPE", "workspacePaths": ["<workspace>"]},
    },
}
def _git_env() -> dict[str, str]:
    return {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
def _make_hermetic_git_repo(prefix: str = "proj") -> Path:
    base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    base.mkdir(parents=True, exist_ok=True)
    ws = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "chore: root"], cwd=ws, env=env, check=True, capture_output=True)
    return ws
class LiveRuntimeGoldenFixturesTests(unittest.TestCase):
    def test_nine_surface_go_no_go_matrix_and_golden_payloads(self) -> None:
        matrix = GOLDEN_RUNTIME_FIXTURES["goNoGoMatrix"]
        self.assertEqual(len(matrix), 9)
        for key, entry in matrix.items():
            self.assertIn(entry["status"], ("GO", "FALLBACK"), msg=key)
            self.assertTrue(entry["decision"].strip(), msg=key)
        caps = GOLDEN_RUNTIME_FIXTURES["runtimeCapabilities"]
        self.assertFalse(caps["agyOpusSupported"])
        for flag in ("workflowDirectWriteSupported", "postToolUseSeesWorkflowFiles", "preToolUseOverwriteSupported", "preInvocationInjectSupported", "sessionStartUserMarkdownSupported", "postToolUseOverwriteResultSupported", "stopContinueSupported", "mcpDisabledFieldSupported", "worktreeSymlinkPluginSupported"):
            self.assertTrue(caps[flag], msg=flag)
        payloads = GOLDEN_RUNTIME_FIXTURES["hookPayloads"]
        self.assertEqual(payloads["PreToolUse_run_workflow"]["stepIdx"], payloads["PostToolUse_run_workflow"]["stepIdx"])
        self.assertEqual(set(caps["toolNames"].values()), {"write_file", "edit_file", "read_file", "run_command", "invoke_subagent", "run_workflow", "call_mcp_tool"})
class RootManifestsAndGitignoreTests(unittest.TestCase):
    def test_gitignore_and_strict_antigravity_manifests(self) -> None:
        for rel in ("AGENTS.md", ".agents/plugins/alps-agy-harness/plugin.json", ".harness/config.json", ".harness/secrets.env", ".worktrees/faz-1-hooks-security/plugin.json", "SPEC.md", "PLAN.md", "harness_analysis.md", "docs/canon/glossary.md", "docs/superpowers/specs/design.md", "docs/walkthroughs/2026-12-20-demo.md", "docs/parking-lot.md"):
            self.assertEqual(subprocess.run(["git", "check-ignore", "-q", rel], cwd=REPO_ROOT).returncode, 0, msg=rel)
        for rel in ("rules/AGENTS.md", "plugin.json", "hooks.json", "mcp_config.json"):
            self.assertNotEqual(subprocess.run(["git", "check-ignore", "-q", rel], cwd=REPO_ROOT).returncode, 0, msg=rel)

        pdata = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        self.assertTrue(set(pdata.keys()).issubset({"name", "description", "logo", "suggestedPrompts", "displayName", "version", "author", "homepage", "repository", "disabled"}))
        self.assertEqual(pdata["name"], "alps-agy-harness")
        self.assertNotIn("logo", pdata)

        servers = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]
        self.assertIn("alps-jev", servers)
        self.assertNotIn("alps-graphify", servers)
        self.assertIs(servers["alps-xcodebuild"].get("disabled"), True)

    def test_hooks_json_fail_closed_envelopes_when_python_missing(self) -> None:
        spec = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))["alps-agy-harness"]
        self.assertEqual(spec["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(spec["PostToolUse"][0]["matcher"], "run_command|run_workflow")
        cmds = {"SessionStart": spec["SessionStart"][0]["command"], "PreInvocation": spec["PreInvocation"][0]["command"], "PreToolUse": spec["PreToolUse"][0]["hooks"][0]["command"], "PostToolUse": spec["PostToolUse"][0]["hooks"][0]["command"], "Stop": spec["Stop"][0]["command"]}
        for ev, cmd in cmds.items():
            proc = subprocess.run(["/bin/sh", "-c", cmd], cwd=REPO_ROOT, env={"PATH": "/nonexistent"}, input="{}", capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=ev)
            parsed = json.loads(proc.stdout)
            self.assertEqual(parsed["decision"], "deny") if ev == "PreToolUse" else (self.assertIn("injectSteps", parsed) if ev == "SessionStart" else self.assertEqual(parsed, {}))
class CoreContractsAndRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()
    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _new_repo(self, prefix: str = "core") -> Path:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        return ws

    def test_frozen_schemas_commands_and_jit_helpers(self) -> None:
        import harness_lib as hl

        self.assertEqual((len(hl.COMMANDS), len(hl.STAMP_SCHEMAS)), (21, 14))
        self.assertEqual((hl.EXIT_PROVIDER_UNAVAILABLE, hl.EXIT_CIRCUIT_BREAKER, hl.EXIT_AGENT_STEP_REQUIRED), (42, 43, 44))
        self.assertIn("ruleId", hl.VERDICT_SCHEMA["properties"]["findings"]["items"]["properties"])
        self.assertEqual(hl.normalize_rel_path("./.gitignore"), ".gitignore")
        self.assertTrue(hl.validate_stamp_payload("runtime-capabilities", GOLDEN_RUNTIME_FIXTURES["runtimeCapabilities"])[0])
        self.assertFalse(hl.validate_stamp_payload("review-rounds-bogus", {"kind": "bogus"})[0])
        self.assertEqual(hl.detect_platform_for_path("src/Order/CreateOrder.cs"), "dotnet")
        self.assertEqual(hl.extract_jit_block("<!-- JIT_START:dotnet -->\nPure domain\n<!-- JIT_END:dotnet -->", "dotnet"), "Pure domain")

    def test_config_precedence_downward_env_rounds_and_full_path_globs(self) -> None:
        from harness_lib import config as cfg_mod

        ws = self._new_repo("cfg")
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "config.json").write_text(json.dumps({"review": {"maxReviewRounds": 2}}), encoding="utf-8")
        self.assertEqual(cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "4"})[0]["review"]["maxReviewRounds"], 2)
        self.assertEqual(cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "1"})[0]["review"]["maxReviewRounds"], 1)
        ovr, reasons = cfg_mod.is_provider_override(ws, cli_provider="openrouter", cli_model="custom/m", cli_max_rounds=2, env={"HARNESS_MAX_REVIEW_ROUNDS": "1"})
        self.assertTrue(ovr)
        self.assertEqual(set(reasons), {"--provider", "--model", "--max-rounds"})
        cfg_def, _ = cfg_mod.load_config(ws, env={})
        self.assertTrue(cfg_mod.is_budget_excluded("AGENTS.md", cfg_def))
        self.assertFalse(cfg_mod.is_budget_excluded("rules/AGENTS.md", cfg_def))
        with self.assertRaises(cfg_mod.ConfigValidationError):
            cfg_mod.load_config(ws, cli_overrides={"model": "--evil-flag"}, env={})

    def test_install_scope_modes_secrets_and_agents_md_integrity(self) -> None:
        from harness_lib import config as cfg_mod, state as state_mod

        ws = self._new_repo("scope")
        _, main_root, common_dir = state_mod.resolve_git_roots(ws)
        assert main_root is not None
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True)
        self.assertEqual(cfg_mod.validate_install_scope(mount, ws, main_root, common_dir)[1], "target_project")
        ext_dir = REPO_ROOT / ".harness" / "cache" / "fake-global"
        ext_dir.mkdir(parents=True, exist_ok=True)
        self._created_dirs.append(ext_dir)
        self.assertEqual(cfg_mod.validate_install_scope(ext_dir, ws, main_root, common_dir)[1], "invalid")

        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text('OPENROUTER_API_KEY="sk-or-secret"\n', encoding="utf-8")
        readiness = cfg_mod.provider_readiness(ws, env={"PATH": ""})
        self.assertTrue(readiness["openrouter"]["ready"])
        self.assertNotIn("sk-or-secret", json.dumps(readiness))

        rendered = state_mod.render_agents_md("# Rules\n\n## Proje Temel Kuralları\n- Pure domain.", "- [AGR-001] [review] Check DTOs.")
        sp = state_mod.split_agents_md(rendered)
        self.assertTrue(sp.has_markers and sp.marker_valid and len(sp.evolved_sha256) == 64)
        self.assertFalse(state_mod.split_agents_md(rendered.replace("<!-- HARNESS_EVOLVED_END -->", "")).marker_valid)
        with self.assertRaises(ValueError):
            state_mod.render_agents_md("# Rules", "x" * 3200)

    def test_reference_transaction_lock_chaining_and_external_hookspath_refusal(self) -> None:
        from harness_lib import state as state_mod

        # 1. External/global core.hooksPath MUST be refused without writing outside repo
        ws_ext = self._new_repo("reftx-ext")
        env = _git_env()
        ext_hooks = REPO_ROOT / ".harness" / "cache" / f"ext-hooks-{uuid.uuid4().hex[:6]}"
        self._created_dirs.append(ext_hooks)
        subprocess.run(["git", "config", "core.hooksPath", str(ext_hooks)], cwd=ws_ext, env=env, check=True)
        with self.assertRaises(RuntimeError):
            state_mod.install_reference_transaction(ws_ext)
        self.assertEqual(state_mod.install_reference_transaction(ws_ext, strict=False), "external_hooks_path")
        self.assertFalse(ext_hooks.exists())
        self.assertFalse(state_mod.is_reference_transaction_installed(ws_ext))

        # 2. Existing executable #!/usr/bin/env bash user hook is chained preserving bash shebang
        ws = self._new_repo("reftx")
        user_hook = ws / ".git" / "hooks" / "reference-transaction"
        user_hook.write_text("#!/usr/bin/env bash\n_arr=(1 2)\nexit 0\n", encoding="utf-8")
        user_hook.chmod(0o755)
        self.assertEqual(state_mod.install_reference_transaction(ws, strict=True), "chained")
        self.assertTrue(user_hook.read_text(encoding="utf-8").startswith("#!/usr/bin/env bash\n"))
        self.assertTrue(state_mod.is_reference_transaction_installed(ws))

        # Direct commit on main blocked, feature branch --ff-only merge allowed, rewind blocked
        (ws / "direct.txt").write_text("blocked\n", encoding="utf-8")
        subprocess.run(["git", "add", "direct.txt"], cwd=ws, env=env, check=True)
        self.assertNotEqual(subprocess.run(["git", "commit", "-m", "direct"], cwd=ws, env=env, capture_output=True).returncode, 0)
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=ws, env=env, check=True, capture_output=True)

        subprocess.run(["git", "switch", "-c", "faz-1-feat"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "feat.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "feat.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: ok"], cwd=ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "main"], cwd=ws, env=env, check=True, capture_output=True)
        self.assertEqual(subprocess.run(["git", "merge", "--ff-only", "faz-1-feat"], cwd=ws, env=env, capture_output=True).returncode, 0)
        self.assertNotEqual(subprocess.run(["git", "reset", "--hard", "HEAD~1"], cwd=ws, env=env, capture_output=True).returncode, 0)

    def test_stamps_quick_fix_deny_on_breach_and_clear_pr_audit_branch_isolation(self) -> None:
        from harness_lib import VERIFY_STATUS_BUDGET_EXCEEDED, VERIFY_STATUS_OK, VERIFY_STATUS_STAMP_MISSING, stamps as stamps_mod, state as state_mod

        ws = self._new_repo("stamps")
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat-auth"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "service.py").write_text("def login() -> bool:\n    return True\n", encoding="utf-8")
        subprocess.run(["git", "add", "service.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: login"], cwd=ws, env=env, check=True, capture_output=True)

        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True)
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)

        # Over-budget quick_fix MUST return STAMP_MISSING (hard deny), NOT BUDGET_EXCEEDED
        stamps_mod.cmd_quick_fix(type("A", (), {"confidence": 0.9})(), ctx)
        qf_res = stamps_mod.verify_pr_stamps(ctx)
        self.assertEqual(qf_res.status, VERIFY_STATUS_STAMP_MISSING)
        self.assertIn("quick-fix-over-budget", qf_res.summary)

        # Reviewed track exceeding LOC returns BUDGET_EXCEEDED when stamps are valid
        stamps_mod.cmd_track(type("A", (), {"track_class": "small_change", "confidence": 0.9})(), ctx)
        sha, head_oid, now = state_mod.compute_code_tree_sha(ws), state_mod.get_head_oid(ws), state_mod.utc_now_iso()
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", {"verdict": "PASS", "codeTreeSha": sha, "headOid": head_oid, "provider": "openrouter", "model": "m", "criticalCount": 0, "importantCount": 0, "timestamp": now})
        # Stamp with lowered threshold=10 must still fail against config threshold=70
        state_mod.atomic_write_json(ctx.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": sha, "score": 50.0, "threshold": 10, "timestamp": now})
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_STAMP_MISSING)

        state_mod.atomic_write_json(ctx.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": sha, "score": 85.0, "threshold": 70, "timestamp": now})
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_OK)

        t_data = state_mod.read_json_file(ctx.branch_state_dir / "track.json")
        t_data["maxNewFiles"] = 0
        state_mod.atomic_write_json(ctx.branch_state_dir, "track.json", t_data)
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_BUDGET_EXCEEDED)

        # clear-pr-audit --branch wrong-branch must FAIL without clearing feat-auth or writing escapeCount
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-audit-pending.json", {"branch": "feat-auth", "headOid": head_oid, "codeTreeSha": sha, "mode": "local", "conversationId": "c1", "timestamp": now})
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-lifecycle.json", {"branch": "feat-auth", "headOid": head_oid, "mode": "local", "status": "open", "timestamp": now})
        wrong = stamps_mod.cmd_clear_pr_audit(type("C", (), {"verdict": "PASS", "critical": 0, "important": 0, "dimensions": "", "branch": "other-branch"})(), ctx)
        self.assertFalse(wrong.ok)
        self.assertTrue((ctx.branch_state_dir / "pr-audit-pending.json").is_file())
        self.assertEqual(state_mod.read_metrics(ws), [])

        cres = stamps_mod.cmd_clear_pr_audit(type("C", (), {"verdict": "PASS", "critical": 0, "important": 0, "dimensions": "d2,d5", "branch": "feat-auth"})(), ctx)
        self.assertTrue(cres.ok)
        self.assertEqual(state_mod.read_json_file(ctx.branch_state_dir / "pr-lifecycle.json")["status"], "closed")
        kinds = [m["kind"] for m in state_mod.read_metrics(ws)]
        self.assertEqual(kinds, ["escapeCount", "lifecycle_closed"])

    def test_hook_single_json_on_ok_false_watchdog_alarm_scope_gate_and_audithook(self) -> None:
        import harness
        from harness_lib import GateResult

        # 1. Positional hook detection: non-hook commands with 'hook' argument do NOT enter hook mode
        self.assertIsNone(harness._detect_hook_event(["quiet", "build", "--", "npm", "run", "hook"]))
        self.assertEqual(harness._detect_hook_event(["--json", "hook", "pre-tool"]), "pre-tool")

        # 2. cmd_hook returning ok=False (even with raw_stdout="{}") exits 0 and emits ONE valid deny JSON; outside cwd ignored
        fake_hooks = types.ModuleType("harness_lib.hooks")
        fake_hooks.cmd_hook = lambda args, ctx: GateResult(ok=False, gate="hook", summary="blocked-by-guard", raw_stdout="{}")
        buf = io.StringIO()
        with mock.patch.dict(sys.modules, {"harness_lib.hooks": fake_hooks}), mock.patch.object(sys, "stdin", io.StringIO('{"cwd":"/nonexistent"}')), mock.patch.object(sys, "stdout", buf):
            rc = harness.main(["hook", "pre-tool"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())["decision"], "deny")

        # 2b. Global/invalid plugin path in hook mode short-circuits without dispatching or writing .harness outside project
        fake_global = REPO_ROOT / ".harness" / "cache" / f"global-plug-{uuid.uuid4().hex[:6]}"
        shutil.copytree(SCRIPTS_DIR, fake_global / "scripts")
        self._created_dirs.append(fake_global)
        ws_ext_hook = self._new_repo("exthook")
        g_proc = subprocess.run([sys.executable, str(fake_global / "scripts" / "harness.py"), "hook", "pre-tool"], cwd=ws_ext_hook, env=_git_env(), input=json.dumps({"cwd": str(ws_ext_hook)}), capture_output=True, text=True)
        self.assertEqual(g_proc.returncode, 0)
        self.assertEqual(json.loads(g_proc.stdout)["decision"], "deny")
        self.assertFalse((ws_ext_hook / ".harness").exists())

        # 3. Watchdog firing (1s) emits ONE valid deny JSON and exits 0
        slow_hooks = types.ModuleType("harness_lib.hooks")
        slow_hooks.cmd_hook = lambda args, ctx: (time.sleep(3), GateResult(ok=True, gate="hook", summary="ok", raw_stdout="{}"))[1]
        buf_wd = io.StringIO()
        with mock.patch.dict(sys.modules, {"harness_lib.hooks": slow_hooks}), mock.patch.dict(os.environ, {"HARNESS_WATCHDOG_SEC": "1"}), mock.patch.object(sys, "stdin", io.StringIO("{}")), mock.patch.object(sys, "stdout", buf_wd), mock.patch.object(sys, "stderr", io.StringIO()):
            rc_wd = harness.main(["hook", "pre-tool"])
        self.assertEqual(rc_wd, 0)
        self.assertEqual(json.loads(buf_wd.getvalue())["decision"], "deny")

        # 4. Invalid install scope blocks state-mutating CLI commands
        ws = self._new_repo("badscope")
        bad_proc = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "harness.py"), "track", "--class", "small_change"], cwd=ws, env=_git_env(), capture_output=True, text=True)
        self.assertEqual(bad_proc.returncode, 1)
        self.assertIn("invalid-project-scope", bad_proc.stdout)

        # 5. Provable zero external file access under sys.addaudithook in valid mounted target project
        ws_ok = self._new_repo("audit")
        mount_scripts = ws_ok / ".agents" / "plugins" / "alps-agy-harness" / "scripts"
        shutil.copytree(SCRIPTS_DIR, mount_scripts)
        shome, stmp = ws_ok / ".harness" / "cache" / "home", ws_ok / ".harness" / "cache" / "tmp"
        shome.mkdir(parents=True, exist_ok=True)
        stmp.mkdir(parents=True, exist_ok=True)
        runner = (
            "import os, sys\n"
            f"ALLOWED = ({str(ws_ok.resolve())!r}, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _h(ev, a):\n"
            "    if ev in EVENTS and a and not isinstance(a[0], int):\n"
            "        s = os.fsdecode(a[0]); r = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "        if not any(r == x or r.startswith(x.rstrip('/') + '/') for x in ALLOWED): VIOLATIONS.append((ev, r))\n"
            "sys.addaudithook(_h)\n"
            f"sys.path.insert(0, {str(mount_scripts.resolve())!r})\n"
            "import harness\n"
            "assert harness.main(['track', '--class', 'small_change']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['security-scope']) == 0 and not VIOLATIONS, VIOLATIONS\n"
        )
        env = dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp))
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws_ok, env=env, capture_output=True, text=True)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")
class PlanGuardAndWorktreesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()
    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def test_validate_plan_and_negative_asset_capsule_and_dag_checks(self) -> None:
        from harness_lib import plan_guard as pg, state as state_mod

        if (REPO_ROOT / "PLAN.md").is_file():
            ctx = state_mod.build_context(plugin_root=REPO_ROOT, cwd=REPO_ROOT)
            res = pg.cmd_validate_plan(type("A", (), {"plan": "PLAN.md", "check_assets": True})(), ctx)
            self.assertTrue(res.ok, msg="\n".join(res.details))

        # DAG collision even when parallelWith is omitted + cycle detection + helper bloat + subphase ban
        bad_plan = (
            "# Plan\n## Faz 0: Setup\n```json\n"
            '{"phase":0,"slug":"setup","dependsOn":[],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["a_helper.py"]}\n'
            "```\n### Faz 1A: Forbidden\n### Görev 1: Init\n"
            "## Faz 1: A\n```json\n"
            '{"phase":1,"slug":"p1","dependsOn":[0],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["shared.py"]}\n'
            "```\n| `shared.py` | Yok | Distinct vertical slice module. |\n### Görev 1: Do A\n"
            "## Faz 2: B\n```json\n"
            '{"phase":2,"slug":"p2","dependsOn":[0],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":["shared.py"],"createFiles":[]}\n'
            "```\n### Görev 1: Do B\n"
        )
        _, errs = pg.parse_and_validate_plan_text(bad_plan)
        joined = "\n".join(errs)
        for expected in ("sub-phase heading strictly forbidden", "single-use helper/utils/wrapper filename forbidden", "Parallel ownership collision between Faz 1 and Faz 2: shared.py"):
            self.assertIn(expected, joined)

        # Oversized >6144 byte phase-brief.md MUST fail validate-plan (never truncate) + negative --check-assets
        ws = _make_hermetic_git_repo("negassets")
        self._created_dirs.append(ws)
        (ws / "rules").mkdir()
        (ws / "rules" / "AGENTS.md").write_text("x" * 3100, encoding="utf-8")
        (ws / "agents").mkdir()
        (ws / "agents" / "bad.md").write_text("---\nname: bad\ndescription: d\nsubagent: true\nmodel: opus\ntools: [read_file, write_file]\n---\nBody\n", encoding="utf-8")
        (ws / "skills" / "demo").mkdir(parents=True)
        (ws / "skills" / "demo" / "SKILL.md").write_text(f"---\nname: wrong\ndescription: {'d' * 150}\n---\nSee [escape](../../../etc/passwd) and [missing](./nope.md)\n", encoding="utf-8")
        asset_errs = "\n".join(pg.validate_repository_assets(ws))
        for exp in ("rules/AGENTS.md exceeds 3072", "rejected frontmatter key(s): model", "auditor must not grant write_file", "outside 1..140", "link escapes workspace", "broken relative link"):
            self.assertIn(exp, asset_errs)

        huge_tasks = "\n".join(f"### Görev {i}: {'VeryLongTaskHeading' * 8}" for i in range(1, 55))
        huge_plan = (
            "# Huge\n## Faz 0: Base\n```json\n"
            '{"phase":0,"slug":"base","dependsOn":[],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":50,"modifyFiles":[],"createFiles":["base.py"]}\n'
            "```\n| `base.py` | Yok | Shared base contract module. |\n### Görev 1: Base\n"
            "## Faz 1: Huge\n```json\n"
            '{"phase":1,"slug":"huge","dependsOn":[0],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":50,"modifyFiles":[],"createFiles":["f1.py"]}\n'
            f"```\n| `f1.py` | `base.py` | Independent vertical slice module. |\n{huge_tasks}\n"
        )
        (ws / "PLAN.md").write_text(huge_plan, encoding="utf-8")
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True)
        ctx_ws = state_mod.build_context(plugin_root=mount, cwd=ws)
        over_res = pg.cmd_validate_plan(type("A", (), {"plan": "PLAN.md", "check_assets": False})(), ctx_ws)
        self.assertFalse(over_res.ok)
        self.assertIn("exceeds 6144 byte cap", "\n".join(over_res.details))

    def test_init_worktrees_requires_merged_base_ignores_worktree_shadow_and_refreshes(self) -> None:
        from harness_lib import plan_guard as pg, state as state_mod

        ws = _make_hermetic_git_repo("wtplan")
        self._created_dirs.append(ws)
        env = _git_env()
        plan_md = (
            "# Demo Plan\n## Faz 0: Core\n```json\n"
            '{"phase":0,"slug":"core","dependsOn":[],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["core.py"]}\n'
            "```\n| `core.py` | Yok | Shared root contract module. |\n### Görev 1: Core\n"
            "## Faz 1: Slice A\n```json\n"
            '{"phase":1,"slug":"slice-a","dependsOn":[0],"parallelWith":[2],"maxNewFiles":1,"maxNetLoc":200,"modifyFiles":[],"createFiles":["slice_a.py"]}\n'
            "```\n| `slice_a.py` | `core.py` | Independent parallel vertical slice A. |\n### Görev 1: Build A\n"
            "## Faz 2: Slice B\n```json\n"
            '{"phase":2,"slug":"slice-b","dependsOn":[0],"parallelWith":[1],"maxNewFiles":1,"maxNetLoc":200,"modifyFiles":[],"createFiles":["slice_b.py"]}\n'
            "```\n| `slice_b.py` | `core.py` | Independent parallel vertical slice B. |\n### Görev 1: Build B\n"
            "## Faz 3: Final\n```json\n"
            '{"phase":3,"slug":"final","dependsOn":[1,2],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["e2e.py"]}\n'
            "```\n| `e2e.py` | `core.py` | End-to-end integration verification suite. |\n### Görev 1: Verify\n"
        )
        (ws / "PLAN.md").write_text(plan_md, encoding="utf-8")
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True)
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)

        # Uncommitted working-tree core.py on unmerged branch MUST NOT allow init-worktrees yet
        (ws / "core.py").write_text("CORE = 1\n", encoding="utf-8")
        early = pg.cmd_init_worktrees(type("A", (), {"plan": "PLAN.md", "phase": None, "refresh": False, "check_assets": False})(), ctx)
        self.assertFalse(early.ok)

        subprocess.run(["git", "add", "core.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: merge faz0 core"], cwd=ws, env=env, check=True, capture_output=True)
        res = pg.cmd_init_worktrees(type("A", (), {"plan": "PLAN.md", "phase": None, "refresh": False, "check_assets": False})(), ctx)
        self.assertTrue(res.ok, msg=res.summary)
        self.assertEqual(res.data["worktrees"], [".worktrees/faz-1-slice-a", ".worktrees/faz-2-slice-b"])

        wt1 = ws / ".worktrees" / "faz-1-slice-a"
        # A rogue worktree-local PLAN.md must NEVER shadow <main_project_root>/PLAN.md
        (wt1 / "PLAN.md").write_text("# Rogue shadow plan\n", encoding="utf-8")
        wt_ctx = state_mod.build_context(plugin_root=mount, cwd=wt1)
        self.assertEqual(pg.resolve_plan_path(wt_ctx, "PLAN.md"), (ws / "PLAN.md").resolve())
        self.assertFalse(pg.refresh_phase_brief_if_stale(wt_ctx))
        (ws / "PLAN.md").write_text(plan_md + "\n<!-- main updated -->\n", encoding="utf-8")
        self.assertTrue(pg.refresh_phase_brief_if_stale(wt_ctx))

        # Verify conv-<id>.json workspaceCwd persistence AND fallback lookup when PreToolUse omits cwd
        import harness
        shutil.copytree(SCRIPTS_DIR, mount / "scripts")
        subprocess.run([sys.executable, str(mount / "scripts" / "harness.py"), "hook", "session-start"], cwd=mount, env=env, input=json.dumps({"conversationId": "c-wt1", "cwd": str(wt1.resolve())}), capture_output=True, text=True, check=True)
        resolved_wt, _ = harness._resolve_hook_cwd({"conversationId": "c-wt1"}, anchor_root=ws.resolve())
        self.assertEqual(resolved_wt, wt1.resolve())
        self.assertEqual(state_mod.build_context(plugin_root=mount, cwd=resolved_wt).branch, "faz-1-slice-a")
        with mock.patch.object(state_mod, "resolve_base_branch", return_value=""):
            self.assertIs(pg.refresh_phase_brief_if_stale(wt_ctx), False)

        subprocess.run(["git", "worktree", "remove", "--force", str(wt1)], cwd=ws, env=env, check=True)
        subprocess.run(["git", "worktree", "remove", "--force", str(ws / ".worktrees" / "faz-2-slice-b")], cwd=ws, env=env, check=True)

if __name__ == "__main__":
    unittest.main()
