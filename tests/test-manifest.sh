#!/usr/bin/env bash
# Alps AGY Harness - Manifest & Root Configuration Tests
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/test-helpers.sh"

test_plugin_json_valid_and_strict_keys() {
  [ -f "$REPO_ROOT/plugin.json" ] || { echo "plugin.json does not exist" >&2; return 1; }
  jq -e '.name == "alps-agy-harness" and .logo == "assets/logo.svg" and (.suggestedPrompts | length == 3)' "$REPO_ROOT/plugin.json" >/dev/null
  local extra_keys
  extra_keys=$(jq -r 'keys - ["name","displayName","version","description","logo","suggestedPrompts","author","homepage","repository","disabled"] | length' "$REPO_ROOT/plugin.json")
  assert_eq "0" "$extra_keys" "plugin.json must not contain unknown top-level keys"
}

test_plugin_json_required_fields() {
  [ -f "$REPO_ROOT/plugin.json" ] || { echo "plugin.json does not exist" >&2; return 1; }
  assert_json_field "$REPO_ROOT/plugin.json" ".name" "alps-agy-harness"
  assert_json_field "$REPO_ROOT/plugin.json" ".displayName" "Alps AGY Engineering Harness"
  assert_json_field "$REPO_ROOT/plugin.json" ".version" "1.3.2"

  # Verify suggestedPrompts structure (array of 3 non-empty strings per Antigravity plugin.json schema)
  jq -e '(.suggestedPrompts | type == "array") and (.suggestedPrompts | length == 3) and (.suggestedPrompts | all(type == "string" and length > 0))' "$REPO_ROOT/plugin.json" >/dev/null
}

test_hooks_json_root_wiring() {
  [ -f "$REPO_ROOT/hooks.json" ] || { echo "hooks.json does not exist" >&2; return 1; }
  jq -e '
    .["alps-agy-harness"].SessionStart[0].command == "./scripts/hooks/session-start.sh" and
    (.["alps-agy-harness"].PreToolUse | map(.matcher) == ["write_file|edit_file","run_command","invoke_subagent|swarm|run_workflow"]) and
    .["alps-agy-harness"].PostToolUse[0].matcher == "run_command" and
    .["alps-agy-harness"].Stop[0].command == "./scripts/hooks/stop-gate.sh"
  ' "$REPO_ROOT/hooks.json" >/dev/null
}

test_hooks_json_timeouts() {
  [ -f "$REPO_ROOT/hooks.json" ] || { echo "hooks.json does not exist" >&2; return 1; }
  jq -e '
    .["alps-agy-harness"].SessionStart[0].timeout == 15 and
    .["alps-agy-harness"].PreToolUse[0].hooks[0].timeout == 15 and
    .["alps-agy-harness"].PreToolUse[1].hooks[0].timeout == 15 and
    .["alps-agy-harness"].PreToolUse[2].hooks[0].timeout == 15 and
    .["alps-agy-harness"].PostToolUse[0].hooks[0].timeout == 30 and
    .["alps-agy-harness"].Stop[0].timeout == 15
  ' "$REPO_ROOT/hooks.json" >/dev/null
}

test_logo_svg_square_and_present() {
  [ -s "$REPO_ROOT/assets/logo.svg" ] || { echo "assets/logo.svg does not exist or is empty" >&2; return 1; }
  grep -Eq 'viewBox="0 0 256 256"' "$REPO_ROOT/assets/logo.svg"
}

test_gitignore_entries() {
  [ -f "$REPO_ROOT/.gitignore" ] || { echo ".gitignore does not exist" >&2; return 1; }
  grep -Fqx ".harness/" "$REPO_ROOT/.gitignore"
  grep -Fqx ".worktrees/" "$REPO_ROOT/.gitignore"
  grep -Fqx ".superpowers/" "$REPO_ROOT/.gitignore"
  grep -Fqx "*.tmp" "$REPO_ROOT/.gitignore"
  grep -Fqx ".DS_Store" "$REPO_ROOT/.gitignore"
}

test_helpers_temp_repo() {
  local repo
  repo=$(make_temp_repo)
  [ -d "$repo/.git" ]
  assert_eq "Harness Test" "$(git -C "$repo" config user.name)"
  assert_eq "harness@test.local" "$(git -C "$repo" config user.email)"
}

