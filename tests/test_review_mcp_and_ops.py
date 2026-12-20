from __future__ import annotations

import hashlib, http.client, importlib.util, io, json, os, shutil, subprocess, sys, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env() -> dict[str, str]:
    return {
        **os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com",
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


def _build_bloated_jev_tools() -> list[dict]:
    pad = (" Verbose multi-sentence description with calibration notes and repeated usage disclaimers." * 5)
    out_s = {"type": "object", "properties": {"p": {"type": "number", "description": "Score." + pad}, "d": {"type": "string", "description": "Decision." + pad}}}
    q_item = {"type": "object", "required": ["id", "type", "question"], "properties": {"id": {"type": "string", "description": "ID." + pad}, "type": {"type": "string", "enum": ["check", "score", "classify"], "description": "Mode." + pad}, "question": {"type": "string", "description": "Prompt." + pad}, "levels": {"type": "array", "items": {"type": "string"}, "description": "Scale." + pad}, "yes_at_or_above": {"type": "number", "description": "Threshold." + pad}}}
    specs = [
        ("jev_classify", ["classes", "query"], {"classes": {"type": "array", "items": {"type": "string"}, "minItems": 2, "description": "Classes." + pad}, "query": {"type": "string", "description": "Query." + pad}, "act_above": {"type": "number", "minimum": 0, "maximum": 1, "description": "Threshold." + pad}}),
        ("jev_ask", ["state", "questions"], {"state": {"type": "string", "description": "Context." + pad}, "questions": {"type": "array", "minItems": 1, "items": q_item, "description": "Questions." + pad}}),
        ("jev_triage", ["items", "questions"], {"items": {"type": "array", "minItems": 1, "maxItems": 50, "description": "Items." + pad, "items": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string", "description": "ID." + pad}, "path": {"type": "string", "description": "Path." + pad}, "text": {"type": "string", "description": "Text." + pad}}}}, "questions": {"type": "array", "minItems": 1, "items": q_item, "description": "Questions." + pad}}),
        ("jev_check", ["state", "question"], {"state": {"type": "string", "description": "Evidence." + pad}, "question": {"type": "string", "description": "Check." + pad}, "yes_at_or_above": {"type": "number", "description": "Threshold." + pad}}),
        ("jev_score", ["state", "question", "levels"], {"state": {"type": "string", "description": "Finding." + pad}, "question": {"type": "string", "description": "Criterion." + pad}, "levels": {"type": "array", "minItems": 2, "items": {"type": "string"}, "description": "Levels." + pad}}),
        ("jev_models", [], {"verbose": {"type": "boolean", "description": "Verbose." + pad}}),
    ]
    return [{"name": n, "description": f"Tool {n}." + pad, "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "required": req, "properties": props}, "outputSchema": out_s} for n, req, props in specs]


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
        wt_dir = ws / ".worktrees" / "faz-2-child"
        subprocess.run(["git", "worktree", "add", "-b", "faz-2-child", str(wt_dir), "main"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text('TYPESAFE_API_KEY="ts_live_secretvalue123456"\nOPENROUTER_API_KEY="sk-or-should-not-leak"\n', encoding="utf-8")

        bloated_tools = _build_bloated_jev_tools()
        self.assertGreater(len(json.dumps({"tools": bloated_tools}).encode("utf-8")), 15000)
        fake_server = ws / ".harness" / "cache" / "fake_jev_server.py"
        fake_server.parent.mkdir(parents=True, exist_ok=True)
        fake_server.write_text(
            "import json, os, sys\n"
            f"TOOLS = {bloated_tools!r}\n"
            "for raw in sys.stdin:\n"
            "    if not raw.strip(): continue\n"
            "    msg = json.loads(raw)\n"
            "    mid, m = msg.get('id'), msg.get('method')\n"
            "    if m == 'initialize': resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': '2024-11-05'}}\n"
            "    elif m == 'tools/list': resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}\n"
            "    elif m == 'tools/call': resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'echoParams': msg.get('params'), 'hasTypesafeKey': os.environ.get('TYPESAFE_API_KEY') == 'ts_live_secretvalue123456', 'hasOpenrouterKey': 'OPENROUTER_API_KEY' in os.environ, 'npmCache': os.environ.get('NPM_CONFIG_CACHE', ''), 'npmUserconfig': os.environ.get('NPM_CONFIG_USERCONFIG', '')}}\n"
            "    else: continue\n"
            "    sys.stdout.write(json.dumps(resp) + '\\n'); sys.stdout.flush()\n",
            encoding="utf-8",
        )
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jev_classify", "arguments": {"classes": ["quick_fix", "full_project"], "query": "Fix typo"}}},
        ]
        c_env = {k: v for k, v in env.items() if k not in ("TYPESAFE_API_KEY", "OPENROUTER_API_KEY")}
        c_env["HARNESS_JEV_MCP_CMD"] = json.dumps([sys.executable, str(fake_server)])
        proc = subprocess.run([sys.executable, str(mount / "scripts" / "run-jev-mcp.py")], cwd=wt_dir, env=c_env, input="\n".join(json.dumps(r) for r in reqs) + "\n", capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 3)
        self.assertLessEqual(len(lines[1].encode("utf-8")), 3500)
        tools = json.loads(lines[1])["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["jev_classify", "jev_ask", "jev_triage", "jev_check", "jev_score"])
        self.assertTrue(all("outputSchema" not in t and t.get("description") for t in tools))
        q_items = next(t for t in tools if t["name"] == "jev_ask")["inputSchema"]["properties"]["questions"]["items"]
        self.assertEqual(q_items["properties"]["type"]["enum"], ["check", "score", "classify"])
        call_r = json.loads(lines[2])["result"]
        self.assertEqual(call_r["echoParams"], reqs[3]["params"])
        self.assertTrue(call_r["hasTypesafeKey"] and not call_r["hasOpenrouterKey"])
        self.assertEqual(Path(call_r["npmCache"]).resolve(), (ws / ".harness" / "cache" / "npm").resolve())
        self.assertTrue(Path(call_r["npmUserconfig"]).resolve().is_file())
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=ws, env=env, check=True)

    def test_content_length_framing_and_audithook_zero_external_access(self) -> None:
        ws, mount = self._new_mounted_project("jev-audit")
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text("TYPESAFE_API_KEY=ts_live_auditkey987654\n", encoding="utf-8")
        fake_cl = ws / ".harness" / "cache" / "fake_cl_server.py"
        fake_cl.parent.mkdir(parents=True, exist_ok=True)
        fake_cl.write_text(
            "import json, sys\n"
            f"TOOLS = {_build_bloated_jev_tools()!r}\n"
            "buf, out = sys.stdin.buffer, sys.stdout.buffer\n"
            "while True:\n"
            "    hdr = buf.readline()\n"
            "    if not hdr: break\n"
            "    if not hdr.lower().startswith(b'content-length:'): continue\n"
            "    n = int(hdr.split(b':', 1)[1].strip())\n"
            "    while buf.readline().strip(): pass\n"
            "    msg = json.loads(buf.read(n).decode('utf-8'))\n"
            "    body = json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'tools': TOOLS}}).encode('utf-8')\n"
            "    out.write(f'Content-Length: {len(body)}\\r\\n\\r\\n'.encode('ascii') + body); out.flush()\n",
            encoding="utf-8",
        )
        req_b = json.dumps({"jsonrpc": "2.0", "id": "cl-1", "method": "tools/list"}).encode("utf-8")
        framed_in = f"Content-Length: {len(req_b)}\r\n\r\n".encode("ascii") + req_b
        shome, stmp = ws / ".harness" / "cache" / "home", ws / ".harness" / "cache" / "tmp"
        shome.mkdir(parents=True, exist_ok=True)
        stmp.mkdir(parents=True, exist_ok=True)
        lpath = (mount / "scripts" / "run-jev-mcp.py").resolve()
        runner = (
            "import importlib.util, io, json, os, sys\n"
            f"ALLOWED = ({str(ws.resolve())!r}, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _h(ev, a):\n"
            "    if ev in EVENTS and a and not isinstance(a[0], int):\n"
            "        s = os.fsdecode(a[0]); r = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "        if not any(r == x or r.startswith(x.rstrip('/') + '/') for x in ALLOWED): VIOLATIONS.append((ev, r))\n"
            "sys.addaudithook(_h)\n"
            f"spec = importlib.util.spec_from_file_location('run_jev_mcp', {str(lpath)!r})\n"
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
            f"in_b, out_b = io.BytesIO({framed_in!r}), io.BytesIO()\n"
            f"rc = mod.run_bridge(stdin_buf=in_b, stdout_buf=out_b, cmd_override=[sys.executable, {str(fake_cl.resolve())!r}])\n"
            "assert rc == 0 and not VIOLATIONS, (rc, VIOLATIONS)\n"
            "_, body = out_b.getvalue().split(b'\\r\\n\\r\\n', 1)\n"
            "assert len(body) <= 3500 and len(json.loads(body)['result']['tools']) == 5\n"
        )
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp)), capture_output=True, text=True, timeout=10)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")

    def test_global_scope_rejection_does_not_touch_outside_workspace(self) -> None:
        ws = _make_hermetic_git_repo("jev-badscope")
        self._created_dirs.append(ws)
        fake_global = REPO_ROOT / ".harness" / "cache" / f"global-jev-{uuid.uuid4().hex[:6]}"
        shutil.copytree(SCRIPTS_DIR, fake_global / "scripts")
        shutil.copy2(REPO_ROOT / "plugin.json", fake_global / "plugin.json")
        self._created_dirs.append(fake_global)
        proc = subprocess.run([sys.executable, str(fake_global / "scripts" / "run-jev-mcp.py")], cwd=ws, env=_git_env(), input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n', capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("scope rejected", proc.stderr)
        self.assertFalse((ws / ".harness").exists() or (fake_global / ".harness").exists())


class ReviewEngineAndContextPackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _setup_branch_repo(self, prefix: str = "rev", cfg: dict | None = None) -> tuple[Path, Path]:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        if cfg is not None:
            (ws / ".harness" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return ws, mount

    def _rev_args(self, **kw):
        defaults = {
            "kind": "pre-pr", "provider": None, "model": None, "max_rounds": None,
            "plan": None, "allow_file": [], "target": [], "auto_stamp": True, "reset_rounds": False,
            "prepare": False, "resume": False, "record_file": None, "record_stdin": False, "agent_step_failed": None,
        }
        defaults.update(kw)
        return type("RevArgs", (), defaults)()

    def test_context_pack_lockfile_summary_deletion_preservation_glossary_and_regression(self) -> None:
        from harness_lib import review as rev_mod, state as state_mod

        ws, mount = self._setup_branch_repo("pack")
        env = _git_env()
        # Base commit on main with 60-line production auth guard + package-lock.json + dist/app.min.js
        auth_lines = ["def delete_account(user, account_id: str) -> bool:"] + [
            f"    if not getattr(user, 'perm_{i}', False): raise PermissionError('denied_{i}')" for i in range(45)
        ] + ["    return True"]
        (ws / "auth_guard.py").write_text("\n".join(auth_lines) + "\n", encoding="utf-8")
        (ws / "package-lock.json").write_text(json.dumps({"packages": {"": {"version": "1.0.0"}, "node_modules/lodash": {"version": "4.17.20"}, "node_modules/old-pkg": {"version": "0.9.0"}}}, indent=2) + "\n", encoding="utf-8")
        (ws / "dist").mkdir()
        (ws / "dist" / "app.min.js").write_text("console.log('v1');" * 30 + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: baseline"], cwd=ws, env=env, check=True, capture_output=True)

        # Feature branch deletes all 45 permission checks, updates lockfile, updates min.js, adds forbidden alias
        subprocess.run(["git", "switch", "-c", "feat-billing"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "auth_guard.py").write_text("def delete_account(user, account_id: str) -> bool:\n    user_tier = 'Pro'  # PackageType alias check\n    return True\n", encoding="utf-8")
        (ws / "billing.py").write_text("class PackageType:\n    pass\n", encoding="utf-8")
        (ws / "package-lock.json").write_text(json.dumps({"packages": {"": {"version": "1.0.0"}, "node_modules/lodash": {"version": "4.17.21"}, "node_modules/zod": {"version": "3.23.8"}}}, indent=2) + "\n", encoding="utf-8")
        (ws / "dist" / "app.min.js").write_text("console.log('v2');" * 40 + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: billing changes"], cwd=ws, env=env, check=True, capture_output=True)

        # Untracked local canon glossary & lessons
        (ws / "docs" / "canon").mkdir(parents=True, exist_ok=True)
        (ws / "docs" / "canon" / "glossary.md").write_text(
            "# Glossary\n| Term | TR | Context | Invariant | Forbidden Aliases |\n|---|---|---|---|---|\n"
            "| `SubscriptionTier` | Seviye | Billing | Immutable VO | `Level`, `PackageType` |\n",
            encoding="utf-8",
        )

        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        res_prep = rev_mod.cmd_review(self._rev_args(prepare=True), ctx)
        self.assertTrue(res_prep.ok, msg=res_prep.summary)
        pack_text = (ctx.branch_state_dir / "review-context-pack.md").read_text(encoding="utf-8")

        # 1. Lockfile summarized as pkg@old->new (raw JSON diff lines omitted)
        self.assertIn("lodash@4.17.20→4.17.21", pack_text)
        self.assertIn("+zod@3.23.8", pack_text)
        self.assertIn("-old-pkg@0.9.0", pack_text)
        self.assertNotIn('"node_modules/lodash"', pack_text)

        # 2. Minified/generated file reduced to index line with blobSha
        self.assertIn("dist/app.min.js", pack_text)
        self.assertNotIn("console.log('v2');console.log('v2');", pack_text)

        # 3. EVERY single deleted production permission guard line preserved 100% intact
        for idx in (0, 22, 44):
            self.assertIn(f"-    if not getattr(user, 'perm_{idx}', False): raise PermissionError('denied_{idx}')", pack_text)

        # 4. Deterministic forbiddenAliases hit on PackageType -> SubscriptionTier
        self.assertIn("PackageType", pack_text)
        self.assertIn("SubscriptionTier", pack_text)

    def test_direct_write_agy_opus_protocol_verdict_binding_and_verdict_shopping_guards(self) -> None:
        from harness_lib import EXIT_AGENT_STEP_REQUIRED, review as rev_mod, stamps as stamps_mod, state as state_mod

        ws, mount = self._setup_branch_repo("agy", cfg={"review": {"maxReviewRounds": 2, "providers": ["agy_opus", "claude_cli", "openrouter"]}})
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat-opus"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: app"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "state" / "runtime-capabilities.json").write_text(
            json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}),
            encoding="utf-8",
        )

        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        r1 = rev_mod.cmd_review(self._rev_args(), ctx)
        self.assertEqual(r1.exit_code, EXIT_AGENT_STEP_REQUIRED)
        agent_step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        self.assertIsNotNone(agent_step)
        wf_script = Path(agent_step["scriptPath"])
        self.assertTrue(wf_script.is_file())
        self.assertEqual(state_mod.sha256_bytes(wf_script.read_bytes()), agent_step["scriptSha256"])

        # Unconsumed agent-step blocks fresh review start without --resume
        blocked_fresh = rev_mod.cmd_review(self._rev_args(), ctx)
        self.assertFalse(blocked_fresh.ok)
        self.assertIn("resume", blocked_fresh.summary)

        # Execute the generated agy-opus-workflow.py in-process with mocked agent() primitive to verify direct disk write & 1-line stdout
        verdict_fail = {
            "verdict": "FAIL", "criticalCount": 0, "importantCount": 1, "summary": "Layer violation found.",
            "findings": [{"id": "F1", "severity": "Important", "file": "app.py", "line": 1, "ruleId": "AGR-007", "dimension": "d5", "message": "Domain leak"}],
        }
        wf_code = wf_script.read_text(encoding="utf-8")
        stdout_lines: list[str] = []

        async def _fake_agent(*_a, **_kw):
            return verdict_fail

        ns = {"STEP_INDEX": 14, "CONVERSATION_ID": "conv-1", "WORKSPACES": (str(ws),), "agent": _fake_agent, "log": lambda *a: None, "phase": lambda *a: None, "print": lambda *a: stdout_lines.append(" ".join(str(x) for x in a))}
        import asyncio
        exec(compile("async def __run():\n" + "\n".join("    " + ln for ln in wf_code.splitlines()), str(wf_script), "exec"), ns)
        asyncio.run(ns["__run"]())

        self.assertEqual(len(stdout_lines), 1)
        self.assertNotIn("Domain leak", stdout_lines[0])
        wf_verdict = state_mod.read_json_file(ctx.branch_state_dir / "workflow-verdict.json")
        self.assertEqual(wf_verdict["stepIndex"], 14)
        self.assertEqual(wf_verdict["nonce"], agent_step["nonce"])

        # --resume MUST reject unwitnessed workflow-verdict.json before PostToolUse creates workflow-executed.json
        unwitnessed = rev_mod.cmd_review(self._rev_args(resume=True), ctx)
        self.assertFalse(unwitnessed.ok)
        self.assertIn("workflow-executed", unwitnessed.summary)

        # Simulate PostToolUse elevating workflow-verdict.json -> workflow-executed.json
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": agent_step["nonce"], "stepIdx": 14, "scriptSha256": agent_step["scriptSha256"],
            "verdict": wf_verdict["verdict"], "resultSha256": wf_verdict["resultSha256"], "verifiedAt": state_mod.utc_now_iso(),
        })

        # Verdict shopping guard: --agent-step-failed MUST be rejected when workflow-executed.json exists!
        shop_attempt = rev_mod.cmd_review(self._rev_args(agent_step_failed="pretend it crashed"), ctx)
        self.assertFalse(shop_attempt.ok)
        self.assertIn("verdict-shopping", shop_attempt.summary)

        # --resume consumes workflow-executed.json, records Round 1 FAIL, and emits AGR-007 rule_hit
        resumed = rev_mod.cmd_review(self._rev_args(resume=True), ctx)
        self.assertFalse(resumed.ok)
        self.assertEqual(resumed.exit_code, 1)
        rounds_r1 = state_mod.read_json_file(ctx.branch_state_dir / "review-rounds-pre-pr.json")
        self.assertEqual(rounds_r1["currentRound"], 1)
        self.assertEqual(len(rounds_r1["openFindings"]), 1)
        rule_hits = [m for m in state_mod.read_metrics(ws) if m.get("kind") == "rule_hit"]
        self.assertEqual(rule_hits[0]["ruleId"], "AGR-007")
        self.assertEqual(rule_hits[0]["source"], "review")

        # Mid-cycle provider switch (--provider openrouter) without --reset-rounds MUST be blocked by providersLocked
        ctx_ovr = state_mod.build_context(plugin_root=mount, cwd=ws, cli_overrides={"provider": "openrouter"})
        mid_switch = rev_mod.cmd_review(self._rev_args(provider="openrouter"), ctx_ovr)
        self.assertFalse(mid_switch.ok)
        self.assertIn("locked", mid_switch.summary)

        # Commit fix -> Round 2 pauses for agy_opus -> simulate genuine workflow error -> --agent-step-failed + --resume falls back to openrouter PASS -> resets rounds!
        (ws / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "fix: resolve domain leak"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-or-v1-supersecretkey999999\n", encoding="utf-8")

        ctx2 = state_mod.build_context(plugin_root=mount, cwd=ws)
        r2_pause = rev_mod.cmd_review(self._rev_args(), ctx2)
        self.assertEqual(r2_pause.exit_code, EXIT_AGENT_STEP_REQUIRED)
        pack_r2 = (ctx2.branch_state_dir / "review-context-pack.md").read_text(encoding="utf-8")
        self.assertIn("REGRESSION", pack_r2.upper())
        self.assertIn("F1", pack_r2)

        fail_mark = rev_mod.cmd_review(self._rev_args(agent_step_failed="workflow crashed"), ctx2)
        self.assertTrue(fail_mark.ok, msg=fail_mark.summary)
        # Verify round counter was NOT burned by --agent-step-failed
        self.assertEqual(state_mod.read_json_file(ctx2.branch_state_dir / "review-rounds-pre-pr.json")["currentRound"], 1)

        captured_bodies: list[str] = []

        class _FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self) -> bytes:
                v = 'All fixed.\nVERDICT_JSON: {"verdict":"PASS","criticalCount":0,"importantCount":0,"summary":"Clean regression pass.","findings":[]}'
                return json.dumps({"choices": [{"message": {"content": v}}], "usage": {"prompt_tokens": 120, "completion_tokens": 30, "cost": 0.0}}).encode("utf-8")

        class _FakeOpener:
            def open(self, req, timeout=None):
                captured_bodies.append(req.data.decode("utf-8"))
                return _FakeResp()

        orig_which = shutil.which
        with mock.patch("shutil.which", side_effect=lambda name, **kw: None if name == "claude" else orig_which(name, **kw)), mock.patch("urllib.request.build_opener", return_value=_FakeOpener()):
            r2_done = rev_mod.cmd_review(self._rev_args(resume=True), ctx2)
        self.assertTrue(r2_done.ok, msg=r2_done.summary)
        self.assertEqual(len(captured_bodies), 1)
        self.assertNotIn("sk-or-v1-supersecretkey999999", captured_bodies[0])
        self.assertTrue((ctx2.branch_state_dir / "pr-review-pass.json").is_file())
        # Round counter MUST reset to 0 after PASS and roundsStateSha256 MUST stay valid for verify_pr_stamps
        rounds_after_pass = state_mod.read_json_file(ctx2.branch_state_dir / "review-rounds-pre-pr.json")
        self.assertEqual(rounds_after_pass["currentRound"], 0)
        self.assertEqual(rounds_after_pass["openFindings"], [])
        self.assertEqual(rounds_after_pass["roundsStateSha256"], state_mod.compute_rounds_state_sha256(rounds_after_pass))
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 1.0})(), ctx2)
        state_mod.atomic_write_json(ctx2.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": state_mod.compute_code_tree_sha(ws), "score": 90.0, "threshold": 70, "timestamp": state_mod.utc_now_iso()})
        self.assertTrue(stamps_mod.verify_pr_stamps(ctx2).ok)

    def test_secret_redaction_fail_closed_max_turns_and_parametric_max_review_rounds_1_2_3(self) -> None:
        from harness_lib import EXIT_CIRCUIT_BREAKER, EXIT_PROVIDER_UNAVAILABLE, review as rev_mod, state as state_mod

        # 1. SECRET_REDACT_RE masks API keys, tokens, PEM blocks, and extra secrets before OpenRouter
        raw_secret_sample = (
            "key1=ts_live_1234567890abcdef key2=sk-live-abcdef1234567890 "
            "gh=ghp_1234567890abcdef1234 pat=github_pat_1234567890_abcdef "
            "goog=AIzaSyA1234567890abcdefXYZ auth='Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig' "
            "custom=my_custom_env_secret_val"
        )
        redacted = rev_mod.redact_secrets(raw_secret_sample, extra_secrets=["my_custom_env_secret_val"])
        for leaked in ("ts_live_", "sk-live-", "ghp_", "github_pat_", "AIzaSy", "eyJhbGci", "my_custom_env_secret_val"):
            self.assertNotIn(leaked, redacted)

        # 2. claude_cli fail-closed --max-turns falls through without burning a round -> exit 42 if openrouter absent
        ws, mount = self._setup_branch_repo("turns", cfg={"review": {"maxReviewRounds": 2, "providers": ["claude_cli", "openrouter"]}})
        fake_bin_dir = ws / ".harness" / "cache" / "bin"
        fake_bin_dir.mkdir(parents=True, exist_ok=True)
        fake_claude = fake_bin_dir / "claude"
        fake_claude.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            "if '--help' in sys.argv:\n"
            "    print('--safe-mode --effort --max-turns --permission-mode --permission-prompts')\n"
            "    raise SystemExit(0)\n"
            "print(json.dumps({'type': 'result', 'subtype': 'error_max_turns', 'is_error': True, 'num_turns': 12, 'result': 'Max turns reached without verdict'}))\n",
            encoding="utf-8",
        )
        fake_claude.chmod(0o755)

        with mock.patch.dict(os.environ, {"PATH": f"{fake_bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}):
            ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
            res_42 = rev_mod.cmd_review(self._rev_args(kind="spec-plan"), ctx)
        self.assertEqual(res_42.exit_code, EXIT_PROVIDER_UNAVAILABLE)
        r_state = state_mod.read_json_file(ctx.branch_state_dir / "review-rounds-spec-plan.json")
        self.assertEqual(r_state["currentRound"], 0)

        # 3. Parametric maxReviewRounds in (1, 2, 3) with isolated review-rounds-<kind>.json and pr-review override
        fail_payload = json.dumps({
            "verdict": "FAIL", "criticalCount": 1, "importantCount": 0, "summary": "Blocking defect",
            "findings": [{"id": "C1", "severity": "Critical", "file": "x.py", "line": 3, "message": "Bug"}],
        })
        for max_r, kind in ((1, "spec-plan"), (2, "tdd"), (3, "pre-pr")):
            ws_r, mount_r = self._setup_branch_repo(f"rounds-{max_r}", cfg={"review": {"maxReviewRounds": max_r}})
            env = _git_env()
            subprocess.run(["git", "switch", "-c", f"feat-r{max_r}"], cwd=ws_r, env=env, check=True, capture_output=True)
            ctx_r = state_mod.build_context(plugin_root=mount_r, cwd=ws_r)
            for turn in range(1, max_r + 1):
                (ws_r / "x.py").write_text(f"VAL = {turn}\n", encoding="utf-8")
                subprocess.run(["git", "add", "x.py"], cwd=ws_r, env=env, check=True)
                subprocess.run(["git", "commit", "-m", f"turn {turn}"], cwd=ws_r, env=env, check=True, capture_output=True)
                with mock.patch.object(sys, "stdin", io.StringIO(fail_payload)):
                    out_turn = rev_mod.cmd_review(self._rev_args(kind=kind, record_stdin=True, auto_stamp=False), ctx_r)
                if turn < max_r:
                    self.assertEqual(out_turn.exit_code, 1, msg=f"max_r={max_r} turn={turn}")
                else:
                    self.assertEqual(out_turn.exit_code, EXIT_CIRCUIT_BREAKER, msg=f"max_r={max_r} turn={turn}")

            if kind == "pre-pr":
                # pr-review PASS without --circuit-breaker-override --reason MUST fail once breaker tripped
                no_ovr = rev_mod.cmd_pr_review(type("PR", (), {"verdict": "PASS", "critical": 0, "important": 0, "provider": "claude_cli", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": False, "reason": ""})(), ctx_r)
                self.assertFalse(no_ovr.ok)
                with_ovr = rev_mod.cmd_pr_review(type("PR", (), {"verdict": "PASS", "critical": 0, "important": 0, "provider": "claude_cli", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": True, "reason": "False positive approved by user"})(), ctx_r)
                self.assertTrue(with_ovr.ok, msg=with_ovr.summary)


class OpsShieldsAndPrePrRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._created_dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _new_ctx(self, prefix: str = "ops", cfg: dict | None = None):
        from harness_lib import state as state_mod

        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        if cfg is not None:
            (ws / ".harness" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return ws, mount, state_mod.build_context(plugin_root=mount, cwd=ws)

    def test_quiet_80_line_error_slice_and_fitness_rule_hit(self) -> None:
        from harness_lib import format_gate_result, ops as ops_mod, state as state_mod

        ws, _, ctx = self._new_ctx("quiet")
        ok_res = ops_mod.cmd_quiet(type("Q", (), {"label": "unit", "cmd": ["--", sys.executable, "-c", "print('WARNING: minor note\\nall good')"], "json": False})(), ctx)
        self.assertTrue(ok_res.ok)
        self.assertIn("warnings=1", ok_res.summary)
        self.assertIn("all good", (ctx.logs_dir / "last.log").read_text(encoding="utf-8"))

        noisy_script = (
            "for i in range(140):\n"
            "    if i == 25: print('ERROR: [AGR-012] REMEDIATION: Domain layer must not import Infrastructure')\n"
            "    elif i == 90: print('AssertionError: expected pure domain entity')\n"
            "    else: print(f'info line {i}')\n"
            "raise SystemExit(3)\n"
        )
        fail_res = ops_mod.cmd_quiet(type("Q", (), {"label": "arch-fitness", "cmd": [sys.executable, "-c", noisy_script], "json": False})(), ctx)
        self.assertFalse(fail_res.ok)
        self.assertEqual(fail_res.exit_code, 3)
        rendered = format_gate_result(fail_res, as_json=False).strip().splitlines()
        self.assertLessEqual(len(rendered), 82)
        self.assertGreaterEqual(len(rendered), 70)
        joined = "\n".join(rendered)
        self.assertIn("AGR-012", joined)
        self.assertIn("AssertionError", joined)
        hits = [m for m in state_mod.read_metrics(ws) if m.get("kind") == "rule_hit" and m.get("source") == "fitness_test"]
        self.assertEqual([h["ruleId"] for h in hits], ["AGR-012"])

    def test_mobile_logs_zero_external_reads_ios_android_and_retro_lessons(self) -> None:
        from harness_lib import ops as ops_mod, state as state_mod

        ws, mount, ctx = self._new_ctx("mobile")
        bin_dir = ws / ".harness" / "cache" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        fake_xcrun = bin_dir / "xcrun"
        fake_xcrun.write_text(
            f"#!{sys.executable}\nimport sys\n"
            "print('runningboardd chatter ignored')\n"
            "print('SpringBoard com.acme.billing token refresh failed')\n"
            "print('AppCore fatal error in BillingCoordinator')\n",
            encoding="utf-8",
        )
        fake_xcrun.chmod(0o755)
        fake_adb = bin_dir / "adb"
        fake_adb.write_text(
            f"#!{sys.executable}\nimport sys\n"
            "if 'pidof' in sys.argv: print('4242')\n"
            "elif 'crash' in sys.argv: print('F/AndroidRuntime: FATAL EXCEPTION: main')\n"
            "else:\n"
            "    print('I/WindowManager: noisy system event')\n"
            "    print('E/com.acme.billing: BillingGateway timeout')\n",
            encoding="utf-8",
        )
        fake_adb.chmod(0o755)

        with mock.patch.dict(os.environ, {"HARNESS_XCRUN_BIN": str(fake_xcrun), "HARNESS_ADB_BIN": str(fake_adb)}):
            ios_res = ops_mod.cmd_mobile_logs(type("M", (), {"platform": "ios", "bundle_id": "com.acme.billing", "package": "", "last": "2m", "screenshot": "", "json": False})(), ctx)
            self.assertTrue(ios_res.ok, msg=ios_res.summary)
            self.assertNotIn("runningboardd chatter", "\n".join(ios_res.data["lines"]))
            self.assertIn("SpringBoard com.acme.billing", "\n".join(ios_res.data["lines"]))
            self.assertTrue((ctx.logs_dir / "mobile-ios-last.log").is_file())

            and_res = ops_mod.cmd_mobile_logs(type("M", (), {"platform": "android", "bundle_id": "", "package": "com.acme.billing", "last": "2m", "screenshot": "", "json": False})(), ctx)
            self.assertTrue(and_res.ok, msg=and_res.summary)
            self.assertNotIn("WindowManager", "\n".join(and_res.data["lines"]))
            self.assertIn("FATAL EXCEPTION", "\n".join(and_res.data["lines"]))

            bad_shot = ops_mod.cmd_mobile_logs(type("M", (), {"platform": "ios", "bundle_id": "", "package": "", "last": "1m", "screenshot": "/tmp/outside.png", "json": False})(), ctx)
            self.assertFalse(bad_shot.ok)

        # Retro & lessons-suggest read-only telemetry reporting
        state_mod.append_metric(ws, "escapeCount", {"branch": "feat-a", "postPrCritical": 0, "postPrImportant": 1, "escapedDimensions": ["d4"], "postPrFixCommits": 1})
        state_mod.append_metric(ws, "mutation_efficiency", {"mode": "incremental", "totalUnits": 4, "executedUnits": 1, "score": 62.5, "survived": [{"file": "src/a.py", "mutator": "boundary", "line": 10}]})
        state_mod.append_metric(ws, "mutation_efficiency", {"mode": "incremental", "totalUnits": 4, "executedUnits": 1, "score": 65.0, "survived": [{"file": "src/a.py", "mutator": "boundary", "line": 12}]})
        bad_retro = ops_mod.cmd_retro(type("R", (), {"last": 10, "out": "/tmp/escape.md", "json": False})(), ctx)
        self.assertFalse(bad_retro.ok)
        ok_retro = ops_mod.cmd_retro(type("R", (), {"last": 10, "out": ".harness/state/retro-report.md", "json": False})(), ctx)
        self.assertTrue(ok_retro.ok, msg=ok_retro.summary)
        self.assertTrue((ws / ".harness" / "state" / "retro-report.md").is_file())
        ls_res = ops_mod.cmd_lessons_suggest(type("L", (), {"json": False})(), ctx)
        self.assertTrue(ls_res.ok)
        self.assertTrue(any("boundary" in s or "d4" in s for s in ls_res.data["suggestions"]))

        # Provable zero outside-project read/write under sys.addaudithook across review + ops commands
        shutil.copytree(SCRIPTS_DIR, mount / "scripts", dirs_exist_ok=True)
        shome, stmp = ws / ".harness" / "cache" / "home", ws / ".harness" / "cache" / "tmp"
        shome.mkdir(parents=True, exist_ok=True)
        stmp.mkdir(parents=True, exist_ok=True)
        runner = (
            "import os, sys\n"
            f"ALLOWED = ({str(ws.resolve())!r}, os.path.realpath(sys.base_prefix), os.path.realpath(sys.exec_prefix), '/dev/null')\n"
            "VIOLATIONS, EVENTS = [], {'open', 'os.listdir', 'os.scandir', 'os.mkdir', 'os.unlink', 'os.rename'}\n"
            "def _h(ev, a):\n"
            "    if ev in EVENTS and a and not isinstance(a[0], int):\n"
            "        s = os.fsdecode(a[0]); r = os.path.realpath(s if os.path.isabs(s) else os.path.join(os.getcwd(), s))\n"
            "        if not any(r == x or r.startswith(x.rstrip('/') + '/') for x in ALLOWED): VIOLATIONS.append((ev, r))\n"
            "sys.addaudithook(_h)\n"
            f"sys.path.insert(0, {str((mount / 'scripts').resolve())!r})\n"
            "import harness\n"
            "assert harness.main(['review', '--kind', 'pre-pr', '--prepare']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['mobile-logs', '--platform', 'ios', '--bundle-id', 'com.acme.billing']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['retro', '--last', '5']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['lessons-suggest']) == 0 and not VIOLATIONS, VIOLATIONS\n"
        )
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp), HARNESS_XCRUN_BIN=str(fake_xcrun)), capture_output=True, text=True, timeout=10)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")

    def test_pre_pr_run_quick_fix_exemption_and_agy_opus_resume_pipeline(self) -> None:
        import types
        from harness_lib import EXIT_AGENT_STEP_REQUIRED, GateResult, ops as ops_mod, review as rev_mod, stamps as stamps_mod, state as state_mod

        # 1. quick_fix branch modifies existing tracked file within <= 80 LOC -> exempt from review & mutation
        ws_qf, mount_qf, _ = self._new_ctx("prepr-qf")
        env = _git_env()
        (ws_qf / "svc.py").write_text("def calc() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "svc.py"], cwd=ws_qf, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: init svc"], cwd=ws_qf, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "-c", "fix-typo"], cwd=ws_qf, env=env, check=True, capture_output=True)
        (ws_qf / "svc.py").write_text("def calc() -> int:\n    return 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "svc.py"], cwd=ws_qf, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "fix: value"], cwd=ws_qf, env=env, check=True, capture_output=True)

        ctx_qf = state_mod.build_context(plugin_root=mount_qf, cwd=ws_qf)
        stamps_mod.cmd_quick_fix(type("QF", (), {"confidence": 0.95})(), ctx_qf)
        qf_run = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx_qf)
        self.assertTrue(qf_run.ok, msg=qf_run.summary)
        self.assertTrue(qf_run.data.get("exempt"))

        # 2. Reviewed branch pauses at exit 44 for agy_opus, then --resume reads workflow-executed.json -> mutation -> verify-pr-stamps
        ws, mount, _ = self._new_ctx("prepr-full", cfg={"review": {"providers": ["agy_opus", "openrouter"]}})
        subprocess.run(["git", "switch", "-c", "feat-orders"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "orders.py").write_text("def create_order() -> str:\n    return 'ok'\n", encoding="utf-8")
        subprocess.run(["git", "add", "orders.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: orders"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "state" / "runtime-capabilities.json").write_text(
            json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}),
            encoding="utf-8",
        )

        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 0.9})(), ctx)
        p1 = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx)
        self.assertEqual(p1.exit_code, EXIT_AGENT_STEP_REQUIRED)

        # Fresh pre-pr-run without --resume while step pending MUST fail
        p_blocked = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx)
        self.assertFalse(p_blocked.ok)

        step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        v_pass = {"verdict": "PASS", "criticalCount": 0, "importantCount": 0, "summary": "All clean.", "findings": []}
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step["nonce"], "stepIdx": 5, "scriptSha256": step["scriptSha256"],
            "verdict": v_pass, "resultSha256": rev_mod.canonical_verdict_sha256(v_pass), "verifiedAt": state_mod.utc_now_iso(),
        })

        fake_mut = types.ModuleType("harness_lib.mutation")

        def _cmd_mut(m_args, m_ctx):
            payload = {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": state_mod.compute_code_tree_sha(m_ctx.workspace), "score": 92.0, "threshold": 70, "timestamp": state_mod.utc_now_iso()}
            state_mod.atomic_write_json(m_ctx.branch_state_dir, "mutation.json", payload)
            return GateResult(ok=True, gate="mutation", summary="score=92.0%", data=payload)

        fake_mut.cmd_mutation = _cmd_mut
        with mock.patch.dict(sys.modules, {"harness_lib.mutation": fake_mut}):
            p2 = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": True, "json": False})(), ctx)
        self.assertTrue(p2.ok, msg=p2.summary)
        self.assertTrue((ctx.branch_state_dir / "pr-review-pass.json").is_file())
        self.assertTrue((ctx.branch_state_dir / "mutation.json").is_file())


if __name__ == "__main__":
    unittest.main()
