from __future__ import annotations

import importlib.util, io, json, os, shutil, subprocess, sys, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }


def _make_hermetic_git_repo(prefix: str = "f2") -> Path:
    base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    base.mkdir(parents=True, exist_ok=True)
    ws = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "chore: root"], cwd=ws, env=env, check=True, capture_output=True)
    return ws


def _load_jev_launcher_module():
    script_path = SCRIPTS_DIR / "run-jev-mcp.py"
    spec = importlib.util.spec_from_file_location("run_jev_mcp", script_path)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Missing {script_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _build_bloated_jev_tools() -> list[dict]:
    """Simulate a ~19KB verbose Zod-generated tools/list payload from jev-mcp (6 tools + outputSchema)."""
    pad = (
        " This verbose multi-sentence description repeats examples, internal calibration notes, "
        "token probability disclaimers, and default behaviour across multiple paragraphs so raw "
        "uncompressed schemas burn ~4800 tokens on every model turn."
    ) * 2
    out_schema = {
        "type": "object",
        "properties": {
            "probability": {"type": "number", "description": "Calibrated probability score." + pad},
            "decision": {"type": "string", "description": "Thresholded categorical decision." + pad},
            "diagnostics": {"type": "object", "description": "Raw logprob metadata." + pad},
        },
    }
    return [
        {
            "name": "jev_classify",
            "description": "Classify an incoming request or engineering task into mutually exclusive classes." + pad,
            "inputSchema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "additionalProperties": False,
                "required": ["classes", "query"],
                "properties": {
                    "classes": {"type": "array", "items": {"type": "string"}, "minItems": 2, "description": "Ordered candidate class names." + pad},
                    "query": {"type": "string", "minLength": 1, "description": "User prompt or classification subject." + pad},
                    "act_above": {"type": "number", "minimum": 0, "maximum": 1, "description": "Minimum confidence threshold to act autonomously." + pad},
                    "context": {"type": "string", "description": "Optional repository or architectural context." + pad},
                },
            },
            "outputSchema": out_schema,
        },
        {
            "name": "jev_ask",
            "description": "Run multiple typed probabilistic check, score, or classify questions in one batched call." + pad,
            "inputSchema": {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "additionalProperties": False,
                "required": ["state", "questions"],
                "properties": {
                    "state": {"type": "string", "description": "Shared context or candidate findings block." + pad},
                    "questions": {
                        "type": "array",
                        "minItems": 1,
                        "description": "Typed calibration questions evaluated in one batch." + pad,
                        "items": {
                            "type": "object",
                            "required": ["id", "type", "question"],
                            "properties": {
                                "id": {"type": "string", "description": "Stable question identifier." + pad},
                                "type": {"type": "string", "enum": ["check", "score", "classify"], "description": "Question evaluation mode." + pad},
                                "question": {"type": "string", "description": "Concrete verification or severity prompt." + pad},
                                "levels": {"type": "array", "items": {"type": "string"}, "description": "Ordered levels when type is score." + pad},
                                "yes_at_or_above": {"type": "number", "description": "Grounding threshold when type is check." + pad},
                            },
                        },
                    },
                },
            },
            "outputSchema": out_schema,
        },
        {
            "name": "jev_triage",
            "description": "Screen up to 50 files or diff hunks out-of-context against typed risk questions." + pad,
            "inputSchema": {
                "type": "object",
                "required": ["items", "questions"],
                "properties": {
                    "items": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 50,
                        "description": "Files or hunks to screen." + pad,
                        "items": {
                            "type": "object",
                            "required": ["id"],
                            "properties": {
                                "id": {"type": "string", "description": "Item identifier." + pad},
                                "path": {"type": "string", "description": "Workspace file path." + pad},
                                "text": {"type": "string", "description": "Inline snippet when path is omitted." + pad},
                            },
                        },
                    },
                    "questions": {
                        "type": "array",
                        "minItems": 1,
                        "description": "Risk screening questions." + pad,
                        "items": {
                            "type": "object",
                            "required": ["id", "type", "question"],
                            "properties": {
                                "id": {"type": "string", "description": "Question ID." + pad},
                                "type": {"type": "string", "enum": ["check", "score"], "description": "Evaluation mode." + pad},
                                "question": {"type": "string", "description": "Risk question." + pad},
                            },
                        },
                    },
                },
            },
            "outputSchema": out_schema,
        },
        {
            "name": "jev_check",
            "description": "Evaluate a single binary grounding or invariant check with calibrated confidence." + pad,
            "inputSchema": {
                "type": "object",
                "required": ["state", "question"],
                "properties": {
                    "state": {"type": "string", "description": "Evidence or candidate finding summary." + pad},
                    "question": {"type": "string", "description": "Yes/no verification question." + pad},
                    "yes_at_or_above": {"type": "number", "minimum": 0, "maximum": 1, "description": "Probability threshold for yes." + pad},
                },
            },
            "outputSchema": out_schema,
        },
        {
            "name": "jev_score",
            "description": "Calibrate a finding or option onto an ordered categorical severity scale." + pad,
            "inputSchema": {
                "type": "object",
                "required": ["state", "question", "levels"],
                "properties": {
                    "state": {"type": "string", "description": "Finding context and file:line evidence." + pad},
                    "question": {"type": "string", "description": "Scoring criterion." + pad},
                    "levels": {"type": "array", "minItems": 2, "items": {"type": "string"}, "description": "Ordered scale such as Minor, Important, Critical." + pad},
                },
            },
            "outputSchema": out_schema,
        },
        {
            "name": "jev_models",
            "description": "List available backend calibration models and pricing metadata." + pad,
            "inputSchema": {"type": "object", "properties": {"verbose": {"type": "boolean", "description": "Include model details." + pad}}},
            "outputSchema": out_schema,
        },
    ]


class JevMcpLauncherTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []

    def tearDown(self) -> None:
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _new_mounted_project(self, prefix: str = "jev") -> tuple[Path, Path]:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        shutil.copytree(SCRIPTS_DIR, mount / "scripts")
        shutil.copy2(REPO_ROOT / "plugin.json", mount / "plugin.json")
        return ws, mount

    def test_stdio_bridge_schema_compression_budget_passthrough_and_worktree_env(self) -> None:
        ws, mount = self._new_mounted_project("jev-bridge")
        env = _git_env()
        # Create a linked worktree to verify --git-common-dir resolution of main_project_root/.harness/secrets.env
        wt_dir = ws / ".worktrees" / "faz-2-child"
        subprocess.run(["git", "worktree", "add", "-b", "faz-2-child", str(wt_dir), "main"], cwd=ws, env=env, check=True, capture_output=True)

        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text(
            'TYPESAFE_API_KEY="ts_live_secretvalue123456"\nOPENROUTER_API_KEY="sk-or-should-not-leak-to-jev"\n',
            encoding="utf-8",
        )

        bloated_tools = _build_bloated_jev_tools()
        self.assertGreater(len(json.dumps({"tools": bloated_tools}).encode("utf-8")), 15000)

        fake_server = ws / ".harness" / "cache" / "fake_jev_server.py"
        fake_server.parent.mkdir(parents=True, exist_ok=True)
        fake_server.write_text(
            "import json, os, sys\n"
            f"TOOLS = {bloated_tools!r}\n"
            "for raw in sys.stdin:\n"
            "    line = raw.strip()\n"
            "    if not line:\n"
            "        continue\n"
            "    msg = json.loads(line)\n"
            "    mid = msg.get('id')\n"
            "    method = msg.get('method')\n"
            "    if method == 'initialize':\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': '2024-11-05', 'capabilities': {'tools': {}}}}\n"
            "    elif method == 'tools/list':\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}\n"
            "    elif method == 'tools/call':\n"
            "        resp = {\n"
            "            'jsonrpc': '2.0',\n"
            "            'id': mid,\n"
            "            'result': {\n"
            "                'echoParams': msg.get('params'),\n"
            "                'hasTypesafeKey': os.environ.get('TYPESAFE_API_KEY') == 'ts_live_secretvalue123456',\n"
            "                'hasOpenrouterKey': 'OPENROUTER_API_KEY' in os.environ,\n"
            "                'npmCache': os.environ.get('NPM_CONFIG_CACHE', ''),\n"
            "                'npmUserconfig': os.environ.get('NPM_CONFIG_USERCONFIG', ''),\n"
            "            },\n"
            "        }\n"
            "    else:\n"
            "        continue\n"
            "    sys.stdout.write(json.dumps(resp) + '\\n')\n"
            "    sys.stdout.flush()\n",
            encoding="utf-8",
        )

        launcher = mount / "scripts" / "run-jev-mcp.py"
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "jev_classify", "arguments": {"classes": ["quick_fix", "full_project"], "query": "Fix typo", "act_above": 0.8}},
            },
        ]
        stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
        child_env = {**env, "HARNESS_JEV_MCP_CMD": json.dumps([sys.executable, str(fake_server)])}
        child_env.pop("TYPESAFE_API_KEY", None)
        child_env.pop("OPENROUTER_API_KEY", None)

        proc = subprocess.run(
            [sys.executable, str(launcher)],
            cwd=wt_dir,
            env=child_env,
            input=stdin_payload,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)

        tools_resp_raw = lines[1]
        self.assertLessEqual(len(tools_resp_raw.encode("utf-8")), 3500)
        tools_resp = json.loads(tools_resp_raw)
        tools = tools_resp["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(names, ["jev_classify", "jev_ask", "jev_triage", "jev_check", "jev_score"])
        for t in tools:
            self.assertNotIn("outputSchema", t)
            self.assertTrue(t.get("description"))
            self.assertIn("inputSchema", t)

        ask_tool = next(t for t in tools if t["name"] == "jev_ask")
        q_items = ask_tool["inputSchema"]["properties"]["questions"]["items"]
        self.assertEqual(q_items["required"], ["id", "type", "question"])
        self.assertEqual(q_items["properties"]["type"]["enum"], ["check", "score", "classify"])

        call_resp = json.loads(lines[2])["result"]
        self.assertEqual(call_resp["echoParams"], requests[3]["params"])
        self.assertTrue(call_resp["hasTypesafeKey"])
        self.assertFalse(call_resp["hasOpenrouterKey"])
        expected_npm = str((ws / ".harness" / "cache" / "npm").resolve())
        self.assertEqual(Path(call_resp["npmCache"]).resolve(), Path(expected_npm))
        self.assertTrue(Path(call_resp["npmUserconfig"]).resolve().is_file())
        self.assertEqual(Path(call_resp["npmUserconfig"]).resolve().parent, Path(expected_npm))

        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=ws, env=env, check=True)

    def test_content_length_framing_and_audithook_zero_external_access(self) -> None:
        ws, mount = self._new_mounted_project("jev-audit")
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text("TYPESAFE_API_KEY=ts_live_auditkey987654\n", encoding="utf-8")

        fake_lsp_mcp = ws / ".harness" / "cache" / "fake_cl_server.py"
        fake_lsp_mcp.parent.mkdir(parents=True, exist_ok=True)
        bloated = _build_bloated_jev_tools()
        fake_lsp_mcp.write_text(
            "import json, sys\n"
            f"TOOLS = {bloated!r}\n"
            "buf = sys.stdin.buffer\n"
            "out = sys.stdout.buffer\n"
            "while True:\n"
            "    hdr = buf.readline()\n"
            "    if not hdr:\n"
            "        break\n"
            "    if not hdr.lower().startswith(b'content-length:'):\n"
            "        continue\n"
            "    n = int(hdr.split(b':', 1)[1].strip())\n"
            "    while buf.readline().strip():\n"
            "        pass\n"
            "    msg = json.loads(buf.read(n).decode('utf-8'))\n"
            "    if msg.get('method') == 'tools/list':\n"
            "        body = json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'tools': TOOLS}}).encode('utf-8')\n"
            "        out.write(f'Content-Length: {len(body)}\\r\\n\\r\\n'.encode('ascii') + body)\n"
            "        out.flush()\n",
            encoding="utf-8",
        )

        req_bytes = json.dumps({"jsonrpc": "2.0", "id": "cl-1", "method": "tools/list"}).encode("utf-8")
        framed_in = f"Content-Length: {len(req_bytes)}\r\n\r\n".encode("ascii") + req_bytes

        shome = ws / ".harness" / "cache" / "home"
        stmp = ws / ".harness" / "cache" / "tmp"
        shome.mkdir(parents=True, exist_ok=True)
        stmp.mkdir(parents=True, exist_ok=True)

        launcher_path = (mount / "scripts" / "run-jev-mcp.py").resolve()
        runner = (
            "import importlib.util, io, json, os, sys\n"
            f"ALLOWED = ({str(ws.resolve())!r}, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _h(ev, a):\n"
            "    if ev in EVENTS and a and not isinstance(a[0], int):\n"
            "        s = os.fsdecode(a[0]); r = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "        if not any(r == x or r.startswith(x.rstrip('/') + '/') for x in ALLOWED):\n"
            "            VIOLATIONS.append((ev, r))\n"
            "sys.addaudithook(_h)\n"
            f"spec = importlib.util.spec_from_file_location('run_jev_mcp', {str(launcher_path)!r})\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            f"in_buf = io.BytesIO({framed_in!r})\n"
            "out_buf = io.BytesIO()\n"
            f"rc = mod.run_bridge(stdin_buf=in_buf, stdout_buf=out_buf, cmd_override=[sys.executable, {str(fake_lsp_mcp.resolve())!r}])\n"
            "assert rc == 0 and not VIOLATIONS, (rc, VIOLATIONS)\n"
            "raw_out = out_buf.getvalue()\n"
            "assert raw_out.startswith(b'Content-Length:'), raw_out[:60]\n"
            "_, body = raw_out.split(b'\\r\\n\\r\\n', 1)\n"
            "assert len(body) <= 3500, len(body)\n"
            "parsed = json.loads(body.decode('utf-8'))\n"
            "assert len(parsed['result']['tools']) == 5\n"
        )
        env = dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp))
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")

    def test_global_scope_rejection_does_not_touch_outside_workspace(self) -> None:
        ws = _make_hermetic_git_repo("jev-badscope")
        self._created_dirs.append(ws)
        fake_global = REPO_ROOT / ".harness" / "cache" / f"global-jev-{uuid.uuid4().hex[:6]}"
        shutil.copytree(SCRIPTS_DIR, fake_global / "scripts")
        shutil.copy2(REPO_ROOT / "plugin.json", fake_global / "plugin.json")
        self._created_dirs.append(fake_global)

        proc = subprocess.run(
            [sys.executable, str(fake_global / "scripts" / "run-jev-mcp.py")],
            cwd=ws,
            env=_git_env(),
            input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n",
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("scope rejected", proc.stderr)
        self.assertFalse((ws / ".harness").exists())
        self.assertFalse((fake_global / ".harness").exists())


if __name__ == "__main__":
    unittest.main()
