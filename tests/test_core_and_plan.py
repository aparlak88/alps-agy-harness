from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


GOLDEN_RUNTIME_FIXTURES = {
    "runtimeCapabilities": {
        "schemaVersion": 1,
        "verifiedAt": "2026-12-20T00:55:00Z",
        "pluginAgentsDiscoverySupported": True,
        "agentFrontmatterAllowedKeys": [
            "name",
            "description",
            "subagent",
            "mainAgent",
            "enableMcpTools",
            "tools",
        ],
        "agentFrontmatterRejectedKeys": ["model", "mcpServers", "color"],
        "mcpServerNamespacePattern": "<pluginDir>_<serverName>",
        "agyOpusSupported": False,
        "workflowDirectWriteSupported": True,
        "postToolUseSeesWorkflowFiles": True,
        "preToolUseOverwriteSupported": True,
        "preInvocationInjectSupported": True,
        "sessionStartUserMarkdownSupported": True,
        "postToolUseOverwriteResultSupported": True,
        "stopContinueSupported": True,
        "mcpDisabledFieldSupported": True,
        "worktreeSymlinkPluginSupported": True,
        "toolNames": {
            "write": "write_file",
            "edit": "edit_file",
            "read": "read_file",
            "command": "run_command",
            "subagent": "invoke_subagent",
            "workflow": "run_workflow",
            "mcp": "call_mcp_tool",
        },
    },
    "goNoGoMatrix": {
        "surface1_agentsDiscoveryAndMcp": {
            "status": "GO",
            "decision": "Use agents/*.md with strict keys (enableMcpTools: true, tools: [read_file, run_command]); omit model/mcpServers.",
        },
        "surface2_runWorkflowOpusSelection": {
            "status": "FALLBACK",
            "decision": "run_workflow rejects claude-opus-5-5 model; lock agyOpusSupported=false so provider_readiness() falls back to claude_cli -> openrouter.",
        },
        "surface3_runWorkflowDirectWriteAndPostToolTiming": {
            "status": "GO",
            "decision": "Workflow python3 writes workflow-verdict.json before synchronous PostToolUse fires with matching STEP_INDEX == stepIdx.",
        },
        "surface4_preToolUseOverwrite": {
            "status": "GO",
            "decision": "PreToolUse shallow overwrite on CommandLine executes modified command and prefixes rewrite notice.",
        },
        "surface5_preInvocationSystemMessage": {
            "status": "GO",
            "decision": "PreInvocation injectSteps[].systemMessage with invocationNum/initialNumSteps works idempotently.",
        },
        "surface6_sessionStartUserMarkdown": {
            "status": "GO",
            "decision": "SessionStart injectSteps[].systemMessage.metadata.user_markdown renders zero-token UI markdown.",
        },
        "surface7_postToolUseOverwriteResult": {
            "status": "GO",
            "decision": "PostToolUse overwriteResult replaces tool output when error is empty.",
        },
        "surface8_stopContinueAndStdinFields": {
            "status": "GO",
            "decision": "Stop receives conversationId, executionNum, terminationReason, continuationActive, fullyIdle and honors decision=continue.",
        },
        "surface9_strictManifestsAndWorktreeSymlink": {
            "status": "GO",
            "decision": "Logo-free plugin.json, mcp_config.json disabled:true, and worktree .agents/plugins/<name> -> <wt> symlink load cleanly.",
        },
    },
    "hookPayloads": {
        "SessionStart": {
            "artifactDirectoryPath": "<appDataDir>/brain/<conv-id>",
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "SessionStart",
            "lastUserInput": "Initialize project",
            "modelName": "gemini-3.5-flash-lite",
            "rootConversationId": "00000000-0000-4000-8000-000000000000",
            "transcriptPath": "<appDataDir>/brain/<conv-id>/.system_generated/logs/transcript_full.jsonl",
            "workspacePaths": ["<workspace>"],
        },
        "PreInvocation": {
            "artifactDirectoryPath": "<appDataDir>/brain/<conv-id>",
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreInvocation",
            "initialNumSteps": 1,
            "invocationNum": 0,
            "lastUserInput": "Run unit tests",
            "modelName": "gemini-3.5-flash-lite",
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_run_command": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "modelName": "gemini-3.5-flash-lite",
            "stepIdx": 4,
            "toolCall": {
                "id": "call_0001",
                "name": "run_command",
                "args": {
                    "BypassSandbox": False,
                    "CommandLine": "pytest -q",
                    "NotificationTimeoutSeconds": 30,
                    "WaitMsBeforeAsync": 5000,
                    "toolSummary": "Run unit tests",
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_write_file": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "stepIdx": 5,
            "toolCall": {
                "id": "call_0002",
                "name": "write_file",
                "args": {
                    "Content": "hello\nworld\n",
                    "Overwrite": True,
                    "Path": "<workspace>/src/app.py",
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_edit_file": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "stepIdx": 6,
            "toolCall": {
                "id": "call_0003",
                "name": "edit_file",
                "args": {
                    "Path": "<workspace>/src/app.py",
                    "Replacement": "hi",
                    "Target": "hello",
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_read_file": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "stepIdx": 7,
            "toolCall": {
                "id": "call_0004",
                "name": "read_file",
                "args": {"Path": "<workspace>/src/app.py"},
            },
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_run_workflow": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "stepIdx": 10,
            "toolCall": {
                "id": "call_0005",
                "name": "run_workflow",
                "args": {
                    "Description": "Run review workflow",
                    "ScriptPath": "<workspace>/.harness/state/feat-x/agy-opus-workflow.py",
                    "WaitMsBeforeAsync": 10000,
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "PreToolUse_call_mcp_tool": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "hookEventName": "PreToolUse",
            "stepIdx": 11,
            "toolCall": {
                "id": "call_0006",
                "name": "call_mcp_tool",
                "args": {
                    "Arguments": {"question": "verify"},
                    "ServerName": "alps-agy-harness_alps-jev",
                    "ToolName": "jev_ask",
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "PostToolUse_run_workflow": {
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "error": "",
            "hookEventName": "PostToolUse",
            "result": "Workflow completed.\nOutput:\nWF_VERDICT_SHA256=...",
            "stepIdx": 10,
            "toolCall": {
                "id": "call_0005",
                "name": "run_workflow",
                "args": {
                    "Description": "Run review workflow",
                    "ScriptPath": "<workspace>/.harness/state/feat-x/agy-opus-workflow.py",
                    "WaitMsBeforeAsync": 10000,
                },
            },
            "workspacePaths": ["<workspace>"],
        },
        "Stop_initial": {
            "continuationActive": False,
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "error": "",
            "executionNum": 0,
            "fullyIdle": True,
            "hookEventName": "Stop",
            "terminationReason": "TERMINAL_STEP_TYPE",
            "workspacePaths": ["<workspace>"],
        },
        "Stop_continued": {
            "continuationActive": True,
            "conversationId": "00000000-0000-4000-8000-000000000001",
            "cwd": "<workspace>",
            "error": "",
            "executionNum": 1,
            "fullyIdle": True,
            "hookEventName": "Stop",
            "terminationReason": "TERMINAL_STEP_TYPE",
            "workspacePaths": ["<workspace>"],
        },
    },
}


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
        self.assertTrue(caps["workflowDirectWriteSupported"])
        self.assertTrue(caps["postToolUseSeesWorkflowFiles"])
        self.assertTrue(caps["preToolUseOverwriteSupported"])
        self.assertTrue(caps["preInvocationInjectSupported"])
        self.assertTrue(caps["sessionStartUserMarkdownSupported"])
        self.assertTrue(caps["postToolUseOverwriteResultSupported"])
        self.assertTrue(caps["stopContinueSupported"])
        self.assertTrue(caps["mcpDisabledFieldSupported"])
        self.assertTrue(caps["worktreeSymlinkPluginSupported"])

        payloads = GOLDEN_RUNTIME_FIXTURES["hookPayloads"]
        self.assertEqual(
            payloads["PreToolUse_run_workflow"]["stepIdx"],
            payloads["PostToolUse_run_workflow"]["stepIdx"],
        )
        self.assertFalse(payloads["Stop_initial"]["continuationActive"])
        self.assertTrue(payloads["Stop_continued"]["continuationActive"])
        self.assertEqual(
            set(caps["toolNames"].values()),
            {
                "write_file",
                "edit_file",
                "read_file",
                "run_command",
                "invoke_subagent",
                "run_workflow",
                "call_mcp_tool",
            },
        )


class RootManifestsAndGitignoreTests(unittest.TestCase):
    def test_gitignore_excludes_root_agents_and_local_artifacts_but_tracks_rules_agents(self) -> None:
        ignored_paths = [
            "AGENTS.md",
            ".agents/plugins/alps-agy-harness/plugin.json",
            ".harness/config.json",
            ".harness/secrets.env",
            ".worktrees/faz-1-hooks-security/plugin.json",
            "SPEC.md",
            "PLAN.md",
            "harness_analysis.md",
            "docs/canon/glossary.md",
            "docs/superpowers/specs/design.md",
            "docs/walkthroughs/2026-12-20-demo.md",
            "docs/parking-lot.md",
        ]
        for rel in ignored_paths:
            proc = subprocess.run(
                ["git", "check-ignore", "-q", rel],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=f"Expected ignored: {rel}")

        not_ignored = ["rules/AGENTS.md", "plugin.json", "hooks.json", "mcp_config.json"]
        for rel in not_ignored:
            proc = subprocess.run(
                ["git", "check-ignore", "-q", rel],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, msg=f"Expected tracked: {rel}")

    def test_plugin_json_strict_antigravity_schema_without_logo(self) -> None:
        data = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed_keys = {
            "name",
            "description",
            "logo",
            "suggestedPrompts",
            "displayName",
            "version",
            "author",
            "homepage",
            "repository",
            "disabled",
        }
        self.assertTrue(set(data.keys()).issubset(allowed_keys))
        self.assertEqual(data["name"], "alps-agy-harness")
        self.assertNotIn("logo", data)
        self.assertLessEqual(len(data.get("suggestedPrompts", [])), 3)

    def test_mcp_config_json_strict_schema_and_no_graphify(self) -> None:
        data = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data.keys()), {"mcpServers"})
        servers = data["mcpServers"]
        self.assertIn("alps-jev", servers)
        self.assertNotIn("alps-graphify", servers)
        allowed_server_keys = {
            "command",
            "args",
            "env",
            "cwd",
            "url",
            "headers",
            "disabled",
            "variables",
        }
        for srv_name, cfg in servers.items():
            self.assertTrue(set(cfg.keys()).issubset(allowed_server_keys), msg=srv_name)
        self.assertEqual(servers["alps-jev"]["args"], ["./scripts/run-jev-mcp.py"])
        if "alps-xcodebuild" in servers:
            self.assertIs(servers["alps-xcodebuild"].get("disabled"), True)

    def test_hooks_json_structure_and_shell_fail_closed_envelopes(self) -> None:
        data = json.loads((REPO_ROOT / "hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data.keys()), {"alps-agy-harness"})
        spec = data["alps-agy-harness"]
        for flat_event in ("SessionStart", "PreInvocation", "Stop"):
            self.assertIsInstance(spec[flat_event], list)
            self.assertEqual(len(spec[flat_event]), 1)
            self.assertEqual(spec[flat_event][0]["timeout"], 30)

        self.assertEqual(spec["PreToolUse"][0]["matcher"], "*")
        self.assertEqual(spec["PreToolUse"][0]["hooks"][0]["timeout"], 30)
        self.assertEqual(spec["PostToolUse"][0]["matcher"], "run_command|run_workflow")
        self.assertEqual(spec["PostToolUse"][0]["hooks"][0]["timeout"], 30)

        # Simulate missing python3 binary (empty PATH) -> must exit 0 with valid fail-closed JSON
        cmds = {
            "SessionStart": spec["SessionStart"][0]["command"],
            "PreInvocation": spec["PreInvocation"][0]["command"],
            "PreToolUse": spec["PreToolUse"][0]["hooks"][0]["command"],
            "PostToolUse": spec["PostToolUse"][0]["hooks"][0]["command"],
            "Stop": spec["Stop"][0]["command"],
        }
        for event_name, cmd in cmds.items():
            proc = subprocess.run(
                ["/bin/sh", "-c", cmd],
                cwd=REPO_ROOT,
                env={"PATH": "/nonexistent"},
                input="{}",
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, msg=event_name)
            parsed = json.loads(proc.stdout)
            if event_name == "PreToolUse":
                self.assertEqual(parsed["decision"], "deny")
            elif event_name == "SessionStart":
                self.assertIn("injectSteps", parsed)
            else:
                self.assertEqual(parsed, {})


def _make_hermetic_git_repo(prefix: str = "proj") -> Path:
    base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    base.mkdir(parents=True, exist_ok=True)
    ws = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_AUTHOR_NAME"] = "Test"
    env["GIT_AUTHOR_EMAIL"] = "test@example.com"
    env["GIT_COMMITTER_NAME"] = "Test"
    env["GIT_COMMITTER_EMAIL"] = "test@example.com"
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "chore: root"],
        cwd=ws,
        env=env,
        check=True,
        capture_output=True,
    )
    return ws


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
        self.assertIn("rule_hit", hl.METRIC_SCHEMAS)
        self.assertIn("escapeCount", hl.METRIC_SCHEMAS)
        self.assertIn("token_ledger", hl.METRIC_SCHEMAS)
        self.assertEqual(
            (hl.EXIT_PROVIDER_UNAVAILABLE, hl.EXIT_CIRCUIT_BREAKER, hl.EXIT_AGENT_STEP_REQUIRED),
            (42, 43, 44),
        )
        finding_props = hl.VERDICT_SCHEMA["properties"]["findings"]["items"]["properties"]
        self.assertIn("ruleId", finding_props)

        ok_rt, err_rt = hl.validate_stamp_payload(
            "runtime-capabilities",
            GOLDEN_RUNTIME_FIXTURES["runtimeCapabilities"],
        )
        self.assertTrue(ok_rt, msg=err_rt)
        ok_rr, err_rr = hl.validate_stamp_payload(
            "review-rounds-pre-pr",
            {
                "kind": "pre-pr",
                "currentRound": 1,
                "maxRoundsLocked": 2,
                "maxRoundsSource": "config",
                "providersLocked": ["claude_cli", "openrouter"],
                "openFindings": [],
                "roundsStateSha256": "abc",
                "updatedAt": "2026-12-20T00:00:00Z",
            },
        )
        self.assertTrue(ok_rr, msg=err_rr)

        self.assertEqual(hl.detect_platform_for_path("src/Order/CreateOrder.cs"), "dotnet")
        self.assertEqual(hl.detect_platform_for_path("app/src/main/res/layout/main.xml"), "android")
        self.assertEqual(hl.detect_platform_for_path("web/app.component.html"), "angular")
        self.assertEqual(hl.detect_platform_for_path("ios/App/FeatureView.swift"), "ios")

        sample_md = "Intro\n<!-- JIT_START:dotnet -->\nDomain has 0 deps.\n<!-- JIT_END:dotnet -->\nTail"
        self.assertEqual(hl.extract_jit_block(sample_md, "dotnet"), "Domain has 0 deps.")

    def test_config_precedence_downward_env_rounds_and_full_path_budget_globs(self) -> None:
        from harness_lib import config as cfg_mod

        ws = self._new_repo("cfg")
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "config.json").write_text(
            json.dumps({"review": {"maxReviewRounds": 2}}),
            encoding="utf-8",
        )
        # Env attempting to raise maxReviewRounds above config (4 > 2) must stay clamped at 2
        cfg_up, _ = cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "4"})
        self.assertEqual(cfg_up["review"]["maxReviewRounds"], 2)

        # Env lowering maxReviewRounds (1 < 2) is honored
        cfg_down, _ = cfg_mod.load_config(ws, env={"HARNESS_MAX_REVIEW_ROUNDS": "1"})
        self.assertEqual(cfg_down["review"]["maxReviewRounds"], 1)

        # Explicit CLI --max-rounds can raise within 1..5, flagged by is_provider_override
        cfg_cli, _ = cfg_mod.load_config(ws, cli_overrides={"max_rounds": 4}, env={})
        self.assertEqual(cfg_cli["review"]["maxReviewRounds"], 4)
        overridden, reasons = cfg_mod.is_provider_override(
            ws, cli_provider="openrouter", cli_model="custom/m", cli_max_rounds=4, env={}
        )
        self.assertTrue(overridden)
        self.assertEqual(set(reasons), {"--provider", "--model", "--max-rounds"})

        # Full-path budgetExcludeGlobs: root AGENTS.md excluded, rules/AGENTS.md NOT excluded
        self.assertTrue(cfg_mod.is_budget_excluded("AGENTS.md", cfg_up))
        self.assertFalse(cfg_mod.is_budget_excluded("rules/AGENTS.md", cfg_up))

        with self.assertRaises(cfg_mod.ConfigValidationError):
            cfg_mod.load_config(ws, cli_overrides={"model": "--evil-flag"}, env={})

    def test_install_scope_modes_and_in_memory_secrets(self) -> None:
        from harness_lib import config as cfg_mod, state as state_mod

        ws = self._new_repo("scope")
        _, main_root, common_dir = state_mod.resolve_git_roots(ws)
        assert main_root is not None

        # 1. Valid target_project mount
        target_mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        target_mount.mkdir(parents=True)
        ok_t, mode_t, _ = cfg_mod.validate_install_scope(target_mount, ws, main_root, common_dir)
        self.assertTrue(ok_t)
        self.assertEqual(mode_t, "target_project")

        # 2. Invalid external/global path
        ext_dir = REPO_ROOT / ".harness" / "cache" / "fake-global-plugin"
        ext_dir.mkdir(parents=True, exist_ok=True)
        self._created_dirs.append(ext_dir)
        ok_g, mode_g, _ = cfg_mod.validate_install_scope(ext_dir, ws, main_root, common_dir)
        self.assertFalse(ok_g)
        self.assertEqual(mode_g, "invalid")

        # 3. Valid self_host_root on REPO_ROOT itself
        wt_top, repo_main, repo_common = state_mod.resolve_git_roots(REPO_ROOT)
        assert repo_main is not None
        ok_s, mode_s, _ = cfg_mod.validate_install_scope(
            REPO_ROOT, REPO_ROOT, repo_main, repo_common, repo_common, wt_top
        )
        self.assertTrue(ok_s)
        self.assertEqual(mode_s, "self_host_root")

        # 4. Secrets loaded strictly in memory without leaking values
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text(
            'OPENROUTER_API_KEY="sk-or-test-secret-value"\nTYPESAFE_API_KEY=ts-secret\n',
            encoding="utf-8",
        )
        secrets = cfg_mod.load_secrets_env(ws)
        self.assertEqual(secrets["OPENROUTER_API_KEY"], "sk-or-test-secret-value")
        self.assertNotIn("sk-or-test-secret-value", json.dumps(cfg_mod.provider_readiness(ws, env={"PATH": ""})))
        self.assertTrue(cfg_mod.provider_readiness(ws, env={"PATH": ""})["openrouter"]["ready"])

    def test_split_and_render_agents_md_integrity_and_cap(self) -> None:
        from harness_lib import state as state_mod

        rendered = state_mod.render_agents_md(
            "# Project Rules\n\n## Proje Temel Kuralları\n- Keep layers pure.",
            "- [AGR-001] [review] Validate boundaries.",
        )
        split = state_mod.split_agents_md(rendered)
        self.assertTrue(split.has_markers)
        self.assertTrue(split.marker_valid)
        self.assertIn("AGR-001", split.evolved_inner)
        self.assertEqual(len(split.evolved_sha256), 64)

        # Duplicate or stripped marker must fail marker_valid
        broken = rendered.replace("<!-- HARNESS_EVOLVED_END -->", "")
        self.assertFalse(state_mod.split_agents_md(broken).marker_valid)
        duplicated = rendered + "\n<!-- HARNESS_EVOLVED_START -->\n<!-- HARNESS_EVOLVED_END -->\n"
        self.assertFalse(state_mod.split_agents_md(duplicated).marker_valid)

        with self.assertRaises(ValueError):
            state_mod.render_agents_md("# Rules", "x" * 3200)

    def test_reference_transaction_blocks_direct_main_commit_and_allows_ff_only_merge(self) -> None:
        from harness_lib import state as state_mod

        ws = self._new_repo("reftx")
        status = state_mod.install_reference_transaction(ws)
        self.assertEqual(status, "installed")
        self.assertTrue(state_mod.is_reference_transaction_installed(ws))
        self.assertEqual(state_mod.install_reference_transaction(ws), "unchanged")

        env = dict(os.environ)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_AUTHOR_NAME"] = "Test"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        # Direct commit on main MUST fail with exit 1
        (ws / "direct.txt").write_text("blocked\n", encoding="utf-8")
        subprocess.run(["git", "add", "direct.txt"], cwd=ws, env=env, check=True)
        direct_commit = subprocess.run(
            ["git", "commit", "-m", "direct main commit"],
            cwd=ws,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(direct_commit.returncode, 0)
        self.assertIn("Blocked direct commit", direct_commit.stderr)
        subprocess.run(["git", "reset", "--hard", "HEAD"], cwd=ws, env=env, check=True, capture_output=True)

        # Commit on feature branch + git merge --ff-only into main MUST succeed
        subprocess.run(["git", "switch", "-c", "faz-1-feat"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "feat.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "feat.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: add ok"], cwd=ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "main"], cwd=ws, env=env, check=True, capture_output=True)
        ff_merge = subprocess.run(
            ["git", "merge", "--ff-only", "faz-1-feat"],
            cwd=ws,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(ff_merge.returncode, 0, msg=ff_merge.stderr)

        # Non-fast-forward rewind (git reset --hard HEAD~1) on main MUST fail with exit 1
        rewind = subprocess.run(
            ["git", "reset", "--hard", "HEAD~1"],
            cwd=ws,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(rewind.returncode, 0)
        self.assertIn("Blocked non-fast-forward", rewind.stderr)

    def test_stamps_slice_verify_pr_stamps_and_clear_pr_audit(self) -> None:
        from harness_lib import (
            VERIFY_STATUS_BUDGET_EXCEEDED,
            VERIFY_STATUS_OK,
            VERIFY_STATUS_STAMP_MISSING,
            stamps as stamps_mod,
            state as state_mod,
        )

        ws = self._new_repo("stamps")
        env = dict(os.environ)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_AUTHOR_NAME"] = "Test"
        env["GIT_AUTHOR_EMAIL"] = "test@example.com"
        env["GIT_COMMITTER_NAME"] = "Test"
        env["GIT_COMMITTER_EMAIL"] = "test@example.com"

        subprocess.run(["git", "switch", "-c", "feat-auth"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "service.py").write_text("def login() -> bool:\n    return True\n", encoding="utf-8")
        subprocess.run(["git", "add", "service.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: login"], cwd=ws, env=env, check=True, capture_output=True)

        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True)
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)

        # Missing track -> STAMP_MISSING
        res_missing = stamps_mod.verify_pr_stamps(ctx)
        self.assertFalse(res_missing.ok)
        self.assertEqual(res_missing.status, VERIFY_STATUS_STAMP_MISSING)

        # Quick-fix exempts review/mutation but enforces maxNewProdFiles=0 -> BUDGET_EXCEEDED on new file
        class _QFArgs:
            confidence = 0.95

        stamps_mod.cmd_quick_fix(_QFArgs(), ctx)
        res_qf_budget = stamps_mod.verify_pr_stamps(ctx)
        self.assertFalse(res_qf_budget.ok)
        self.assertEqual(res_qf_budget.status, VERIFY_STATUS_BUDGET_EXCEEDED)

        # Switch to small_change (maxNewProdFiles=2) -> now needs pr-review + mutation stamps
        class _TrackArgs:
            track_class = "small_change"
            confidence = 0.9

        stamps_mod.cmd_track(_TrackArgs(), ctx)
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_STAMP_MISSING)

        sha = state_mod.compute_code_tree_sha(ws)
        head_oid = state_mod.get_head_oid(ws)
        state_mod.atomic_write_json(
            ctx.branch_state_dir,
            "pr-review-pass.json",
            {
                "verdict": "PASS",
                "codeTreeSha": sha,
                "headOid": head_oid,
                "provider": "openrouter",
                "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
                "criticalCount": 0,
                "importantCount": 0,
                "timestamp": state_mod.utc_now_iso(),
            },
        )
        state_mod.atomic_write_json(
            ctx.branch_state_dir,
            "mutation.json",
            {
                "schemaVersion": 2,
                "verdict": "PASS",
                "codeTreeSha": sha,
                "score": 85.0,
                "threshold": 70,
                "timestamp": state_mod.utc_now_iso(),
            },
        )
        res_ok = stamps_mod.verify_pr_stamps(ctx)
        self.assertTrue(res_ok.ok, msg=res_ok.summary)
        self.assertEqual(res_ok.status, VERIFY_STATUS_OK)

        # Pending post-PR audit + clear-pr-audit with escaped dimensions closes local lifecycle
        state_mod.atomic_write_json(
            ctx.branch_state_dir,
            "pr-audit-pending.json",
            {
                "branch": "feat-auth",
                "headOid": head_oid,
                "codeTreeSha": sha,
                "mode": "local",
                "conversationId": "conv-1",
                "timestamp": state_mod.utc_now_iso(),
            },
        )
        state_mod.atomic_write_json(
            ctx.branch_state_dir,
            "pr-lifecycle.json",
            {
                "branch": "feat-auth",
                "headOid": head_oid,
                "mode": "local",
                "status": "open",
                "timestamp": state_mod.utc_now_iso(),
            },
        )
        self.assertEqual(stamps_mod.verify_pr_stamps(ctx).status, VERIFY_STATUS_STAMP_MISSING)

        class _ClearArgs:
            verdict = "PASS"
            critical = 0
            important = 0
            dimensions = "d2,d5"
            branch = "feat-auth"

        clear_res = stamps_mod.cmd_clear_pr_audit(_ClearArgs(), ctx)
        self.assertTrue(clear_res.ok)
        self.assertFalse((ctx.branch_state_dir / "pr-audit-pending.json").exists())
        lc_after = state_mod.read_json_file(ctx.branch_state_dir / "pr-lifecycle.json")
        self.assertEqual(lc_after["status"], "closed")
        metrics = state_mod.read_metrics(ws)
        self.assertEqual(metrics[-1]["kind"], "escapeCount")
        self.assertEqual(metrics[-1]["escapedDimensions"], ["d2", "d5"])

    def test_cli_router_21_commands_fail_closed_hooks_and_zero_external_access(self) -> None:
        cli = REPO_ROOT / "scripts" / "harness.py"

        # 1. pr-review MUST reject --round
        bad_round = subprocess.run(
            [
                sys.executable,
                str(cli),
                "pr-review",
                "--verdict",
                "PASS",
                "--critical",
                "0",
                "--important",
                "0",
                "--provider",
                "openrouter",
                "--model",
                "m",
                "--round",
                "1",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(bad_round.returncode, 0)

        # 2. Unloaded parallel phase module returns clean FAIL <cmd> module-not-loaded
        unloaded = subprocess.run(
            [sys.executable, str(cli), "doctor"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(unloaded.returncode, 1)
        self.assertIn("FAIL doctor module-not-loaded", unloaded.stdout)

        # 3. Unloaded hook pre-tool returns exit 0 with fail-closed deny JSON
        hook_pre = subprocess.run(
            [sys.executable, str(cli), "hook", "pre-tool"],
            cwd=REPO_ROOT,
            input="{}",
            capture_output=True,
            text=True,
        )
        self.assertEqual(hook_pre.returncode, 0)
        self.assertEqual(json.loads(hook_pre.stdout)["decision"], "deny")

        # 4. Provable zero external file access under sys.addaudithook inside subprocess
        ws = self._new_repo("audit")
        sandbox_home = ws / ".harness" / "cache" / "home"
        sandbox_tmp = ws / ".harness" / "cache" / "tmp"
        sandbox_home.mkdir(parents=True, exist_ok=True)
        sandbox_tmp.mkdir(parents=True, exist_ok=True)

        audit_runner = (
            "import os, sys\n"
            f"ALLOWED = ({str(ws.resolve())!r}, {str(REPO_ROOT.resolve())!r}, "
            "os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS = []\n"
            "EVENTS = {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _hook(ev, args):\n"
            "    if ev not in EVENTS or not args:\n"
            "        return\n"
            "    p = args[0]\n"
            "    if isinstance(p, int):\n"
            "        return\n"
            "    s = os.fsdecode(p)\n"
            "    real = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "    if not any(real == a or real.startswith(a.rstrip('/') + '/') for a in ALLOWED):\n"
            "        VIOLATIONS.append((ev, real))\n"
            "sys.addaudithook(_hook)\n"
            f"sys.path.insert(0, {str(SCRIPTS_DIR)!r})\n"
            "import harness\n"
            "rc = harness.main(['track', '--class', 'small_change'])\n"
            "assert rc == 0, rc\n"
            "assert not VIOLATIONS, VIOLATIONS\n"
            "assert sys.pycache_prefix.startswith(ALLOWED[0]) or sys.pycache_prefix.startswith(ALLOWED[1])\n"
        )
        env = dict(os.environ)
        env["HOME"] = str(sandbox_home)
        env["TMPDIR"] = str(sandbox_tmp)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        audit_proc = subprocess.run(
            [sys.executable, "-c", audit_runner],
            cwd=ws,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(audit_proc.returncode, 0, msg=f"{audit_proc.stdout}\n{audit_proc.stderr}")


if __name__ == "__main__":
    unittest.main()
