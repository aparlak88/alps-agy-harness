#!/usr/bin/env bash
# Alps AGY Harness - Shared Hook Library (common.sh) & Stamp Gate CLI Tests
set -euo pipefail

# shellcheck source=/dev/null
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/test-helpers.sh"

COMMON_SH="$REPO_ROOT/scripts/hooks/common.sh"
STAMP_GATE="$REPO_ROOT/scripts/stamp-gate.sh"

test_branch_slug_slashes_and_detached_head() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable: $COMMON_SH" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)

  # Unborn main branch still resolves symbolic branch name and slug
  assert_eq "main" "$(harness_branch_name "$repo")" "Unborn repo on main should return main"
  assert_eq "main" "$(harness_branch_slug "$repo")" "Unborn repo on main should have slug main"

  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  git -C "$repo" checkout -b "feature/auth/jwt-refresh" --quiet
  assert_eq "feature/auth/jwt-refresh" "$(harness_branch_name "$repo")" "Nested slash branch name"
  assert_eq "feature-auth-jwt-refresh" "$(harness_branch_slug "$repo")" "Nested slash branch slug"

  git -C "$repo" checkout -b "feat/v1.2_user--scope" --quiet
  assert_eq "feat-v1-2-user-scope" "$(harness_branch_slug "$repo")" "Non-alphanumeric chars collapse to single hyphen"

  git -C "$repo" checkout --detach --quiet
  local expected_short_sha
  expected_short_sha=$(git -C "$repo" rev-parse --short=7 HEAD)
  assert_eq "HEAD" "$(harness_branch_name "$repo")" "Detached HEAD should return HEAD"
  assert_eq "detached-$expected_short_sha" "$(harness_branch_slug "$repo")" "Detached slug must be detached-<7char>"
  if [[ ! "$(harness_branch_slug "$repo")" =~ ^detached-[0-9a-f]{7}$ ]]; then
    echo "Detached slug did not match ^detached-[0-9a-f]{7}$: $(harness_branch_slug "$repo")" >&2
    return 1
  fi
}

test_code_tree_sha_ignores_walkthrough_and_parking_lot_but_changes_on_src_and_lessons() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)

  # Unborn repo returns UNBORN and verify-pr-stamps fails
  assert_eq "UNBORN" "$(harness_code_tree_sha "$repo")" "Unborn repo must return UNBORN"
  assert_eq "UNBORN" "$("$STAMP_GATE" tree-sha --workspace "$repo")" "tree-sha CLI on unborn repo must return UNBORN"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail on UNBORN repo" >&2
    return 1
  fi

  # Edge case: repo containing ONLY docs/parking-lot.md must not fail under pipefail
  mkdir -p "$repo/docs"
  echo "# Parking Lot" > "$repo/docs/parking-lot.md"
  git -C "$repo" add docs/parking-lot.md
  git -C "$repo" commit -m "docs: initial parking lot" --quiet
  local empty_filtered_sha
  empty_filtered_sha=$("$STAMP_GATE" tree-sha --workspace "$repo")
  if [[ ! "$empty_filtered_sha" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Expected valid 40-char SHA when only parking-lot exists, got: $empty_filtered_sha" >&2
    return 1
  fi

  # Commit src/app.ts -> tree-sha changes
  mkdir -p "$repo/src"
  echo "export const x = 1;" > "$repo/src/app.ts"
  git -C "$repo" add src/app.ts
  git -C "$repo" commit -m "feat: add app" --quiet
  local sha_initial
  sha_initial=$("$STAMP_GATE" tree-sha --workspace "$repo")
  if [ "$sha_initial" = "$empty_filtered_sha" ]; then
    echo "tree-sha should change after adding src/app.ts" >&2
    return 1
  fi

  # Stamp canon and security PASS
  "$STAMP_GATE" canon --verdict PASS --plan "docs/plans/plan.md" --allow-file "src/app.ts" --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # Commit walkthrough -> tree-sha stays identical and verify-pr-stamps stays valid
  mkdir -p "$repo/docs/walkthroughs"
  echo "# Walkthrough" > "$repo/docs/walkthroughs/2026-11-12-demo.md"
  git -C "$repo" add docs/walkthroughs/2026-11-12-demo.md
  git -C "$repo" commit -m "docs: add walkthrough" --quiet
  assert_eq "$sha_initial" "$("$STAMP_GATE" tree-sha --workspace "$repo")" "Walkthrough commit must not alter tree-sha"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # Update parking-lot -> tree-sha stays identical and verify-pr-stamps stays valid
  echo "- Deferred item" >> "$repo/docs/parking-lot.md"
  git -C "$repo" add docs/parking-lot.md
  git -C "$repo" commit -m "docs: update parking lot" --quiet
  assert_eq "$sha_initial" "$("$STAMP_GATE" tree-sha --workspace "$repo")" "parking-lot.md commit must not alter tree-sha"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # Modify src/app.ts -> tree-sha changes and verify-pr-stamps fails
  echo "export const x = 2;" > "$repo/src/app.ts"
  git -C "$repo" add src/app.ts
  git -C "$repo" commit -m "feat: update app" --quiet
  local sha_after_src
  sha_after_src=$("$STAMP_GATE" tree-sha --workspace "$repo")
  if [ "$sha_after_src" = "$sha_initial" ]; then
    echo "src/app.ts change must alter tree-sha" >&2
    return 1
  fi
  local err_out
  if err_out=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must fail when src/app.ts changed after stamps" >&2
    return 1
  fi
  assert_contains "$err_out" "codeTreeSha" "Failure stderr should mention stale codeTreeSha"

  # Re-stamp, then modify docs/canon/lessons.md -> tree-sha changes and verify-pr-stamps fails
  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  mkdir -p "$repo/docs/canon"
  echo "## Lesson 1" > "$repo/docs/canon/lessons.md"
  git -C "$repo" add docs/canon/lessons.md
  git -C "$repo" commit -m "docs(canon): add lesson" --quiet
  local sha_after_lessons
  sha_after_lessons=$("$STAMP_GATE" tree-sha --workspace "$repo")
  if [ "$sha_after_lessons" = "$sha_after_src" ]; then
    echo "docs/canon/lessons.md change must alter tree-sha" >&2
    return 1
  fi
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when docs/canon/lessons.md changed after stamps" >&2
    return 1
  fi
}

test_security_stamp_rejects_pass_when_important_nonzero() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)
  echo "a" > "$repo/a.txt"
  git -C "$repo" add a.txt
  git -C "$repo" commit -m "init" --quiet

  local state_dir
  state_dir=$(harness_state_dir "$repo")

  # Rejects PASS when important > 0
  local err_msg
  if err_msg=$("$STAMP_GATE" security --verdict PASS --critical 0 --important 1 --workspace "$repo" 2>&1); then
    echo "security PASS with important=1 must fail" >&2
    return 1
  fi
  [ -n "$err_msg" ] || { echo "Expected error message on stderr" >&2; return 1; }
  if [ -f "$state_dir/security-pass.json" ]; then
    echo "security-pass.json must not be created when PASS is rejected" >&2
    return 1
  fi

  # Rejects PASS when critical > 0
  if "$STAMP_GATE" security --verdict PASS --critical 2 --important 0 --workspace "$repo" >/dev/null 2>&1; then
    echo "security PASS with critical=2 must fail" >&2
    return 1
  fi

  # Allows FAIL with non-zero counts and stores numeric counts
  "$STAMP_GATE" security --verdict FAIL --critical 1 --important 3 --workspace "$repo"
  assert_json_field "$state_dir/security-pass.json" ".verdict" "FAIL"
  assert_json_field "$state_dir/security-pass.json" ".criticalCount" "1"
  assert_json_field "$state_dir/security-pass.json" ".importantCount" "3"
  jq -e '(.criticalCount | type == "number") and (.importantCount | type == "number")' "$state_dir/security-pass.json" >/dev/null
}

test_dispatch_tier_mapping() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)
  local state_dir
  state_dir=$(harness_state_dir "$repo")

  "$STAMP_GATE" dispatch --role "Log Finder" --type "research" --tier "trivial_lookup" --workspace "$repo"
  "$STAMP_GATE" dispatch --role "Unit Implementer" --type "self" --tier "bounded_execution" --workspace "$repo"
  "$STAMP_GATE" dispatch --role "Auth Integrator" --type "self" --tier "multi_module_integration" --workspace "$repo"
  "$STAMP_GATE" dispatch --role "Security Auditor" --type "research" --tier "critical_architecture_or_audit" --workspace "$repo"

  local dispatch_file="$state_dir/subagent-dispatch.json"
  [ -f "$dispatch_file" ] || { echo "subagent-dispatch.json not created" >&2; return 1; }

  jq -e '
    .entries["Log Finder"].model == "flash_lite" and
    .entries["Log Finder"].effortProfile == "LOW" and
    .entries["Log Finder"].typeName == "research" and
    .entries["Log Finder"].tier == "trivial_lookup" and
    .entries["Log Finder"].consumed == false and

    .entries["Unit Implementer"].model == "flash" and
    .entries["Unit Implementer"].effortProfile == "MEDIUM" and
    .entries["Unit Implementer"].consumed == false and

    .entries["Auth Integrator"].model == "inherit" and
    .entries["Auth Integrator"].effortProfile == "HIGH" and
    .entries["Auth Integrator"].consumed == false and

    .entries["Security Auditor"].model == "pro" and
    .entries["Security Auditor"].effortProfile == "MAX" and
    .entries["Security Auditor"].consumed == false
  ' "$dispatch_file" >/dev/null

  # Leading-hyphen conversationId passes safely through to python argparse
  "$STAMP_GATE" dispatch --role "Dash Conv" --type "self" --tier "bounded_execution" --conversation-id "-conv-dash" --workspace "$repo"
  assert_json_field "$dispatch_file" '.entries["Dash Conv"].conversationId' "-conv-dash" "Leading-hyphen conversationId must be preserved"

  # Invalid tier must fail
  if "$STAMP_GATE" dispatch --role "Bad" --type "self" --tier "unknown_tier" --workspace "$repo" >/dev/null 2>&1; then
    echo "dispatch with invalid tier must fail" >&2
    return 1
  fi
}

test_gemini4_and_orchestrator_parent_model_classification_and_selector() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  assert_eq "unset" "$(harness_classify_parent_model "")" "Empty modelName -> unset"
  assert_eq "carbon" "$(harness_classify_parent_model "gemini-4-carbon-high")" "Carbon slug -> carbon"
  assert_eq "carbon" "$(harness_classify_parent_model "Gemini 4 Carbon (Medium)")" "Carbon display -> carbon"
  assert_eq "orchestrator" "$(harness_classify_parent_model "gemini-pro-orchestrator")" "Orchestrator slug -> orchestrator"
  assert_eq "orchestrator" "$(harness_classify_parent_model "Orchestrator")" "Orchestrator display -> orchestrator"
  assert_eq "orchestrator" "$(harness_classify_parent_model "auto")" "auto -> orchestrator"
  assert_eq "orchestrator_neon" "$(harness_classify_parent_model "gemini-pro-orchestrator-neon")" "Orchestrator Neon slug -> orchestrator_neon"
  assert_eq "orchestrator_neon" "$(harness_classify_parent_model "Orchestrator (Neon)")" "Orchestrator Neon display -> orchestrator_neon"
  assert_eq "orchestrator_carbon" "$(harness_classify_parent_model "Orchestrator (Carbon)")" "Orchestrator Carbon display -> orchestrator_carbon"
  assert_eq "orchestrator_argon" "$(harness_classify_parent_model "Orchestrator (Argon)")" "Orchestrator Argon display -> orchestrator_argon"
  assert_eq "argon" "$(harness_classify_parent_model "gemini-4-argon-high")" "Argon High -> argon"
  assert_eq "argon" "$(harness_classify_parent_model "Gemini 4 Argon (Medium)")" "Argon Medium -> argon"
  assert_eq "frontier_low" "$(harness_classify_parent_model "gemini-4-argon-low")" "Argon Low slug -> frontier_low"
  assert_eq "frontier_low" "$(harness_classify_parent_model "Gemini 4 Argon (Low)")" "Argon Low display -> frontier_low"
  assert_eq "hydrogen" "$(harness_classify_parent_model "gemini-4-hydrogen-xhigh")" "Hydrogen XHigh -> hydrogen"
  assert_eq "claude_opus" "$(harness_classify_parent_model "claude-opus-5-5-high")" "Claude Opus -> claude_opus"
  assert_eq "claude_sonnet" "$(harness_classify_parent_model "Claude Sonnet 5.5")" "Claude Sonnet -> claude_sonnet"
  assert_eq "flash" "$(harness_classify_parent_model "gemini-3.8-flash-low")" "Gemini 3.8 Flash -> flash"
  assert_eq "flash" "$(harness_classify_parent_model "gpt-oss-120b-medium")" "GPT-OSS -> flash"
  assert_eq "custom" "$(harness_classify_parent_model "enterprise-tuned-v1")" "Unknown non-empty -> custom"

  assert_eq "XHIGH" "$(harness_detect_parent_effort_hint "Gemini 4 Neon (Extra)")" "Extra effort label -> XHIGH"
  assert_eq "XHIGH" "$(harness_detect_parent_effort_hint "gemini-4-hydrogen-xhigh")" "xhigh effort slug -> XHIGH"
  assert_eq "LOW" "$(harness_detect_parent_effort_hint "Gemini 4 Carbon (Low)")" "Low effort label -> LOW"
  assert_eq "HIGH" "$(harness_detect_parent_effort_hint "gemini-4-neon-high")" "High effort label -> HIGH"
  assert_eq "" "$(harness_detect_parent_effort_hint "gemini-4-pro")" "Unmarked model -> empty effort hint"

  harness_is_deprecated_model "gemini-4-argon-high" || { echo "Argon should be deprecated" >&2; return 1; }
  harness_is_deprecated_model "Orchestrator (Argon)" || { echo "Orchestrator (Argon) should be deprecated" >&2; return 1; }
  harness_is_deprecated_model "Claude Sonnet 4.6" || { echo "Claude 4.6 should be deprecated" >&2; return 1; }
  if harness_is_deprecated_model "Gemini 4 Neon (High)"; then echo "Neon should not be deprecated" >&2; return 1; fi
  if harness_is_deprecated_model "Orchestrator (Neon)"; then echo "Orchestrator (Neon) should not be deprecated" >&2; return 1; fi

  local repo state_dir
  repo=$(make_temp_repo)
  state_dir=$(harness_state_dir "$repo")

  # Verify select-model CLI subcommand across Carbon, Orchestrator, Hydrogen, Argon, Neon Extra, Claude, and Flash
  local sel_carbon_bounded sel_carbon_crit sel_carbon_multi_default sel_carbon_multi_inherit sel_orch_bounded sel_orch_crit sel_hyd_bounded sel_hyd_crit sel_flash_multi sel_neon_extra
  sel_carbon_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-4-carbon-high" --workspace "$repo")
  assert_json_field "$sel_carbon_bounded" ".model" "pro" "Carbon bounded_execution steps down to pro"
  assert_json_field "$sel_carbon_bounded" ".parentFamily" "carbon" "Carbon family reported"
  assert_json_field "$sel_carbon_bounded" ".deprecated" "false" "Carbon is not deprecated"

  sel_carbon_crit=$("$STAMP_GATE" select-model --tier "critical_architecture_or_audit" --parent-model "gemini-4-carbon-high" --workspace "$repo")
  assert_json_field "$sel_carbon_crit" ".model" "inherit" "Carbon critical audit stays on inherit (Carbon)"

  sel_carbon_multi_default=$("$STAMP_GATE" select-model --tier "multi_module_integration" --parent-model "gemini-4-carbon-medium" --workspace "$repo")
  assert_json_field "$sel_carbon_multi_default" ".model" "pro" "Carbon multi_module defaults to pro"

  sel_carbon_multi_inherit=$("$STAMP_GATE" select-model --tier "multi_module_integration" --parent-model "gemini-4-carbon-medium" --caller-model "inherit" --workspace "$repo")
  assert_json_field "$sel_carbon_multi_inherit" ".model" "inherit" "Carbon multi_module preserves explicit inherit"

  sel_orch_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-pro-orchestrator-neon" --workspace "$repo")
  assert_json_field "$sel_orch_bounded" ".parentFamily" "orchestrator_neon" "Orchestrator Neon family reported"
  assert_json_field "$sel_orch_bounded" ".model" "inherit" "Orchestrator bounded_execution uses inherit (-> Hydrogen)"

  sel_orch_crit=$("$STAMP_GATE" select-model --tier "critical_architecture_or_audit" --parent-model "Orchestrator (Neon)" --workspace "$repo")
  assert_json_field "$sel_orch_crit" ".model" "pro" "Orchestrator critical audit escalates to pro"

  sel_neon_extra=$("$STAMP_GATE" select-model --tier "critical_architecture_or_audit" --parent-model "Gemini 4 Neon (Extra)" --workspace "$repo")
  assert_json_field "$sel_neon_extra" ".parentEffortHint" "XHIGH" "Extra effort label emits XHIGH parentEffortHint"

  sel_hyd_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-4-hydrogen-xhigh" --effort "XHIGH" --workspace "$repo")
  assert_json_field "$sel_hyd_bounded" ".model" "inherit" "Hydrogen bounded_execution keeps inherit (Hydrogen)"
  assert_json_field "$sel_hyd_bounded" ".effortProfile" "XHIGH" "select-model supports explicit XHIGH effort"

  sel_hyd_crit=$("$STAMP_GATE" select-model --tier "critical_architecture_or_audit" --parent-model "gemini-4-hydrogen-xhigh" --workspace "$repo")
  assert_json_field "$sel_hyd_crit" ".model" "pro" "Hydrogen critical audit escalates to pro"

  sel_flash_multi=$("$STAMP_GATE" select-model --tier "multi_module_integration" --parent-model "gemini-3.8-flash-low" --workspace "$repo")
  assert_json_field "$sel_flash_multi" ".model" "pro" "Flash multi_module escalates to pro"
  assert_json_field "$sel_flash_multi" ".deprecated" "true" "Gemini 3.8 Flash reports deprecated: true"

  # Verify dispatch with --parent-model and --effort XHIGH
  "$STAMP_GATE" dispatch --role "Hydrogen Worker" --type "self" --tier "bounded_execution" --parent-model "gemini-4-hydrogen-xhigh" --effort "XHIGH" --workspace "$repo"
  assert_json_field "$state_dir/subagent-dispatch.json" '.entries["Hydrogen Worker"].model' "inherit" "Dispatch with Hydrogen parent stores inherit"
  assert_json_field "$state_dir/subagent-dispatch.json" '.entries["Hydrogen Worker"].effortProfile' "XHIGH" "Dispatch stores XHIGH effortProfile"
}

