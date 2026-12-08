# Unified Pre-PR Gate, 2-Round Circuit Breaker, `quick_fix` Exemption & Swarm Removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eliminate the cascading Pre-PR multi-reviewer loop and Swarm orchestration complexity by physically blocking Swarm (`"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."`), consolidating Pre-PR LLM audits into a single 2-round `stamp-gate.sh review --kind pre-pr` (`pr-review-pass.json`) gate with post-freeze Walkthrough generation, adding `quick_fix` track exemption (`track.json`), and preserving single-pass automatic Post-PR `pr-auditor`.

**Architecture:** All deterministic hook, state-machine, and stamp verification logic stays centralized in `scripts/lib/harness_core.py` with thin CLI/daemon entrypoints in `scripts/stamp-gate.sh` and `sidecars/harness-daemon/daemon.py`, preserving the exact 54-file plugin bundle. Swarm coordinator/worker/quota code (~1,500+ lines) is deleted and replaced with an unconditional `PreToolUse` `deny` plus `SessionStart` `/swarm` directive; `verify_pr_stamps` and `evaluate_pre_command` switch from `canon-pass.json` + `security-pass.json` + `tdd-pass.json` to `pr-review-pass.json` (plus conditional `ui-pass.json`) or `track.json == "quick_fix"`.

**Tech Stack:** Python 3 (standard library only), POSIX / Bash 3.2+, `jq`, `claude` CLI (`claude -p`), `agy` CLI (`agy -p`).

**Spec:** `docs/superpowers/specs/2026-12-08-unified-pre-pr-gate-design.md`

## Global Constraints

- Yalnızca Python 3 standart kütüphanesi (sıfır harici Python paketi) ve macOS/Linux uyumlu POSIX / Bash `3.2+` kabuk betikleri kullanılır.
- `rules/AGENTS.md` `< 8192` bayt kalmalı ve YAML frontmatter (`---`) içermemelidir.
- Tüm `skills/*/SKILL.md`, `rules/*.md` ve `agents/*.md` dosyaları `< 24000` bayt sınırında kalmalıdır.
- Çekirdek eklenti dosya sayısı tam olarak `54` olarak korunmalıdır (`tests/test-plugin-bundle.sh`; `agents/canon-auditor.md` ve `agents/security-reviewer.md` pakette on-demand olarak kalır).
- `.harness-ignore` bulunmayan tüm çalışma alanlarında `tool_name == "swarm"` çağrıları tam olarak `{"decision": "deny", "reason": "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."}` dönmelidir.
- `claude -p` ve `agy -p` süreçleri `shell=False`, `HARNESS_REVIEW_TIMEOUT_SEC` (varsayılan `300` sn), `REVIEW_SCRUB_ENV_KEYS` ortam temizliği ve salt-okunur plan modunda çalışmalıdır; `claude` ulaşılamaz olduğunda sessiz fallback yapmadan `exit 42` dönmelidir.
- `stamp-gate.sh review --kind pre-pr` maksimum 2 geçerli tur (`maxRounds = 2`) koşturmalı; 2. tur `FAIL` olduğunda veya `circuitBreakerTripped == true` iken `exit 43` dönmeli; `--reset-rounds` ve `--circuit-breaker-override` bayrakları `pre-command-guard.sh` üzerinde `decision: "force_ask"` üretmelidir.
- `README.md` ve `docs/**/*.md` (`glossary.md` ve `parking-lot.md` hariç) dosyaları dolu bir `## Teknik Terimler Sözlüğü` veya `## Technical Glossary` bölümüyle bitmelidir.

## Review Focus

1. **Geçici CLI hatalarının tur yakmaması ama sonsuz döngüye de girmemesi (`consecutiveErrors`):** `exit 42` (`claude_unavailable`), `agy_error`, kirli çalışma ağacı (`dirtyWorkingTree`) veya bozuk/eksik `VERDICT_JSON` (`status: "invalid_verdict_output"`) durumlarında `completedRounds` kesinlikle artmamalı; buna karşın ardışık çalıştırma/ayrıştırma hatası `consecutiveErrors >= 3` olduğunda `exit 43` ile devre kesici açılmalıdır (Task 2 testleriyle sabitlenir).
2. **Döngü yaşam döngüsü (`PASS` sonrası yeni commit, rebase ve değişmemiş SHA):** 1. tur `FAIL` sonrası `codeTreeSha` değişmeden yeniden çağrı `exit 1` dönüp 2. turu harcamamalı; önceki döngü `latestVerdict == "PASS"` iken yeni commit atıldığında veya `round1.headOid` rebase nedeniyle `HEAD`'in atası olmaktan çıktığında yeni bir 1. Tur tam inceleme başlamalı; 2. tur `--allow-file` değerleri 1. tur `allowedFiles` listesiyle birleşmelidir (union) (Task 2 testleriyle sabitlenir).
3. **Tamper-proof devre kesici, durum dosyası ve sonradan `quick_fix` kilitleri:** Manuel `pr-review --verdict PASS`, `--reset-rounds`, `--circuit-breaker-override`, korumalı `.harness/state/` dosyalarını silme/yönlendirme (`rm`/`>`) ve dalda farklı `track.json`, `pre-pr-review.json` veya `docs/superpowers/{specs,plans}/*` varken `quick-fix` çağrısı `pre-command-guard.sh` üzerinde `force_ask` (ve `pre-edit-guard.sh` üzerinde `.harness/state/` korumalı dosyalarına doğrudan yazmada `deny`) üretmelidir (Task 3 testleriyle sabitlenir).
4. **Salt-okunur CLI diff görünürlüğü ve bağlı worktree (`linked worktree`) önceliği:** `run_external_review` tam diff'i `.harness/state/<slug>/pre-pr-diff.patch` (ve 2. turda `pre-pr-fix-diff.patch`) dosyasına yazarak `--tools Read,Grep,Glob` kısıtlı CLI'nin `ARG_MAX` sınırına çarpmadan tüm değişiklikleri okumasını sağlamalı; yerel `git merge` sırasında aktif bağlı worktree (`wt_for_branch`) varsa onun `.harness/state/<target_slug>` dizini ana çalışma alanına göre öncelikli olmalı ve dal adı yeniden kullanımında ata olmayan `track.json` `recordedHeadOid` yok sayılmalıdır (Task 2 ve Task 3 testleriyle sabitlenir).
5. **`.harness-ignore` çalışma alanlarında Swarm kancasının pasif kalması:** `.harness-ignore` bulunan bir çalışma alanında `pre-subagent-guard.sh` `swarm` aracını engellememeli (`allow`), `.harness-ignore` yokken ise her `swarm` `action` değerini (`status`, `models`, `title`, `add`, `kill`, `model`) tam Türkçe hata metniyle `deny` etmelidir (Task 1 testleriyle sabitlenir).

