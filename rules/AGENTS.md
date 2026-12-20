# Alps Antigravity Harness — Constitution

Project-scoped harness (0 external I/O); run gates via `SessionStart` `cli` (`python3 .agents/plugins/alps-agy-harness/scripts/harness.py <cmd>`).

## 1. Intake & Parallel Phases
- **Capsule:** If `.harness/state/<slug>/phase-brief.md` + `track.json` exist:
  - Read `phase-brief.md` first; skip `jev_classify` and `spec-governance`.
  - Touch ONLY `modifyFiles` and `createFiles`.
- **Intake (`harness-orchestrator`):**
  - Call `call_mcp_tool` (`alps-jev` -> `jev_classify`, `act_above: 0.80`; `< 0.80` -> `full_project`).
  - If `jev` fails, STOP & run `doctor`; stamp `track --class <track>`.
- **Plan (`spec-governance`):** `Plan -> Fazlar (Faz 0..N) -> Görevler (Görev 1..K)`.
  - Sub-phases (`Faz 1A`, `Phase 1.1`) forbidden (`validate-plan`).
  - Multi-phase: `Faz 0` -> merge -> `init-worktrees`.
  - Commit per green **Görev**; PR/`--ff-only` merge **once per Faz**.

## 2. Branch Lock & State Guard
- **Protected `main|master|trunk`:** No prod edits or direct ref moves (`reference-transaction` + `PreToolUse` deny).
  - Advance `main` only via stamped `git merge --ff-only <branch>` or remote `git pull --ff-only`.
  - Exceptions: `/AGENTS.md`, `PRODUCT.md`, `DESIGN.md`, `docs/superpowers/specs/*`, `docs/canon/*`.
- **State:** Never touch `.harness/secrets.env` or write `.harness/{config.json,state/**,evolution.jsonl,mutation.json}` via `read_file`/`write_file`/`edit_file`/`run_command`.
- **Local:** Never stage `.harness/` or `docs/{canon,superpowers,walkthroughs,parking-lot.md}`.
- **Root `/AGENTS.md`:** Keep `<!-- HARNESS_EVOLVED_START/END -->` (`sha256`-locked); evolve `AGR-<NNN>` via `evolve`.

## 3. Anti-Bloat, Architecture & Packages
- **Anti-Bloat:** `modifyFiles` default; justify `createFiles`; no `*Helper`/`*Utils`/`*Wrapper` or `part1`/`bridge` files; honor file/LOC caps.
- **Layers:** Co-locate `Command/Query+Validator+Handler+Result` & `Aggregate+VOs` (`<= ~300` LOC).
  - Inward deps (`Domain` pure); Rule of Three; park debt in `docs/parking-lot.md`.
- **Packages:** Keep lockfiles; stamp `context7 --package <p> --version <v> --source locked|greenfield-latest`.

## 4. JIT, Shield, Subagents & PR Gates
- **JIT & Shield:** `PreInvocation` injects `dotnet|android|angular|ios` slices; `PreToolUse` wraps builds/tests in `quiet` and logs in `mobile-logs`.
- **Subagents & `jev`:** Prefix `invoke_subagent` with `[TIER: ...]` (`workspace="branch"` denied); batch findings in 1 `jev_ask`/`jev_triage` (`> 8` files).
- **Standards:** English code, `docs/canon/glossary.md` (`0` `forbiddenAliases`), boundary docstrings (no parrot comments), `REMEDIATION:` checks; `glossary`/`walkthrough` default `"off"`.
- **Gates (`pre-pr-readiness`, `review-pr`):**
  - `quick_fix` (`0` new, `<= 80` LOC): green `quiet` tests.
  - Other tracks: `pre-pr-run` (`exit 44` -> `run_workflow` `agy-opus-workflow.py` -> `pre-pr-run --resume`; `exit 43` breaker; `exit 42` none) + conditional `ui` + `verify-pr-stamps`.
  - `Stop`: single-pass `pr-auditor` + `clear-pr-audit --dimensions <d1..d7>`.