test_harness_ignore_detection() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)

  if harness_is_ignored "$repo"; then
    echo "Repo without .harness-ignore should not be ignored" >&2
    return 1
  fi

  : > "$repo/.harness-ignore"
  if ! harness_is_ignored "$repo"; then
    echo "Repo with .harness-ignore must return 0 from harness_is_ignored" >&2
    return 1
  fi
}

test_harness_read_stdin_and_workspace_resolution() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)

  local out
  out=$(printf '{"workspacePaths":["%s","/other"],"toolName":"write_file"}' "$repo" | bash -c '
    source "'"$COMMON_SH"'"
    harness_read_stdin
    printf "WS=%s\nTOOL=%s\n" "$WORKSPACE_ROOT" "$(printf "%s" "$HOOK_INPUT" | jq -r .toolName)"
  ')
  assert_contains "$out" "WS=$repo" "WORKSPACE_ROOT must resolve from .workspacePaths[0]"
  assert_contains "$out" "TOOL=write_file" "HOOK_INPUT must preserve stdin JSON"

  local fallback_out expected_pwd
  expected_pwd=$(cd "$repo" && pwd)
  fallback_out=$(cd "$repo" && bash -c '
    source "'"$COMMON_SH"'"
    harness_read_stdin < /dev/null
    printf "WS=%s\nJSON=%s\n" "$WORKSPACE_ROOT" "$HOOK_INPUT"
  ')
  assert_contains "$fallback_out" "WS=$expected_pwd" "Empty stdin must fall back WORKSPACE_ROOT to PWD"
  assert_contains "$fallback_out" "JSON={}" "Empty stdin must default HOOK_INPUT to {}"
}

test_harness_state_dir_and_worktree_exclude() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)
  echo "hello" > "$repo/file.txt"
  git -C "$repo" add file.txt
  git -C "$repo" commit -m "init" --quiet

  # Call from outside $repo to verify relative --git-path resolution works
  local sdir1 sdir2
  sdir1=$(cd /tmp && harness_state_dir "$repo")
  sdir2=$(cd /tmp && harness_state_dir "$repo")
  assert_eq "$repo/.harness/state/main" "$sdir1" "State dir path for main"
  assert_eq "$sdir1" "$sdir2" "Idempotent state dir path"
  [ -d "$sdir1" ] || { echo "State dir must exist" >&2; return 1; }

  local exclude_count
  exclude_count=$(grep -Fxc ".harness/" "$repo/.git/info/exclude")
  assert_eq "1" "$exclude_count" ".harness/ must be added idempotently once to info/exclude"

  # Linked git worktree test (where .git is a file, not a directory)
  local wt_dir="${repo}-wt"
  echo "$wt_dir" >> "$_HARNESS_TEMP_TRACKER"
  git -C "$repo" worktree add -b "feat/wt-test" "$wt_dir" --quiet
  [ -f "$wt_dir/.git" ] || { echo "Expected linked worktree .git to be a file" >&2; return 1; }

  local wt_sdir
  wt_sdir=$(cd /tmp && harness_state_dir "$wt_dir")
  assert_eq "$wt_dir/.harness/state/feat-wt-test" "$wt_sdir" "Linked worktree state dir"
  [ -d "$wt_sdir" ] || { echo "Linked worktree state dir must be created" >&2; return 1; }
}

test_glossary_section_validation() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  # Valid Turkish numbered bullet glossary
  local valid_tr
  valid_tr="$(cat <<'EOF'
# Mimari Belge

## 1. Özet
Detaylar burada.

```markdown
## Sahte Başlık Kod Bloğu İçinde
```

## 2. Teknik Terimler Sözlüğü
- **Damga Kapısı**: Deterministik durum doğrulayıcısı.
EOF
)"
  harness_has_glossary_section "$valid_tr"

  # Valid English table glossary
  local valid_en_table
  valid_en_table="$(cat <<'EOF'
# Plan

## Overview
Text.

## Technical Glossary
| Term | Definition |
| :--- | :--- |
| **Tree SHA** | Filtered git tree hash |
EOF
)"
  harness_has_glossary_section "$valid_en_table"

  # Invalid: Glossary is NOT the last ## heading
  local not_last
  not_last="$(cat <<'EOF'
## Teknik Terimler Sözlüğü
- **Terim**: Açıklama

## Ek Notlar
Burada başka bir bölüm var.
EOF
)"
  if harness_has_glossary_section "$not_last"; then
    echo "Glossary must be rejected when followed by another ## heading" >&2
    return 1
  fi

  # Invalid: Empty table (header + separator only, no data rows)
  local empty_table
  empty_table="$(cat <<'EOF'
## Teknik Terimler Sözlüğü
| Terim | Açıklama |
| --- | --- |
EOF
)"
  if harness_has_glossary_section "$empty_table"; then
    echo "Header+separator-only empty table must be rejected" >&2
    return 1
  fi

  # Invalid: Empty heading or fake bullet only inside fenced code block
  local fenced_fake
  fenced_fake="$(cat <<'EOF'
## Teknik Terimler Sözlüğü
```markdown
- **Sahte**: Kod bloğu içinde madde
```
EOF
)"
  if harness_has_glossary_section "$fenced_fake"; then
    echo "Bullets inside fenced code blocks must not satisfy glossary check" >&2
    return 1
  fi
}

test_pre_tool_use_json_emitters() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  assert_json_field "$(emit_allow)" ".decision" "allow"

  local deny_json
  deny_json=$(emit_deny 'Line 1 "quoted"'$'\n''Line 2')
  assert_json_field "$deny_json" ".decision" "deny"
  assert_contains "$(printf '%s' "$deny_json" | jq -r '.reason')" 'Line 1 "quoted"'

  local ask_json
  ask_json=$(emit_force_ask "Confirm push")
  assert_json_field "$ask_json" ".decision" "force_ask"
  assert_json_field "$ask_json" ".reason" "Confirm push"

  local ow_no_reason ow_with_reason
  ow_no_reason=$(emit_overwrite '{"Model":"flash"}')
  assert_json_field "$ow_no_reason" ".decision" "allow"
  assert_json_field "$ow_no_reason" ".overwrite.Model" "flash"
  jq -e 'has("reason") | not' <<<"$ow_no_reason" >/dev/null

  ow_with_reason=$(emit_overwrite '{"Model":"pro"}' "Escalated tier")
  assert_json_field "$ow_with_reason" ".decision" "allow"
  assert_json_field "$ow_with_reason" ".overwrite.Model" "pro"
  assert_json_field "$ow_with_reason" ".reason" "Escalated tier"
}

test_context7_merge_and_workspace_flag_positions_and_clear_pr_audit() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)
  echo "v1" > "$repo/index.ts"
  git -C "$repo" add index.ts
  git -C "$repo" commit -m "init" --quiet

  local state_dir
  state_dir=$(harness_state_dir "$repo")

  # --workspace before subcommand, in middle of flags, and at end
  "$STAMP_GATE" --workspace "$repo" context7 --package "zod" --version "3.23.8" --source "locked"
  "$STAMP_GATE" context7 --package "hono" --workspace "$repo" --version "4.6.0" --source "greenfield-latest"

  jq -e '
    .packages["zod"].version == "3.23.8" and
    .packages["zod"].source == "locked" and
    .packages["hono"].version == "4.6.0" and
    .packages["hono"].source == "greenfield-latest"
  ' "$state_dir/context7-verified.json" >/dev/null

  # Invalid context7 source fails
  if "$STAMP_GATE" context7 --package "x" --version "1.0.0" --source "guessed" --workspace "$repo" >/dev/null 2>&1; then
    echo "context7 must reject invalid --source" >&2
    return 1
  fi

  # Canon multiple --allow-file values and leading ./ normalization
  "$STAMP_GATE" --workspace "$repo" canon --allow-file "src/a.ts" --verdict PASS --allow-file "src/b.ts" --allow-file "./src/foo.ts" --plan "docs/plans/p.md"
  jq -e '
    .verdict == "PASS" and
    .planPath == "docs/plans/p.md" and
    .allowedFiles == ["src/a.ts", "src/b.ts", "src/foo.ts"]
  ' "$state_dir/canon-pass.json" >/dev/null

  # clear-pr-audit removes pr-audit-pending.json
  echo '{"pending":true}' > "$state_dir/pr-audit-pending.json"
  [ -f "$state_dir/pr-audit-pending.json" ]
  "$STAMP_GATE" --workspace "$repo" clear-pr-audit
  if [ -f "$state_dir/pr-audit-pending.json" ]; then
    echo "clear-pr-audit must remove pr-audit-pending.json" >&2
    return 1
  fi
  # Idempotent when file does not exist
  "$STAMP_GATE" clear-pr-audit --workspace "$repo"

  # Ensure no leftover atomic temp files remain in state_dir
  local leftover_tmps
  leftover_tmps=$(find "$state_dir" -name '.*.tmp.*' | wc -l | tr -d ' ')
  assert_eq "0" "$leftover_tmps" "Atomic JSON writes must leave zero temp files"
}

test_verify_pr_stamps_missing_and_fail_verdicts() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)
  echo "code" > "$repo/main.ts"
  git -C "$repo" add main.ts
  git -C "$repo" commit -m "init" --quiet

  # Missing both stamps -> fail
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when stamps are missing" >&2
    return 1
  fi

  # Only canon PASS -> still missing security -> fail
  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when security-pass.json is missing" >&2
    return 1
  fi

  # Security FAIL -> fail
  "$STAMP_GATE" security --verdict FAIL --critical 0 --important 1 --workspace "$repo"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when security verdict is FAIL" >&2
    return 1
  fi

  # Security PASS, Canon FAIL -> fail
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" canon --verdict FAIL --workspace "$repo"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when canon verdict is FAIL" >&2
    return 1
  fi

  # Both PASS -> pass
  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # TDD-C1: Forged security-pass.json variations MUST all be rejected by verify-pr-stamps
  local state_dir forged_err
  state_dir=$(harness_state_dir "$repo")
  local valid_sec valid_code_sha
  valid_sec=$(cat "$state_dir/security-pass.json")
  valid_code_sha=$("$STAMP_GATE" tree-sha --workspace "$repo")

  # (a) PASS with criticalCount: 1
  jq -c '.criticalCount = 1' <<<"$valid_sec" > "$state_dir/security-pass.json"
  if forged_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject forged PASS with criticalCount=1" >&2; return 1
  fi
  assert_contains "$forged_err" "non-zero criticalCount or importantCount" "Expected count error for forged criticalCount=1"

  # (b) PASS with boolean importantCount: true
  jq -c '.importantCount = true' <<<"$valid_sec" > "$state_dir/security-pass.json"
  if forged_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject forged PASS with boolean importantCount" >&2; return 1
  fi
  assert_contains "$forged_err" "non-zero criticalCount or importantCount" "Expected count error for boolean importantCount"

  # (c) PASS with string criticalCount: "0"
  jq -c '.criticalCount = "0"' <<<"$valid_sec" > "$state_dir/security-pass.json"
  if forged_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject forged PASS with string criticalCount" >&2; return 1
  fi
  assert_contains "$forged_err" "non-zero criticalCount or importantCount" "Expected count error for string criticalCount"

  # (d) Legacy stamp containing only codeTreeSha without securityTreeSha
  jq -c --arg csha "$valid_code_sha" 'del(.securityTreeSha) | .codeTreeSha = $csha' <<<"$valid_sec" > "$state_dir/security-pass.json"
  if forged_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject legacy security-pass.json lacking securityTreeSha" >&2; return 1
  fi
  assert_contains "$forged_err" "security-pass.json securityTreeSha" "Expected securityTreeSha mismatch for legacy stamp"

  # (e) Wrong securityTreeSha even with matching codeTreeSha
  jq -c --arg csha "$valid_code_sha" '.securityTreeSha = "0000000000000000000000000000000000000000" | .codeTreeSha = $csha' <<<"$valid_sec" > "$state_dir/security-pass.json"
  if forged_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject mismatched securityTreeSha" >&2; return 1
  fi
  assert_contains "$forged_err" "security-pass.json securityTreeSha" "Expected securityTreeSha mismatch error"

  # Restore valid stamp -> verify passes again
  printf '%s\n' "$valid_sec" > "$state_dir/security-pass.json"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"
}

test_harness_read_stdin_whitespace_and_large_utf8_on_bin_bash() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)

  python3 -B - "$COMMON_SH" "$repo" <<'PY'
import json
import os
import subprocess
import sys
import time

common_sh, repo = sys.argv[1], sys.argv[2]

# 1. >= 120 KB whitespace-only payload on /bin/bash -> HOOK_INPUT == "{}" in < 2s
ws_only = ("   \t \n\r  " * 16000)
assert len(ws_only.encode("utf-8")) >= 120 * 1024
t0 = time.monotonic()
p1 = subprocess.run(
    ["/bin/bash", "-c", 'source "$1"; harness_read_stdin; printf "%s" "$HOOK_INPUT"', "_", common_sh],
    input=ws_only,
    text=True,
    capture_output=True,
    timeout=5,
)
dt1 = time.monotonic() - t0
assert p1.returncode == 0, p1.stderr
assert dt1 < 2.0, f"whitespace harness_read_stdin too slow: {dt1:.3f}s"
assert p1.stdout == "{}", f"Expected '{{}}', got {p1.stdout!r}"

# 2. >= 120 KB UTF-8 + multiline JSON payload on /bin/bash -> < 2s
big_utf8 = ("Türkçe ğüşıöçĞÜŞİÖÇ 🚀 çok satırlı JSON   \n\t " * 2400)
payload = json.dumps({"workspacePaths": [repo], "Content": big_utf8}, ensure_ascii=False)
assert len(payload.encode("utf-8")) >= 120 * 1024
t1 = time.monotonic()
p2 = subprocess.run(
    ["/bin/bash", "-c", 'source "$1"; harness_read_stdin; printf "%s\\n%s" "$WORKSPACE_ROOT" "${#HOOK_INPUT}"', "_", common_sh],
    input=payload,
    text=True,
    capture_output=True,
    timeout=5,
)
dt2 = time.monotonic() - t1
assert p2.returncode == 0, p2.stderr
assert dt2 < 2.0, f"UTF-8 harness_read_stdin too slow: {dt2:.3f}s"
lines = p2.stdout.splitlines()
assert lines[0] == repo, lines
assert int(lines[1]) == len(payload), (lines[1], len(payload))

# 3. HOOK_INPUT must NOT be exported to child env (prevents Linux E2BIG on >= 128 KiB payloads),
#    while WORKSPACE_ROOT IS exported and HOOK_INPUT remains set in the current shell.
clean_env = {k: v for k, v in os.environ.items() if k != "HOOK_INPUT"}
p3 = subprocess.run(
    [
        "/bin/bash",
        "-c",
        'set -euo pipefail; source "$1"; harness_read_stdin; '
        'python3 -c "import os, sys\n'
        'if \'HOOK_INPUT\' in os.environ:\n'
        '    raise AssertionError(\'HOOK_INPUT must not be exported\')\n'
        'if os.environ.get(\'WORKSPACE_ROOT\') != sys.argv[1]:\n'
        '    raise AssertionError(\'WORKSPACE_ROOT must be exported\')" "$WORKSPACE_ROOT"; '
        'printf "%s" "${#HOOK_INPUT}"',
        "_",
        common_sh,
    ],
    input=payload,
    text=True,
    capture_output=True,
    env=clean_env,
    timeout=5,
)
if p3.returncode != 0:
    raise AssertionError(p3.stderr)
if int(p3.stdout) != len(payload):
    raise AssertionError((p3.stdout, len(payload)))
PY
}