---

### Task 1: Swarm Tasfiyesi ve Fiziksel `deny` Kancası

**Files:**
- Modify: `scripts/lib/harness_core.py`
- Modify: `sidecars/harness-daemon/daemon.py`
- Modify: `scripts/stamp-gate.sh`
- Modify: `tests/test-subagent-and-stop-hooks.sh`
- Modify: `tests/test-edit-and-session-hooks.sh`
- Modify: `tests/test-command-hooks.sh`
- Modify: `tests/test-stamp-and-common.sh`
- Modify: `tests/test-sidecar-daemon.sh`
- Modify: `tests/test-utilities.sh`

**Interfaces:**
- Consumes: Existing `is_harness_ignored(workspace: Path) -> bool`, `evaluate_pre_subagent(workspace: Path, hook_input: dict[str, Any]) -> dict[str, Any]`, `build_session_start_payload(...) -> dict[str, Any]`, `evaluate_stop_gate(workspace: Path, hook_input: dict[str, Any]) -> dict[str, Any]`.
- Produces:
  - Constant `SWARM_UNSUPPORTED_REASON = "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` in `scripts/lib/harness_core.py`.
  - Helper `_has_explicit_swarm_slash_command(text: str) -> bool` retained for `SessionStart` `/swarm` warning injection (`"[SWARM UNSUPPORTED] Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."`).
  - `evaluate_pre_subagent`: when `tool_name == "swarm"` (and not `is_harness_ignored(workspace)`), returns `{"decision": "deny", "reason": SWARM_UNSUPPORTED_REASON}`.
  - Complete removal of `swarm-coordinator` and `swarm-quota` CLI subcommands, coordinator shell/edit/subagent guards, `Stop(ERROR)` quota pause, `swarm_install_advisory` doctor check, and `daemon.py` `/event/swarm-quota-wait` + quota resume threads.

- [ ] **Step 1: Write failing tests for Swarm hard-deny, `.harness-ignore` passthrough, `SessionStart` `/swarm` notice, and removed `swarm-*` subcommands**

Update `tests/test-subagent-and-stop-hooks.sh`, `tests/test-edit-and-session-hooks.sh`, `tests/test-stamp-and-common.sh`, `tests/test-command-hooks.sh`, `tests/test-sidecar-daemon.sh`, and `tests/test-utilities.sh`:
- Replace legacy Swarm brief-enrichment, coordinator-only, and quota-wait tests with:
  - `test_swarm_tool_unconditionally_denied_and_respects_harness_ignore` in `tests/test-subagent-and-stop-hooks.sh` asserting `decision == "deny"` and `reason == "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` across `action` in `add`, `title`, `status`, `models`, `model`, `kill`, and `decision == "allow"` when `.harness-ignore` exists.
  - `test_stop_gate_ignores_error_termination_without_quota_state` in `tests/test-subagent-and-stop-hooks.sh` asserting `{}` and zero `.harness/state/swarm` directory creation on `terminationReason: "ERROR"`.
  - `test_session_start_emits_swarm_unsupported_on_slash_swarm` in `tests/test-edit-and-session-hooks.sh` asserting `[SWARM UNSUPPORTED] Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor.` when `lastUserInput` contains `/swarm`, and asserting absence of `Swarm Worker Mode` / `SWARM COORDINATOR MODE` / `SWARM QUOTA WAIT` lines.
  - Assert `stamp-gate.sh swarm-coordinator status` and `stamp-gate.sh swarm-quota status` exit non-zero (`1`) in `tests/test-stamp-and-common.sh`.
  - Remove `test_harness_doctor_project_install_emits_swarm_advisory_info` (replace with assertion that `swarm_install_advisory` is never emitted) in `tests/test-utilities.sh`.
  - Remove Swarm coordinator shell/edit/daemon-quota tests from `tests/test-command-hooks.sh` and `tests/test-sidecar-daemon.sh`, adding daemon parity check for `toolCall.name == "swarm"` returning exact `SWARM_UNSUPPORTED_REASON`.

- [ ] **Step 2: Run affected test suites to verify RED failure**

Run: `./scripts/run-quiet.sh task1-red -- bash tests/test-subagent-and-stop-hooks.sh`
Expected: FAIL (legacy `evaluate_pre_swarm` still allows `swarm` actions instead of returning `deny`).

- [ ] **Step 3: Remove Swarm stack and implement hard-deny in `scripts/lib/harness_core.py`, `sidecars/harness-daemon/daemon.py`, and `scripts/stamp-gate.sh`**

