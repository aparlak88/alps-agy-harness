from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    base = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    if extra:
        base.update(extra)
    return base


def _init_repo(prefix: str = "f3") -> Path:
    root = REPO_ROOT / ".harness" / "cache" / "test-workspaces"
    root.mkdir(parents=True, exist_ok=True)
    ws = root / f"{prefix}-{uuid.uuid4().hex[:8]}"
    ws.mkdir(parents=True, exist_ok=True)
    env = _git_env()
    subprocess.run(["git", "init", "-b", "main"], cwd=ws, env=env, check=True, capture_output=True)
    (ws / ".gitignore").write_text(".harness/\n.agents/plugins/\n.worktrees/\n", encoding="utf-8")
    subprocess.run(["git", "add", ".gitignore"], cwd=ws, env=env, check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=ws, env=env, check=True, capture_output=True)
    return ws


class MutationEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dirs: list[Path] = []
        self._env_patch = mock.patch.dict(
            os.environ,
            {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _repo(self, prefix: str = "mut") -> Path:
        ws = _init_repo(prefix)
        self._dirs.append(ws)
        (ws / ".agents" / "plugins" / "alps-agy-harness").mkdir(parents=True, exist_ok=True)
        return ws

    def _ctx(self, ws: Path, overrides: dict | None = None):
        from harness_lib import state as state_mod

        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        return state_mod.build_context(plugin_root=mount, cwd=ws, cli_overrides=overrides)

    def test_consolidated_profiles_and_all_seven_language_detections_and_parsers(self) -> None:
        from harness_lib.mutation import discover, parsers

        profiles_map, order = discover.load_profiles()
        expected_ids = [
            "ts-stryker",
            "dotnet-stryker",
            "kotlin-pit",
            "swift-muter",
            "python-mutmut",
            "go-mutesting",
            "rust-cargo-mutants",
        ]
        self.assertEqual(order, expected_ids)
        self.assertEqual(set(profiles_map.keys()), set(expected_ids))
        self.assertEqual(profiles_map["dotnet-stryker"]["check"], "dotnet stryker --help")

        markers = [
            ("ts-stryker", "package.json", "{}\n"),
            ("dotnet-stryker", "App.slnx", "<Solution/>\n"),
            ("kotlin-pit", "build.gradle.kts", "plugins {}\n"),
            ("swift-muter", "Package.swift", "// swift-tools-version:5.9\n"),
            ("python-mutmut", "pyproject.toml", "[project]\nname='demo'\n"),
            ("go-mutesting", "go.mod", "module example.com/demo\n"),
            ("rust-cargo-mutants", "Cargo.toml", "[package]\nname='demo'\n"),
        ]
        for pid, marker_file, content in markers:
            ws = self._repo(f"det-{pid}")
            (ws / marker_file).write_text(content, encoding="utf-8")
            detected = discover.detect_profile(ws)
            self.assertIsNotNone(detected, msg=pid)
            self.assertEqual(detected["id"], pid)

        # Verify all 6 tool parsers + llm parser + survivor compact table
        stryker_res = parsers.parse_report(
            "stryker",
            json.dumps(
                {
                    "files": {
                        "src/calc.ts": {
                            "mutants": [
                                {"status": "Killed", "mutatorName": "Arithmetic", "location": {"start": {"line": 4}}},
                                {"status": "Timeout", "mutatorName": "Loop", "location": {"start": {"line": 8}}},
                                {"status": "Survived", "mutatorName": "Equality", "location": {"start": {"line": 12}}},
                            ]
                        }
                    }
                }
            ),
        )
        self.assertEqual((stryker_res["killed"], stryker_res["timeout"], len(stryker_res["survived"])), (1, 1, 1))
        self.assertAlmostEqual(stryker_res["score"], 66.67, places=2)
        self.assertIn("src/calc.ts", stryker_res["per_file"])

        pit_xml = (
            "<mutations>"
            "<mutation status='KILLED'><sourceFile>Order.kt</sourceFile><mutatedClass>com.app.Order</mutatedClass>"
            "<lineNumber>10</lineNumber><mutator>MathMutator</mutator></mutation>"
            "<mutation status='SURVIVED'><sourceFile>Order.kt</sourceFile><mutatedClass>com.app.Order</mutatedClass>"
            "<lineNumber>14</lineNumber><mutator>NegateConditionalsMutator</mutator></mutation>"
            "</mutations>"
        )
        pit_res = parsers.parse_report("pit", pit_xml, changed_files=["src/main/kotlin/com/app/Order.kt"])
        self.assertEqual((pit_res["score"], pit_res["killed"], len(pit_res["survived"])), (50, 1, 1))

        muter_res = parsers.parse_report(
            "muter",
            json.dumps(
                {
                    "fileReports": [
                        {
                            "fileName": "Auth.swift",
                            "appliedMutationOperators": [
                                {
                                    "testSuiteOutcome": "failed",
                                    "mutationPoint": {"filePath": "Sources/Auth.swift", "position": {"line": 7}, "mutationOperatorId": "ROR"},
                                },
                                {
                                    "testSuiteOutcome": "passed",
                                    "mutationPoint": {"filePath": "Sources/Auth.swift", "position": {"line": 9}, "mutationOperatorId": "AOR"},
                                },
                            ],
                        }
                    ]
                }
            ),
        )
        self.assertEqual((muter_res["score"], muter_res["killed"], len(muter_res["survived"])), (50, 1, 1))

        mutmut_res = parsers.parse_report(
            "mutmut",
            "src.billing.x_calc__mutmut_1: killed\nsrc.billing.x_calc__mutmut_2: survived\n",
            changed_files=["src/billing.py"],
        )
        self.assertEqual((mutmut_res["score"], mutmut_res["killed"], len(mutmut_res["survived"])), (50, 1, 1))

        go_res = parsers.parse_report(
            "go-mutesting",
            'PASS "/tmp/go-mutesting-123/pkg/math.go.0" (branch/if)\n'
            'FAIL "/tmp/go-mutesting-123/pkg/math.go.1" (arithmetic/add)\n'
            "@@ -27,3 +27,3 @@\n",
        )
        self.assertEqual((go_res["score"], go_res["killed"], go_res["survived"][0]["line"]), (50, 1, 27))

        rust_res = parsers.parse_report(
            "cargo-mutants",
            json.dumps(
                {
                    "outcomes": [
                        {"scenario": "Baseline", "summary": "CaughtMutant"},
                        {
                            "scenario": {"Mutant": {"file": "src/lib.rs", "genre": "FnValue", "span": {"start": {"line": 19}}}},
                            "summary": "CaughtMutant",
                        },
                        {
                            "scenario": {"Mutant": {"file": "src/lib.rs", "genre": "BinaryOp", "span": {"start": {"line": 23}}}},
                            "summary": "MissedMutant",
                        },
                    ]
                }
            ),
        )
        self.assertEqual((rust_res["score"], rust_res["killed"], rust_res["survived"][0]["line"]), (50, 1, 23))

        llm_bad = parsers.parse_llm({"killed": 2, "survived": [{"file": "a.py", "line": 1, "mutator": "flip"}]})
        self.assertIn("error", llm_bad)
        llm_ok = parsers.parse_llm({"killed": 4, "survived": [{"file": "a.py", "line": 3, "mutator": "boundary"}]})
        self.assertEqual((llm_ok["score"], llm_ok["mode"]), (80, "llm"))

        table = parsers.format_survivor_table(stryker_res["survived"], limit=5)
        self.assertTrue(any("src/calc.ts:12" in ln and "Equality" in ln for ln in table))

    def test_dotnet_groups_unit_cwd_project_full_incremental_and_carried_reapproval(self) -> None:
        from harness_lib import stamps as stamps_mod, state as state_mod
        from harness_lib.mutation import cmd_mutation

        ws = self._repo("inc")
        env = _git_env()
        stub_dir = ws / ".harness" / "cache" / "stub"
        (stub_dir / "bin").mkdir(parents=True, exist_ok=True)
        (stub_dir / "results").mkdir(parents=True, exist_ok=True)
        calls_log = stub_dir / "calls.log"
        dotnet_stub = stub_dir / "bin" / "dotnet"
        dotnet_stub.write_text(
            "#!/bin/sh\n"
            '[ "$1" = "stryker" ] || exit 9\n'
            "shift\n"
            '[ "${1:-}" = "--help" ] && exit 0\n'
            f'exec "{sys.executable}" "{stub_dir / "driver.py"}" "$@"\n',
            encoding="utf-8",
        )
        dotnet_stub.chmod(0o755)
        (stub_dir / "driver.py").write_text(
            "import json, os, pathlib, sys\n"
            "args = sys.argv[1:]\n"
            "proj = out = ''\n"
            "muts = []\n"
            "i = 0\n"
            "while i < len(args):\n"
            "    if args[i] == '--project': proj = args[i+1]; i += 2\n"
            "    elif args[i] == '--output': out = args[i+1]; i += 2\n"
            "    elif args[i] == '--mutate':\n"
            "        if not args[i+1].startswith('!'): muts.append(args[i+1])\n"
            "        i += 2\n"
            "    else: i += 1\n"
            "base = pathlib.Path(os.environ['STUB_DIR'])\n"
            "stem = pathlib.Path(proj).stem\n"
            "cwd_name = pathlib.Path.cwd().name\n"
            "with open(base / 'calls.log', 'a', encoding='utf-8') as fh:\n"
            "    fh.write(f'cwd={cwd_name} proj={stem} mutate={\" \".join(muts)}\\n')\n"
            "files = {}\n"
            "for g in muts:\n"
            "    name = g.replace('**/', '')\n"
            "    rf = base / 'results' / pathlib.Path(name).name\n"
            "    k, s = ([int(x) for x in rf.read_text().split()] if rf.is_file() else [4, 0])\n"
            "    arr = [{'status': 'Killed', 'mutatorName': 'Arith', 'location': {'start': {'line': j+1}}} for j in range(k)]\n"
            "    arr += [{'status': 'Survived', 'mutatorName': 'Cond', 'location': {'start': {'line': 50+j}}} for j in range(s)]\n"
            "    files[name] = {'mutants': arr}\n"
            "out_dir = pathlib.Path(out) / 'reports'\n"
            "out_dir.mkdir(parents=True, exist_ok=True)\n"
            "(out_dir / 'mutation-report.json').write_text(json.dumps({'files': files}), encoding='utf-8')\n",
            encoding="utf-8",
        )
        for fname, counts in (("A.cs", "8 2\n"), ("B.cs", "10 0\n"), ("P.cs", "18 2\n")):
            (stub_dir / "results" / fname).write_text(counts, encoding="utf-8")

        backend = ws / "backend"
        for rel_d in ("src/Core", "src/Trivial", "src/Pers", "tests/Unit", "tests/Integ"):
            (backend / rel_d).mkdir(parents=True, exist_ok=True)
        (backend / "App.slnx").write_text("<Solution/>\n", encoding="utf-8")
        for p in ("src/Core/Core.csproj", "src/Trivial/Trivial.csproj", "src/Pers/Pers.csproj", "tests/Unit/Unit.csproj", "tests/Integ/Integ.csproj"):
            (backend / p).write_text("<Project/>\n", encoding="utf-8")
        (backend / "src/Core/A.cs").write_text("public class A { public int Add(int x) { return x + 1; } }\n", encoding="utf-8")
        (backend / "src/Core/B.cs").write_text("public class B { public int Sub(int x) { return x - 1; } }\n", encoding="utf-8")
        (backend / "src/Trivial/Dto.cs").write_text("public record OrderDto(string Id) { public int Version { get; init; } = 1; }\n", encoding="utf-8")
        (backend / "src/Pers/P.cs").write_text("public class P { public int Save(int x) { return x * 2; } }\n", encoding="utf-8")
        (backend / "tests/Unit/ATests.cs").write_text("public class ATests {}\n", encoding="utf-8")
        (backend / "tests/Integ/PTests.cs").write_text("public class PTests {}\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: seed backend"], cwd=ws, env=env, check=True, capture_output=True)

        subprocess.run(["git", "switch", "-c", "feat-orders"], cwd=ws, env=env, check=True, capture_output=True)
        for f in ("src/Core/A.cs", "src/Core/B.cs", "src/Trivial/Dto.cs", "src/Pers/P.cs"):
            with open(backend / f, "a", encoding="utf-8") as fh:
                fh.write("// v1\n")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: touch all modules"], cwd=ws, env=env, check=True, capture_output=True)

        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "mutation.json").write_text(
            json.dumps(
                {
                    "profile": "dotnet-stryker",
                    "root": "backend",
                    "skipTrivialProjects": True,
                    "groups": [
                        {"name": "core", "projects": ["src/Core/*.csproj", "src/Trivial/*.csproj"], "testProjects": ["tests/Unit/Unit.csproj"]},
                        {"name": "pers", "projects": ["src/Pers/*.csproj"], "testProjects": ["tests/Integ/Integ.csproj"]},
                    ],
                }
            ),
            encoding="utf-8",
        )

        run_env = {"PATH": f"{stub_dir / 'bin'}:{os.environ.get('PATH', '')}", "STUB_DIR": str(stub_dir)}
        with mock.patch.dict(os.environ, run_env):
            ctx = self._ctx(ws)
            stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 1.0})(), ctx)

            # 1. Solution file placed inside unitCwd ("project") MUST fail with config error before running tool
            rogue_sln = backend / "src" / "Core" / "Rogue.sln"
            rogue_sln.write_text("\n", encoding="utf-8")
            subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "chore: rogue sln"], cwd=ws, env=env, check=True, capture_output=True)
            bad_sln_res = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertFalse(bad_sln_res.ok)
            self.assertIn("solution", bad_sln_res.summary.lower() + " " + " ".join(bad_sln_res.details).lower())
            self.assertFalse(calls_log.exists())
            rogue_sln.unlink()
            subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "chore: remove rogue sln"], cwd=ws, env=env, check=True, capture_output=True)

            # 2. Initial full run: Trivial.csproj skipped, unitCwd=="project" (cwd=Core and cwd=Pers), score=(8+10+18)/40=90
            full_res = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertTrue(full_res.ok, msg=f"{full_res.summary} {full_res.details}")
            calls = calls_log.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(calls), 2)
            self.assertIn("cwd=Core proj=Core", calls[0])
            self.assertIn("cwd=Pers proj=Pers", calls[1])

            stamp_path = self._ctx(ws).branch_state_dir / "mutation.json"
            stamp1 = state_mod.read_json_file(stamp_path)
            self.assertIsNotNone(stamp1)
            self.assertEqual((stamp1["schemaVersion"], stamp1["verdict"], stamp1["runKind"], stamp1["score"]), (2, "PASS", "full", 90))

            # 3. Test-only commit -> carried (0 tool calls)
            calls_log.write_text("", encoding="utf-8")
            with open(backend / "tests/Unit/ATests.cs", "a", encoding="utf-8") as fh:
                fh.write("// extra assertion\n")
            subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "test: strengthen ATests"], cwd=ws, env=env, check=True, capture_output=True)

            carried_test = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertTrue(carried_test.ok, msg=carried_test.summary)
            self.assertEqual(calls_log.read_text(encoding="utf-8"), "")
            stamp2 = state_mod.read_json_file(stamp_path)
            self.assertEqual((stamp2["runKind"], stamp2["score"]), ("carried", 90))

            # 4. Root /AGENTS.md change -> carried (0 tool calls)
            (ws / "AGENTS.md").write_text("# Root AGENTS\n\n## Proje Temel Kuralları\n- Pure domain.\n", encoding="utf-8")
            subprocess.run(["git", "add", "AGENTS.md"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "docs: update root AGENTS.md"], cwd=ws, env=env, check=True, capture_output=True)

            carried_agents = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertTrue(carried_agents.ok, msg=carried_agents.summary)
            self.assertEqual(calls_log.read_text(encoding="utf-8"), "")
            stamp3 = state_mod.read_json_file(stamp_path)
            self.assertEqual((stamp3["runKind"], stamp3["score"]), ("carried", 90))

            # 5. Production change in A.cs ONLY -> incremental (only Core/A.cs runs; B.cs & Pers/P.cs carried)
            with open(backend / "src/Core/A.cs", "a", encoding="utf-8") as fh:
                fh.write("// prod change\n")
            subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "feat: update A.cs"], cwd=ws, env=env, check=True, capture_output=True)
            (stub_dir / "results" / "A.cs").write_text("4 6\n", encoding="utf-8")  # total=(4+10+18)/40 = 32/40 = 80

            inc_res = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertTrue(inc_res.ok, msg=inc_res.summary)
            inc_calls = calls_log.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(inc_calls, ["cwd=Core proj=Core mutate=**/A.cs"])
            stamp4 = state_mod.read_json_file(stamp_path)
            self.assertEqual((stamp4["runKind"], stamp4["score"]), ("incremental", 80))

            # Verify stamp satisfies Faz 0 stamps.verify_pr_stamps
            ctx_now = self._ctx(ws)
            sha_now, head_now = state_mod.compute_code_tree_sha(ws), state_mod.get_head_oid(ws)
            state_mod.atomic_write_json(
                ctx_now.branch_state_dir,
                "pr-review-pass.json",
                {"verdict": "PASS", "codeTreeSha": sha_now, "headOid": head_now, "provider": "claude_cli", "model": "claude-opus-5-5", "criticalCount": 0, "importantCount": 0, "timestamp": state_mod.utc_now_iso()},
            )
            # Adjust track budget to cover the multi-file fixture
            state_mod.atomic_write_json(
                ctx_now.branch_state_dir,
                "track.json",
                {"class": "full_project", "confidence": 1.0, "maxNewFiles": 15, "maxNetLoc": 500, "timestamp": state_mod.utc_now_iso()},
            )
            v_res = stamps_mod.verify_pr_stamps(ctx_now)
            self.assertTrue(v_res.ok, msg=v_res.summary)

            # 6. Deleting a test file in Integ.csproj re-runs ONLY group 'pers' (carries 'core')
            calls_log.write_text("", encoding="utf-8")
            subprocess.run(["git", "rm", "-q", "backend/tests/Integ/PTests.cs"], cwd=ws, env=env, check=True)
            subprocess.run(["git", "commit", "-m", "test: remove PTests"], cwd=ws, env=env, check=True, capture_output=True)
            del_test_res = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(),
                self._ctx(ws),
            )
            self.assertTrue(del_test_res.ok, msg=del_test_res.summary)
            self.assertEqual(calls_log.read_text(encoding="utf-8").strip().splitlines(), ["cwd=Pers proj=Pers mutate=**/P.cs"])

            # 7. --incremental refuses silent fallback to full when baseline is missing (no error round burned)
            stamp_path.unlink()
            strict_inc = cmd_mutation(
                type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": True})(),
                self._ctx(ws),
            )
            self.assertFalse(strict_inc.ok)
            self.assertIn("full run would be needed", " ".join(strict_inc.details))
            rounds_after = state_mod.read_json_file(self._ctx(ws).branch_state_dir / "mutation-rounds.json")
            self.assertEqual(rounds_after["consecutiveErrors"], 0)

    def test_circuit_breaker_diagnostic_logs_quick_fix_and_llm_fallback(self) -> None:
        from harness_lib import EXIT_CIRCUIT_BREAKER, stamps as stamps_mod
        from harness_lib.mutation import cmd_mutation

        ws = self._repo("cb")
        env = _git_env()
        (ws / "package.json").write_text('{"name":"demo"}\n', encoding="utf-8")
        (ws / "src").mkdir()
        (ws / "src" / "index.ts").write_text("export const calc = (x: number) => x + 1;\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "chore: seed ts"], cwd=ws, env=env, check=True, capture_output=True)

        subprocess.run(["git", "switch", "-c", "feat-calc"], cwd=ws, env=env, check=True, capture_output=True)
        (ws / "src" / "index.ts").write_text("export const calc = (x: number) => x + 2;\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=ws, env=env, check=True)
        subprocess.run(["git", "commit", "-m", "feat: update calc"], cwd=ws, env=env, check=True, capture_output=True)

        # quick_fix exemption
        ctx = self._ctx(ws)
        stamps_mod.cmd_quick_fix(type("Q", (), {"confidence": 1.0})(), ctx)
        qf = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(), ctx)
        self.assertTrue(qf.ok)
        self.assertFalse((ctx.branch_state_dir / "mutation.json").exists())

        # Switch to small_change; without tool installed, returns needs_llm (never stamps) then accepts --llm-report
        stamps_mod.cmd_track(type("T", (), {"track_class": "small_change", "confidence": 1.0})(), ctx)
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            nl = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(), self._ctx(ws))
            self.assertTrue(nl.ok)
            self.assertEqual(nl.data["status"], "needs_llm")
            self.assertFalse((ctx.branch_state_dir / "mutation.json").exists())

            llm_file = ws / ".harness" / "llm-rep.json"
            llm_file.write_text(json.dumps({"killed": 4, "survived": [{"file": "src/index.ts", "line": 1, "mutator": "Arith"}]}), encoding="utf-8")
            lr = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": 70, "llm_report": str(llm_file), "dry_run": False, "reset_rounds": False, "full": False, "incremental": False})(), self._ctx(ws))
            self.assertTrue(lr.ok, msg=lr.summary)
            self.assertTrue((ctx.branch_state_dir / "mutation.json").is_file())

        # Failing score x2 trips circuit breaker (exit 43) and emits survivor details; crashing tool saves .harness/mutation-logs/
        bad_rep = ws / ".harness" / "weak-stryker.json"
        bad_rep.write_text(
            json.dumps(
                {
                    "files": {
                        "src/index.ts": {
                            "mutants": [
                                {"status": "Killed", "mutatorName": "Arith", "location": {"start": {"line": 1}}},
                                {"status": "Survived", "mutatorName": "Cond", "location": {"start": {"line": 2}}},
                            ]
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        (ws / ".harness" / "mutation.json").write_text(
            json.dumps({"profile": "ts-stryker", "check": "true", "run": f"mkdir -p reports/mutation && cp '{bad_rep}' reports/mutation/mutation.json"}),
            encoding="utf-8",
        )
        r1 = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": 70, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": True, "incremental": False})(), self._ctx(ws))
        self.assertFalse(r1.ok)
        self.assertEqual(r1.exit_code, 1)
        self.assertTrue(any("src/index.ts:2" in ln for ln in r1.details))

        r2 = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": 70, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": True, "incremental": False})(), self._ctx(ws))
        self.assertFalse(r2.ok)
        self.assertEqual(r2.exit_code, EXIT_CIRCUIT_BREAKER)

        rst = cmd_mutation(type("M", (), {"auto_stamp": False, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": True, "full": False, "incremental": False})(), self._ctx(ws))
        self.assertTrue(rst.ok)

        # Crashing tool preserves log in .harness/mutation-logs/
        (ws / ".harness" / "mutation.json").write_text(
            json.dumps({"profile": "ts-stryker", "check": "true", "run": "echo 'boom crash detail' && exit 9"}),
            encoding="utf-8",
        )
        crash = cmd_mutation(type("M", (), {"auto_stamp": False, "threshold": 70, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": True, "incremental": False})(), self._ctx(ws))
        self.assertFalse(crash.ok)
        logs = list((ws / ".harness" / "mutation-logs").rglob("*.log"))
        self.assertTrue(logs)
        self.assertIn("boom crash detail", logs[0].read_text(encoding="utf-8"))

        # Corrupt mutation-rounds.json fails closed with exit 43; dirty working tree fails closed
        (ctx.branch_state_dir / "mutation-rounds.json").write_text("{corrupt", encoding="utf-8")
        corrupt_res = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": 70, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": True, "incremental": False})(), self._ctx(ws))
        self.assertFalse(corrupt_res.ok)
        self.assertEqual(corrupt_res.exit_code, EXIT_CIRCUIT_BREAKER)

        cmd_mutation(type("M", (), {"auto_stamp": False, "threshold": None, "llm_report": None, "dry_run": False, "reset_rounds": True, "full": False, "incremental": False})(), self._ctx(ws))
        (ws / "src" / "index.ts").write_text("export const dirty = true;\n", encoding="utf-8")
        dirty_res = cmd_mutation(type("M", (), {"auto_stamp": True, "threshold": 70, "llm_report": None, "dry_run": False, "reset_rounds": False, "full": True, "incremental": False})(), self._ctx(ws))
        self.assertFalse(dirty_res.ok)
        self.assertIn("dirty-working-tree", dirty_res.summary)


class DoctorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dirs: list[Path] = []
        self._env_patch = mock.patch.dict(
            os.environ,
            {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        )
        self._env_patch.start()

    def tearDown(self) -> None:
        self._env_patch.stop()
        for d in self._dirs:
            shutil.rmtree(d, ignore_errors=True)

    def _repo(self, prefix: str = "doc") -> Path:
        ws = _init_repo(prefix)
        self._dirs.append(ws)
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        mount.mkdir(parents=True, exist_ok=True)
        return ws

    def _doc_args(self, fix: bool = False, dry_run: bool = False, yes: bool = False, only: str | None = None):
        return type("D", (), {"fix": fix, "dry_run": dry_run, "yes": yes, "only": only, "json": False})()

    def test_scope_leak_reftx_providers_and_four_component_budget_gates(self) -> None:
        from harness_lib import state as state_mod
        from harness_lib.doctor import cmd_doctor

        ws = self._repo("gates")
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"

        # 1. Global / external plugin root MUST return FAIL on project_scope and refuse --fix
        fake_global = REPO_ROOT / ".harness" / "cache" / f"global-doc-{uuid.uuid4().hex[:6]}"
        fake_global.mkdir(parents=True, exist_ok=True)
        self._dirs.append(fake_global)
        bad_ctx = state_mod.build_context(plugin_root=fake_global, cwd=ws)
        g_res = cmd_doctor(self._doc_args(), bad_ctx)
        self.assertFalse(g_res.ok)
        checks_by_name = {c["name"]: c for c in g_res.data["checks"]}
        self.assertEqual(checks_by_name["project_scope"]["status"], "FAIL")
        g_fix = cmd_doctor(self._doc_args(fix=True, only="agents-md"), bad_ctx)
        self.assertFalse(g_fix.ok)
        self.assertFalse((ws / "AGENTS.md").exists())

        # 2. Missing reference-transaction and 0 providers -> FAIL
        git_only_path = "/usr/bin:/bin"
        with mock.patch.dict(os.environ, {"PATH": git_only_path, "OPENROUTER_API_KEY": ""}):
            ctx0 = state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path, "OPENROUTER_API_KEY": ""})
            r0 = cmd_doctor(self._doc_args(), ctx0)
            self.assertFalse(r0.ok)
            cmap0 = {c["name"]: c for c in r0.data["checks"]}
            self.assertEqual(cmap0["reference_transaction_hook"]["status"], "FAIL")
            self.assertEqual(cmap0["review_providers"]["status"], "FAIL")

            # Install reference-transaction + provide 1 ready provider (OpenRouter in secrets.env) -> OK, zero secret leak
            state_mod.install_reference_transaction(ws, strict=True)
            (ws / ".harness").mkdir(parents=True, exist_ok=True)
            (ws / ".harness" / "secrets.env").write_text('OPENROUTER_API_KEY="sk-or-top-secret"\n', encoding="utf-8")
            ctx1 = state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path})
            r1 = cmd_doctor(self._doc_args(), ctx1)
            self.assertTrue(r1.ok, msg=f"{r1.summary} {r1.details}")
            self.assertNotIn("sk-or-top-secret", json.dumps(r1.data))
            cmap1 = {c["name"]: c for c in r1.data["checks"]}
            self.assertEqual(cmap1["review_providers"]["status"], "OK")
            self.assertEqual(cmap1["fixed_context_budget"]["status"], "OK")

            # 3. Leaked .agents/plugins/alps-agy-harness/AGENTS.md MUST FAIL
            leaked = mount / "AGENTS.md"
            leaked.write_text("# Leaked self-host root AGENTS.md\n", encoding="utf-8")
            r_leak = cmd_doctor(self._doc_args(), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertFalse(r_leak.ok)
            cmap_leak = {c["name"]: c for c in r_leak.data["checks"]}
            self.assertEqual(cmap_leak["leaked_plugin_agents_md"]["status"], "FAIL")
            leaked.unlink()

            # 4. Four-component fixed_context_budget: >8k tokens -> WARN, >20k tokens -> FAIL
            (mount / "rules").mkdir(parents=True, exist_ok=True)
            (mount / "rules" / "AGENTS.md").write_text("# Constitution\n" + ("rule " * 400), encoding="utf-8")
            (mount / "mcp_config.json").write_text(json.dumps({"mcpServers": {"alps-jev": {"command": "python3"}}}), encoding="utf-8")
            (mount / "skills" / "demo-skill").mkdir(parents=True, exist_ok=True)
            (mount / "skills" / "demo-skill" / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Concise engineering skill description.\n---\nBody\n", encoding="utf-8")

            # ~9,000 tokens via GEMINI.md (~36,000 bytes) -> WARN (still ok=True)
            (ws / "GEMINI.md").write_text("G" * 36000, encoding="utf-8")
            r_warn = cmd_doctor(self._doc_args(), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(r_warn.ok)
            cmap_warn = {c["name"]: c for c in r_warn.data["checks"]}
            self.assertEqual(cmap_warn["fixed_context_budget"]["status"], "WARN")
            self.assertGreater(r_warn.data["fixedContextBudget"]["components"]["rulesAgentsBytes"], 0)
            self.assertGreater(r_warn.data["fixedContextBudget"]["components"]["skillDescriptionsBytes"], 0)
            self.assertGreater(r_warn.data["fixedContextBudget"]["components"]["mcpSchemaBytes"], 0)

            # >20,000 tokens (~85,000 bytes) -> FAIL (ok=False)
            (ws / "GEMINI.md").write_text("G" * 85000, encoding="utf-8")
            r_fail = cmd_doctor(self._doc_args(), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertFalse(r_fail.ok)
            cmap_fail = {c["name"]: c for c in r_fail.data["checks"]}
            self.assertEqual(cmap_fail["fixed_context_budget"]["status"], "FAIL")

    def test_agents_md_bootstrap_preserve_large_user_section_tamper_warns_and_audithook(self) -> None:
        from harness_lib import state as state_mod
        from harness_lib.doctor import cmd_doctor

        ws = self._repo("bootstrap")
        mount = ws / ".agents" / "plugins" / "alps-agy-harness"
        state_mod.install_reference_transaction(ws, strict=True)
        (ws / ".harness").mkdir(parents=True, exist_ok=True)
        (ws / ".harness" / "secrets.env").write_text("OPENROUTER_API_KEY=sk-test\n", encoding="utf-8")
        (ws / "pyproject.toml").write_text("[project]\nname='sample'\n", encoding="utf-8")
        (ws / "src" / "domain").mkdir(parents=True, exist_ok=True)
        (ws / "tests").mkdir(parents=True, exist_ok=True)
        (ws / "tests" / "test_sample.py").write_text("import unittest\n", encoding="utf-8")
        git_only_path = "/usr/bin:/bin"

        with mock.patch.dict(os.environ, {"PATH": git_only_path}):
            # dry-run plans AGENTS.md without writing
            dry = cmd_doctor(self._doc_args(fix=True, dry_run=True, only="agents-md"), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(dry.ok)
            self.assertFalse((ws / "AGENTS.md").exists())

            # --fix --only agents-md generates two-section AGENTS.md
            gen = cmd_doctor(self._doc_args(fix=True, only="agents-md"), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(gen.ok, msg=gen.summary)
            agents_txt = (ws / "AGENTS.md").read_text(encoding="utf-8")
            self.assertIn("## Proje Temel Kuralları", agents_txt)
            sp = state_mod.split_agents_md(agents_txt)
            self.assertTrue(sp.has_markers and sp.marker_valid)

            # --fix --only config and --only gitignore
            c_fix = cmd_doctor(self._doc_args(fix=True, only="config"), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(c_fix.ok)
            self.assertTrue((ws / ".harness" / "config.json").is_file())
            gi_fix = cmd_doctor(self._doc_args(fix=True, only="gitignore"), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(gi_fix.ok)
            self.assertIn("docs/canon/", (ws / ".gitignore").read_text(encoding="utf-8"))

            # Tamper checks: external edits to config.json, HARNESS_EVOLVED block, and review-rounds-*.json emit WARN
            cfg_obj = json.loads((ws / ".harness" / "config.json").read_text(encoding="utf-8"))
            cfg_obj["walkthrough"] = "on"
            (ws / ".harness" / "config.json").write_text(json.dumps(cfg_obj), encoding="utf-8")
            tampered_agents = state_mod.render_agents_md(sp.user_section, "- [AGR-999] [review] Manual unauthorized edit.")
            (ws / "AGENTS.md").write_text(tampered_agents, encoding="utf-8")
            ctx_t = state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path})
            state_mod.atomic_write_json(
                ctx_t.branch_state_dir,
                "review-rounds-pre-pr.json",
                {"kind": "pre-pr", "currentRound": 1, "maxRoundsLocked": 2, "maxRoundsSource": "config", "providersLocked": ["openrouter"], "openFindings": [], "roundsStateSha256": "deadbeef", "updatedAt": state_mod.utc_now_iso()},
            )
            r_tamp = cmd_doctor(self._doc_args(), ctx_t)
            cmap_t = {c["name"]: c["status"] for c in r_tamp.data["checks"]}
            self.assertEqual(cmap_t["config_integrity"], "WARN")
            self.assertEqual(cmap_t["evolved_block_integrity"], "WARN")
            self.assertEqual(cmap_t["rounds_state_integrity"], "WARN")

            # Existing large (>6KB) user AGENTS.md without markers is adopted intact (never truncated) and emits WARN
            large_user_text = "# Custom Team Constitution\n\n## Proje Temel Kuralları\n" + ("- Domain rule line that must never be truncated.\n" * 160)
            (ws / "AGENTS.md").write_text(large_user_text, encoding="utf-8")
            adopt = cmd_doctor(self._doc_args(fix=True, only="agents-md"), state_mod.build_context(plugin_root=mount, cwd=ws, env={"PATH": git_only_path}))
            self.assertTrue(adopt.ok)
            adopted_txt = (ws / "AGENTS.md").read_text(encoding="utf-8")
            sp_large = state_mod.split_agents_md(adopted_txt)
            self.assertTrue(sp_large.has_markers and sp_large.marker_valid)
            self.assertEqual(sp_large.user_section.strip(), large_user_text.strip())
            cmap_adopt = {c["name"]: c["status"] for c in adopt.data["checks"]}
            self.assertEqual(cmap_adopt["root_agents_md"], "WARN")

        # Provable zero outside-project file access under sys.addaudithook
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
            "assert harness.main(['doctor', '--json']) == 0 and not VIOLATIONS, VIOLATIONS\n"
        )
        ap = subprocess.run([sys.executable, "-c", runner], cwd=ws, env=_git_env({"HOME": str(shome), "TMPDIR": str(stmp), "PATH": git_only_path}), capture_output=True, text=True)
        self.assertEqual(ap.returncode, 0, msg=f"{ap.stdout}\n{ap.stderr}")


if __name__ == "__main__":
    unittest.main()
