#!/usr/bin/env python3
"""Single compact-output CLI and fail-closed lifecycle hook entrypoint for alps-agy-harness."""
from __future__ import annotations

import os
from pathlib import Path
import sys

def _resolve_fast_project_root(script_file: str) -> Path:
    """Resolve <main_project_root> in pure Python (zero subprocesses) before local imports."""
    plugin_root = Path(script_file).resolve().parents[1]
    cand_base = plugin_root.parents[2] if (len(plugin_root.parts) >= 4 and plugin_root.parts[-3:] == (".agents", "plugins", "alps-agy-harness")) else Path.cwd().resolve()
    for start in (cand_base, plugin_root):
        cur = start
        while True:
            gm = cur / ".git"
            if gm.is_dir():
                return cur
            if gm.is_file():
                try:
                    raw = gm.read_text(encoding="utf-8", errors="replace").strip()
                    if raw.startswith("gitdir:"):
                        gd = Path(raw[7:].strip())
                        gd = gd.resolve() if gd.is_absolute() else (cur / gd).resolve()
                        if gd.parent.name == "worktrees" and gd.parents[1].name == ".git":
                            return gd.parents[2]
                except OSError:
                    pass
                return cur
            if cur.parent == cur:
                break
            cur = cur.parent
    return cand_base

sys.pycache_prefix = str(_resolve_fast_project_root(__file__) / ".harness" / "cache" / "pycache")
_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import argparse  # noqa: E402
import json  # noqa: E402
import signal  # noqa: E402
import traceback  # noqa: E402
from typing import Any, Optional, Sequence  # noqa: E402

from harness_lib import (  # noqa: E402
    EXIT_FAIL, EXIT_OK, REVIEW_KINDS, REVIEW_PROVIDERS, TRACK_CLASSES,
    config as config_mod, dispatch_command, format_gate_result, state as state_mod,
)

HOOK_EVENTS: tuple[str, ...] = ("session-start", "pre-invocation", "pre-tool", "post-tool", "stop")

class _WatchdogTimeoutError(BaseException):
    """Internal 25-second watchdog alarm raised before Antigravity's 30s fail-open timeout."""

def fail_closed_hook_envelope(hook_event: str, reason: str = "Harness internal guard error (fail-closed)") -> str:
    """Return strict event-specific fail-closed protojson payload per SPEC §7.1."""
    if hook_event == "pre-tool":
        return json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False)
    if hook_event == "session-start":
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "Harness guard startup warning: check stderr"}}]}, ensure_ascii=False)
    return "{}"

