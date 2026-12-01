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

  # 3b. Interpreter propagation: /bin/bash run-all.sh must execute child suites via $BASH, not PATH bash
  local fake_bin_dir="$tmp_dir/fake-bin"
  mkdir -p "$fake_bin_dir"
  cat <<'EOF' > "$fake_bin_dir/bash"
#!/usr/bin/env bash
echo "WRONG_PATH_BASH_INVOKED" >&2
exit 99
EOF
  chmod +x "$fake_bin_dir/bash"
  local prop_out prop_rc=0
  prop_out=$(PATH="$fake_bin_dir:$PATH" /bin/bash "$tmp_dir/tests/run-all.sh" 2>&1) || prop_rc=$?
  assert_eq "0" "$prop_rc" "Master runner invoked via /bin/bash must propagate /bin/bash to child suites rather than PATH bash"
  assert_not_contains "$prop_out" "WRONG_PATH_BASH_INVOKED" "run-all.sh must not resolve child bash via PATH"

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

  # 5. run_tests() must surface SKIP: messages even when test exits 0
  cat <<'EOF' > "$tmp_dir/helper-skip-test.sh"
#!/usr/bin/env bash
source "$HELPER_PATH"
test_skip_surface() {
  echo "SKIP: root (uid 0) bypasses non-executable file mode check" >&2
  return 0
}
run_tests "$@"
EOF
  chmod +x "$tmp_dir/helper-skip-test.sh"
  local skip_surface_out skip_surface_rc=0
  skip_surface_out=$(HELPER_PATH="$REPO_ROOT/tests/test-helpers.sh" bash "$tmp_dir/helper-skip-test.sh" 2>&1) || skip_surface_rc=$?
  assert_eq "0" "$skip_surface_rc" "run_tests() must exit 0 when skipped test passes"
  assert_contains "$skip_surface_out" "SKIP: root (uid 0)" "run_tests() must surface SKIP: messages on passing runs"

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

def fail(msg: str) -> None:
    raise AssertionError(msg)

if "harness-doctor.sh" in text:
    fail("CI workflow must NOT run harness-doctor.sh until Faz 4 tiering")
if "self-hosted" in text:
    fail("CI workflow must NOT route PR jobs to self-hosted runners")
if "continue-on-error" in text:
    fail("CI workflow must not declare continue-on-error anywhere (raw or templated)")

def strip_comment(line: str) -> str:
    in_sq = False
    in_dq = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            if i == 0 or line[i - 1] != "\\":
                in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            if i == 0 or line[i - 1].isspace():
                return line[:i].rstrip()
        i += 1
    if in_sq or in_dq:
        fail(f"Unbalanced quote in YAML line: {line!r}")
    return line.rstrip()

def parse_scalar(val: str) -> object:
    v = val.strip()
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [parse_scalar(part) for part in inner.split(",")]
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        if len(v) < 2:
            fail(f"Malformed quoted YAML scalar: {val!r}")
        if v[0] == '"':
            return v[1:-1].replace('\\"', '"')
        return v[1:-1]
    if v == "true":
        return True
    if v == "false":
        return False
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    return v

raw_tokens: list[tuple[int, str]] = []
for raw_line in text.splitlines():
    cleaned = strip_comment(raw_line)
    if not cleaned.strip():
        continue
    indent = len(cleaned) - len(cleaned.lstrip(" "))
    raw_tokens.append((indent, cleaned.lstrip(" ")))

def parse_block(idx: int, min_indent: int) -> tuple[object, int]:
    if idx >= len(raw_tokens):
        return {}, idx
    first_indent, first_txt = raw_tokens[idx]
    if first_txt.startswith("- "):
        items: list[object] = []
        list_indent = first_indent
        while idx < len(raw_tokens):
            ind, txt = raw_tokens[idx]
            if ind < list_indent or (ind == list_indent and not txt.startswith("- ")):
                break
            if ind != list_indent:
                fail(f"Invalid list indentation at line: {txt!r}")
            rest = txt[2:].lstrip(" ")
            if ":" in rest and (rest.endswith(":") or ": " in rest):
                k, v = rest.split(":", 1)
                item_map: dict[str, object] = {}
                key = k.strip()
                if v.strip():
                    item_map[key] = parse_scalar(v)
                    idx += 1
                else:
                    sub, idx = parse_block(idx + 1, ind + 1)
                    item_map[key] = sub
                while idx < len(raw_tokens):
                    n_ind, n_txt = raw_tokens[idx]
                    if n_ind <= ind:
                        break
                    if n_txt.startswith("- ") or ":" not in n_txt:
                        fail(f"Malformed mapping inside list item: {n_txt!r}")
                    nk, nv = n_txt.split(":", 1)
                    nkey = nk.strip()
                    if nkey in item_map:
                        fail(f"Duplicate key {nkey!r} inside list item")
                    if nv.strip():
                        item_map[nkey] = parse_scalar(nv)
                        idx += 1
                    else:
                        sub, idx = parse_block(idx + 1, n_ind + 1)
                        item_map[nkey] = sub
                items.append(item_map)
            else:
                items.append(parse_scalar(rest))
                idx += 1
        return items, idx

    mapping: dict[str, object] = {}
    map_indent = first_indent
    while idx < len(raw_tokens):
        ind, txt = raw_tokens[idx]
        if ind < min_indent or ind < map_indent:
            break
        if ind != map_indent or txt.startswith("- ") or ":" not in txt:
            fail(f"Malformed mapping line at indent {ind}: {txt!r}")
        k, v = txt.split(":", 1)
        key = k.strip()
        if key in mapping:
            fail(f"Duplicate YAML mapping key: {key!r}")
        if v.strip():
            mapping[key] = parse_scalar(v)
            idx += 1
        else:
            sub, idx = parse_block(idx + 1, ind + 1)
            mapping[key] = sub
    return mapping, idx