- In `scripts/lib/harness_core.py`:
  - Define `SWARM_UNSUPPORTED_REASON = "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."`.
  - Delete `get_swarm_state_dir`, `_existing_swarm_state_dir`, `SWARM_WORKER_CONTRACT_HEADER`, `SWARM_INTEGRATOR_ROLE_RE`, `SWARM_INTEGRATOR_CONTRACT_HEADER`, `SWARM_BRANCH_GUARD_HEADER`, `SWARM_SYSTEM_ROLE_RE`, `SWARM_QUOTA_ERROR_RE`, `SWARM_QUOTA_STDOUT_ERROR_RE`, `DEFAULT_SWARM_*`, `COORDINATOR_*`, all `*_swarm_coordinator*`, `*_coordinator_*`, `*_swarm_quota*`, `is_quota_exhausted_error`, `classify_quota_window`, `parse_quota_reset_epoch`, and `evaluate_pre_swarm`.
  - In `evaluate_pre_subagent`: return `{"decision": "deny", "reason": SWARM_UNSUPPORTED_REASON}` when `tool_name == "swarm"`, and remove the `is_active_swarm_coordinator` block.
  - Remove `is_active_swarm_coordinator` blocks from `evaluate_pre_edit` and `evaluate_pre_command`.
  - Simplify `evaluate_stop_gate(workspace: Path, hook_input: dict[str, Any]) -> dict[str, Any]` by removing `on_swarm_quota_wait` and the `term_reason == "ERROR"` Swarm quota pause block.
  - In `run_doctor_checks`: remove the `swarm_install_advisory` check entry.
  - In `build_session_start_payload`: remove the `Swarm Worker Mode` protocol bullet, `SWARM COORDINATOR MODE`, and `SWARM QUOTA WAIT ACTIVE` blocks; if `_has_explicit_swarm_slash_command(str(hook_input.get("lastUserInput") or ""))`, append `f"[SWARM UNSUPPORTED] {SWARM_UNSUPPORTED_REASON} Standart Faz 2 (jev_classify) iş akışı üzerinden ilerleyin."`.
  - In `main()`: remove `swarm-coordinator` and `swarm-quota` subparsers and handlers.
- In `sidecars/harness-daemon/daemon.py`:
  - Remove `self._quota_resume_inflight`, `has_active_swarm_quota_wait` checks in `_load_registry` and watcher TTL eviction, `active_quota_wait_count`, `notify_swarm_quota_wait`, `_run_swarm_quota_resume`, watcher quota probing/thread spawning, `on_swarm_quota_wait` kwarg on `evaluate_stop_gate`, and the `/event/swarm-quota-wait` HTTP endpoint.
- In `scripts/stamp-gate.sh`:
  - Remove `swarm-coordinator` and `swarm-quota` from `usage()`, delete `cmd_swarm_coordinator` and `cmd_swarm_quota`, and remove their `case` branches.

- [ ] **Step 4: Run test suites to verify GREEN**

Run:
```bash
./scripts/run-quiet.sh task1-subagent -- bash tests/test-subagent-and-stop-hooks.sh
./scripts/run-quiet.sh task1-edit -- bash tests/test-edit-and-session-hooks.sh
./scripts/run-quiet.sh task1-cmd -- bash tests/test-command-hooks.sh
./scripts/run-quiet.sh task1-stamp -- bash tests/test-stamp-and-common.sh
./scripts/run-quiet.sh task1-daemon -- bash tests/test-sidecar-daemon.sh
./scripts/run-quiet.sh task1-utils -- bash tests/test-utilities.sh
```
Expected: All 6 suites PASS.

- [ ] **Step 5: Commit Task 1**

```bash
git add scripts/lib/harness_core.py sidecars/harness-daemon/daemon.py scripts/stamp-gate.sh \
  tests/test-subagent-and-stop-hooks.sh tests/test-edit-and-session-hooks.sh \
  tests/test-command-hooks.sh tests/test-stamp-and-common.sh \
  tests/test-sidecar-daemon.sh tests/test-utilities.sh
git commit -m "refactor(swarm): remove swarm stack and enforce physical swarm hard-deny"
```

---

### Task 2: Birleşik Pre-PR Motoru (`pr-review-pass.json`), 2 Turlu Devre Kesici (`exit 43`) ve `track.json` CLI Katmanı

**Files:**
- Modify: `scripts/lib/harness_core.py`
- Modify: `scripts/stamp-gate.sh`
- Modify: `tests/test-stamp-and-common.sh`

**Interfaces:**
- Consumes: `compute_code_tree_sha(workspace: Path, ref: str = "HEAD") -> str`, `get_state_dir(workspace: Path) -> Path`, `requires_tdd_stamp(workspace: Path, diff_files: Optional[list[str]] = None) -> tuple[bool, list[str]]`, `_resolve_base_branch(workspace: Path) -> str`.
- Produces in `scripts/lib/harness_core.py`:
  - Constants:
    - `REVIEW_CIRCUIT_BREAKER_EXIT = 43`
    - `MAX_PRE_PR_REVIEW_ROUNDS = 2`
    - `MAX_PRE_PR_CONSECUTIVE_ERRORS = 3`
    - `PROTECTED_HARNESS_STATE_FILES = frozenset(("pr-review-pass.json", "pre-pr-review.json", "track.json", "ui-pass.json", "pr-audit-pending.json"))`
    - `VALID_TRACK_CLASSES = frozenset(("quick_fix", "bug_investigation", "small_change", "full_project", "pr_review", "entropy_sweep"))`
    - `VALID_PR_REVIEW_PROVIDERS = frozenset(("claude-cli", "agy-cli", "manual"))`
    - `REVIEW_PROFILES["pre-pr"] = {"claudeModel": "opus", "claudeEffort": "high", "agyClaudeModel": "claude-opus-5-5-high", "agyDefaultModel": "gemini-4-carbon-high", "stateFile": "pre-pr-review.json", "reportFile": "pre-pr-review.md"}`
  - Functions:
    - `track_register(workspace: Path, track_class: str, confidence: Optional[float] = None) -> tuple[bool, str, int]` (writes `.harness/state/<slug>/track.json` with `track`, `confidence`, `branch`, `recordedHeadOid`, `timestamp`)
    - `get_branch_track(workspace: Path, state_dir: Optional[Path] = None, target_ref: str = "HEAD") -> str` (returns validated `track` string from `track.json` only when `recordedHeadOid` is `"UNBORN"` or an ancestor of `target_ref` via `git merge-base --is-ancestor`, else `""`)
    - `reset_pre_pr_rounds(workspace: Path) -> dict[str, Any]` (resets `completedRounds=0`, `consecutiveErrors=0`, `circuitBreakerTripped=False`, `latestVerdict=""`, `allowedFiles=[]`, `rounds=[]` in `pre-pr-review.json`)
    - `pr_review_stamp_register(workspace: Path, verdict: str, critical: int, important: int, provider: str, model: str, effort: str = "", plan: str = "", allowed_files: Optional[list[str]] = None, round_num: int = 1, circuit_breaker_override: bool = False, override_reason: str = "") -> tuple[bool, str, int]` (writes `pr-review-pass.json`; rejects `PASS` if `critical != 0 or important != 0` or `codeTreeSha == "UNBORN"`; when `provider == "manual"` and `verdict == "PASS"`, requires `circuit_breaker_override=True` and non-empty `override_reason`; clears `circuitBreakerTripped` and `consecutiveErrors` in `pre-pr-review.json` when writing `PASS`)
    - Extended `run_external_review(workspace: Path, kind: str, provider: str = "claude", model: str = "", effort: str = "", targets: Optional[list[str]] = None, auto_stamp: bool = False, plan: str = "", allowed_files: Optional[list[str]] = None, reset_rounds: bool = False) -> tuple[dict[str, Any], int]`
