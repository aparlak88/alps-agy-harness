"""Project-scoped configuration, in-memory secrets, scope guard, and provider readiness."""
from __future__ import annotations

import copy
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Mapping, Optional

from harness_lib import REVIEW_KINDS, REVIEW_PROVIDERS

DEFAULT_CONFIG: dict[str, Any] = {
    "routingProfile": "quality",
    "walkthrough": "off",
    "glossary": "off",
    "mutationThreshold": 70,
    "budgets": {
        "fixedContextWarnTokens": 8000,
        "projectAgentsMaxBytes": 6144,
        "evolvedSectionMaxBytes": 3072,
        "nanoFileThresholdLines": 35,
        "budgetExcludeGlobs": [
            "AGENTS.md",
            "SPEC.md",
            "PLAN.md",
            "harness_analysis.md",
            "README.md",
        ],
        "quick_fix": {"maxNewProdFiles": 0, "maxNetProdLoc": 80},
        "bug_investigation": {"maxNewProdFiles": 1, "maxNetProdLoc": 120},
        "small_change": {"maxNewProdFiles": 2, "maxTouchedFiles": 5, "maxNetProdLoc": 250},
        "entropy_sweep": {"maxNewProdFiles": 0, "maxTouchedFiles": 5, "maxNetProdLoc": 150},
        "pr_review": {"maxNewProdFiles": 0, "maxTouchedFiles": 0, "maxNetProdLoc": 0},
    },
    "shield": {
        "autoQuiet": "on",
        "quietAutoWrapExtraBins": [],
    },
    "evolution": {
        "enabled": "on",
        "windowMerges": 3,
        "staleRuleWindowMerges": 6,
        "hookLatencyWarnMs": 100,
    },
    "review": {
        "maxReviewRounds": 2,
        "providers": ["agy_opus", "claude_cli", "openrouter"],
        "agyOpusModel": "claude-opus-5-5",
        "claudeCliModel": "claude-opus-5-5",
        "claudeCliEffort": "high",
        "claudeCliEffortRegression": "medium",
        "claudeCliMaxTurnsFull": 12,
        "claudeCliMaxTurnsRegression": 6,
        "openrouterModel": "nvidia/nemotron-3-ultra-550b-a55b:free",
        "openrouterModels": {
            "spec-plan": "",
            "pre-pr": "",
            "tdd": "",
        },
        "prAuditorMode": "hybrid",
        "prAuditorFullDimensions": [1, 3, 4],
    },
}

REQUIRED_CLAUDE_FLAGS: tuple[str, ...] = (
    "--safe-mode",
    "--effort",
    "--max-turns",
    "--permission-prompts",
)


class ConfigValidationError(ValueError):
    """Raised when .harness/config.json, env overrides, or CLI flags violate schema rules."""


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _require_on_off(name: str, val: Any) -> None:
    if not isinstance(val, str) or val not in ("on", "off"):
        raise ConfigValidationError(f"Invalid {name}='{val}': expected 'on' or 'off'")