def build_arg_parser() -> argparse.ArgumentParser:
    """Construct the complete 21-subcommand argparse tree matching SPEC §10."""
    jp = argparse.ArgumentParser(add_help=False)
    jp.add_argument("--json", action="store_true", help="Emit structured JSON output")
    parser = argparse.ArgumentParser(prog="harness.py", description="alps-agy-harness deterministic engineering CLI")
    parser.add_argument("--json", dest="json_top", action="store_true", help="Emit structured JSON output")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("hook", parents=[jp]).add_argument("event", choices=HOOK_EVENTS)
    p_tr = sub.add_parser("track", parents=[jp])
    p_tr.add_argument("--class", dest="track_class", required=True, choices=TRACK_CLASSES)
    p_tr.add_argument("--confidence", type=float, default=1.0)
    sub.add_parser("quick-fix", parents=[jp]).add_argument("--confidence", type=float, default=1.0)
    p_c7 = sub.add_parser("context7", parents=[jp])
    p_c7.add_argument("--package", required=True)
    p_c7.add_argument("--version", required=True)
    p_c7.add_argument("--source", required=True, choices=("locked", "greenfield-latest"))
    p_vp = sub.add_parser("validate-plan", parents=[jp])
    p_vp.add_argument("--plan", required=True)
    p_vp.add_argument("--check-assets", action="store_true")
    p_iw = sub.add_parser("init-worktrees", parents=[jp])
    p_iw.add_argument("--plan", required=True)
    iw_g = p_iw.add_mutually_exclusive_group()
    iw_g.add_argument("--phase", type=int)
    iw_g.add_argument("--refresh", action="store_true")
    p_ppr = sub.add_parser("pre-pr-run", parents=[jp])
    p_ppr.add_argument("--plan")
    p_ppr.add_argument("--target", action="append", default=[])
    p_ppr.add_argument("--resume", action="store_true")
    p_ui = sub.add_parser("ui", parents=[jp])
    p_ui.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_ui.add_argument("--p0", required=True, type=int)
    p_ui.add_argument("--p1", required=True, type=int)
    p_ui.add_argument("--target", action="append", default=[])

    p_rev = sub.add_parser("review", parents=[jp])
    p_rev.add_argument("--kind", required=True, choices=REVIEW_KINDS)
    p_rev.add_argument("--provider", choices=REVIEW_PROVIDERS)
    p_rev.add_argument("--model")
    p_rev.add_argument("--max-rounds", type=int)
    p_rev.add_argument("--plan")
    p_rev.add_argument("--allow-file", action="append", default=[])
    p_rev.add_argument("--target", action="append", default=[])
    rev_m = p_rev.add_mutually_exclusive_group()
    rev_m.add_argument("--prepare", action="store_true")
    rev_m.add_argument("--resume", action="store_true")
    rev_m.add_argument("--record-file")
    rev_m.add_argument("--record-stdin", action="store_true")
    rev_m.add_argument("--agent-step-failed")
    p_rev.add_argument("--auto-stamp", action="store_true")
    p_rev.add_argument("--reset-rounds", action="store_true")

    p_prr = sub.add_parser("pr-review", parents=[jp])
    p_prr.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_prr.add_argument("--critical", required=True, type=int)
    p_prr.add_argument("--important", required=True, type=int)
    p_prr.add_argument("--provider", required=True)
    p_prr.add_argument("--model", required=True)
    p_prr.add_argument("--max-rounds", type=int)
    p_prr.add_argument("--circuit-breaker-override", action="store_true")
    p_prr.add_argument("--reason", default="")

    p_mut = sub.add_parser("mutation", parents=[jp])
    p_mut.add_argument("--auto-stamp", action="store_true")
    p_mut.add_argument("--threshold", type=int)
    p_mut.add_argument("--llm-report")
    p_mut.add_argument("--dry-run", action="store_true")
    mut_g = p_mut.add_mutually_exclusive_group()
    mut_g.add_argument("--full", action="store_true")
    mut_g.add_argument("--incremental", action="store_true")
    p_mut.add_argument("--reset-rounds", action="store_true")

    sub.add_parser("security-scope", parents=[jp])
    p_sec = sub.add_parser("security", parents=[jp])
    p_sec.add_argument("--verdict", required=True, choices=("PASS", "FAIL"))
    p_sec.add_argument("--critical", required=True, type=int)
    p_sec.add_argument("--important", required=True, type=int)
    p_sec.add_argument("--audited-head", default="")
    sub.add_parser("verify-pr-stamps", parents=[jp]).add_argument("--branch")
    p_cpa = sub.add_parser("clear-pr-audit", parents=[jp])
    p_cpa.add_argument("--verdict", default="PASS", choices=("PASS", "CHANGES_REQUESTED"))
    p_cpa.add_argument("--critical", type=int, default=0)
    p_cpa.add_argument("--important", type=int, default=0)
    p_cpa.add_argument("--dimensions", default="")
    p_cpa.add_argument("--branch", default="")
    p_q = sub.add_parser("quiet", parents=[jp])
    p_q.add_argument("label")
    p_q.add_argument("cmd", nargs=argparse.REMAINDER)
    p_mob = sub.add_parser("mobile-logs", parents=[jp])
    p_mob.add_argument("--platform", required=True, choices=("ios", "android"))
    p_mob.add_argument("--bundle-id", default="")
    p_mob.add_argument("--package", default="")
    p_mob.add_argument("--last", default="5m")
    p_mob.add_argument("--screenshot", default="")
    p_doc = sub.add_parser("doctor", parents=[jp])
    p_doc.add_argument("--fix", action="store_true")
    p_doc.add_argument("--dry-run", action="store_true")
    p_doc.add_argument("--yes", action="store_true")
    p_doc.add_argument("--only", choices=("gitignore", "config", "agents-md"))
    p_ret = sub.add_parser("retro", parents=[jp])
    p_ret.add_argument("--last", type=int, default=10)
    p_ret.add_argument("--out", default="")
    p_evo = sub.add_parser("evolve", parents=[jp])
    evo_g = p_evo.add_mutually_exclusive_group()
    evo_g.add_argument("--check", action="store_true")
    evo_g.add_argument("--propose", action="store_true")
    evo_g.add_argument("--apply")
    evo_g.add_argument("--rollback")
    evo_g.add_argument("--close-branch")
    sub.add_parser("lessons-suggest", parents=[jp])
    return parser

def _detect_hook_event(argv: Sequence[str]) -> Optional[str]:
    items = list(argv)
    for idx, tok in enumerate(items):
        if tok == "hook":
            return items[idx + 1] if (idx + 1 < len(items) and items[idx + 1] in HOOK_EVENTS) else "pre-tool"
    return None

def _install_watchdog(seconds: int) -> bool:
    if not hasattr(signal, "SIGALRM") or seconds <= 0:
        return False

    def _on_alarm(_sig: int, _frm: Any) -> None:
        raise _WatchdogTimeoutError(f"Hook watchdog exceeded {seconds}s")

    signal.signal(signal.SIGALRM, _on_alarm)
    signal.alarm(seconds)
    return True

def main(argv: Optional[Sequence[str]] = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    hook_event = _detect_hook_event(raw_argv)
    armed = _install_watchdog(int(os.environ.get("HARNESS_WATCHDOG_SEC", "25"))) if hook_event is not None else False
    try:
        args = build_arg_parser().parse_args(raw_argv)
        args.json = bool(getattr(args, "json", False) or getattr(args, "json_top", False))
        if getattr(args, "subcommand", "") == "quiet":
            rem = list(getattr(args, "cmd", []) or [])
            args.cmd = rem[1:] if (rem and rem[0] == "--") else rem

        overrides = {k: getattr(args, k) for k in ("provider", "model", "max_rounds", "threshold") if getattr(args, k, None) is not None}
        ctx = state_mod.build_context(plugin_root=Path(__file__).resolve().parents[1], cli_overrides=overrides)
        result = dispatch_command(args.subcommand, args, ctx)

        if hook_event is not None and result.summary == "module-not-loaded" and result.raw_stdout is None:
            sys.stderr.write("[alps-agy-harness] hooks module not loaded; emitting fail-closed envelope\n")
            sys.stdout.write(fail_closed_hook_envelope(hook_event))
            return EXIT_OK

        rendered = format_gate_result(result, as_json=args.json)
        if rendered:
            sys.stdout.write(rendered + ("" if result.raw_stdout is not None else "\n"))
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
        if armed and hasattr(signal, "SIGALRM"):
            signal.alarm(0)

if __name__ == "__main__":
    raise SystemExit(main())