data, end_idx = parse_block(0, 0)
if end_idx != len(raw_tokens) or not isinstance(data, dict):
    fail("Workflow YAML did not parse completely to a mapping")

triggers = data.get("on")
if not isinstance(triggers, list) or set(triggers) != {"push", "pull_request"} or len(triggers) != 2:
    fail(f"Expected exact triggers ['push', 'pull_request'], got {triggers!r}")

if data.get("permissions") != {"contents": "read"}:
    fail(f"Top-level permissions must equal {{'contents': 'read'}}, got {data.get('permissions')!r}")

jobs = data.get("jobs")
if not isinstance(jobs, dict) or set(jobs.keys()) != {"lint", "test"}:
    fail(f"Expected exact job set {{'lint', 'test'}}, got {list(jobs.keys()) if isinstance(jobs, dict) else jobs!r}")

expected_checkout = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
sha_pin_re = re.compile(r"^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+@[0-9a-f]{40}$")

def collect_uses(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        if "uses" in node:
            found.append(str(node["uses"]))
        for v in node.values():
            found.extend(collect_uses(v))
    elif isinstance(node, list):
        for item in node:
            found.extend(collect_uses(item))
    return found

all_uses = collect_uses(data)
if len(all_uses) != 2:
    fail(f"Expected exactly 2 uses entries across workflow, got {all_uses!r}")
for u in all_uses:
    if not sha_pin_re.match(u) or u != expected_checkout:
        fail(f"Every uses entry must match verified pin {expected_checkout!r}, got {u!r}")

for jname, jcfg in jobs.items():
    if not isinstance(jcfg, dict):
        fail(f"Job '{jname}' must be a mapping")
    for forbidden in ("permissions", "if", "needs", "continue-on-error"):
        if forbidden in jcfg:
            fail(f"Job '{jname}' must not declare '{forbidden}'")
    tm = jcfg.get("timeout-minutes")
    if type(tm) is not int or not (1 <= tm <= 60):
        fail(f"Job '{jname}' timeout-minutes must be integer 1..60, got {tm!r}")

lint_job = jobs["lint"]
if lint_job.get("runs-on") != "ubuntu-latest":
    fail(f"lint job must run on 'ubuntu-latest', got {lint_job.get('runs-on')!r}")
lint_steps = lint_job.get("steps") or []
for s in lint_steps:
    if "if" in s or "continue-on-error" in s:
        fail(f"lint step must not declare 'if' or 'continue-on-error': {s!r}")
    if "|| true" in str(s.get("run", "")):
        fail(f"lint step must not suppress failures with || true: {s!r}")
if lint_steps[0] != {"uses": expected_checkout, "with": {"persist-credentials": False}}:
    fail(f"lint checkout step mismatch: {lint_steps[0]!r}")
if not any(s.get("run") == "shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh" for s in lint_steps):
    fail("lint job must run exact 'shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh'")

test_job = jobs["test"]
if test_job.get("runs-on") != "${{ matrix.os }}":
    fail(f"test job runs-on must be '${{{{ matrix.os }}}}', got {test_job.get('runs-on')!r}")
expected_strategy = {"fail-fast": False, "matrix": {"os": ["macos-latest", "ubuntu-latest"]}}
if test_job.get("strategy") != expected_strategy:
    fail(f"test job strategy must equal {expected_strategy!r}, got {test_job.get('strategy')!r}")
if test_job.get("env") != {"HARNESS_PERF_BUDGET_MS": "5000"}:
    fail(f"test job env must equal {{'HARNESS_PERF_BUDGET_MS': '5000'}}, got {test_job.get('env')!r}")

test_steps = test_job.get("steps") or []
if test_steps[0] != {"uses": expected_checkout, "with": {"persist-credentials": False}}:
    fail(f"test checkout step mismatch: {test_steps[0]!r}")
if not any(s.get("if") == "runner.os == 'macOS'" and s.get("run") == "/bin/bash tests/run-all.sh" for s in test_steps):
    fail("test job must have macOS step running exact '/bin/bash tests/run-all.sh'")
if not any(s.get("if") == "runner.os == 'Linux'" and s.get("run") == "bash tests/run-all.sh" for s in test_steps):
    fail("test job must have Linux step running exact 'bash tests/run-all.sh'")
PYEOF
}

run_tests "$@"
