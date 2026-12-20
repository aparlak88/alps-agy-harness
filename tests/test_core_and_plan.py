from __future__ import annotations

from pathlib import Path
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


GOLDEN_RUNTIME_FIXTURES = {
    "runtimeCapabilities": {
        "schemaVersion": 1,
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


if __name__ == "__main__":
    unittest.main()