test_detached_head_linked_worktree_stable_slug_across_commits() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local py_slug_cmd='import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.get_branch_slug(Path(sys.argv[2])))'

  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  # 1. Main repo detached HEAD must preserve detached-<7sha> (including via /tmp symlink)
  git -C "$repo" checkout --detach --quiet
  local main_sha main_slug_sh main_slug_py
  main_sha=$(git -C "$repo" rev-parse --short=7 HEAD)
  main_slug_sh=$(harness_branch_slug "$repo")
  main_slug_py=$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$repo")
  assert_eq "detached-$main_sha" "$main_slug_sh" "Main repo detached HEAD must stay detached-<7sha> in common.sh"
  assert_eq "$main_slug_sh" "$main_slug_py" "Main repo detached HEAD parity between common.sh and harness_core.py"

  local sym_root
  sym_root=$(mktemp -d "/tmp/harness-wt-sym.XXXXXX")
  echo "$sym_root" >> "$_HARNESS_TEMP_TRACKER"
  ln -s "$repo" "$sym_root/main-link"
  assert_eq "detached-$main_sha" "$(harness_branch_slug "$sym_root/main-link")" "Symlinked main repo detached HEAD must not false-match worktree"
  assert_eq "detached-$main_sha" "$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$sym_root/main-link")" "Python symlinked main repo detached HEAD must stay detached-<7sha>"

  # 2. Linked detached worktree must produce stable detached-wt-<name> across common.sh and harness_core.py
  local wt_parent wt_alpha wt_dotted
  wt_parent=$(mktemp -d "/tmp/harness-wt-detached.XXXXXX")
  echo "$wt_parent" >> "$_HARNESS_TEMP_TRACKER"
  wt_alpha="$wt_parent/worker-alpha"
  wt_dotted="$wt_parent/worker.v1_2"
  git -C "$repo" worktree add --detach "$wt_alpha" --quiet
  git -C "$repo" worktree add --detach "$wt_dotted" --quiet

  assert_eq "HEAD" "$(harness_branch_name "$wt_alpha")" "Detached linked worktree branch name must remain HEAD"
  local wt_slug_sh wt_slug_py wt_dotted_sh wt_dotted_py
  wt_slug_sh=$(harness_branch_slug "$wt_alpha")
  wt_slug_py=$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$wt_alpha")
  assert_eq "detached-wt-worker-alpha" "$wt_slug_sh" "Detached linked worktree slug in common.sh"
  assert_eq "$wt_slug_sh" "$wt_slug_py" "Detached linked worktree slug parity between common.sh and harness_core.py"

  wt_dotted_sh=$(harness_branch_slug "$wt_dotted")
  wt_dotted_py=$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$wt_dotted")
  assert_eq "detached-wt-worker-v1-2" "$wt_dotted_sh" "Punctuated linked worktree name must slugify identically"
  assert_eq "$wt_dotted_sh" "$wt_dotted_py" "Punctuated linked worktree parity"

  # Symlink + subdirectory invocation inside detached linked worktree
  mkdir -p "$wt_alpha/src"
  ln -s "$wt_alpha" "$sym_root/wt-link"
  assert_eq "detached-wt-worker-alpha" "$(harness_branch_slug "$wt_alpha/src")" "Subdir in detached linked worktree (common.sh)"
  assert_eq "detached-wt-worker-alpha" "$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$wt_alpha/src")" "Subdir in detached linked worktree (python)"
  assert_eq "detached-wt-worker-alpha" "$(harness_branch_slug "$sym_root/wt-link")" "Symlink to detached linked worktree (common.sh)"
  assert_eq "detached-wt-worker-alpha" "$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$sym_root/wt-link")" "Symlink to detached linked worktree (python)"

  # 3. Stamp context7, make a new commit in detached worktree, verify slug and state survive
  "$STAMP_GATE" context7 --workspace "$wt_alpha" --package "zod" --version "3.24.0" --source "locked"
  local state_dir_before
  state_dir_before=$(harness_state_dir "$wt_alpha")
  assert_eq "$wt_alpha/.harness/state/detached-wt-worker-alpha" "$state_dir_before" "State dir must use detached-wt-<name>"
  [ -f "$state_dir_before/context7-verified.json" ] || { echo "context7-verified.json missing before commit" >&2; return 1; }

  echo "export const x = 1;" > "$wt_alpha/src/index.ts"
  git -C "$wt_alpha" add src/index.ts
  git -C "$wt_alpha" commit -m "feat: detached commit" --quiet

  assert_eq "detached-wt-worker-alpha" "$(harness_branch_slug "$wt_alpha")" "Slug must survive new commit in common.sh"
  assert_eq "detached-wt-worker-alpha" "$(python3 -B -c "$py_slug_cmd" "$REPO_ROOT/scripts/lib" "$wt_alpha")" "Slug must survive new commit in harness_core.py"
  assert_eq "$state_dir_before" "$(harness_state_dir "$wt_alpha")" "State dir path must stay identical after commit"
  assert_json_field "$state_dir_before/context7-verified.json" '.packages["zod"].version' "3.24.0" "context7-verified.json must remain valid after commit"
}

test_neon_gemini4_and_custom_model_classification_parity() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local repo
  repo=$(make_temp_repo)

  # 1. Bash vs Python classify_parent_model parity across new Gemini 4 families and existing ones
  local py_cls='import sys; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.classify_parent_model(sys.argv[2]))'
  local model expected sh_cls py_cls_out
  local cases=(
    "gemini-4-neon-high|neon"
    "Gemini 4 Neon (Medium)|neon"
    "Gemini 4 Neon (Extra)|neon"
    "gemini-4-neon-low|frontier_low"
    "Gemini 4 Neon (Low)|frontier_low"
    "gemini-4-neon low|frontier_low"
    "Gemini 4 Carbon (Low)|frontier_low"
    "Orchestrator (Neon)|orchestrator_neon"
    "Orchestrator (Carbon)|orchestrator_carbon"
    "Orchestrator (Argon)|orchestrator_argon"
    "gemini-4-pro|neon"
    "Gemini 4 Ultra (High)|neon"
    "gemini-4-pro-low|frontier_low"
    "Gemini 4 (Low)|frontier_low"
    "Claude Opus 5.5 (Thinking)|claude_opus"
    "Claude Sonnet 5.5|claude_sonnet"
    "gemini-4-flash|flash"
    "gemini-4-flash-low|flash"
    "enterprise-tuned-v1|custom"
    "|unset"
  )
  local pair
  for pair in "${cases[@]}"; do
    model="${pair%%|*}"
    expected="${pair##*|}"
    sh_cls=$(harness_classify_parent_model "$model")
    py_cls_out=$(python3 -B -c "$py_cls" "$REPO_ROOT/scripts/lib" "$model")
    assert_eq "$expected" "$sh_cls" "common.sh classify('$model')"
    assert_eq "$expected" "$py_cls_out" "harness_core.py classify('$model')"
  done

  # 2. Bash vs Python resolve_subagent_model parity across all tiers, caller_model, and floor_upgraded
  local py_res='import sys; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.resolve_subagent_model(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] == "true"))'
  local tier caller floor sh_res py_res_out
  local m_list=("gemini-4-neon-high" "gemini-4-neon-low" "Orchestrator (Neon)" "Orchestrator (Carbon)" "Claude Opus 5.5" "Claude Sonnet 5.5" "gemini-4-hydrogen-xhigh" "gemini-4-pro" "gemini-4-flash" "enterprise-tuned-v1" "")
  local t_list=("trivial_lookup" "bounded_execution" "multi_module_integration" "critical_architecture_or_audit")
  for model in "${m_list[@]}"; do
    for tier in "${t_list[@]}"; do
      for caller in "" "inherit"; do
        for floor in "false" "true"; do
          sh_res=$(harness_resolve_subagent_model "$model" "$tier" "$caller" "$floor")
          py_res_out=$(python3 -B -c "$py_res" "$REPO_ROOT/scripts/lib" "$model" "$tier" "$caller" "$floor")
          assert_eq "$py_res_out" "$sh_res" "Parity failed for model='$model' tier='$tier' caller='$caller' floor='$floor'"
        done
      done
    done
  done

  # 2b. Bash vs Python detect_parent_effort_hint & is_deprecated_parent_model parity
  local py_eff='import sys; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.detect_parent_effort_hint(sys.argv[2]))'
  local py_dep='import sys; sys.path.insert(0, sys.argv[1]); import harness_core; print("true" if harness_core.is_deprecated_parent_model(sys.argv[2]) else "false")'
  local meta_models=("Gemini 4 Neon (Extra)" "gemini-4-hydrogen-xhigh" "Gemini 4 Neon (Low)" "gemini-4-argon-high" "Orchestrator (Argon)" "gemini-3.8-flash-low" "gpt-oss-120b-medium" "Claude 4.6 Sonnet" "Orchestrator (Neon)" "Claude Opus 5.5" "")
  for model in "${meta_models[@]}"; do
    local sh_eff py_eff_out sh_dep py_dep_out
    sh_eff=$(harness_detect_parent_effort_hint "$model")
    py_eff_out=$(python3 -B -c "$py_eff" "$REPO_ROOT/scripts/lib" "$model")
    assert_eq "$py_eff_out" "$sh_eff" "Effort hint parity failed for '$model'"
    if harness_is_deprecated_model "$model"; then sh_dep="true"; else sh_dep="false"; fi
    py_dep_out=$(python3 -B -c "$py_dep" "$REPO_ROOT/scripts/lib" "$model")
    assert_eq "$py_dep_out" "$sh_dep" "Deprecation parity failed for '$model'"
  done

  # 3. Specific routing contracts via stamp-gate.sh select-model
  local sel_neon_bounded sel_neon_multi_def sel_neon_multi_inh sel_neon_crit sel_custom_bounded sel_unset_bounded sel_flash_bounded sel_g4_pro_bounded
  sel_neon_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-4-neon-high" --workspace "$repo")
  assert_json_field "$sel_neon_bounded" ".parentFamily" "neon"
  assert_json_field "$sel_neon_bounded" ".model" "pro" "neon bounded_execution -> pro"

  sel_neon_multi_def=$("$STAMP_GATE" select-model --tier "multi_module_integration" --parent-model "gemini-4-neon-high" --workspace "$repo")
  assert_json_field "$sel_neon_multi_def" ".model" "pro" "neon multi_module default -> pro"

  sel_neon_multi_inh=$("$STAMP_GATE" select-model --tier "multi_module_integration" --parent-model "gemini-4-neon-high" --caller-model "inherit" --workspace "$repo")
  assert_json_field "$sel_neon_multi_inh" ".model" "inherit" "neon multi_module with caller inherit -> inherit"

  sel_neon_crit=$("$STAMP_GATE" select-model --tier "critical_architecture_or_audit" --parent-model "gemini-4-neon-high" --workspace "$repo")
  assert_json_field "$sel_neon_crit" ".model" "inherit" "neon critical_architecture_or_audit -> inherit"

  sel_custom_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "enterprise-tuned-v1" --workspace "$repo")
  assert_json_field "$sel_custom_bounded" ".parentFamily" "custom"
  assert_json_field "$sel_custom_bounded" ".model" "pro" "custom bounded_execution -> pro"

  sel_unset_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "" --workspace "$repo")
  assert_json_field "$sel_unset_bounded" ".model" "flash" "unset bounded_execution remains flash"

  sel_flash_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-4-flash" --workspace "$repo")
  assert_json_field "$sel_flash_bounded" ".model" "flash" "flash bounded_execution remains flash"

  sel_g4_pro_bounded=$("$STAMP_GATE" select-model --tier "bounded_execution" --parent-model "gemini-4-pro" --workspace "$repo")
  assert_json_field "$sel_g4_pro_bounded" ".parentFamily" "neon"
  assert_json_field "$sel_g4_pro_bounded" ".model" "pro" "unmatched gemini-4-pro classifies as neon and routes bounded_execution -> pro"
}