- Produces in `scripts/stamp-gate.sh`:
  - `stamp-gate.sh track --class <class> [--confidence <0.0-1.0>] [--workspace <dir>]`
  - `stamp-gate.sh quick-fix [--confidence <0.0-1.0>] [--workspace <dir>]`
  - `stamp-gate.sh pr-review --verdict PASS|FAIL --critical <n> --important <n> --provider <p> --model <m> [--effort <e>] [--plan <path>] [--allow-file <path> ...] [--circuit-breaker-override --reason <text>] [--workspace <dir>]` and `stamp-gate.sh pr-review --reset-rounds [--workspace <dir>]`
  - Extended `stamp-gate.sh review --kind spec-plan|pre-pr|tdd ... [--plan <path>] [--allow-file <path> ...] [--reset-rounds] [--auto-stamp]` preserving exit codes `0`, `42`, `43`, `1`.

- [ ] **Step 1: Write failing unit/CLI tests in `tests/test-stamp-and-common.sh`**

Add tests to `tests/test-stamp-and-common.sh` covering all Spec Section 5.1/5.2 contracts and Review Focus #1, #2 & #4:
- `test_track_and_quick_fix_stamp_registration`: `stamp-gate.sh quick-fix --confidence 0.95` and `stamp-gate.sh track --class small_change` write valid `track.json`; invalid `--class bogus` exits `1`; non-ancestor `recordedHeadOid` on reused branch slug causes `get_branch_track` to ignore stale `track.json`.
- `test_pr_review_stamp_validation_and_override`: `stamp-gate.sh pr-review --verdict PASS --critical 0 --important 0 --provider claude-cli --model opus --plan docs/p.md --allow-file src/a.py` writes `pr-review-pass.json` bound to `codeTreeSha`; `--verdict PASS --important 1` fails closed (`exit 1`); `--provider manual --verdict PASS` without `--circuit-breaker-override --reason "..."` fails closed (`exit 1`); with `--circuit-breaker-override --reason "approved"` writes `pr-review-pass.json` and clears `circuitBreakerTripped`.
- `test_unified_pre_pr_two_round_circuit_breaker_and_non_burning_errors`:
  - Using mock `HARNESS_CLAUDE_BIN` / `HARNESS_AGY_BIN`:
    1. `exit 42` (`claude` missing or nonzero exit) and malformed output without `VERDICT_JSON` (`status == "invalid_verdict_output"`, `exit 1`) leave `completedRounds == 0` while incrementing `consecutiveErrors`, and the 3rd consecutive error trips `exit 43` (`circuit_breaker_tripped`).
    2. Dirty working tree exits `1` without invoking CLI, does not auto-stamp `pr-review-pass.json`, and does not increment `completedRounds`.
    3. Clean Round 1 `FAIL` (`{"verdict":"FAIL","criticalCount":0,"importantCount":2,"summary":"r1 issues"}`) materializes `.harness/state/<slug>/pre-pr-diff.patch` before running CLI, exits `0`, writes `pre-pr-review-round-1.md`, sets `completedRounds == 1`, `consecutiveErrors == 0`, `circuitBreakerTripped == false`, and records `--plan` / `--allow-file`.
    4. Re-running `--kind pre-pr` on the **exact same `codeTreeSha`** (no fix commit yet) exits `1` and keeps `completedRounds == 1`.
    5. After committing a fix (`SHA_2`) and passing `--allow-file tests/new_test.py`, Round 2 materializes `.harness/state/<slug>/pre-pr-fix-diff.patch`, receives Regression-Only instructions pointing to `pre-pr-review-round-1.md` and `pre-pr-fix-diff.patch`, **unions** `allowedFiles` (`src/a.py` + `tests/new_test.py`), and when Round 2 returns `FAIL`, exits **`43`** with `status == "circuit_breaker_tripped"` and `circuitBreakerTripped == true`.
    6. Attempting Round 3 immediately exits **`43`** without invoking `HARNESS_CLAUDE_BIN`.
    7. `--reset-rounds` resets `completedRounds == 0`; verify (a) Round 1 `PASS` -> new commit (`SHA_3`) automatically starts a fresh Round 1 cycle (`completedRounds` resets to `0` -> `1`) instead of regression mode, (b) `git commit --amend` on the same `mergeBaseOid` after Round 1 `FAIL` does NOT reset `completedRounds` and advances to Round 2 Regression Mode (and re-running on identical `codeTreeSha` after Round 2 `PASS` returns cached `PASS` without tripping `exit 43`), and (c) genuine upstream rebase (`mergeBaseOid` change) resets at most once (`rebaseResets == 1`) to Round 1 Full Mode.

- [ ] **Step 2: Run `tests/test-stamp-and-common.sh` to verify RED failure**

