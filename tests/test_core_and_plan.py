from __future__ import annotations

import json, os, shutil, subprocess, sys, unittest, uuid  # noqa: E401
from pathlib import Path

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
        "PreToolUse_run_command": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 4, "toolCall": {"id": "call_1", "name": "run_command", "args": {"CommandLine": "pytest -q"}}},
        "PreToolUse_write_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 5, "toolCall": {"id": "call_2", "name": "write_file", "args": {"Content": "x", "Overwrite": True, "Path": "<workspace>/a.py"}}},
        "PreToolUse_edit_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 6, "toolCall": {"id": "call_3", "name": "edit_file", "args": {"Path": "<workspace>/a.py", "Target": "x", "Replacement": "y"}}},
        "PreToolUse_read_file": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 7, "toolCall": {"id": "call_4", "name": "read_file", "args": {"Path": "<workspace>/a.py"}}},
        "PreToolUse_run_workflow": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 10, "toolCall": {"id": "call_5", "name": "run_workflow", "args": {"ScriptPath": "<workspace>/.harness/state/feat/agy-opus-workflow.py"}}},
        "PreToolUse_call_mcp_tool": {"conversationId": "00000000-0000-4000-8000-000000000001", "hookEventName": "PreToolUse", "stepIdx": 11, "toolCall": {"id": "call_6", "name": "call_mcp_tool", "args": {"ServerName": "alps-agy-harness_alps-jev", "ToolName": "jev_ask", "Arguments": {}}}},
        "PostToolUse_run_workflow": {"conversationId": "00000000-0000-4000-8000-000000000001", "error": "", "hookEventName": "PostToolUse", "stepIdx": 10, "toolCall": {"id": "call_5", "name": "run_workflow", "args": {"ScriptPath": "<workspace>/.harness/state/feat/agy-opus-workflow.py"}}},
        "Stop_initial": {"continuationActive": False, "conversationId": "00000000-0000-4000-8000-000000000001", "executionNum": 0, "fullyIdle": True, "hookEventName": "Stop", "terminationReason": "TERMINAL_STEP_TYPE"},
        "Stop_continued": {"continuationActive": True, "conversationId": "00000000-0000-4000-8000-000000000001", "executionNum": 1, "fullyIdle": True, "hookEventName": "Stop", "terminationReason": "TERMINAL_STEP_TYPE"},
    },
}

def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
    })
    return env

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
    def test_nine_surface_go_no_go_matrix_locked(self) -> None:
        matrix = GOLDEN_RUNTIME_FIXTURES["goNoGoMatrix"]
        self.assertEqual(len(matrix), 9)
        for key, entry in matrix.items():
            self.assertIn(entry["status"], ("GO", "FALLBACK"), msg=key)
            self.assertTrue(entry["decision"].strip(), msg=key)

    def test_golden_tool_names_and_hook_payload_shapes(self) -> None:
        caps = GOLDEN_RUNTIME_FIXTURES["runtimeCapabilities"]
        self.assertFalse(caps["agyOpusSupported"])
        for flag in (
            "workflowDirectWriteSupported", "postToolUseSeesWorkflowFiles", "preToolUseOverwriteSupported",
            "preInvocationInjectSupported", "sessionStartUserMarkdownSupported",
            "postToolUseOverwriteResultSupported", "stopContinueSupported",
            "mcpDisabledFieldSupported", "worktreeSymlinkPluginSupported",
        ):
            self.assertTrue(caps[flag], msg=flag)
        payloads = GOLDEN_RUNTIME_FIXTURES["hookPayloads"]
        self.assertEqual(payloads["PreToolUse_run_workflow"]["stepIdx"], payloads["PostToolUse_run_workflow"]["stepIdx"])
        self.assertFalse(payloads["Stop_initial"]["continuationActive"])
        self.assertTrue(payloads["Stop_continued"]["continuationActive"])
        self.assertEqual(set(caps["toolNames"].values()), {"write_file", "edit_file", "read_file", "run_command", "invoke_subagent", "run_workflow", "call_mcp_tool"})

