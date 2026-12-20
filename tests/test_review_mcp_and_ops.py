from __future__ import annotations
import asyncio, io, json, os, shutil, subprocess, sys, types, unittest, uuid  # noqa: E401
from pathlib import Path
from unittest import mock
REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path: sys.path.insert(0, str(SCRIPTS_DIR))
def _git_env() -> dict[str, str]:
    return {
        **os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com", "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
def _make_hermetic_git_repo(prefix: str = "f2") -> Path:
    base = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    base.mkdir(parents=True, exist_ok=True)
    ws = base / f"{prefix}-{uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "chore: root"], cwd=ws, env=env, check=True, capture_output=True)
    return ws
def _build_bloated_jev_tools(extra_props: int = 0) -> list[dict]:
    pad = " Verbose multi-sentence description (e.g. calibration note) with repeated usage disclaimers." * 5
    out_s = {"type": "object", "properties": {"p": {"type": "number", "description": "Score." + pad}, "d": {"type": "string", "description": "Decision." + pad}}}
    q_def = {"type": "object", "additionalProperties": False, "required": ["id", "type", "question"], "properties": {"id": {"type": "string", "description": "ID." + pad}, "type": {"type": "string", "enum": ["check", "score", "classify"], "description": "Mode." + pad}, "question": {"type": "string", "description": "Prompt." + pad}, "levels": {"type": "array", "uniqueItems": True, "items": {"type": "string"}, "description": "Scale." + pad}, "yes_at_or_above": {"type": "number", "description": "Threshold." + pad}}}
    q_ref = {"$ref": "#/$defs/QuestionItem"}
    extra = {f"opt_field_{i}": {"type": "string", "description": f"Field {i} detail (e.g. value)." + pad} for i in range(extra_props)}
    specs = [
        ("jev_classify", ["classes", "query"], {"classes": {"type": "array", "items": {"type": "string"}, "minItems": 2, "description": "Classes." + pad}, "query": {"type": "string", "description": "Query." + pad}, "act_above": {"type": "number", "minimum": 0, "maximum": 1, "description": "Threshold." + pad}, **extra}, None),
        ("jev_ask", ["state", "questions"], {"state": {"type": "string", "description": "Context." + pad}, "questions": {"type": "array", "minItems": 1, "items": q_ref, "description": "Questions." + pad}}, {"QuestionItem": q_def}),
        ("jev_triage", ["items", "questions"], {"items": {"type": "array", "minItems": 1, "maxItems": 50, "description": "Items." + pad, "items": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string", "description": "ID." + pad}, "path": {"type": "string", "description": "Path." + pad}, "text": {"type": "string", "description": "Text." + pad}}}}, "questions": {"type": "array", "minItems": 1, "items": q_ref, "description": "Questions." + pad}}, {"QuestionItem": q_def}),
        ("jev_check", ["state", "question"], {"state": {"type": "string", "description": "Evidence." + pad}, "question": {"type": "string", "description": "Check." + pad}, "yes_at_or_above": {"type": "number", "description": "Threshold." + pad}}, None),
        ("jev_score", ["state", "question", "levels"], {"state": {"type": "string", "description": "Finding." + pad}, "question": {"type": "string", "description": "Criterion." + pad}, "levels": {"type": "array", "minItems": 2, "items": {"type": "string"}, "description": "Levels." + pad}}, None),
        ("jev_models", [], {"verbose": {"type": "boolean", "description": "Verbose." + pad}}, None)]
    out = []
    for n, req, props, defs in specs:
        in_s = {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object", "required": req, "properties": props, **({"$defs": defs} if defs else {})}
        out.append({"name": n, "description": f"Tool {n} (e.g. calibrated)." + pad, "inputSchema": in_s, "outputSchema": out_s})
    return out

class JevMcpLauncherTests(unittest.TestCase):
    def setUp(self) -> None: self._created_dirs: list[Path] = []
    def tearDown(self) -> None:
        for d in self._created_dirs: shutil.rmtree(d, ignore_errors=True)
    def _new_mounted_project(self, prefix: str = "jev") -> tuple[Path, Path]:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        shutil.copytree(SCRIPTS_DIR, mount / "scripts")
        shutil.copy2(REPO_ROOT / "plugin.json", mount / "plugin.json")
        return ws, mount
    def test_stdio_bridge_schema_compression_refs_sandbox_and_self_host_worktree(self) -> None:
        ws, mount = self._new_mounted_project("jev-bridge")
        env = _git_env()
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text('TYPESAFE_API_KEY="ts_live_secretvalue123456"\nOPENROUTER_API_KEY="sk-or-v1-shouldnotleak123456"\n', encoding="utf-8")
        bloated_tools = _build_bloated_jev_tools()
        self.assertGreater(len(json.dumps({"tools": bloated_tools}).encode("utf-8")), 15000)
        fake_server = ws / ".harness" / "cache" / "fake_jev_server.py"
        fake_server.parent.mkdir(parents=True, exist_ok=True)
        fake_server.write_text(
            "import json, os, sys\n"
            f"TOOLS = {bloated_tools!r}\n"
            "for raw in sys.stdin:\n"
            "    if not raw.strip(): continue\n"
            "    msg = json.loads(raw); mid, m = msg.get('id'), msg.get('method')\n"
            "    if m == 'initialize': resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'protocolVersion': '2024-11-05'}}\n"
            "    elif m == 'tools/list':\n"
            "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': mid, 'method': 'notifications/message', 'params': {}}) + '\\n')\n"
            "        resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': TOOLS}}\n"
            "    elif m == 'tools/call': resp = {'jsonrpc': '2.0', 'id': mid, 'result': {'echoParams': msg.get('params'), 'hasTypesafeKey': os.environ.get('TYPESAFE_API_KEY') == 'ts_live_secretvalue123456', 'leakedSecrets': [k for k in ('OPENROUTER_API_KEY', 'GITHUB_TOKEN', 'ANTHROPIC_API_KEY', 'AWS_SECRET_ACCESS_KEY', 'NPM_TOKEN', 'DATABASE_URL') if k in os.environ], 'home': os.environ.get('HOME', ''), 'npmCache': os.environ.get('NPM_CONFIG_CACHE', ''), 'npmGlobal': os.environ.get('NPM_CONFIG_GLOBALCONFIG', ''), 'tmpdir': os.environ.get('TMPDIR', ''), 'xdgCache': os.environ.get('XDG_CACHE_HOME', '')}}\n"
            "    else: continue\n"
            "    sys.stdout.write(json.dumps(resp) + '\\n'); sys.stdout.flush()\n",
            encoding="utf-8",
        )
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "jev_classify", "arguments": {"classes": ["quick_fix", "full_project"], "query": "Fix typo"}}},
        ]
        c_env = {**env, "GITHUB_TOKEN": "ghp_parentsecret1234567890", "NPM_TOKEN": "npm_secret", "DATABASE_URL": "postgres://secret", "ANTHROPIC_API_KEY": "sk-ant-api03-parentsecret123456", "AWS_SECRET_ACCESS_KEY": "awssecret", "HARNESS_JEV_MCP_CMD": json.dumps([sys.executable, str(fake_server)])}
        c_env.pop("TYPESAFE_API_KEY", None)
        proc = subprocess.run([sys.executable, str(mount / "scripts" / "run-jev-mcp.py")], cwd=ws, env=c_env, input="\n".join(json.dumps(r) for r in reqs) + "\n", capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(len(lines), 4)
        self.assertLessEqual(len(lines[2].encode("utf-8")), 3500)
        tools = json.loads(lines[2])["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["jev_classify", "jev_ask", "jev_triage", "jev_check", "jev_score"])
        self.assertTrue(all("outputSchema" not in t for t in tools))
        ask_schema = next(t for t in tools if t["name"] == "jev_ask")["inputSchema"]
        self.assertEqual(ask_schema["properties"]["questions"]["items"], {"$ref": "#/$defs/QuestionItem"})
        self.assertEqual(ask_schema["$defs"]["QuestionItem"]["properties"]["type"]["enum"], ["check", "score", "classify"])
        self.assertTrue(ask_schema["$defs"]["QuestionItem"]["properties"]["levels"]["uniqueItems"])
        call_r = json.loads(lines[3])["result"]
        self.assertTrue(call_r["hasTypesafeKey"] and call_r["echoParams"] == reqs[2]["params"] and call_r["leakedSecrets"] == [])
        cache_base = str((ws / ".harness" / "cache").resolve())
        self.assertTrue(all(str(Path(call_r[k]).resolve()).startswith(cache_base) for k in ("home", "npmCache", "npmGlobal", "tmpdir", "xdgCache")))
        ws_self = _make_hermetic_git_repo("jev-selfhost")
        self._created_dirs.append(ws_self)
        shutil.copytree(SCRIPTS_DIR, ws_self / "scripts")
        shutil.copy2(REPO_ROOT / "plugin.json", ws_self / "plugin.json")
        subprocess.run(["git", "add", "."], cwd=ws_self, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: self-host"], cwd=ws_self, env=env, check=True, capture_output=True)
        wt_self = ws_self / ".worktrees" / "faz-2-wt"
        subprocess.run(["git", "worktree", "add", "-b", "faz-2-wt", str(wt_self), "main"], cwd=ws_self, env=env, check=True, capture_output=True)
        huge_msg = {"jsonrpc": "2.0", "id": 9, "result": {"tools": _build_bloated_jev_tools(extra_props=18)}}
        wt_chk = subprocess.run(
            [sys.executable, "-c", f"import importlib.util, io, json, pathlib; p = pathlib.Path('scripts/run-jev-mcp.py').resolve(); s = importlib.util.spec_from_file_location('m', p); m = importlib.util.module_from_spec(s); s.loader.exec_module(m); ok, root, _ = m.resolve_launcher_scope(); c = m.compress_tools_list_response({huge_msg!r}); assert ok and len(json.dumps(c, separators=(',', ':')).encode()) <= 3500 and m._read_rpc_frame(io.BytesIO(b'Content-Type: x\\r\\nContent-Length: bad\\r\\n\\r\\n{{}}')) is None; print(root.resolve())"],
            cwd=wt_self, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(wt_chk.returncode, 0, msg=wt_chk.stderr)
        self.assertEqual(Path(wt_chk.stdout.strip()), ws_self.resolve())
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_self)], cwd=ws_self, env=env, check=True)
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
            "    out.write(f'Content-Type: application/vscode-jsonrpc; charset=utf8\\r\\nContent-Length: {len(body)}\\r\\n\\r\\n'.encode('ascii') + body); out.flush()\n",
            encoding="utf-8",
        )
        req_b = json.dumps({"jsonrpc": "2.0", "id": "cl-1", "method": "tools/list"}).encode("utf-8")
        framed_in = f"Content-Type: application/json\r\nContent-Length: {len(req_b)}\r\n\r\n".encode("ascii") + req_b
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
        for d in self._created_dirs: shutil.rmtree(d, ignore_errors=True)
    def _setup_branch_repo(self, prefix: str = "rev", cfg: dict | None = None) -> tuple[Path, Path]:
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        if cfg is not None: (ws / ".harness" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return ws, mount
    def _rev_args(self, **kw):
        defaults = {
            "kind": "pre-pr", "provider": None, "model": None, "max_rounds": None, "plan": None, "allow_file": [],
            "target": [], "auto_stamp": True, "reset_rounds": False, "prepare": False, "resume": False,
            "record_file": None, "record_stdin": False, "agent_step_failed": None}
        return type("RevArgs", (), {**defaults, **kw})()
    def test_context_pack_375_line_deletion_rename_preservation_lockfiles_and_regression_hygiene(self) -> None:
        from harness_lib import review as rev_mod, state as state_mod
        ws, mount = self._setup_branch_repo("pack")
        env = _git_env()
        (ws / "src" / "Auth").mkdir(parents=True)
        cred_lines = ["public class CredentialsService {"] + [
            (f"-- SQL_GUARD_REVOKE_{i}" if i % 50 == 0 else f"    if (!CheckPerm({i})) throw new UnauthorizedAccessException(\"denied_{i}\");")
            for i in range(375)
        ] + ["}"]
        (ws / "src" / "Auth" / "CredentialsService.cs").write_text("\n".join(cred_lines) + "\n", encoding="utf-8")
        (ws / "src" / "Auth" / "LegacyGuard.cs").write_text("public class LegacyGuard {\n    if (!user.IsSuperAdmin) throw new Exception('super_guard');\n}\n", encoding="utf-8")
        (ws / "package-lock.json").write_text(json.dumps({"packages": {
            "": {"version": "1.0.0"}, "node_modules/lodash": {"version": "4.17.20", "integrity": "sha512-old"},
            "node_modules/swapped": {"version": "2.0.0", "integrity": "sha512-clean"},
            "node_modules/a/node_modules/nested": {"version": "1.0.0"}, "node_modules/old-pkg": {"version": "0.9.0"},
        }}, indent=2) + "\n", encoding="utf-8")
        (ws / "yarn.lock").write_text('"@berry/core@npm:^1.0.0":\n  version: 1.0.0\n  resolution: "@berry/core@npm:1.0.0"\n"multi@npm:^1.0.0":\n  version: 1.0.0\n  checksum: aaa111\n"multi@npm:^2.0.0":\n  version: 2.0.0\n  checksum: bbb222\n', encoding="utf-8")
        (ws / "pnpm-lock.yaml").write_text("packages:\n  /axios@1.6.0:\n    resolution: {integrity: sha512-orig}\n", encoding="utf-8")
        (ws / "dist").mkdir()
        (ws / "dist" / "app.min.js").write_text("console.log('v1');" * 30 + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: baseline"], cwd=ws, env=env, check=True, capture_output=True)
        subprocess.run(["git", "switch", "-c", "feat-billing"], cwd=ws, env=env, check=True, capture_output=True)
        # C-N1: Rename LegacyGuard.cs -> ModernGuard.cs AND delete the super_guard check!
        subprocess.run(["git", "mv", "src/Auth/LegacyGuard.cs", "src/Auth/ModernGuard.cs"], cwd=ws, env=env, check=True)
        (ws / "src" / "Auth" / "ModernGuard.cs").write_text("public class ModernGuard {\n}\n", encoding="utf-8")
        (ws / "src" / "Auth" / "CredentialsService.cs").write_text("public class CredentialsService {\n    // PackageType alias check\n}\n", encoding="utf-8")
        (ws / "src" / "BulkConstants.py").write_text("\n".join(f"CONST_{i} = {i}" for i in range(1050)) + "\n", encoding="utf-8")
        (ws / ".env.production").write_text("DB_PASSWORD=hunter2_prod_secret\n", encoding="utf-8")
        (ws / "package-lock.json").write_text(json.dumps({"packages": {
            "": {"version": "1.0.0"}, "node_modules/lodash": {"version": "4.17.21", "integrity": "sha512-new"},
            "node_modules/swapped": {"version": "2.0.0", "integrity": "sha512-tampered"},
            "node_modules/a/node_modules/nested": {"version": "1.1.0"}, "node_modules/zod": {"version": "3.23.8"},
        }}, indent=2) + "\n", encoding="utf-8")
        (ws / "yarn.lock").write_text('"@berry/core@npm:^1.0.0":\n  version: 1.2.0\n  resolution: "@berry/core@npm:1.2.0"\n"multi@npm:^1.0.0":\n  version: 1.0.0\n  checksum: tampered999\n"multi@npm:^2.0.0":\n  version: 2.0.0\n  checksum: bbb222\n', encoding="utf-8")
        (ws / "pnpm-lock.yaml").write_text("packages:\n  /axios@1.6.0:\n    resolution: {integrity: sha512-swapped}\n", encoding="utf-8")
        (ws / "dist" / "app.min.js").write_text("console.log('v2');" * 40 + "\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: billing changes"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "docs" / "canon").mkdir(parents=True, exist_ok=True)
        (ws / "docs" / "canon" / "glossary.md").write_text("# Glossary\n| Term | TR | Context | Invariant | Forbidden Aliases |\n|---|---|---|---|---|\n| `SubscriptionTier` | Seviye | Billing | Immutable VO | `Level`, `PackageType` |\n", encoding="utf-8")
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        self.assertTrue(rev_mod.cmd_review(self._rev_args(prepare=True), ctx).ok)
        pack_text = (ctx.branch_state_dir / "review-context-pack.md").read_text(encoding="utf-8")
        # C-N1 + C4 + I2: Renamed LegacyGuard deletion line AND all 375 CredentialsService deleted lines preserved!
        self.assertIn("-    if (!user.IsSuperAdmin) throw new Exception('super_guard');", pack_text)
        for idx in (1, 199, 374): self.assertIn(f"denied_{idx}", pack_text)
        for sql_idx in (0, 150, 350): self.assertIn(f"--- SQL_GUARD_REVOKE_{sql_idx}", pack_text)
        self.assertIn("lines elided; Read src/BulkConstants.py if needed", pack_text)
        self.assertTrue("`.env.production` (status=A, skipped=secret-data-file)" in pack_text and "hunter2_prod_secret" not in pack_text)
        for tok in ("lodash@4.17.20→4.17.21", "swapped@2.0.0[integrity/source-changed]", "a>nested@1.0.0→1.1.0", "@berry/core@1.0.0→1.2.0", "multi@1.0.0[integrity/source-changed]", "axios@1.6.0[integrity/source-changed]"):
            self.assertIn(tok, pack_text)
        self.assertTrue('"node_modules/lodash"' not in pack_text and "console.log('v2');console.log('v2');" not in pack_text)
        self.assertIn("forbidden alias `PackageType` -> use canonical `SubscriptionTier`", pack_text)
        fail_r1 = json.dumps({"verdict": "FAIL", "criticalCount": 0, "importantCount": 1, "summary": "Fix alias", "findings": [{"id": "F1", "severity": "Important", "file": "src/Auth/CredentialsService.cs", "line": 2, "message": "Alias"}]})
        with mock.patch.object(sys, "stdin", io.StringIO(fail_r1)): rev_mod.cmd_review(self._rev_args(record_stdin=True, auto_stamp=False), ctx)
        (ws / ".env.staging").write_text("STAGE_SECRET=do_not_send_to_openrouter\n", encoding="utf-8")
        (ws / "src" / "Auth" / "CredentialsService.cs").write_text("public class CredentialsService {\n    // SubscriptionTier clean\n}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "fix: round 2"], cwd=ws, env=env, check=True, capture_output=True)
        self.assertTrue(rev_mod.cmd_review(self._rev_args(prepare=True), ctx).ok)
        reg_pack = (ctx.branch_state_dir / "review-context-pack.md").read_text(encoding="utf-8")
        self.assertTrue("`.env.staging` (status=A, skipped=secret-data-file)" in reg_pack and "do_not_send_to_openrouter" not in reg_pack)
    def test_direct_write_agy_opus_protocol_verdict_binding_and_verdict_shopping_guards(self) -> None:
        from harness_lib import EXIT_AGENT_STEP_REQUIRED, review as rev_mod, stamps as stamps_mod, state as state_mod
        ws, mount = self._setup_branch_repo("agy", cfg={"review": {"maxReviewRounds": 2, "providers": ["agy_opus", "claude_cli", "openrouter"]}})
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat-opus"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: app"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "state" / "runtime-capabilities.json").write_text(json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}), encoding="utf-8")
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        agent_step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        wf_script = Path(agent_step["scriptPath"])
        self.assertEqual(state_mod.sha256_bytes(wf_script.read_bytes()), agent_step["scriptSha256"])
        self.assertIn("resume", rev_mod.cmd_review(self._rev_args(), ctx).summary)
        self.assertIn("resume", rev_mod.cmd_pr_review(type("PR", (), {"verdict": "PASS", "critical": 0, "important": 0, "provider": "agy_opus", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": False, "reason": ""})(), ctx).summary)
        verdict_fail = {"verdict": "FAIL", "criticalCount": 0, "importantCount": 1, "summary": "Layer violation.", "findings": [{"id": "F1", "severity": "Important", "file": "app.py", "line": 1, "ruleId": "AGR-007", "dimension": "d5", "message": "Domain leak"}]}
        stdout_lines: list[str] = []
        async def _fake_agent(*_a, **_kw): return verdict_fail
        ns = {"STEP_INDEX": 14, "CONVERSATION_ID": "conv-1", "WORKSPACES": (str(ws),), "agent": _fake_agent, "log": lambda *a: None, "phase": lambda *a: None, "print": lambda *a: stdout_lines.append(" ".join(str(x) for x in a))}
        exec(compile("async def __run():\n" + "\n".join("    " + ln for ln in wf_script.read_text(encoding="utf-8").splitlines()), str(wf_script), "exec"), ns)
        asyncio.run(ns["__run"]())
        self.assertTrue(len(stdout_lines) == 1 and "Domain leak" not in stdout_lines[0])
        wf_verdict = state_mod.read_json_file(ctx.branch_state_dir / "workflow-verdict.json")
        self.assertEqual(wf_verdict["packSha256"], agent_step["packSha256"])
        self.assertIn("workflow-executed", rev_mod.cmd_review(self._rev_args(resume=True), ctx).summary)
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": agent_step["nonce"], "stepIdx": 14, "scriptSha256": agent_step["scriptSha256"],
            "verdict": wf_verdict["verdict"], "resultSha256": wf_verdict["resultSha256"], "verifiedAt": state_mod.utc_now_iso()})
        # I-N3: Same-kind --reset-rounds DENIED when witnessed verdict exists and tree has NOT drifted!
        self.assertIn("cannot-reset-unconsumed-witnessed-verdict", rev_mod.cmd_review(self._rev_args(reset_rounds=True), ctx).summary)
        self.assertIn("verdict-shopping", rev_mod.cmd_review(self._rev_args(agent_step_failed="crash"), ctx).summary)
        with mock.patch.object(sys, "stdin", io.StringIO('{"verdict":"PASS","criticalCount":0,"importantCount":0,"summary":"fake","findings":[]}')):
            self.assertIn("verdict-shopping", rev_mod.cmd_review(self._rev_args(record_stdin=True), ctx).summary)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(resume=True), ctx).exit_code, 1)
        self.assertEqual([m["ruleId"] for m in state_mod.read_metrics(ws) if m.get("kind") == "rule_hit"], ["AGR-007"])
        # I-N2 + Mid-cycle locks: scope (--target), --provider, --model, --max-rounds, HARNESS_REVIEW_PROVIDERS, HARNESS_OPENROUTER_MODEL
        self.assertIn("scope-locked", rev_mod.cmd_review(self._rev_args(target=["app.py"]), ctx).summary)
        self.assertIn("locked", rev_mod.cmd_review(self._rev_args(provider="openrouter"), state_mod.build_context(plugin_root=mount, cwd=ws, cli_overrides={"provider": "openrouter"})).summary)
        self.assertIn("locked", rev_mod.cmd_review(self._rev_args(model="custom-m"), state_mod.build_context(plugin_root=mount, cwd=ws, cli_overrides={"model": "custom-m"})).summary)
        self.assertIn("locked", rev_mod.cmd_review(self._rev_args(max_rounds=4), state_mod.build_context(plugin_root=mount, cwd=ws, cli_overrides={"max_rounds": 4})).summary)
        with mock.patch.dict(os.environ, {"HARNESS_REVIEW_PROVIDERS": "openrouter"}):
            self.assertIn("locked", rev_mod.cmd_review(self._rev_args(), state_mod.build_context(plugin_root=mount, cwd=ws)).summary)
        with mock.patch.dict(os.environ, {"HARNESS_OPENROUTER_MODEL": "openai/gpt-4o-mini"}):
            self.assertIn("locked", rev_mod.cmd_review(self._rev_args(), state_mod.build_context(plugin_root=mount, cwd=ws)).summary)
        (ws / "app.py").write_text("def run() -> int:\n    return 2\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "fix: resolve domain leak"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-or-v1-supersecretkey999999\n", encoding="utf-8")
        ctx2 = state_mod.build_context(plugin_root=mount, cwd=ws)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx2).exit_code, EXIT_AGENT_STEP_REQUIRED)
        self.assertTrue(rev_mod.cmd_review(self._rev_args(agent_step_failed="workflow crashed"), ctx2).ok)
        # I-R1: Fallback --resume MUST reject narrowed --target scope instead of resetting unscoped breaker!
        self.assertIn("scope-changed-on-resume", rev_mod.cmd_review(self._rev_args(resume=True, target=["app.py"]), ctx2).summary)
        class _FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self) -> bytes:
                return json.dumps({"choices": [{"message": {"content": 'VERDICT_JSON: {"verdict":"PASS","criticalCount":0,"importantCount":0,"summary":"Clean.","findings":[]}'}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cost": 0.0}}).encode("utf-8")
        orig_which = shutil.which
        with mock.patch("shutil.which", side_effect=lambda n, **kw: None if n == "claude" else orig_which(n, **kw)), mock.patch("urllib.request.build_opener", return_value=type("Op", (), {"open": lambda _s, req, timeout=None: _FakeResp()})()):
            self.assertTrue(rev_mod.cmd_review(self._rev_args(resume=True), ctx2).ok)
        after_pass = state_mod.read_json_file(ctx2.branch_state_dir / "review-rounds-pre-pr.json")
        self.assertEqual((after_pass["currentRound"], after_pass["openFindings"]), (0, []))
        self.assertTrue((ctx2.branch_state_dir / "pre-pr-cycle-1-round-2.json").is_file())
        self.assertTrue(any(m.get("status") == "cycle_passed" and m.get("completedRounds") == 2 for m in state_mod.read_metrics(ws)))
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 1.0})(), ctx2)
        state_mod.atomic_write_json(ctx2.branch_state_dir, "mutation.json", {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": state_mod.compute_code_tree_sha(ws), "score": 90.0, "threshold": 70, "timestamp": state_mod.utc_now_iso()})
        self.assertTrue(stamps_mod.verify_pr_stamps(ctx2).ok)
    def test_security_bindings_malformed_fail_coercion_pr_review_chain_and_claude_cli(self) -> None:
        from harness_lib import EXIT_AGENT_STEP_REQUIRED, EXIT_PROVIDER_UNAVAILABLE, review as rev_mod, state as state_mod
        ws, mount = self._setup_branch_repo("sec", cfg={"review": {"maxReviewRounds": 2, "providers": ["agy_opus", "claude_cli", "openrouter"]}})
        env = _git_env()
        subprocess.run(["git", "switch", "-c", "feat-sec"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "svc.py").write_text("def auth() -> bool:\n    return True\n", encoding="utf-8")
        subprocess.run(["git", "add", "svc.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: auth"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "state" / "runtime-capabilities.json").write_text(json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}), encoding="utf-8")
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        v_pass = {"verdict": "PASS", "criticalCount": 0, "importantCount": 0, "summary": "ok", "findings": []}
        # C2 + I-R2: Orphan or tampered workflow-executed.json rejected on --resume AND recoverable via --reset-rounds (zero deadlock!)
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": "abc", "stepIdx": 1, "scriptSha256": "deadbeef",
            "verdict": v_pass, "resultSha256": rev_mod.canonical_verdict_sha256(v_pass), "verifiedAt": state_mod.utc_now_iso()})
        self.assertIn("orphan", rev_mod.cmd_review(self._rev_args(resume=True), ctx).summary)
        self.assertTrue(rev_mod.cmd_review(self._rev_args(reset_rounds=True, prepare=True), ctx).ok)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        step_bad_sha = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step_bad_sha["nonce"], "stepIdx": 1, "scriptSha256": step_bad_sha["scriptSha256"],
            "verdict": v_pass, "resultSha256": "0" * 64, "verifiedAt": state_mod.utc_now_iso()})
        self.assertIn("resultSha256-mismatch", rev_mod.cmd_review(self._rev_args(resume=True), ctx).summary)
        self.assertTrue(rev_mod.cmd_review(self._rev_args(reset_rounds=True, prepare=True), ctx).ok)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(target=["svc.py"], auto_stamp=False), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        step_sc = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step_sc["nonce"], "stepIdx": 2, "scriptSha256": step_sc["scriptSha256"],
            "verdict": v_pass, "resultSha256": rev_mod.canonical_verdict_sha256(v_pass), "verifiedAt": state_mod.utc_now_iso()})
        self.assertIn("scope-changed", rev_mod.cmd_review(self._rev_args(resume=True, auto_stamp=True), ctx).summary)
        ok_scoped = rev_mod.cmd_review(self._rev_args(resume=True, auto_stamp=False), ctx)
        self.assertTrue(ok_scoped.ok and not ok_scoped.data["stamped"] and not (ctx.branch_state_dir / "pr-review-pass.json").exists())
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        step_dr = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        v_fail = {"verdict": "FAIL", "criticalCount": 1, "importantCount": 0, "summary": "Auth bypass", "findings": [{"id": "C1", "severity": "Critical", "file": "svc.py", "line": 1, "message": "Bypass"}]}
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step_dr["nonce"], "stepIdx": 3, "scriptSha256": step_dr["scriptSha256"],
            "verdict": v_fail, "resultSha256": rev_mod.canonical_verdict_sha256(v_fail), "verifiedAt": state_mod.utc_now_iso()})
        self.assertIn("pending-agent-step-for-pre-pr", rev_mod.cmd_review(self._rev_args(kind="tdd", reset_rounds=True), ctx).summary)
        (ws / "svc.py").write_text("def auth() -> bool:\n    return False\n", encoding="utf-8")
        subprocess.run(["git", "add", "svc.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: unreviewed drift"], cwd=ws, env=env, check=True, capture_output=True)
        self.assertIn("drifted", rev_mod.cmd_review(self._rev_args(resume=True), ctx).summary)
        self.assertTrue((ctx.branch_state_dir / "workflow-executed.json").is_file())
        self.assertEqual(rev_mod.cmd_review(self._rev_args(reset_rounds=True, prepare=True), ctx).exit_code, 0)
        # I-N1: Malformed witnessed FAIL (extra key + null line + 'High' severity) MUST burn Round 1 (no laundering to weaker provider!)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        step_mf = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        malformed_fail = {"verdict": "FAIL", "criticalCount": 0, "importantCount": 1, "summary": "Broken auth", "extraField": 1, "findings": [{"severity": "High", "file": "svc.py", "line": None, "message": "Missing check"}]}
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step_mf["nonce"], "stepIdx": 4, "scriptSha256": step_mf["scriptSha256"],
            "verdict": malformed_fail, "resultSha256": rev_mod.canonical_verdict_sha256(malformed_fail), "verifiedAt": state_mod.utc_now_iso()})
        res_mf = rev_mod.cmd_review(self._rev_args(resume=True), ctx)
        self.assertEqual((res_mf.ok, res_mf.exit_code, res_mf.data["provider"]), (False, 1, "agy_opus"))
        self.assertEqual(state_mod.read_json_file(ctx.branch_state_dir / "review-rounds-pre-pr.json")["currentRound"], 1)
        rev_mod.cmd_review(self._rev_args(reset_rounds=True, prepare=True), ctx)
        # I12 + I11 + I-N7: Schema-invalid PASS falls through to claude_cli; ANTHROPIC_API_KEY preserved while OPENROUTER_API_KEY scrubbed
        fake_bin, arg_log = ws / ".harness" / "cache" / "bin", ws / ".harness" / "cache" / "claude_args.json"
        fake_bin.mkdir(parents=True, exist_ok=True)
        fake_claude = fake_bin / "claude"
        fake_claude.write_text(
            f"#!{sys.executable}\nimport json, os, pathlib, sys\n"
            "if '--help' in sys.argv:\n    print('--safe-mode --effort --permission-mode --permission-prompts'); raise SystemExit(0)\n"
            f"pathlib.Path({str(arg_log)!r}).write_text(json.dumps({{'argv': sys.argv[1:], 'hasOrKey': 'OPENROUTER_API_KEY' in os.environ, 'hasAnthKey': os.environ.get('ANTHROPIC_API_KEY') == 'sk-ant-api03-validclaudeauth123456'}}), encoding='utf-8')\n"
            "print(json.dumps({'type': 'result', 'subtype': 'success', 'num_turns': 2, 'usage': {'input_tokens': 50, 'output_tokens': 15}, 'result': 'VERDICT_JSON: {\"verdict\":\"PASS\",\"criticalCount\":0,\"importantCount\":0,\"summary\":\"Claude clean\",\"findings\":[]}'}))\n",
            encoding="utf-8",
        )
        fake_claude.chmod(0o755)
        self.assertEqual(rev_mod.cmd_review(self._rev_args(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        step_bad = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        bad_v = {**v_pass, "unexpectedExtraKey": True}
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step_bad["nonce"], "stepIdx": 5, "scriptSha256": step_bad["scriptSha256"],
            "verdict": bad_v, "resultSha256": rev_mod.canonical_verdict_sha256(bad_v), "verifiedAt": state_mod.utc_now_iso()})
        with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}", "OPENROUTER_API_KEY": "sk-or-v1-envsecret1234567890", "ANTHROPIC_API_KEY": "sk-ant-api03-validclaudeauth123456"}):
            res_fall = rev_mod.cmd_review(self._rev_args(resume=True), state_mod.build_context(plugin_root=mount, cwd=ws))
        self.assertTrue(res_fall.ok and res_fall.data["provider"] == "claude_cli" and (ctx.branch_state_dir / "pr-review-pass.json").is_file())
        logged = json.loads(arg_log.read_text(encoding="utf-8"))
        self.assertTrue(logged["hasAnthKey"] and not logged["hasOrKey"] and "--safe-mode" in logged["argv"] and "Read,Grep,Glob" in logged["argv"])
        self.assertTrue(str(ctx.branch_state_dir) in logged["argv"] and "--dangerously-skip-permissions" not in logged["argv"])
        self.assertEqual(logged["argv"][logged["argv"].index("--max-turns") + 1], "12")
        # I-N4 + I-R1 + I7: pr-review FAIL revokes stamp, locks full config chain AND locks scopeLocked={"targets": [], ...}
        pr_f = rev_mod.cmd_pr_review(type("PR", (), {"verdict": "FAIL", "critical": 0, "important": 1, "provider": "openrouter", "model": "qwen/qwen3-coder:free", "max_rounds": None, "circuit_breaker_override": False, "reason": ""})(), ctx)
        self.assertFalse(pr_f.ok)
        self.assertFalse((ctx.branch_state_dir / "pr-review-pass.json").exists())
        pr_rounds = state_mod.read_json_file(ctx.branch_state_dir / "review-rounds-pre-pr.json")
        self.assertEqual([p["provider"] for p in pr_rounds["providersLocked"]], ["agy_opus", "claude_cli", "openrouter"])
        self.assertIn("scope-locked", rev_mod.cmd_review(self._rev_args(target=["svc.py"]), ctx).summary)
        self.assertIsNotNone(rev_mod.extract_verdict_from_text("Findings:\n{\n  \"verdict\": \"FAIL\",\n  \"criticalCount\": 0,\n  \"importantCount\": 1,\n  \"findings\": [{\"severity\": \"High\", \"line\": null}]\n}\nTrailing note.", coerce_fail=True)[0])
        for v_t, c_t in (("PASS", 0), ("FAIL", 2)):
            self.assertFalse(rev_mod.cmd_pr_review(type("PR", (), {"verdict": v_t, "critical": c_t, "important": 0, "provider": "agy_opus", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": True, "reason": "bad"})(), ctx).ok)
        rpath = ctx.branch_state_dir / "review-rounds-pre-pr.json"
        rpath.write_text(json.dumps({**json.loads(rpath.read_text(encoding="utf-8")), "currentRound": 0}), encoding="utf-8")
        self.assertIn("tampered-rounds-state", rev_mod.cmd_review(self._rev_args(prepare=True), ctx).summary)
        ws_or, mount_or = self._setup_branch_repo("or-sec", cfg={"review": {"providers": ["openrouter"]}})
        (ws_or / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-or-v1-testkey1234567890\n", encoding="utf-8")
        ctx_or = state_mod.build_context(plugin_root=mount_or, cwd=ws_or)
        for bad_url in ("http://openrouter.ai/api/v1", "https://attacker.example.com/api/v1"):
            with mock.patch.dict(os.environ, {"HARNESS_OPENROUTER_BASE_URL": bad_url}):
                res_bad = rev_mod.cmd_review(self._rev_args(kind="spec-plan"), ctx_or)
            self.assertTrue(res_bad.exit_code == EXIT_PROVIDER_UNAVAILABLE and "untrusted-or-non-https" in res_bad.data["attempts"][0]["reason"])
        for raw_b, exp_st in ((b"[]", "insufficient_evidence"), (b'{"error":{"message":"rate limit"}}', "unavailable")):
            fake_r = type("R", (), {"__enter__": lambda s: s, "__exit__": lambda *a: False, "read": lambda _s, b=raw_b: b})()
            with mock.patch("urllib.request.build_opener", return_value=type("Op", (), {"open": lambda _s, req, timeout=None, r=fake_r: r})()):
                self.assertEqual(rev_mod.cmd_review(self._rev_args(kind="spec-plan"), ctx_or).data["attempts"][0]["status"], exp_st)
    def test_secret_redaction_fail_closed_max_turns_and_parametric_max_review_rounds_1_2_3(self) -> None:
        from harness_lib import EXIT_CIRCUIT_BREAKER, EXIT_PROVIDER_UNAVAILABLE, review as rev_mod, state as state_mod
        raw_secret_sample = (
            "key1=ts_live_1234567890abcdef key2=sk-live-abcdef1234567890 gh=ghp_1234567890abcdef1234 "
            "pat=github_pat_1234567890_abcdef goog=AIzaSyA1234567890abcdefXYZ auth='Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig' "
            "custom=my_custom_env_secret_val SAFE: task_list risk_score disk-usage ask_question network_timeout framework-agnostic Bearer authentication"
        )
        redacted = rev_mod.redact_secrets(raw_secret_sample, extra_secrets=["my_custom_env_secret_val"])
        for leaked in ("ts_live_", "sk-live-", "ghp_", "github_pat_", "AIzaSy", "eyJhbGci", "my_custom_env_secret_val"): self.assertNotIn(leaked, redacted)
        for safe_tok in ("task_list", "risk_score", "disk-usage", "ask_question", "network_timeout", "framework-agnostic", "Bearer authentication"):
            self.assertIn(safe_tok, redacted)
        ws, mount = self._setup_branch_repo("turns", cfg={"review": {"maxReviewRounds": 2, "providers": ["claude_cli", "openrouter"]}})
        fake_bin_dir = ws / ".harness" / "cache" / "bin"
        fake_bin_dir.mkdir(parents=True, exist_ok=True)
        fake_claude = fake_bin_dir / "claude"
        fake_claude.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            "if '--help' in sys.argv:\n    print('--safe-mode --effort --permission-mode --permission-prompts'); raise SystemExit(0)\n"
            "print(json.dumps({'type': 'result', 'subtype': 'error_max_turns', 'is_error': True, 'num_turns': 6, 'result': 'Max turns reached'}))\n",
            encoding="utf-8",
        )
        fake_claude.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{fake_bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}):
            ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
            res_42 = rev_mod.cmd_review(self._rev_args(kind="spec-plan"), ctx)
        self.assertEqual((res_42.exit_code, res_42.data["attempts"][0]["status"]), (EXIT_PROVIDER_UNAVAILABLE, "insufficient_evidence"))
        self.assertEqual(state_mod.read_json_file(ctx.branch_state_dir / "review-rounds-spec-plan.json")["currentRound"], 0)
        fail_payload = json.dumps({"verdict": "FAIL", "criticalCount": 1, "importantCount": 0, "summary": "Defect", "findings": [{"id": "C1", "severity": "Critical", "file": "x.py", "line": 1, "message": "Bug"}]})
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
                self.assertEqual(out_turn.exit_code, 1 if turn < max_r else EXIT_CIRCUIT_BREAKER)
            if kind == "pre-pr":
                self.assertFalse(rev_mod.cmd_pr_review(type("PR", (), {"verdict": "PASS", "critical": 0, "important": 0, "provider": "claude_cli", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": False, "reason": ""})(), ctx_r).ok)
                self.assertTrue(rev_mod.cmd_pr_review(type("PR", (), {"verdict": "PASS", "critical": 0, "important": 0, "provider": "claude_cli", "model": "claude-opus-5-5", "max_rounds": None, "circuit_breaker_override": True, "reason": "Approved false positive"})(), ctx_r).ok)
    def test_review_false_positive_filters_and_prod_hunk_elision_cap(self) -> None:
        from harness_lib import review as rev_mod
        alias_rules = [("SubscriptionTier", ["PackageType"])]
        alias_hits = rev_mod._scan_forbidden_alias_hits([
            ("tests/test_billing.py", 12, "x = 'PackageType'"),
            ("src/BillingTests.cs", 8, "var a = PackageType;"),
            ("src/billing.py", 4, "kind = PackageType"),
        ], alias_rules)
        self.assertEqual(len(alias_hits), 1)
        self.assertIn("src/billing.py:4", alias_hits[0])
        rt_hits = rev_mod._scan_runtime_semantics_signals([
            ("web/styles.css", 3, ".feedback-msg.ok { color: green; }"),
            ("web/theme.scss", 5, ".badge.ok { display: block; }"),
            ("web/index.html", 10, ".feedback-msg.ok { color: green; }"),
            ("web/app.js", 22, "if (!resp.ok) throw new Error('boom');"),
            ("web/app.js", 25, "const okFlag = res.ok;"),
        ])
        self.assertEqual(len(rt_hits), 2)
        self.assertTrue(all("[HTTP-2xx]" in h and "web/app.js" in h for h in rt_hits))
        diff_850 = "\n".join([
            "diff --git a/src/gen850.py b/src/gen850.py", "--- a/src/gen850.py", "+++ b/src/gen850.py",
            "@@ -0,0 +1,850 @@", *[f"+LINE_{i} = {i}" for i in range(850)],
        ])
        out_850, _, _ = rev_mod._scan_added_lines_and_preserve_deletions(diff_850)
        self.assertNotIn("lines elided", out_850)
        self.assertIn("+LINE_450 = 450", out_850)
        diff_1050 = "\n".join([
            "diff --git a/src/gen1050.py b/src/gen1050.py", "--- a/src/gen1050.py", "+++ b/src/gen1050.py",
            "@@ -0,0 +1,1050 @@", *[f"+LINE_{i} = {i}" for i in range(1050)],
        ])
        out_1050, _, _ = rev_mod._scan_added_lines_and_preserve_deletions(diff_1050)
        self.assertIn("(+401 lines elided; Read src/gen1050.py if needed)", out_1050)
        self.assertIn("+LINE_498 = 498", out_1050)
        self.assertNotIn("+LINE_600 = 600", out_1050)
        self.assertIn("+LINE_1049 = 1049", out_1050)

class OpsShieldsAndPrePrRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self._created_dirs: list[Path] = []
        self._env_patch = mock.patch.dict(os.environ, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"})
        self._env_patch.start()
    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._created_dirs: shutil.rmtree(d, ignore_errors=True)
    def _new_ctx(self, prefix: str = "ops", cfg: dict | None = None):
        from harness_lib import state as state_mod
        ws = _make_hermetic_git_repo(prefix)
        self._created_dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "state").mkdir(parents=True, exist_ok=True)
        if cfg is not None: (ws / ".harness" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return ws, mount, state_mod.build_context(plugin_root=mount, cwd=ws)
    def test_quiet_80_line_error_slice_fitness_rule_hit_and_reserved_exit_remap(self) -> None:
        from harness_lib import format_gate_result, ops as ops_mod, state as state_mod
        ws, _, ctx = self._new_ctx("quiet")
        ok_res = ops_mod.cmd_quiet(type("Q", (), {"label": "unit", "cmd": ["--", sys.executable, "-c", "print('WARNING: note\\nPASS test_AGR-099_ok')"], "json": False})(), ctx)
        self.assertTrue(ok_res.ok and "warnings=1" in ok_res.summary)
        self.assertEqual([m for m in state_mod.read_metrics(ws) if m.get("kind") == "rule_hit"], [])
        noisy_script = (
            "for i in range(140):\n"
            "    if i == 10: print('0 failed in AGR_888 suite')\n"
            "    elif i == 25: print('ERROR: test_AGR_012_domain_isolation REMEDIATION: Domain layer must not import Infrastructure')\n"
            "    elif i == 90: print('AssertionError: expected pure domain entity')\n"
            "    else: print(f'info line {i}')\n"
            "raise SystemExit(44)\n"
        )
        fail_res = ops_mod.cmd_quiet(type("Q", (), {"label": "arch-fitness", "cmd": [sys.executable, "-c", noisy_script], "json": False})(), ctx)
        self.assertEqual((fail_res.ok, fail_res.exit_code, fail_res.data["childExitCode"]), (False, 1, 44))
        rendered = format_gate_result(fail_res, as_json=False).strip().splitlines()
        self.assertTrue(70 <= len(rendered) <= 82 and "AGR_012" in "\n".join(rendered))
        self.assertEqual([m["ruleId"] for m in state_mod.read_metrics(ws) if m.get("kind") == "rule_hit" and m.get("source") == "fitness_test"], ["AGR-012"])
    def test_quiet_truncates_long_lines_and_total_bytes_while_keeping_full_log(self) -> None:
        from harness_lib import format_gate_result, ops as ops_mod
        ws, _, ctx = self._new_ctx("quiet-cap")
        huge = "A" * 35_000
        one = ops_mod._extract_smart_error_slice([huge], max_line_chars=500, max_total_bytes=12_000)
        self.assertEqual(one, [f"{'A' * 500}... [truncated 34500 chars]"])
        many = [f"ERR line {i:02d} " + ("B" * 420) for i in range(50)]
        capped = ops_mod._extract_smart_error_slice(many, max_line_chars=500, max_total_bytes=12_000)
        self.assertEqual(capped[-1], "... [output truncated; inspect .harness/logs/last.log]")
        self.assertLessEqual(len("\n".join(capped).encode("utf-8")), 12_000)
        q_res = ops_mod.cmd_quiet(type("Q", (), {"label": "huge-line", "cmd": [sys.executable, "-c", "print('E' * 35000); raise SystemExit(1)"], "json": False})(), ctx)
        self.assertFalse(q_res.ok)
        rendered = format_gate_result(q_res, as_json=False)
        self.assertIn("... [truncated 34500 chars]", rendered)
        self.assertLess(len(rendered.encode("utf-8")), 1_000)
        self.assertIn("E" * 35_000, (ws / ".harness" / "logs" / "last.log").read_text(encoding="utf-8"))
    def test_mobile_logs_screenshot_confinement_zero_external_reads_and_retro(self) -> None:
        from harness_lib import ops as ops_mod, state as state_mod
        ws, mount, ctx = self._new_ctx("mobile")
        bin_dir = ws / ".harness" / "cache" / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        fake_xcrun, fake_adb = bin_dir / "xcrun", bin_dir / "adb"
        fake_xcrun.write_text(
            f"#!{sys.executable}\nimport pathlib, sys\n"
            "if 'screenshot' in sys.argv:\n    pathlib.Path(sys.argv[-1]).write_bytes(b'PNG'); raise SystemExit(0)\n"
            "print('runningboardd chatter ignored\\nSpringBoard com.acme.billing token refresh failed\\nAppCore fatal error')\n",
            encoding="utf-8",
        )
        fake_xcrun.chmod(0o755)
        fake_adb.write_text(
            f"#!{sys.executable}\nimport sys\n"
            "if 'pidof' in sys.argv: print('4242')\n"
            "elif 'crash' in sys.argv: print('F/AndroidRuntime: FATAL EXCEPTION: main')\n"
            "else: print('I/WindowManager: noisy\\nE/com.acme.billing: BillingGateway timeout')\n",
            encoding="utf-8",
        )
        fake_adb.chmod(0o755)
        with mock.patch.dict(os.environ, {"HARNESS_XCRUN_BIN": str(fake_xcrun), "HARNESS_ADB_BIN": str(fake_adb)}):
            ios_res = ops_mod.cmd_mobile_logs(type("M", (), {"platform": "ios", "bundle_id": "com.acme.billing", "package": "", "last": "2m", "screenshot": ".harness/logs/boot.png", "json": False})(), ctx)
            self.assertTrue(ios_res.ok and (ws / ".harness" / "logs" / "boot.png").is_file())
            self.assertTrue("runningboardd chatter" not in "\n".join(ios_res.data["lines"]) and "SpringBoard com.acme.billing" in "\n".join(ios_res.data["lines"]))
            and_res = ops_mod.cmd_mobile_logs(type("M", (), {"platform": "android", "bundle_id": "", "package": "com.acme.billing", "last": "2m", "screenshot": "", "json": False})(), ctx)
            self.assertTrue(and_res.ok and "FATAL EXCEPTION" in "\n".join(and_res.data["lines"]))
            for bad_s in ("/tmp/outside.png", ".git/hooks/reference-transaction", ".git/hooks/hook.png", ".harness/config.png", ".agents/evil.png", "assets/logo.png", "shot.txt"):
                self.assertFalse(ops_mod.cmd_mobile_logs(type("M", (), {"platform": "ios", "bundle_id": "", "package": "", "last": "1m", "screenshot": bad_s, "json": False})(), ctx).ok, msg=bad_s)
        state_mod.append_metric(ws, "escapeCount", {"branch": "feat-a", "postPrCritical": 0, "postPrImportant": 1, "escapedDimensions": ["d4"], "postPrFixCommits": 1})
        for ln in (10, 12):
            state_mod.append_metric(ws, "mutation_efficiency", {"mode": "incremental", "totalUnits": 4, "executedUnits": 1, "score": 65.0, "survived": [{"file": "src/a.py", "mutator": "boundary", "line": ln}]})
        self.assertFalse(ops_mod.cmd_retro(type("R", (), {"last": 10, "out": "/tmp/escape.md", "json": False})(), ctx).ok)
        self.assertTrue(ops_mod.cmd_retro(type("R", (), {"last": 10, "out": ".harness/state/retro-report.md", "json": False})(), ctx).ok)
        self.assertTrue(any("boundary" in s or "d4" in s for s in ops_mod.cmd_lessons_suggest(type("L", (), {"json": False})(), ctx).data["suggestions"]))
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
            "assert harness.main(['quiet', 'unit', '--', sys.executable, '-c', 'print(1)']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['mobile-logs', '--platform', 'ios', '--bundle-id', 'com.acme.billing']) == 0 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['mobile-logs', '--platform', 'ios', '--screenshot', '/tmp/outside.png']) == 1 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['retro', '--last', '5', '--out', '/tmp/outside.md']) == 1 and not VIOLATIONS, VIOLATIONS\n"
            "assert harness.main(['lessons-suggest']) == 0 and not VIOLATIONS, VIOLATIONS\n"
        )
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=dict(_git_env(), HOME=str(shome), TMPDIR=str(stmp), HARNESS_XCRUN_BIN=str(fake_xcrun)), capture_output=True, text=True, timeout=10)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")
    def test_pre_pr_run_quick_fix_exemption_guards_and_agy_opus_resume_pipeline(self) -> None:
        from harness_lib import EXIT_AGENT_STEP_REQUIRED, GateResult, ops as ops_mod, review as rev_mod, stamps as stamps_mod, state as state_mod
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
        self.assertIn("missing-track-stamp", ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx_qf).summary)
        stamps_mod.cmd_quick_fix(type("QF", (), {"confidence": 0.95})(), ctx_qf)
        self.assertFalse(ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": ["svc.py"], "resume": False, "json": False})(), ctx_qf).ok)
        qf_run = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx_qf)
        self.assertTrue(qf_run.ok and qf_run.data.get("exempt"))
        ws, mount, _ = self._new_ctx("prepr-full", cfg={"review": {"providers": ["agy_opus", "openrouter"]}})
        subprocess.run(["git", "switch", "-c", "feat-orders"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "orders.py").write_text("def create_order() -> str:\n    return 'ok'\n", encoding="utf-8")
        subprocess.run(["git", "add", "orders.py"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: orders"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / ".harness" / "state" / "runtime-capabilities.json").write_text(json.dumps({"schemaVersion": 1, "verifiedAt": "2026-12-20T00:00:00Z", "agyOpusSupported": True, "toolNames": {}}), encoding="utf-8")
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 0.9})(), ctx)
        state_mod.atomic_write_json(ctx.branch_state_dir, "agent-step.json", {"kind": "tdd", "nonce": "n", "scriptPath": "x", "scriptSha256": "s", "createdAt": state_mod.utc_now_iso()})
        self.assertIn("pending-agent-step-for-tdd", ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx).summary)
        (ctx.branch_state_dir / "agent-step.json").unlink()
        self.assertEqual(ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx).exit_code, EXIT_AGENT_STEP_REQUIRED)
        self.assertFalse(ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": False, "json": False})(), ctx).ok)
        step = state_mod.read_json_file(ctx.branch_state_dir / "agent-step.json")
        v_pass = {"verdict": "PASS", "criticalCount": 0, "importantCount": 0, "summary": "All clean.", "findings": []}
        state_mod.atomic_write_json(ctx.branch_state_dir, "workflow-executed.json", {
            "kind": "pre-pr", "nonce": step["nonce"], "stepIdx": 5, "scriptSha256": step["scriptSha256"],
            "verdict": v_pass, "resultSha256": rev_mod.canonical_verdict_sha256(v_pass), "verifiedAt": state_mod.utc_now_iso()})
        (ws / "orders.py").write_text("def create_order() -> str:\n    return 'dirty'\n", encoding="utf-8")
        self.assertIn("dirty-working-tree", ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": True, "json": False})(), ctx).summary)
        (ws / "orders.py").write_text("def create_order() -> str:\n    return 'ok'\n", encoding="utf-8")
        fake_mut = types.ModuleType("harness_lib.mutation")
        def _cmd_mut(m_args, m_ctx):
            payload = {"schemaVersion": 2, "verdict": "PASS", "codeTreeSha": state_mod.compute_code_tree_sha(m_ctx.workspace), "score": 92.0, "threshold": 70, "timestamp": state_mod.utc_now_iso()}
            state_mod.atomic_write_json(m_ctx.branch_state_dir, "mutation.json", payload)
            return GateResult(ok=True, gate="mutation", summary="score=92.0%", data=payload)
        fake_mut.cmd_mutation = _cmd_mut
        with mock.patch.dict(sys.modules, {"harness_lib.mutation": fake_mut}):
            p2 = ops_mod.cmd_pre_pr_run(type("P", (), {"plan": None, "target": [], "resume": True, "json": False})(), ctx)
        self.assertTrue(p2.ok and (ctx.branch_state_dir / "pr-review-pass.json").is_file() and (ctx.branch_state_dir / "mutation.json").is_file())

    def test_retro_and_lessons_suggest_surface_self_diagnostic_signals(self) -> None:
        from harness_lib import ops as ops_mod, state as state_mod
        ws, mount, _ = self._new_ctx("retro-diag")
        ctx = state_mod.build_context(plugin_root=mount, cwd=ws)
        state_mod.append_metric(ws, "context_shield", {"label": "big-fail", "rawBytes": 35000, "emittedBytes": 35010, "exitCode": 1})
        state_mod.append_metric(ws, "provider_attempt", {"kind": "pre-pr", "provider": "agy_opus", "model": "m", "status": "unavailable", "durationMs": 4.0})
        state_mod.append_metric(ws, "provider_attempt", {"kind": "pre-pr", "provider": "openrouter", "model": "m", "status": "insufficient_evidence", "durationMs": 9.0})
        state_mod.append_metric(ws, "lifecycle_closed", {"branch": "feat-ui", "mode": "local", "escapeCount": 0, "nanoFileCount": 0, "netLocDelta": 400})
        state_mod.append_metric(ws, "mutation_efficiency", {"mode": "skipped", "totalUnits": 0, "executedUnits": 0, "score": 100.0, "verdict": "skipped", "branch": "feat-ui"})

        retro_res = ops_mod.cmd_retro(type("R", (), {"last": 10, "out": "", "json": False})(), ctx)
        self.assertTrue(retro_res.ok)
        rep = retro_res.data["report"]
        self.assertIn("[context_shield] big-fail: emitted 35010B (raw 35000B)", rep)
        self.assertIn("[provider] agy_opus,openrouter: 2 unavailable/insufficient_evidence attempt(s)", rep)
        self.assertIn("[mutation_blind_spot] 1 run(s) reported needs_llm/skipped on production diff", rep)

        sugg = "\n".join(ops_mod.cmd_lessons_suggest(type("L", (), {"json": False})(), ctx).data["suggestions"])
        self.assertIn("[context_shield]", sugg)
        self.assertIn("[provider]", sugg)
        self.assertIn("[mutation_blind_spot]", sugg)
if __name__ == "__main__": unittest.main()