Run: `./scripts/run-quiet.sh task2-red -- bash tests/test-stamp-and-common.sh`
Expected: FAIL (`unknown subcommand: quick-fix` / `Unknown review kind 'pre-pr'`).

- [ ] **Step 3: Implement `track`, `pr-review`, and 2-round `pre-pr` review engine in `scripts/lib/harness_core.py` and `scripts/stamp-gate.sh`**

- Update `_extract_verdict_json(output_text)` to accept `criticalCount`/`importantCount` (preferring them when present, falling back to `criticalGaps`/`importantGaps`) and normalize both pairs on the returned dict.
- Implement `_build_pre_pr_review_prompt(workspace, round_num, targets, plan, allowed_files, diff_patch_path, round1_report_path, fix_diff_patch_path)`:
  - Before invoking CLI, write `git diff --name-status <mergeBase>..HEAD` + `git diff <mergeBase>..HEAD` to `.harness/state/<slug>/pre-pr-diff.patch` (and in Round 2 also `git diff --name-status <round1Head>..HEAD` + `git diff <round1Head>..HEAD` to `.harness/state/<slug>/pre-pr-fix-diff.patch`) so read-only `--tools Read,Grep,Glob` reviewers can `Read` full hunks and deleted files without hitting `agy --print=` `ARG_MAX`.
  - Round 1 (`mode="full"`): instructs reviewer to `Read` `pre-pr-diff.patch` and changed workspace files across (1) Intent, `allowedFiles` scope lock & Rule of Three, (2) Domain Canon & Clean Architecture + English `REMEDIATION:` + End-of-doc Glossary (explicitly excluding Walkthrough since Walkthrough is generated post-freeze), (3) 7-Surface Security, and (4) TDD Behavioral Rigor (when `requires_tdd_stamp(workspace)[0]` is True; `N/A` on docs-only diffs). Ends with `VERDICT_JSON: {"verdict":"PASS"|"FAIL","criticalCount":<int>,"importantCount":<int>,"summary":"<one sentence>"}`.
  - Round 2 (`mode="regression"`): instructs reviewer to `Read` `pre-pr-review-round-1.md` and `pre-pr-fix-diff.patch` (plus `pre-pr-diff.patch` if context is needed), restricting evaluation strictly to Round 1 blocking finding closure and new Critical/Important regressions introduced by the fix diff.
- Enforce pre-flight and lifecycle guards in `run_external_review` when `kind == "pre-pr"`:
  - If `reset_rounds` is True, reset round state before evaluation.
  - Lifecycle cycle check on existing `pre-pr-review.json`:
    - If `latestVerdict == "PASS"` and `rounds` is non-empty and `pre_sha != rounds[-1]["codeTreeSha"]`, automatically start a fresh 2-round cycle (`completedRounds = 0`, `circuitBreakerTripped = False`, `rounds = []`, keeping inherited `plan`/`allowedFiles` unioned with new args).
    - If `completedRounds == 1` (`latestVerdict == "FAIL"`) and `mergeBaseOid` genuinely changed (`merge_base_oid != recorded_mb`) with `rebaseResets < 1`, reset once to Round 1 Full Mode (`completedRounds = 0`, `rebaseResets = 1`, `rounds = []`); `git commit --amend` on the same `mergeBaseOid` advances to Round 2 Regression Mode.
  - Check breaker: if `circuitBreakerTripped` or `completedRounds >= MAX_PRE_PR_REVIEW_ROUNDS` or `consecutiveErrors >= MAX_PRE_PR_CONSECUTIVE_ERRORS`, return `({"status": "circuit_breaker_tripped", ...}, REVIEW_CIRCUIT_BREAKER_EXIT)` immediately before invoking `claude` or `agy`.
  - Reject dirty working tree (`_has_dirty_code_working_tree(workspace)`) before burning a `pre-pr` round (`exit 1`), and if `completedRounds == 1` with `pre_sha == rounds[0]["codeTreeSha"]`, return `exit 1` instructing to commit batch fixes before Round 2.
  - Union `allowedFiles` across rounds (`sorted(set(prev_allowed) | set(clean_allowed))`) and inherit `plan` if omitted in Round 2.
  - On `claude_unavailable` (`42`), `agy_error` (`1`), or `parsed_verdict is None` (`status: "invalid_verdict_output"`, `1`), increment `consecutiveErrors` in `pre-pr-review.json` without incrementing `completedRounds`; if `consecutiveErrors >= MAX_PRE_PR_CONSECUTIVE_ERRORS`, set `circuitBreakerTripped = True` and return exit `43` (except return `42` on the first `claude_unavailable` if `consecutiveErrors < 3` so the 30s `agy` fallback still runs!).
  - Only append a round, reset `consecutiveErrors = 0`, and increment `completedRounds` when `parsed_verdict is not None` and `not stale_during_review` and `not dirty_working_tree`.
  - When Round 2 completes with `verdict == "FAIL"`, set `circuitBreakerTripped = True` in `pre-pr-review.json` and return exit code `43`.
- Wire `track-register`, `pr-review-stamp`, `pr-review-reset`, and extended `external-review` subparsers in `harness_core.py:main()` and corresponding `cmd_track`, `cmd_quick_fix`, `cmd_pr_review`, and `cmd_review` flags in `scripts/stamp-gate.sh`.

- [ ] **Step 4: Run `tests/test-stamp-and-common.sh` to verify GREEN**

Run: `./scripts/run-quiet.sh task2-green -- bash tests/test-stamp-and-common.sh`
Expected: PASS.

- [ ] **Step 5: Commit Task 2**

```bash
git add scripts/lib/harness_core.py scripts/stamp-gate.sh tests/test-stamp-and-common.sh
git commit -m "feat(pre-pr): add unified pre-pr review engine, 2-round circuit breaker, and track stamps"
```

---

### Task 3: PR / Yerel Merge Kancaları, Tamper-Proof `force_ask` Koruması ve Daemon `tree-state` Entegrasyonu