test_runner_fails_on_intermediate_command_failure() {
  local runner_test
  runner_test=$(bash -c '
    source "'"$REPO_ROOT"'/tests/test-helpers.sh"
    test_sub_intermediate_fail() {
      false
      true
    }
    run_tests test_sub_intermediate_fail
  ' 2>&1 || true)
  assert_contains "$runner_test" "FAIL" "Test runner must report FAIL when intermediate command fails"
  assert_contains "$runner_test" "0 passed, 1 failed" "Test runner summary must show failure"
}

test_helpers_temp_repo_cleanup_on_process_exit() {
  local repo_before repo_after parent_tracker
  repo_before=$(make_temp_repo)
  parent_tracker="$_HARNESS_TEMP_TRACKER"

  local script_output
  script_output=$(bash -c '
    source "'"$REPO_ROOT"'/tests/test-helpers.sh"
    repo=$(make_temp_repo)
    echo "REPO=$repo"
    echo "TRACKER=$_HARNESS_TEMP_TRACKER"
  ')
  local child_repo_dir child_tracker_file
  child_repo_dir=$(echo "$script_output" | grep '^REPO=' | cut -d= -f2-)
  child_tracker_file=$(echo "$script_output" | grep '^TRACKER=' | cut -d= -f2-)

  if [ -z "$child_repo_dir" ] || [ -z "$child_tracker_file" ]; then
    echo "Failed to capture child_repo_dir or child_tracker_file from child process" >&2
    return 1
  fi

  # Child process resources must be cleaned up on child exit
  if [ -d "$child_repo_dir" ]; then
    echo "Temporary directory $child_repo_dir was NOT cleaned up on child process exit" >&2
    return 1
  fi
  if [ -f "$child_tracker_file" ]; then
    echo "Tracker file $child_tracker_file was NOT cleaned up on child process exit" >&2
    return 1
  fi

  # Child tracker file must be distinct from parent tracker file
  assert_eq "1" "$([ "$child_tracker_file" != "$parent_tracker" ] && echo 1 || echo 0)" \
    "Child tracker file must be isolated from parent tracker file"

  repo_after=$(make_temp_repo)

  # Parent tracker and repos created before and after child exit must still exist
  if [ ! -f "$_HARNESS_TEMP_TRACKER" ]; then
    echo "Parent tracker file $_HARNESS_TEMP_TRACKER was prematurely deleted by child process" >&2
    return 1
  fi
  if [ ! -d "$repo_before" ]; then
    echo "Parent repo_before $repo_before was prematurely deleted by child process" >&2
    return 1
  fi
  if [ ! -d "$repo_after" ]; then
    echo "Parent repo_after $repo_after was not created or was deleted" >&2
    return 1
  fi
}

test_master_runner_exit_codes_and_bash4_arithmetic() {
  local tmp_dir
  tmp_dir=$(make_temp_repo)
  mkdir -p "$tmp_dir/tests"
  cp "$REPO_ROOT/tests/run-all.sh" "$tmp_dir/tests/run-all.sh"
  cp "$REPO_ROOT/tests/test-helpers.sh" "$tmp_dir/tests/test-helpers.sh"
  chmod +x "$tmp_dir/tests/run-all.sh"

  # 1. Fail-closed guard when 0 test-*.sh suites exist
  local empty_out rc_empty=0
  empty_out=$(bash "$tmp_dir/tests/run-all.sh" 2>&1) || rc_empty=$?
  assert_eq "1" "$rc_empty" "Master runner must exit 1 when no test-*.sh suites exist"
  assert_contains "$empty_out" "No test suites found" "Master runner must emit clear message when no test suites exist"

  # 2. Alphabetical execution order (test-a.sh must execute before test-b.sh) & sort pipeline presence
  local order_file="$tmp_dir/order.txt"
  cat <<'EOF' > "$tmp_dir/tests/test-b.sh"
#!/usr/bin/env bash
printf 'b' >> "$ORDER_FILE"
EOF
  cat <<'EOF' > "$tmp_dir/tests/test-a.sh"
#!/usr/bin/env bash
printf 'a' >> "$ORDER_FILE"
EOF
  chmod +x "$tmp_dir/tests/test-b.sh" "$tmp_dir/tests/test-a.sh"

  local order_rc=0
  ORDER_FILE="$order_file" bash "$tmp_dir/tests/run-all.sh" >/dev/null 2>&1 || order_rc=$?
  assert_eq "0" "$order_rc" "Master runner must exit 0 when alphabetical suites pass"
  assert_eq "ab" "$(cat "$order_file")" "Master runner must execute test suites in alphabetical order"
  grep -q '| sort' "$REPO_ROOT/tests/run-all.sh" || { echo "tests/run-all.sh must sort discovered suites" >&2; return 1; }
  rm -f "$tmp_dir/tests/test-a.sh" "$tmp_dir/tests/test-b.sh" "$order_file"

  # 3. Pass/fail exit codes and summary counts
  cat <<'EOF' > "$tmp_dir/tests/test-pass.sh"
#!/usr/bin/env bash
exit 0
EOF
  chmod +x "$tmp_dir/tests/test-pass.sh"

  local pass_out rc_pass=0
  pass_out=$(bash "$tmp_dir/tests/run-all.sh" 2>&1) || rc_pass=$?
  assert_eq "0" "$rc_pass" "Master runner must exit 0 when all suites pass"
  assert_contains "$pass_out" "1 passed, 0 failed, 1 total" "Master runner must report 1 passed, 0 failed, 1 total"

  cat <<'EOF' > "$tmp_dir/tests/test-fail.sh"
#!/usr/bin/env bash
exit 1
EOF
  chmod +x "$tmp_dir/tests/test-fail.sh"

  local fail_out rc_fail=0
  fail_out=$(bash "$tmp_dir/tests/run-all.sh" 2>&1) || rc_fail=$?
  assert_eq "1" "$rc_fail" "Master runner must exit 1 when any suite fails"
  assert_contains "$fail_out" "1 passed, 1 failed, 2 total" "Master runner must report 1 passed, 1 failed, 2 total"

  # 4. run_tests() alphabetical sort verification (6 scrambled functions) & empty-pattern fail-closed check
  local helper_order_file="$tmp_dir/helper_order.txt"
  cat <<'EOF' > "$tmp_dir/helper-sort-test.sh"
#!/usr/bin/env bash
source "$HELPER_PATH"
test_m() { printf 'm' >> "$HELPER_ORDER_FILE"; }
test_z() { printf 'z' >> "$HELPER_ORDER_FILE"; }
test_b() { printf 'b' >> "$HELPER_ORDER_FILE"; }
test_y() { printf 'y' >> "$HELPER_ORDER_FILE"; }
test_a() { printf 'a' >> "$HELPER_ORDER_FILE"; }
test_c() { printf 'c' >> "$HELPER_ORDER_FILE"; }
run_tests "$@"
EOF
  chmod +x "$tmp_dir/helper-sort-test.sh"
  local helper_rc=0
  HELPER_PATH="$REPO_ROOT/tests/test-helpers.sh" HELPER_ORDER_FILE="$helper_order_file" bash "$tmp_dir/helper-sort-test.sh" >/dev/null 2>&1 || helper_rc=$?
  assert_eq "0" "$helper_rc" "run_tests() must exit 0 when sorted helper tests pass"
  assert_eq "abcmyz" "$(cat "$helper_order_file")" "run_tests() must execute scrambled test_* functions in alphabetical order"
  grep -q '| sort' "$REPO_ROOT/tests/test-helpers.sh" || { echo "tests/test-helpers.sh must sort discovered test functions" >&2; return 1; }

  local no_match_out no_match_rc=0
  no_match_out=$(HELPER_PATH="$REPO_ROOT/tests/test-helpers.sh" HELPER_ORDER_FILE="$helper_order_file" bash "$tmp_dir/helper-sort-test.sh" "test_nonexistent_" 2>&1) || no_match_rc=$?
  assert_eq "1" "$no_match_rc" "run_tests() must exit 1 when pattern matches 0 tests"
  assert_contains "$no_match_out" "No tests found matching pattern" "run_tests() must report missing test pattern"

  : > "$helper_order_file"
  local empty_pat_rc=0
  HELPER_PATH="$REPO_ROOT/tests/test-helpers.sh" HELPER_ORDER_FILE="$helper_order_file" bash "$tmp_dir/helper-sort-test.sh" "" >/dev/null 2>&1 || empty_pat_rc=$?
  assert_eq "0" "$empty_pat_rc" "run_tests '' must default to 'test_' pattern and exit 0"
  assert_eq "abcmyz" "$(cat "$helper_order_file")" "run_tests '' must execute all 6 scrambled test_* functions alphabetically"

  local inc_matches="" inc_rc=0
  inc_matches=$(grep -rnE '\(\([[:space:]]*((\+\+|--)[[:space:]]*[a-zA-Z_][a-zA-Z0-9_]*|[a-zA-Z_][a-zA-Z0-9_]*[[:space:]]*(\+\+|--))[[:space:]]*\)\)' "$REPO_ROOT/scripts" "$REPO_ROOT/tests") || inc_rc=$?
  [ "$inc_rc" -eq 0 ] || [ "$inc_rc" -eq 1 ] || { echo "grep arithmetic check failed with exit $inc_rc" >&2; return 1; }
  assert_eq "" "$inc_matches" "scripts/ and tests/ must not contain increment/decrement ((...)) arithmetic (unsafe under set -euo pipefail in Bash 4+)"
}

test_github_actions_ci_workflow_contract() {
  local wf_file="$REPO_ROOT/.github/workflows/test.yml"
  [ -f "$wf_file" ] || { echo "CI workflow missing: $wf_file" >&2; return 1; }

  python3 - "$wf_file" <<'PYEOF'
import re
import sys
from pathlib import Path

text = Path(sys.argv[1]).read_text(encoding="utf-8")
lines = text.splitlines()

assert "harness-doctor.sh" not in text, "CI workflow must NOT run harness-doctor.sh until Faz 4 tiering"
assert "self-hosted" not in text, "CI workflow must NOT route PR jobs to self-hosted runners"
assert not re.search(r"continue-on-error:\s*true", text), "CI workflow must not set continue-on-error: true"

# Exact top-level permissions allowlist (must equal {'contents': 'read'} and nowhere inside jobs)
perm_match = re.search(r"(?m)^permissions:\s*\n((?:  [a-zA-Z0-9_-]+:[^\n]*\n?)+)", text)
assert perm_match, "CI workflow must declare top-level 'permissions:' block"
perm_entries = [ln.strip() for ln in perm_match.group(1).splitlines() if ln.strip()]
assert perm_entries == ["contents: read"], f"CI top-level permissions must be strictly ['contents: read'], got {perm_entries}"

expected_checkout = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4"
sha_pin_re = re.compile(r"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+@[0-9a-f]{40}(\s+#.*)?$")
all_uses = re.findall(r"(?m)^\s*(?:-\s*)?uses:\s*(.+)$", text)
assert len(all_uses) == 2, f"Expected exactly 2 uses entries, got {all_uses}"
for u in all_uses:
    assert sha_pin_re.match(u.strip()), f"Workflow uses unpinned action reference: {u}"
    assert u.strip() == expected_checkout, f"Expected verified checkout pin {expected_checkout!r}, got {u.strip()!r}"

assert len(re.findall(r"(?m)^\s+persist-credentials:\s*false\s*$", text)) == 2, "Both checkout steps must set 'persist-credentials: false'"

on_match = re.search(r"(?m)^on:\s*\[([^\]]+)\]", text)
assert on_match, "CI workflow must declare top-level 'on: [...]'"
triggers = [t.strip() for t in on_match.group(1).split(",")]
assert set(triggers) == {"push", "pull_request"}, f"Expected exact triggers {{'push', 'pull_request'}}, got {triggers}"

# Parse top-level jobs under 'jobs:'
jobs: dict[str, list[str]] = {}
in_jobs = False
cur_job = ""
for line in lines:
    if re.match(r"^jobs:\s*$", line):
        in_jobs = True
        continue
    if in_jobs:
        if line and not line.startswith(" "):
            break
        m_job = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
        if m_job:
            cur_job = m_job.group(1)
            jobs[cur_job] = []
        elif cur_job:
            jobs[cur_job].append(line)

assert set(jobs.keys()) == {"lint", "test"}, f"Expected exact job set {{'lint', 'test'}}, got {set(jobs.keys())}"
for jname, jlines in jobs.items():
    jbody = "\n".join(jlines)
    assert not re.search(r"(?m)^    permissions:", jbody), f"Job '{jname}' must not override top-level permissions"
    assert not re.search(r"(?m)^    if:", jbody), f"Job '{jname}' must not gate execution with job-level if:"
    assert not re.search(r"(?m)^    needs:", jbody), f"Job '{jname}' must not declare job-level needs:"
    tm = re.search(r"(?m)^    timeout-minutes:\s*(\d+)\s*$", jbody)
    assert tm and 1 <= int(tm.group(1)) <= 60, f"Job '{jname}' timeout-minutes must be 1..60, got {tm.group(1) if tm else None}"

def parse_steps(job_lines: list[str]) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    in_steps = False
    for raw in job_lines:
        if re.match(r"^    steps:\s*$", raw):
            in_steps = True
            continue
        if in_steps and re.match(r"^    [a-zA-Z0-9_-]+:", raw):
            in_steps = False
        if not in_steps:
            continue
        if raw.startswith("      - "):
            if cur is not None:
                steps.append(cur)
            cur = {}
            rest = raw[8:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                cur[k.strip()] = v.strip()
        elif cur is not None and raw.startswith("        "):
            stripped = raw.strip()
            if ":" in stripped and not stripped.endswith(":"):
                k, v = stripped.split(":", 1)
                cur[k.strip()] = v.strip()
    if cur is not None:
        steps.append(cur)
    return steps

lint_text = "\n".join(jobs["lint"])
assert re.search(r"(?m)^    runs-on:\s*ubuntu-latest\s*$", lint_text), "lint job must run on ubuntu-latest"
assert "|| true" not in lint_text, "lint job must not suppress shellcheck failures with || true"
lint_steps = parse_steps(jobs["lint"])
for s in lint_steps:
    assert "if" not in s, f"lint step must not be conditionally disabled via if: ({s})"
    assert "continue-on-error" not in s, f"lint step must not set continue-on-error ({s})"
lint_checkout = [s for s in lint_steps if "uses" in s]
assert len(lint_checkout) == 1 and lint_checkout[0]["uses"] == expected_checkout
assert lint_checkout[0].get("persist-credentials") == "false", "lint checkout step must set persist-credentials: false"
assert any(
    s.get("run") == "shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh"
    for s in lint_steps
), "lint job must have step running exact shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh"

test_text = "\n".join(jobs["test"])
assert re.search(r"(?m)^    runs-on:\s*\$\{\{\s*matrix\.os\s*\}\}\s*$", test_text), "test job runs-on must use ${{ matrix.os }}"
assert re.search(r"(?m)^      fail-fast:\s*false\s*$", test_text), "test job strategy must set fail-fast: false"
os_match = re.search(r"(?m)^        os:\s*\[([^\]]+)\]", test_text)
assert os_match, "test job must define matrix os list"
matrix_oses = [o.strip() for o in os_match.group(1).split(",")]
assert set(matrix_oses) == {"macos-latest", "ubuntu-latest"}, f"test matrix.os must equal {{'macos-latest', 'ubuntu-latest'}}, got {matrix_oses}"
assert re.search(r'(?m)^      HARNESS_PERF_BUDGET_MS:\s*"?5000"?\s*$', test_text), "test job env must set HARNESS_PERF_BUDGET_MS: \"5000\""

test_steps = parse_steps(jobs["test"])
test_checkout = [s for s in test_steps if "uses" in s]
assert len(test_checkout) == 1 and test_checkout[0]["uses"] == expected_checkout
assert test_checkout[0].get("persist-credentials") == "false", "test checkout step must set persist-credentials: false"
assert any(
    s.get("if") == "runner.os == 'macOS'" and s.get("run") == "/bin/bash tests/run-all.sh"
    for s in test_steps
), "test job must have macOS step running exact '/bin/bash tests/run-all.sh'"
assert any(
    s.get("if") == "runner.os == 'Linux'" and s.get("run") == "bash tests/run-all.sh"
    for s in test_steps
), "test job must have Linux step running exact 'bash tests/run-all.sh'"
PYEOF
}

run_tests "$@"