def _require_int_range(name: str, val: Any, low: int, high: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < low or val > high:
        raise ConfigValidationError(f"Invalid {name}='{val}': expected integer in {low}..{high}")
    return val


def _validate_model_name(field_name: str, value: Any, allow_empty: bool = False) -> None:
    if not isinstance(value, str):
        raise ConfigValidationError(f"Invalid {field_name}: expected string")
    stripped = value.strip()
    if not stripped:
        if allow_empty:
            return
        raise ConfigValidationError(f"Invalid {field_name}: cannot be empty")
    if stripped.startswith("-"):
        raise ConfigValidationError(f"Invalid {field_name}='{value}': flag-like model names are forbidden")


def validate_config_dict(cfg: dict[str, Any]) -> None:
    """Validate a merged configuration dictionary strictly against SPEC §3.1 constraints."""
    if cfg.get("routingProfile") not in ("quality", "economy"):
        raise ConfigValidationError(f"Invalid routingProfile='{cfg.get('routingProfile')}'")
    _require_on_off("walkthrough", cfg.get("walkthrough"))
    _require_on_off("glossary", cfg.get("glossary"))
    _require_int_range("mutationThreshold", cfg.get("mutationThreshold"), 0, 100)

    shield = cfg.get("shield")
    if not isinstance(shield, dict):
        raise ConfigValidationError("Invalid shield block: expected object")
    _require_on_off("shield.autoQuiet", shield.get("autoQuiet"))
    if not isinstance(shield.get("quietAutoWrapExtraBins"), list):
        raise ConfigValidationError("Invalid shield.quietAutoWrapExtraBins: expected list")

    evolution = cfg.get("evolution")
    if not isinstance(evolution, dict):
        raise ConfigValidationError("Invalid evolution block: expected object")
    _require_on_off("evolution.enabled", evolution.get("enabled"))
    _require_int_range("evolution.windowMerges", evolution.get("windowMerges"), 1, 100)
    _require_int_range("evolution.staleRuleWindowMerges", evolution.get("staleRuleWindowMerges"), 1, 100)
    _require_int_range("evolution.hookLatencyWarnMs", evolution.get("hookLatencyWarnMs"), 10, 10000)

    budgets = cfg.get("budgets")
    if not isinstance(budgets, dict) or not isinstance(budgets.get("budgetExcludeGlobs"), list):
        raise ConfigValidationError("Invalid budgets.budgetExcludeGlobs: expected list")

    review = cfg.get("review")
    if not isinstance(review, dict):
        raise ConfigValidationError("Invalid review block: expected object")
    _require_int_range("review.maxReviewRounds", review.get("maxReviewRounds"), 1, 5)
    providers = review.get("providers")
    if not isinstance(providers, list) or not providers:
        raise ConfigValidationError("Invalid review.providers: expected non-empty list")
    for prov in providers:
        if prov not in REVIEW_PROVIDERS:
            raise ConfigValidationError(f"Unknown review provider '{prov}'")
    if review.get("prAuditorMode") not in ("hybrid", "full"):
        raise ConfigValidationError(f"Invalid review.prAuditorMode='{review.get('prAuditorMode')}'")

    _validate_model_name("review.agyOpusModel", review.get("agyOpusModel"))
    _validate_model_name("review.claudeCliModel", review.get("claudeCliModel"))
    _validate_model_name("review.openrouterModel", review.get("openrouterModel"))
    or_models = review.get("openrouterModels")
    if not isinstance(or_models, dict):
        raise ConfigValidationError("Invalid review.openrouterModels: expected object")
    for kind, model_val in or_models.items():
        if kind not in REVIEW_KINDS:
            raise ConfigValidationError(f"Unknown review.openrouterModels key '{kind}'")
        _validate_model_name(f"review.openrouterModels.{kind}", model_val, allow_empty=True)


def compute_config_sha256(cfg_or_raw: Any) -> str:
    """Compute canonical SHA-256 over raw config bytes or canonicalized config dict."""
    if isinstance(cfg_or_raw, bytes):
        return hashlib.sha256(cfg_or_raw).hexdigest()
    if isinstance(cfg_or_raw, str):
        return hashlib.sha256(cfg_or_raw.encode("utf-8")).hexdigest()
    canonical = json.dumps(cfg_or_raw, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_base_file_config(main_project_root: Path) -> tuple[dict[str, Any], str]:
    cfg_path = main_project_root / ".harness" / "config.json"
    if not cfg_path.is_file():
        base = copy.deepcopy(DEFAULT_CONFIG)
        validate_config_dict(base)
        return base, compute_config_sha256(base)
    try:
        raw_bytes = cfg_path.read_bytes()
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ConfigValidationError(f"Failed to parse {cfg_path}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ConfigValidationError(f"{cfg_path} root must be a JSON object")
    merged = _deep_merge(DEFAULT_CONFIG, parsed)
    validate_config_dict(merged)
    return merged, compute_config_sha256(raw_bytes)


def load_config(
    main_project_root: Path,
    cli_overrides: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> tuple[dict[str, Any], str]:
    """Load effective config applying precedence: CLI > env (downward-only rounds) > file > defaults."""
    cfg, config_sha = _load_base_file_config(main_project_root)
    env_map = os.environ if env is None else env

    if env_map.get("HARNESS_ROUTING_PROFILE"):
        cfg["routingProfile"] = env_map["HARNESS_ROUTING_PROFILE"].strip()
    if env_map.get("HARNESS_WALKTHROUGH"):
        cfg["walkthrough"] = env_map["HARNESS_WALKTHROUGH"].strip()
    if env_map.get("HARNESS_GLOSSARY"):
        cfg["glossary"] = env_map["HARNESS_GLOSSARY"].strip()
    if env_map.get("HARNESS_REVIEW_PROVIDERS"):
        items = [p.strip() for p in env_map["HARNESS_REVIEW_PROVIDERS"].split(",") if p.strip()]
        cfg["review"]["providers"] = items
    if env_map.get("HARNESS_OPENROUTER_MODEL"):
        cfg["review"]["openrouterModel"] = env_map["HARNESS_OPENROUTER_MODEL"].strip()
    if env_map.get("HARNESS_MAX_REVIEW_ROUNDS"):
        raw_rounds = env_map["HARNESS_MAX_REVIEW_ROUNDS"].strip()
        try:
            env_rounds = int(raw_rounds)
        except ValueError as exc:
            raise ConfigValidationError(f"Invalid HARNESS_MAX_REVIEW_ROUNDS='{raw_rounds}'") from exc
        _require_int_range("HARNESS_MAX_REVIEW_ROUNDS", env_rounds, 1, 5)
        # Verdict-shopping guard: env variable may ONLY lower maxReviewRounds, never raise above config.
        cfg["review"]["maxReviewRounds"] = min(cfg["review"]["maxReviewRounds"], env_rounds)

    if cli_overrides:
        if cli_overrides.get("provider"):
            cfg["review"]["providers"] = [str(cli_overrides["provider"]).strip()]
        if cli_overrides.get("model"):
            model_str = str(cli_overrides["model"]).strip()
            _validate_model_name("cli.--model", model_str)
            active_prov = cfg["review"]["providers"][0] if cfg["review"]["providers"] else ""
            if active_prov == "agy_opus":
                cfg["review"]["agyOpusModel"] = model_str
            elif active_prov == "claude_cli":
                cfg["review"]["claudeCliModel"] = model_str
            elif active_prov == "openrouter":
                cfg["review"]["openrouterModel"] = model_str
            else:
                cfg["review"]["claudeCliModel"] = model_str
                cfg["review"]["openrouterModel"] = model_str
        if cli_overrides.get("max_rounds") is not None:
            cfg["review"]["maxReviewRounds"] = _require_int_range(
                "cli.--max-rounds", cli_overrides["max_rounds"], 1, 5
            )
        if cli_overrides.get("threshold") is not None:
            cfg["mutationThreshold"] = _require_int_range(
                "cli.--threshold", cli_overrides["threshold"], 0, 100
            )

    validate_config_dict(cfg)
    return cfg, config_sha


def is_provider_override(
    main_project_root: Path,
    cli_provider: Optional[str] = None,
    cli_model: Optional[str] = None,
    cli_max_rounds: Optional[int] = None,
    review_kind: str = "pre-pr",
    env: Optional[Mapping[str, str]] = None,
) -> tuple[bool, list[str]]:
    """Detect CLI/env deviations from base .harness/config.json that require PreToolUse force_ask."""
    base_cfg, _ = _load_base_file_config(main_project_root)
    base_rev = base_cfg["review"]
    env_map = os.environ if env is None else env
    reasons: list[str] = []

    env_provs = env_map.get("HARNESS_REVIEW_PROVIDERS", "").strip()
    if env_provs:
        parsed_provs = [p.strip() for p in env_provs.split(",") if p.strip()]
        if parsed_provs != base_rev["providers"]:
            reasons.append("HARNESS_REVIEW_PROVIDERS")

    env_or_model = env_map.get("HARNESS_OPENROUTER_MODEL", "").strip()
    base_or_model = (base_rev["openrouterModels"].get(review_kind) or base_rev["openrouterModel"]).strip()
    if env_or_model and env_or_model != base_or_model:
        reasons.append("HARNESS_OPENROUTER_MODEL")

    if cli_provider and [cli_provider.strip()] != base_rev["providers"]:
        reasons.append("--provider")

    if cli_model:
        clean_m = cli_model.strip()
        target_prov = (cli_provider or base_rev["providers"][0]).strip()
        expected = {
            "agy_opus": base_rev["agyOpusModel"],
            "claude_cli": base_rev["claudeCliModel"],
            "openrouter": base_or_model,
        }.get(target_prov, "")
        if clean_m != expected:
            reasons.append("--model")

    if cli_max_rounds is not None and cli_max_rounds > base_rev["maxReviewRounds"]:
        reasons.append("--max-rounds")

    return bool(reasons), reasons


def is_budget_excluded(rel_path: str, config: Mapping[str, Any]) -> bool:
    """Match budgetExcludeGlobs against full repository-root-relative path (never basename-only)."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    globs = config.get("budgets", {}).get("budgetExcludeGlobs", [])
    return any(fnmatch.fnmatchcase(norm, str(pat).lstrip("./")) for pat in globs)


def load_secrets_env(main_project_root: Path) -> dict[str, str]:
    """Read .harness/secrets.env strictly into process memory without mutating os.environ."""
    secrets_path = main_project_root / ".harness" / "secrets.env"
    if not secrets_path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in secrets_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def _is_self_host_plugin_manifest(directory: Path) -> bool:
    manifest = directory / "plugin.json"
    if not manifest.is_file():
        return False
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(data, dict) and data.get("name") == "alps-agy-harness"


def validate_install_scope(
    plugin_root: Path,
    workspace: Path,
    main_project_root: Path,
    git_common_dir: Optional[Path],
    plugin_git_common_dir: Optional[Path] = None,
    plugin_worktree_top: Optional[Path] = None,
) -> tuple[bool, str, str]:
    """Verify the 3 allowed project-scoped installation modes from SPEC §2.1 and reject global installs."""
    real_plugin = plugin_root.resolve()
    real_ws = workspace.resolve()
    real_main = main_project_root.resolve()

    expected_main_mount = (real_main / ".agents" / "plugins" / "alps-agy-harness")
    expected_ws_mount = (real_ws / ".agents" / "plugins" / "alps-agy-harness")
    # Strict target-project mount: real_plugin must physically live under <main_or_wt>/.agents/plugins/alps-agy-harness
    if not expected_main_mount.is_symlink() and real_plugin == expected_main_mount.resolve():
        return True, "target_project", "Mounted inside <main_project_root>/.agents/plugins/alps-agy-harness"
    if (
        git_common_dir is not None
        and not expected_ws_mount.is_symlink()
        and real_plugin == expected_ws_mount.resolve()
    ):
        return True, "target_project", "Mounted inside project worktree .agents/plugins/alps-agy-harness"

    if real_plugin == real_main and _is_self_host_plugin_manifest(real_plugin):
        return True, "self_host_root", "Self-hosting root repository mode"

    if (
        git_common_dir is not None
        and plugin_git_common_dir is not None
        and plugin_git_common_dir.resolve() == git_common_dir.resolve()
        and plugin_worktree_top is not None
        and real_plugin == plugin_worktree_top.resolve()
        and _is_self_host_plugin_manifest(real_plugin)
    ):
        return True, "self_host_worktree", "Self-hosting linked worktree mode"

    return (
        False,
        "invalid",
        "Global or external installation rejected: install solely under <project>/.agents/plugins/alps-agy-harness/",
    )


def _probe_claude_cli_flags(main_project_root: Path, claude_bin: str) -> tuple[bool, str]:
    bin_path = Path(claude_bin)
    try:
        mtime_ns = bin_path.stat().st_mtime_ns
    except OSError as exc:
        return False, f"stat_failed:{exc}"

    cache_dir = main_project_root / ".harness" / "cache"
    cache_file = cache_dir / "claude-cli-caps.json"
    if cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("binary") == str(bin_path)
                and cached.get("mtimeNs") == mtime_ns
            ):
                return bool(cached.get("compatible")), str(cached.get("reason", "cached"))
        except Exception:
            pass

    try:
        proc = subprocess.run(
            [str(bin_path), "--help"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        help_text = f"{proc.stdout}\n{proc.stderr}"
    except Exception as exc:
        return False, f"help_probe_failed:{exc}"

    missing = [flag for flag in REQUIRED_CLAUDE_FLAGS if flag not in help_text]
    compatible = proc.returncode == 0 and not missing
    reason = "compatible_cli" if compatible else f"missing_flags:{','.join(missing) or f'rc={proc.returncode}'}"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = cache_dir / f".claude-cli-caps.json.tmp.{os.getpid()}"
        tmp.write_text(
            json.dumps(
                {"binary": str(bin_path), "mtimeNs": mtime_ns, "compatible": compatible, "reason": reason},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, cache_file)
    except OSError:
        pass
    return compatible, reason


def provider_readiness(
    main_project_root: Path,
    config: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    conv_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Inspect readiness of agy_opus, claude_cli, and openrouter without leaking secret values."""
    cfg = DEFAULT_CONFIG if config is None else config
    env_map = os.environ if env is None else env
    report: dict[str, dict[str, Any]] = {}

    # 1. agy_opus readiness via runtime-capabilities.json (+ optional conversation state)
    caps_path = main_project_root / ".harness" / "state" / "runtime-capabilities.json"
    agy_ready = False
    agy_reason = "runtime-capabilities.json missing"
    if caps_path.is_file():
        try:
            caps = json.loads(caps_path.read_text(encoding="utf-8"))
            if isinstance(caps, dict) and caps.get("agyOpusSupported") is True:
                agy_ready = True
                agy_reason = "runtime_verified"
            else:
                agy_reason = "agyOpusSupported is false in runtime-capabilities.json"
        except Exception:
            agy_reason = "runtime-capabilities.json unreadable"
    if agy_ready and conv_id:
        conv_path = main_project_root / ".harness" / "state" / f"conv-{conv_id}.json"
        if conv_path.is_file():
            try:
                conv_data = json.loads(conv_path.read_text(encoding="utf-8"))
                last_step = conv_data.get("lastAgentStep") if isinstance(conv_data, dict) else None
                if isinstance(last_step, dict) and last_step.get("status") == "failed":
                    agy_ready = False
                    agy_reason = "conv_agent_step_failed"
            except Exception:
                pass
    report["agy_opus"] = {
        "ready": agy_ready,
        "model": cfg["review"]["agyOpusModel"],
        "reason": agy_reason,
    }

    # 2. claude_cli readiness with mtime-cached flag compatibility probe
    search_path = env_map.get("PATH", os.environ.get("PATH", ""))
    claude_bin = shutil.which("claude", path=search_path) if search_path is not None else None
    if not claude_bin:
        report["claude_cli"] = {
            "ready": False,
            "model": cfg["review"]["claudeCliModel"],
            "reason": "claude binary not found on PATH",
        }
    else:
        ok, reason = _probe_claude_cli_flags(main_project_root, claude_bin)
        report["claude_cli"] = {
            "ready": ok,
            "binary": claude_bin,
            "model": cfg["review"]["claudeCliModel"],
            "reason": reason,
        }

    # 3. openrouter readiness via in-memory secrets.env or process env
    secrets = load_secrets_env(main_project_root)
    has_or_key = bool((secrets.get("OPENROUTER_API_KEY") or env_map.get("OPENROUTER_API_KEY") or "").strip())
    report["openrouter"] = {
        "ready": has_or_key,
        "model": cfg["review"]["openrouterModel"],
        "reason": "api_key_present" if has_or_key else "OPENROUTER_API_KEY missing in .harness/secrets.env",
    }
    return report