class RootManifestsAndGitignoreTests(unittest.TestCase):
    def test_gitignore_excludes_root_agents_and_local_artifacts_but_tracks_rules_agents(self) -> None:
        ignored = [
            "AGENTS.md", ".agents/plugins/alps-agy-harness/plugin.json", ".harness/config.json",
            ".harness/secrets.env", ".worktrees/faz-1-hooks-security/plugin.json", "SPEC.md",
            "PLAN.md", "harness_analysis.md", "docs/canon/glossary.md",
            "docs/superpowers/specs/design.md", "docs/walkthroughs/2026-12-20-demo.md", "docs/parking-lot.md",
        ]
        for rel in ignored:
            self.assertEqual(subprocess.run(["git", "check-ignore", "-q", rel], cwd=REPO_ROOT).returncode, 0, msg=rel)
        for rel in ("rules/AGENTS.md", "plugin.json", "hooks.json", "mcp_config.json"):
            self.assertNotEqual(subprocess.run(["git", "check-ignore", "-q", rel], cwd=REPO_ROOT).returncode, 0, msg=rel)

    def test_plugin_and_mcp_manifests_strict_antigravity_schema(self) -> None:
        pdata = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed = {"name", "description", "logo", "suggestedPrompts", "displayName", "version", "author", "homepage", "repository", "disabled"}
        self.assertTrue(set(pdata.keys()).issubset(allowed))
        self.assertEqual(pdata["name"], "alps-agy-harness")
        self.assertNotIn("logo", pdata)

        mdata = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        servers = mdata["mcpServers"]
        self.assertIn("alps-jev", servers)
        self.assertNotIn("alps-graphify", servers)
        self.assertEqual(servers["alps-jev"]["args"], ["./scripts/run-jev-mcp.py"])
        self.assertIs(servers["alps-xcodebuild"].get("disabled"), True)

    def test_hooks_json_structure_and_shell_fail_closed_envelopes(self) -> None:
        spec = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))["alps-agy-harness"]
        self.assertEqual(spec["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(spec["PostToolUse"][0]["matcher"], "run_command|run_workflow")
        cmds = {
            "SessionStart": spec["SessionStart"][0]["command"],
            "PreInvocation": spec["PreInvocation"][0]["command"],
            "PreToolUse": spec["PreToolUse"][0]["hooks"][0]["command"],
            "PostToolUse": spec["PostToolUse"][0]["hooks"][0]["command"],
            "Stop": spec["Stop"][0]["command"],
        }
        for event_name, cmd in cmds.items():
            proc = subprocess.run(["/bin/sh", "-c", cmd], cwd=REPO_ROOT, env={"PATH": "/nonexistent"}, input="{}", capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, msg=event_name)
            parsed = json.loads(proc.stdout)
            if event_name == "PreToolUse":
                self.assertEqual(parsed["decision"], "deny")
            elif event_name == "SessionStart":
                self.assertIn("injectSteps", parsed)
            else:
                self.assertEqual(parsed, {})

class CoreContractsAndRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []

    def tearDown(self) -> None:
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _new_repo(self, prefix: str = "core") -> Path:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        return ws

    def test_frozen_schemas_commands_and_jit_helpers(self) -> None:
        import harness_lib as hl

        self.assertEqual(len(hl.COMMANDS), 21)
        self.assertEqual(len(hl.STAMP_SCHEMAS), 14)
        for m in ("rule_hit", "escapeCount", "token_ledger"):
            self.assertIn(m, hl.METRIC_SCHEMAS)
        self.assertEqual((hl.EXIT_PROVIDER_UNAVAILABLE, hl.EXIT_CIRCUIT_BREAKER, hl.EXIT_AGENT_STEP_REQUIRED), (42, 43, 44))
        self.assertIn("ruleId", hl.VERDICT_SCHEMA["properties"]["findings"]["items"]["properties"])
        self.assertEqual(hl.normalize_rel_path("./.gitignore"), ".gitignore")
        self.assertTrue(hl.validate_stamp_payload("runtime-capabilities", GOLDEN_RUNTIME_FIXTURES["runtimeCapabilities"])[0])
        self.assertEqual(hl.detect_platform_for_path("src/Order/CreateOrder.cs"), "dotnet")
        self.assertEqual(hl.detect_platform_for_path("app/src/main/res/layout/main.xml"), "android")
        self.assertEqual(hl.detect_platform_for_path("web/app.component.html"), "angular")
        self.assertEqual(hl.detect_platform_for_path("ios/App/FeatureView.swift"), "ios")
        self.assertEqual(hl.extract_jit_block("<!-- JIT_START:dotnet -->\nPure domain\n<!-- JIT_END:dotnet -->", "dotnet"), "Pure domain")

    def test_config_precedence_downward_env_rounds_and_full_path_budget_globs(self) -> None:
        from harness_lib import config as cfg_mod

        ws = self._new_repo("cfg")
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "config.json").write_text(json.dumps({"review": {"maxReviewRounds": 2}}), encoding="utf-8")
        self.assertEqual(cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "4"})[0]["review"]["maxReviewRounds"], 2)
        self.assertEqual(cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "1"})[0]["review"]["maxReviewRounds"], 1)
        cfg_cli, _ = cfg_mod.load_config(ws, cli_overrides={"max_rounds": 4}, env={})
        self.assertEqual(cfg_cli["review"]["maxReviewRounds"], 4)
        ovr, reasons = cfg_mod.is_provider_override(ws, cli_provider="openrouter", cli_model="custom/m", cli_max_rounds=4, env={})
        self.assertTrue(ovr)
        self.assertEqual(set(reasons), {"--provider", "--model", "--max-rounds"})
        self.assertTrue(cfg_mod.is_budget_excluded("AGENTS.md", cfg_cli))
        self.assertFalse(cfg_mod.is_budget_excluded("rules/AGENTS.md", cfg_cli))
        with self.assertRaises(cfg_mod.ConfigValidationError):
            cfg_mod.load_config(ws, cli_overrides={"model": "--evil-flag"}, env={})

    def test_install_scope_modes_and_in_memory_secrets(self) -> None:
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

        wt_top, r_main, r_common = state_mod.resolve_git_roots(REPO_ROOT)
        assert r_main is not None
        self.assertEqual(cfg_mod.validate_install_scope(REPO_ROOT, REPO_ROOT, r_main, r_common, r_common, wt_top)[1], "self_host_root")

        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text('OPENROUTER_API_KEY="sk-or-secret"\n', encoding="utf-8")
        readiness = cfg_mod.provider_readiness(ws, env={"PATH": ""})
        self.assertTrue(readiness["openrouter"]["ready"])
        self.assertNotIn("sk-or-secret", json.dumps(readiness))

    def test_split_and_render_agents_md_integrity_and_cap(self) -> None:
        from harness_lib import state as state_mod

        rendered = state_mod.render_agents_md("# Rules\n\n## Proje Temel Kuralları\n- Pure domain.", "- [AGR-001] [review] Check DTOs.")
        sp = state_mod.split_agents_md(rendered)
        self.assertTrue(sp.has_markers and sp.marker_valid)
        self.assertEqual(len(sp.evolved_sha256), 64)
        self.assertFalse(state_mod.split_agents_md(rendered.replace("<!-- HARNESS_EVOLVED_END -->", "")).marker_valid)
        with self.assertRaises(ValueError):
            state_mod.render_agents_md("# Rules", "x" * 3200)

    def test_reference_transaction_blocks_direct_main_commit_and_allows_ff_only_merge(self) -> None:
        from harness_lib import state as state_mod

        ws = self._new_repo("reftx")
        env = _git_env()
        self.assertEqual(state_mod.install_reference_transaction(ws), "installed")
        self.assertTrue(state_mod.is_reference_transaction_installed(ws))

        (ws / "direct.txt").write_text("blocked\n", encoding="utf-8")
        subprocess.run(["git", "add", "direct.txt"], cwd=ws, env=env, check=True)
        direct = subprocess.run(["git", "commit", "-m", "direct"], cwd=ws, env=env, capture_output=True, text=True)
        self.assertNotEqual(direct.returncode, 0)
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=ws, env=env, check=True, capture_output=True)

        subprocess.run(["git", "switch", "-c", "faz-1-feat"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "feat.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "feat.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: ok"], cwd=ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "main"], cwd=ws, env=env, check=True, capture_output=True)
        self.assertEqual(subprocess.run(["git", "merge", "--ff-only", "faz-1-feat"], cwd=ws, env=env, capture_output=True).returncode, 0)
        self.assertNotEqual(subprocess.run(["git", "reset", "--hard", "HEAD~1"], cwd=ws, env=env, capture_output=True).returncode, 0)

    def test_stamps_slice_verify_pr_stamps_and_clear_pr_audit(self) -> None:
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
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_STAMP_MISSING)

        stamps_mod.cmd_quick_fix(type("A", (), {"confidence": 0.9})(), ctx)
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_BUDGET_EXCEEDED)

        stamps_mod.cmd_track(type("A", (), {"track_class": "small_change", "confidence": 0.9})(), ctx)
        sha, head_oid, now = state_mod.compute_code_tree_sha(ws), state_mod.get_head_oid(ws), state_mod.utc_now_iso()
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-review-pass.json", {"verdict": "PASS", "codeTreeSha": sha, "headOid": head_oid, "provider": "openrouter", "model": "m", "criticalCount": 0, "importantCount": 0, "timestamp": now})
        state_mod.atomic_write_json(ctx.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": sha, "score": 85.0, "threshold": 70, "timestamp": now})
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_OK)

        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-audit-pending.json", {"branch": "feat-auth", "headOid": head_oid, "codeTreeSha": sha, "mode": "local", "conversationId": "c1", "timestamp": now})
        state_mod.atomic_write_json(ctx.branch_state_dir, "pr-lifecycle.json", {"branch": "feat-auth", "headOid": head_oid, "mode": "local", "status": "open", "timestamp": now})
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_STAMP_MISSING)

        cres = stamps_mod.cmd_clear_pr_audit(type("C", (), {"verdict": "PASS", "critical": 0, "important": 0, "dimensions": "d2,d5", "branch": "feat-auth"})(), ctx)
        self.assertTrue(cres.ok)
        self.assertEqual(state_mod.read_json_file(ctx.branch_state_dir / "pr-lifecycle.json")["status"], "closed")
        self.assertEqual(state_mod.read_metrics(ws)[-1]["escapedDimensions"], ["d2", "d5"])

    def test_cli_router_21_commands_fail_closed_hooks_and_zero_external_access(self) -> None:
        cli = REPO_ROOT / "scripts" / "harness.py"
        bad = subprocess.run([sys.executable, str(cli), "pr-review", "--verdict", "PASS", "--critical", "0", "--important", "0", "--provider", "openrouter", "--model", "m", "--round", "1"], cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        unloaded = subprocess.run([sys.executable, str(cli), "doctor"], cwd=REPO_ROOT, capture_output=True, text=True)
        self.assertIn("FAIL doctor module-not-loaded", unloaded.stdout)
        h_pre = subprocess.run([sys.executable, str(cli), "hook", "pre-tool"], cwd=REPO_ROOT, input="{}", capture_output=True, text=True)
        self.assertEqual(h_pre.returncode, 0)
        self.assertEqual(json.loads(h_pre.stdout)["decision"], "deny")

        ws = self._new_repo("audit")
        shome, stmp = ws / ".harness" / "cache" / "home", ws / ".harness" / "cache" / "tmp"
        shome.mkdir(parents=True, exist_ok=True)
        stmp.mkdir(parents=True, exist_ok=True)
        runner = (
            "import os, sys\n"
            f"ALLOWED = ({str(ws.resolve())!r}, {str(REPO_ROOT.resolve())!r}, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _h(ev, a):\n"
            "    if ev in EVENTS and a and not isinstance(a[0], int):\n"
            "        s = os.fsdecode(a[0]); r = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "        if not any(r == x or r.startswith(x.rstrip('/') + '/') for x in ALLOWED): VIOLATIONS.append((ev, r))\n"
            "sys.addaudithook(_h)\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import harness\n"
            "assert harness.main(['track', '--class', 'small_change']) == 0 and not VIOLATIONS, VIOLATIONS\n"
        )
        env = dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp))
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=env, capture_output=True, text=True)
        self.assertEqual(ap.returncode, 0, msg=ap.stderr)

class PlanGuardAndWorktreesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []

    def tearDown(self) -> None:
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def test_validate_real_repository_plan_and_assets(self) -> None:
        from harness_lib import plan_guard as pg, state as state_mod

        ctx = state_mod.build_context(plugin_root=REPO_ROOT, cwd=REPO_ROOT)
        res = pg.cmd_validate_plan(type("A", (), {"plan": "PLAN.md", "check_assets": True})(), ctx)
        self.assertTrue(res.ok, msg="\n".join(res.details))
        self.assertEqual(res.data["phases"], [0, 1, 2, 3, 4, 5])

    def test_rejects_subphases_bloat_filenames_and_parallel_collisions(self) -> None:
        from harness_lib import plan_guard as pg

        bad_plan = (
            "# Plan\n## Faz 0: Setup\n```json\n"
            '{"phase":0,"slug":"setup","dependsOn":[],"parallelWith":[],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["a_helper.py"]}\n'
            "```\n### Faz 1A: Forbidden Subphase\n### Görev 1: Init\n"
            "## Faz 1: A\n```json\n"
            '{"phase":1,"slug":"p1","dependsOn":[0],"parallelWith":[2],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":[],"createFiles":["shared.py"]}\n'
            "```\n| `shared.py` | Yok | Distinct vertical slice module. |\n### Görev 1: Do A\n"
            "## Faz 2: B\n```json\n"
            '{"phase":2,"slug":"p2","dependsOn":[0],"parallelWith":[1],"maxNewFiles":1,"maxNetLoc":100,"modifyFiles":["shared.py"],"createFiles":[]}\n'
            "```\n### Görev 1: Do B\n"
        )
        _, errs = pg.parse_and_validate_plan_text(bad_plan)
        joined = "\n".join(errs)
        self.assertIn("sub-phase heading strictly forbidden", joined)
        self.assertIn("single-use helper/utils/wrapper filename forbidden", joined)
        self.assertIn("missing justification table row", joined)
        self.assertIn("Parallel ownership collision between Faz 1 and Faz 2: shared.py", joined)

    def test_init_worktrees_seeds_capsules_and_refreshes_on_stale_plan(self) -> None:
        from harness_lib import plan_guard as pg, state as state_mod

        ws = _make_hermetic_git_repo("wtplan")
        self._created_dirs.append(ws)
        env = _git_env()
        (ws / "core.py").write_text("CORE = 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "core.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: faz0 core"], cwd=ws, env=env, check=True, capture_output=True)

        plan_md = (
            "# Demo Plan\n"
            "## Faz 0: Core\n```json\n"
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

        res = pg.cmd_init_worktrees(type("A", (), {"plan": "PLAN.md", "phase": None, "refresh": False, "check_assets": False})(), ctx)
        self.assertTrue(res.ok, msg=res.summary)
        # Only Faz 1 and Faz 2 have dependsOn=[0] satisfied; Faz 3 depends on [1,2] so it stays deferred
        self.assertEqual(res.data["worktrees"], [".worktrees/faz-1-slice-a", ".worktrees/faz-2-slice-b"])

        wt1 = ws / ".worktrees" / "faz-1-slice-a"
        self.assertTrue(wt1.is_dir())
        sdir1 = ws / ".harness" / "state" / "faz-1-slice-a"
        track1 = state_mod.read_json_file(sdir1 / "track.json")
        self.assertEqual(track1["class"], "full_project")
        self.assertEqual(track1["phase"], 1)
        brief1 = (sdir1 / "phase-brief.md").read_text(encoding="utf-8")
        self.assertLessEqual(len(brief1.encode("utf-8")), pg.PHASE_BRIEF_MAX_BYTES)
        self.assertIn("PLAN.md:#L", brief1)

        # Modify PLAN.md and verify refresh_phase_brief_if_stale updates capsule from inside worktree context
        wt_ctx = state_mod.build_context(plugin_root=mount, cwd=wt1)
        self.assertFalse(pg.refresh_phase_brief_if_stale(wt_ctx))
        (ws / "PLAN.md").write_text(plan_md + "\n<!-- updated -->\n", encoding="utf-8")
        self.assertTrue(pg.refresh_phase_brief_if_stale(wt_ctx))
        subprocess.run(["git", "worktree", "remove", "--force", str(wt1)], cwd=ws, env=env, check=True)
        subprocess.run(["git", "worktree", "remove", "--force", str(ws / ".worktrees" / "faz-2-slice-b")], cwd=ws, env=env, check=True)

if __name__ == "__main__":
    unittest.main()