**Files:**
- Modify: `scripts/lib/harness_core.py`
- Modify: `sidecars/harness-daemon/daemon.py`
- Modify: `tests/test-command-hooks.sh`
- Modify: `tests/test-edit-and-session-hooks.sh`
- Modify: `tests/test-sidecar-daemon.sh`
- Modify: `tests/test-plugin-bundle.sh`

**Interfaces:**
- Consumes from Task 2: `PROTECTED_HARNESS_STATE_FILES`, `get_branch_track(workspace: Path, state_dir: Optional[Path] = None, target_ref: str = "HEAD") -> str`, `pr-review-pass.json`, `pre-pr-review.json`, `track.json`.
- Produces:
  - Updated `evaluate_pre_edit`: denies direct `write_file` / `edit_file` targeting `.harness/state/**/<file>` where `<file>` is in `PROTECTED_HARNESS_STATE_FILES`.
  - Updated `verify_pr_stamps(workspace: Path, diff_files: Optional[list[str]] = None, config_dir: Optional[Path] = None, tdd_diff_files: Optional[list[str]] = None) -> tuple[bool, str]`:
    - Returns `(True, "")` when `get_branch_track(workspace) == "quick_fix"`.
    - Otherwise verifies `pr-review-pass.json` (`verdict == "PASS"`, `criticalCount == 0`, `importantCount == 0`, `codeTreeSha == current_sha`) + conditional `ui-pass.json` (`canon-pass.json`, `security-pass.json`, `tdd-pass.json` removed from gate).
  - Updated `evaluate_pre_command`:
    - `force_ask` guard on `stamp-gate.sh` or `harness_core.py` invocations with `pr-review` / `pr-review-stamp` (`--verdict PASS`), `--reset-rounds`, `--circuit-breaker-override`, or `pr-review-reset`, AND on shell deletion/move (`rm`, `unlink`, `mv`) or output redirection targeting `.harness/state` / `PROTECTED_HARNESS_STATE_FILES`.
    - `force_ask` guard on `stamp-gate.sh quick-fix` / `track --class quick_fix` / `harness_core.py track-register --class quick_fix` when (1) existing `track.json` has a non-`quick_fix` track, (2) `pre-pr-review.json` already exists, or (3) `<base>..HEAD` or `git status --porcelain` has `docs/superpowers/specs/*` or `docs/superpowers/plans/*` changes.
    - Updated `gh pr create` and remote-less local `git merge` into `main`/`master` using `pr-review-pass.json` (`allowedFiles` read from `pr-review-pass.json`) and `track.json == "quick_fix"` full Pre-PR + Walkthrough exemption (on local `git merge`, when active linked worktree `wt_for_branch` exists, `wt_for_branch/.harness/state/<target_slug>` takes strict precedence over `seg_ws/.harness/state/<target_slug>`).
  - Updated `compute_tree_and_stamp_state`, `build_session_start_payload`, and `daemon.py` `state_mtimes` (removing `canonStamp*`, `securityStamp*`, `tddStamp*` from `tree-state.json`, `SessionStart` stale notices, and `state_mtimes`; adding `prReviewStampStatus`, `prReviewStampValid`, `prReviewStampSha`, `track`, `prePrCircuitBreakerTripped`).

- [ ] **Step 1: Write failing hook and daemon tests in `tests/test-command-hooks.sh`, `tests/test-edit-and-session-hooks.sh`, and `tests/test-sidecar-daemon.sh`**

Update existing PR/merge stamp tests and add new tests covering Review Focus #3 & #4:
- In `tests/test-command-hooks.sh`:
  - Update existing `gh pr create` and local `git merge` tests from `canon-pass` + `security-pass` + `tdd-pass` to `pr-review-pass.json` (+ conditional `ui-pass.json`).
  - Add `test_quick_fix_track_exempts_pr_stamps_and_walkthrough_on_pr_and_local_merge` (including linked worktree local merge and UI repo without `ui-pass.json`, while verifying dirty working tree and `main` branch are still denied and edited `.md` docs still require Technical Glossary).
  - Add `test_circuit_breaker_and_late_quick_fix_force_ask_guards` verifying `decision == "force_ask"` for manual `stamp-gate.sh pr-review --verdict PASS ...`, `--reset-rounds`, `--circuit-breaker-override`, direct `python3 scripts/lib/harness_core.py pr-review-reset`, `rm .harness/state/.../pre-pr-review.json`, and `stamp-gate.sh quick-fix` when a non-`quick_fix` `track.json`, a Spec/Plan file, or `pre-pr-review.json` exists on the branch (and `decision == "allow"` on a clean `quick_fix` branch).
- In `tests/test-edit-and-session-hooks.sh` and `tests/test-sidecar-daemon.sh`:
  - Add direct-edit tamper check in `tests/test-edit-and-session-hooks.sh` verifying `write_file` to `.harness/state/feat-x/pr-review-pass.json` or `track.json` returns `decision == "deny"` while `.harness/logs/last.log` remains `allow`.
  - Update stale-stamp `SessionStart` and daemon `tree-state.json` tests to assert `prReviewStampStatus` (`fresh` -> `stale` after code commit, untouched after Walkthrough commit), `track` propagation, suppression of stale notices when `track == "quick_fix"`, and `[PRE-PR CIRCUIT BREAKER]` notice when `circuitBreakerTripped == true`.
- In `tests/test-plugin-bundle.sh`:
  - Update the stamp step inside `test_end_to_end_simulated_feature_lifecycle` to use `pr-review-pass.json` (`stamp-gate.sh review --kind pre-pr --auto-stamp`) so all 9 suites remain green at the end of Task 3.

- [ ] **Step 2: Run affected suites to verify RED failure**

Run: `./scripts/run-quiet.sh task3-red -- bash tests/test-command-hooks.sh`
Expected: FAIL (`verify_pr_stamps` still requires `canon-pass.json` and `security-pass.json`).

- [ ] **Step 3: Implement updated `verify_pr_stamps`, `evaluate_pre_command`, `compute_tree_and_stamp_state`, `build_session_start_payload`, and `daemon.py` `state_mtimes`**

