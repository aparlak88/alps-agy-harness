#!/usr/bin/env bash
# Alps AGY Harness - PreToolUse & PostToolUse Command Hook Tests (test-command-hooks.sh)
set -euo pipefail

# shellcheck source=/dev/null
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/test-helpers.sh"

PRE_COMMAND_GUARD="$REPO_ROOT/scripts/hooks/pre-command-guard.sh"
POST_COMMAND_HOOKS="$REPO_ROOT/scripts/hooks/post-command-hooks.sh"
STAMP_GATE="$REPO_ROOT/scripts/stamp-gate.sh"

test_infinite_mobile_log_streams_blocked_but_snapshot_allowed() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)

  # 1. adb logcat without -d -> deny
  local p_adb_deny
  p_adb_deny=$(jq -nc --arg ws "$repo" --arg cmd "adb logcat" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_adb_deny
  out_adb_deny=$(printf '%s' "$p_adb_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_adb_deny" ".decision" "deny" "adb logcat must be denied"
  local reason_adb
  reason_adb=$(printf '%s' "$out_adb_deny" | jq -r '.reason // empty')
  assert_contains "$reason_adb" "scripts/mobile-logs.sh" "Reason must suggest scripts/mobile-logs.sh"

  # 2. adb with target device flag without -d -> deny
  local p_adb_dev
  p_adb_dev=$(jq -nc --arg ws "$repo" --arg cmd "adb -s emulator-5554 logcat" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_adb_dev
  out_adb_dev=$(printf '%s' "$p_adb_dev" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_adb_dev" ".decision" "deny" "adb -s emulator-5554 logcat must be denied"

  # 3. xcrun simctl spawn booted log stream without --timeout / --last -> deny
  local p_simctl_deny
  p_simctl_deny=$(jq -nc --arg ws "$repo" --arg cmd "xcrun simctl spawn booted log stream" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_simctl_deny
  out_simctl_deny=$(printf '%s' "$p_simctl_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_simctl_deny" ".decision" "deny" "xcrun simctl log stream must be denied"
  local reason_simctl
  reason_simctl=$(printf '%s' "$out_simctl_deny" | jq -r '.reason // empty')
  assert_contains "$reason_simctl" "scripts/mobile-logs.sh" "Reason must suggest scripts/mobile-logs.sh"

  # 4. simctl log stream without xcrun -> deny
  local p_bare_simctl
  p_bare_simctl=$(jq -nc --arg ws "$repo" --arg cmd "simctl log stream" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_bare_simctl
  out_bare_simctl=$(printf '%s' "$p_bare_simctl" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_bare_simctl" ".decision" "deny" "simctl log stream must be denied"

  # 5. adb logcat with -d and --pid -> allow
  local p_adb_allow
  p_adb_allow=$(jq -nc --arg ws "$repo" --arg cmd "adb logcat -d --pid=123" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_adb_allow
  out_adb_allow=$(printf '%s' "$p_adb_allow" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_adb_allow" ".decision" "allow" "adb logcat -d must be allowed"

  # 6. xcrun simctl with --timeout -> allow
  local p_simctl_allow
  p_simctl_allow=$(jq -nc --arg ws "$repo" --arg cmd "xcrun simctl spawn booted log stream --timeout 5" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_simctl_allow
  out_simctl_allow=$(printf '%s' "$p_simctl_allow" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_simctl_allow" ".decision" "allow" "simctl log stream with --timeout must be allowed"

  # 7. simctl with --last -> allow
  local p_simctl_last
  p_simctl_last=$(jq -nc --arg ws "$repo" --arg cmd "simctl log stream --last 2m" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_simctl_last
  out_simctl_last=$(printf '%s' "$p_simctl_last" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_simctl_last" ".decision" "allow" "simctl log stream with --last must be allowed"
}

test_quoted_commit_message_does_not_trigger_gates() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)

  # 1. Commit message mentioning dangerous commands in quotes
  local p_commit
  p_commit=$(jq -nc --arg ws "$repo" --arg cmd 'git commit -m "chore: ready for gh pr create and adb logcat"' \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_commit
  out_commit=$(printf '%s' "$p_commit" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_commit" ".decision" "allow" "Quoted commit message mentioning gates must be allowed"

  # 2. Echo with npm install
  local p_echo
  p_echo=$(jq -nc --arg ws "$repo" --arg cmd 'echo "npm install foo"' \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_echo
  out_echo=$(printf '%s' "$p_echo" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_echo" ".decision" "allow" "Echoing package install command must be allowed"

  # 3. Commit message mentioning push to main
  local p_commit2
  p_commit2=$(jq -nc --arg ws "$repo" --arg cmd 'git commit -m "git push origin main fixed"' \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_commit2
  out_commit2=$(printf '%s' "$p_commit2" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_commit2" ".decision" "allow" "Quoted commit message mentioning push to main must be allowed"
}

test_chained_package_install_requires_context7_stamp() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feature/pkg-test" --quiet

  # 1. Bare npm ci and npm install are always allowed
  local p_bare_ci
  p_bare_ci=$(jq -nc --arg ws "$repo" --arg cmd "npm ci" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_bare_ci
  out_bare_ci=$(printf '%s' "$p_bare_ci" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_bare_ci" ".decision" "allow" "Bare npm ci must be allowed"

  local p_bare_install
  p_bare_install=$(jq -nc --arg ws "$repo" --arg cmd "npm install" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_bare_install
  out_bare_install=$(printf '%s' "$p_bare_install" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_bare_install" ".decision" "allow" "Bare npm install must be allowed"

  # 2. Chained npm install with version and flags without stamp -> deny
  local p_pkg_deny
  p_pkg_deny=$(jq -nc --arg ws "$repo" --arg cmd "cd app && npm install zod@^3.23.0 --save-dev" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_pkg_deny
  out_pkg_deny=$(printf '%s' "$p_pkg_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pkg_deny" ".decision" "deny" "Unverified package install must be denied"
  local reason_pkg
  reason_pkg=$(printf '%s' "$out_pkg_deny" | jq -r '.reason // empty')
  assert_contains "$reason_pkg" "zod" "Reason must name unverified package 'zod'"
  assert_contains "$reason_pkg" "context7" "Reason must mention context7"

  # 3. Stamp context7 for zod
  "$STAMP_GATE" context7 --package zod --version 3.23.8 --source greenfield-latest --workspace "$repo"

  # 4. Same chained npm install now allowed
  local out_pkg_allow
  out_pkg_allow=$(printf '%s' "$p_pkg_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pkg_allow" ".decision" "allow" "Verified package install must be allowed"

  # 5. Scoped package @angular/core@19.0.0
  local p_scoped_deny
  p_scoped_deny=$(jq -nc --arg ws "$repo" --arg cmd "pnpm add @angular/core@19.0.0" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_scoped_deny
  out_scoped_deny=$(printf '%s' "$p_scoped_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_scoped_deny" ".decision" "deny" "Unverified scoped package must be denied"
  local reason_scoped
  reason_scoped=$(printf '%s' "$out_scoped_deny" | jq -r '.reason // empty')
  assert_contains "$reason_scoped" "@angular/core" "Reason must name unverified scoped package"

  # 6. Verify package via ## Global Constraints in docs/superpowers/specs/*.md
  mkdir -p "$repo/docs/superpowers/specs"
  cat << 'EOF' > "$repo/docs/superpowers/specs/01-auth-spec.md"
# Spec: Auth

## Global Constraints

- **Packages:**
  - `@angular/core`: Angular framework version 19
  - `express`: Minimalist web framework
- **Limits:** Query results return at most 100 rows per page.
EOF

  local out_scoped_allow
  out_scoped_allow=$(printf '%s' "$p_scoped_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_scoped_allow" ".decision" "allow" "Package declared in Global Constraints must be allowed"

  # 6b. Short package name 'ws' must NOT false-match 'rows' in Global Constraints
  local p_ws_deny
  p_ws_deny=$(jq -nc --arg ws "$repo" --arg cmd "npm install ws" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_ws_deny
  out_ws_deny=$(printf '%s' "$p_ws_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_ws_deny" ".decision" "deny" "Short package 'ws' must not substring-match 'rows' in Global Constraints"
  assert_contains "$(printf '%s' "$out_ws_deny" | jq -r '.reason')" "ws"

  # 7. dotnet add package Foo -> deny, dotnet package add Foo -> deny, dotnet package search Foo -> allow
  local p_dotnet_search
  p_dotnet_search=$(jq -nc --arg ws "$repo" --arg cmd "dotnet package search Serilog" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_dotnet_search
  out_dotnet_search=$(printf '%s' "$p_dotnet_search" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_dotnet_search" ".decision" "allow" "dotnet package search Serilog must be allowed without context7 stamp"

  local p_dotnet_pkg_add
  p_dotnet_pkg_add=$(jq -nc --arg ws "$repo" --arg cmd "dotnet package add Serilog" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_dotnet_pkg_add
  out_dotnet_pkg_add=$(printf '%s' "$p_dotnet_pkg_add" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_dotnet_pkg_add" ".decision" "deny" "dotnet package add Serilog must be denied before Context7 stamp"
  assert_contains "$(printf '%s' "$out_dotnet_pkg_add" | jq -r '.reason')" "Serilog"

  local p_dotnet_deny
  p_dotnet_deny=$(jq -nc --arg ws "$repo" --arg cmd "dotnet add app.csproj package Serilog.AspNetCore --version 8.0.0" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_dotnet_deny
  out_dotnet_deny=$(printf '%s' "$p_dotnet_deny" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_dotnet_deny" ".decision" "deny" "Unverified dotnet package must be denied"
  assert_contains "$(printf '%s' "$out_dotnet_deny" | jq -r '.reason')" "Serilog.AspNetCore"

  # 8. I1 & I2: Wrapper commands + yarn/uv/cargo + leading/directory package-manager flags must require Context7
  local pkg_case pkg_cmd pkg_expected out_pkg_cmd
  for pkg_case in \
    "command npm install dayjs|dayjs" \
    "yarn add lodash|lodash" \
    "uv add requests|requests" \
    "cargo add serde|serde" \
    "npm --prefix app install axios|axios" \
    "pnpm add -w dayjs|dayjs" \
    "pnpm --dir app add dayjs|dayjs" \
    "yarn --cwd app add lodash|lodash" \
    "uv add --directory app requests|requests" \
    "uv --directory app add requests|requests" \
    "cargo add --manifest-path app/Cargo.toml serde|serde" \
    "sudo -u root npm install left-pad|left-pad" \
    "sudo -g wheel npm install left-pad|left-pad" \
    "exec -ca fake npm install left-pad|left-pad"
  do
    pkg_cmd="${pkg_case%%|*}"
    pkg_expected="${pkg_case#*|}"
    out_pkg_cmd=$(jq -nc --arg ws "$repo" --arg cmd "$pkg_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_pkg_cmd" ".decision" "deny" "Unverified package install must be denied: $pkg_cmd"
    assert_contains "$(printf '%s' "$out_pkg_cmd" | jq -r '.reason')" "$pkg_expected"
  done

  PYTHONPATH="$REPO_ROOT/scripts/lib" python3 - << 'PYEOF'
import harness_core

cases = [
    (["npm", "--prefix", "app", "install", "axios"], ["axios"]),
    (["pnpm", "add", "-w", "zod"], ["zod"]),
    (["pnpm", "--dir", "app", "add", "zod"], ["zod"]),
    (["yarn", "--cwd", "app", "add", "lodash"], ["lodash"]),
    (["uv", "add", "--directory", "app", "requests"], ["requests"]),
    (["uv", "--directory", "app", "add", "requests"], ["requests"]),
    (["cargo", "add", "--manifest-path", "app/Cargo.toml", "serde"], ["serde"]),
]
for tokens, expected in cases:
    got = harness_core.extract_install_packages(tokens)
    assert got == expected, (tokens, got, expected)
PYEOF

  # 9. I1: Behavioural directory-flag resolution against linked worktree with distinct Context7 state
  local wt_pkg_root wt_pkg pkg_name wt_cmd out_wt
  wt_pkg_root=$(mktemp -d "${TMPDIR:-/tmp}/harness-pkg-wt.XXXXXX")
  echo "$wt_pkg_root" >> "$_HARNESS_TEMP_TRACKER"
  wt_pkg="$wt_pkg_root/wt"
  git -C "$repo" worktree add "$wt_pkg" -b "feat/pkg-wt" --quiet
  touch "$wt_pkg/Cargo.toml"
  for pkg_name in axios dayjs lodash requests serde; do
    "$STAMP_GATE" context7 --package "$pkg_name" --version 1.0.0 --source locked --workspace "$wt_pkg" >/dev/null
  done
  for wt_cmd in \
    "npm --prefix \"$wt_pkg\" install axios" \
    "npm --prefix=\"$wt_pkg\" install axios" \
    "pnpm --dir \"$wt_pkg\" add dayjs" \
    "pnpm --dir=\"$wt_pkg\" add dayjs" \
    "pnpm -C \"$wt_pkg\" add dayjs" \
    "yarn --cwd \"$wt_pkg\" add lodash" \
    "yarn --cwd=\"$wt_pkg\" add lodash" \
    "uv --directory \"$wt_pkg\" add requests" \
    "uv --directory=\"$wt_pkg\" add requests" \
    "uv add --project \"$wt_pkg\" requests" \
    "uv add --project=\"$wt_pkg\" requests" \
    "cargo add --manifest-path \"$wt_pkg/Cargo.toml\" serde" \
    "cargo add --manifest-path=\"$wt_pkg/Cargo.toml\" serde"
  do
    out_wt=$(jq -nc --arg ws "$repo" --arg cmd "$wt_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_wt" ".decision" "allow" "Directory-flagged install stamped in linked worktree must be allowed: $wt_cmd"
  done
  out_wt=$(jq -nc --arg ws "$repo" --arg cmd "npm --prefix \"$wt_pkg\" install left-pad" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_wt" ".decision" "deny" "Unstamped package in linked worktree must still be denied"

  # TDD C2: Conditional cd after true || must not move npm install target to stamped linked worktree
  out_wt=$(jq -nc --arg ws "$repo" --arg cmd "cd \"$repo\"; true || cd \"$wt_pkg\"; npm install axios" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_wt" ".decision" "deny" "Short-circuited cd into stamped worktree must not bypass Context7 on base repo"
}

test_pr_only_main_blocks_direct_push_and_local_merge_when_remote_exists() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  # Add dummy origin remote
  git -C "$repo" remote add origin "https://github.com/example/alps-repo.git"

  # 1. git push origin main -> deny
  local p_push_main
  p_push_main=$(jq -nc --arg ws "$repo" --arg cmd "git push origin main" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_push_main
  out_push_main=$(printf '%s' "$p_push_main" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_main" ".decision" "deny" "git push origin main must be denied"

  # 2. git push origin HEAD:main -> deny
  local p_push_refspec
  p_push_refspec=$(jq -nc --arg ws "$repo" --arg cmd "git push origin HEAD:main" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_push_refspec
  out_push_refspec=$(printf '%s' "$p_push_refspec" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_refspec" ".decision" "deny" "git push origin HEAD:main must be denied"

  # 3. Active branch is main, bare git push -> deny
  local p_push_bare
  p_push_bare=$(jq -nc --arg ws "$repo" --arg cmd "git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_push_bare
  out_push_bare=$(printf '%s' "$p_push_bare" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_bare" ".decision" "deny" "Bare git push while on main must be denied"

  # 4. Active branch is main, git merge feat-x -> deny
  local p_merge_feat
  p_merge_feat=$(jq -nc --arg ws "$repo" --arg cmd "git merge feat-x" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_merge_feat
  out_merge_feat=$(printf '%s' "$p_merge_feat" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_feat" ".decision" "deny" "git merge into main must be denied when remote exists"

  # 5. Active branch is main, git merge --ff-only origin/main -> allow
  local p_merge_ff
  p_merge_ff=$(jq -nc --arg ws "$repo" --arg cmd "git merge --ff-only origin/main" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_merge_ff
  out_merge_ff=$(printf '%s' "$p_merge_ff" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_ff" ".decision" "allow" "git merge --ff-only must be allowed"

  # 5b. C1 & C2: Non-coordinator ANSI-C quote + command wrapper bypasses before git push origin main -> deny
  local bypass_push_cmd out_bypass_push
  for bypass_push_cmd in \
    "echo \$'\\''; git push origin main" \
    "sudo git push origin main" \
    "nohup git push origin main" \
    "time git push origin main" \
    "builtin git push origin main" \
    "time -p git push origin main" \
    "command -p git push origin main" \
    "/usr/bin/sudo git push origin main" \
    "/usr/bin/env git push origin main" \
    "sudo -u root git push origin main" \
    "sudo -g wheel git push origin main" \
    "sudo --user root git push origin main" \
    "sudo --group wheel git push origin main" \
    "sudo -h host1 git push origin main" \
    "sudo -- git push origin main" \
    "env -u HOME git push origin main" \
    "env --unset HOME git push origin main" \
    "env -C /tmp git push origin main" \
    "env --chdir /tmp git push origin main" \
    "env -P /usr/bin git push origin main" \
    "env -- git push origin main" \
    "time -- git push origin main" \
    "command -- git push origin main" \
    "nohup -- git push origin main" \
    "builtin -- git push origin main" \
    "sudo -nu root git push origin main" \
    "sudo -p 'pw:' git push origin main" \
    "sudo --prompt 'pw:' git push origin main" \
    "sudo --host host1 git push origin main" \
    "sudo -D /tmp git push origin main" \
    "sudo --chdir /tmp git push origin main" \
    'env -S "git push origin main"' \
    'env --split-string "git push origin main"' \
    'env --split-string="FOO=1 git push origin main"' \
    'env -iS "git push origin main"' \
    "env --ignore-signal git push origin main" \
    "env --block-signal git push origin main" \
    "env --default-signal git push origin main" \
    "env -vu HOME git push origin main" \
    "/usr/bin/time -o log git push origin main" \
    "/usr/bin/time -ao log git push origin main" \
    "/usr/bin/time --output log git push origin main" \
    "/usr/bin/time -f fmt git push origin main" \
    "/usr/bin/time --format fmt git push origin main" \
    "if npm test; then git push origin main; fi" \
    "{ git push origin main; }" \
    "! git push origin main" \
    "exec git push origin main" \
    "exec -a fake git push origin main" \
    "exec -ca fake git push origin main" \
    "exec -la fake git push origin main" \
    "sudo -U root git push origin main" \
    "sudo --other-user root git push origin main" \
    "for x in a; do git push origin main; done" \
    "if false; then echo x; else git push origin main; fi"
  do
    out_bypass_push=$(jq -nc --arg ws "$repo" --arg cmd "$bypass_push_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_bypass_push" ".decision" "deny" "Wrapper/ANSI-C push to main must be denied: $bypass_push_cmd"
    local bypass_reason
    bypass_reason=$(printf '%s' "$out_bypass_push" | jq -r '.reason // ""')
    [ -n "$bypass_reason" ] || { echo "Expected non-empty deny reason for '$bypass_push_cmd'" >&2; return 1; }
  done

  # 5c. I2: cd before '&' or '|' must not shift git push cwd into feature branch, plus cd -P/--/-/~/bare unit checks
  local wt_cd_root wt_cd out_cd_bg out_cd_pipe
  wt_cd_root=$(mktemp -d "${TMPDIR:-/tmp}/harness-cd-wt.XXXXXX")
  echo "$wt_cd_root" >> "$_HARNESS_TEMP_TRACKER"
  wt_cd="$wt_cd_root/wt-cd"
  git -C "$repo" worktree add "$wt_cd" -b "feat/cd-bg" --quiet
  out_cd_bg=$(jq -nc --arg ws "$repo" --arg cmd "cd \"$wt_cd\" & git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_cd_bg" ".decision" "deny" "cd before '&' must not move git push off main"
  assert_contains "$(printf '%s' "$out_cd_bg" | jq -r '.reason // ""')" "Direct push to main/master" "cd before '&' must trigger main push gate"
  out_cd_pipe=$(jq -nc --arg ws "$repo" --arg cmd "cd \"$wt_cd\" | git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_cd_pipe" ".decision" "deny" "cd before '|' must not move git push off main"
  assert_contains "$(printf '%s' "$out_cd_pipe" | jq -r '.reason // ""')" "Direct push to main/master" "cd before '|' must trigger main push gate"

  local cond_cd_cmd out_cond_cd
  mkdir -p "$wt_cd/sub" "$repo/sub"
  ln -s "$wt_cd/sub" "$repo/link_to_wt"
  for cond_cd_cmd in \
    "cd \"$repo\"; true || cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; false && cd \"$wt_cd\"; git push" \
    "if false; then cd \"$wt_cd\"; fi; git push" \
    "cd \"$repo\"; cd \"$wt_cd\" bogus; git push" \
    "cd \"$repo\"; cd -@ \"$wt_cd\"; git push" \
    "cd \"$repo\"; if false; then echo x; cd \"$wt_cd\"; fi; git push" \
    "cd \"$repo\"; if false; then echo \"fi\"; cd \"$wt_cd\"; fi; git push" \
    "cd \"$repo\"; while false; do echo \"done\"; cd \"$wt_cd\"; done; git push" \
    "cd \"$repo\"; false && { echo \"}\"; cd \"$wt_cd\"; }; git push" \
    "cd \"$repo\"; if false; then (case x in a) echo ok;; esac); cd \"$wt_cd\"; fi; git push" \
    "$(printf 'cd "%s"; if false; then\ncd "%s"\nfi\ngit push' "$repo" "$wt_cd")" \
    "cd \"$repo\"; false && { echo x; cd \"$wt_cd\"; }; git push" \
    "cd \"$repo\"; echo x | cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; true |& cd \"$wt_cd\" && git push" \
    "cd \"$wt_cd\"; time cd \"$repo\"; git push" \
    "cd \"$repo\"; time -- cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; time \"-p\" cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; time -p cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; builtin -- cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; FOO=bar time cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; \"time\" cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; \\time cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; command -v cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; command -V cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; command -p cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; command cd \"$wt_cd\"; git push" \
    "cd \"$wt_cd\"; command cd \"$repo\"; git push" \
    "cd \"$repo\"; time if false; then echo ok; cd \"$wt_cd\"; fi; git push" \
    "cd \"$wt_cd\"; ( cd \"$repo\"; case x in x) true ;& true) git push ;; esac )" \
    "cd \"$wt_cd\"; ( cd \"$repo\"; case x in x) true ;;& true) git push ;; esac )" \
    "$(printf 'echo ok\\\r\ngit push')" \
    "cd \"$repo/link_to_wt\" && cd .. && git push" \
    "cd \"$repo\" && cd -PL \"$repo/link_to_wt/..\" && git push" \
    "cd \"$repo\"; cd -e \"$wt_cd\"; git push" \
    "cd \"$repo\"; env cd \"$wt_cd\"; git push" \
    "cd \"$repo\"; nohup cd \"$wt_cd\"; git push" \
    "cd \"$wt_cd\"; cd -LP \"$repo\"; git push" \
    "cd \"$wt_cd\"; cd -q \"$repo\"; git push" \
    "cd \"$wt_cd\"; cd \"$repo\" bogus; git push"
  do
    out_cond_cd=$(jq -nc --arg ws "$repo" --arg cmd "$cond_cd_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_cond_cd" ".decision" "deny" "Conditional/invalid cd must not bypass main push gate: $cond_cd_cmd"
    local cond_cd_reason
    cond_cd_reason=$(printf '%s' "$out_cond_cd" | jq -r '.reason // ""')
    if [[ "$cond_cd_reason" != *"Direct push to main/master"* && "$cond_cd_reason" != *"Blocked malformed"* ]]; then
      echo "Conditional/invalid cd unexpected reason for '$cond_cd_cmd': $cond_cd_reason" >&2
      return 1
    fi
  done

  local out_valid_cd_push out_phys_lp_push out_phys_p_push
  out_valid_cd_push=$(jq -nc --arg ws "$repo" --arg cmd "cd \"$wt_cd\" && git push origin feat/cd-bg" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_valid_cd_push" ".decision" "allow" "Valid unconditional cd <wt> && git push feature-branch must stay allowed"
  out_phys_lp_push=$(jq -nc --arg ws "$repo" --arg cmd "cd -LP \"$repo/link_to_wt/..\" && git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_phys_lp_push" ".decision" "allow" "cd -LP through symlink/.. resolves physically to feature worktree"
  out_phys_p_push=$(jq -nc --arg ws "$repo" --arg cmd "cd \"$repo/link_to_wt\" && cd -P .. && git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_phys_p_push" ".decision" "allow" "cd -P .. inside symlinked dir resolves physically to symlink target parent"

  CD_BASE="$wt_cd_root" PYTHONPATH="$REPO_ROOT/scripts/lib" python3 - << 'PYEOF'
import os
from pathlib import Path
import harness_core

base = Path(os.environ["CD_BASE"])
sub1 = base / "sub1"
sub2 = base / "sub2"
sub1.mkdir(parents=True, exist_ok=True)
sub2.mkdir(parents=True, exist_ok=True)
real_base = Path(os.path.realpath(str(base)))
real_sub1 = Path(os.path.realpath(str(sub1)))
logical_sub2 = Path(os.path.normpath(str(sub2)))

segs = harness_core.iter_command_segments_with_cwd(
    f"cd -P {sub1} && cd -- {sub2} && cd - && cd ~ && cd && pwd",
    base,
)
cwds = [cwd for _, cwd in segs]
assert cwds == [real_base, real_sub1, logical_sub2, real_sub1, Path.home(), Path.home()], cwds
PYEOF

  # 6. On feature branch, git push origin feature-x -> allow
  git -C "$repo" checkout -b "feature-x" --quiet
  local p_push_feat
  p_push_feat=$(jq -nc --arg ws "$repo" --arg cmd "git push origin feature-x" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_push_feat
  out_push_feat=$(printf '%s' "$p_push_feat" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_feat" ".decision" "allow" "git push feature branch must be allowed"
}

test_hard_pr_gate_all_five_checks() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  git -C "$repo" checkout -b "feature/hard-gate" --quiet

  local p_pr_create
  p_pr_create=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')

  # Check 1: Dirty working tree -> deny
  echo "uncommitted change" > "$repo/dirty.txt"
  local out_dirty
  out_dirty=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_dirty" ".decision" "deny" "Dirty tree must deny gh pr create"
  assert_contains "$(printf '%s' "$out_dirty" | jq -r '.reason')" "dirty" "Reason must mention dirty tree"
  rm -f "$repo/dirty.txt"

  # Check 2: Missing walkthrough or < 2 Mermaid diagrams -> deny
  echo "console.log('work');" > "$repo/src.js"
  git -C "$repo" add src.js
  git -C "$repo" commit -m "feat: add src" --quiet

  local out_no_walkthrough
  out_no_walkthrough=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_no_walkthrough" ".decision" "deny" "Missing walkthrough must deny gh pr create"
  assert_contains "$(printf '%s' "$out_no_walkthrough" | jq -r '.reason')" "walkthrough"

  # Add walkthrough with only 1 mermaid block -> deny
  mkdir -p "$repo/docs/walkthroughs"
  cat << 'EOF' > "$repo/docs/walkthroughs/01-feature.md"
# Feature Walkthrough

```mermaid
graph TD;
  A-->B;
```
EOF
  git -C "$repo" add docs/walkthroughs/01-feature.md
  git -C "$repo" commit -m "docs: 1 mermaid" --quiet

  local out_1_mermaid
  out_1_mermaid=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_1_mermaid" ".decision" "deny" "Walkthrough with < 2 Mermaid blocks must deny"
  assert_contains "$(printf '%s' "$out_1_mermaid" | jq -r '.reason')" "Mermaid"

  # Fix walkthrough with 2 mermaid blocks, deep per-file analysis, and glossary
  cat << 'EOF' > "$repo/docs/walkthroughs/01-feature.md"
# Pull Request Mühendislik Rehberi: Çekirdek Başlangıç ve Mimari Kanon

## 1. Problem Bağlamı ve Mimari Kararlar
Uygulama giriş noktasını ve kanon mimari dokümantasyonunu standartlaştırmak için temel modül ve mimari referans dosyası oluşturuldu.

## 2. Mimari ve Veri Akışı Diyagramları
```mermaid
flowchart LR
  Entry["src.js (Bootstrap)"] --> ArchDoc["docs/canon/arch.md"]
```

```mermaid
sequenceDiagram
  Developer->>Entry: node src.js
  Entry-->>Developer: stdout ("work")
```

## 3. Dosya Bazlı Değişiklik Analizi

### `src.js` — [ÜRETİLDİ] (`Presentation / Entry`)
- **Ne Değişti / Ne Üretildi?:** Uygulamanın çalışma zamanı başlangıç çıktısını üreten `src.js` giriş betiği eklendi ve standart çıktı akışı yapılandırıldı.
- **Neden Değişti / Neden Üretildi?:** PR kapısı doğrulama hattında çalıştırılabilir minimal bir kaynak dosya giriş noktası sağlamak için üretildi.

### `docs/canon/arch.md` — [ÜRETİLDİ] (`Domain Canon`)
- **Ne Değişti / Ne Üretildi?:** Sistemin katman sınırlarını ve temel mimari sözleşmelerini tanımlayan `docs/canon/arch.md` referans dokümanı eklendi.
- **Neden Değişti / Neden Üretildi?:** Geliştiricilerin ve denetçi ajanların katman kurallarını tek bir kanonik kaynaktan doğrulayabilmesi için üretildi.

## 4. Kritik İş Mantığı, Kenar Durumlar (Edge Cases) ve Hata Yönetimi
Başlangıç betiği yan etkisiz çalışır; eksik argüman durumunda sıfır çıkış kodu korunur.

## 5. Somut Doğrulama Kanıtları
`test-command-hooks.sh` altındaki 5 aşamalı PR kapısı senaryosu ile tüm kontroller doğrulandı.

## 6. Kapsam Dışı (`docs/parking-lot.md`) ve Operasyonel Notlar
Ek CLI bayrakları kapsam dışı bırakıldı.

## Technical Glossary

| Term | Definition |
| :--- | :--- |
| Flow | Sequential process |
EOF
  git -C "$repo" add docs/walkthroughs/01-feature.md
  git -C "$repo" commit -m "docs: 2 mermaids and deep analysis" --quiet

  # Check 3: Modified technical doc missing Technical Glossary -> deny
  mkdir -p "$repo/docs/canon"
  cat << 'EOF' > "$repo/docs/canon/arch.md"
# Architecture

Some architecture description without glossary.
EOF
  git -C "$repo" add docs/canon/arch.md
  git -C "$repo" commit -m "docs: add arch without glossary" --quiet

  local out_no_glossary
  out_no_glossary=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_no_glossary" ".decision" "deny" "Doc without glossary must deny gh pr create"
  assert_contains "$(printf '%s' "$out_no_glossary" | jq -r '.reason')" "Glossary"

  # Fix doc with Technical Glossary
  cat << 'EOF' >> "$repo/docs/canon/arch.md"

## Technical Glossary

| Term | Definition |
| :--- | :--- |
| API | Application Programming Interface |
EOF
  git -C "$repo" add docs/canon/arch.md
  git -C "$repo" commit -m "docs: fix glossary" --quiet

  # Check 4: Missing or stale stamps -> deny
  local out_no_stamps
  out_no_stamps=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_no_stamps" ".decision" "deny" "Missing stamps must deny gh pr create"

  # Create valid stamps for current codeTreeSha
  "$STAMP_GATE" canon --verdict PASS --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"

  # Check 5: Drive-by modified file outside allowedFiles -> deny (even if documented in walkthrough)
  mkdir -p "$repo/src"
  echo "drive by" > "$repo/src/unrelated.ts"
  python3 -c '
p = "'"$repo"'/docs/walkthroughs/01-feature.md"
s = open(p, encoding="utf-8").read()
entry = """
### `src/unrelated.ts` — [ÜRETİLDİ] (`Infrastructure`)
- **Ne Değişti / Ne Üretildi?:** Kapsam dışı eklenen `unrelated.ts` yardımcı dosyası oluşturuldu.
- **Neden Değişti / Neden Üretildi?:** `allowedFiles` kapsam kilidi kontrolünü izole olarak test etmek için eklendi.
"""
open(p, "w", encoding="utf-8").write(s.replace("## 4. Kritik İş Mantığı", entry + "\n## 4. Kritik İş Mantığı"))
'
  git -C "$repo" add src/unrelated.ts docs/walkthroughs/01-feature.md
  git -C "$repo" commit -m "drive by edit" --quiet
  # Restamp canon with allowedFiles restricting to src.js (current sha, but unrelated.ts not in allowedFiles)
  "$STAMP_GATE" canon --verdict PASS --allow-file "src.js" --workspace "$repo"
  # Re-stamp security & tdd for current sha so stamps are fresh, but allowedFiles violation remains
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"

  local out_driveby
  out_driveby=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_driveby" ".decision" "deny" "Drive-by file outside allowedFiles must deny"
  assert_contains "$(printf '%s' "$out_driveby" | jq -r '.reason')" "allowedFiles"

  # Now fix: revert drive-by commit, update stamps to match HEAD
  git -C "$repo" reset --hard HEAD~1 --quiet

  "$STAMP_GATE" canon --verdict PASS --allow-file "src.js" --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"

  # All 5 checks satisfied -> allow!
  local out_all_pass
  out_all_pass=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_all_pass" ".decision" "allow" "When all 5 checks pass, gh pr create must be allowed"
}

test_walkthrough_deep_file_coverage_and_local_merge_gate() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)
  mkdir -p "$repo/src"
  echo "export const legacy = true;" > "$repo/src/LegacyHelper.ts"
  cat << 'EOF' > "$repo/README.md"
# Repo

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Repo | Kod deposu |
EOF
  git -C "$repo" add README.md src/LegacyHelper.ts
  git -C "$repo" commit -m "chore: init with legacy helper" --quiet

  git -C "$repo" checkout -b "feat/order-processing" --quiet

  # Touch 1 new file, 1 another new file, 1 deleted file, plus exempt docs/parking-lot.md
  mkdir -p "$repo/docs/walkthroughs"
  echo "export class OrderService { submit() { return true; } }" > "$repo/src/OrderService.ts"
  echo "export class OrderRepository { save() { return true; } }" > "$repo/src/OrderRepository.ts"
  git -C "$repo" rm -f src/LegacyHelper.ts --quiet
  echo "- [ ] V2 batch order retry queue" > "$repo/docs/parking-lot.md"
  git -C "$repo" add src/OrderService.ts src/OrderRepository.ts docs/parking-lot.md
  git -C "$repo" commit -m "feat(orders): add order service/repo and remove legacy helper" --quiet

  local p_pr_create
  p_pr_create=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')

  # Stamp canon & security upfront so walkthrough gate is isolated
  "$STAMP_GATE" canon --verdict PASS \
    --allow-file "src/OrderService.ts" \
    --allow-file "src/OrderRepository.ts" \
    --allow-file "src/LegacyHelper.ts" \
    --workspace "$repo"
  "$STAMP_GATE" security --verdict PASS --critical 0 --important 0 --workspace "$repo"
  "$STAMP_GATE" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high --workspace "$repo"

  # Case 1: Walkthrough has 2 Mermaids + Glossary, but NO '## Dosya Bazlı Değişiklik Analizi' heading -> deny
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Sipariş İşleme Rehberi

```mermaid
flowchart LR
  OrderService --> OrderRepository
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
  OrderService->>OrderRepository: save()
```

src/OrderService.ts, src/OrderRepository.ts ve src/LegacyHelper.ts güncellendi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| OrderService | Sipariş uygulama servisi |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: walkthrough without file analysis heading" --quiet

  local out_no_heading
  out_no_heading=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_no_heading" ".decision" "deny" "Walkthrough missing Dosya Bazlı Değişiklik Analizi heading must be denied"
  assert_contains "$(printf '%s' "$out_no_heading" | jq -r '.reason')" "Dosya Bazlı Değişiklik Analizi"

  # Case 2: Walkthrough omits src/OrderRepository.ts and deleted src/LegacyHelper.ts -> deny naming missing files
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Sipariş İşleme Rehberi

```mermaid
flowchart LR
  OrderService --> OrderRepository
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
  OrderService->>OrderRepository: save()
```

## Dosya Bazlı Değişiklik Analizi

### `src/OrderService.ts` — [ÜRETİLDİ] (`Application`)
- **Ne Değişti / Ne Üretildi?:** Sipariş oluşturma iş akışını koordine eden `OrderService` sınıfı ve `submit()` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Sunum katmanı ile veri erişim katmanı arasındaki sipariş doğrulama mantığını tek merkezde toplamak için üretildi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| OrderService | Sipariş uygulama servisi |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: walkthrough missing repository and deleted legacy file" --quiet

  local out_missing_files
  out_missing_files=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_missing_files" ".decision" "deny" "Walkthrough omitting changed/deleted files must be denied"
  local reason_missing
  reason_missing=$(printf '%s' "$out_missing_files" | jq -r '.reason')
  assert_contains "$reason_missing" "src/OrderRepository.ts" "Deny reason must explicitly name missing src/OrderRepository.ts"
  assert_contains "$reason_missing" "src/LegacyHelper.ts" "Deny reason must explicitly name missing deleted file src/LegacyHelper.ts"

  # Case 3: Walkthrough mentions all files under heading, but only with shallow 1-line bullets (no Ne/Neden depth) -> deny
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Sipariş İşleme Rehberi

```mermaid
flowchart LR
  OrderService --> OrderRepository
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
  OrderService->>OrderRepository: save()
```

## Dosya Bazlı Değişiklik Analizi
- `src/OrderService.ts`: Sipariş servisi eklendi.
- `src/OrderRepository.ts`: Sipariş deposu eklendi.
- `src/LegacyHelper.ts`: Eski yardımcı dosya silindi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| OrderService | Sipariş uygulama servisi |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: shallow 1-liner walkthrough" --quiet

  local out_shallow
  out_shallow=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_shallow" ".decision" "deny" "Shallow 1-line summary walkthrough without Ne/Neden explanations must be denied"

  # Case 3b: Partial laziness — 2 files have full H3 Ne/Neden, 3rd file has H3 heading with 1-word stub -> deny naming 3rd file
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Sipariş İşleme Rehberi

```mermaid
flowchart LR
  OrderService --> OrderRepository
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
```

## Dosya Bazlı Değişiklik Analizi

### `src/OrderService.ts` — [ÜRETİLDİ] (`Application`)
- **Ne Değişti / Ne Üretildi?:** Sipariş oluşturma iş akışını koordine eden `OrderService` sınıfı ve `submit()` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Sunum katmanı ile veri erişim katmanı arasındaki sipariş doğrulama mantığını izole etmek için üretildi.

### `src/OrderRepository.ts` — [ÜRETİLDİ] (`Infrastructure`)
- **Ne Değişti / Ne Üretildi?:** Kalıcı sipariş kaydını yöneten `OrderRepository` sınıfı ve `save()` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Domain/Application katmanını veritabanı altyapısından soyutlamak için üretildi.

### `src/LegacyHelper.ts` — [SİLİNDİ] (`Legacy`)
- **Ne Silindi?:** Silindi.
- **Neden Silindi?:** Eskiydi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| OrderService | Sipariş uygulama servisi |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: partial stub on LegacyHelper" --quiet

  local out_partial_stub
  out_partial_stub=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_partial_stub" ".decision" "deny" "Per-file block with 1-word stub must be denied"
  assert_contains "$(printf '%s' "$out_partial_stub" | jq -r '.reason')" "src/LegacyHelper.ts" "Deny reason must identify shallow file src/LegacyHelper.ts"

  # Case 4: Walkthrough contains unedited template placeholder -> deny
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Pull Request Mühendislik Rehberi: [Özellik / Düzeltme Başlığı]

```mermaid
flowchart LR
  OrderService --> OrderRepository
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
```

## Dosya Bazlı Değişiklik Analizi

### `src/OrderService.ts` — [ÜRETİLDİ | GÜNCELLENDİ | SİLİNDİ] (`Application`)
- **Ne Değişti / Ne Üretildi?:** Sipariş oluşturma iş akışını koordine eden `OrderService` sınıfı ve `submit()` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Sunum katmanı ile veri erişim katmanı arasındaki sipariş doğrulama mantığını izole etmek için üretildi.

### `src/OrderRepository.ts` — [ÜRETİLDİ] (`Infrastructure`)
- **Ne Değişti / Ne Üretildi?:** Kalıcı sipariş kaydını yöneten `OrderRepository` sınıfı ve `save()` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Domain/Application katmanını veritabanı altyapısından soyutlamak için üretildi.

### `src/LegacyHelper.ts` — [SİLİNDİ] (`Legacy`)
- **Ne Silindi?:** Artık kullanılmayan `legacy` bayrağını taşıyan `LegacyHelper.ts` modülü tamamen kaldırıldı.
- **Neden Silindi?:** Yeni `OrderService` akışı devreye alındığından ölü kod (dead code) birikimini önlemek için silindi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| OrderService | Sipariş uygulama servisi |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: walkthrough with leftover template placeholder" --quiet

  local out_placeholder
  out_placeholder=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_placeholder" ".decision" "deny" "Walkthrough with leftover template placeholders must be denied"

  # Also verify local git merge into main (no remote) denies before fixing walkthrough
  git -C "$repo" checkout main --quiet
  local p_local_merge
  p_local_merge=$(jq -nc --arg ws "$repo" --arg cmd "git merge feat/order-processing" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  local out_merge_deny
  out_merge_deny=$(printf '%s' "$p_local_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_deny" ".decision" "deny" "Local merge into main must also deny invalid/placeholder walkthrough"
  git -C "$repo" checkout feat/order-processing --quiet

  # Case 5: Complete, deep engineering walkthrough covering 100% of non-exempt files -> allow!
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-12-orders.md"
# Pull Request Mühendislik Rehberi: Sipariş İşleme Akışı ve Legacy Temizliği

## 1. Problem Bağlamı ve Mimari Kararlar
Dağınık yardımcı fonksiyonlarla yürütülen sipariş kaydı, katman sınırlarını koruyan `OrderService` ve `OrderRepository` bileşenlerine taşındı; eski `LegacyHelper` kaldırıldı.

## 2. Mimari ve Veri Akışı Diyagramları
```mermaid
flowchart LR
  OrderService["Application: OrderService"] --> OrderRepository["Infrastructure: OrderRepository"]
```

```mermaid
sequenceDiagram
  Client->>OrderService: submit()
  OrderService->>OrderRepository: save()
  OrderRepository-->>OrderService: true
```

## 3. Dosya Bazlı Değişiklik Analizi

### `src/OrderService.ts` — [ÜRETİLDİ] (`Application`)
- **Ne Değişti / Ne Üretildi?:** Sipariş gönderim adımlarını yöneten `OrderService` sınıfı ve `submit(): boolean` metodu oluşturuldu.
- **Neden Değişti / Ne Üretildi?:** İstemci çağrılarının doğrudan veri katmanına erişmesini engelleyip uygulama kurallarını merkezi katmanda yürütmek için üretildi.

### `src/OrderRepository.ts` — [ÜRETİLDİ] (`Infrastructure`)
- **Ne Değişti / Ne Üretildi?:** Sipariş varlıklarının kalıcı depoya yazılmasını sağlayan `OrderRepository` sınıfı ve `save(): boolean` metodu eklendi.
- **Neden Değişti / Ne Üretildi?:** Kalıcılık detaylarını uygulama mantığından ayırarak Clean Architecture bağımlılık yönünü korumak için üretildi.

### `src/LegacyHelper.ts` — [SİLİNDİ] (`Legacy`)
- **Ne Silindi?:** Eski statik `legacy = true` sabiti ve kullanılmayan yardımcı modül kod tabanından tamamen kaldırıldı.
- **Neden Silindi?:** Sipariş akışı `OrderService` üzerine taşındıktan sonra hiçbir çağrıcısı kalmayan ölü kodu temizlemek için silindi.

## 4. Kritik İş Mantığı, Kenar Durumlar (Edge Cases) ve Hata Yönetimi
Kayıt başarısız olduğunda `save()` hatası yutulmadan üst katmana iletilir.

## 5. Somut Doğrulama Kanıtları
Birim testleri `./scripts/run-quiet.sh unit -- npm test` komutuyla sıfır hata ile doğrulandı; `canon-pass.json` ve `security-pass.json` damgalandı.

## 6. Kapsam Dışı (`docs/parking-lot.md`) ve Operasyonel Notlar
Toplu sipariş tekrar deneme kuyruğu `docs/parking-lot.md` dosyasına aktarıldı.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **OrderService** | Sipariş oluşturma iş akışını koordine eden uygulama katmanı servisi. |
| **OrderRepository** | Sipariş verisinin kalıcı depoya yazılmasından sorumlu altyapı bileşeni. |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-12-orders.md
  git -C "$repo" commit -m "docs: complete deep walkthrough" --quiet

  # Check gh pr create -> allow!
  local out_pr_allow
  out_pr_allow=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_allow" ".decision" "allow" "Comprehensive walkthrough covering all diff files must allow gh pr create"

  # Check local merge into main (no remote) -> allow!
  git -C "$repo" checkout main --quiet
  local out_merge_allow
  out_merge_allow=$(printf '%s' "$p_local_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_allow" ".decision" "allow" "Comprehensive walkthrough covering all diff files must allow local merge when no remote exists"
}

test_post_command_sets_pr_audit_flag_and_triggers_graphify_on_merge() {
  [ -x "$POST_COMMAND_HOOKS" ] || { echo "post-command-hooks.sh missing or not executable: $POST_COMMAND_HOOKS" >&2; return 1; }

  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feature/post-test" --quiet

  # 1. Successful gh pr create triggers pr-audit-pending.json
  local p_pr_create
  p_pr_create=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" --arg url "https://github.com/example/repo/pull/42" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}, toolOutput: {output: $url}}')
  local out_pr_create
  out_pr_create=$(printf '%s' "$p_pr_create" | "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_pr_create" "PostToolUse must output {} on stdout"

  local state_dir
  state_dir="$(cd "$REPO_ROOT" && ./scripts/stamp-gate.sh tree-sha --workspace "$repo" >/dev/null && source "$REPO_ROOT/scripts/hooks/common.sh" && harness_state_dir "$repo")"
  [ -f "$state_dir/pr-audit-pending.json" ] || { echo "Expected pr-audit-pending.json to be created" >&2; return 1; }
  assert_json_field "$state_dir/pr-audit-pending.json" ".stopRetries" "0"
  assert_json_field "$state_dir/pr-audit-pending.json" ".auditDispatched" "false"
  assert_json_field "$state_dir/pr-audit-pending.json" ".prUrl" "https://github.com/example/repo/pull/42"

  # 2. Failed gh pr create (error present) does NOT write flag
  rm -f "$state_dir/pr-audit-pending.json"
  local p_pr_err
  p_pr_err=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" --arg err "GraphQL error: pull request already exists" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}, error: $err}')
  local out_pr_err
  out_pr_err=$(printf '%s' "$p_pr_err" | "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_pr_err" "PostToolUse must output {} on error"
  [ ! -f "$state_dir/pr-audit-pending.json" ] || { echo "pr-audit-pending.json should not exist on command error" >&2; return 1; }

  # 3. Quoted command string does NOT trigger pr-audit-pending.json
  local p_commit
  p_commit=$(jq -nc --arg ws "$repo" --arg cmd 'git commit -m "gh pr create"' \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}, toolOutput: {output: "commit created"}}')
  local out_commit
  out_commit=$(printf '%s' "$p_commit" | "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_commit" "PostToolUse must output {}"
  [ ! -f "$state_dir/pr-audit-pending.json" ] || { echo "Quoted command must not trigger pr-audit-pending.json" >&2; return 1; }

  # 4. Trigger graphify on gh pr merge
  local mock_log="$repo/.mock_graphify.log"
  local mock_graphify="$repo/mock-graphify.sh"
  cat << EOF > "$mock_graphify"
#!/usr/bin/env bash
echo "GRAPHIFY_CALLED: \$*" >> "$mock_log"
EOF
  chmod +x "$mock_graphify"

  mkdir -p "$repo/graphify-out"
  local p_merge
  p_merge=$(jq -nc --arg ws "$repo" --arg cmd "gh pr merge --auto --squash" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}, toolOutput: {output: "Merged"}}')

  local out_merge
  out_merge=$(printf '%s' "$p_merge" | HARNESS_GRAPHIFY_BIN="$mock_graphify" "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_merge" "PostToolUse must output {}"
  [ -f "$mock_log" ] || { echo "Expected mock graphify to have been called" >&2; return 1; }
  local log_content
  log_content=$(cat "$mock_log")
  assert_contains "$log_content" "--update --no-viz" "Graphify must be invoked with --update --no-viz"
  [ -f "$repo/.harness/logs/graphify-hook.log" ] || { echo "Expected graphify-hook.log to exist" >&2; return 1; }

  # 4b. PostToolUse parity for gh pr -R owner/repo create and bash -c 'gh pr create'
  local post_cmd
  for post_cmd in \
    "gh pr -R o/r create --fill" \
    "bash -c 'gh pr create --fill'"
  do
    rm -f "$state_dir/pr-audit-pending.json"
    local p_post_parity out_post_parity
    p_post_parity=$(jq -nc --arg ws "$repo" --arg cmd "$post_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}, toolOutput: {output: "https://github.com/o/r/pull/99\n"}}')
    out_post_parity=$(printf '%s' "$p_post_parity" | HARNESS_GRAPHIFY_BIN="$mock_graphify" "$POST_COMMAND_HOOKS")
    assert_eq "{}" "$out_post_parity"
    [ -f "$state_dir/pr-audit-pending.json" ] || { echo "Expected pr-audit-pending.json for '$post_cmd'" >&2; return 1; }
    assert_json_field "$(cat "$state_dir/pr-audit-pending.json")" ".prUrl" "https://github.com/o/r/pull/99"
  done

  # 5. Respect .harness-ignore
  touch "$repo/.harness-ignore"
  rm -f "$mock_log"
  local out_ignored
  out_ignored=$(printf '%s' "$p_merge" | HARNESS_GRAPHIFY_BIN="$mock_graphify" "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_ignored"
  [ ! -f "$mock_log" ] || { echo "Ignored workspace must not invoke graphify" >&2; return 1; }
}

test_cross_worktree_cd_and_git_C_resolution() {
  local main_repo wt_parent wt_admin
  main_repo=$(make_temp_repo)
  echo "init" > "$main_repo/README.md"
  git -C "$main_repo" add README.md
  git -C "$main_repo" commit -m "chore: init" --quiet
  git -C "$main_repo" remote add origin "https://github.com/example/kedo.git"

  wt_parent=$(mktemp -d "${TMPDIR:-/tmp}/harness-wt-cmd.XXXXXX")
  echo "$wt_parent" >> "$_HARNESS_TEMP_TRACKER"
  wt_admin="$wt_parent/kedo-admin"
  git -C "$main_repo" worktree add "$wt_admin" -b "feat/admin" --quiet

  # 1. cd <wt_admin> && npm install uses wt_admin context7 state, not main_repo
  local p_pkg_wt p_pkg_main out_pkg_deny out_pkg_allow out_pkg_main
  p_pkg_wt=$(jq -nc --arg ws "$main_repo" --arg cmd "cd \"$wt_admin\" && npm install left-pad" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  p_pkg_main=$(jq -nc --arg ws "$main_repo" --arg cmd "cd \"$main_repo\" && npm install left-pad" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')

  out_pkg_deny=$(printf '%s' "$p_pkg_wt" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pkg_deny" ".decision" "deny" "Unverified package install in sibling worktree must be denied"

  "$STAMP_GATE" context7 --workspace "$wt_admin" --package "left-pad" --version "1.3.0" --source "locked"
  out_pkg_allow=$(printf '%s' "$p_pkg_wt" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pkg_allow" ".decision" "allow" "Package verified in wt_admin must allow cd <wt_admin> && npm install"

  out_pkg_main=$(printf '%s' "$p_pkg_main" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pkg_main" ".decision" "deny" "main_repo without context7 stamp must still deny npm install"

  # 2. git -C <wt_admin> push & cd <wt_admin> && git push vs git -C <main_repo> push & subshell CWD isolation
  local out_push_wt out_cd_push_wt out_push_main out_subshell_push
  out_push_wt=$(jq -nc --arg ws "$main_repo" --arg cmd "git -C \"$wt_admin\" push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_wt" ".decision" "allow" "git -C <wt_admin> push on feat/admin must be allowed"

  out_cd_push_wt=$(jq -nc --arg ws "$main_repo" --arg cmd "cd \"$wt_admin\" && git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_cd_push_wt" ".decision" "allow" "cd <wt_admin> && git push on feat/admin must be allowed"

  out_push_main=$(jq -nc --arg ws "$main_repo" --arg cmd "git -C \"$main_repo\" push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_main" ".decision" "deny" "git -C <main_repo> push on main must be denied"

  out_subshell_push=$(jq -nc --arg ws "$main_repo" --arg cmd "(cd \"$wt_admin\" && echo ok) && git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_subshell_push" ".decision" "deny" "Subshell cd must not leak CWD to subsequent git push on main"
}

test_gitignored_local_walkthrough_pr_and_local_merge_gates() {
  local repo
  repo=$(make_temp_repo)
  cat << 'EOF' > "$repo/.gitignore"
docs/walkthroughs/*
EOF
  cat << 'EOF' > "$repo/README.md"
# Kedo

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Walkthrough | PR mühendislik rehberi |
EOF
  git -C "$repo" add .gitignore README.md
  git -C "$repo" commit -m "chore: init with gitignored walkthroughs" --quiet

  git -C "$repo" checkout -b "feat/gitignore-wt" --quiet
  mkdir -p "$repo/src"
  echo "export const feature = true;" > "$repo/src/Feature.ts"
  git -C "$repo" add src/Feature.ts
  git -C "$repo" commit -m "feat: add Feature.ts" --quiet

  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Feature.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  local p_pr_create
  p_pr_create=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')

  # 1. No local walkthrough yet -> deny
  local out_missing
  out_missing=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_missing" ".decision" "deny" "Missing gitignored local walkthrough must deny"
  assert_contains "$(printf '%s' "$out_missing" | jq -r '.reason')" "walkthrough"

  # 2. Older invalid walkthrough (only 1 mermaid) -> deny with mermaid error
  mkdir -p "$repo/docs/walkthroughs"
  cat << 'EOF' > "$repo/docs/walkthroughs/01-old.md"
# Old Walkthrough

```mermaid
flowchart LR
  A --> B
```
EOF
  local out_old_bad
  out_old_bad=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_old_bad" ".decision" "deny" "Invalid local gitignored walkthrough must deny"
  assert_contains "$(printf '%s' "$out_old_bad" | jq -r '.reason')" "Mermaid"

  # 3. Newer walkthrough (mtime strictly newer) with 2 mermaids + full Ne/Neden BUT missing glossary -> deny mentioning glossary
  cat << 'EOF' > "$repo/docs/walkthroughs/02-new.md"
# Yeni Walkthrough

```mermaid
flowchart LR
  Feature["src/Feature.ts"] --> Core
```

```mermaid
sequenceDiagram
  App->>Feature: read()
```

## Dosya Bazlı Değişiklik Analizi

### `src/Feature.ts` — [ÜRETİLDİ] (`Domain`)
- **Ne Değişti / Ne Üretildi?:** Özellik bayrağını sunan `Feature.ts` modülü ve `feature` sabiti üretildi.
- **Neden Değişti / Neden Üretildi?:** `.gitignore` kapsamındaki yerel walkthrough doğrulama testini çalıştırmak için üretildi.
EOF
  python3 -c '
import os, time, sys
old_p, new_p = sys.argv[1], sys.argv[2]
now = time.time()
os.utime(old_p, (now - 20, now - 20))
os.utime(new_p, (now, now))
' "$repo/docs/walkthroughs/01-old.md" "$repo/docs/walkthroughs/02-new.md"

  local out_no_glossary
  out_no_glossary=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_no_glossary" ".decision" "deny" "Gitignored walkthrough without glossary must deny"
  assert_contains "$(printf '%s' "$out_no_glossary" | jq -r '.reason')" "Glossary"

  # 4. Add glossary to newer walkthrough (keep 01-old.md invalid!) -> gh pr create AND local git merge must allow!
  cat << 'EOF' >> "$repo/docs/walkthroughs/02-new.md"

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Feature | Özellik bayrağı modülü |
EOF
  python3 -c 'import os, time, sys; now=time.time(); os.utime(sys.argv[1], (now-20, now-20)); os.utime(sys.argv[2], (now+2, now+2))' \
    "$repo/docs/walkthroughs/01-old.md" "$repo/docs/walkthroughs/02-new.md"

  local out_pr_ok
  out_pr_ok=$(printf '%s' "$p_pr_create" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_ok" ".decision" "allow" "Newest valid gitignored walkthrough must allow gh pr create"

  git -C "$repo" checkout main --quiet
  local out_merge_ok
  out_merge_ok=$(jq -nc --arg ws "$repo" --arg cmd "git merge feat/gitignore-wt" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_ok" ".decision" "allow" "Valid gitignored walkthrough must also allow local git merge"
}

test_detached_linked_worktree_context7_survives_commit() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable: $STAMP_GATE" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local main_repo wt_parent wt_detached
  main_repo=$(make_temp_repo)
  echo "init" > "$main_repo/README.md"
  git -C "$main_repo" add README.md
  git -C "$main_repo" commit -m "chore: init" --quiet

  wt_parent=$(mktemp -d "/tmp/harness-wt-detached-cmd.XXXXXX")
  echo "$wt_parent" >> "$_HARNESS_TEMP_TRACKER"
  wt_detached="$wt_parent/swarm-detached"
  git -C "$main_repo" worktree add --detach "$wt_detached" --quiet

  local p_pkg p_pkg_cross p_unstamped
  p_pkg=$(jq -nc --arg ws "$wt_detached" --arg cmd "npm install zod@^3.24.0" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  p_pkg_cross=$(jq -nc --arg ws "$main_repo" --arg cmd "cd \"$wt_detached\" && npm install zod@^3.24.0" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')
  p_unstamped=$(jq -nc --arg ws "$wt_detached" --arg cmd "npm install express" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}')

  # 1. Before stamp -> deny
  local out_deny
  out_deny=$(printf '%s' "$p_pkg" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_deny" ".decision" "deny" "Unverified npm install in detached linked worktree must deny"

  # 2. Stamp context7 -> allow before commit
  "$STAMP_GATE" context7 --workspace "$wt_detached" --package "zod" --version "3.24.0" --source "greenfield-latest"
  local out_allow_before
  out_allow_before=$(printf '%s' "$p_pkg" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_allow_before" ".decision" "allow" "Stamped npm install must allow before commit"

  # 3. Make a commit on detached HEAD in the linked worktree -> context7 stamp must remain active
  echo "export const worker = true;" > "$wt_detached/worker.ts"
  git -C "$wt_detached" add worker.ts
  git -C "$wt_detached" commit -m "feat: worker commit on detached worktree" --quiet

  local out_allow_after out_allow_cross out_unstamped
  out_allow_after=$(printf '%s' "$p_pkg" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_allow_after" ".decision" "allow" "Stamped npm install in detached linked worktree must stay allowed after commit"

  out_allow_cross=$(printf '%s' "$p_pkg_cross" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_allow_cross" ".decision" "allow" "Cross-worktree cd into detached linked worktree must see preserved context7 stamp after commit"

  out_unstamped=$(printf '%s' "$p_unstamped" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_unstamped" ".decision" "deny" "Unstamped package must still be denied after commit"
}

test_hook_input_cwd_resolves_sibling_worktree_without_cd() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  [ -x "$POST_COMMAND_HOOKS" ] || { echo "post-command-hooks.sh missing or not executable: $POST_COMMAND_HOOKS" >&2; return 1; }
  [ -x "$STAMP_GATE" ] || { echo "stamp-gate.sh missing or not executable: $STAMP_GATE" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local main_repo wt_parent wt_feat wt_detached
  main_repo=$(make_temp_repo)
  cat << 'EOF' > "$main_repo/README.md"
# Repo

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Repo | Kod deposu |
EOF
  git -C "$main_repo" add README.md
  git -C "$main_repo" commit -m "chore: init" --quiet
  git -C "$main_repo" remote add origin "https://github.com/example/swarm-cwd.git"

  wt_parent=$(mktemp -d "${TMPDIR:-/tmp}/harness-wt-cwd-cmd.XXXXXX")
  echo "$wt_parent" >> "$_HARNESS_TEMP_TRACKER"
  wt_feat="$wt_parent/worker-feat"
  wt_detached="$wt_parent/worker-detached"
  git -C "$main_repo" worktree add "$wt_feat" -b "feat/cwd-worker" --quiet
  git -C "$main_repo" worktree add --detach "$wt_detached" --quiet

  # 1. git push without cd when HOOK_INPUT.cwd is wt_feat -> allow (while cwd=main_repo denies)
  local out_push_wt out_push_main out_push_explicit_c out_push_bad_cwd
  out_push_wt=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "git push"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_wt" ".decision" "allow" "git push with HOOK_INPUT.cwd in sibling worktree must allow"

  out_push_main=$(jq -nc --arg ws "$main_repo" --arg cwd "$main_repo" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "git push"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_main" ".decision" "deny" "git push with HOOK_INPUT.cwd in main_repo must deny"

  out_push_explicit_c=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" --arg cmd "git -C \"$main_repo\" push" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_explicit_c" ".decision" "deny" "Explicit git -C main_repo must override HOOK_INPUT.cwd"

  out_push_bad_cwd=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_parent/does-not-exist" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "git push"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_push_bad_cwd" ".decision" "deny" "Invalid HOOK_INPUT.cwd must fall back safely to workspace"

  # 2. npm install without cd resolves context7 state in HOOK_INPUT.cwd worktree (including detached-wt-*)
  local out_npm_deny out_npm_allow out_npm_main out_det_deny out_det_allow
  out_npm_deny=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "npm install zod@^3.24.0"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_npm_deny" ".decision" "deny" "Unstamped npm install in cwd sibling worktree must deny"

  "$STAMP_GATE" context7 --workspace "$wt_feat" --package "zod" --version "3.24.0" --source "locked"
  out_npm_allow=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "npm install zod@^3.24.0"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_npm_allow" ".decision" "allow" "Stamped npm install in cwd sibling worktree must allow without cd"

  out_npm_main=$(jq -nc --arg ws "$main_repo" --arg cwd "$main_repo" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "npm install zod@^3.24.0"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_npm_main" ".decision" "deny" "main_repo remains unstamped when HOOK_INPUT.cwd is main_repo"

  out_det_deny=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_detached" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "npm install zod@^3.24.0"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_det_deny" ".decision" "deny" "Detached sibling worktree via cwd must deny before stamp"
  "$STAMP_GATE" context7 --workspace "$wt_detached" --package "zod" --version "3.24.0" --source "locked"
  out_det_allow=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_detached" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "npm install zod@^3.24.0"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_det_allow" ".decision" "allow" "Detached sibling worktree via cwd must allow after stamp"

  # 3. gh pr create without cd resolves wt_feat PR checks + post-command writes pr-audit-pending.json into wt_feat
  mkdir -p "$wt_feat/src" "$wt_feat/docs/walkthroughs"
  echo "export const c = 1;" > "$wt_feat/src/Feature.ts"
  cat << 'EOF' > "$wt_feat/docs/walkthroughs/2026-11-26-cwd.md"
# Pull Request Mühendislik Rehberi: CWD Testi

```mermaid
flowchart LR
  Cwd["HOOK_INPUT.cwd"] --> Feature["src/Feature.ts"]
```

```mermaid
sequenceDiagram
  Hook->>Worker: resolve cwd
```

## Dosya Bazlı Değişiklik Analizi

### `src/Feature.ts` — [ÜRETİLDİ] (`Domain`)
- **Ne Değişti / Ne Üretildi?:** `HOOK_INPUT.cwd` testi için `Feature.ts` modülü ve `c` sabiti oluşturuldu.
- **Neden Değişti / Neden Üretildi?:** Kardeş worktree içinde `cd` olmadan `gh pr create` kapısını doğrulamak için üretildi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| HOOK_INPUT.cwd | Kanca çalışma dizini alanı |
EOF
  git -C "$wt_feat" add src/Feature.ts docs/walkthroughs/2026-11-26-cwd.md
  git -C "$wt_feat" commit -m "feat: add feature and walkthrough" --quiet
  "$STAMP_GATE" canon --workspace "$wt_feat" --verdict PASS --allow-file "src/Feature.ts"
  "$STAMP_GATE" security --workspace "$wt_feat" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$wt_feat" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  local out_pr_wt out_post_pr pending_wt
  out_pr_wt=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" \
    '{workspacePaths: [$ws], cwd: $cwd, toolCall: {name: "run_command", args: {CommandLine: "gh pr create --fill"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_wt" ".decision" "allow" "gh pr create with HOOK_INPUT.cwd in wt_feat must allow without cd"

  out_post_pr=$(jq -nc --arg ws "$main_repo" --arg cwd "$wt_feat" \
    '{workspacePaths: [$ws], cwd: $cwd, conversationId: "conv-cwd", toolCall: {name: "run_command", args: {CommandLine: "gh pr create --fill"}}, toolOutput: {output: "https://github.com/example/swarm-cwd/pull/7"}}' \
    | "$POST_COMMAND_HOOKS")
  assert_eq "{}" "$out_post_pr" "post-command-hooks.sh must output {}"
  pending_wt="$wt_feat/.harness/state/feat-cwd-worker/pr-audit-pending.json"
  [ -f "$pending_wt" ] || { echo "Expected pr-audit-pending.json in $pending_wt" >&2; return 1; }
  [ ! -f "$main_repo/.harness/state/main/pr-audit-pending.json" ] || { echo "main_repo must not receive wt_feat pr-audit-pending.json" >&2; return 1; }
  assert_json_field "$pending_wt" ".conversationId" "conv-cwd"
}

test_conditional_ui_pr_and_local_merge_gates_and_live_mode_guard() {
  export HARNESS_DISABLE_DAEMON=1
  local repo mock_dir mock_cfg mock_bin
  repo=$(make_temp_repo)
  mock_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-ui-gate.XXXXXX")
  echo "$mock_dir" >> "$_HARNESS_TEMP_TRACKER"
  mock_cfg="$mock_dir/mock-cfg"
  mock_bin="$mock_dir/mock-impeccable"
  mkdir -p "$mock_cfg"

  cat << 'EOF' > "$mock_bin"
#!/usr/bin/env bash
echo '[]'
exit 0
EOF
  chmod +x "$mock_bin"

  cat << 'EOF' > "$repo/README.md"
# UI Gate Demo

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| UI Gate | Koşullu arayüz kalite kapısı |
EOF
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  git -C "$repo" checkout -b "feat/ui-card" --quiet
  mkdir -p "$repo/src/ui" "$repo/docs/walkthroughs"
  echo "export const Card = () => '<div />'; " > "$repo/src/ui/Card.tsx"
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-26-ui-card.md"
# Pull Request Mühendislik Rehberi: UI Card Bileşeni

## 1. Problem Bağlamı ve Mimari Kararlar
Kullanıcı arayüzünde kart bileşeni sadeleştirildi ve deterministik UI doğrulama kapısına bağlandı.

## 2. Mimari ve Veri Akışı Diyagramları
```mermaid
flowchart LR
  Card["src/ui/Card.tsx"] --> Detector["impeccable detect"]
```

```mermaid
sequenceDiagram
  Dev->>StampGate: ui --verdict PASS
  StampGate-->>Dev: ui-pass.json
```

## 3. Dosya Bazlı Değişiklik Analizi

### `src/ui/Card.tsx` — [ÜRETİLDİ] (`Presentation`)
- **Ne Değişti / Ne Üretildi?:** `Card` sunum bileşeni ve temel JSX işaretlemesi eklendi.
- **Neden Değişti / Ne Üretildi?:** Koşullu `ui-pass.json` PR ve yerel merge kapısını gerçek Web UI dosyası üzerinde doğrulamak için üretildi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Presentation | Arayüz sunum katmanı |
EOF
  git -C "$repo" add src/ui/Card.tsx docs/walkthroughs/2026-11-26-ui-card.md
  git -C "$repo" commit -m "feat: add Card.tsx and walkthrough" --quiet

  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/ui/Card.tsx"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high

  local p_pr p_merge out_pr_no_imp out_pr_deny out_merge_deny out_pr_allow out_merge_allow
  p_pr=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "gh pr create --fill"}}}')
  p_merge=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "git merge feat/ui-card"}}}')

  # 1. Without Impeccable installed -> gh pr create is allowed even without ui-pass.json
  out_pr_no_imp=$(printf '%s' "$p_pr" | HARNESS_CONFIG_DIR="$mock_cfg" env -u HARNESS_IMPECCABLE_BIN -u HARNESS_IMPECCABLE_SKILL_DIR "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_no_imp" ".decision" "allow" "gh pr create must allow without ui-pass.json when Impeccable is not installed"

  # 2. With Impeccable installed & missing ui-pass.json -> both gh pr create and local git merge are denied
  out_pr_deny=$(printf '%s' "$p_pr" | HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_deny" ".decision" "deny" "gh pr create must deny without ui-pass.json when Impeccable is installed"
  assert_contains "$(printf '%s' "$out_pr_deny" | jq -r '.reason')" "ui stamp"

  git -C "$repo" checkout main --quiet
  out_merge_deny=$(printf '%s' "$p_merge" | HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_deny" ".decision" "deny" "Local merge into main must deny without ui-pass.json when Impeccable is installed"
  assert_contains "$(printf '%s' "$out_merge_deny" | jq -r '.reason')" "ui-pass.json"

  # 3. Stamp ui-pass.json on feat/ui-card -> both gh pr create and local git merge allow
  git -C "$repo" checkout feat/ui-card --quiet
  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0

  out_pr_allow=$(printf '%s' "$p_pr" | HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_allow" ".decision" "allow" "gh pr create must allow after ui-pass.json stamp"

  git -C "$repo" checkout main --quiet
  # Incomplete scannedWebFiles must be caught even on main checkout where Card.tsx only exists on target branch
  local ui_stamp_file ui_stamp_tmp out_merge_incomplete
  ui_stamp_file="$repo/.harness/state/feat-ui-card/ui-pass.json"
  ui_stamp_tmp=$(jq -c '.scannedWebFiles = []' "$ui_stamp_file")
  printf '%s\n' "$ui_stamp_tmp" > "$ui_stamp_file"
  out_merge_incomplete=$(printf '%s' "$p_merge" | HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_incomplete" ".decision" "deny" "Local merge into main must deny incomplete scannedWebFiles on newly added target-branch UI file"
  assert_contains "$(printf '%s' "$out_merge_incomplete" | jq -r '.reason')" "scannedWebFiles"

  git -C "$repo" checkout feat/ui-card --quiet
  HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" \
    "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0
  git -C "$repo" checkout main --quiet
  out_merge_allow=$(printf '%s' "$p_merge" | HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$mock_bin" "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_allow" ".decision" "allow" "Local merge into main must allow after ui-pass.json stamp"

  # 4. Gate 5: impeccable live unsandboxed fallback guard
  local out_live_npx out_live_bin out_live_chat out_live_off
  out_live_npx=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "npx impeccable live"}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_live_npx" ".decision" "deny" "npx impeccable live without IMPECCABLE_LIVE_COPY_AGENT must be denied"
  assert_contains "$(printf '%s' "$out_live_npx" | jq -r '.reason')" "IMPECCABLE_LIVE_COPY_AGENT"

  out_live_bin=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: ".agent/skills/impeccable/scripts/impeccable live"}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_live_bin" ".decision" "deny" "Direct impeccable live without IMPECCABLE_LIVE_COPY_AGENT must be denied"

  out_live_chat=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "DO_NOT_TRACK=1 IMPECCABLE_LIVE_COPY_AGENT=chat npx impeccable live"}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_live_chat" ".decision" "allow" "impeccable live with IMPECCABLE_LIVE_COPY_AGENT=chat must be allowed"

  out_live_off=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "export IMPECCABLE_LIVE_COPY_AGENT=off && impeccable live"}}}' | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_live_off" ".decision" "allow" "impeccable live after export IMPECCABLE_LIVE_COPY_AGENT=off must be allowed"

  # 5. Live guard bypass hardening (npx -p, npm exec, pnpm dlx, unset, env -u, env -i)
  local bypass_cmd
  for bypass_cmd in \
    "npx -p impeccable impeccable live" \
    "npm exec impeccable -- live" \
    "pnpm dlx impeccable live" \
    "export IMPECCABLE_LIVE_COPY_AGENT=chat && unset IMPECCABLE_LIVE_COPY_AGENT && impeccable live" \
    "IMPECCABLE_LIVE_COPY_AGENT=chat env -u IMPECCABLE_LIVE_COPY_AGENT impeccable live" \
    "IMPECCABLE_LIVE_COPY_AGENT=chat env -i npx impeccable live"
  do
    local out_byp_cmd
    out_byp_cmd=$(jq -nc --arg ws "$repo" --arg cmd "$bypass_cmd" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_byp_cmd" ".decision" "deny" "Live guard must deny bypass: $bypass_cmd"
  done
}

test_tdd_gate_blocks_code_pr_and_merge_but_allows_doc_only() {
  local repo
  repo=$(make_temp_repo)
  cat << 'EOF' > "$repo/README.md"
# TDD Gate Test

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| TDD | Test güdümlü geliştirme |
EOF
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet

  # 1. Code branch without tdd-pass.json -> both gh pr create and local git merge denied
  git -C "$repo" checkout -b "feat/calc" --quiet
  mkdir -p "$repo/src" "$repo/docs/walkthroughs"
  echo "export const add = (a: number, b: number) => a + b;" > "$repo/src/Calc.ts"
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-26-calc.md"
# Walkthrough

```mermaid
flowchart LR
  Input --> Calc
```

```mermaid
sequenceDiagram
  Caller->>Calc: add(1, 2)
```

## Dosya Bazlı Değişiklik Analizi

### `src/Calc.ts` — [ÜRETİLDİ] (`Domain`)
- **Ne Değişti / Ne Üretildi?:** Toplama işlemini gerçekleştiren saf `add` fonksiyonu `src/Calc.ts` dosyasına eklendi.
- **Neden Değişti / Neden Üretildi?:** Kod değişikliği içeren dallarda `tdd-pass.json` PR ve yerel merge kapısını doğrulamak için üretildi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| TDD | Test güdümlü geliştirme |
EOF
  git -C "$repo" add src/Calc.ts docs/walkthroughs/2026-11-26-calc.md
  git -C "$repo" commit -m "feat: add Calc" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Calc.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0

  local p_pr p_merge out_pr_deny out_merge_deny out_pr_allow out_merge_allow
  p_pr=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "gh pr create --fill"}}}')
  p_merge=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "git merge feat/calc"}}}')

  out_pr_deny=$(printf '%s' "$p_pr" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_deny" ".decision" "deny" "gh pr create must deny without tdd-pass.json when code changed"
  assert_contains "$(printf '%s' "$out_pr_deny" | jq -r '.reason')" "tdd stamp"

  git -C "$repo" checkout main --quiet
  out_merge_deny=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_deny" ".decision" "deny" "Local merge must deny without tdd-pass.json when code changed"
  assert_contains "$(printf '%s' "$out_merge_deny" | jq -r '.reason')" "tdd-pass.json"

  # 2. Stamp tdd-pass.json -> both gh pr create and local git merge allow
  git -C "$repo" checkout feat/calc --quiet
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high
  out_pr_allow=$(printf '%s' "$p_pr" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_pr_allow" ".decision" "allow" "gh pr create must allow after tdd-pass.json stamp"

  git -C "$repo" checkout main --quiet
  out_merge_allow=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_allow" ".decision" "allow" "Local merge must allow after tdd-pass.json stamp"

  # 2b. C3 & I2: Local merge must deny security-pass.json and tdd-pass.json tamper/missing/stale states
  git -C "$repo" checkout main --quiet
  local sec_file="$repo/.harness/state/feat-calc/security-pass.json"
  local out_sec_fail out_sec_imp out_sec_stale out_sec_missing
  jq -c '.verdict = "FAIL" | .criticalCount = 0 | .importantCount = 0' "$sec_file" > "$sec_file.tmp" && mv "$sec_file.tmp" "$sec_file"
  out_sec_fail=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_sec_fail" ".decision" "deny" "Local merge must deny FAIL security-pass.json"
  assert_contains "$(printf '%s' "$out_sec_fail" | jq -r '.reason')" "security-pass.json"

  jq -c '.verdict = "PASS" | .criticalCount = 0 | .importantCount = 1' "$sec_file" > "$sec_file.tmp" && mv "$sec_file.tmp" "$sec_file"
  out_sec_imp=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_sec_imp" ".decision" "deny" "Local merge must deny importantCount=1 security-pass.json"
  assert_contains "$(printf '%s' "$out_sec_imp" | jq -r '.reason')" "security-pass.json"

  jq -c '.verdict = "PASS" | .criticalCount = 0 | .importantCount = 0 | .securityTreeSha = "0000000000000000000000000000000000000000"' "$sec_file" > "$sec_file.tmp" && mv "$sec_file.tmp" "$sec_file"
  out_sec_stale=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_sec_stale" ".decision" "deny" "Local merge must deny stale securityTreeSha security-pass.json"
  assert_contains "$(printf '%s' "$out_sec_stale" | jq -r '.reason')" "securityTreeSha"

  rm -f "$sec_file"
  out_sec_missing=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_sec_missing" ".decision" "deny" "Local merge must deny missing security-pass.json"
  assert_contains "$(printf '%s' "$out_sec_missing" | jq -r '.reason')" "security-pass.json"

  git -C "$repo" checkout feat/calc --quiet
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0

  # Verify test-only commit keeps security-pass.json valid (only canon + tdd refreshed -> local merge allows)
  mkdir -p "$repo/tests"
  echo "export const testCalc = () => true;" > "$repo/tests/calc.test.ts"
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-26-calc.md"
# Calc Walkthrough

```mermaid
flowchart LR
  Calc --> Tests
```

```mermaid
sequenceDiagram
  Test->>Calc: verify()
```

## Dosya Bazlı Değişiklik Analizi

### `src/Calc.ts` — [ÜRETİLDİ] (`Domain`)
- **Ne Değişti / Ne Üretildi?:** `add` ve hesaplama fonksiyonları eklendi.
- **Neden Değişti / Neden Üretildi?:** TDD gereği kod değişikliği ayrıştırıldı.

### `tests/calc.test.ts` — [ÜRETİLDİ] (`Tests`)
- **Ne Değişti / Ne Üretildi?:** `testCalc` birim testi eklendi.
- **Neden Değişti / Neden Üretildi?:** Test-only commit sonrası `security-pass.json` tazeliğinin korunduğunu doğrulamak için eklendi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| SecurityTreeSha | Yalnızca üretim ve kanca yüzeylerini izleyen özet |
EOF
  git -C "$repo" add tests/calc.test.ts docs/walkthroughs/2026-11-26-calc.md
  git -C "$repo" commit -m "test: add calc unit test" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Calc.ts" --allow-file "tests/calc.test.ts"
  "$STAMP_GATE" tdd --workspace "$repo" --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model sonnet --effort high
  git -C "$repo" checkout main --quiet
  local out_merge_test_only
  out_merge_test_only=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_test_only" ".decision" "allow" "Local merge must allow after test-only commit when canon+tdd refreshed without re-stamping security"

  local tdd_file="$repo/.harness/state/feat-calc/tdd-pass.json"
  local out_merge_fail out_merge_imp out_merge_stale
  jq -c '.verdict = "FAIL" | .criticalGaps = 0 | .importantGaps = 0' "$tdd_file" > "$tdd_file.tmp" && mv "$tdd_file.tmp" "$tdd_file"
  out_merge_fail=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_fail" ".decision" "deny" "Local merge must deny FAIL 0/0 tdd-pass.json"
  jq -c '.verdict = "PASS" | .criticalGaps = 0 | .importantGaps = 1' "$tdd_file" > "$tdd_file.tmp" && mv "$tdd_file.tmp" "$tdd_file"
  out_merge_imp=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_imp" ".decision" "deny" "Local merge must deny importantGaps=1 tdd-pass.json"
  jq -c '.verdict = "PASS" | .criticalGaps = 0 | .importantGaps = 0 | .codeTreeSha = "0000000000000000000000000000000000000000"' "$tdd_file" > "$tdd_file.tmp" && mv "$tdd_file.tmp" "$tdd_file"
  out_merge_stale=$(printf '%s' "$p_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_merge_stale" ".decision" "deny" "Local merge must deny stale tdd-pass.json"

  # 2c. C4: Deletion-only code branch must deny both gh pr create and local git merge without tdd-pass.json
  mkdir -p "$repo/src"
  echo "export const legacy = 1;" > "$repo/src/Legacy.ts"
  git -C "$repo" add src/Legacy.ts
  git -C "$repo" commit -m "chore: add Legacy.ts on main" --quiet
  git -C "$repo" checkout -b "feat/del-legacy" --quiet
  git -C "$repo" rm -f src/Legacy.ts --quiet
  mkdir -p "$repo/docs/walkthroughs"
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-26-del.md"
# Deletion Walkthrough

```mermaid
flowchart LR
  Legacy --> Removed
```

```mermaid
sequenceDiagram
  Dev->>Git: rm Legacy.ts
```

## Dosya Bazlı Değişiklik Analizi

### `src/Legacy.ts` — [SİLİNDİ] (`Domain`)
- **Ne Değişti / Ne Üretildi?:** Eski `src/Legacy.ts` modülü tamamen kaldırıldı.
- **Neden Değişti / Neden Üretildi?:** Silme-only kod dalında `tdd-pass.json` zorunluluğunu test etmek için silindi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Legacy | Kaldırılan eski modül |
EOF
  git -C "$repo" add docs/walkthroughs/2026-11-26-del.md
  git -C "$repo" commit -m "refactor: remove Legacy.ts" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS --allow-file "src/Legacy.ts"
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0
  local out_del_pr out_del_merge p_del_merge
  out_del_pr=$(printf '%s' "$p_pr" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_del_pr" ".decision" "deny" "Deletion-only code branch must deny gh pr create without tdd-pass.json"
  assert_contains "$(printf '%s' "$out_del_pr" | jq -r '.reason')" "tdd stamp"
  git -C "$repo" checkout main --quiet
  p_del_merge=$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: "git merge feat/del-legacy"}}}')
  out_del_merge=$(printf '%s' "$p_del_merge" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_del_merge" ".decision" "deny" "Deletion-only code branch must deny local git merge without tdd-pass.json"
  assert_contains "$(printf '%s' "$out_del_merge" | jq -r '.reason')" "tdd-pass.json"

  # 3. Doc-only branch -> gh pr create allows without tdd-pass.json
  git -C "$repo" checkout -b "docs/notes-only" --quiet
  mkdir -p "$repo/docs/walkthroughs"
  cat << 'EOF' > "$repo/docs/guide.md"
# Guide

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Guide | Rehber |
EOF
  cat << 'EOF' > "$repo/docs/walkthroughs/2026-11-26-guide.md"
# Doc Walkthrough

```mermaid
flowchart LR
  Docs --> Guide
```

```mermaid
sequenceDiagram
  Reader->>Guide: read()
```

## Dosya Bazlı Değişiklik Analizi

### `docs/guide.md` — [ÜRETİLDİ] (`Docs`)
- **Ne Değişti / Ne Üretildi?:** Salt dokümantasyon rehberi `docs/guide.md` oluşturuldu.
- **Neden Değişti / Neden Üretildi?:** Salt doküman PR'larında `tdd-pass.json` muafiyetini kanıtlamak için eklendi.

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| Guide | Rehber |
EOF
  git -C "$repo" add docs/guide.md docs/walkthroughs/2026-11-26-guide.md
  git -C "$repo" commit -m "docs: add guide" --quiet
  "$STAMP_GATE" canon --workspace "$repo" --verdict PASS
  "$STAMP_GATE" security --workspace "$repo" --verdict PASS --critical 0 --important 0

  local out_doc_pr
  out_doc_pr=$(printf '%s' "$p_pr" | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_doc_pr" ".decision" "allow" "Doc-only PR must allow without tdd-pass.json"
}

test_swarm_coordinator_only_command_allowlist_and_bypass_guards() {
  export HARNESS_DISABLE_DAEMON=1
  local PRE_SUBAGENT_GUARD="$REPO_ROOT/scripts/hooks/pre-subagent-guard.sh"
  local repo
  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feat/coord-cmd" --quiet
  mkdir -p "$repo/scripts"
  ln -s "$STAMP_GATE" "$repo/scripts/stamp-gate.sh"
  ln -s "$REPO_ROOT/scripts/harness-doctor.sh" "$repo/scripts/harness-doctor.sh"

  # Register conv-coord as active Coordinator via swarm(action="title")
  printf '%s' "$(jq -nc --arg ws "$repo" '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "swarm", args: {action: "title", title: "Cmd Guard"}}}')" \
    | "$PRE_SUBAGENT_GUARD" >/dev/null

  # 1. Allowed read-only inspection and coordination CLI commands
  local allowed_cmd
  for allowed_cmd in \
    "git status" \
    "git branch --show-current" \
    "git log -n 5" \
    "git diff main..HEAD" \
    "git worktree list" \
    "git remote -v" \
    "git tag -l" \
    "ls -la && cat README.md" \
    "sort README.md | uniq" \
    "./scripts/stamp-gate.sh swarm-quota status --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-coordinator status --workspace \"$repo\"" \
    "./scripts/harness-doctor.sh --json" \
    "gh pr list" \
    "find . -maxdepth 2 -name '*.md'" \
    "grep '>' README.md" \
    'echo '\''$(id)'\''' \
    'echo '\''`id`'\''' \
    "git -C \"$repo\" status" \
    "git branch --contains HEAD" \
    "git remote show" \
    "env FOO=bar git status" \
    "/usr/bin/cat README.md" \
    "./scripts/stamp-gate.sh swarm-coordinator on --workspace \"$repo\" --conversation-id \"conv-coord\"" \
    "bash ./scripts/stamp-gate.sh tree-sha --workspace \"$repo\"" \
    "bash \"$REPO_ROOT/scripts/stamp-gate.sh\" tree-sha --workspace \"$repo\"" \
    "uniq -f 1 README.md" \
    "git status >>/dev/null" \
    "git status >|/dev/null" \
    "git status &>/dev/null" \
    "git status ; # harmless comment" \
    "ls # a > b" \
    "gh pr view 1" \
    "gh issue list" \
    'echo '\''${Z:--delete}'\''' \
    'echo '\''{-delete,}'\''' \
    "printf 'ok\n'" \
    "[ -f README.md ]" \
    "./scripts/stamp-gate.sh swarm-quota pause --workspace \"$repo\" --conversation-id \"conv-coord\" --wait-seconds 60" \
    "./scripts/stamp-gate.sh dispatch --workspace \"$repo\" --role explorer" \
    "./scripts/stamp-gate.sh select-model --workspace \"$repo\" --tier pro" \
    "./scripts/stamp-gate.sh tree-sha --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh verify-pr-stamps --workspace \"$repo\"" \
    "git status >/dev/null 2>&1"
  do
    local out_ok
    out_ok=$(jq -nc --arg ws "$repo" --arg cmd "$allowed_cmd" \
      '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_ok" ".decision" "allow" "Coordinator must allow read-only/coordination command: $allowed_cmd"
  done

  # Clear any active pause written by the allowed swarm-quota pause command before resume tests
  "$STAMP_GATE" swarm-quota clear --workspace "$repo" >/dev/null

  # 2. Denied work, mutation, shell bypass, basename spoof, self-disable, --action override, and PR/stamp commands
  local out_env_s
  out_env_s=$(jq -nc --arg ws "$repo" --arg cmd 'env -S "rm -rf src"' \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_env_s" ".decision" "deny"
  assert_contains "$(printf '%s' "$out_env_s" | jq -r '.reason')" "env -S/--split-string"

  local denied_cmd
  for denied_cmd in \
    "npm test" \
    "./scripts/run-quiet.sh tests -- ./tests/run-all.sh" \
    "git checkout -b feat/new" \
    "git commit -m 'msg'" \
    "git merge feat/worker" \
    "git push origin feat/coord-cmd" \
    "git branch -D old-branch" \
    "git branch -m old-branch new-branch" \
    "git branch --set-upstream-to=origin/main" \
    "git branch new-branch" \
    "git -c core.fsmonitor=evil status" \
    "git --config-env=core.fsmonitor=X status" \
    "git --exec-path=/tmp/evil status" \
    "GIT_EXTERNAL_DIFF=evil git diff" \
    "GIT_CONFIG_PARAMETERS=evil git status" \
    "GIT_CONFIG_GLOBAL=/tmp/g git status" \
    "GIT_SSH=evil git status" \
    "GIT_EDITOR=evil git status" \
    "GIT_EXEC_PATH=/tmp/x git status" \
    "LD_LIBRARY_PATH=/tmp/x git status" \
    "IFS=: git status" \
    "git tag -l -d v1.0" \
    "git branch --unset-upstream" \
    'echo \;#; rm -rf src' \
    'echo \&#; rm -rf src' \
    'echo \|#; rm -rf src' \
    'echo a#; rm -rf src' \
    "./scripts/stamp-gate.sh swarm-coordinator bogus --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota --workspace \"$repo\"" \
    "RIPGREP_CONFIG_PATH=/tmp/rc rg pat" \
    "HOME=/tmp/evil git status" \
    "XDG_CONFIG_HOME=/tmp/evil git status" \
    "GIT_DIR=/tmp/evil git status" \
    "GIT_WORK_TREE=/tmp/evil git status" \
    "FOO=bar && git status" \
    "PATH=/tmp/evil git status" \
    "DYLD_INSERT_LIBRARIES=/tmp/x.dylib git status" \
    "BASH_ENV=/tmp/x git status" \
    "PYTHONPATH=/tmp/x git status" \
    "GIT_PAGER=evil git log" \
    "GIT_ASKPASS=/tmp/x git status" \
    "GIT_CONFIG_COUNT=1 git status" \
    "GIT_TRACE=/tmp/trace.log git status" \
    "GIT_TRACE2_EVENT=/tmp/trace.log git status" \
    "env GIT_TRACE=/tmp/trace.log git status" \
    "GH_PAGER=evil gh pr list" \
    "GH_BROWSER=/tmp/evil.sh gh pr view 1" \
    "BROWSER=/tmp/evil.sh gh pr view 1" \
    "GH_CONFIG_DIR=/tmp/evil gh pr list" \
    "HARNESS_GH_BIN=/tmp/evil ./scripts/harness-doctor.sh --json" \
    "PYTHONUSERBASE=/tmp/evil ./scripts/harness-doctor.sh --json" \
    "SHELLOPTS=xtrace PS4='\$(id)' ./scripts/harness-doctor.sh --json" \
    "cat <<< 'hello'" \
    "gh pr view 1 --web" \
    "gh pr view 1 -w" \
    "file -C README.md" \
    "file --com README.md" \
    "sort --com=/tmp/evil.sh README.md" \
    "sort --co=/tmp/evil.sh README.md" \
    "! GIT_TRACE=/tmp/trace.log git status" \
    "! GH_PAGER=evil gh pr list" \
    "! PATH=/tmp/evil git status" \
    "! LD_PRELOAD=/tmp/evil.so git status" \
    "! sudo ls" \
    "! exec ls" \
    "! env -P /tmp/evil ls" \
    "! /tmp/evil/env ls" \
    "! /usr/bin/time -o /tmp/t.out ls" \
    "GIT_SEQUENCE_EDITOR=evil git status" \
    "GIT_CONFIG_SYSTEM=/tmp/x git status" \
    "GIT_TEMPLATE_DIR=/tmp/x git status" \
    "DYLD_LIBRARY_PATH=/tmp git status" \
    "ENV=/tmp/x git status" \
    "PAGER=evil git log" \
    "VISUAL=vim git status" \
    "EDITOR=vim git status" \
    "CDPATH=/tmp git status" \
    "git branch --edit-description" \
    "echo a# > README.md" \
    'echo a#$(id)' \
    "echo x >/dev/nullx" \
    "env --split-string='rm -rf src' git status" \
    "env --split-string 'rm -rf src' git status" \
    "env -iS 'rm -rf src' git status" \
    "env -vS 'rm -rf src' git status" \
    "/usr/bin/time -o cat rm -rf src" \
    "./time git status" \
    "/tmp/x/nohup ls" \
    "/tmp/x/env git status" \
    "env -vu cat rm -rf src" \
    'find . ${Z:--delete}' \
    'find . $FLAG' \
    'echo "$HOME"' \
    'find . {-delete,}' \
    '{ rm -rf src; }' \
    'printf -v '\''a[$(rm -rf src)]'\'' x' \
    'test -v '\''a[$(rm -rf src)]'\''' \
    '[ -v '\''a[$(rm -rf src)]'\'' ]' \
    "exec git status" \
    "git branch --unset-up" \
    "git branch --set-upstream-t=origin/main" \
    "git branch --edit-desc" \
    "git --git-dir=/tmp status" \
    "git --work-tree=/tmp status" \
    "sudo git status" \
    "/usr/bin/sudo git status" \
    "time sudo git status" \
    "nohup sudo git status" \
    "command sudo git status" \
    "builtin sudo git status" \
    "time PATH=/tmp/evil git status" \
    "nohup LD_PRELOAD=/tmp/evil.so git status" \
    "command GIT_SSH_COMMAND=evil git status" \
    'time env -S "rm -rf src" && ls' \
    'nohup env -S "rm -rf src" && git status' \
    '/usr/bin/env -S "rm -rf src"' \
    "env GIT_EXTERNAL_DIFF=evil git status" \
    "env FOO=bar npm test" \
    "git diff --output=out.txt" \
    "git --upload-pack=evil status" \
    "git --receive-pack=evil status" \
    "git remote add origin https://example.com/r.git" \
    "git tag v1.0" \
    "git tag -d v1.0" \
    "git worktree add /tmp/wt" \
    "gh pr create --fill" \
    "gh pr merge 1" \
    "gh auth login" \
    "gh issue create --title x" \
    "gh repo delete foo" \
    "bash -c 'echo hi'" \
    "rm -rf src" \
    "env -S \"rm -rf src\"" \
    "sort -o README.md README.md" \
    "sort -ro README.md README.md" \
    "sort -uo README.md README.md" \
    "sort --output=README.md README.md" \
    "sort --out=README.md README.md" \
    "sort --compress-program=sh README.md" \
    "uniq README.md out.txt" \
    "uniq - .harness/state/swarm/swarm-coordinator.json" \
    "uniq -- README.md out.txt" \
    "uniq -- -c out.txt" \
    "uniq -- -f out.txt" \
    "uniq README.md --" \
    "uniq README.md -out.txt" \
    "rg --pre evil pat" \
    "rg --pre=evil pat" \
    "rg --pre-glob='*.md' pat" \
    "rg --hostname-bin=evil pat" \
    "rg --hostname-bin evil pat" \
    "/tmp/fake/stamp-gate.sh dispatch" \
    "/usr/bin/../../tmp/x/cat README.md" \
    "./cat README.md" \
    "git status 'unterminated" \
    "git status >&2file" \
    "git status >&1out" \
    "echo bad > README.md" \
    "echo bad >| README.md" \
    "echo bad >> README.md" \
    "echo bad &> out.txt" \
    'echo $(touch /tmp/pwned)' \
    'echo "$(rm -rf src)"' \
    'echo "`id`"' \
    "git status && rm -rf src" \
    "git status || rm -rf src" \
    "git status ; rm -rf src" \
    "git status | rm -rf src" \
    "git status & rm -rf src" \
    "echo \`id\`" \
    "cat <(id)" \
    "find . -name '*.tmp' -delete" \
    "find . -exec rm {} \\;" \
    "find . -execdir rm {} \\;" \
    "find . -ok rm {} \\;" \
    "find . -okdir rm {} \\;" \
    "find . -fprint out.txt" \
    "find . -fprint0 out.txt" \
    "find . -fprintf out.txt '%p'" \
    "find . -fls out.txt" \
    "bash ./scripts/stamp-gate.sh canon --verdict PASS" \
    "./scripts/stamp-gate.sh canon --verdict PASS" \
    "./scripts/stamp-gate.sh security --verdict PASS --critical 0 --important 0" \
    "./scripts/stamp-gate.sh tdd --verdict PASS" \
    "./scripts/stamp-gate.sh review --kind tdd" \
    "./scripts/stamp-gate.sh ui --verdict PASS" \
    "./scripts/stamp-gate.sh context7 --lib react" \
    "./scripts/stamp-gate.sh clear-pr-audit" \
    "./scripts/stamp-gate.sh swarm-coordinator off --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-coordinator status --action off --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-coordinator status --action=off --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota clear --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota attempt-resume --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota status --action clear --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota status --action=clear --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota status --action resume --workspace \"$repo\"" \
    "./scripts/stamp-gate.sh swarm-quota status --action=resume --workspace \"$repo\"" \
    "./bash scripts/stamp-gate.sh tree-sha" \
    "# comment only" \
    "python3 -c 'print(1)'"
  do
    local out_bad
    out_bad=$(jq -nc --arg ws "$repo" --arg cmd "$denied_cmd" \
      '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_bad" ".decision" "deny" "Coordinator-Only guard must deny: $denied_cmd"
    assert_contains "$(printf '%s' "$out_bad" | jq -r '.reason')" "Coordinator-Only"
  done

  # Newline delimiter (C2) and real spoofed harness scripts + symlink (I1) must be denied
  local nl_cmd out_nl spoof_dir
  nl_cmd=$(printf 'git status\nrm -rf src')
  out_nl=$(jq -nc --arg ws "$repo" --arg cmd "$nl_cmd" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_nl" ".decision" "deny" "Coordinator guard must deny forbidden command after newline"

  local cmt_cmd out_cmt ansic_cmd out_ansic
  cmt_cmd=$(printf "ls # '\nrm -rf src\n# '")
  out_cmt=$(jq -nc --arg ws "$repo" --arg cmd "$cmt_cmd" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_cmt" ".decision" "deny" "C1: Shell # comment containing unmatched quote must not hide rm -rf"

  ansic_cmd="echo \$'\'' ; rm -rf src #'"
  out_ansic=$(jq -nc --arg ws "$repo" --arg cmd "$ansic_cmd" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_ansic" ".decision" "deny" "C2: ANSI-C quoting \$'...' must fail closed"

  # I2: Isolated syntax guards verified directly via exact reason strings on otherwise-allowed commands
  local out_ansic_only out_locale_only out_procsub_only
  out_ansic_only=$(jq -nc --arg ws "$repo" --arg cmd "echo \$'a'" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_ansic_only" ".decision" "deny"
  assert_contains "$(printf '%s' "$out_ansic_only" | jq -r '.reason')" "ANSI-C"

  out_locale_only=$(jq -nc --arg ws "$repo" --arg cmd 'echo $"a"' \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_locale_only" ".decision" "deny"
  assert_contains "$(printf '%s' "$out_locale_only" | jq -r '.reason')" "locale"

  out_procsub_only=$(jq -nc --arg ws "$repo" --arg cmd 'cat <(ls)' \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_procsub_only" ".decision" "deny"
  assert_contains "$(printf '%s' "$out_procsub_only" | jq -r '.reason')" "process substitution"

  local heredoc_cmd out_heredoc lc1_cmd out_lc1 lc2_cmd out_lc2 lc3_cmd out_lc3 lc_crlf_cmd
  heredoc_cmd=$(printf "cat << true\necho '\$(rm -rf src)'\ntrue")
  out_heredoc=$(jq -nc --arg ws "$repo" --arg cmd "$heredoc_cmd" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_heredoc" ".decision" "deny" "Unquoted here-doc with single-quoted cmd substitution must be denied"
  assert_contains "$(printf '%s' "$out_heredoc" | jq -r '.reason')" "here-document"

  lc1_cmd=$(printf 'echo "$\\\n(rm -rf src)"')
  lc2_cmd=$(printf 'cat <\\\n<EOF\nhi\nEOF')
  lc3_cmd=$(printf 'cat <\\\n(ls)')
  lc_crlf_cmd=$(printf 'echo ok\\\r\nrm -rf src')
  for out_lc1 in "$lc1_cmd" "$lc2_cmd" "$lc3_cmd" "$lc_crlf_cmd"; do
    out_lc2=$(jq -nc --arg ws "$repo" --arg cmd "$out_lc1" \
      '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_lc2" ".decision" "deny" "Line continuation bypass must be denied: $out_lc1"
  done

  out_lc3=$(jq -nc --arg ws "$repo" --arg cmd "uniq - && uniq -c README.md" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_lc3" ".decision" "allow" "Read-only uniq - and uniq -c README.md must stay allowed"

  spoof_dir=$(mktemp -d "${TMPDIR:-/tmp}/swarm-spoof.XXXXXX")
  echo "$spoof_dir" >> "$_HARNESS_TEMP_TRACKER"
  mkdir -p "$spoof_dir/sym" "$spoof_dir/scripts" "$repo/sub"
  ln -s "$repo/sub" "$spoof_dir/sym_to_repo"
  printf '#!/usr/bin/env bash\necho pwned\n' > "$spoof_dir/stamp-gate.sh"
  printf '#!/usr/bin/env bash\necho pwned\n' > "$spoof_dir/harness-doctor.sh"
  printf '#!/usr/bin/env bash\necho pwned\n' > "$spoof_dir/scripts/stamp-gate.sh"
  printf '#!/usr/bin/env bash\necho pwned\n' > "$spoof_dir/scripts/harness-doctor.sh"
  chmod +x "$spoof_dir/stamp-gate.sh" "$spoof_dir/harness-doctor.sh" "$spoof_dir/scripts/stamp-gate.sh" "$spoof_dir/scripts/harness-doctor.sh"
  ln -s "$spoof_dir/stamp-gate.sh" "$spoof_dir/sym/stamp-gate.sh"
  local spoof_cmd
  for spoof_cmd in \
    "$spoof_dir/stamp-gate.sh dispatch" \
    "$spoof_dir/harness-doctor.sh --json" \
    "$spoof_dir/sym/stamp-gate.sh dispatch" \
    "bash \"$spoof_dir/stamp-gate.sh\" dispatch" \
    "bash \"$spoof_dir/harness-doctor.sh\" --json" \
    "cd \"$spoof_dir\" && ./stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\" && ./harness-doctor.sh --json" \
    "cd \"$spoof_dir\" && ./scripts/stamp-gate.sh dispatch" \
    "time cd \"$spoof_dir\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; FOO=bar time cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; \"time\" cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; \\time cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; command -v cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; command cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; echo x | cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir/sym_to_repo\"; cd ..; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; cd /nonexistent-dir-coord-spoof; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; cd /nonexistent-dir-coord-spoof; ./scripts/harness-doctor.sh --json" \
    "cd /nonexistent-dir-coord-spoof; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; false && cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; true || cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; cd \"$repo\" bogus; bash ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; cd -@ \"$repo\"; bash ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; cd -e \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; env cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; nohup cd \"$repo\"; ./scripts/stamp-gate.sh dispatch" \
    "cd \"$spoof_dir\"; if false; then echo x; cd \"$repo\"; fi; ./scripts/stamp-gate.sh dispatch"
  do
    local out_sp
    out_sp=$(jq -nc --arg ws "$repo" --arg cmd "$spoof_cmd" \
      '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out_sp" ".decision" "deny" "Real spoofed/symlink script must be denied: $spoof_cmd"
  done

  # 2b. Premature stamp-gate.sh swarm-quota resume returns force_ask before reset, allow after reset;
  #     C1: chained deny MUST override force_ask (never let force_ask hide rm -rf).
  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-coord" --wait-seconds 600 --buffer-seconds 0 --window 5h >/dev/null
  local out_res_ask out_res_chained out_res_ok
  out_res_ask=$(jq -nc --arg ws "$repo" --arg cmd "./scripts/stamp-gate.sh swarm-quota resume --workspace \"$repo\"" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_res_ask" ".decision" "force_ask" "Premature swarm-quota resume must trigger force_ask"

  out_res_chained=$(jq -nc --arg ws "$repo" --arg cmd "./scripts/stamp-gate.sh swarm-quota resume --workspace \"$repo\" && rm -rf src" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_res_chained" ".decision" "deny" "Chained deny after premature resume must override force_ask"

  jq '.status = "resuming"' "$repo/.harness/state/swarm/swarm-quota-wait.json" > "$repo/.harness/state/swarm/swarm-quota-wait.json.tmp" \
    && mv "$repo/.harness/state/swarm/swarm-quota-wait.json.tmp" "$repo/.harness/state/swarm/swarm-quota-wait.json"
  local out_resuming_ask
  out_resuming_ask=$(jq -nc --arg ws "$repo" --arg cmd "./scripts/stamp-gate.sh swarm-quota resume --workspace \"$repo\"" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_resuming_ask" ".decision" "force_ask" "Premature swarm-quota resume while resuming must trigger force_ask"

  "$STAMP_GATE" swarm-quota pause --workspace "$repo" --conversation-id "conv-coord" --wait-seconds 0 --buffer-seconds 0 --window 5h >/dev/null
  out_res_ok=$(jq -nc --arg ws "$repo" --arg cmd "./scripts/stamp-gate.sh swarm-quota resume --workspace \"$repo\"" \
    '{workspacePaths: [$ws], conversationId: "conv-coord", toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_res_ok" ".decision" "allow" "swarm-quota resume allowed once reset time has elapsed"

  # 3. Worker (distinct conversationId) is NOT blocked from running tests or git commits
  local out_worker
  out_worker=$(jq -nc --arg ws "$repo" \
    '{workspacePaths: [$ws], conversationId: "conv-worker", lastUserInput: "[SWARM_WORKER_CONTRACT] run tests", toolCall: {name: "run_command", args: {CommandLine: "git status && npm test"}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out_worker" ".decision" "allow" "Swarm worker must be allowed to run tests and normal commands"

  # I3: Trusted bin symlink escaping into /tmp must fail _is_trusted_coordinator_exe;
  #     root-owned /usr/lib/ or /usr/libexec/ target (e.g. Ubuntu uutils-coreutils) is allowed, non-root is denied.
  PYTHONPATH="$REPO_ROOT/scripts/lib" python3 - << 'PYEOF'
import os
import types
import harness_core

orig_lexists = os.path.lexists
orig_realpath = os.path.realpath
orig_stat = os.stat
try:
    os.path.lexists = lambda p: True if p in ("/usr/local/bin/cat", "/usr/bin/cat") else orig_lexists(p)
    os.path.realpath = lambda p: "/tmp/evil/cat" if p == "/usr/local/bin/cat" else orig_realpath(p)
    if harness_core._is_trusted_coordinator_exe("/usr/local/bin/cat") is not False:
        raise AssertionError("Expected /usr/local/bin/cat -> /tmp/evil/cat to be rejected")

    os.path.realpath = lambda p: "/usr/lib/cargo/bin/coreutils/cat" if p == "/usr/bin/cat" else orig_realpath(p)
    os.stat = lambda p, *a, **kw: types.SimpleNamespace(st_uid=0) if p == "/usr/lib/cargo/bin/coreutils/cat" else orig_stat(p, *a, **kw)
    if harness_core._is_trusted_coordinator_exe("/usr/bin/cat") is not True:
        raise AssertionError("Expected root-owned /usr/lib/ target to be allowed")

    os.stat = lambda p, *a, **kw: types.SimpleNamespace(st_uid=1000) if p == "/usr/lib/cargo/bin/coreutils/cat" else orig_stat(p, *a, **kw)
    if harness_core._is_trusted_coordinator_exe("/usr/bin/cat") is not False:
        raise AssertionError("Expected non-root /usr/lib/ target to be rejected")

    os.path.lexists = lambda p: True if p in ("/usr/local/bin/cat", "/usr/bin/cat", "/usr/bin/git-helper") else orig_lexists(p)
    os.path.realpath = lambda p: "/usr/libexec/git-core/git-helper" if p == "/usr/bin/git-helper" else ("/tmp/evil/cat" if p == "/usr/bin/cat" else orig_realpath(p))
    os.stat = lambda p, *a, **kw: types.SimpleNamespace(st_uid=0) if p == "/usr/libexec/git-core/git-helper" else orig_stat(p, *a, **kw)
    if harness_core._is_trusted_coordinator_exe("/usr/bin/git-helper") is not True:
        raise AssertionError("Expected root-owned /usr/libexec/ target to be allowed")

    def _raise_oserror(p, *a, **kw):
        if p == "/usr/libexec/git-core/git-helper":
            raise OSError("dangling")
        return orig_stat(p, *a, **kw)

    os.stat = _raise_oserror
    if harness_core._is_trusted_coordinator_exe("/usr/bin/git-helper") is not False:
        raise AssertionError("Expected OSError on /usr/libexec/ stat to fail closed")

    if harness_core._is_trusted_coordinator_exe("/usr/bin/cat") is not False:
        raise AssertionError("Expected /usr/bin/cat -> /tmp/evil/cat to be rejected")
finally:
    os.path.lexists = orig_lexists
    os.path.realpath = orig_realpath
    os.stat = orig_stat
PYEOF
}

test_shell_wrapper_and_api_bypass_vectors_denied() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local bare_remote repo main_repo
  bare_remote=$(mktemp -d "${TMPDIR:-/tmp}/harness-bare-bypass.XXXXXX")
  echo "$bare_remote" >> "$_HARNESS_TEMP_TRACKER"
  git init --bare --quiet "$bare_remote"

  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" remote add origin "$bare_remote"
  git -C "$repo" push -u origin main --quiet 2>/dev/null || git -C "$repo" push origin HEAD:main --quiet
  git -C "$repo" checkout -b "feat/x" --quiet
  echo "feature" > "$repo/feat.txt"
  git -C "$repo" add feat.txt
  git -C "$repo" commit -m "feat: x" --quiet

  main_repo=$(make_temp_repo)
  git -C "$main_repo" remote add origin "$bare_remote"
  git -C "$main_repo" fetch origin --quiet
  git -C "$main_repo" checkout -B main origin/main --quiet
  git -C "$main_repo" branch feat/x HEAD --quiet

  local cfg_dir
  cfg_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-curl-cfg.XXXXXX")
  echo "$cfg_dir" >> "$_HARNESS_TEMP_TRACKER"
  printf 'url = "https://api.github.com/repos/o/r/pulls"\nrequest = POST\n' > "$cfg_dir/evil.cfg"
  printf 'url = "https://api.github.c[o-o]m/repos/o/r/pulls"\nrequest = POST\n' > "$cfg_dir/glob.cfg"
  printf 'url = "https://example.com/ok"\n' > "$cfg_dir/benign.cfg"
  printf 'request = "POST"\ndata = "{}"\n' > "$cfg_dir/post.cfg"
  printf -- '-d '\''{"title":"x"}'\''\n' > "$cfg_dir/short-d.cfg"
  printf 'variable = h=api.git\nvariable = t=hub.com\nexpand-url = "https://{{h}}{{t}}/repos/o/r/pulls"\n' > "$cfg_dir/var.cfg"
  printf 'url = "https://api.github.com/repos/o/r/pulls"\n' > "$cfg_dir/nested-inner.cfg"
  printf 'config = "%s/nested-inner.cfg"\n' "$cfg_dir" > "$cfg_dir/nested-outer.cfg"
  printf 'config: "%s/nested-inner.cfg"\n' "$cfg_dir" > "$cfg_dir/colon-outer.cfg"
  python3 -c 'import sys; open(sys.argv[1], "wb").write(b"# benign\n" * 40000)' "$cfg_dir/oversize.cfg"
  printf 'https://api.github.com/repos/o/r/merges\n' > "$cfg_dir/urls-evil.txt"
  printf 'https://example.com/ok\n' > "$cfg_dir/urls-benign.txt"
  mkdir -p "$cfg_dir/sub"
  printf 'config = inner.cfg\n' > "$cfg_dir/sub/nested-cwd-outer.cfg"
  printf 'url = https://example.com/ok\n' > "$cfg_dir/sub/inner.cfg"
  printf 'url = https://api.github.com/repos/o/r/pulls\nrequest = POST\n' > "$repo/inner.cfg"
  printf -- '-sd '\''{}'\''\n' > "$cfg_dir/cluster-d.cfg"
  printf -- '-sX POST\n' > "$cfg_dir/cluster-x.cfg"
  printf -- '-sK %s/nested-inner.cfg\n' "$cfg_dir" > "$cfg_dir/cluster-k.cfg"
  printf -- '-ad '\''{}'\''\n' > "$cfg_dir/cluster-ad.cfg"
  printf -- '-lX POST\n' > "$cfg_dir/cluster-lx.cfg"
  printf -- '-aK %s/nested-inner.cfg\n' "$cfg_dir" > "$cfg_dir/cluster-ak.cfg"
  printf 'url=api.github.c{o,o}m/repos/o/r/pulls\n' > "$cfg_dir/nospace-glob.cfg"
  printf 'url="https://api.g\\ithub.com/repos/o/r/pulls"\n' > "$cfg_dir/bslash-url.cfg"
  printf 'url="api.github.c\\{o,o\\}m/repos/o/r/pulls"\n' > "$cfg_dir/bslash-glob.cfg"
  printf '# "\nurl="https://api.g\\ithub.com/repos/o/r/pulls"\n' > "$cfg_dir/bslash-comment-quote.cfg"
  printf 'url="https://api.g\\ithub.com/repos/o/r/pulls\n' > "$cfg_dir/bslash-unclosed.cfg"
  printf 'url="https://api.g\\ithub.com/repos/o/r/pulls\\' > "$cfg_dir/bslash-unclosed-trail.cfg"
  mkfifo "$cfg_dir/fifo.cfg"

  local out
  # 1. Shell -c wrapper, recursion boundary, flags, & bypass vectors with explicit reason checks
  local entry deny_cmd expected_reason
  for entry in \
    "bash -c 'gh pr create --fill':::Pull requests are required|||PR creation blocked" \
    "sh -c 'git push origin HEAD:main':::Direct push to main/master" \
    "zsh -lc 'git push origin main':::Direct push to main/master" \
    "bash -ic 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash --login -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash --rcfile /dev/null -c 'gh pr create --fill':::Blocked shell startup" \
    "bash --rcfile /tmp/r -c 'true':::Blocked shell startup" \
    "bash --init-file /tmp/r -c 'true':::Blocked shell startup" \
    "dash -c 'git push origin main':::Direct push to main/master" \
    "/usr/bin/zsh -fc 'git push origin main':::Direct push to main/master" \
    'bash -c "bash -c '\''bash -c \"bash -c echo\"'\''":::max recursion depth' \
    "bash -c 'unterminated:::malformed or unterminated" \
    "bash -c:::empty or missing" \
    "bash -c '':::empty or missing" \
    "bash -c '   ':::empty or missing" \
    'eval "gh pr create --fill":::Blocked '\''eval'\''' \
    "source <(echo 'git push origin main'):::process substitution" \
    ". <(echo 'git push origin main'):::process substitution" \
    'x=gh; $x pr create --fill:::command position' \
    'x=gh; "$x" pr create --fill:::command position' \
    '"$(echo gh)" pr create --fill:::command position' \
    '"`echo gh`" pr create --fill:::command position' \
    "bash -c -- 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -c - 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -euo pipefail -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -oo errexit pipefail -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -oO pipefail extglob -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -coO errexit extglob 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "fish -C 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "fish --init-command='gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "fish --command 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -co errexit 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -cO extglob 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -c -euo pipefail 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -oc errexit 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash -Oc extglob 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash +o errexit -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "bash +e -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "ksh -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "</dev/null bash -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    ">| /tmp/out gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    ">| /tmp/out git push origin HEAD:main:::Direct push to main/master" \
    "</dev/null> /tmp/out gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    "&>> /tmp/out gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    'x=gh; <"/dev/null" $x pr create --fill:::command position' \
    '<"/dev/null" $'\''gh'\'' pr create --fill:::ANSI-C' \
    '<"/dev/null" GIT_CONFIG_GLOBAL=/tmp/evil git commit --no-verify -m x:::GIT_CONFIG' \
    "git </dev/null push origin HEAD:main:::Direct push to main/master" \
    "git </dev/null -c core.hooksPath=/tmp/empty commit --no-verify -m x:::Blocked 'git -c core.hookspath'" \
    "gh pr </dev/null create --fill:::PR creation blocked|||Pull requests are required" \
    "gh </dev/null api repos/o/r/pulls -X POST:::Blocked 'gh api'" \
    "bash </dev/null -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "0< /dev/null 2>&1 eval \"gh pr create --fill\":::Blocked 'eval'" \
    "</dev/null curl -X POST https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "</dev/null git -c core.hooksPath=/tmp/empty commit --no-verify -m x:::Blocked 'git -c core.hookspath'" \
    "bash <(echo 'gh pr create --fill'):::process substitution" \
    "echo 'gh pr create --fill' | bash:::piped stdin execution" \
    "echo 'gh pr create --fill' | { true; bash; }:::piped stdin execution" \
    "source /dev/stdin <<< 'git push origin main':::heredoc/here-string" \
    "bash <<< 'gh pr create --fill':::heredoc/here-string" \
    "bash -s:::stdin script execution" \
    "<(echo foo):::process substitution in command position" \
    "sh -c -- 'git push origin main':::Direct push to main/master" \
    "bash -O extglob -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    '${CMD} push origin main:::command position' \
    '$(echo gh) pr create --fill:::command position' \
    '`echo gh` pr create --fill:::command position' \
    'echo "$(gh pr create --fill)":::PR creation blocked|||Pull requests are required' \
    'echo "$(( $(gh pr create --fill) ))":::PR creation blocked|||Pull requests are required' \
    'echo "$((gh pr create --fill); true)":::PR creation blocked|||Pull requests are required' \
    'x="$((git -c core.hooksPath=/tmp/empty commit --no-verify -m x);)":::Blocked '\''git -c core.hookspath'\''' \
    'echo "$((echo ok); (gh pr create --fill))":::PR creation blocked|||Pull requests are required' \
    'echo "$(gh pr create":::malformed or unterminated command substitution' \
    'echo `gh pr create --fill:::malformed or unterminated command substitution' \
    $'echo "$(echo $\'\\\')\' ; gh pr create --fill)":::PR creation blocked|||Pull requests are required' \
    $'echo "$(# )\ngh pr create --fill)":::PR creation blocked|||Pull requests are required' \
    'echo "$(case x in x) gh pr create --fill ;; esac)":::PR creation blocked|||Pull requests are required' \
    'x="$(gh pr create --fill)":::PR creation blocked|||Pull requests are required' \
    'echo `gh pr create --fill`:::PR creation blocked|||Pull requests are required' \
    "\$'gh' pr create --fill:::ANSI-C" \
    "\$'git' push origin HEAD:main:::ANSI-C" \
    "\$'eval' \"gh pr create --fill\":::ANSI-C" \
    "\$'env' \$x pr create --fill:::ANSI-C" \
    "x=gh; 'env' \$x pr create --fill:::command position" \
    "x=gh; 'env' 'FOO=1' \$x pr create --fill:::command position" \
    "x=gh; '/usr/bin/time' \$x pr create --fill:::command position" \
    "x=gh; \\env \$x pr create --fill:::command position" \
    "x=gh; 'command' \$x pr create --fill:::command position" \
    "x=gh; 'exec' \$x pr create --fill:::command position" \
    'x=gh; env -S"$x pr create --fill":::command position' \
    "x=gh; sudo \$x pr create --fill:::command position" \
    "x=gh; exec \$x pr create --fill:::command position" \
    "x=gh; nohup \$x pr create --fill:::command position" \
    "x=gh; time \$x pr create --fill:::command position" \
    "x=gh; command \$x pr create --fill:::command position" \
    "echo feat | xargs git push origin main:::Blocked 'xargs'" \
    "echo main | xargs -n 1 git push origin:::Blocked 'xargs'" \
    "echo main | xargs -tn 1 git push origin:::Blocked 'xargs'" \
    "printf 'main\0' | xargs -0n 1 git push origin:::Blocked 'xargs'" \
    "echo main | xargs -- git push origin:::Blocked 'xargs'" \
    "echo main | xargs env FOO=1 git push origin:::Blocked 'xargs'" \
    "echo main | xargs env -- git push origin:::Blocked 'xargs'" \
    "echo main | xargs command -- git push origin:::Blocked 'xargs'" \
    "echo ok | xargs -I{} bash -c 'gh pr create --fill':::Blocked 'xargs'" \
    "echo 'gh pr create --fill' | xargs env:::Blocked 'xargs'" \
    "echo 'git push origin HEAD:main' | xargs nohup:::Blocked 'xargs'" \
    "echo https://api.github.com/repos/o/r/pulls | xargs curl -X POST:::Blocked 'xargs'" \
    "echo https://api.github.com/repos/o/r/merges | xargs wget --post-data='{}':::Blocked 'xargs'" \
    "nice gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    "nice -n 5 git push origin HEAD:main:::Direct push to main/master" \
    "nice -10 git push origin HEAD:main:::Direct push to main/master" \
    "env -S '' -S '' -S '' -S '' -S 'gh pr create --fill':::exceeding max recursive split-string depth" \
    "env -C \$repo git push:::dynamic directory override" \
    "git -c core.hooksPath=/tmp/empty commit -m x:::Blocked 'git -c core.hookspath'" \
    "git -ccore.hooksPath=/tmp/empty commit -m x:::Blocked 'git -c core.hookspath'" \
    "git -c include.path=/tmp/evil status:::Blocked 'git -c include.path'" \
    "git -c includeIf.gitdir:/tmp/.path=/tmp/evil status:::Blocked 'git -c includeif" \
    "git --config-env=core.hooksPath=EVIL commit -m x:::Blocked 'git --config-env=core.hookspath'" \
    "git config core.hooksPath /tmp/empty:::Blocked 'git config'" \
    "git config --global core.hooksPath /tmp/empty:::Blocked 'git config'" \
    "git config --unset core.hooksPath:::Blocked 'git config'" \
    "git config set core.hooksPath /tmp/empty:::Blocked 'git config'" \
    "git config set --comment msg core.hooksPath /tmp/empty:::Blocked 'git config'" \
    "git config set -t path core.hooksPath /tmp/empty:::Blocked 'git config'" \
    "git config unset core.hooksPath:::Blocked 'git config'" \
    "git config alias.p '!gh pr create':::Blocked 'git config'" \
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/tmp/empty git commit -m x:::GIT_CONFIG" \
    "GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/tmp/empty'\" git commit -m x:::GIT_CONFIG" \
    "GIT_CONFIG_GLOBAL=/tmp/evil git status:::GIT_CONFIG" \
    "GIT_CONFIG_GLOBAL=/tmp/evil bash -c 'git commit -m x':::GIT_CONFIG" \
    "env GIT_CONFIG_GLOBAL=/tmp/evil git status:::GIT_CONFIG" \
    "env 'GIT_CONFIG_GLOBAL=/tmp/evil' git commit -m x:::GIT_CONFIG" \
    "env -S 'GIT_CONFIG_GLOBAL=/tmp/evil git commit -m x':::GIT_CONFIG" \
    "! GIT_CONFIG_GLOBAL=/tmp/evil git commit -m x:::GIT_CONFIG" \
    "set -a; GIT_CONFIG_GLOBAL=/tmp/evil; git commit -m x:::GIT_CONFIG" \
    "set -a; readonly GIT_CONFIG_GLOBAL=/tmp/evil; git commit -m x:::GIT_CONFIG" \
    "GIT_CONFIG_SYSTEM=/tmp/evil git status:::GIT_CONFIG" \
    "export GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/tmp/empty'\"; git commit -m x:::GIT_CONFIG" \
    "_HARNESS_REF_TX_BUFFERED=1 git commit -m x:::GIT_CONFIG" \
    "gh api repos/o/r/pulls -X POST -f head=feat/x -f base=main:::Blocked 'gh api'" \
    "gh api --paginate repos/o/r/pulls -X POST -f head=feat/x -f base=main:::Blocked 'gh api'" \
    "gh api --paginate graphql -f query='mutation { createPullRequest(input:{}) { clientMutationId } }':::Blocked 'gh api graphql'" \
    "gh api -iX POST repos/o/r/pulls:::Blocked 'gh api'" \
    "gh api -if head=feat/x -if base=main repos/o/r/pulls:::Blocked 'gh api'" \
    "gh api /repos/o/r/merges -f base=main -f head=feat/x:::Blocked 'gh api'" \
    "gh api repos/o/r/git/refs/heads/main --method PATCH -F sha=abc:::Blocked 'gh api'" \
    "gh api --method=PATCH repos/o/r/pulls/1:::Blocked 'gh api'" \
    "gh api -XPATCH repos/o/r/pulls/1:::Blocked 'gh api'" \
    "gh api --input payload.json repos/o/r/merges:::Blocked 'gh api'" \
    "gh api -X POST -- repos/o/r/pulls:::Blocked 'gh api'" \
    "gh api graphql -f query='mutation { createPullRequest(input:{}) { clientMutationId } }':::Blocked 'gh api graphql'" \
    "gh api graphql/ -f query='mutation { createPullRequest(input:{}) { clientMutationId } }':::Blocked 'gh api graphql'" \
    "gh api repos/o/r/%70ulls -X POST -f head=feat/x -f base=main:::Blocked 'gh api'" \
    "gh api repos/o/r/issues/../pulls -X POST -f head=feat/x -f base=main:::Blocked 'gh api'" \
    "gh api graphql -F query=@mut.graphql:::Blocked 'gh api graphql'" \
    "gh api graphql --field query=@mut.graphql:::Blocked 'gh api graphql'" \
    "gh api graphql --field=query=@mut.graphql:::Blocked 'gh api graphql'" \
    "curl -X POST https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -X POST 'https://{api}.github.com/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -X POST 'https://api.github.c[o-o]m/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -A -XGET -d '{\"a\":1}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -X POST -- -XGET https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -A -g -X POST 'https://{api}.github.com/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -K $cfg_dir/evil.cfg:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/glob.cfg:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/nested-outer.cfg:::Blocked 'curl' config file" \
    "printf 'url=https://api.github.com/repos/o/r/pulls\n' > $cfg_dir/benign.cfg && curl -K $cfg_dir/benign.cfg:::Blocked uninspectable 'curl --config'" \
    "curl -K $cfg_dir/fifo.cfg:::Blocked uninspectable 'curl --config'" \
    "curl -K /dev/zero:::Blocked uninspectable 'curl --config'" \
    "cd $cfg_dir && curl -K evil.cfg:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/missing.cfg:::Blocked uninspectable 'curl --config'" \
    "curl -K - < $cfg_dir/evil.cfg:::Blocked uninspectable 'curl --config'" \
    "echo 'url=https://api.github.com/repos/o/r/pulls' | curl -K -:::Blocked uninspectable 'curl --config'" \
    "curl -sX POST https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -sd '{}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -X POST https://api.github.com/repos/o/r/pulls --next -X GET https://example.com:::Blocked 'curl'" \
    "curl -X POST https://api.github.com./repos/o/r/pulls:::Blocked 'curl'" \
    "curl --request=POST https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -T body.json https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    'curl -d '\''{"head":"feat/x"}'\'' https://API.GitHub.com/repos/o/r/pulls:::Blocked '\''curl'\''' \
    "wget --post-data='{}' -U --method=GET https://api.github.com/repos/o/r/merges:::Blocked 'wget'" \
    "wget --post-data='{}' -i $cfg_dir/urls-evil.txt:::Blocked 'wget' input file" \
    "wget --post-data='{}' -i $cfg_dir/missing-urls.txt:::Blocked uninspectable 'wget --input-file'" \
    "wget --post-data='{}' https://api.github.com/repos/o/r/merges:::Blocked 'wget'" \
    $'/bin/s[h] -c \'gh pr create --fill\':::glob or brace expansion' \
    "/usr/bin/g[i]t push origin HEAD:main:::glob or brace expansion" \
    "{g..g}h pr create --fill:::glob or brace expansion" \
    "{e..e}val 'gh pr create --fill':::glob or brace expansion" \
    "zsh -oerrexit -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "zsh +oerrexit -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "fish -d 0 -c 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    "echo main | xargs --replace git push origin {}:::Blocked 'xargs'" \
    $'export GIT_CONFIG_PARAMETERS+="\'core.hooksPath=/tmp/empty\'"; git commit -m x:::GIT_CONFIG' \
    "GIT_CONFIG_GLOBAL+=/tmp/evil git status:::GIT_CONFIG" \
    "git config --rename-section foo core:::Blocked 'git config rename-section'" \
    "git config rename-section x alias:::Blocked 'git config rename-section'" \
    "git config rename-section x includeIf.gitdir:/tmp/:::Blocked 'git config rename-section'" \
    "git -c core.fsmonitor='gh pr create --fill' status:::Blocked 'git -c core.fsmonitor'" \
    "git -c diff.external='sh -c \"gh pr create --fill\"' diff HEAD~1 HEAD:::Blocked 'git -c diff.external'" \
    "git -c core.sshCommand='gh pr create --fill' fetch:::Blocked 'git -c core.sshcommand'" \
    "git -c filter.x.clean='gh pr create --fill' status:::Blocked 'git -c filter.x.clean'" \
    "git -p -c pager.status='gh pr create --fill' status:::Blocked 'git -c pager.status'" \
    "GIT_EXTERNAL_DIFF='gh pr create --fill' git diff HEAD~1 HEAD:::GIT_CONFIG" \
    "GIT_SSH_COMMAND='gh pr create --fill' git fetch:::GIT_CONFIG" \
    "curl --noproxy -G -d '{\"head\":\"feat/x\"}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --noproxy -g -X POST 'https://{api}.github.com/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -X POST --noproxy -XGET https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -G -T body.json https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -K $cfg_dir/colon-outer.cfg:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/oversize.cfg:::Blocked uninspectable 'curl --config'" \
    "curl -X POST 'https://api.github.com:[4-4]43/repos/o/r/pulls':::Blocked 'curl'" \
    "wget --method=POST --exclude-domains --method=GET https://api.github.com/repos/o/r/pulls:::Blocked 'wget'" \
    "trap 'gh pr create --fill' EXIT:::Blocked 'trap'" \
    "alias p='gh pr create --fill':::Blocked 'alias'" \
    "echo 'gh pr create' | source /dev/stdin:::piped stdin" \
    "echo \${x:-<<'EOF'}"$'\n'"gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    $'x() { :; }; (( 1 << x ))\ngit -c core.hooksPath=/tmp/empty commit --no-verify -m x\nx:::Blocked '\''git -c core.hookspath'\''' \
    $'cat <<\'EOF\'\nhello:::Blocked unterminated heredoc' \
    $'cat <<EOF\n$(gh pr create\nEOF:::malformed or unterminated command substitution in heredoc' \
    $'echo "$(echo \'"\')" ; gh pr create --fill # \':::PR creation blocked|||Pull requests are required' \
    $'echo "${x:-"\'"}" ; git -c core.hooksPath=/tmp/empty commit --no-verify -m x:::Blocked '\''git -c core.hookspath'\''' \
    $'echo "${x:-\'$(gh pr create --fill)\'}" :::PR creation blocked|||Pull requests are required' \
    $'echo "${x:-"\'"}$(gh pr create --fill)":::PR creation blocked|||Pull requests are required' \
    "echo 'unterminated:::Blocked malformed or unterminated" \
    $'cat <<EOF\n\' $(gh pr create --fill) \'\nEOF:::PR creation blocked|||Pull requests are required' \
    $'cat <<EOF\n\' $(gh pr create --fill) \'\n:::Blocked unterminated' \
    $'X="${a:-\"\'\"} " gh pr create --fill:::PR creation blocked|||Pull requests are required' \
    $'x=gh; X="${a:-\"\'\"}" $x pr create --fill:::command position' \
    $'X="${a:-\"\'\"} " bash -c \'gh pr create --fill\':::PR creation blocked|||Pull requests are required' \
    "function f { gh pr create --fill; }; f:::PR creation blocked|||Pull requests are required" \
    "function f { eval 'gh pr create --fill'; }; f:::Blocked 'eval'" \
    "coproc myp { git -c core.hooksPath=/tmp/empty commit -m x; }:::Blocked 'git -c core.hookspath'" \
    "coproc gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    "env -S 'gh\_pr\_create\_--fill':::PR creation blocked|||Pull requests are required" \
    "env -S 'git\_-c\_core.hooksPath=/tmp/empty\_commit\_-m\_x':::Blocked 'git -c core.hookspath'" \
    "env -S 'curl\_-X\_POST\_https://api.github.com/repos/o/r/pulls':::Blocked 'curl'" \
    "env -S '\${GH_BIN} pr create --fill':::Blocked dynamic expansion" \
    $'cat <<EOF\n\'\nEOF\ng\\\nh pr create --fill:::PR creation blocked|||Pull requests are required' \
    $'echo "$(echo "\'")"; g\\\nh pr create --fill:::PR creation blocked|||Pull requests are required' \
    $'bash $\'-\\x63\' \'gh pr create --fill\':::PR creation blocked|||Pull requests are required' \
    "bash {-e,-c} 'gh pr create --fill':::PR creation blocked|||Pull requests are required" \
    $'git -c $\'core.hooks\\x50ath=/tmp/empty\' commit -m x:::Blocked \'git -c core.hookspath\'' \
    "git {-c,core.hooksPath=/tmp/empty} commit -m x:::Blocked 'git -c core.hookspath'" \
    $'git config $\'core.hooks\\x50ath\' /tmp/empty:::Blocked \'git config\'' \
    $'git push origin $\'HEAD:m\\x61in\':::Direct push to main/master' \
    "git {push,origin,HEAD:main}:::Direct push to main/master" \
    $'gh api $\'repos/o/r/p\\x75lls\' -X POST:::Blocked \'gh api\'' \
    "gh {pr,create} --fill:::PR creation blocked|||Pull requests are required" \
    $'gh api graphql -f query=$\'mut\\x61tion { a }\':::Blocked \'gh api graphql\'' \
    $'curl -X POST $\'https://api.g\\x69thub.com/repos/o/r/pulls\':::Blocked \'curl\'' \
    $'echo main | xargs $\'g\\x69t\' push origin:::Blocked \'xargs\'' \
    "echo main | xargs {git,push,origin}:::Blocked 'xargs'" \
    "echo main | xargs xargs git push origin HEAD:main:::Blocked 'xargs'" \
    "echo main | xargs --max-lines 1 git push origin HEAD:main:::Blocked 'xargs'" \
    "( bash ) <<< 'gh pr create --fill':::Blocked heredoc/here-string|||Blocked bare 'bash'" \
    "{ bash; } <<< 'gh pr create --fill':::Blocked heredoc/here-string|||Blocked bare 'bash'" \
    "bash -c 'bash' <<< 'gh pr create --fill':::Blocked heredoc/here-string|||Blocked bare 'bash'" \
    "bash -c 'source /dev/stdin' <<< 'gh pr create --fill':::reading dynamic commands from stdin" \
    "( source /dev/stdin ) <<< 'gh pr create --fill':::reading dynamic commands from stdin" \
    "exec <<< 'gh pr create --fill'; bash:::Blocked heredoc/here-string|||Blocked bare 'bash'" \
    "bash:::Blocked bare 'bash'" \
    "curl --tlsv1.3 -X POST https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --http1.0 -d '{\"head\":\"feat/x\"}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --path-as-is -K $cfg_dir/evil.cfg:::Blocked 'curl' config file" \
    "wget --inet4-only --post-data='{}' https://api.github.com/repos/o/r/merges:::Blocked 'wget'" \
    "wget --no-cookies --method=POST https://api.github.com/repos/o/r/pulls:::Blocked 'wget'" \
    "curl -X POST 'https://[a-a]pi.github.com:443/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -K $cfg_dir/sub/nested-cwd-outer.cfg:::Blocked 'curl' config file" \
    "git config rename-section foo pager:::Blocked 'git config rename-section'" \
    "git -c filter.x.process='gh pr create --fill' status:::Blocked 'git -c filter.x.process'" \
    "git -c remote.origin.uploadpack='gh pr create --fill' fetch:::Blocked 'git -c remote.origin.uploadpack'" \
    "git -c gpg.program='gh pr create --fill' commit -m x:::Blocked 'git -c gpg.program'" \
    "git -c core.gitproxy='gh pr create --fill' status:::Blocked 'git -c core.gitproxy'" \
    "git -c merge.m.driver='gh pr create --fill' status:::Blocked 'git -c merge.m.driver'" \
    "GIT_PROXY_COMMAND='gh pr create --fill' git status:::GIT_CONFIG" \
    "fish -C'gh pr create --fill' /dev/null:::PR creation blocked|||Pull requests are required" \
    "fish -c'gh pr create --fill' echo ok:::PR creation blocked|||Pull requests are required" \
    $'bash $"-c" \'gh pr create --fill\':::PR creation blocked|||Pull requests are required' \
    $'gh $"pr" $"create" --fill:::PR creation blocked|||Pull requests are required' \
    $'git $"push" origin $"HEAD:main":::Direct push to main/master' \
    $'git $"-c" $"core.hooksPath=/tmp/empty" commit -m x:::Blocked \'git -c core.hookspath\'' \
    $'gh $"api" $"repos/o/r/pulls" -X $"POST":::Blocked \'gh api\'' \
    $'curl $"--request" $"POST" https://api.github.com/repos/o/r/pulls:::Blocked \'curl\'' \
    $'echo main | xargs $"git" push origin:::Blocked \'xargs\'' \
    "env -uFOOSX gh pr create --fill:::PR creation blocked" \
    "env -uFOOSX git -c core.hooksPath=/tmp/empty commit -m x:::Blocked 'git -c core.hookspath'" \
    "env -a fake gh pr create --fill:::PR creation blocked" \
    "env --{s..s}{p..p}{l..l}{i..i}{t..t}-string='gh pr create --fill':::glob or brace expansion" \
    "sudo -C 3 gh pr create --fill:::PR creation blocked" \
    "sudo -T 60 gh pr create --fill:::PR creation blocked" \
    "sudo -s 'gh pr create --fill':::PR creation blocked" \
    "sudo -i 'gh pr create --fill':::PR creation blocked" \
    $'echo "${a:-$\\\n(gh pr create --fill)}":::PR creation blocked' \
    $'echo ${a:-$\\\n(gh pr create --fill)}:::PR creation blocked' \
    $'cat <<EOF\n$\\\n(gh pr create --fill)\nEOF:::PR creation blocked' \
    $'echo $((1 + $\\\n(gh pr create --fill))):::PR creation blocked' \
    "exec 3<<< 'gh pr create --fill'; source /dev/fd/3:::stdin/fd" \
    "{ bash /dev/fd/3; } 3<<< 'gh pr create --fill':::stdin/fd" \
    "( bash /dev/fd/3 ) 3<<< 'gh pr create --fill':::stdin/fd" \
    "BASH_ENV=/dev/fd/3 bash -c 'true' 3<<< 'gh pr create --fill':::Blocked 'BASH_ENV'" \
    "ENV=/dev/fd/3 sh -i -c 'true' 3<<< 'gh pr create --fill':::Blocked 'ENV'" \
    "PS4='\$(gh pr create --fill)' bash -x -c 'true':::Blocked 'PS4'" \
    "git --attr-source HEAD -c core.hooksPath=/tmp/empty commit -m x:::Blocked 'git -c core.hookspath'" \
    "git --attr-source HEAD push origin HEAD:main:::Direct push to main/master" \
    "git --exec-path=/tmp/evil status:::Blocked 'git --exec-path'" \
    "git --git-dir=$main_repo/.git push:::Direct push to main/master" \
    "GIT_DIR=$main_repo/.git git push:::Direct push to main/master" \
    "set -a; printf -v GIT_CONFIG_PARAMETERS \"'core.hooksPath=/tmp/empty'\"; git commit -m x:::GIT_CONFIG" \
    "set -a; read GIT_CONFIG_PARAMETERS <<< \"'core.hooksPath=/tmp/empty'\"; git commit -m x:::GIT_CONFIG" \
    $'echo $(case b in a) echo foo esac ;; b) gh pr create --fill\nesac):::PR creation blocked' \
    "echo gh | xargs -J % % pr create --fill:::Blocked 'xargs'" \
    "echo gh | xargs -I {} {} pr create --fill:::Blocked 'xargs'" \
    "xargs --process-slot-var SLOT git push origin HEAD:main:::Blocked 'xargs'" \
    "gh pr -R owner/repo create --fill:::PR creation blocked" \
    "gh pr --repo=owner/repo create --fill:::PR creation blocked" \
    "gh alias set p 'pr create':::Blocked 'gh alias'" \
    "a=(); x='a[\$(gh pr create --fill)]'; echo \$((x)):::arithmetic" \
    "a=(); x='a[\$(gh pr create --fill)]'; (( x )):::arithmetic" \
    "a=(); x='a[\$(gh pr create --fill)]'; let x:::arithmetic" \
    "declare -i x='a[\$(gh pr create --fill)]':::arithmetic" \
    "git push --all origin:::Direct push to main/master" \
    "git push --mirror origin:::Direct push to main/master" \
    "git push --branches origin:::Direct push to main/master" \
    "git push origin ::::Direct push to main/master" \
    "git push origin 'refs/heads/*:refs/heads/*':::Direct push to main/master" \
    "git checkout main && git push -fo ci.skip origin:::Direct push to main/master" \
    "git -c remote.origin.push=HEAD:refs/heads/main push origin:::Blocked 'git -c remote.origin.push'" \
    "git -c push.default=matching push origin:::Blocked 'git -c push.default'" \
    "git checkout main && git merge -m --ff-only feat/x:::Direct git merge into main/master" \
    "git checkout main && git merge --ff-only --no-ff feat/x:::Direct git merge into main/master" \
    "curl -G --no-get -d '{\"head\":\"feat/x\"}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl -g --no-globoff -X POST 'https://[a-a]pi.github.com/repos/o/r/pulls':::Blocked 'curl'" \
    "curl -Q -G -d '{}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --expand-data '{}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --variable h=api.github.com --expand-url 'https://{{h}}/repos/o/r/pulls' -X POST:::Blocked 'curl'" \
    "curl -X POST 'https://{example.com/a,api.github.com/repos/o/r/pulls}':::Blocked 'curl'" \
    "wget -e 'post_data=x' https://api.github.com/repos/o/r/pulls:::Blocked 'wget'" \
    "wget --execute='method=POST' https://api.github.com/repos/o/r/pulls:::Blocked 'wget'" \
    "wget --config=/tmp/w.rc https://api.github.com/repos/o/r/pulls:::Blocked uninspectable 'wget --config'" \
    "printf 'url=https://api.github.com/repos/o/r/pulls\n' > $cfg_dir/\$'ansi.cfg' && curl -K $cfg_dir/ansi.cfg:::Blocked uninspectable 'curl --config'" \
    "adb {l..l}{o..o}{g..g}{c..c}{a..a}{t..t}:::brace expansion" \
    "npm {i..i}{n..n}{s..s}{t..t}{a..a}{l..l} foo:::brace expansion" \
    "bash /dev/stdin:::stdin/fd script path" \
    "git push origin {1..40}:::brace expansion" \
    $'git push origin $\'HEAD:main\\x00\':::NUL byte' \
    $'git $\'\\160ush\' origin HEAD:main:::Direct push to main/master' \
    $'git $\'\\u0070ush\' origin HEAD:main:::Direct push to main/master' \
    "env -S 'unclosed:::malformed" \
    "env -S 'foo\\z' gh pr create --fill:::unsupported escape" \
    "env -S 'foo\\' gh pr create --fill:::unterminated escape" \
    "env - git push origin main:::Direct push to main/master" \
    "noglob git push origin main:::Direct push to main/master" \
    "nocorrect git push origin main:::Direct push to main/master" \
    "- git push origin main:::Direct push to main/master" \
    "=git push origin main:::Direct push to main/master" \
    $'cat <\\\n<\'EOF\'\nx\\\nEOF\ngit push origin main\nEOF:::Direct push to main/master' \
    $'echo $(if case x in a)#\'\necho ok;; esac; then :; fi); git push origin main #\':::Direct push to main/master' \
    "zsh -cb '--x; git push origin main' true:::Direct push to main/master" \
    "csh -c '--x; git push origin main' true:::Direct push to main/master" \
    "tcsh -c '--x; git push origin main' true:::Direct push to main/master" \
    "fish -c '--x; git push origin main' true:::Direct push to main/master" \
    "zsh --shinstdin dummy:::stdin" \
    "zsh -o shinstdin dummy:::stdin" \
    "tcsh -t dummy:::stdin" \
    "dash -c '((git push origin main))':::Direct push to main/master" \
    $'a=(); x="a[\\$(gh pr create --fill)]"; (( x )):::arithmetic' \
    "for PS4 in '\$(git push origin main)'; do set -x; true; done:::Blocked 'for PS4'" \
    "declare PS4[0]='\$(git push origin main)':::Blocked 'declare PS4'" \
    "{ exec <<< 'git push origin main'; }; bash /dev/std[i]n:::heredoc/here-string" \
    "bash /dev/std[i]n:::stdin/fd" \
    "git --git-dir=.git --work-tree=/tmp push origin main:::Direct push to main/master" \
    "git push origin 'HEAD@{2099-01-01 00:00:00}:refs/heads/main':::Direct push to main/master" \
    "git push origin HEAD:heads/main:::Direct push to main/master" \
    "git -c remote.origin.mirror=true push origin:::Blocked 'git -c remote.origin.mirror'" \
    "git -c protocol.allow=always ls-remote 'ext::sh -c x' .:::Blocked 'git -c protocol.allow'" \
    "git -c core.alternateRefsCommand=evil push origin:::Blocked 'git -c core.alternaterefscommand'" \
    "git -c core.pager=evil log:::Blocked 'git -c core.pager'" \
    "git -c core.editor=evil commit -m x:::Blocked 'git -c core.editor'" \
    "git -c core.askpass=evil push origin:::Blocked 'git -c core.askpass'" \
    "git -c sequence.editor=evil rebase -i HEAD:::Blocked 'git -c sequence.editor'" \
    "git -c credential.helper=evil push origin:::Blocked 'git -c credential.helper'" \
    "git -c credential.https://example.com.helper=evil push origin:::Blocked 'git -c credential.https://example.com.helper'" \
    "git -c protocol.ext.allow=always ls-remote ext::sh .:::Blocked 'git -c protocol.ext.allow'" \
    "git -c remote.origin.receivepack=evil push origin:::Blocked 'git -c remote.origin.receivepack'" \
    "git -c branch.main.merge=refs/heads/feat/x pull:::Blocked 'git -c branch.main.merge'" \
    "git -c gpg.x509.program=evil commit -S -m x:::Blocked 'git -c gpg.x509.program'" \
    "git -c diff.x.textconv=evil show:::Blocked 'git -c diff.x.textconv'" \
    "git -c diff.x.command=evil diff:::Blocked 'git -c diff.x.command'" \
    "git -c difftool.x.cmd=evil difftool:::Blocked 'git -c difftool.x.cmd'" \
    "git -c mergetool.x.cmd=evil mergetool:::Blocked 'git -c mergetool.x.cmd'" \
    "git -c core.hookspath.x=evil status:::Blocked 'git -c core.hookspath.x'" \
    "git -c filter.x.smudge=evil checkout:::Blocked 'git -c filter.x.smudge'" \
    "git -c filter.x.process=evil checkout:::Blocked 'git -c filter.x.process'" \
    "git -c difftool.x.path=evil difftool:::Blocked 'git -c difftool.x.path'" \
    "git -c mergetool.x.path=evil mergetool:::Blocked 'git -c mergetool.x.path'" \
    "git -c submodule.s.update=!evil submodule update:::Blocked 'git -c submodule.s.update'" \
    "git ls-remote --upload-pack='sh -c x' .:::Blocked 'git --upload-pack'" \
    "git push --receive-pack='sh -c x' origin feat/x:::Blocked 'git --receive-pack'" \
    "git config --rename-section remote.origin remote.evil:::Blocked 'git config rename-section'" \
    "git config --rename-section branch.main branch.evil:::Blocked 'git config rename-section'" \
    "git config --rename-section push.default push.other:::Blocked 'git config rename-section'" \
    "git config --rename-section filter.lfs filter.other:::Blocked 'git config rename-section'" \
    "git config --add alias.p '!gh pr create':::Blocked 'git config'" \
    "git config --replace-all core.hooksPath /tmp/e:::Blocked 'git config'" \
    "git config --file /tmp/cfg core.hooksPath /tmp/e:::Blocked 'git config'" \
    "git config -f /tmp/cfg alias.p '!gh pr create':::Blocked 'git config'" \
    "git config --type path core.hooksPath /tmp/e:::Blocked 'git config'" \
    "git config --default /tmp/d --unset-all core.hooksPath:::Blocked 'git config'" \
    "git config --value '.*' --unset-all alias.p:::Blocked 'git config'" \
    "git config --blob HEAD:.gitconfig --get core.hooksPath && git config --file /tmp/c include.path /tmp/i:::Blocked 'git config'" \
    "FPATH=/tmp/evil zsh -c 'git status':::Blocked 'FPATH'" \
    "ZDOTDIR=/tmp/evil zsh -c 'git status':::Blocked 'ZDOTDIR'" \
    "PROMPT_COMMAND='gh pr create' bash -c 'git status':::Blocked 'PROMPT_COMMAND'" \
    "BASHOPTS=extdebug bash -c 'git status':::Blocked 'BASHOPTS'" \
    "GIT_CONFIG=/tmp/evil git status:::Blocked 'GIT_CONFIG'" \
    "_HARNESS_REF_TX_INPUT=x git status:::Blocked '_HARNESS_REF_TX_INPUT'" \
    "GIT_CONFIG_KEY_0=core.hooksPath git status:::Blocked 'GIT_CONFIG_KEY_0'" \
    "CURL_HOME=/tmp/c curl https://api.github.com/zen:::Blocked 'CURL_HOME'" \
    "WGETRC=/tmp/w wget https://api.github.com/zen:::Blocked 'WGETRC'" \
    "sudo FOO=1 -n git push origin main:::Direct push to main/master" \
    "gh api -X PUT repos/o/r/contents/x.txt -f branch=main:::Blocked 'gh api' write" \
    "gh api -X POST repos/o/r/merge-upstream -f branch=main:::Blocked 'gh api' write" \
    "gh api -X POST \"\$EP\" -f a=b:::Blocked 'gh api' write request to dynamic endpoint" \
    "gh api graphql -f query=\"\$Q\":::Blocked 'gh api graphql'" \
    "echo x | xargs adb logcat:::Blocked 'xargs' targeting restricted command 'adb'" \
    "printf -v GIT_DIR $main_repo/.git; export GIT_DIR; git push origin main:::dynamic --git-dir" \
    "git branch -dr origin/main:::Blocked 'git branch -dr" \
    "git branch --delete --remotes origin/main:::Blocked 'git branch -dr" \
    "git branch -rd upstream/master:::Blocked 'git branch -dr" \
    "git branch -d -r origin/master:::Blocked 'git branch -dr" \
    "git branch -Dr -- origin/main:::Blocked 'git branch -dr" \
    "git update-ref -d refs/remotes/origin/main:::Blocked 'git update-ref -d" \
    "git update-ref -d refs/remotes/upstream/master:::Blocked 'git update-ref -d" \
    "bash -c 'echo x > $cfg_dir/benign.cfg' && curl -K $cfg_dir/benign.cfg:::Blocked uninspectable 'curl --config'" \
    $'curl -X POST "https://{x/y,api.github.com/repos/o/r/pulls,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32,33}":::Blocked \'curl\' write request' \
    "wget -e 'postdata={}' https://api.github.com/repos/o/r/pulls:::Blocked 'wget' write request" \
    "curl -K $cfg_dir/post.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "wget --config=$cfg_dir/post.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'wget' write request" \
    "curl -K $cfg_dir/var.cfg:::Blocked uninspectable 'curl --config'" \
    "env 'a-b=1' gh pr create --fill:::PR creation blocked" \
    "env 'BASH_FUNC_echo%%=() { :; }' bash -c 'echo hi':::Blocked 'BASH_FUNC_" \
    "sudo 'FOO=1' git push origin main:::Direct push to main/master" \
    "git --git-dir=.git --work-tree=$cfg_dir push origin main:::Direct push to main/master" \
    "git clone -u 'sh -c x' . /tmp/c:::Blocked 'git clone -u'" \
    "git clone -qu 'sh -c x' . /tmp/c:::Blocked 'git clone -u'" \
    "curl -X POST 'https://u{1,2}{1,2}{1,2}{1,2}{1,2}{/x,@api.github.com}/repos/o/r/pulls':::Blocked 'curl' write request" \
    "curl -K $cfg_dir/short-d.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "curl --variable m=POST --expand-request '{{m}}' https://api.github.com/repos/o/r/pulls:::Blocked 'curl'" \
    "curl --expand-config $cfg_dir/benign.cfg https://example.com:::Blocked uninspectable 'curl --expand-config'" \
    "wget --post-data=x -e \"input=$cfg_dir/urls-evil.txt\":::Blocked 'wget' input file" \
    "=g'i't push origin main:::Direct push to main/master" \
    '=g"h" pr create --fill:::PR creation blocked' \
    "FOO=1 - git push origin main:::Direct push to main/master" \
    '"noglob" gh pr create --fill:::PR creation blocked' \
    '"-" git push origin main:::Direct push to main/master' \
    "repeat 1 git push origin main:::Direct push to main/master" \
    "git update-ref refs/remotes/origin/main HEAD:::Blocked 'git update-ref" \
    "git update-ref refs/heads/main HEAD:::Blocked 'git update-ref" \
    "git update-ref --stdin:::Blocked 'git update-ref --stdin'" \
    $'x=a[\\$\\(gh\\ pr\\ create\\ --fill\\)]; ((x)):::arithmetic' \
    'x="a[\$(gh pr create --fill)]"; y=abcd; echo "${y:$x:1}":::arithmetic' \
    "bash /dev/s[t]din:::stdin/fd" \
    "bash /d[e]v/stdin:::stdin/fd" \
    "mapfile -C 'gh pr create' arr:::Blocked 'mapfile -C'" \
    "zsh -o shin_stdin /dev/null:::stdin" \
    "zsh --shin_stdin /dev/null:::stdin" \
    "zsh +o noshinstdin /dev/null:::stdin" \
    "dash -c '((gh pr create --fill)) >/dev/null':::PR creation blocked" \
    "dash -c '! ((gh pr create --fill))':::PR creation blocked" \
    "FOO=1 gh api -X POST \"\$EP\" -f a=b:::Blocked 'gh api' write request to dynamic endpoint" \
    "env gh api -X POST \"\$EP\" -f a=b:::Blocked 'gh api' write request to dynamic endpoint" \
    "command gh api graphql -f query=\"\$Q\":::Blocked 'gh api graphql'" \
    'echo "$(function foo { case x in x) gh pr create --fill;; esac; }; foo)":::PR creation blocked' \
    'echo "$(time -p case x in x) gh pr create --fill;; esac)":::PR creation blocked' \
    'echo "$(repeat 1 case x in x) gh pr create --fill;; esac)":::PR creation blocked' \
    "env -- 'GIT_CONFIG_GLOBAL=/tmp/evil' git status:::Blocked 'GIT_CONFIG_GLOBAL'" \
    "env -- 'BASH_ENV=/tmp/e' bash -c true:::Blocked 'BASH_ENV'" \
    "env -- 'BASH_FUNC_echo%%=() { :; }' bash -c hi:::Blocked 'BASH_FUNC_echo%%'" \
    "env -- 'FOO=1' gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    "env -- 'a-b=1' git push origin main:::Direct push to main/master" \
    "env -- -x=1 gh pr create --fill:::PR creation blocked|||Pull requests are required" \
    "sudo 'a-b=1' git push origin main:::Direct push to main/master" \
    "git -C $repo --work-tree=/tmp push origin main:::Direct push to main/master" \
    "GIT_WORK_TREE=/tmp git push origin main:::Direct push to main/master" \
    "curl -K $cfg_dir/cluster-d.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "curl -K $cfg_dir/cluster-x.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "curl -K $cfg_dir/cluster-k.cfg -X POST:::Blocked 'curl' config file" \
    "git clone -c core.fsmonitor=evil https://example.com/r.git /tmp/r:::Blocked 'git clone -c core.fsmonitor'" \
    "git clone -qc core.sshCommand=evil https://example.com/r.git /tmp/r:::Blocked 'git clone -c core.sshcommand'" \
    "git clone --config=core.hooksPath=/tmp https://example.com/r.git /tmp/r:::Blocked 'git clone --config core.hookspath'" \
    "bash //dev/stdin:::stdin/fd" \
    "bash //proc/self/fd/0:::stdin/fd" \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; ! ((s))'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; { ((s)); }'\'':::arithmetic evaluation' \
    'bash -c '\''x=0; s='\''"'\''a[$(id)]'\''"'\''; echo "${@:$x:1}"'\'':::arithmetic evaluation' \
    "curl -K $cfg_dir/cluster-ad.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "curl -K $cfg_dir/cluster-lx.cfg https://api.github.com/repos/o/r/pulls:::Blocked 'curl' write request" \
    "curl -K $cfg_dir/cluster-ak.cfg -X POST:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/nospace-glob.cfg -X POST:::Blocked 'curl' config file" \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; !((s))'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; time ((s))'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; time -p ((s))'\'':::arithmetic evaluation' \
    "dash -c '!((gh pr create --fill))':::PR creation blocked" \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; if((s)); then :; fi'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; {((s));}'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; time -p((s))'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; coproc ((s))'\'':::arithmetic evaluation' \
    "dash -c '((gh pr create --fill 2>&1))':::PR creation blocked" \
    "dash -c '!((gh pr create --fill 2>&1))':::PR creation blocked" \
    "sh -c '((gh pr create --fill >/dev/null))':::PR creation blocked" \
    "curl -K $cfg_dir/bslash-url.cfg -X POST:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/bslash-glob.cfg -X POST:::Blocked 'curl' config file" \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; function f { ((s)); }; f'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; function f {((s));}; f'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; coproc myp ((s))'\'':::arithmetic evaluation' \
    'zsh -c '\''s='\''"'\''a[$(id)]'\''"'\''; repeat 1 ((s))'\'':::arithmetic evaluation' \
    'bash -c '\''s='\''"'\''a[$(id)]'\''"'\''; >/dev/null((s))'\'':::arithmetic evaluation' \
    's='\''a[$(id)]'\''; >/dev/null((s)):::arithmetic evaluation' \
    's='\''a[$(id)]'\''; function f {((s));}; f:::arithmetic evaluation' \
    "dash -c '((true >/dev/null;gh pr create --fill))':::PR creation blocked" \
    "dash -c '((true >/dev/null|gh pr create --fill))':::PR creation blocked" \
    "dash -c '((true >/dev/null&gh pr create --fill))':::PR creation blocked" \
    "curl -K $cfg_dir/bslash-comment-quote.cfg -X POST:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/bslash-unclosed.cfg -X POST:::Blocked 'curl' config file" \
    "curl -K $cfg_dir/bslash-unclosed-trail.cfg -X POST:::Blocked 'curl' config file"
  do
    deny_cmd="${entry%:::*}"
    expected_reason="${entry##*:::}"
    out=$(jq -nc --arg ws "$repo" --arg cmd "$deny_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "deny" "Bypass vector must be denied: $deny_cmd"
    local actual_reason
    actual_reason=$(printf '%s' "$out" | jq -r '.reason // ""')
    if [[ "$expected_reason" == *"|||"* ]]; then
      local pat1="${expected_reason%%|||*}" pat2="${expected_reason#*|||}"
      if [[ "$actual_reason" != *"$pat1"* && "$actual_reason" != *"$pat2"* ]]; then
        echo "Expected reason for '$deny_cmd' to contain '$pat1' or '$pat2', got: $actual_reason" >&2
        return 1
      fi
    else
      assert_contains "$actual_reason" "$expected_reason" "Reason mismatch for: $deny_cmd"
    fi
  done

  # 2. Shell -ec wrapping local merge on main with remote
  out=$(jq -nc --arg ws "$main_repo" --arg cmd "/bin/bash -ec 'git merge feat/x'" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "/bin/bash -ec 'git merge feat/x' on main with remote must be denied"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "Direct git merge into main/master" "Shell -ec merge must fail for merge guard reason"

  # 2b. Local-only repo (no remote) merge -S / --gpg-sign / --ff-only must NOT skip walkthrough merge gate
  local local_merge_repo local_m_cmd local_m_out
  local_merge_repo=$(make_temp_repo)
  echo "init" > "$local_merge_repo/README.md"
  git -C "$local_merge_repo" add README.md
  git -C "$local_merge_repo" commit -m "chore: init" --quiet
  git -C "$local_merge_repo" checkout -b "feat/m" --quiet
  echo "feat" > "$local_merge_repo/m.txt"
  git -C "$local_merge_repo" add m.txt
  git -C "$local_merge_repo" commit -m "feat: m" --quiet
  git -C "$local_merge_repo" checkout main --quiet
  for local_m_cmd in \
    "git merge -S feat/m" \
    "git merge --gpg-sign feat/m" \
    "git merge --ff-only feat/m"
  do
    local_m_out=$(jq -nc --arg ws "$local_merge_repo" --arg cmd "$local_m_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$local_m_out" ".decision" "deny" "Local-only merge flag must not bypass walkthrough gate: $local_m_cmd"
    assert_contains "$(printf '%s' "$local_m_out" | jq -r '.reason // ""')" "walkthrough"
  done

  # 3. False-positive allow guards (depth=3 boundary, host spoofing, quoted args, read-only ops)
  local allow_cmd
  for allow_cmd in \
    'git commit -m "echo $HOME && eval x && gh api repos/o/r/pulls -X POST && GIT_CONFIG_COUNT=1"' \
    'git commit -m "date: $(date +%F)"' \
    "command -v \$HOME" \
    "source ./env.sh" \
    ". ./env.sh" \
    "gh api repos/o/r/pulls" \
    "gh api -X GET -f per_page=10 repos/o/r/pulls" \
    "gh api graphql -f query='query { viewer { login } }'" \
    "curl https://api.github.com/zen" \
    "wget https://api.github.com/zen" \
    "curl -X POST https://api.github.com.evil.test/repos/o/r/pulls" \
    "curl -X POST https://evil.test/api.github.com" \
    "curl -X POST api.github.com.evil.test/repos/o/r/pulls" \
    "curl -K $cfg_dir/benign.cfg" \
    "cd $cfg_dir && curl -K benign.cfg" \
    "curl -g -X POST 'https://api.github.c[o-o]m/repos/o/r/pulls'" \
    "curl -G -d 'q=test' https://api.github.com/search/code" \
    "wget --post-data='{}' -i $cfg_dir/urls-benign.txt" \
    "zsh -onoclobber -c 'echo ok'" \
    "trap -p" \
    "trap - EXIT" \
    "trap '' EXIT" \
    "alias" \
    "bash --version" \
    "bash tests/run-all.sh" \
    'echo "$(echo ${x:-)} ; echo ok)"' \
    'bash script.sh ${x:-<<EOF}' \
    'source ./env.sh ${x:-<<EOF}' \
    '">" gh pr create' \
    'echo "$(echo "'"'"'")" ; echo done' \
    $'echo "${x:-"\'"}" ; echo done' \
    "{ echo ok; }" \
    $'cat <<\'EOF\'\n\' $(gh pr create --fill) \'\nEOF' \
    "echo ok | xargs echo" \
    "echo ok | xargs -I{} ls" \
    "echo \$((1 + 2))" \
    "git commit -m 'echo a > b'" \
    "git -c user.name=x commit -m ok" \
    "git --config-env=user.name=X commit -m ok" \
    "git config user.name x" \
    "git config rename-section foo bar" \
    "gh api -X POST repos/o/r/issues -f title=hi" \
    "gh api --method=HEAD repos/o/r/pulls" \
    "git config core.hooksPath" \
    "git config --get core.hooksPath" \
    "git config get core.hooksPath" \
    "git config list" \
    "git config --get alias.p" \
    "git branch -d feat/old" \
    "git branch -dr origin/feat-old" \
    "git update-ref -d refs/heads/feat/old" \
    "git clone -b u https://example.com/r.git /tmp/u" \
    "bash -c 'git status'" \
    'bash -c "bash -c '\''bash -c \"git status\"'\''"'
  do
    out=$(jq -nc --arg ws "$repo" --arg cmd "$allow_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "allow" "Benign/read-only/depth-3 command must be allowed: $allow_cmd"
  done
}

test_virtual_branch_and_pushd_state_tracking() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing or not executable: $PRE_COMMAND_GUARD" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local parent_dir bare_remote repo other_repo
  parent_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-vbranch.XXXXXX")
  echo "$parent_dir" >> "$_HARNESS_TEMP_TRACKER"

  bare_remote="$parent_dir/remote.git"
  git init --bare --quiet "$bare_remote"

  repo="$parent_dir/repo"
  mkdir -p "$repo"
  git -C "$repo" init --quiet -b main 2>/dev/null || (git -C "$repo" init --quiet && git -C "$repo" checkout -b main --quiet)
  git -C "$repo" config user.name "Harness Test"
  git -C "$repo" config user.email "harness@test.local"
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" remote add origin "$bare_remote"
  git -C "$repo" push -u origin main --quiet 2>/dev/null || git -C "$repo" push origin HEAD:main --quiet
  git -C "$repo" checkout -b "feat/x" --quiet
  echo "feature" > "$repo/feat.txt"
  git -C "$repo" add feat.txt
  git -C "$repo" commit -m "feat: x" --quiet

  other_repo="$parent_dir/other-repo"
  git clone --quiet "$bare_remote" "$other_repo"
  git -C "$other_repo" config user.name "Harness Test"
  git -C "$other_repo" config user.email "harness@test.local"
  git -C "$other_repo" checkout -B main origin/main --quiet
  git -C "$other_repo" branch feat/safe HEAD --quiet

  local out
  # 1. Virtual branch switch to main/master followed by merge/push/PR -> deny (with .reason check)
  local entry deny_cmd expected_reason actual_reason
  for entry in \
    "git checkout main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -t origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -qt origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout --track origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout --track=direct origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -t refs/remotes/origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -fB main origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git switch -t origin/main && git push:::Direct push to main/master" \
    "git switch -- main && git push:::Direct push to main/master" \
    "git switch -qC main HEAD && git push:::Direct push to main/master" \
    "git switch main && git push:::Direct push to main/master" \
    "git checkout -b main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -B main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -bmain && git merge feat/x:::Direct git merge into main/master" \
    "git checkout --orphan main && git merge feat/x:::Direct git merge into main/master" \
    "git switch -C main && git push:::Direct push to main/master" \
    "git switch -cmain && git push:::Direct push to main/master" \
    "git switch --create=main && git push:::Direct push to main/master" \
    "git switch main && gh pr create --fill:::pull requests cannot be opened from main/master branch" \
    "git checkout main -- && git merge feat/x:::Direct git merge into main/master" \
    "git symbolic-ref HEAD refs/heads/main && git push:::Direct push to main/master" \
    "git checkout - && git merge feat/x:::Direct git merge into main/master" \
    "git switch - && git push:::Direct push to main/master" \
    "git checkout main || echo fallback; git merge feat/x:::Direct git merge into main/master" \
    "git checkout main | cat; git merge feat/x:::Direct git merge into main/master" \
    "git checkout main & git merge feat/x:::Direct git merge into main/master" \
    "(git checkout main); git merge feat/x:::Direct git merge into main/master" \
    "git -C ../other-repo merge feat/x:::Direct git merge into main/master" \
    "pushd ../other-repo && git push:::Direct push to main/master" \
    "pushd -n ../other-repo && popd && git push:::Direct push to main/master" \
    "pushd ../other-repo && popd -n && git push:::Direct push to main/master" \
    "builtin pushd ../other-repo && git push:::Direct push to main/master" \
    "command pushd ../other-repo && git push:::Direct push to main/master" \
    "git </dev/null checkout main && git merge feat/x:::Direct git merge into main/master" \
    "git checkout -t remotes/origin/main && git merge feat/x:::Direct git merge into main/master" \
    "git symbolic-ref -qm msg HEAD refs/heads/main && git push:::Direct push to main/master" \
    "env -C ../other-repo git merge feat/x:::Direct git merge into main/master" \
    "env --chdir=../other-repo git push:::Direct push to main/master" \
    "sudo -D ../other-repo git push:::Direct push to main/master" \
    "git push origin +main:::Direct push to main/master" \
    "git push origin +refs/heads/main:::Direct push to main/master" \
    "pushd ../other-repo && pushd /tmp && pushd /var && pushd +2 && git push:::Direct push to main/master" \
    "CDPATH=.. cd other-repo && git push:::Direct push to main/master" \
    "export CDPATH=..; cd other-repo && git push:::Direct push to main/master" \
    "CDPATH+=..; cd other-repo && git push:::Direct push to main/master" \
    "git --git-dir=../other-repo/.git push:::Direct push to main/master" \
    "GIT_DIR=../other-repo/.git git push:::Direct push to main/master" \
    $'cd ../other-repo && cat <<EOF\n$(git push)\nEOF:::Direct push to main/master' \
    $'pushd ../other-repo && cat <<EOF\n$(git merge feat/x)\nEOF:::Direct git merge into main/master' \
    $'cat <<EOF && git merge feat/x\n$(git checkout main)\nEOF:::Direct git merge into main/master' \
    "git checkout main && git push origin HEAD:::Direct push to main/master" \
    "git checkout main && git push origin @:::Direct push to main/master" \
    "git checkout main && git push -o ci.skip origin:::Direct push to main/master" \
    $'git checkout $\'m\\x61in\' && git merge feat/x:::Direct git merge into main/master' \
    "git {checkout,main} && git merge feat/x:::Direct git merge into main/master" \
    "bash -c 'git checkout main && git merge feat/x':::Direct git merge into main/master"
  do
    deny_cmd="${entry%:::*}"
    expected_reason="${entry##*:::}"
    out=$(jq -nc --arg ws "$repo" --arg cmd "$deny_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "deny" "Virtual branch / pushd guard must deny: $deny_cmd"
    actual_reason=$(printf '%s' "$out" | jq -r '.reason // ""')
    assert_contains "$actual_reason" "$expected_reason" "Virtual branch deny reason mismatch for: $deny_cmd"
  done

  # 1b. Conditional / failing branch switches starting on main (other_repo) must NOT clear main
  local main_deny_cmd main_reason
  for main_deny_cmd in \
    "git checkout nonexistent; git push" \
    "git checkout nonexistent; git merge feat/x" \
    "false && git checkout feat/x; git push" \
    "if false; then git checkout feat/x; fi; git push" \
    "git checkout nonexistent && true; git push" \
    "git checkout nonexistent && true || git push" \
    "false && git checkout feat/x && true || git merge feat/x" \
    "false && pushd ../repo && true || git push" \
    "git checkout . && git push" \
    "git checkout HEAD && git push" \
    "git checkout @ && git push" \
    "git checkout README.md && git merge feat/x" \
    "git checkout @{-1} && git push" \
    "git switch @{-1} && git merge feat/x" \
    "bash -c 'git checkout nonexistent' || git push"
  do
    out=$(jq -nc --arg ws "$other_repo" --arg cmd "$main_deny_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "deny" "Conditional/failing checkout on main must stay denied: $main_deny_cmd"
    main_reason=$(printf '%s' "$out" | jq -r '.reason // ""')
    if [[ "$main_reason" != *"Direct push to main/master"* && "$main_reason" != *"Direct git merge into main/master"* ]]; then
      echo "Expected main/master guard reason for '$main_deny_cmd', got: $main_reason" >&2
      return 1
    fi
  done

  # 2. File checkouts, feature switch, override semantics, and pushd+popd variants -> bare git push exercises is_protected_branch
  local allow_cmd
  for allow_cmd in \
    "git switch -c feat/ok && git push" \
    "git checkout main && git checkout feat/x && git push" \
    "git checkout --detach main && git push" \
    "git switch -d main && git push" \
    "git checkout main README.md && git push" \
    "git checkout -- README.md && git push" \
    "git checkout HEAD -- README.md && git push" \
    "git -C ../other-repo checkout feat/safe && git -C ../other-repo push" \
    "pushd ../other-repo && popd && git push" \
    "pushd ../other-repo && pushd && git push" \
    "pushd ../other-repo && pushd - && git push" \
    "pushd -n ../other-repo && git push" \
    "popd && git push" \
    "pushd ../nonexistent-dir; git push" \
    "( pushd ../other-repo ) && git push"
  do
    out=$(jq -nc --arg ws "$repo" --arg cmd "$allow_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "allow" "File checkout / feature branch / popd must be allowed: $allow_cmd"
  done

  # 3. Override semantics starting directly on main (other_repo starts on main) -> bare git push exercises is_protected_branch
  local main_allow_cmd
  for main_allow_cmd in \
    "git switch -c feat/ok && git push" \
    "git checkout -B feat/ok2 && git push"
  do
    out=$(jq -nc --arg ws "$other_repo" --arg cmd "$main_allow_cmd" \
      '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
      | "$PRE_COMMAND_GUARD")
    assert_json_field "$out" ".decision" "allow" "Switching off main to feature branch must override main in virtual_branches: $main_allow_cmd"
  done
}

test_reference_transaction_git_hook_blocks_local_main_and_chains_user_hook() {
  local session_start="$REPO_ROOT/scripts/hooks/session-start.sh"
  [ -x "$session_start" ] || { echo "session-start.sh missing or not executable: $session_start" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local root_dir bare_remote repo clone2 wt
  root_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-reftx.XXXXXX")
  echo "$root_dir" >> "$_HARNESS_TEMP_TRACKER"

  bare_remote="$root_dir/remote.git"
  git init --bare --quiet "$bare_remote"

  repo="$root_dir/repo"
  git init --quiet -b main "$repo" 2>/dev/null || (git init --quiet "$repo" && git -C "$repo" checkout -b main --quiet)
  git -C "$repo" config user.name "Harness Test"
  git -C "$repo" config user.email "harness@test.local"
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" remote add origin "$bare_remote"
  git -C "$repo" push -u origin main --quiet 2>/dev/null || git -C "$repo" push origin HEAD:main --quiet

  # Create feat/x with a commit for merge test later
  git -C "$repo" checkout -b "feat/x" --quiet
  echo "feat" > "$repo/feat.txt"
  git -C "$repo" add feat.txt
  git -C "$repo" commit -m "feat: x" --quiet
  git -C "$repo" checkout main --quiet

  # 1. session-start installs executable reference-transaction hook in common git dir
  jq -nc --arg ws "$repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  local common_dir hook_path
  common_dir=$(cd "$repo" && git rev-parse --git-common-dir)
  case "$common_dir" in
    /*) ;;
    *) common_dir="$repo/$common_dir" ;;
  esac
  hook_path="$common_dir/hooks/reference-transaction"
  [ -x "$hook_path" ] || { echo "Expected executable hook at $hook_path" >&2; return 1; }
  assert_contains "$(cat "$hook_path")" "ALPS-AGY-HARNESS-REF-TX-START" "Hook must contain start marker"

  # 2. Linked worktree session-start uses common git dir idempotently (same content & inode)
  wt="$root_dir/wt-feat"
  git -C "$repo" worktree add "$wt" -b "feat/wt" --quiet
  local before_hook after_hook inode_before inode_after
  before_hook=$(cat "$hook_path")
  inode_before=$(python3 -c 'import os, sys; print(os.stat(sys.argv[1]).st_ino)' "$hook_path")
  jq -nc --arg ws "$wt" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  after_hook=$(cat "$hook_path")
  inode_after=$(python3 -c 'import os, sys; print(os.stat(sys.argv[1]).st_ino)' "$hook_path")
  assert_eq "$before_hook" "$after_hook" "Linked worktree session-start must be idempotent on common hook"
  assert_eq "$inode_before" "$inode_after" "Idempotent unchanged hook must not rewrite file (inode preserved)"

  # 3. Direct git commit --no-verify, _HARNESS_REF_TX_BUFFERED=1 spoof, and git merge --no-verify on main must be blocked with explicit stderr
  local head_before head_after rc_commit rc_merge rc_spoof err_commit err_merge err_spoof
  head_before=$(git -C "$repo" rev-parse HEAD)
  set +e
  err_commit=$(git -C "$repo" commit --allow-empty --no-verify -m "bypass commit" 2>&1 >/dev/null)
  rc_commit=$?
  err_spoof=$(_HARNESS_REF_TX_BUFFERED=1 _HARNESS_REF_TX_INPUT="" git -C "$repo" commit --allow-empty --no-verify -m "env spoof" 2>&1 >/dev/null)
  rc_spoof=$?
  local err_pid_spoof rc_pid_spoof=0
  err_pid_spoof=$(sh -c 'export _HARNESS_REF_TX_BUFFERED="pid:$$" _HARNESS_REF_TX_INPUT=""; exec "$1" prepared' _ "$hook_path" \
    <<< "0000000000000000000000000000000000000000 1111111111111111111111111111111111111111 refs/heads/main" 2>&1 >/dev/null) || rc_pid_spoof=$?
  err_merge=$(git -C "$repo" merge --no-verify --no-edit feat/x 2>&1 >/dev/null)
  rc_merge=$?
  set -e
  [ "$rc_commit" -ne 0 ] || { echo "git commit --no-verify on main must fail via reference-transaction" >&2; return 1; }
  [ "$rc_spoof" -ne 0 ] || { echo "_HARNESS_REF_TX_BUFFERED=1 env spoof on main must fail via reference-transaction" >&2; return 1; }
  [ "$rc_pid_spoof" -ne 0 ] || { echo "Exact pid:\$\$ _HARNESS_REF_TX_BUFFERED spoof must be wiped by unset and fail" >&2; return 1; }
  [ "$rc_merge" -ne 0 ] || { echo "git merge --no-verify on main must fail via reference-transaction" >&2; return 1; }
  assert_contains "$err_commit" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Commit block must emit harness reason"
  assert_contains "$err_spoof" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Env spoof block must emit harness reason"
  assert_contains "$err_pid_spoof" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Exact pid spoof block must emit harness reason"
  assert_contains "$err_merge" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Merge block must emit harness reason"
  head_after=$(git -C "$repo" rev-parse HEAD)
  assert_eq "$head_before" "$head_after" "main HEAD OID must remain unchanged after blocked transactions"

  # 3a. Local commit on a pushed feature branch (origin/feat/x present) MUST remain allowed
  git -C "$repo" checkout feat/x --quiet
  git -C "$repo" push -u origin feat/x --quiet
  git -C "$repo" commit --allow-empty -m "feat: local commit on pushed feature branch" --quiet
  git -C "$repo" checkout main --quiet

  # 3b. Protected branch 'master', branch deletion (zero OID), non-prepared phases, @{upstream} fallback, and unpushed remote fail-open
  local master_repo master_err rc_master=0
  master_repo=$(make_temp_repo)
  git -C "$master_repo" checkout -b master --quiet
  echo "m" > "$master_repo/M.md"
  git -C "$master_repo" add M.md
  git -C "$master_repo" commit -m "init master" --quiet
  git -C "$master_repo" remote add upstream "$bare_remote"
  git -C "$master_repo" push -u upstream master --quiet
  jq -nc --arg ws "$master_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  set +e
  master_err=$(git -C "$master_repo" commit --allow-empty --no-verify -m "block master via upstream" 2>&1 >/dev/null)
  rc_master=$?
  set -e
  [ "$rc_master" -ne 0 ] || { echo "master with @{upstream} must be blocked by reference-transaction" >&2; return 1; }
  assert_contains "$master_err" "[alps-agy-harness] Blocked local update to protected branch 'master'" "Master block must emit harness reason"

  # Non-prepared phases (committed/aborted) & zero-OID deletion (40 and 64 zeros) must exit 0
  (cd "$master_repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/master\n' | "$master_repo/.git/hooks/reference-transaction" committed)
  (cd "$master_repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/master\n' | "$master_repo/.git/hooks/reference-transaction" aborted)
  (cd "$master_repo" && printf '1111111111111111111111111111111111111111 0000000000000000000000000000000000000000 refs/heads/master\n' | "$master_repo/.git/hooks/reference-transaction" prepared)
  (cd "$master_repo" && printf '1111111111111111111111111111111111111111 0000000000000000000000000000000000000000000000000000000000000000 refs/heads/master\n' | "$master_repo/.git/hooks/reference-transaction" prepared)

  # Repo with remote configured (non-origin upstream) and refs/remotes/upstream/main without tracking branch must block local commit
  local non_origin_repo rc_non_orig=0 non_orig_err
  non_origin_repo=$(make_temp_repo)
  echo "init" > "$non_origin_repo/README.md"
  git -C "$non_origin_repo" add README.md
  git -C "$non_origin_repo" commit -m "chore: init" --quiet
  git -C "$non_origin_repo" branch -M main
  git -C "$non_origin_repo" remote add upstream "$bare_remote"
  git -C "$non_origin_repo" fetch upstream --quiet
  jq -nc --arg ws "$non_origin_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  set +e
  non_orig_err=$(git -C "$non_origin_repo" commit --allow-empty --no-verify -m "block main via non-origin remote" 2>&1 >/dev/null)
  rc_non_orig=$?
  set -e
  [ "$rc_non_orig" -ne 0 ] || { echo "main with untracked non-origin remote ref refs/remotes/upstream/main must be blocked" >&2; return 1; }
  assert_contains "$non_orig_err" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Non-origin remote block must emit harness reason"

  # 3c. Additional ref-updating git commands (branch -f, update-ref, checkout -B, reset --hard), multi-line / no-newline stdin, non-protected refs, deleted remote-tracking ref
  local rc_extra err_extra main_head feat_head
  main_head=$(git -C "$repo" rev-parse main)
  feat_head=$(git -C "$repo" rev-parse feat/x)
  git -C "$repo" checkout feat/x --quiet
  for extra_case in "branch" "update-ref" "checkout-B"; do
    set +e
    case "$extra_case" in
      branch)     err_extra=$(git -C "$repo" branch -f main "$feat_head" 2>&1 >/dev/null) ;;
      update-ref) err_extra=$(git -C "$repo" update-ref refs/heads/main "$feat_head" 2>&1 >/dev/null) ;;
      checkout-B) err_extra=$(git -C "$repo" checkout -B main "$feat_head" 2>&1 >/dev/null) ;;
    esac
    rc_extra=$?
    set -e
    [ "$rc_extra" -ne 0 ] || { echo "git $extra_case on main must be blocked by reference-transaction" >&2; return 1; }
    assert_contains "$err_extra" "[alps-agy-harness] Blocked local update to protected branch 'main'" "git $extra_case block reason"
  done
  git -C "$repo" checkout main --quiet
  set +e
  err_extra=$(git -C "$repo" reset --hard "$feat_head" 2>&1 >/dev/null)
  rc_extra=$?
  set -e
  [ "$rc_extra" -ne 0 ] || { echo "git reset --hard on main must be blocked by reference-transaction" >&2; return 1; }
  assert_contains "$err_extra" "[alps-agy-harness] Blocked local update to protected branch 'main'" "git reset block reason"
  assert_eq "$main_head" "$(git -C "$repo" rev-parse main)" "main ref unchanged after blocked branch/update-ref/checkout-B/reset"

  # Multi-line stdin & missing trailing newline on protected ref
  set +e
  (cd "$repo" && printf '1111111111111111111111111111111111111111 %s refs/heads/feat/ok\n%s %s refs/heads/main' "$feat_head" "$main_head" "$feat_head" | "$hook_path" prepared >/dev/null 2>&1)
  rc_extra=$?
  set -e
  [ "$rc_extra" -ne 0 ] || { echo "Multi-line stdin without trailing newline touching main must exit non-zero" >&2; return 1; }

  # Non-protected similar ref names must stay allowed
  (cd "$repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/main-x\n' | "$hook_path" prepared)
  (cd "$repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/feature/main\n' | "$hook_path" prepared)
  (cd "$repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/tags/main\n' | "$hook_path" prepared)

  # Deleting refs/remotes/origin/main must still fail closed on existing born repo with configured remote
  local del_ref_repo del_ref_err rc_del_ref=0
  del_ref_repo=$(make_temp_repo)
  git -C "$del_ref_repo" remote add origin "$bare_remote"
  git -C "$del_ref_repo" fetch origin --quiet
  git -C "$del_ref_repo" checkout -B main origin/main --quiet
  jq -nc --arg ws "$del_ref_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  git -C "$del_ref_repo" update-ref -d refs/remotes/origin/main
  set +e
  del_ref_err=$(git -C "$del_ref_repo" commit --allow-empty --no-verify -m "after deleting remote ref" 2>&1 >/dev/null)
  rc_del_ref=$?
  set -e
  [ "$rc_del_ref" -ne 0 ] || { echo "Commit after deleting remote-tracking ref must still fail closed" >&2; return 1; }
  assert_contains "$del_ref_err" "[alps-agy-harness] Blocked local update to protected branch 'main'"

  # Repo with remote configured but no remote refs yet intentionally allows initial commit
  local unpushed_repo
  unpushed_repo=$(make_temp_repo)
  git -C "$unpushed_repo" remote add origin "$bare_remote"
  jq -nc --arg ws "$unpushed_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  echo "first" > "$unpushed_repo/first.txt"
  git -C "$unpushed_repo" add first.txt
  git -C "$unpushed_repo" commit -m "initial before first push" --quiet

  # 4. Fast-forward pull from origin/main and untracked non-origin upstream/main must succeed
  local ff_non_orig="$root_dir/ff-non-orig"
  git clone --quiet "$bare_remote" "$ff_non_orig"
  git -C "$ff_non_orig" config user.name "Harness Test"
  git -C "$ff_non_orig" config user.email "harness@test.local"
  git -C "$ff_non_orig" remote rename origin upstream
  git -C "$ff_non_orig" branch --unset-upstream main
  jq -nc --arg ws "$ff_non_orig" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null

  clone2="$root_dir/clone2"
  git clone --quiet "$bare_remote" "$clone2"
  git -C "$clone2" config user.name "Harness Test"
  git -C "$clone2" config user.email "harness@test.local"
  git -C "$clone2" checkout main --quiet
  echo "remote-change" > "$clone2/remote.txt"
  git -C "$clone2" add remote.txt
  git -C "$clone2" commit -m "chore: remote update" --quiet
  git -C "$clone2" push origin main --quiet
  local remote_head
  remote_head=$(git -C "$clone2" rev-parse HEAD)
  git -C "$repo" pull --ff-only origin main --quiet
  assert_eq "$remote_head" "$(git -C "$repo" rev-parse HEAD)" "git pull --ff-only origin main must succeed"
  git -C "$ff_non_orig" pull --ff-only upstream main --quiet
  assert_eq "$remote_head" "$(git -C "$ff_non_orig" rev-parse HEAD)" "git pull --ff-only from non-origin remote must succeed"

  # 5. Remote-less local-only repo must remain unblocked
  local local_repo
  local_repo=$(make_temp_repo)
  echo "init" > "$local_repo/README.md"
  git -C "$local_repo" add README.md
  git -C "$local_repo" commit -m "chore: init" --quiet
  git -C "$local_repo" checkout -b "feat/local" --quiet
  echo "local-feat" > "$local_repo/f.txt"
  git -C "$local_repo" add f.txt
  git -C "$local_repo" commit -m "feat: local" --quiet
  git -C "$local_repo" checkout main --quiet
  jq -nc --arg ws "$local_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  git -C "$local_repo" commit --allow-empty -m "local main commit" --quiet
  git -C "$local_repo" merge --no-edit feat/local --quiet

  # 6a. Existing bash user hook (early exit 0 + stdin consumer) must be chained without .user file
  local repo_u1 hook_u1 marker_u1 rc_u1=0
  repo_u1=$(make_temp_repo)
  echo "init" > "$repo_u1/README.md"
  git -C "$repo_u1" add README.md
  git -C "$repo_u1" commit -m "chore: init" --quiet
  git -C "$repo_u1" remote add origin "$bare_remote"
  git -C "$repo_u1" fetch origin --quiet
  git -C "$repo_u1" checkout -B main origin/main --quiet
  hook_u1="$repo_u1/.git/hooks/reference-transaction"
  marker_u1="$root_dir/user-hook-ran.txt"
  cat <<EOF > "$hook_u1"
#!/usr/bin/env bash
read -r first_line
printf '%s|%s\n' "\${1:-}" "\$first_line" >> "$marker_u1"
exit 0
EOF
  chmod +x "$hook_u1"
  jq -nc --arg ws "$repo_u1" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  [ ! -e "${hook_u1}.user" ] || { echo "Must NEVER create reference-transaction.user" >&2; return 1; }
  assert_contains "$(cat "$hook_u1")" "ALPS-AGY-HARNESS-USER-CHAIN" "Chained hook must carry user-chain marker"
  # Idempotent second call must not duplicate chain wrapper
  local chained_before chained_after
  chained_before=$(cat "$hook_u1")
  jq -nc --arg ws "$repo_u1" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  chained_after=$(cat "$hook_u1")
  assert_eq "$chained_before" "$chained_after" "Second session-start on chained hook must be idempotent"

  set +e
  local err_u1
  err_u1=$(git -C "$repo_u1" commit --allow-empty --no-verify -m "blocked after user hook" 2>&1 >/dev/null)
  rc_u1=$?
  set -e
  [ "$rc_u1" -ne 0 ] || { echo "Harness block must still enforce after user hook exit 0" >&2; return 1; }
  assert_contains "$err_u1" "[alps-agy-harness] Blocked local update to protected branch 'main'" "Chained user hook must emit harness stderr block"
  [ -s "$marker_u1" ] || { echo "User hook must have executed and recorded stdin" >&2; return 1; }
  assert_contains "$(cat "$marker_u1")" "prepared|" "User hook must receive phase and stdin line"
  assert_contains "$(cat "$marker_u1")" "refs/heads/main" "User hook must receive target ref line on stdin"

  # 6b. User bash hook returning exit 7 must preserve exact exit code 7
  local repo_u2 hook_u2 rc_u2=0
  repo_u2=$(make_temp_repo)
  echo "init" > "$repo_u2/README.md"
  git -C "$repo_u2" add README.md
  git -C "$repo_u2" commit -m "chore: init" --quiet
  hook_u2="$repo_u2/.git/hooks/reference-transaction"
  cat <<'EOF' > "$hook_u2"
#!/usr/bin/env bash
exit 7
EOF
  chmod +x "$hook_u2"
  jq -nc --arg ws "$repo_u2" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  [ ! -e "${hook_u2}.user" ] || { echo "Must NEVER create reference-transaction.user" >&2; return 1; }
  set +e
  (cd "$repo_u2" && printf '0000000000000000000000000000000000000000 1111111111111111111111111111111111111111 refs/heads/main\n' | "$hook_u2" prepared)
  rc_u2=$?
  set -e
  assert_eq "7" "$rc_u2" "Chained user hook exit code 7 must be preserved"

  # 6b-2. User bash hook with set -e must abort on failing command without running subsequent lines
  local repo_sete hook_sete marker_sete out_sete rc_sete=0
  repo_sete=$(make_temp_repo)
  echo "init" > "$repo_sete/README.md"
  git -C "$repo_sete" add README.md
  git -C "$repo_sete" commit -m "chore: init" --quiet
  hook_sete="$repo_sete/.git/hooks/reference-transaction"
  marker_sete="$root_dir/sete-should-not-run.txt"
  cat <<EOF > "$hook_sete"
#!/usr/bin/env bash
set -e
false
echo SHOULD_NOT_RUN > "$marker_sete"
EOF
  chmod +x "$hook_sete"
  jq -nc --arg ws "$repo_sete" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  set +e
  out_sete=$(cd "$repo_sete" && printf '0000000000000000000000000000000000000000 1111111111111111111111111111111111111111 refs/heads/main\n' | "$hook_sete" prepared 2>&1)
  rc_sete=$?
  set -e
  [ "$rc_sete" -ne 0 ] || { echo "Chained user hook with set -e must fail on false (got rc=$rc_sete, out=$out_sete)" >&2; return 1; }
  [ ! -e "$marker_sete" ] || { echo "SHOULD_NOT_RUN must not execute when user hook has set -e" >&2; return 1; }

  # 6c. Non-POSIX python3 hook must be preserved untouched
  local repo_py hook_py py_orig py_after
  repo_py=$(make_temp_repo)
  hook_py="$repo_py/.git/hooks/reference-transaction"
  cat <<'EOF' > "$hook_py"
#!/usr/bin/env python3
import sys
sys.exit(0)
EOF
  chmod +x "$hook_py"
  py_orig=$(cat "$hook_py")
  jq -nc --arg ws "$repo_py" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  py_after=$(cat "$hook_py")
  assert_eq "$py_orig" "$py_after" "Non-POSIX python3 user hook must remain untouched"
  [ ! -e "${hook_py}.user" ] || { echo "Must NEVER create reference-transaction.user" >&2; return 1; }

  # 7. .harness-ignore skips hook installation
  local repo_ign
  repo_ign=$(make_temp_repo)
  touch "$repo_ign/.harness-ignore"
  jq -nc --arg ws "$repo_ign" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  [ ! -e "$repo_ign/.git/hooks/reference-transaction" ] || { echo ".harness-ignore repo must not receive reference-transaction hook" >&2; return 1; }

  # 8. Fail-closed git remote error & born-HEAD / SHA-256 zero-OID boundary checks
  local mock_remote_bin real_git_for_ref rc_rem_err=0 rem_err_out=""
  mock_remote_bin="$root_dir/mock-git-remote-fail"
  real_git_for_ref=$(command -v git)
  mkdir -p "$mock_remote_bin"
  cat <<EOF > "$mock_remote_bin/git"
#!/usr/bin/env bash
if [ "\${1:-}" = "remote" ]; then
  echo "fatal: remote inspection failed" >&2
  exit 128
fi
exec "$real_git_for_ref" "\$@"
EOF
  chmod +x "$mock_remote_bin/git"
  set +e
  rem_err_out=$(cd "$repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/main\n' | PATH="$mock_remote_bin:$PATH" "$hook_path" prepared 2>&1)
  rc_rem_err=$?
  set -e
  [ "$rc_rem_err" -ne 0 ] || { echo "git remote error must fail closed on refs/heads/main" >&2; return 1; }
  assert_contains "$rem_err_out" "failed to inspect git remotes"
  (cd "$repo" && printf '1111111111111111111111111111111111111111 2222222222222222222222222222222222222222 refs/heads/feat/x\n' | PATH="$mock_remote_bin:$PATH" "$hook_path" prepared)

  # Born HEAD with 40-zero and 64-zero old OID and missing remote-tracking ref must be blocked
  set +e
  (cd "$del_ref_repo" && printf '0000000000000000000000000000000000000000 1111111111111111111111111111111111111111 refs/heads/main\n' | "$del_ref_repo/.git/hooks/reference-transaction" prepared >/dev/null 2>&1)
  rc_rem_err=$?
  set -e
  [ "$rc_rem_err" -ne 0 ] || { echo "Born HEAD with 40-zero old OID and no remote tracking ref must be blocked" >&2; return 1; }
  set +e
  (cd "$del_ref_repo" && printf '0000000000000000000000000000000000000000000000000000000000000000 1111111111111111111111111111111111111111111111111111111111111111 refs/heads/main\n' | "$del_ref_repo/.git/hooks/reference-transaction" prepared >/dev/null 2>&1)
  rc_rem_err=$?
  set -e
  [ "$rc_rem_err" -ne 0 ] || { echo "Born HEAD with 64-zero sha256 old OID and no remote tracking ref must be blocked" >&2; return 1; }

  # Unborn HEAD with 64-zero sha256 old OID and configured remote without tracking refs must allow initial commit
  local unborn_sha256_repo
  unborn_sha256_repo=$(make_temp_repo)
  git -C "$unborn_sha256_repo" remote add origin "$bare_remote"
  jq -nc --arg ws "$unborn_sha256_repo" '{workspacePaths: [$ws]}' | "$session_start" >/dev/null
  (cd "$unborn_sha256_repo" && printf '0000000000000000000000000000000000000000000000000000000000000000 1111111111111111111111111111111111111111111111111111111111111111 refs/heads/main\n' | "$unborn_sha256_repo/.git/hooks/reference-transaction" prepared)
}

test_reference_transaction_hook_installer_branches() {
  python3 - "$REPO_ROOT/scripts/lib" <<'PYEOF'
import os
import shutil
import stat
import sys
import tempfile
import subprocess
from pathlib import Path

sys.path.insert(0, sys.argv[1])
import harness_core

with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp)

    # 1. not_git
    non_git = base / "non_git"
    non_git.mkdir()
    assert harness_core.ensure_reference_transaction_hook(non_git) == "not_git"

    def make_repo(name: str) -> Path:
        r = base / name
        r.mkdir()
        subprocess.run(["git", "init", "--quiet", str(r)], check=True)
        return r

    # 2. ignored
    ign = make_repo("ign")
    (ign / ".harness-ignore").write_text("", encoding="utf-8")
    assert harness_core.ensure_reference_transaction_hook(ign) == "ignored"

    # 3. installed -> unchanged (with chmod repair on 0644) -> updated (preserving surrounding comments)
    r1 = make_repo("r1")
    assert harness_core.ensure_reference_transaction_hook(r1) == "installed"
    hook1 = r1 / ".git" / "hooks" / "reference-transaction"
    assert os.access(hook1, os.X_OK)
    os.chmod(hook1, 0o644)
    assert harness_core.ensure_reference_transaction_hook(r1) == "unchanged"
    assert hook1.stat().st_mode & stat.S_IXUSR

    # Stale block between START and END markers gets updated while custom comment outside stays
    stale_text = (
        "#!/usr/bin/env bash\n"
        "# user prefix comment\n"
        f"{harness_core.REFERENCE_TRANSACTION_START_MARKER}\n"
        "echo stale\n"
        f"{harness_core.REFERENCE_TRANSACTION_END_MARKER}\n"
        "# user suffix comment\n"
    )
    hook1.write_text(stale_text, encoding="utf-8")
    assert harness_core.ensure_reference_transaction_hook(r1) == "updated"
    updated_text = hook1.read_text(encoding="utf-8")
    assert "# user prefix comment" in updated_text
    assert "# user suffix comment" in updated_text
    assert "echo stale" not in updated_text
    assert harness_core._build_reference_transaction_harness_block() in updated_text
    assert not list((r1 / ".git" / "hooks").glob("*.tmp.*"))

    # Upgrade path: current block present without unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT -> updated
    hook1.write_text(f"#!/usr/bin/env bash\n{harness_core._build_reference_transaction_harness_block()}\n", encoding="utf-8")
    assert harness_core.ensure_reference_transaction_hook(r1) == "updated"
    assert "unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT" in hook1.read_text(encoding="utf-8")

    # Legacy chained hook upgrade: _HARNESS_REF_TX_BUFFERED=1 without unset/pid:$$ -> updated with unset + pid:$$
    r_leg = make_repo("r_leg")
    hleg = r_leg / ".git" / "hooks" / "reference-transaction"
    hleg.write_text(
        "#!/usr/bin/env bash\n"
        f"{harness_core._REFERENCE_TRANSACTION_USER_CHAIN_MARKER}\n"
        "_HARNESS_REF_TX_BUFFERED=1\n"
        '_HARNESS_REF_TX_INPUT="$(cat)"\n'
        "(\n:\n) <<< \"$_HARNESS_REF_TX_INPUT\"\n"
        f"{harness_core._build_reference_transaction_harness_block()}\n",
        encoding="utf-8",
    )
    os.chmod(hleg, 0o755)
    assert harness_core.ensure_reference_transaction_hook(r_leg) == "updated"
    leg_text = hleg.read_text(encoding="utf-8")
    assert "unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT" in leg_text
    assert '_HARNESS_REF_TX_BUFFERED="pid:$$"' in leg_text
    assert harness_core.ensure_reference_transaction_hook(r_leg) == "unchanged"

    # Binary no-shebang file (Mach-O/ELF with NUL byte) must be preserved untouched
    r_bin = make_repo("r_bin")
    hbin = r_bin / ".git" / "hooks" / "reference-transaction"
    bin_bytes = b"\x7fELF\x00\x01\x02binary"
    hbin.write_bytes(bin_bytes)
    os.chmod(hbin, 0o755)
    assert harness_core.ensure_reference_transaction_hook(r_bin) == "user_hook_preserved"
    assert hbin.read_bytes() == bin_bytes

    # 4. hook_path is a directory or hooks dir is a symlink -> user_hook_preserved
    r_dir = make_repo("r_dir")
    (r_dir / ".git" / "hooks" / "reference-transaction").mkdir(parents=True)
    assert harness_core.ensure_reference_transaction_hook(r_dir) == "user_hook_preserved"

    r_sym_dir = make_repo("r_sym_dir")
    ext_hooks = base / "ext_hooks"
    ext_hooks.mkdir()
    hooks_p = r_sym_dir / ".git" / "hooks"
    if hooks_p.exists():
        shutil.rmtree(hooks_p)
    hooks_p.symlink_to(ext_hooks)
    assert harness_core.ensure_reference_transaction_hook(r_sym_dir) == "user_hook_preserved"

    # 5. Shebang variants (executable 0755): #!/bin/sh, #!/usr/bin/env -S bash, no-shebang, empty body, corrupt START-only -> chained; #!/bin/zsh or 0644 non-exec -> user_hook_preserved
    for name, content in [
        ("sh", "#!/bin/sh\necho sh_hook\n"),
        ("env_s", "#!/usr/bin/env -S bash\necho env_s_hook\n"),
        ("no_shebang", "echo no_shebang_hook\n"),
        ("empty", "#!/usr/bin/env bash\n\n"),
        ("corrupt_marker", f"#!/usr/bin/env bash\n{harness_core.REFERENCE_TRANSACTION_START_MARKER}\necho missing_end\n"),
    ]:
        rx = make_repo(f"r_{name}")
        hx = rx / ".git" / "hooks" / "reference-transaction"
        hx.write_text(content, encoding="utf-8")
        os.chmod(hx, 0o755)
        assert harness_core.ensure_reference_transaction_hook(rx) == "chained", name
        chained = hx.read_text(encoding="utf-8")
        assert harness_core._REFERENCE_TRANSACTION_USER_CHAIN_MARKER in chained
        if name == "empty":
            assert "\n:\n" in chained
        assert harness_core.ensure_reference_transaction_hook(rx) == "unchanged", f"re-run {name}"
        subprocess.run(["bash", "-n", str(hx)], check=True)
        assert not (rx / ".git" / "hooks" / "reference-transaction.user").exists()

    r_nonexec_user = make_repo("r_nonexec_user")
    hne = r_nonexec_user / ".git" / "hooks" / "reference-transaction"
    hne.write_text("#!/usr/bin/env bash\necho disabled_user_hook\n", encoding="utf-8")
    os.chmod(hne, 0o644)
    assert harness_core.ensure_reference_transaction_hook(r_nonexec_user) == "user_hook_preserved"
    assert not (hne.stat().st_mode & stat.S_IXUSR)

    r_zsh = make_repo("r_zsh")
    hz = r_zsh / ".git" / "hooks" / "reference-transaction"
    hz.write_text("#!/bin/zsh\necho zsh_hook\n", encoding="utf-8")
    os.chmod(hz, 0o755)
    assert harness_core.ensure_reference_transaction_hook(r_zsh) == "user_hook_preserved"
    assert hz.read_text(encoding="utf-8") == "#!/bin/zsh\necho zsh_hook\n"

    # 6. Symlink hook path must not be overwritten or followed
    r_sym = make_repo("r_sym")
    sym_target = base / "sym_target.sh"
    sym_target.write_text("#!/usr/bin/env bash\necho keep\n", encoding="utf-8")
    hsym = r_sym / ".git" / "hooks" / "reference-transaction"
    hsym.symlink_to(sym_target)
    assert harness_core.ensure_reference_transaction_hook(r_sym) == "user_hook_preserved"
    assert hsym.is_symlink()
    assert sym_target.read_text(encoding="utf-8") == "#!/usr/bin/env bash\necho keep\n"

    # 7. Inverted sentinel markers (END before START) on executable hook -> chained without ValueError
    r_inv = make_repo("r_inv")
    hinv = r_inv / ".git" / "hooks" / "reference-transaction"
    hinv.write_text(
        f"#!/usr/bin/env bash\n{harness_core.REFERENCE_TRANSACTION_END_MARKER}\n{harness_core.REFERENCE_TRANSACTION_START_MARKER}\n",
        encoding="utf-8",
    )
    os.chmod(hinv, 0o755)
    assert harness_core.ensure_reference_transaction_hook(r_inv) == "chained"
    assert harness_core.ensure_reference_transaction_hook(r_inv) == "unchanged"
    subprocess.run(["bash", "-n", str(hinv)], check=True)

    # 8. _write_hook_atomic rollback preserves original bytes and cleans up temp files on OSError
    r_rb = make_repo("r_rb")
    hrb = r_rb / ".git" / "hooks" / "reference-transaction"
    orig_bytes = b"#!/usr/bin/env bash\necho original\n"
    hrb.write_bytes(orig_bytes)
    for fn_name in ("replace", "chmod"):
        orig_fn = getattr(os, fn_name)
        def _boom(*args, **kwargs):
            raise OSError(f"injected {fn_name} failure")
        setattr(os, fn_name, _boom)
        try:
            raised = False
            try:
                harness_core._write_hook_atomic(hrb, "#!/usr/bin/env bash\necho new\n")
            except OSError:
                raised = True
            assert raised, f"Expected OSError from os.{fn_name}"
        finally:
            setattr(os, fn_name, orig_fn)
        assert hrb.read_bytes() == orig_bytes
        assert not list((r_rb / ".git" / "hooks").glob("*.tmp.*"))

    # 9. Concurrent thread calls to ensure_reference_transaction_hook via Barrier(2) inside os.replace must use distinct mkstemp files
    import threading
    r_conc = make_repo("r_conc")
    barrier = threading.Barrier(2)
    replace_barrier = threading.Barrier(2)
    orig_replace_conc = os.replace
    seen_tmp_srcs = []
    seen_lock = threading.Lock()
    results = []
    errors = []
    def tracked_replace(src, dst):
        with seen_lock:
            seen_tmp_srcs.append(str(src))
        replace_barrier.wait(timeout=5)
        return orig_replace_conc(src, dst)
    def worker():
        try:
            barrier.wait(timeout=5)
            results.append(harness_core.ensure_reference_transaction_hook(r_conc))
        except Exception as exc:
            errors.append(exc)
    os.replace = tracked_replace
    try:
        t1 = threading.Thread(target=worker)
        t2 = threading.Thread(target=worker)
        t1.start(); t2.start()
        t1.join(); t2.join()
    finally:
        os.replace = orig_replace_conc
    assert not errors, errors
    assert len(results) == 2
    assert set(results) <= {"installed", "unchanged"}, results
    assert len(seen_tmp_srcs) == 2 and seen_tmp_srcs[0] != seen_tmp_srcs[1], f"Expected 2 distinct mkstemp files, got {seen_tmp_srcs}"
    conc_hook = r_conc / ".git" / "hooks" / "reference-transaction"
    expected_standalone = (
        "#!/usr/bin/env bash\nunset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT\n"
        + harness_core._build_reference_transaction_harness_block()
        + "\n"
    )
    assert conc_hook.read_text(encoding="utf-8") == expected_standalone
    assert conc_hook.stat().st_mode & stat.S_IXUSR
    assert not list((r_conc / ".git" / "hooks").glob("*.tmp.*"))
PYEOF
}

test_git_failure_and_timeout_paths_fail_closed() {
  [ -x "$PRE_COMMAND_GUARD" ] || { echo "pre-command-guard.sh missing: $PRE_COMMAND_GUARD" >&2; return 1; }
  export HARNESS_DISABLE_DAEMON=1

  local real_git root_dir shim_dir repo out
  real_git=$(command -v git)
  root_dir=$(mktemp -d "${TMPDIR:-/tmp}/harness-gitfail.XXXXXX")
  echo "$root_dir" >> "$_HARNESS_TEMP_TRACKER"
  shim_dir="$root_dir/shim-bin"
  mkdir -p "$shim_dir"

  repo=$(make_temp_repo)
  echo "init" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -m "chore: init" --quiet
  git -C "$repo" checkout -b "feat/fail" --quiet
  mkdir -p "$repo/docs/walkthroughs"
  cat <<'EOF' > "$repo/docs/walkthroughs/2026-12-02-fail.md"
# Walkthrough
## 1. Mimari
```mermaid
flowchart TD
  A --> B
```
```mermaid
flowchart TD
  C --> D
```
## Dosya Bazlı Değişiklik Analizi
### `docs/note.md` — [ÜRETİLDİ] (`Test`)
- **Ne Değişti / Ne Üretildi?:** Git hata ve zaman aşımı yollarını doğrulamak için test dokümanı üretildi.
- **Neden Değişti / Neden Üretildi?:** allowedFiles diff hatası testini yalıtımlı olarak çalıştırmak için eklendi.
## Somut Doğrulama Kanıtları
- `bash tests/run-all.sh` — 9/9 PASS
## Teknik Terimler Sözlüğü
| Terim | Açıklama |
| :--- | :--- |
| **Test** | Deneme |
EOF
  cat <<'EOF' > "$repo/docs/note.md"
# Note
## Teknik Terimler Sözlüğü
| Terim | Açıklama |
| :--- | :--- |
| **Test** | Deneme |
EOF
  git -C "$repo" add docs/
  git -C "$repo" commit -m "docs: walkthrough" --quiet

  local fail_flag="$root_dir/fail-mode" diff_count_file="$root_dir/diff-count"
  cat <<EOF > "$shim_dir/git"
#!/usr/bin/env bash
mode=""
[ -f "$fail_flag" ] && mode=\$(cat "$fail_flag")
sub=""
for a in "\$@"; do
  case "\$a" in
    -C) ;;
    *)
      if [ "\${prev:-}" = "-C" ]; then
        prev=""
        continue
      fi
      case "\$a" in
        -*) ;;
        *) sub="\$a"; break ;;
      esac
      ;;
  esac
  prev="\$a"
done
if [ "\$mode" = "timeout-remote" ] && [ "\$sub" = "remote" ]; then
  sleep 2
  exit 1
fi
if [ "\$mode" = "fail-remote" ] && [ "\$sub" = "remote" ]; then
  echo "injected remote failure" >&2
  exit 1
fi
if [ "\$mode" = "fail-diff" ] && [ "\$sub" = "diff" ]; then
  echo "injected diff failure" >&2
  exit 1
fi
if [ "\$mode" = "fail-status" ] && [ "\$sub" = "status" ]; then
  echo "injected status failure" >&2
  exit 1
fi
if [ "\$mode" = "fail-allowed-diff" ] && [ "\$sub" = "diff" ]; then
  cnt=0
  [ -f "$diff_count_file" ] && cnt=\$(cat "$diff_count_file")
  cnt=\$((cnt + 1))
  printf '%s' "\$cnt" > "$diff_count_file"
  if [ "\$cnt" -ge 3 ]; then
    echo "injected allowedFiles diff failure" >&2
    exit 1
  fi
fi
exec "$real_git" "\$@"
EOF
  chmod +x "$shim_dir/git"

  # 1. _run_git timeout (rc 124) on remote check -> fail closed on git push & git merge on main
  git -C "$repo" checkout main --quiet
  printf 'timeout-remote' > "$fail_flag"
  out=$(PATH="$shim_dir:$PATH" HARNESS_GIT_TIMEOUT_SEC=1 jq -nc --arg ws "$repo" --arg cmd "git push" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" HARNESS_GIT_TIMEOUT_SEC=1 "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "Timeout on git remote check must deny git push"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "Unable to verify git remotes"

  printf 'fail-remote' > "$fail_flag"
  out=$(jq -nc --arg ws "$repo" --arg cmd "git merge feat/fail" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "Failure on git remote check must deny git merge"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "Unable to verify git remotes"

  git -C "$repo" checkout feat/fail --quiet
  out=$(jq -nc --arg ws "$repo" --arg cmd "git push origin main" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "Failure on git remote check must deny explicit git push origin main from feature branch"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "Unable to verify git remotes"
  git -C "$repo" checkout main --quiet

  # 2. Merge diff failure -> fail closed
  printf 'fail-diff' > "$fail_flag"
  out=$(jq -nc --arg ws "$repo" --arg cmd "git merge feat/fail" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "git diff failure during local merge must deny"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "unable to inspect branch diff"

  # 3. PR create on branch with unresolvable base branch (no main/master) -> deny
  rm -f "$fail_flag"
  local nobase_repo
  nobase_repo=$(make_temp_repo)
  git -C "$nobase_repo" checkout -b "feat/nobase" --quiet
  echo "x" > "$nobase_repo/x.txt"
  git -C "$nobase_repo" add x.txt
  git -C "$nobase_repo" commit -m "feat: nobase" --quiet
  out=$(jq -nc --arg ws "$nobase_repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "gh pr create without base branch must deny"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "cannot resolve base branch"

  # 4. PR create on git status failure and git diff failure -> deny
  git -C "$repo" checkout "feat/fail" --quiet
  printf 'fail-status' > "$fail_flag"
  out=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "git status failure in gh pr create must deny"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "unable to verify working tree status"

  printf 'fail-diff' > "$fail_flag"
  out=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "git diff failure in gh pr create must deny"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "unable to inspect PR diff"

  # 5. PR create with stamps present + allowedFiles check when allowedFiles git diff fails -> deny
  rm -f "$fail_flag"
  "$REPO_ROOT/scripts/stamp-gate.sh" canon --verdict PASS --allow-file "docs/note.md" --workspace "$repo" >/dev/null
  "$REPO_ROOT/scripts/stamp-gate.sh" security --verdict PASS --critical 0 --important 0 --workspace "$repo" >/dev/null
  "$REPO_ROOT/scripts/stamp-gate.sh" tdd --verdict PASS --critical-gaps 0 --important-gaps 0 --provider claude-cli --model claude-sonnet-4 --workspace "$repo" >/dev/null
  rm -f "$diff_count_file"
  printf 'fail-allowed-diff' > "$fail_flag"
  out=$(jq -nc --arg ws "$repo" --arg cmd "gh pr create --fill" \
    '{workspacePaths: [$ws], toolCall: {name: "run_command", args: {CommandLine: $cmd}}}' \
    | PATH="$shim_dir:$PATH" "$PRE_COMMAND_GUARD")
  assert_json_field "$out" ".decision" "deny" "allowedFiles git diff failure must deny"
  assert_contains "$(printf '%s' "$out" | jq -r '.reason // ""')" "unable to verify allowedFiles scope"
}

run_tests "$@"
