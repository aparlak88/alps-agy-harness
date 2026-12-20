#!/usr/bin/env python3
"""Single compact-output CLI and fail-closed lifecycle hook entrypoint for alps-agy-harness."""
from __future__ import annotations

import os
from pathlib import Path
import sys


def _resolve_fast_project_root(script_file: str) -> Path:
    """Resolve <main_project_root> in pure Python (zero subprocesses) before local imports."""
    plugin_root = Path(script_file).resolve().parents[1]
    if (
        len(plugin_root.parts) >= 4
        and plugin_root.parts[-3:] == (".agents", "plugins", "alps-agy-harness")
    ):
        cand_base = plugin_root.parents[2]
    else:
        cand_base = Path.cwd().resolve()

    for start in (cand_base, plugin_root):
        cur = start
        while True:
            git_marker = cur / ".git"
            if git_marker.is_dir():
                return cur
            if git_marker.is_file():
                try:
                    raw = git_marker.read_text(encoding="utf-8", errors="replace").strip()
                    if raw.startswith("gitdir:"):
                        gdir = Path(raw[len("gitdir:") :].strip())
                        if not gdir.is_absolute():
                            gdir = (cur / gdir).resolve()
                        else:
                            gdir = gdir.resolve()
                        if gdir.parent.name == "worktrees" and gdir.parents[1].name == ".git":
                            return gdir.parents[2]
                except OSError:
                    pass
                return cur
            if cur.parent == cur:
                break
            cur = cur.parent
    return cand_base


_FAST_MAIN_ROOT = _resolve_fast_project_root(__file__)
sys.pycache_prefix = str(_FAST_MAIN_ROOT / ".harness" / "cache" / "pycache")

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import argparse  # noqa: E402
import json  # noqa: E402
import signal  # noqa: E402
import traceback  # noqa: E402
from typing import Any, Optional, Sequence  # noqa: E402

from harness_lib import (  # noqa: E402
    EXIT_FAIL,
    EXIT_OK,
    REVIEW_KINDS,
    REVIEW_PROVIDERS,
    TRACK_CLASSES,
    config as config_mod,
    dispatch_command,
    format_gate_result,
    state as state_mod,
)

HOOK_EVENTS: tuple[str, ...] = (
    "session-start",
    "pre-invocation",
    "pre-tool",
    "post-tool",
    "stop",
)


class _WatchdogTimeoutError(BaseException):
    """Internal 25-second watchdog alarm raised before Antigravity's 30s fail-open timeout."""


def fail_closed_hook_envelope(hook_event: str, reason: str = "Harness internal guard error (fail-closed)") -> str:
    """Return strict event-specific fail-closed protojson payload per SPEC §7.1."""
    if hook_event == "pre-tool":
        return json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)
    if hook_event == "session-start":
        return json.dumps(
            {"injectSteps": [{"systemMessage": {"systemMessage": "Harness guard startup warning: check stderr"}}]},
            ensure_ascii=False,
        )
    return "{}"