- Update `verify_pr_stamps` in `scripts/lib/harness_core.py` to check `get_branch_track(workspace) == "quick_fix"` first, then validate `pr-review-pass.json` (`verdict == "PASS"`, `_is_zero_int(criticalCount)`, `_is_zero_int(importantCount)`, `codeTreeSha == current_sha`) and conditional `ui-pass.json`.
- Add helper `_check_stamp_gate_manipulation_guard(seg: list[str], seg_ws: Path) -> Optional[dict[str, Any]]` called inside `evaluate_pre_command` for every command segment (matching `stamp-gate.sh` and `harness_core.py` invocations, including via `bash`/`sh`/`python3` wrappers) to return `{"decision": "force_ask", "reason": ...}` on `--reset-rounds`, `--circuit-breaker-override`, `pr-review-reset`, or late `quick_fix` registration when Spec/Plan files exist in branch diff/status or `pre-pr-review.json` exists. Note: accumulate `force_ask` across segments so a later `deny` segment still takes precedence over an earlier `force_ask`!
- Update local `git merge` and `gh pr create` inside `evaluate_pre_command` to resolve `track.json` and `pr-review-pass.json` (checking both `seg_ws` and `wt_for_branch` on local merge), enforce `allowedFiles` from `pr-review-pass.json`, and bypass Walkthrough + stamp checks when `track == "quick_fix"`.
- Update `compute_tree_and_stamp_state`, `build_session_start_payload`, and `sidecars/harness-daemon/daemon.py` (`state_mtimes` watching `pr-review-pass.json`, `pre-pr-review.json`, `track.json`, `ui-pass.json`, `pr-audit-pending.json`).

- [ ] **Step 4: Run test suites to verify GREEN**

Run:
```bash
./scripts/run-quiet.sh task3-cmd -- bash tests/test-command-hooks.sh
./scripts/run-quiet.sh task3-edit -- bash tests/test-edit-and-session-hooks.sh
./scripts/run-quiet.sh task3-daemon -- bash tests/test-sidecar-daemon.sh
./scripts/run-quiet.sh task3-bundle -- bash tests/test-plugin-bundle.sh
```
Expected: All 4 suites PASS.

- [ ] **Step 5: Commit Task 3**

```bash
git add scripts/lib/harness_core.py sidecars/harness-daemon/daemon.py \
  tests/test-command-hooks.sh tests/test-edit-and-session-hooks.sh \
  tests/test-sidecar-daemon.sh tests/test-plugin-bundle.sh
git commit -m "feat(hooks,daemon): wire pr-review-pass gate, quick_fix exemption, and force_ask breaker guards"
```

---

### Task 4: Kurallar, Skill'ler, Uzman Ajanlar, Şablonlar, Dokümantasyon ve Tam Paket Doğrulaması

**Files:**
- Modify: `rules/AGENTS.md`
- Modify: `skills/harness-orchestrator/SKILL.md`
- Modify: `skills/pre-pr-readiness/SKILL.md`
- Modify: `skills/pre-pr-readiness/templates/walkthrough-template.md`
- Modify: `skills/review-pr/SKILL.md`
- Modify: `skills/domain-canon/SKILL.md`
- Modify: `agents/canon-auditor.md`
- Modify: `agents/security-reviewer.md`
- Modify: `agents/pr-auditor.md`
- Modify: `README.md`
- Modify: `tests/test-rules-and-agents.sh`
- Modify: `tests/test-plugin-bundle.sh`

**Interfaces:**
- Consumes from Tasks 1–3: `SWARM_UNSUPPORTED_REASON`, `stamp-gate.sh quick-fix` / `track`, `stamp-gate.sh review --kind pre-pr --auto-stamp` (`exit 42` + `exit 43`), `pr-review-pass.json`, `verify-pr-stamps`, single-pass `stop-gate.sh` -> `review-pr`.
- Produces: Synchronized contracts across `AGENTS.md` (`< 8192` bytes), skills, `pr-auditor.md` (`quick_fix` Walkthrough exemption in Dimension 7), `README.md`, and 100% green `tests/run-all.sh` across all 9 test suites (`54` core bundle files preserved).

- [ ] **Step 1: Update contract assertions and E2E lifecycle test in `tests/test-rules-and-agents.sh` and `tests/test-plugin-bundle.sh` (RED)**

- In `tests/test-rules-and-agents.sh`:
  - Replace Swarm Coordinator/Worker/Quota token assertions on `rules/AGENTS.md` with assertions for `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."`, `"pr-review-pass.json"`, `"--kind spec-plan|pre-pr"`, `"quick-fix"`, `"exit 43"`, and `"gemini-4-carbon-high"` (keeping `< 8192` byte check and all `canon-auditor.md`, `security-reviewer.md`, `pr-auditor.md` frontmatter/dimension checks, plus asserting `pr-auditor.md` documents `quick_fix` Walkthrough exemption).
- In `tests/test-plugin-bundle.sh`:
  - Replace Swarm integration branch assertions on `pre-pr-readiness/SKILL.md` with assertions for post-freeze Walkthrough ordering (`pr-review-pass.json` before Walkthrough commit), 2-round circuit breaker (`exit 43`), and `quick_fix` exemption (`track.json`).
  - Update `test_end_to_end_simulated_feature_lifecycle` to test the real new lifecycle: `stamp-gate.sh review --kind pre-pr --auto-stamp` (with mock `HARNESS_CLAUDE_BIN`) -> post-freeze Walkthrough commit (`codeTreeSha` unchanged!) -> `gh pr create` -> `stop-gate.sh` holds session -> `pr-auditor` dispatch -> `clear-pr-audit` -> clean exit, PLUS a `swarm` call denial check!

- [ ] **Step 2: Run `tests/test-rules-and-agents.sh` and `tests/test-plugin-bundle.sh` to verify RED failure**

Run: `./scripts/run-quiet.sh task4-red -- bash tests/test-rules-and-agents.sh`
Expected: FAIL (`AGENTS.md` still has old Section 10/11 text).