test_ui_stamp_web_detect_enforcement_and_native_p0_p1_validation() {
  # shellcheck source=/dev/null
  source "$COMMON_SH"
  local repo mock_bin mock_cfg env_log
  repo=$(make_temp_repo)
  mock_bin="$repo/.mock-impeccable"
  mock_cfg="$repo/.mock-cfg"
  env_log="$repo/.mock-detect-env.log"
  mkdir -p "$mock_cfg"

  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feat/ui-card" --quiet

  # 1. Pure backend change does NOT require ui-pass.json even when Impeccable is installed
  mkdir -p "$repo/src"
  echo "export class Order {}" > "$repo/src/Order.cs"
  git -C "$repo" add src/Order.cs
  git -C "$repo" commit -m "feat: backend order" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Order.cs"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  cat << 'EOF' > "$mock_bin"
#!/usr/bin/env bash
exit 0
EOF
  chmod +x "$mock_bin"
  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # 2. Add Web UI file -> verify-pr-stamps requires ui-pass.json when Impeccable is present,
  #    and does NOT require it when Impeccable is absent
  mkdir -p "$repo/src/app"
  echo "<section class='hero'><h1>Hello</h1></section>" > "$repo/src/app/Hero.html"
  git -C "$repo" add src/app/Hero.html
  git -C "$repo" commit -m "feat: add Hero.html" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Order.cs" --allow-file "src/app/Hero.html"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  # Without Impeccable installed -> verify-pr-stamps passes without ui-pass.json
  HARNESS_CONFIG_DIR="$mock_cfg" env -u HARNESS_IMPECCABLE_BIN -u HARNESS_IMPECCABLE_SKILL_DIR \
    "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # With Impeccable installed -> verify-pr-stamps fails until ui-pass.json is stamped
  local missing_ui_err
  if missing_ui_err=$(HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
      "$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must fail when Web UI changed and Impeccable is installed without ui-pass.json" >&2
    return 1
  fi
  assert_contains "$missing_ui_err" "ui stamp"

  # 3. Mock detector returning exit 2 (slop findings) blocks PASS stamp
  cat << 'EOF' > "$mock_bin"
#!/usr/bin/env bash
echo '[{"rule":"overused-font","file":"src/app/Hero.html"}]'
exit 2
EOF
  chmod +x "$mock_bin"

  set +e
  local detect_fail_err rc_detect=0
  detect_fail_err=$(HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0 2>&1)
  rc_detect=$?
  set -e
  assert_eq "2" "$rc_detect" "Detector findings (exit 2) must reject ui PASS stamp with exit 2"
  assert_contains "$detect_fail_err" "overused-font"

  local state_dir
  state_dir="$(harness_state_dir "$repo")"
  [ ! -f "$state_dir/ui-pass.json" ] || { echo "ui-pass.json must not be written when detector exits 2" >&2; return 1; }

  # 4. Non-zero p0 or p1 rejects PASS stamp (exit 1)
  if HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
      "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 1 --p1 0 >/dev/null 2>&1; then
    echo "ui PASS with p0=1 must be rejected" >&2
    return 1
  fi
  if HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
      "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 2 >/dev/null 2>&1; then
    echo "ui PASS with p1=2 must be rejected" >&2
    return 1
  fi

  # 5. Clean detector (exit 0) verifies safe env and writes valid ui-pass.json
  cat << EOF > "$mock_bin"
#!/usr/bin/env bash
printf 'DO_NOT_TRACK=%s\nIMPECCABLE_LIVE_COPY_AGENT=%s\nARGS=%s\n' \
  "\${DO_NOT_TRACK:-}" "\${IMPECCABLE_LIVE_COPY_AGENT:-}" "\$*" > "$env_log"
echo '[]'
exit 0
EOF
  chmod +x "$mock_bin"

  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0
  [ -f "$state_dir/ui-pass.json" ] || { echo "ui-pass.json must be created on clean detector pass" >&2; return 1; }
  assert_json_field "$state_dir/ui-pass.json" ".verdict" "PASS"
  assert_json_field "$state_dir/ui-pass.json" ".p0Count" "0"
  assert_json_field "$state_dir/ui-pass.json" ".p1Count" "0"
  assert_json_field "$state_dir/ui-pass.json" ".scannedWebFiles[0]" "src/app/Hero.html"

  local env_dump
  env_dump=$(cat "$env_log")
  assert_contains "$env_dump" "DO_NOT_TRACK=1"
  assert_contains "$env_dump" "IMPECCABLE_LIVE_COPY_AGENT=off"
  assert_contains "$env_dump" "detect --json src/app/Hero.html"

  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # 6. Modifying Hero.html after stamping invalidates ui-pass.json (stale codeTreeSha)
  echo "<section class='hero'><h1>Updated</h1></section>" > "$repo/src/app/Hero.html"
  git -C "$repo" add src/app/Hero.html
  git -C "$repo" commit -m "feat: update Hero.html" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Order.cs" --allow-file "src/app/Hero.html"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  local stale_err
  if stale_err=$(HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
      "$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject stale ui-pass.json after UI commit" >&2
    return 1
  fi
  assert_contains "$stale_err" "ui-pass.json codeTreeSha"

  # 7. Native SwiftUI change with SKILL.md only (no web files) requires ui-pass.json and passes without binary detector
  local native_repo native_skill_dir
  native_repo=$(make_temp_repo)
  native_skill_dir="$native_repo/.mock-skill"
  mkdir -p "$native_skill_dir" "$native_repo/Sources/Features"
  echo "# Impeccable" > "$native_skill_dir/SKILL.md"
  echo "init" > "$native_repo/README.md"
  git -C "$native_repo" add README.md
  git -C "$native_repo" commit -m "chore: init" --quiet
  git -C "$native_repo" checkout -b "feat/paywall-view" --quiet
  echo "struct PaywallView {}" > "$native_repo/Sources/Features/PaywallView.swift"
  git -C "$native_repo" add Sources/Features/PaywallView.swift
  git -C "$native_repo" commit -m "feat: add PaywallView" --quiet
  "$STAMP_GATE" canon --workspace "$native_repo" --verdict PASS --allow-file "Sources/Features/PaywallView.swift"
  "$STAMP_GATE" security --workspace "$native_repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$native_repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  if HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_SKILL_DIR="$native_skill_dir" \
      "$STAMP_GATE" verify-pr-stamps --workspace "$native_repo" >/dev/null 2>&1; then
    echo "Native SwiftUI UI change with Impeccable skill must require ui-pass.json" >&2
    return 1
  fi

  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_SKILL_DIR="$native_skill_dir" \
    "$STAMP_GATE" ui --workspace "$native_repo" --verdict PASS --p0 0 --p1 0
  local native_state_dir
  native_state_dir="$(harness_state_dir "$native_repo")"
  assert_json_field "$native_state_dir/ui-pass.json" ".auditedNativeFiles[0]" "Sources/Features/PaywallView.swift"
  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_SKILL_DIR="$native_skill_dir" \
    "$STAMP_GATE" verify-pr-stamps --workspace "$native_repo"

  # 8. --target cannot bypass changed Web UI files when --verdict PASS, and non-executable repo scripts are not executed via /bin/sh
  if HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$repo/.missing-bin" "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0 --target README.md >/dev/null 2>&1; then
    echo "stamp-gate ui --verdict PASS --target README.md must still scan changed Hero.html and require valid detector" >&2
    return 1
  fi
  mkdir -p "$repo/.agent/skills/impeccable/scripts"
  cat << 'EOF' > "$repo/.agent/skills/impeccable/scripts/impeccable"
#!/usr/bin/env bash
echo '[]'
exit 0
EOF
  # Deliberately NOT chmod +x: must NOT run via /bin/sh fallback
  echo "# Skill" > "$repo/.agent/skills/impeccable/SKILL.md"
  if _should_skip_nonexec_mode_for_root; then
    :
  else
    if HARNESS_CONFIG_DIR="$mock_cfg" env -u HARNESS_IMPECCABLE_BIN -u HARNESS_IMPECCABLE_SKILL_DIR \
        "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0 --target README.md >/dev/null 2>&1; then
      echo "Non-executable .agent/skills/impeccable/scripts/impeccable must not be executed via /bin/sh" >&2
      return 1
    fi
  fi

  # 9. Angular .component.ts files classify as webFiles (not nativeFiles)
  local comp_cls
  comp_cls=$(python3 -B -c 'import json, sys; sys.path.insert(0, sys.argv[1]); import harness_core; print(json.dumps(harness_core.classify_ui_files(["src/app/hero.component.ts"])))' "$REPO_ROOT/scripts/lib")
  assert_json_field "$comp_cls" ".webFiles[0]" "src/app/hero.component.ts" ".component.ts classifies into webFiles"
  assert_eq "0" "$(printf '%s\n' "$comp_cls" | jq '.nativeFiles | length')" ".component.ts must not fall into nativeFiles"
}

test_claude_cli_review_fallback_and_tdd_stamp_gate() {
  local repo mock_dir mock_claude mock_agy arg_log
  repo=$(make_temp_repo)
  mock_dir=$(mktemp -d)
  _TEST_TEMP_DIRS+=("$mock_dir")
  mock_claude="$mock_dir/mock-claude"
  mock_agy="$mock_dir/mock-agy"
  arg_log="$mock_dir/review-args.log"

  echo "# Init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feat/review-tdd" --quiet

  mkdir -p "$repo/src" "$repo/tests" "$repo/docs/superpowers/specs"
  echo "export const double = (n: number) => n * 2;" > "$repo/src/Math.ts"
  echo "test('double', () => expect(double(2)).toBe(4));" > "$repo/tests/Math.test.ts"
  echo "# Spec" > "$repo/docs/superpowers/specs/math-spec.md"
  git -C "$repo" add src/Math.ts tests/Math.test.ts docs/superpowers/specs/math-spec.md
  git -C "$repo" commit -m "feat: add Math and test" --quiet

  # 1. Primary claude -p Spec/Plan review (opus / medium, read-only flags, sensitive env scrubbed, stdin prompt verified)
  local prompt_log="$mock_dir/review-prompt.log"
  cat << EOF > "$mock_claude"
#!/usr/bin/env bash
cat > "$prompt_log"
printf 'CLAUDECODE=%s\nTYPESAFE_API_KEY=%s\nGITHUB_TOKEN=%s\nAWS_SECRET_ACCESS_KEY=%s\nOPENAI_API_KEY=%s\nSTRIPE_SECRET_KEY=%s\nARGS=%s\n' \
  "\${CLAUDECODE:-}" "\${TYPESAFE_API_KEY:-}" "\${GITHUB_TOKEN:-}" "\${AWS_SECRET_ACCESS_KEY:-}" "\${OPENAI_API_KEY:-}" "\${STRIPE_SECRET_KEY:-}" "\$*" > "$arg_log"
echo "Spec looks solid."
echo 'VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":0,"summary":"Spec approved"}'
exit 0
EOF
  chmod +x "$mock_claude"

  local out_spec_ok
  out_spec_ok=$(CLAUDECODE="nested-parent" TYPESAFE_API_KEY="ts_live_secret_must_not_leak" GITHUB_TOKEN="ghp_secret" AWS_SECRET_ACCESS_KEY="aws_secret" OPENAI_API_KEY="sk-openai" STRIPE_SECRET_KEY="sk-stripe" HARNESS_CLAUDE_BIN="$mock_claude" \
    "$STAMP_GATE" review --workspace "$repo" --kind spec-plan --target "docs/superpowers/specs/math-spec.md" --auto-stamp)
  assert_json_field "$out_spec_ok" ".status" "ok"
  assert_json_field "$out_spec_ok" ".provider" "claude-cli"
  assert_json_field "$out_spec_ok" ".model" "opus"
  assert_json_field "$out_spec_ok" ".effort" "medium"
  assert_json_field "$out_spec_ok" ".verdict" "PASS"
  assert_json_field "$out_spec_ok" ".stamped" "false" "spec-plan --auto-stamp must never write tdd-pass.json"
  [ ! -f "$repo/.harness/state/feat-review-tdd/tdd-pass.json" ] || { echo "spec-plan --auto-stamp must not create tdd-pass.json" >&2; return 1; }

  local logged_spec logged_prompt
  logged_spec=$(cat "$arg_log")
  logged_prompt=$(cat "$prompt_log")
  assert_contains "$logged_spec" "CLAUDECODE="
  assert_not_contains "$logged_spec" "nested-parent"
  assert_not_contains "$logged_spec" "ts_live_secret_must_not_leak"
  assert_not_contains "$logged_spec" "ghp_secret"
  assert_not_contains "$logged_spec" "aws_secret"
  assert_not_contains "$logged_spec" "sk-openai"
  assert_not_contains "$logged_spec" "sk-stripe"
  assert_contains "$logged_spec" "--model opus"
  assert_contains "$logged_spec" "--effort medium"
  assert_contains "$logged_spec" "--permission-mode plan"
  assert_contains "$logged_spec" "--no-session-persistence"
  assert_contains "$logged_spec" "--tools Read,Grep,Glob"
  assert_contains "$logged_prompt" "docs/superpowers/specs/math-spec.md"
  assert_contains "$logged_prompt" "Spec & Implementation Plan Review"

  # 2. Primary claude -p TDD review (sonnet / high + --auto-stamp writes tdd-pass.json, prompt lists changed code/tests)
  local out_tdd_ok state_dir
  out_tdd_ok=$(HARNESS_CLAUDE_BIN="$mock_claude" \
    "$STAMP_GATE" review --workspace "$repo" --kind tdd --auto-stamp)
  assert_json_field "$out_tdd_ok" ".status" "ok"
  assert_json_field "$out_tdd_ok" ".model" "sonnet"
  assert_json_field "$out_tdd_ok" ".effort" "high"
  assert_json_field "$out_tdd_ok" ".stamped" "true"
  assert_contains "$(cat "$prompt_log")" "src/Math.ts"
  assert_contains "$(cat "$prompt_log")" "tests/Math.test.ts"
  state_dir="$repo/.harness/state/feat-review-tdd"
  [ -f "$state_dir/tdd-pass.json" ] || { echo "Expected tdd-pass.json after --auto-stamp" >&2; return 1; }
  assert_json_field "$state_dir/tdd-pass.json" ".verdict" "PASS"
  assert_json_field "$state_dir/tdd-pass.json" ".provider" "claude-cli"

  # 3. Missing claude CLI -> exit 42 with structured reason & fallbackChoices (no silent fallback)
  set +e
  local out_missing rc_missing=0
  out_missing=$(PATH="/usr/bin:/bin" HARNESS_CLAUDE_BIN="" \
    "$STAMP_GATE" review --workspace "$repo" --kind spec-plan 2>/dev/null)
  rc_missing=$?
  set -e
  assert_eq "42" "$rc_missing" "Missing claude binary must exit 42"
  assert_json_field "$out_missing" ".status" "claude_unavailable"
  assert_json_field "$out_missing" ".fallbackChoices.agyClaudeModel" "claude-opus-5-5-medium"
  assert_json_field "$out_missing" ".fallbackChoices.agyDefaultModel" "gemini-4-carbon-high"
  assert_json_field "$out_missing" ".fallbackChoices.timeoutSeconds" "30"

  # 4. Failing claude CLI (quota/rate limit) -> exit 42 with exact stderr reason
  cat << 'EOF' > "$mock_claude"
#!/usr/bin/env bash
echo "Error: rate limit exceeded for Claude Pro" >&2
exit 1
EOF
  chmod +x "$mock_claude"
  set +e
  local out_quota rc_quota=0
  out_quota=$(HARNESS_CLAUDE_BIN="$mock_claude" \
    "$STAMP_GATE" review --workspace "$repo" --kind tdd 2>/dev/null)
  rc_quota=$?
  set -e
  assert_eq "42" "$rc_quota" "Failing claude -p must exit 42"
  assert_json_field "$out_quota" ".status" "claude_unavailable"
  assert_contains "$(printf '%s' "$out_quota" | jq -r '.reason')" "rate limit exceeded"
  assert_json_field "$out_quota" ".fallbackChoices.agyClaudeModel" "claude-sonnet-5-5-high"
  assert_json_field "$out_quota" ".fallbackChoices.agyDefaultModel" "gemini-4-neon-medium"

  # 5. agy -p explicit fallback (default timeout models + explicit Claude models + env scrubbing, --disable-slash-commands, and --print=<prompt>)
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
printf 'TYPESAFE_API_KEY=%s\nGITHUB_TOKEN=%s\nAGY_ARGS=%s\n' "\${TYPESAFE_API_KEY:-}" "\${GITHUB_TOKEN:-}" "\$*" > "$arg_log"
echo "Fallback review complete."
echo 'VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":0,"summary":"TDD coverage verified"}'
exit 0
EOF
  chmod +x "$mock_agy"

  local out_agy_spec out_agy_tdd out_agy_explicit
  out_agy_spec=$(TYPESAFE_API_KEY="ts_live_agy_secret" GITHUB_TOKEN="ghp_agy_secret" HARNESS_AGY_BIN="$mock_agy" \
    "$STAMP_GATE" review --workspace "$repo" --kind spec-plan --provider agy)
  assert_json_field "$out_agy_spec" ".status" "ok"
  assert_json_field "$out_agy_spec" ".provider" "agy-cli"
  assert_json_field "$out_agy_spec" ".model" "gemini-4-carbon-high"
  assert_contains "$(cat "$arg_log")" "--model gemini-4-carbon-high"
  assert_contains "$(cat "$arg_log")" "--mode plan"
  assert_contains "$(cat "$arg_log")" "--disable-slash-commands"
  assert_contains "$(cat "$arg_log")" "--print=You are performing a read-only Spec & Implementation Plan Review"
  assert_not_contains "$(cat "$arg_log")" "ts_live_agy_secret"
  assert_not_contains "$(cat "$arg_log")" "ghp_agy_secret"

  out_agy_explicit=$(HARNESS_AGY_BIN="$mock_agy" \
    "$STAMP_GATE" review --workspace "$repo" --kind tdd --provider agy --model claude-sonnet-5-5-high --effort high)
  assert_json_field "$out_agy_explicit" ".model" "claude-sonnet-5-5-high"
  assert_contains "$(cat "$arg_log")" "--model claude-sonnet-5-5-high"
  assert_contains "$(cat "$arg_log")" "--effort high"

  out_agy_tdd=$(HARNESS_AGY_BIN="$mock_agy" \
    "$STAMP_GATE" review --workspace "$repo" --kind tdd --provider agy --auto-stamp)
  assert_json_field "$out_agy_tdd" ".status" "ok"
  assert_json_field "$out_agy_tdd" ".provider" "agy-cli"
  assert_json_field "$out_agy_tdd" ".model" "gemini-4-neon-medium"
  assert_json_field "$out_agy_tdd" ".stamped" "true"
  assert_json_field "$state_dir/tdd-pass.json" ".provider" "agy-cli"
  assert_json_field "$state_dir/tdd-pass.json" ".model" "gemini-4-neon-medium"

  # 6. Fail-closed tdd stamp: PASS with non-zero critical/important gaps must be rejected
  rm -f "$state_dir/tdd-pass.json"
  if "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 1 --important-gaps 0 --provider claude-cli --model sonnet >/dev/null 2>&1; then
    echo "tdd PASS with criticalGaps=1 must be rejected" >&2
    return 1
  fi
  if "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 2 --provider claude-cli --model sonnet >/dev/null 2>&1; then
    echo "tdd PASS with importantGaps=2 must be rejected" >&2
    return 1
  fi
  [ ! -f "$state_dir/tdd-pass.json" ] || { echo "Rejected tdd PASS must not write tdd-pass.json" >&2; return 1; }

  # 7. verify-pr-stamps requires fresh tdd-pass.json on code changes; modifying code invalidates it
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Math.ts" --allow-file "tests/Math.test.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must fail when tdd-pass.json is missing on code branch" >&2
    return 1
  fi

  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  echo "export const double = (n: number) => n + n;" > "$repo/src/Math.ts"
  git -C "$repo" add src/Math.ts
  git -C "$repo" commit -m "refactor: double implementation" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Math.ts" --allow-file "tests/Math.test.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  local stale_tdd_err
  if stale_tdd_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must reject stale tdd-pass.json after code commit" >&2
    return 1
  fi
  assert_contains "$stale_tdd_err" "tdd-pass.json codeTreeSha"

  # 8. C1 & I1: --auto-stamp refuses FAIL (even 0/0), PASS with critical/important gaps, boolean gaps, missing/malformed VERDICT_JSON, and mid-review commits
  for bad_output in \
    'VERDICT_JSON: {"verdict":"FAIL","criticalGaps":0,"importantGaps":0,"summary":"fail-zero"}' \
    'VERDICT_JSON: {"verdict":"FAIL","criticalGaps":1,"importantGaps":0,"summary":"gap"}' \
    'VERDICT_JSON: {"verdict":"PASS","criticalGaps":1,"importantGaps":0,"summary":"bad-crit"}' \
    'VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":1,"summary":"bad-imp"}' \
    'VERDICT_JSON: {"verdict":"PASS","criticalGaps":false,"importantGaps":0,"summary":"bool"}' \
    'Review text without any verdict line' \
    $'Quoted earlier: VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":0,"summary":"quoted"}\nVERDICT_JSON: {not-valid-json}'
  do
    rm -f "$state_dir/tdd-pass.json"
    cat << EOF > "$mock_claude"
#!/usr/bin/env bash
cat >/dev/null
printf '%s\n' '$bad_output'
exit 0
EOF
    chmod +x "$mock_claude"
    local out_bad_auto
    out_bad_auto=$(HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd --auto-stamp)
    assert_json_field "$out_bad_auto" ".stamped" "false" "auto-stamp must refuse bad output: $bad_output"
    [ ! -f "$state_dir/tdd-pass.json" ] || { echo "Bad review must not write tdd-pass.json: $bad_output" >&2; return 1; }
  done

  # Mid-review commit invalidates auto-stamp (I8)
  rm -f "$state_dir/tdd-pass.json"
  cat << EOF > "$mock_claude"
#!/usr/bin/env bash
cat >/dev/null
echo "// mutated mid-review" >> "$repo/src/Math.ts"
git -C "$repo" add src/Math.ts
git -C "$repo" commit -m "chore: mid-review mutation" --quiet
echo 'VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":0,"summary":"ok"}'
exit 0
EOF
  chmod +x "$mock_claude"
  local out_mid_commit
  out_mid_commit=$(HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd --auto-stamp)
  assert_json_field "$out_mid_commit" ".staleDuringReview" "true"
  assert_json_field "$out_mid_commit" ".stamped" "false"
  [ ! -f "$state_dir/tdd-pass.json" ] || { echo "Mid-review commit must block auto-stamp" >&2; return 1; }

  # 9. I2 & I3: stamp-gate tdd input validation (missing counts, bad provider, leading '-' arg injection) & schema/auditedFiles verification
  if "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --provider claude-cli --model sonnet >/dev/null 2>&1; then
    echo "tdd PASS without explicit --critical-gaps/--important-gaps must fail" >&2
    return 1
  fi
  if "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider bogus --model sonnet >/dev/null 2>&1; then
    echo "tdd with invalid provider must fail" >&2
    return 1
  fi
  if "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model=-evil >/dev/null 2>&1; then
    echo "tdd with leading '-' model must fail" >&2
    return 1
  fi
  if HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd --model=-evil >/dev/null 2>&1; then
    echo "review with leading '-' model must fail" >&2
    return 1
  fi
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Math.ts" --allow-file "tests/Math.test.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --file "src/Math.ts" --file "tests/Math.test.ts"
  assert_json_field "$state_dir/tdd-pass.json" ".criticalGaps" "0"
  assert_json_field "$state_dir/tdd-pass.json" ".importantGaps" "0"
  assert_json_field "$state_dir/tdd-pass.json" ".effort" "high"
  assert_json_field "$state_dir/tdd-pass.json" ".auditedFiles[0]" "src/Math.ts"
  assert_json_field "$state_dir/tdd-pass.json" ".auditedFiles[1]" "tests/Math.test.ts"
  assert_json_field "$state_dir/tdd-pass.json" ".codeTreeSha" "$("$STAMP_GATE" tree-sha --workspace "$repo")"

  # 10. C2: verify-pr-stamps rejects FAIL 0/0, PASS with importantGaps=1, PASS with boolean gaps, and corrupt JSON (each unmasked)
  "$STAMP_GATE" tdd --workspace "$repo" --verdict FAIL --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must reject FAIL 0/0 tdd-pass.json" >&2
    return 1
  fi
  jq -c '.verdict = "PASS" | .criticalGaps = 0 | .importantGaps = 1' "$state_dir/tdd-pass.json" > "$state_dir/tdd-pass.json.tmp" && mv "$state_dir/tdd-pass.json.tmp" "$state_dir/tdd-pass.json"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must reject importantGaps=1 in tdd-pass.json" >&2
    return 1
  fi
  jq -c '.verdict = "PASS" | .criticalGaps = false | .importantGaps = 0' "$state_dir/tdd-pass.json" > "$state_dir/tdd-pass.json.tmp" && mv "$state_dir/tdd-pass.json.tmp" "$state_dir/tdd-pass.json"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must reject boolean criticalGaps in tdd-pass.json" >&2
    return 1
  fi
  printf '{corrupt-json\n' > "$state_dir/tdd-pass.json"
  if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
    echo "verify-pr-stamps must reject corrupt tdd-pass.json" >&2
    return 1
  fi

  # 11. I4 & Security: secret redaction in failure reason, claude timeout, agy error paths, and symlink-safe report write
  cat << 'EOF' > "$mock_claude"
#!/usr/bin/env bash
echo "Auth failed for Bearer secret_tok_123456789 and ts_live_abcdef1234567890" >&2
exit 1
EOF
  chmod +x "$mock_claude"
  set +e
  local out_redact rc_redact=0
  out_redact=$(HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd 2>/dev/null)
  rc_redact=$?
  set -e
  assert_eq "42" "$rc_redact"
  assert_not_contains "$out_redact" "secret_tok_123456789"
  assert_not_contains "$out_redact" "ts_live_abcdef1234567890"
  assert_contains "$out_redact" "[REDACTED]"

  # Timeout path for claude
  cat << 'EOF' > "$mock_claude"
#!/usr/bin/env bash
sleep 3
EOF
  chmod +x "$mock_claude"
  set +e
  local out_to rc_to=0
  out_to=$(HARNESS_REVIEW_TIMEOUT_SEC=1 HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd 2>/dev/null)
  rc_to=$?
  set -e
  assert_eq "42" "$rc_to"
  assert_contains "$out_to" "timed out"

  # agy failure path (exit 1)
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "agy backend unavailable" >&2
exit 1
EOF
  chmod +x "$mock_agy"
  set +e
  local out_agy_err rc_agy_err=0
  out_agy_err=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" review --workspace "$repo" --kind tdd --provider agy 2>/dev/null)
  rc_agy_err=$?
  set -e
  assert_eq "1" "$rc_agy_err"
  assert_json_field "$out_agy_err" ".status" "agy_error"

  # Symlink-safe atomic report write (symlink must be replaced, target untouched)
  local outside_target="$mock_dir/outside-sentinel.txt"
  echo "DO_NOT_OVERWRITE" > "$outside_target"
  ln -sf "$outside_target" "$state_dir/tdd-review.md"
  cat << 'EOF' > "$mock_claude"
#!/usr/bin/env bash
cat >/dev/null
echo 'Clean report'
echo 'VERDICT_JSON: {"verdict":"PASS","criticalGaps":0,"importantGaps":0,"summary":"ok"}'
exit 0
EOF
  chmod +x "$mock_claude"
  HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd >/dev/null
  assert_eq "DO_NOT_OVERWRITE" "$(cat "$outside_target")" "Atomic report write must not follow symlink target"
  [ ! -L "$state_dir/tdd-review.md" ] || { echo "Report symlink should be atomically replaced" >&2; return 1; }

  # Narrow --target review must not auto-stamp the entire branch
  rm -f "$state_dir/tdd-pass.json"
  local out_narrow_auto
  out_narrow_auto=$(HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd --target "README.md" --auto-stamp)
  assert_json_field "$out_narrow_auto" ".stamped" "false" "Narrow --target review must not auto-stamp full branch"
  [ ! -f "$state_dir/tdd-pass.json" ] || { echo "Narrow --target review must not write tdd-pass.json" >&2; return 1; }

  # Dirty working tree (uncommitted code/test edit) must block --auto-stamp
  echo "// uncommitted edit" >> "$repo/tests/Math.test.ts"
  local out_dirty_auto
  out_dirty_auto=$(HARNESS_CLAUDE_BIN="$mock_claude" "$STAMP_GATE" review --workspace "$repo" --kind tdd --auto-stamp)
  assert_json_field "$out_dirty_auto" ".dirtyWorkingTree" "true" "Uncommitted test edit must flag dirtyWorkingTree"
  assert_json_field "$out_dirty_auto" ".stamped" "false" "Dirty working tree must block --auto-stamp"
  [ ! -f "$state_dir/tdd-pass.json" ] || { echo "Dirty working tree must not write tdd-pass.json" >&2; return 1; }
  git -C "$repo" checkout -- tests/Math.test.ts

  # 12. C4 & C5: dotfile/dot-dir exemptions & deletion-only code branch still requires TDD stamp
  local dot_chk
  dot_chk=$(python3 -B -c 'import json, sys; sys.path.insert(0, sys.argv[1]); import harness_core; req, files = harness_core.requires_tdd_stamp(harness_core.Path("."), [".gitignore", ".harness-ignore", ".impeccable/cfg.json", ".superpowers/s.json", ".harness/state/x.json", "./docs/a.md", "./.github/workflows/ci.yml"]); print(json.dumps({"req": req, "files": files}))' "$REPO_ROOT/scripts/lib")
  assert_json_field "$dot_chk" ".req" "true"
  assert_eq "1" "$(printf '%s\n' "$dot_chk" | jq '.files | length')" "Only .github/workflows/ci.yml should remain non-exempt"
  assert_json_field "$dot_chk" ".files[0]" ".github/workflows/ci.yml" "Dotfile prefix must be preserved intact"

  local del_repo
  del_repo=$(make_temp_repo)
  mkdir -p "$del_repo/src"
  echo "export const x = 1;" > "$del_repo/src/Old.ts"
  git -C "$del_repo" add src/Old.ts
  git -C "$del_repo" commit -m "chore: init" --quiet
  git -C "$del_repo" checkout -b "feat/delete-only" --quiet
  git -C "$del_repo" rm -f src/Old.ts --quiet
  git -C "$del_repo" commit -m "refactor: delete Old.ts" --quiet
  "$STAMP_GATE" canon --workspace "$del_repo" --verdict PASS --allow-file "src/Old.ts"
  "$STAMP_GATE" security --workspace "$del_repo" --verdict PASS --critical 0 --important 0
  if "$STAMP_GATE" verify-pr-stamps --workspace "$del_repo" >/dev/null 2>&1; then
    echo "Deletion-only code branch must still require tdd-pass.json" >&2
    return 1
  fi
}

test_stamp_gate_swarm_coordinator_and_swarm_quota_cli() {
  export HARNESS_DISABLE_DAEMON=1
  local repo coord_file quota_file
  repo=$(make_temp_repo)
  coord_file="$repo/.harness/state/swarm/swarm-coordinator.json"
  quota_file="$repo/.harness/state/swarm/swarm-quota-wait.json"

  # 1. swarm-coordinator on / status / off
  local out_on out_st out_off
  out_on=$("$STAMP_GATE" swarm-coordinator on --workspace "$repo" --conversation-id "conv-cli" --title "CLI Swarm")
  assert_json_field "$out_on" ".active" "true"
  assert_json_field "$out_on" ".title" "CLI Swarm"
  [ -f "$coord_file" ] || { echo "Missing $coord_file" >&2; return 1; }

  out_st=$("$STAMP_GATE" swarm-coordinator status --workspace "$repo" --conversation-id "conv-cli")
  assert_json_field "$out_st" ".active" "true"
  assert_json_field "$out_st" ".conversationId" "conv-cli"
  assert_json_field "$("$STAMP_GATE" swarm-coordinator --action status --workspace "$repo" --conversation-id "conv-cli")" ".active" "true"
  assert_json_field "$("$STAMP_GATE" swarm-coordinator --action=status --workspace "$repo" --conversation-id "conv-cli")" ".active" "true"

  out_off=$("$STAMP_GATE" swarm-coordinator off --workspace "$repo" --conversation-id "conv-cli")
  assert_json_field "$out_off" ".active" "false"
  assert_json_field "$out_off" ".explicitlyDisabled" "true"

  # 2. swarm-quota pause / status / resume / clear / window inference / non-inheritance
  local out_pause out_qst out_res out_clr out_iso out_infer_5h out_infer_wk
  out_pause=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-cli" --wait-seconds 18000 --buffer-seconds 60 --window 5h --model "gemini-4-neon-high" --reason "5-hour rolling window exhausted" --member "worker-a" --member "worker-b")
  assert_json_field "$out_pause" ".status" "waiting"
  assert_json_field "$out_pause" ".window" "5h"
  assert_json_field "$out_pause" ".recommendedScheduleSeconds" "18060"
  assert_json_field "$out_pause" ".chunkedScheduleSeconds" "18060"
  assert_json_field "$out_pause" '.pausedMembers | join(",")' "worker-a,worker-b"
  [ -f "$quota_file" ] || { echo "Missing $quota_file" >&2; return 1; }

  out_qst=$("$STAMP_GATE" swarm-quota status --workspace "$repo")
  assert_json_field "$out_qst" ".status" "waiting"
  assert_json_field "$("$STAMP_GATE" swarm-quota --action status --workspace "$repo")" ".status" "waiting"
  assert_json_field "$("$STAMP_GATE" swarm-quota --action=status --workspace "$repo")" ".status" "waiting"

  # Minor: default buffer_seconds=60 when omitted + all --flag=value CLI forms
  "$STAMP_GATE" swarm-quota clear --workspace="$repo" >/dev/null
  local out_defbuf
  out_defbuf=$("$STAMP_GATE" swarm-quota pause --workspace="$repo" --conversation-id="conv-eq" --wait-seconds=100 --window=5h --model="gemini-4-neon-high" --reason="eq-test" --member="m-eq")
  assert_json_field "$out_defbuf" ".recommendedScheduleSeconds" "160" "Default buffer_seconds must be 60 when --buffer-seconds omitted"
  assert_json_field "$out_defbuf" ".conversationId" "conv-eq"
  assert_json_field "$out_defbuf" ".model" "gemini-4-neon-high"
  assert_json_field "$out_defbuf" ".reason" "eq-test"
  assert_json_field "$out_defbuf" '.pausedMembers | join(",")' "m-eq"
  assert_json_field "$("$STAMP_GATE" swarm-coordinator on --workspace="$repo" --conversation-id="conv-eq" --title="Eq Title")" ".title" "Eq Title"
  "$STAMP_GATE" swarm-coordinator off --workspace="$repo" --conversation-id="conv-eq" >/dev/null
  "$STAMP_GATE" swarm-quota clear --workspace="$repo" >/dev/null
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-cli" --wait-seconds 18000 --buffer-seconds 60 --window 5h --model "gemini-4-neon-high" --reason "5-hour rolling window exhausted" --member "worker-a" --member "worker-b" >/dev/null

  # Valid --resume-at + --buffer-seconds 60
  out_iso=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-cli" --resume-at "2030-05-01T10:00:00Z" --buffer-seconds 60 --window 5h)
  assert_json_field "$out_iso" ".resumeAt" "2030-05-01T10:01:00Z"

  # Window inference from --wait-seconds when --window omitted (<=6h -> 5h, >6h -> weekly)
  out_infer_5h=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-cli" --wait-seconds 3600 --buffer-seconds 0)
  assert_json_field "$out_infer_5h" ".window" "5h"
  out_infer_wk=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-cli" --wait-seconds 25000 --buffer-seconds 0)
  assert_json_field "$out_infer_wk" ".window" "weekly"
  assert_json_field "$out_infer_wk" ".chunkedScheduleSeconds" "21600"

  out_res=$("$STAMP_GATE" swarm-quota resume --workspace "$repo")
  assert_json_field "$out_res" ".status" "resumed"

  # New pause after resumed must NOT inherit old pausedMembers or old conversationId
  local out_fresh
  out_fresh=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --wait-seconds 10 --buffer-seconds 0 --member "worker-new")
  assert_json_field "$out_fresh" ".conversationId" "" "Fresh pause after resumed must not inherit old conversationId"
  assert_json_field "$out_fresh" '.pausedMembers | join(",")' "worker-new" "Fresh pause after resumed must not inherit old pausedMembers"

  out_clr=$("$STAMP_GATE" swarm-quota clear --workspace "$repo")
  assert_json_field "$out_clr" ".cleared" "true"
  [ ! -f "$quota_file" ] || { echo "swarm-quota clear must remove $quota_file" >&2; return 1; }

  # 3. Invalid CLI flags, conflicting --action, & missing actions fail closed without mutating state
  "$STAMP_GATE" swarm-coordinator on --workspace "$repo" --conversation-id "conv-inv" --title "Keep Me" >/dev/null
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-inv" --wait-seconds 500 --buffer-seconds 0 --window 5h >/dev/null
  local coord_snap quota_snap
  coord_snap=$(cat "$coord_file")
  quota_snap=$(cat "$quota_file")

  local bad_args
  for bad_args in \
    "swarm-quota pause --resume-at not-a-timestamp" \
    "swarm-quota pause --wait-seconds -5" \
    "swarm-quota pause --window monthly" \
    "swarm-quota pause --buffer-seconds abc" \
    "swarm-quota" \
    "swarm-quota pause --unknown-flag" \
    "swarm-quota status --action clear" \
    "swarm-quota status --action=clear" \
    "swarm-coordinator" \
    "swarm-coordinator bogus" \
    "swarm-coordinator status --action off" \
    "swarm-coordinator status --action=off"
  do
    # shellcheck disable=SC2086
    if "$STAMP_GATE" --workspace "$repo" $bad_args >/dev/null 2>&1; then
      echo "Expected failure for invalid CLI args: $bad_args" >&2
      return 1
    fi
  done
  assert_eq "$coord_snap" "$(cat "$coord_file")" "Invalid CLI args must not mutate swarm-coordinator.json"
  assert_eq "$quota_snap" "$(cat "$quota_file")" "Invalid CLI args must not mutate swarm-quota-wait.json"
  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null

  # 4. swarm-quota attempt-resume failure, security, false-positive, and mid-flight re-pause/clear coverage
  local mock_dir mock_agy env_log
  mock_dir=$(mktemp -d)
  echo "$mock_dir" >> "$_HARNESS_TEMP_TRACKER"
  mock_agy="$mock_dir/mock-agy"
  env_log="$mock_dir/agy-env.log"

  # (a) Empty conversationId & dash-prefixed conversationId (arg-injection guard + I3 backoff)
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local before_empty out_empty_cid out_empty_cid2 ep_empty first_empty_at
  before_empty=$(date +%s)
  out_empty_cid=$(HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="60" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_empty_cid" ".status" "waiting"
  assert_contains "$(printf '%s' "$out_empty_cid" | jq -r '.lastAttemptError')" "conversationId"
  ep_empty=$(printf '%s' "$out_empty_cid" | jq -r '.nextProbeEpoch | floor')
  [ "$ep_empty" -ge $((before_empty + 55)) ] || { echo "Empty cid backoff nextProbeEpoch too small: $ep_empty vs $before_empty" >&2; return 1; }
  [ -n "$(printf '%s' "$out_empty_cid" | jq -r '.resumeAt')" ] || { echo "Expected resumeAt on empty cid backoff" >&2; return 1; }
  first_empty_at=$(printf '%s' "$out_empty_cid" | jq -r '.lastAttemptAt')
  out_empty_cid2=$(HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="60" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_empty_cid2" ".status" "waiting"
  assert_json_field "$out_empty_cid2" ".nextProbeEpoch" "$(printf '%s' "$out_empty_cid" | jq -r '.nextProbeEpoch')"
  assert_json_field "$quota_file" ".lastAttemptAt" "$first_empty_at" "Immediate retry after invalid cid must respect backoff without mutating lastAttemptAt"

  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "-evil-flag" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local before_dash out_dash_cid out_dash_cid2 ep_dash first_dash_at
  before_dash=$(date +%s)
  out_dash_cid=$(HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="60" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_dash_cid" ".status" "waiting"
  assert_contains "$(printf '%s' "$out_dash_cid" | jq -r '.lastAttemptError')" "conversationId"
  ep_dash=$(printf '%s' "$out_dash_cid" | jq -r '.nextProbeEpoch | floor')
  [ "$ep_dash" -ge $((before_dash + 55)) ] || { echo "Dash cid backoff nextProbeEpoch too small: $ep_dash vs $before_dash" >&2; return 1; }
  [ -n "$(printf '%s' "$out_dash_cid" | jq -r '.resumeAt')" ] || { echo "Expected resumeAt on dash cid backoff" >&2; return 1; }
  first_dash_at=$(printf '%s' "$out_dash_cid" | jq -r '.lastAttemptAt')
  out_dash_cid2=$(HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="60" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_dash_cid2" ".status" "waiting"
  assert_json_field "$out_dash_cid2" ".nextProbeEpoch" "$(printf '%s' "$out_dash_cid" | jq -r '.nextProbeEpoch')"
  assert_json_field "$quota_file" ".lastAttemptAt" "$first_dash_at" "Immediate retry after dash cid must respect backoff without mutating lastAttemptAt"

  # (b) Missing agy binary -> waiting + backoff nextProbeEpoch
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local before_no_bin out_no_bin ep_no_bin
  before_no_bin=$(date +%s)
  out_no_bin=$(PATH="/usr/bin:/bin" HARNESS_AGY_BIN="" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="60" \
    "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_no_bin" ".status" "waiting"
  assert_contains "$(printf '%s' "$out_no_bin" | jq -r '.lastAttemptError')" "not found"
  ep_no_bin=$(printf '%s' "$out_no_bin" | jq -r '.nextProbeEpoch | floor')
  [ "$ep_no_bin" -ge $((before_no_bin + 55)) ] || { echo "Missing agy backoff nextProbeEpoch too small: $ep_no_bin vs $before_no_bin" >&2; return 1; }

  # (c) Timeout -> waiting + backoff (~30s, NOT parsed as explicit reset)
  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
sleep 2
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local before_to out_to ep_to
  before_to=$(date +%s)
  out_to=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_RESUME_TIMEOUT_SEC="0.3" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="30" \
    "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_to" ".status" "waiting"
  assert_contains "$(printf '%s' "$out_to" | jq -r '.lastAttemptError')" "timed out"
  ep_to=$(printf '%s' "$out_to" | jq -r '.nextProbeEpoch | floor')
  [ "$ep_to" -ge $((before_to + 25)) ] && [ "$ep_to" -le $((before_to + 45)) ] \
    || { echo "Timeout backoff nextProbeEpoch expected ~30s (got $((ep_to - before_to))s)" >&2; return 1; }

  # (d) exit 0 with quota error in stderr -> MUST fail & backoff; exit 1 with secrets -> redacted
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "429 RESOURCE_EXHAUSTED: quota exceeded" >&2
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_e0_q
  out_e0_q=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="30" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_e0_q" ".status" "waiting"

  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "Internal error sk-secretkey999 ghp_secretTok123456789 AIzaSyDummyKey123456789 Bearer tok_abc1234567890 Bearer abc+/=12345678" >&2
exit 1
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_e1_nq redacted_err
  out_e1_nq=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="30" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_e1_nq" ".status" "waiting"
  redacted_err=$(printf '%s' "$out_e1_nq" | jq -r '.lastAttemptError')
  assert_not_contains "$redacted_err" "sk-secretkey999" "Secret in lastAttemptError must be redacted"
  assert_not_contains "$redacted_err" "ghp_secretTok123456789" "ghp_ token in lastAttemptError must be redacted"
  assert_not_contains "$redacted_err" "AIzaSyDummyKey123456789" "AIza key in lastAttemptError must be redacted"
  assert_not_contains "$redacted_err" "tok_abc1234567890" "Bearer token in lastAttemptError must be redacted"
  assert_not_contains "$redacted_err" "abc+/=12345678" "Base64 Bearer token in lastAttemptError must be redacted"

  # (e) Explicit reset in error + exponential backoff + env scrubbing + prose non-false-positive
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
printf 'TYPESAFE=%s GITHUB=%s OPENAI=%s GH=%s CLAUDECODE=%s\n' "\${TYPESAFE_API_KEY:-}" "\${GITHUB_TOKEN:-}" "\${OPENAI_API_KEY:-}" "\${GH_TOKEN:-}" "\${CLAUDECODE:-}" > "$env_log"
echo "The 5-hour usage limit has reset; all workers resumed."
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_prose
  out_prose=$(TYPESAFE_API_KEY="ts_live_12345678" GITHUB_TOKEN="ghp_1234567890abcdef" OPENAI_API_KEY="sk-openai123456" GH_TOKEN="ghp_testscrub12345" CLAUDECODE="1" \
    HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_prose" ".status" "resumed" "Prose mentioning usage limit without error prefix must succeed"
  assert_eq "TYPESAFE= GITHUB= OPENAI= GH= CLAUDECODE=" "$(cat "$env_log")" "All sensitive env vars must be scrubbed before invoking agy"

  # (f) CRITICAL: Mid-flight re-pause by coordinator inside agy must NOT be overwritten to resumed on exit 0
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
"$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --resume-at "2031-01-01T00:00:00Z" --buffer-seconds 0 --window weekly >/dev/null
echo "Re-paused until 2031-01-01T00:00:00Z"
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_repause
  out_repause=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_repause" ".status" "waiting" "Mid-flight re-pause must stay waiting (not overwritten to resumed)"
  assert_json_field "$out_repause" ".resumeAt" "2031-01-01T00:00:00Z"
  assert_json_field "$quota_file" ".status" "waiting"

  # (g) Mid-flight clear by agy keeps file cleared on exit 0
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
"$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_mid_clr
  out_mid_clr=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_mid_clr" ".status" "cleared"
  [ ! -f "$quota_file" ] || { echo "Mid-flight clear must keep swarm-quota-wait.json deleted" >&2; return 1; }

  # (h) C2: Early attempt-resume before nextProbeEpoch does NOT invoke agy and stays waiting
  local invoked_flag="$mock_dir/agy.invoked"
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
touch "$invoked_flag"
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 600 --buffer-seconds 0 >/dev/null
  local out_early
  out_early=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_early" ".status" "waiting"
  [ ! -f "$invoked_flag" ] || { echo "attempt-resume before nextProbeEpoch must not invoke agy" >&2; return 1; }

  # (i) I5: Re-pausing during active wait preserves conversationId, model, pausedMembers, pausedAt, attemptCount
  jq '.model = "gemini-4-neon-high" | .pausedMembers = ["worker-a"] | .attemptCount = 2 | .pausedAt = "2026-01-01T00:00:00Z"' \
    "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  local out_active_repause
  out_active_repause=$("$STAMP_GATE" swarm-quota pause --workspace "$repo" --wait-seconds 300 --buffer-seconds 0 --member "worker-b")
  assert_json_field "$out_active_repause" ".conversationId" "conv-r" "Active-wait re-pause must keep conversationId"
  assert_json_field "$out_active_repause" ".model" "gemini-4-neon-high" "Active-wait re-pause must keep model"
  assert_json_field "$out_active_repause" '.pausedMembers | join(",")' "worker-a,worker-b" "Active-wait re-pause must merge pausedMembers"
  assert_json_field "$out_active_repause" ".pausedAt" "2026-01-01T00:00:00Z" "Active-wait re-pause must keep pausedAt"
  assert_json_field "$out_active_repause" ".attemptCount" "2" "Active-wait re-pause must keep attemptCount"

  # (j) I6: Exit 0 with quota error on stdout must fail & stay waiting
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "Error: 429 RESOURCE_EXHAUSTED quota exceeded"
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_stdout_q
  out_stdout_q=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="30" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_stdout_q" ".status" "waiting" "Stdout quota error on exit 0 must keep waiting"

  # (k) C3: Explicit reset in stderr & capped exponential backoff computation (clear prior wait first)
  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "429 RESOURCE_EXHAUSTED: resets in 120s" >&2
exit 1
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local before_ep out_exp_rst next_ep_rst
  before_ep=$(date +%s)
  out_exp_rst=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="10" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_exp_rst" ".status" "waiting"
  assert_json_field "$out_exp_rst" ".attemptCount" "1"
  next_ep_rst=$(printf '%s' "$out_exp_rst" | jq -r '.nextProbeEpoch | floor')
  [ "$next_ep_rst" -ge $((before_ep + 100)) ] || { echo "Expected explicit reset nextProbeEpoch >= $((before_ep + 100)), got $next_ep_rst" >&2; return 1; }

  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  cat << 'EOF' > "$mock_agy"
#!/usr/bin/env bash
echo "503 Service overloaded" >&2
exit 1
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local b1 b2 b3 o1 o2 o3 d1 d2 d3
  b1=$(date +%s)
  o1=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="2" HARNESS_SWARM_QUOTA_MAX_BACKOFF_SEC="5" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  d1=$(printf '%s' "$o1" | jq -r --argjson b "$b1" '(.nextProbeEpoch - $b) | round')
  [ "$d1" -ge 1 ] && [ "$d1" -le 4 ] || { echo "Backoff attempt 1 expected ~2s, got ${d1}s" >&2; return 1; }

  jq '.nextProbeEpoch = 1' "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  b2=$(date +%s)
  o2=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="2" HARNESS_SWARM_QUOTA_MAX_BACKOFF_SEC="5" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  d2=$(printf '%s' "$o2" | jq -r --argjson b "$b2" '(.nextProbeEpoch - $b) | round')
  [ "$d2" -ge 3 ] && [ "$d2" -le 6 ] || { echo "Backoff attempt 2 expected ~4s, got ${d2}s" >&2; return 1; }

  jq '.nextProbeEpoch = 1' "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  b3=$(date +%s)
  o3=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_QUOTA_DEFAULT_PROBE_SEC="2" HARNESS_SWARM_QUOTA_MAX_BACKOFF_SEC="5" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  d3=$(printf '%s' "$o3" | jq -r --argjson b "$b3" '(.nextProbeEpoch - $b) | round')
  [ "$d3" -ge 4 ] && [ "$d3" -le 7 ] || { echo "Backoff attempt 3 expected capped ~5s (not 8s), got ${d3}s" >&2; return 1; }

  # (l) I7: Direct attempt-resume against fresh 'resuming' state must skip agy & preserve token
  rm -f "$invoked_flag"
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
touch "$invoked_flag"
exit 0
EOF
  chmod +x "$mock_agy"
  local now_fresh
  now_fresh=$(date +%s)
  jq --argjson n "$now_fresh" '.status = "resuming" | .resumingStartedAtEpoch = $n | .resumingToken = "fresh-tok"' \
    "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  local out_fresh_res
  out_fresh_res=$(HARNESS_AGY_BIN="$mock_agy" HARNESS_SWARM_STALE_RESUMING_SEC="60" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_fresh_res" ".status" "resuming"
  assert_json_field "$out_fresh_res" ".resumingToken" "fresh-tok"
  [ ! -f "$invoked_flag" ] || { echo "Fresh resuming state must skip duplicate agy invocation" >&2; return 1; }

  # Zero resumingStartedAtEpoch is treated as stale and recovers cleanly
  jq '.status = "resuming" | .resumingStartedAtEpoch = 0 | .resumingToken = "zero-tok"' \
    "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  local out_zero_rec
  out_zero_rec=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_zero_rec" ".status" "resumed" "Zero resumingStartedAtEpoch must be recovered as stale"

  # Token mismatch during agy flight must preserve overriding resuming state
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
jq '.resumingToken = "other-worker-tok"' "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-r" --wait-seconds 0 --buffer-seconds 0 >/dev/null
  local out_tok_mis
  out_tok_mis=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_tok_mis" ".status" "resuming"
  assert_json_field "$out_tok_mis" ".resumingToken" "other-worker-tok"

  # (m) I9, I4 & Minor: Duration parsing, ISO offsets, window boundaries, and isolated quota error patterns
  PYTHONPATH="$REPO_ROOT/scripts/lib" python3 - << 'PYEOF'
import harness_core
now = 1700000000.0
ep, ex = harness_core.parse_quota_reset_epoch("try again in 45m", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 2700.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("retry after 90s", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 90.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("2 saat 30 dakika sonra", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 9000.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("1 gün 30 saniye", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 86430.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("1h30m", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 5400.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("3d4h", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 273600.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("resets in 2 hours", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 7200.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("resets in 15 minutes", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 900.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("resets in 45 seconds", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 45.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("3 hrs 20 mins 10 secs", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 12010.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("timeout 10s, resets in 5 minutes", now_epoch=now, buffer_sec=0)
assert ex and ep == now + 300.0, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("agy --conversation timed out after 120.0s", now_epoch=now, buffer_sec=0)
assert not ex, (ep, ex)
ep, ex = harness_core.parse_quota_reset_epoch("5h quota exceeded", now_epoch=now, buffer_sec=0)
assert not ex, (ep, ex)
import time as _redos_time
t0_redos = _redos_time.monotonic()
harness_core.parse_quota_reset_epoch("1h  " * 40 + "quota", now_epoch=now, buffer_sec=0)
redos_elapsed = _redos_time.monotonic() - t0_redos
assert redos_elapsed < 0.2, f"parse_quota_reset_epoch ReDoS regression: took {redos_elapsed:.3f}s"
assert harness_core.SECRET_REDACT_RE.search("sk_live_abcdefgh123456") is not None
assert harness_core.SECRET_REDACT_RE.search("github_pat_abcdef123456") is not None
assert harness_core._stale_resuming_threshold_sec(120.0) == 150.0

ep_z, ex_z = harness_core.parse_quota_reset_epoch("2030-11-27T04:00:00Z", now_epoch=now, buffer_sec=0)
ep_off, ex_off = harness_core.parse_quota_reset_epoch("2030-11-27T07:00:00+03:00", now_epoch=now, buffer_sec=0)
ep_naive, ex_naive = harness_core.parse_quota_reset_epoch("2030-11-27T04:00:00", now_epoch=now, buffer_sec=0)
assert ex_z and ex_off and ex_naive and abs(ep_z - ep_off) < 0.001 and abs(ep_z - ep_naive) < 0.001, (ep_z, ep_off, ep_naive)

assert harness_core.classify_quota_window("", wait_seconds=21600) == "5h"
assert harness_core.classify_quota_window("", wait_seconds=21601) == "weekly"
assert harness_core.classify_quota_window("haftalık kota window") == "weekly"
assert harness_core.classify_quota_window("resets in 7d") == "weekly"
assert harness_core.classify_quota_window("5 saat limit window") == "5h"

for pos in (
    "out of quota",
    "insufficient quota",
    "rate limit hit",
    "too many requests",
    "capacity exhausted",
    "usage limit reached",
    "HTTP 429 returned",
    "weekly quota exceeded",
    "5-hour limit reached",
):
    assert harness_core.is_quota_exhausted_error(pos), f"Expected quota match for: {pos}"

for neg in ("connection refused", "syntax error", "4290 items processed", "rate of change"):
    assert not harness_core.is_quota_exhausted_error(neg), f"Unexpected quota match for: {neg}"
PYEOF

  # (n) I1: Conversation ID fallback from HARNESS_CONVERSATION_ID & ANTIGRAVITY_CONVERSATION_ID, and CLI override
  HARNESS_CONVERSATION_ID="conv-env-h" "$STAMP_GATE" swarm-coordinator on --workspace "$repo" --title "Env H" >/dev/null
  assert_json_field "$coord_file" '.coordinators["conv-env-h"].active' "true" "HARNESS_CONVERSATION_ID fallback must register coordinator"
  ANTIGRAVITY_CONVERSATION_ID="conv-env-a" "$STAMP_GATE" swarm-coordinator on --workspace "$repo" --title "Env A" >/dev/null
  assert_json_field "$coord_file" '.coordinators["conv-env-a"].active' "true" "ANTIGRAVITY_CONVERSATION_ID fallback must register coordinator"

  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  ANTIGRAVITY_CONVERSATION_ID="conv-env-q" "$STAMP_GATE" swarm-quota pause --workspace "$repo" --wait-seconds 60 --buffer-seconds 0 >/dev/null
  assert_json_field "$quota_file" ".conversationId" "conv-env-q" "ANTIGRAVITY_CONVERSATION_ID fallback must populate swarm-quota pause"

  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  ANTIGRAVITY_CONVERSATION_ID="conv-env-q" "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-explicit" --wait-seconds 60 --buffer-seconds 0 >/dev/null
  assert_json_field "$quota_file" ".conversationId" "conv-explicit" "Explicit --conversation-id must override env fallback"

  # (o) Minor: Non-executable HARNESS_AGY_BIN triggers OSError branch safely
  if _should_skip_nonexec_mode_for_root; then
    :
  else
    local nonexec_bin="$mock_dir/not-exec-agy"
    printf '#!/usr/bin/env bash\necho nope\n' > "$nonexec_bin"
    chmod 0644 "$nonexec_bin"
    "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
    "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-os" --wait-seconds 0 --buffer-seconds 0 >/dev/null
    local out_oserr
    out_oserr=$(HARNESS_AGY_BIN="$nonexec_bin" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
    assert_json_field "$out_oserr" ".status" "waiting"
    assert_contains "$(printf '%s' "$out_oserr" | jq -r '.lastAttemptError')" "Failed to execute agy CLI"
  fi

  # (l2) I4: Already-resumed state with past nextProbeEpoch must NOT re-launch agy
  rm -f "$invoked_flag"
  jq '.status = "resumed" | .nextProbeEpoch = 1' "$quota_file" > "$quota_file.tmp" && mv "$quota_file.tmp" "$quota_file"
  local out_already_res
  out_already_res=$(HARNESS_AGY_BIN="$mock_agy" "$STAMP_GATE" swarm-quota attempt-resume --workspace "$repo")
  assert_json_field "$out_already_res" ".status" "resumed"
  [ ! -f "$invoked_flag" ] || { echo "Already-resumed wait must not re-invoke agy even when nextProbeEpoch is in the past" >&2; return 1; }

  # (p) I5/I8: Release-file barrier concurrency test for attempt_swarm_quota_resume and lock-overlap test for register_swarm_coordinator
  local conc_count="$mock_dir/conc.count"
  local conc_cwd_log="$mock_dir/conc.cwd"
  local conc_started="$mock_dir/conc.started"
  local conc_release="$mock_dir/conc.release"
  cat << EOF > "$mock_agy"
#!/usr/bin/env bash
echo "\$(pwd -P) | \$*" >> "$conc_cwd_log"
echo x >> "$conc_count"
touch "$conc_started"
tries=0
while [ ! -f "$conc_release" ] && [ "\$tries" -lt 200 ]; do
  sleep 0.02
  tries=\$((tries + 1))
done
exit 0
EOF
  chmod +x "$mock_agy"
  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-conc" --model "gemini-4-neon-high" --wait-seconds 0 --buffer-seconds 0 >/dev/null

  HARNESS_AGY_BIN="$mock_agy" CONC_REPO="$repo" CONC_COUNT="$conc_count" CONC_CWD="$conc_cwd_log" \
    CONC_STARTED="$conc_started" CONC_RELEASE="$conc_release" PYTHONPATH="$REPO_ROOT/scripts/lib" python3 - << 'PYEOF'
import fcntl, os, threading, time
from pathlib import Path
import harness_core

ws = Path(os.environ["CONC_REPO"])
started_p = Path(os.environ["CONC_STARTED"])
release_p = Path(os.environ["CONC_RELEASE"])

# I7 / I3: Deterministic lock-exclusion proof using flock-entry + critical-section Events
t1_in_lock = threading.Event()
t1_release = threading.Event()
t2_trying = threading.Event()
t2_entered = threading.Event()
orig_read = harness_core.read_json_file
orig_flock = fcntl.flock
t1_tid = None

def gated_quota_flock(fd, op):
    if t1_tid is not None and threading.get_ident() != t1_tid and (op & fcntl.LOCK_EX):
        t2_trying.set()
    return orig_flock(fd, op)

def gated_quota_read(path: Path):
    data = orig_read(path)
    if path.name == "swarm-quota-wait.json":
        cur_tid = threading.get_ident()
        if t1_tid is not None and cur_tid == t1_tid and not t1_in_lock.is_set():
            t1_in_lock.set()
            assert t1_release.wait(timeout=5), "Timed out releasing quota lock gate"
        elif t1_tid is not None and cur_tid != t1_tid:
            t2_entered.set()
    return data

res_lock_gate = []
def lock_holder_resume():
    global t1_tid
    t1_tid = threading.get_ident()
    res_lock_gate.append(harness_core.attempt_swarm_quota_resume(ws))

release_p.write_text("go")
fcntl.flock = gated_quota_flock
harness_core.read_json_file = gated_quota_read
try:
    th1 = threading.Thread(target=lock_holder_resume)
    th1.start()
    assert t1_in_lock.wait(timeout=5), "Thread 1 did not enter quota lock critical section"
    th2 = threading.Thread(target=lambda: res_lock_gate.append(harness_core.attempt_swarm_quota_resume(ws)))
    th2.start()
    assert t2_trying.wait(timeout=5), "Thread 2 never reached fcntl.flock acquisition"
    assert not t2_entered.wait(timeout=0.1), "Thread 2 entered quota read while Thread 1 held flock!"
    t1_release.set()
    th1.join(timeout=5)
    th2.join(timeout=5)
    assert not th1.is_alive() and not th2.is_alive()
    assert t2_entered.is_set(), "Thread 2 did not enter quota read after lock release"
finally:
    harness_core.read_json_file = orig_read
    fcntl.flock = orig_flock

Path(os.environ["CONC_COUNT"]).write_text("")
Path(os.environ["CONC_CWD"]).write_text("")
started_p.unlink(missing_ok=True)
release_p.unlink(missing_ok=True)
harness_core.clear_swarm_quota_wait(ws)
harness_core.record_swarm_quota_pause(ws, conversation_id="conv-conc", model="gemini-4-neon-high", wait_seconds=0, buffer_seconds=0)

barrier = threading.Barrier(4)
results = []
res_lock = threading.Lock()
def worker_resume():
    barrier.wait(timeout=5)
    out = harness_core.attempt_swarm_quota_resume(ws)
    with res_lock:
        results.append(out)

threads = [threading.Thread(target=worker_resume) for _ in range(4)]
for t in threads:
    t.start()

# Wait until winner is inside mock_agy AND all 3 peers have already returned ("resuming")
deadline = time.monotonic() + 4.0
while time.monotonic() < deadline:
    with res_lock:
        done_n = len(results)
    if started_p.exists() and done_n >= 3:
        break
    time.sleep(0.01)

assert started_p.exists(), "Winner thread never reached mock agy"
with res_lock:
    assert len(results) == 3 and all(r.get("status") == "resuming" for r in results), results

release_p.write_text("go")
for t in threads:
    t.join(timeout=5)
    assert not t.is_alive(), "Concurrent resume thread timed out"

final_state = harness_core.get_swarm_quota_state(ws)
assert final_state.get("status") == "resumed", final_state
assert final_state.get("resumedAt"), final_state
lines = Path(os.environ["CONC_COUNT"]).read_text().splitlines()
assert len(lines) == 1, f"Expected exactly 1 concurrent agy launch, got {len(lines)}: {lines}"
cwd_line = Path(os.environ["CONC_CWD"]).read_text()
assert str(ws.resolve()) in cwd_line and "--conversation conv-conc" in cwd_line and "--print=[SWARM_QUOTA_AUTO_RESUME]" in cwd_line and "gemini-4-neon-high" in cwd_line, cwd_line

# I7 / I3: Event-gated lock-exclusion test for register_swarm_coordinator with flock-entry barrier (plus 6-thread completion)
c1_in = threading.Event()
c1_rel = threading.Event()
c2_trying = threading.Event()
c2_in = threading.Event()
c1_tid = None

def gated_coord_flock(fd, op):
    if c1_tid is not None and threading.get_ident() != c1_tid and (op & fcntl.LOCK_EX):
        c2_trying.set()
    return orig_flock(fd, op)

def gated_coord_read(path: Path):
    data = orig_read(path)
    if path.name == "swarm-coordinator.json":
        cur_tid = threading.get_ident()
        if c1_tid is not None and cur_tid == c1_tid and not c1_in.is_set():
            c1_in.set()
            assert c1_rel.wait(timeout=5), "Timed out releasing coordinator lock gate"
        elif c1_tid is not None and cur_tid != c1_tid:
            c2_in.set()
    return data

def reg_holder():
    global c1_tid
    c1_tid = threading.get_ident()
    harness_core.register_swarm_coordinator(ws, conversation_id="conv-conc-w", active=True, worker_name="w-gate")

fcntl.flock = gated_coord_flock
harness_core.read_json_file = gated_coord_read
try:
    ch1 = threading.Thread(target=reg_holder)
    ch1.start()
    assert c1_in.wait(timeout=5), "Coordinator Thread 1 did not enter flock critical section"
    ch2 = threading.Thread(target=lambda: harness_core.register_swarm_coordinator(ws, conversation_id="conv-conc-w", active=True, worker_name="w-peer"))
    ch2.start()
    assert c2_trying.wait(timeout=5), "Coordinator Thread 2 never reached fcntl.flock acquisition"
    assert not c2_in.wait(timeout=0.1), "Thread 2 entered coordinator read while Thread 1 held flock!"
    c1_rel.set()
    ch1.join(timeout=5)
    ch2.join(timeout=5)
    assert not ch1.is_alive() and not ch2.is_alive()
    assert c2_in.is_set(), "Thread 2 did not enter coordinator read after lock release"
finally:
    harness_core.read_json_file = orig_read
    fcntl.flock = orig_flock

w_barrier = threading.Barrier(6)
def worker_reg(idx: int):
    w_barrier.wait(timeout=5)
    harness_core.register_swarm_coordinator(ws, conversation_id="conv-conc-w", active=True, worker_name=f"w-{idx}")

w_threads = [threading.Thread(target=worker_reg, args=(i,)) for i in range(6)]
for t in w_threads:
    t.start()
for t in w_threads:
    t.join(timeout=5)
    assert not t.is_alive(), "Concurrent coordinator registration thread timed out"

coord_status = harness_core.get_swarm_coordinator_status(ws, conversation_id="conv-conc-w")
workers = set(coord_status.get("workers", []))
assert {"w-gate", "w-peer", *(f"w-{i}" for i in range(6))}.issubset(workers), coord_status

# Reason truncation (<= 500 chars), negative wait_seconds validation, and _safe_float non-finite guard
assert harness_core._safe_float("nan", 7.5) == 7.5
assert harness_core._safe_float("inf", 7.5) == 7.5
assert harness_core._safe_float("-inf", 7.5) == 7.5
import tempfile
with tempfile.TemporaryDirectory() as tmp_q:
    tmp_ws = Path(tmp_q)
    rec = harness_core.record_swarm_quota_pause(tmp_ws, wait_seconds=10, buffer_seconds=0, reason="x" * 600)
    assert len(rec["reason"]) <= 500, len(rec["reason"])
    try:
        harness_core.record_swarm_quota_pause(tmp_ws, wait_seconds=-1)
        raise AssertionError("Expected ValueError for wait_seconds=-1")
    except ValueError:
        pass
PYEOF
}

test_security_tree_sha_ignores_tests_and_docs_but_invalidates_on_runtime_surfaces() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local parent_dir bare_remote repo
  parent_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-secsha.XXXXXX")
  echo "$parent_dir" >> "$_HARNESS_TEMP_TRACKER"
  bare_remote="$parent_dir/remote.git"
  git init --bare --quiet "$bare_remote"

  repo=$(make_temp_repo)
  git -C "$repo" remote add origin "$bare_remote"

  # 1. Unborn repo returns UNBORN across bash helper, CLI subcommand, and python core
  assert_eq "UNBORN" "$(harness_security_tree_sha "$repo")" "Unborn repo must return UNBORN from harness_security_tree_sha"
  assert_eq "UNBORN" "$("$STAMP_GATE" security-tree-sha --workspace "$repo")" "Unborn repo must return UNBORN from security-tree-sha CLI"
  local py_unborn
  py_unborn=$(python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.compute_security_tree_sha(Path(sys.argv[2])))' "$REPO_ROOT/scripts/lib" "$repo")
  assert_eq "UNBORN" "$py_unborn" "Unborn repo must return UNBORN from compute_security_tree_sha"
  local unborn_pass_err
  if unborn_pass_err=$("$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo" 2>&1); then
    echo "security --verdict PASS on UNBORN repo must fail" >&2
    return 1
  fi
  assert_contains "$unborn_pass_err" "UNBORN" "UNBORN security PASS error should mention UNBORN"
  [ ! -f "$(harness_state_dir "$repo")/security-pass.json" ] || { echo "UNBORN PASS rejection must not write security-pass.json" >&2; return 1; }

  # 2. Seed main and create feature branch with runtime/enforcement surfaces
  cat <<'EOF' > "$repo/README.md"
# Repo

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Test** | Deneme |
EOF
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init main" --quiet
  git -C "$repo" push -u origin main --quiet
  git -C "$repo" checkout -b "feat/sec-sha" --quiet

  mkdir -p "$repo/scripts" "$repo/sidecars" "$repo/rules" "$repo/agents" "$repo/hooks" "$repo/src"
  echo '#!/usr/bin/env bash' > "$repo/scripts/guard.sh"
  echo 'def run(): return 1' > "$repo/sidecars/daemon.py"
  echo '# Rules' > "$repo/rules/AGENTS.md"
  echo '# Reviewer' > "$repo/agents/security-reviewer.md"
  echo '{"hooks":{}}' > "$repo/hooks/hooks.json"
  echo 'export const v = 1;' > "$repo/src/app.ts"
  git -C "$repo" add scripts sidecars rules agents hooks src
  git -C "$repo" commit -m "feat: add runtime surfaces" --quiet

  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"

  local state_dir sec_sha_initial code_sha_initial
  state_dir=$(harness_state_dir "$repo")
  sec_sha_initial=$("$STAMP_GATE" security-tree-sha --workspace "$repo")
  code_sha_initial=$("$STAMP_GATE" tree-sha --workspace "$repo")
  assert_eq "$sec_sha_initial" "$(harness_security_tree_sha "$repo")" "CLI security-tree-sha must match common.sh helper"
  assert_json_field "$state_dir/security-pass.json" ".securityTreeSha" "$sec_sha_initial" "security-pass.json must bind securityTreeSha"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # 3. Modify/add ONLY excluded paths -> codeTreeSha changes, securityTreeSha stays identical!
  mkdir -p "$repo/tests" "$repo/docs/superpowers/specs" "$repo/docs/superpowers/plans" "$repo/docs/walkthroughs" "$repo/docs/canon"
  echo 'assert_ok() { return 0; }' > "$repo/tests/test-unit.sh"
  printf '# Spec\n\n## Teknik Terimler Sözlüğü\n\n- **Spec**: Tasarım\n' > "$repo/docs/superpowers/specs/2026-12-02-s.md"
  printf '# Plan\n\n## Teknik Terimler Sözlüğü\n\n- **Plan**: Plan\n' > "$repo/docs/superpowers/plans/2026-12-02-p.md"
  printf '# Walkthrough\n\n## Teknik Terimler Sözlüğü\n\n- **WT**: Özet\n' > "$repo/docs/walkthroughs/2026-12-02-w.md"
  printf '# Lessons\n\n## Teknik Terimler Sözlüğü\n\n- **Ders**: Kural\n' > "$repo/docs/canon/lessons.md"
  printf '# Parking Lot\n- Deferred\n' > "$repo/docs/parking-lot.md"
  printf '\nExtra doc prose\n' >> "$repo/README.md"
  git -C "$repo" add tests docs README.md
  git -C "$repo" commit -m "test(docs): update tests and documentation only" --quiet

  assert_eq "$sec_sha_initial" "$("$STAMP_GATE" security-tree-sha --workspace "$repo")" "tests/* and docs/* edits must NOT alter securityTreeSha"
  if [ "$("$STAMP_GATE" tree-sha --workspace "$repo")" = "$code_sha_initial" ]; then
    echo "tests/* and docs/superpowers/* edits MUST still alter codeTreeSha" >&2
    return 1
  fi

  # Before re-stamping canon/tdd, verify-pr-stamps fails ONLY due to canon codeTreeSha
  local stale_canon_err=""
  if stale_canon_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
    echo "verify-pr-stamps must fail when canon codeTreeSha is stale" >&2
    return 1
  fi
  assert_contains "$stale_canon_err" "canon-pass.json codeTreeSha" "Expected stale canon-pass.json error after test/doc commit"

  # Re-stamp ONLY canon & tdd (leaving security-pass.json untouched) -> verify-pr-stamps PASSES!
  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"
  "$STAMP_GATE" verify-pr-stamps --workspace "$repo"

  # 4. Modifying runtime/enforcement files MUST invalidate securityTreeSha and block verify-pr-stamps
  local surf
  for surf in "scripts/guard.sh" "sidecars/daemon.py" "rules/AGENTS.md" "agents/security-reviewer.md" "hooks/hooks.json"; do
    printf '# change\n' >> "$repo/$surf"
    git -C "$repo" add "$surf"
    git -C "$repo" commit -m "chore: touch $surf" --quiet
    if [ "$("$STAMP_GATE" security-tree-sha --workspace "$repo")" = "$sec_sha_initial" ]; then
      echo "Changing runtime surface $surf must change securityTreeSha" >&2
      return 1
    fi
    "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
    "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"
    local sec_err=""
    if sec_err=$("$STAMP_GATE" verify-pr-stamps --workspace "$repo" 2>&1); then
      echo "verify-pr-stamps must fail when runtime surface $surf changed without re-stamping security" >&2
      return 1
    fi
    assert_contains "$sec_err" "security-pass.json securityTreeSha" "Failure must report stale security-pass.json securityTreeSha after touching $surf"
    "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
    "$STAMP_GATE" verify-pr-stamps --workspace "$repo"
    sec_sha_initial=$("$STAMP_GATE" security-tree-sha --workspace "$repo")
  done

  # 5. Near-miss paths (NOT excluded!) + non-ASCII UTF-8 paths under core.quotePath=false must alter securityTreeSha & preserve sh/py parity
  mkdir -p "$repo/docs" "$repo/tests-utils" "$repo/sub/tests"
  echo '# Guide' > "$repo/docs/guide.md"
  echo 'echo helper' > "$repo/tests-utils/helper.sh"
  echo 'echo nested test' > "$repo/sub/tests/unit.sh"
  echo '# Nested README' > "$repo/sub/README.md"
  echo 'export const v = 2;' > "$repo/src/app.ts"
  echo 'export const tr = 1;' > "$repo/src/modül.ts"
  git -C "$repo" config core.quotePath false
  local nm_file
  for nm_file in "docs/guide.md" "tests-utils/helper.sh" "sub/tests/unit.sh" "sub/README.md" "src/app.ts" "src/modül.ts"; do
    git -C "$repo" add "$nm_file"
    git -C "$repo" commit -m "chore: touch near-miss $nm_file" --quiet
    local cur_sec_sh cur_sec_py cur_code_sh cur_code_py
    cur_sec_sh=$(harness_security_tree_sha "$repo")
    cur_code_sh=$(harness_code_tree_sha "$repo")
    cur_sec_py=$(python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.compute_security_tree_sha(Path(sys.argv[2])))' "$REPO_ROOT/scripts/lib" "$repo")
    cur_code_py=$(python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.compute_code_tree_sha(Path(sys.argv[2])))' "$REPO_ROOT/scripts/lib" "$repo")
    assert_eq "$cur_sec_py" "$cur_sec_sh" "Bash/Python securityTreeSha parity mismatch on $nm_file"
    assert_eq "$cur_code_py" "$cur_code_sh" "Bash/Python codeTreeSha parity mismatch on $nm_file"
    if [ "$cur_sec_py" = "$sec_sha_initial" ]; then
      echo "Near-miss path $nm_file MUST change securityTreeSha" >&2
      return 1
    fi
    "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
    "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"
    if "$STAMP_GATE" verify-pr-stamps --workspace "$repo" >/dev/null 2>&1; then
      echo "verify-pr-stamps must fail after modifying near-miss $nm_file without re-stamping security" >&2
      return 1
    fi
    "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
    "$STAMP_GATE" verify-pr-stamps --workspace "$repo"
    sec_sha_initial="$cur_sec_py"
  done

  # Python normalization & unexpected CLI args coverage
  python3 -B - "$REPO_ROOT/scripts/lib" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
import harness_core
assert harness_core._is_security_tree_excluded("./tests/x.sh") is True
assert harness_core._is_security_tree_excluded("./src/x.ts") is False
assert harness_core.HEX_OID_RE.fullmatch("a" * 64) is not None
assert harness_core.HEX_OID_RE.fullmatch("a" * 40) is not None
PY
  if "$STAMP_GATE" security-tree-sha extra --workspace "$repo" >/dev/null 2>&1; then
    echo "security-tree-sha must reject unexpected arguments" >&2; return 1
  fi
  if "$STAMP_GATE" security-scope extra --workspace "$repo" >/dev/null 2>&1; then
    echo "security-scope must reject unexpected arguments" >&2; return 1
  fi
}

test_security_incremental_audit_scope_and_rebase_fallback() {
  [ -x "$COMMON_SH" ] || { echo "common.sh missing or not executable" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable" >&2; return 1; }
  # shellcheck source=/dev/null
  source "$COMMON_SH"

  local parent_dir bare_remote clone_dir repo
  parent_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-secscope.XXXXXX")
  echo "$parent_dir" >> "$_HARNESS_TEMP_TRACKER"
  bare_remote="$parent_dir/remote.git"
  clone_dir="$parent_dir/main-clone"
  git init --bare --quiet "$bare_remote"

  repo=$(make_temp_repo)
  git -C "$repo" remote add origin "$bare_remote"
  echo "# Init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" push -u origin main --quiet
  git -C "$repo" checkout -b "feat/inc-sec" --quiet

  # Commit C1 on feature branch
  mkdir -p "$repo/scripts" "$repo/tests"
  echo 'echo v1' > "$repo/scripts/a.sh"
  git -C "$repo" add scripts/a.sh
  git -C "$repo" commit -m "feat: c1" --quiet
  local c1_oid mb_oid
  c1_oid=$(git -C "$repo" rev-parse HEAD)
  mb_oid=$(git -C "$repo" merge-base origin/main HEAD)

  # 1. Before any security-pass.json -> full initial_audit
  local scope_init
  scope_init=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_init" ".mode" "full" "Initial audit without stamp must use full mode"
  assert_json_field "$scope_init" ".reason" "initial_audit" "Initial audit reason"
  assert_json_field "$scope_init" ".diffRange" "origin/main..HEAD" "Initial audit diffRange"

  # 2. Record FAIL on C1 -> zero tracked files created, auditedHeadOid & mergeBaseOid persisted
  "$STAMP_GATE" security --verdict FAIL --critical 2 --important 1 --workspace "$repo"
  assert_eq "" "$(git -C "$repo" status --porcelain)" "stamp-gate.sh security must leave zero untracked/modified tracked files"
  [ ! -e "$repo/.harness-stamps" ] || { echo ".harness-stamps must not be created" >&2; return 1; }
  local state_dir
  state_dir=$(harness_state_dir "$repo")
  assert_json_field "$state_dir/security-pass.json" ".verdict" "FAIL"
  assert_json_field "$state_dir/security-pass.json" ".auditedHeadOid" "$c1_oid"
  assert_json_field "$state_dir/security-pass.json" ".mergeBaseOid" "$mb_oid"

  # 3. Advance to C2 (scripts/a.sh + tests/t.sh) -> incremental mode c1..HEAD with prior counts & filtered changedSecurityFiles
  echo 'echo v2' > "$repo/scripts/a.sh"
  echo 'echo test1' > "$repo/tests/t.sh"
  git -C "$repo" add scripts/a.sh tests/t.sh
  git -C "$repo" commit -m "feat: c2" --quiet
  local c2_oid scope_inc
  c2_oid=$(git -C "$repo" rev-parse HEAD)
  scope_inc=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_inc" ".mode" "incremental" "Descendant commit with same mergeBaseOid must use incremental mode"
  assert_json_field "$scope_inc" ".reason" "ancestor_same_merge_base"
  assert_json_field "$scope_inc" ".headOid" "$c2_oid"
  assert_json_field "$scope_inc" ".auditedHeadOid" "$c1_oid"
  assert_json_field "$scope_inc" ".diffRange" "${c1_oid}..HEAD"
  assert_json_field "$scope_inc" ".priorVerdict" "FAIL"
  assert_json_field "$scope_inc" ".priorCriticalCount" "2"
  assert_json_field "$scope_inc" ".priorImportantCount" "1"
  jq -e '(.changedFiles | index("scripts/a.sh") != null) and (.changedFiles | index("tests/t.sh") != null) and (.changedSecurityFiles == ["scripts/a.sh"])' <<<"$scope_inc" >/dev/null || {
    echo "Unexpected changedFiles/changedSecurityFiles in incremental scope: $scope_inc" >&2
    return 1
  }

  # 4. Stamp PASS on C2, then commit C3 (tests/t.sh only) -> incremental mode with stampFresh==true and empty changedSecurityFiles
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  local c2_sec_sha
  c2_sec_sha=$(jq -r '.securityTreeSha' "$state_dir/security-pass.json")
  echo 'echo test2' > "$repo/tests/t.sh"
  git -C "$repo" add tests/t.sh
  git -C "$repo" commit -m "test: c3" --quiet
  local scope_doc_only
  scope_doc_only=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_doc_only" ".mode" "incremental"
  assert_json_field "$scope_doc_only" ".stampFresh" "true"
  assert_json_field "$scope_doc_only" ".recordedSecurityTreeSha" "$c2_sec_sha"
  assert_json_field "$scope_doc_only" ".recordedMergeBaseOid" "$mb_oid"
  jq -e '.changedSecurityFiles == []' <<<"$scope_doc_only" >/dev/null || {
    echo "Test-only commit must have empty changedSecurityFiles: $scope_doc_only" >&2
    return 1
  }

  # 4b. Runtime commit after PASS -> incremental mode with stampFresh==false and changedSecurityFiles non-empty
  echo 'echo v3' > "$repo/scripts/a.sh"
  git -C "$repo" add scripts/a.sh
  git -C "$repo" commit -m "feat: c4 runtime change" --quiet
  local scope_runtime_stale
  scope_runtime_stale=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_runtime_stale" ".mode" "incremental"
  assert_json_field "$scope_runtime_stale" ".stampFresh" "false"
  jq -e '.changedSecurityFiles == ["scripts/a.sh"]' <<<"$scope_runtime_stale" >/dev/null || {
    echo "Runtime commit must set stampFresh=false and list scripts/a.sh: $scope_runtime_stale" >&2
    return 1
  }

  # 5. --audited-head & stamp-gate validation: invalid/non-ancestor flags must fail and preserve existing stamp
  local snap_before err_v
  snap_before=$(cat "$state_dir/security-pass.json")
  if err_v=$("$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --audited-head "$c1_oid" --workspace "$repo" 2>&1); then
    echo "PASS with historical --audited-head != HEAD must fail" >&2; return 1
  fi
  assert_contains "$err_v" "other than current HEAD" "Historical PASS error mismatch"

  if "$STAMP_GATE" security --verdict FAIL --critical 1 --important 0 --audited-head >/dev/null 2>&1; then
    echo "Missing --audited-head arg must fail" >&2; return 1
  fi
  if "$STAMP_GATE" security --verdict MAYBE --critical 0 --important 0 --workspace "$repo" >/dev/null 2>&1; then
    echo "Invalid verdict MAYBE must fail" >&2; return 1
  fi
  if "$STAMP_GATE" security --verdict FAIL --critical -1 --important 0 --workspace "$repo" >/dev/null 2>&1; then
    echo "Negative critical count must fail" >&2; return 1
  fi
  if err_v=$("$STAMP_GATE" security --verdict FAIL --critical 1 --important 0 --audited-head "-bad" --workspace "$repo" 2>&1); then
    echo "Flag-like --audited-head must fail" >&2; return 1
  fi
  assert_contains "$err_v" "valid commit OID"
  if err_v=$("$STAMP_GATE" security --verdict FAIL --critical 1 --important 0 --audited-head "nonexistent-ref-xyz" --workspace "$repo" 2>&1); then
    echo "Unresolvable --audited-head must fail" >&2; return 1
  fi
  assert_contains "$err_v" "does not resolve to a commit"

  git -C "$repo" checkout -b "feat/side-branch" "$c1_oid" --quiet
  echo "side" > "$repo/scripts/side.sh"
  git -C "$repo" add scripts/side.sh
  git -C "$repo" commit -m "feat: side branch" --quiet
  local side_oid
  side_oid=$(git -C "$repo" rev-parse HEAD)
  git -C "$repo" checkout "feat/inc-sec" --quiet
  if err_v=$("$STAMP_GATE" security --verdict FAIL --critical 1 --important 0 --audited-head "$side_oid" --workspace "$repo" 2>&1); then
    echo "Non-ancestor --audited-head must fail" >&2; return 1
  fi
  assert_contains "$err_v" "must be an ancestor of current HEAD"
  assert_eq "$snap_before" "$(cat "$state_dir/security-pass.json")" "Failed --audited-head calls must not alter existing security-pass.json"

  "$STAMP_GATE" security --verdict FAIL --critical 1 --important 0 --audited-head "$c1_oid" --workspace "$repo"
  assert_json_field "$state_dir/security-pass.json" ".auditedHeadOid" "$c1_oid"
  local c1_sec_sha
  c1_sec_sha=$(python3 -B -c 'import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import harness_core; print(harness_core.compute_security_tree_sha(Path(sys.argv[2]), sys.argv[3]))' "$REPO_ROOT/scripts/lib" "$repo" "$c1_oid")
  assert_json_field "$state_dir/security-pass.json" ".securityTreeSha" "$c1_sec_sha" "Historical --audited-head FAIL must bind securityTreeSha of that commit"

  # 6. Non-ancestor (amend/rebase) fallback -> full mode (non_ancestor_head) and stampFresh==false
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  git -C "$repo" commit --amend -m "feat: c4 amended" --quiet
  local scope_rebased
  scope_rebased=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_rebased" ".mode" "full" "Amended/rebased history must fall back to full mode"
  assert_json_field "$scope_rebased" ".reason" "non_ancestor_head"
  assert_json_field "$scope_rebased" ".diffRange" "origin/main..HEAD"
  assert_json_field "$scope_rebased" ".stampFresh" "false" "Rebased history must set stampFresh=false even when tree matches"
  jq -e '(.changedFiles | index("scripts/a.sh") != null) and (.changedFiles | index("tests/t.sh") != null) and (.changedSecurityFiles == ["scripts/a.sh"])' <<<"$scope_rebased" >/dev/null || {
    echo "Full-mode changedFiles mismatch after rebase: $scope_rebased" >&2; return 1
  }

  # 7. Merge-base change fallback -> advance origin/main & merge it while keeping auditedHeadOid as ancestor
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  git clone --quiet "$bare_remote" "$clone_dir"
  git -C "$clone_dir" config user.name "Harness Test"
  git -C "$clone_dir" config user.email "harness@test.local"
  echo "main update" > "$clone_dir/main.txt"
  git -C "$clone_dir" add main.txt
  git -C "$clone_dir" commit -m "feat: advance main" --quiet
  git -C "$clone_dir" push origin main --quiet
  git -C "$repo" fetch origin --quiet
  git -C "$repo" merge --no-edit origin/main --quiet
  local scope_mb_changed
  scope_mb_changed=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_mb_changed" ".mode" "full" "Changed merge-base must fall back to full mode"
  assert_json_field "$scope_mb_changed" ".reason" "merge_base_changed"
  assert_json_field "$scope_mb_changed" ".diffRange" "origin/main..HEAD"
  assert_json_field "$scope_mb_changed" ".stampFresh" "false"

  # 8. Baseline securityTreeSha mismatch, tamper variants, unborn_or_missing_base, merge_base_unavailable, and diff failure fail-closed
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  jq -c '.securityTreeSha = ("1" * 40)' "$state_dir/security-pass.json" > "$state_dir/security-pass.json.tmp"
  mv "$state_dir/security-pass.json.tmp" "$state_dir/security-pass.json"
  local scope_bt_mismatch
  scope_bt_mismatch=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_bt_mismatch" ".mode" "full"
  assert_json_field "$scope_bt_mismatch" ".reason" "baseline_tree_mismatch"

  jq -c '.mergeBaseOid = "bad" | .criticalCount = "0" | .importantCount = true' "$state_dir/security-pass.json" > "$state_dir/security-pass.json.tmp"
  mv "$state_dir/security-pass.json.tmp" "$state_dir/security-pass.json"
  local scope_tamper_mb
  scope_tamper_mb=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_tamper_mb" ".mode" "full"
  assert_json_field "$scope_tamper_mb" ".reason" "initial_audit"
  jq -e '.priorCriticalCount == null and .priorImportantCount == null' <<<"$scope_tamper_mb" >/dev/null || {
    echo "Non-int tampered counts must normalize to null: $scope_tamper_mb" >&2; return 1
  }

  # Legacy/empty auditedHeadOid and invalid HEX_OID_RE variants (uppercase, short, 41 chars, non-hex)
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  jq -c 'del(.auditedHeadOid)' "$state_dir/security-pass.json" > "$state_dir/security-pass.json.tmp"
  mv "$state_dir/security-pass.json.tmp" "$state_dir/security-pass.json"
  local scope_legacy_empty
  scope_legacy_empty=$("$STAMP_GATE" security-scope --workspace "$repo")
  assert_json_field "$scope_legacy_empty" ".mode" "full"
  assert_json_field "$scope_legacy_empty" ".reason" "initial_audit"

  local bad_oid_val bad_scope_out
  for bad_oid_val in "" "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" "gggggggggggggggggggggggggggggggggggggggg"; do
    "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
    jq -c --arg bad "$bad_oid_val" '.auditedHeadOid = $bad' "$state_dir/security-pass.json" > "$state_dir/security-pass.json.tmp"
    mv "$state_dir/security-pass.json.tmp" "$state_dir/security-pass.json"
    bad_scope_out=$("$STAMP_GATE" security-scope --workspace "$repo")
    assert_json_field "$bad_scope_out" ".mode" "full" "Invalid auditedHeadOid '$bad_oid_val' must fall back to full mode"
    assert_json_field "$bad_scope_out" ".reason" "initial_audit"
  done
  for bad_oid_val in "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" "gggggggggggggggggggggggggggggggggggggggg"; do
    "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
    jq -c --arg bad "$bad_oid_val" '.securityTreeSha = $bad' "$state_dir/security-pass.json" > "$state_dir/security-pass.json.tmp"
    mv "$state_dir/security-pass.json.tmp" "$state_dir/security-pass.json"
    bad_scope_out=$("$STAMP_GATE" security-scope --workspace "$repo")
    assert_json_field "$bad_scope_out" ".mode" "full" "Invalid securityTreeSha '$bad_oid_val' must trigger baseline_tree_mismatch"
    assert_json_field "$bad_scope_out" ".reason" "baseline_tree_mismatch"
  done

  # Inject git diff failure -> security-scope must fail closed with exit 1 & diffError==true
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  local diff_shim="$parent_dir/diff-fail-bin" real_git_bin
  real_git_bin=$(command -v git)
  mkdir -p "$diff_shim"
  cat <<EOF > "$diff_shim/git"
#!/usr/bin/env bash
for a in "\$@"; do
  if [ "\$a" = "diff" ]; then
    echo "injected diff failure" >&2
    exit 1
  fi
done
exec "$real_git_bin" "\$@"
EOF
  chmod +x "$diff_shim/git"
  local scope_diff_err="" diff_rc=0
  scope_diff_err=$(PATH="$diff_shim:$PATH" "$STAMP_GATE" security-scope --workspace "$repo" 2>/dev/null) || diff_rc=$?
  [ "$diff_rc" -ne 0 ] || { echo "security-scope must exit non-zero on git diff failure" >&2; return 1; }
  assert_json_field "$scope_diff_err" ".diffError" "true"
  assert_json_field "$scope_diff_err" ".mode" "full"
  assert_json_field "$scope_diff_err" ".reason" "diff_failed"

  # unborn_or_missing_base (repo without main/master) & merge_base_unavailable (orphan branch alongside main)
  local nobase_repo orphan_repo
  nobase_repo=$(make_temp_repo)
  echo "x" > "$nobase_repo/x.txt"
  git -C "$nobase_repo" checkout -b "feat/only" --quiet
  git -C "$nobase_repo" add x.txt && git -C "$nobase_repo" commit -m "init" --quiet
  assert_json_field "$("$STAMP_GATE" security-scope --workspace "$nobase_repo")" ".reason" "unborn_or_missing_base"

  orphan_repo=$(make_temp_repo)
  echo "m" > "$orphan_repo/m.txt"
  git -C "$orphan_repo" add m.txt && git -C "$orphan_repo" commit -m "main" --quiet
  git -C "$orphan_repo" checkout --orphan "feat/orphan" --quiet
  git -C "$orphan_repo" rm -rf . --quiet || true
  echo "o" > "$orphan_repo/o.txt"
  git -C "$orphan_repo" add o.txt && git -C "$orphan_repo" commit -m "orphan" --quiet
  assert_json_field "$("$STAMP_GATE" security-scope --workspace "$orphan_repo")" ".reason" "merge_base_unavailable"
}

run_tests "$@"