def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the complete 21-subcommand argparse tree matching SPEC §10."""
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument("--json", action="store_true", help="Emit structured JSON output")

    parser = argparse.ArgumentParser(
        prog="harness.py",
        description="alps-agy-harness project-scoped deterministic engineering CLI",
    )
    parser.add_argument("--json", dest="json_top", action="store_true", help="Emit structured JSON output")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # 1. hook
    p_hook = sub.add_parser("hook", parents=[json_parent], help="Execute Antigravity lifecycle hook")
    p_hook.add_argument("event", choices=HOOK_EVENTS)

    # 2. track
    p_track = sub.add_parser("track", parents=[json_parent], help="Seed branch work-class and budget stamp")
    p_track.add_argument("--class", dest="track_class", required=True, choices=TRACK_CLASSES)
    p_track.add_argument("--confidence", type=float, default=1.0)

    # 3. quick-fix
    p_qf = sub.add_parser("quick-fix", parents=[json_parent], help="Shortcut for track --class quick_fix")
    p_qf.add_argument("--confidence", type=float, default=1.0)

    # 4. context7
    p_c7 = sub.add_parser("context7", parents=[json_parent], help="Record verified package version stamp")
    p_c7.add_argument("--package", required=True)
    p_c7.add_argument("--version", required=True)
    p_c7.add_argument("--source", required=True, choices=("locked", "greenfield-latest"))

    # 5. validate-plan
    p_vp = sub.add_parser("validate-plan", parents=[json_parent], help="Validate parallel phase plan & assets")
    p_vp.add_argument("--plan", required=True)
    p_vp.add_argument("--check-assets", action="store_true")

    # 6. init-worktrees
    p_iw = sub.add_parser("init-worktrees", parents=[json_parent], help="Initialize phase worktrees and capsules")
    p_iw.add_argument("--plan", required=True)
    iw_group = p_iw.add_mutually_exclusive_group()
    iw_group.add_argument("--phase", type=int)
    iw_group.add_argument("--refresh", action="store_true")

    # 7. pre-pr-run
    p_ppr = sub.add_parser("pre-pr-run", parents=[json_parent], help="Run unified Pre-PR review + mutation gates")
    p_ppr.add_argument("--plan")
    p_ppr.add_argument("--target", action="append", default=[])
    p_ppr.add_argument("--resume", action="store_true")

    # 8. ui
    p_ui = sub.add_parser("ui", parents=[json_parent], help="Record UI verification stamp")
    p_ui.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_ui.add_argument("--p0", required=True, type=int)
    p_ui.add_argument("--p1", required=True, type=int)
    p_ui.add_argument("--target", action="append", default=[])

    # 9. review
    p_rev = sub.add_parser("review", parents=[json_parent], help="Run cross-agent review chain")
    p_rev.add_argument("--kind", required=True, choices=REVIEW_KINDS)
    p_rev.add_argument("--provider", choices=REVIEW_PROVIDERS)
    p_rev.add_argument("--model")
    p_rev.add_argument("--max-rounds", type=int)
    p_rev.add_argument("--plan")
    p_rev.add_argument("--allow-file", action="append", default=[])
    p_rev.add_argument("--target", action="append", default=[])
    rev_mode = p_rev.add_mutually_exclusive_group()
    rev_mode.add_argument("--prepare", action="store_true")
    rev_mode.add_argument("--resume", action="store_true")
    rev_mode.add_argument("--record-file")
    rev_mode.add_argument("--record-stdin", action="store_true")
    rev_mode.add_argument("--agent-step-failed")
    p_rev.add_argument("--auto-stamp", action="store_true")
    p_rev.add_argument("--reset-rounds", action="store_true")

    # 10. pr-review (strictly NO --round flag per PLAN.md)
    p_prr = sub.add_parser("pr-review", parents=[json_parent], help="Record locked Pre-PR review verdict stamp")
    p_prr.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_prr.add_argument("--critical", required=True, type=int)
    p_prr.add_argument("--important", required=True, type=int)
    p_prr.add_argument("--provider", required=True)
    p_prr.add_argument("--model", required=True)
    p_prr.add_argument("--max-rounds", type=int)
    p_prr.add_argument("--circuit-breaker-override", action="store_true")
    p_prr.add_argument("--reason", default="")

    # 11. mutation
    p_mut = sub.add_parser("mutation", parents=[json_parent], help="Run 7-language incremental mutation engine")
    p_mut.add_argument("--auto-stamp", action="store_true")
    p_mut.add_argument("--threshold", type=int)
    p_mut.add_argument("--llm-report")
    p_mut.add_argument("--dry-run", action="store_true")
    mut_scope = p_mut.add_mutually_exclusive_group()
    mut_scope.add_argument("--full", action="store_true")
    mut_scope.add_argument("--incremental", action="store_true")
    p_mut.add_argument("--reset-rounds", action="store_true")

    # 12. security-scope
    sub.add_parser("security-scope", parents=[json_parent], help="Compute full vs incremental security audit scope")

    # 13. security
    p_sec = sub.add_parser("security", parents=[json_parent], help="Record security audit stamp")
    p_sec.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_sec.add_argument("--critical", required=True, type=int)
    p_sec.add_argument("--important", required=True, type=int)
    p_sec.add_argument("--audited-head", default="")

    # 14. verify-pr-stamps
    p_vps = sub.add_parser("verify-pr-stamps", parents=[json_parent], help="Verify stamps, budgets, and docs gates")
    p_vps.add_argument("--branch")

    # 15. clear-pr-audit
    p_cpa = sub.add_parser("clear-pr-audit", parents=[json_parent], help="Clear pending post-PR audit and log escapes")
    p_cpa.add_argument("--verdict", default="PASS", choices=("PASS", "CHANGES_REQUESTED"))
    p_cpa.add_argument("--critical", type=int, default=0)
    p_cpa.add_argument("--important", type=int, default=0)
    p_cpa.add_argument("--dimensions", default="")
    p_cpa.add_argument("--branch", default="")

    # 16. quiet
    p_quiet = sub.add_parser("quiet", parents=[json_parent], help="Execute noisy build/test behind 80-line shield")
    p_quiet.add_argument("label")
    p_quiet.add_argument("cmd", nargs=argparse.REMAINDER)

    # 17. mobile-logs
    p_mob = sub.add_parser("mobile-logs", parents=[json_parent], help="Filter iOS simctl or Android logcat output")
    p_mob.add_argument("--platform", required=True, choices=("ios", "android"))
    p_mob.add_argument("--bundle-id", default="")
    p_mob.add_argument("--package", default="")
    p_mob.add_argument("--last", default="5m")
    p_mob.add_argument("--screenshot", default="")

    # 18. doctor
    p_doc = sub.add_parser("doctor", parents=[json_parent], help="Inspect project scope, providers, and budgets")
    p_doc.add_argument("--fix", action="store_true")
    p_doc.add_argument("--dry-run", action="store_true")
    p_doc.add_argument("--yes", action="store_true")
    p_doc.add_argument("--only", choices=("gitignore", "config", "agents-md"))

    # 19. retro
    p_retro = sub.add_parser("retro", parents=[json_parent], help="Generate read-only telemetry summary")
    p_retro.add_argument("--last", type=int, default=10)
    p_retro.add_argument("--out", default="")

    # 20. evolve
    p_evo = sub.add_parser("evolve", parents=[json_parent], help="Run post-merge telemetry & AGENTS.md evolution")
    evo_mode = p_evo.add_mutually_exclusive_group()
    evo_mode.add_argument("--check", action="store_true")
    evo_mode.add_argument("--propose", action="store_true")
    evo_mode.add_argument("--apply")
    evo_mode.add_argument("--rollback")
    evo_mode.add_argument("--close-branch")

    # 21. lessons-suggest
    sub.add_parser("lessons-suggest", parents=[json_parent], help="Suggest canon lessons from recurring survivors")

    return parser


def _detect_hook_event_from_argv(argv: Sequence[str]) -> Optional[str]:
    args_list = list(argv)
    for idx, tok in enumerate(args_list):
        if tok == "hook":
            if idx + 1 < len(args_list) and args_list[idx + 1] in HOOK_EVENTS:
                return args_list[idx + 1]
            return "pre-tool"
    return None


def _install_watchdog(seconds: int) -> bool:
    if not hasattr(signal, "SIGALRM") or seconds <= 0:
        return False

    def _on_alarm(_signum: int, _frame: Any) -> None:
        raise _WatchdogTimeoutError(f"Hook watchdog exceeded {seconds}s")

    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(seconds)
    return True


def _clear_watchdog(armed: bool) -> None:
    if armed and hasattr(signal, "SIGALRM"):
        signal.alarm(0)


def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    hook_event = _detect_hook_event_from_argv(raw_argv)
    watchdog_sec = int(os.environ.get("HARNESS_WATCHDOG_SEC", "25"))
    armed = _install_watchdog(watchdog_sec) if hook_event is not None else False

    try:
        parser = build_arg_parser()
        args = parser.parse_args(raw_argv)
        args.json = bool(getattr(args, "json", False) or getattr(args, "json_top", False))
        if getattr(args, "subcommand", "") == "quiet":
            rem = list(getattr(args, "cmd", []) or [])
            if rem and rem[0] == "--":
                rem = rem[1:]
            args.cmd = rem

        cli_overrides: dict[str, Any] = {}
        for key, attr in (
            ("provider", "provider"),
            ("model", "model"),
            ("max_rounds", "max_rounds"),
            ("threshold", "threshold"),
        ):
            val = getattr(args, attr, None)
            if val is not None:
                cli_overrides[key] = val

        plugin_root = Path(__file__).resolve().parents[1]
        ctx = state_mod.build_context(plugin_root=plugin_root, cli_overrides=cli_overrides)
        result = dispatch_command(args.subcommand, args, ctx)

        if hook_event is not None and result.summary == "module-not-loaded" and result.raw_stdout is None:
            sys.stderr.write("[alps-agy-harness] hooks module not loaded; emitting fail-closed envelope\n")
            sys.stdout.write(fail_closed_hook_envelope(hook_event))
            return EXIT_OK

        rendered = format_gate_result(result, as_json=args.json)
        if rendered:
            suffix = "" if result.raw_stdout is not None else "\n"
            sys.stdout.write(rendered + suffix)
        return result.exit_code

    except config_mod.ConfigValidationError as exc:
        if hook_event is not None:
            sys.stderr.write(f"[alps-agy-harness] config error in hook ({hook_event}): {exc}\n")
            sys.stdout.write(fail_closed_hook_envelope(hook_event))
            return EXIT_OK
        sys.stdout.write(f"FAIL config {exc}\n")
        return EXIT_FAIL

    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_FAIL
        if hook_event is not None and code != 0:
            sys.stderr.write(f"[alps-agy-harness] unexpected SystemExit({code}) in hook ({hook_event})\n")
            sys.stdout.write(fail_closed_hook_envelope(hook_event))
            return EXIT_OK
        return code

    except BaseException as exc:
        if hook_event is not None:
            sys.stderr.write(f"[alps-agy-harness] internal hook failure ({hook_event}): {exc}\n")
            traceback.print_exc(file=sys.stderr)
            sys.stdout.write(fail_closed_hook_envelope(hook_event))
            return EXIT_OK
        sys.stderr.write(f"[alps-agy-harness] unhandled error: {exc}\n")
        return EXIT_FAIL

    finally:
        _clear_watchdog(armed)


if __name__ == "__main__":
    raise SystemExit(main())