- [ ] **Step 3: Update `rules/AGENTS.md`, skills, `agents/pr-auditor.md`, and `README.md`**

- `rules/AGENTS.md` (verify `wc -c < rules/AGENTS.md` is strictly `< 8192`):
  - In Section 1: note `stamp-gate.sh quick-fix` on `quick_fix` classification (`track.json` exempts Pre-PR review & Walkthrough).
  - In Section 10: document unified Pre-PR pipeline: (1) `run-quiet.sh` tests; (2) conditional `stamp-gate.sh ui` (`ui-pass.json`); (3) `stamp-gate.sh review --kind pre-pr --auto-stamp` (`claude -p` `opus`/`high`, `exit 42` -> 30s `schedule` -> `agy -p` `claude-opus-5-5-high`/`gemini-4-carbon-high`, max 2 rounds with Round 1 batch fix -> Round 2 regression-only -> `exit 43` circuit breaker stop & ask user) producing `pr-review-pass.json`; (4) post-freeze `docs/parking-lot.md` cleanup + `docs/walkthroughs/YYYY-MM-DD-<topic>.md` commit; (5) `stamp-gate.sh verify-pr-stamps` + clean `git status` -> `gh pr create`; (6) automatic **single-pass** Post-PR `review-pr` (`pr-auditor` + `clear-pr-audit`). Keep `canon-auditor` and `security-reviewer` documented in Section 7 as on-demand subagents.
  - Replace Section 11 with Swarm Hard-Deny Policy: `/swarm` and `swarm` tool calls are unsupported and physically blocked with `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."`; all tasks execute through Section 1 (`jev_classify`).
- `skills/pre-pr-readiness/SKILL.md`: rewrite steps into the exact post-freeze order (Step 0 `quick_fix` exemption check, Step 1 silent build/test, Step 2 conditional `stamp-gate.sh ui`, Step 3 unified 2-round `stamp-gate.sh review --kind pre-pr --auto-stamp` with batch fix & `exit 43` breaker, Step 4 `docs/parking-lot.md` resolved-item cleanup + `docs/walkthroughs/*.md` creation & commit, Step 5 `verify-pr-stamps` & `gh pr create`); remove Swarm rule box; preserve `## Teknik Terimler Sözlüğü` if present or valid frontmatter `< 24000` bytes.
- `skills/harness-orchestrator/SKILL.md`: update route matrix (`quick_fix` uses `stamp-gate.sh quick-fix` and skips Pre-PR/Walkthrough, running automatic single-pass Post-PR `pr-auditor`), lifecycle completion section, external review section (`spec-plan` + 2-round `pre-pr`), and replace Section 8 Swarm orchestration with the Swarm unsupported rule.
- `skills/review-pr/SKILL.md`, `agents/pr-auditor.md`, `agents/canon-auditor.md`, `agents/security-reviewer.md`, `skills/pre-pr-readiness/templates/walkthrough-template.md`:
  - Document single-pass Post-PR rule (at most 1 remediation commit + `git push` after `clear-pr-audit`, never re-entering a review loop) and `track.json == "quick_fix"` Dimension 7 Walkthrough `N/A (quick_fix exempt)` rule in `review-pr/SKILL.md` and `agents/pr-auditor.md`.
  - Update `agents/canon-auditor.md` and `agents/security-reviewer.md` intro/gate descriptions to state they operate as **on-demand specialist subagents** (preserving all rubric/surface contract tokens and exact 6-field YAML frontmatter).
  - Update `skills/pre-pr-readiness/templates/walkthrough-template.md` verification checklist to reference `pr-review-pass.json` (`stamp-gate.sh review --kind pre-pr --auto-stamp`) instead of mandatory `canon-pass.json` / `security-pass.json`.
- `skills/domain-canon/SKILL.md` & `README.md`: align Pre-PR unified gate, `quick_fix` exemption, on-demand specialist agents, and Swarm unsupported policy (preserving `README.md` Mermaid diagrams and `## Teknik Terimler Sözlüğü`).

- [ ] **Step 4: Run full 9-suite test runner to verify 100% GREEN**

Run: `./scripts/run-quiet.sh full-suite -- bash tests/run-all.sh`
Expected: `Overall Result: 9 passed, 0 failed, 9 total` (exit `0`).

- [ ] **Step 5: Commit Task 4**

```bash
git add rules/AGENTS.md skills/harness-orchestrator/SKILL.md skills/pre-pr-readiness/SKILL.md \
  skills/pre-pr-readiness/templates/walkthrough-template.md \
  skills/review-pr/SKILL.md skills/domain-canon/SKILL.md \
  agents/canon-auditor.md agents/security-reviewer.md agents/pr-auditor.md README.md \
  tests/test-rules-and-agents.sh tests/test-plugin-bundle.sh
git commit -m "docs(rules,skills): align unified pre-pr gate, quick_fix exemption, and swarm hard-deny"
```

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **`pr-review-pass.json`** | Canon, Clean Architecture, 7-Yüzey Güvenlik ve TDD kapsamını tek geçişte doğrulayan birleşik Pre-PR damga dosyası. |
| **`exit 43` (Circuit Breaker)** | Birleşik Pre-PR incelemesinde 2. tur sonunda `FAIL` alındığında otomatik düzeltme döngüsünü fiziksel olarak kesen çıkış kodu. |
| **`track.json`** | `jev_classify` sınıfını (`quick_fix` vb.) dal bazında saklayarak `quick_fix` dallarına Pre-PR ve Walkthrough muafiyeti tanıyan durum dosyası. |
| **`SWARM_UNSUPPORTED_REASON`** | Harness aktifken tüm `swarm` çağrılarını reddeden standart Türkçe engel mesajı. |
| **Post-Freeze Walkthrough** | Tüm testler ve inceleme düzeltmeleri bitip `codeTreeSha` sabitlendikten sonra tek seferde üretilen mühendislik PR rehberi. |
