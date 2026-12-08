#!/usr/bin/env bash
# Alps AGY Harness - Mutation core tests (test-mutation-core.sh)
set -euo pipefail

source "$(dirname "${BASH_SOURCE[0]}")/test-helpers.sh"

MUT="$REPO_ROOT/scripts/lib/mutation"
FIX="$REPO_ROOT/tests/fixtures/mutation"

detect_id() { python3 "$MUT/detect.py" "$1" | jq -r '.id // "none"'; }

parse_fixture() { # parser fixture
  python3 - "$MUT" "$1" "$2" <<'P'
import sys, json
sys.path.insert(0, sys.argv[1])
import parsers
print(json.dumps(parsers.parse(sys.argv[2], open(sys.argv[3]).read())))
P
}

# Repo with main + feature commit changing src/a.ts (and a test file)
make_mut_repo() {
  local r; r="$(make_temp_repo)"
  (
    cd "$r"
    mkdir -p src
    echo 'export const a = 1;' > src/a.ts
    git add -A && git commit -qm init
    git checkout -qb feat
    echo 'export const a = 2;' > src/a.ts
    echo 'test' > src/a.test.ts
    git add -A && git commit -qm change
  )
  echo "$r"
}

write_override() { # repo fixture [check]
  local r="$1" fx="$2" chk="${3:-true}"
  mkdir -p "$r/.harness"
  jq -n --arg run "mkdir -p reports/mutation && cp $fx reports/mutation/mutation.json" --arg chk "$chk" \
    '{profile:"ts-stryker",check:$chk,run:$run}' > "$r/.harness/mutation.json"
}

test_detect_markers() {
  local d; d="$(make_temp_repo)"
  assert_eq "none" "$(detect_id "$d")" "empty workspace -> none"
  touch "$d/package.json"; assert_eq "ts-stryker" "$(detect_id "$d")"
  rm "$d/package.json"; touch "$d/App.csproj"; assert_eq "dotnet-stryker" "$(detect_id "$d")"
  rm "$d/App.csproj"; touch "$d/build.gradle.kts"; assert_eq "kotlin-pit" "$(detect_id "$d")"
  rm "$d/build.gradle.kts"; touch "$d/Package.swift"; assert_eq "swift-muter" "$(detect_id "$d")"
  rm "$d/Package.swift"; touch "$d/pyproject.toml"; assert_eq "python-mutmut" "$(detect_id "$d")"
  rm "$d/pyproject.toml"; touch "$d/setup.py"; assert_eq "python-mutmut" "$(detect_id "$d")"
  rm "$d/setup.py"; touch "$d/requirements.txt"; assert_eq "python-mutmut" "$(detect_id "$d")"
  rm "$d/requirements.txt"; touch "$d/go.mod"; assert_eq "go-mutesting" "$(detect_id "$d")"
  rm "$d/go.mod"; touch "$d/Cargo.toml"; assert_eq "rust-cargo-mutants" "$(detect_id "$d")"
}

test_detect_deterministic_order_all_seven() {
  local d; d="$(make_temp_repo)"
  touch "$d/Cargo.toml" "$d/go.mod" "$d/pyproject.toml"
  assert_eq "python-mutmut" "$(detect_id "$d")" "python beats go and rust"
  rm "$d/pyproject.toml"
  assert_eq "go-mutesting" "$(detect_id "$d")" "go beats rust"
  rm "$d/go.mod"
  assert_eq "rust-cargo-mutants" "$(detect_id "$d")" "rust matched"
}

test_detect_one_level_deep() {
  local d; d="$(make_temp_repo)"
  mkdir -p "$d/app"; touch "$d/app/App.sln"
  assert_eq "dotnet-stryker" "$(detect_id "$d")"
}

test_detect_override_precedence() {
  local d; d="$(make_temp_repo)"
  touch "$d/package.json"
  mkdir -p "$d/.harness"
  echo '{"profile":"swift-muter"}' > "$d/.harness/mutation.json"
  assert_eq "swift-muter" "$(detect_id "$d")" "override beats markers"
  echo '{"id":"mine","run":"x {changed_files}","report":"r.json","parser":"stryker"}' > "$d/.harness/mutation.json"
  assert_eq "mine" "$(detect_id "$d")" "custom full override"
}

test_parser_stryker() {
  local j; j="$(parse_fixture stryker "$FIX/stryker.json")"
  assert_json_field "$j" .score 75
  assert_json_field "$j" .killed 2
  assert_json_field "$j" .timeout 1
  assert_json_field "$j" '.survived[0].line' 9
  assert_json_field "$j" '.survived[0].file' src/a.ts
  assert_json_field "$j" '.survived[0].mutator' StringLiteral
  assert_json_field "$j" .mode tool
}

test_parser_pit() {
  local j; j="$(parse_fixture pit "$FIX/pit.xml")"
  assert_json_field "$j" .score 75
  assert_json_field "$j" '.survived[0].mutator' NegateConditionalsMutator
  assert_json_field "$j" '.survived[0].line' 8
  assert_json_field "$j" .tool pit
}

test_parser_muter() {
  local j; j="$(parse_fixture muter "$FIX/muter.json")"
  assert_json_field "$j" .score 50
  assert_json_field "$j" '.survived[0].mutator' RemoveSideEffects
  assert_json_field "$j" '.survived[0].line' 7
}

test_parser_mutmut() {
  local j; j="$(parse_fixture mutmut "$FIX/mutmut.json")"
  assert_json_field "$j" .score 75
  assert_json_field "$j" .killed 2
  assert_json_field "$j" .timeout 1
  assert_json_field "$j" '.survived[0].file' src/calc.py
  assert_json_field "$j" '.survived[0].line' 12
  assert_json_field "$j" '.survived[0].mutator' BooleanLiteral
  assert_json_field "$j" .tool mutmut
  assert_json_field "$j" .mode tool
}

test_parser_go_mutesting() {
  local j; j="$(parse_fixture go-mutesting "$FIX/go-mutesting.txt")"
  assert_json_field "$j" .score 75
  assert_json_field "$j" .killed 2
  assert_json_field "$j" .timeout 1
  assert_json_field "$j" '.survived[0].file' pkg/calc.go
  assert_json_field "$j" '.survived[0].line' 22
  assert_json_field "$j" '.survived[0].mutator' conditionals/negated
  assert_json_field "$j" .tool go-mutesting
  assert_json_field "$j" .mode tool
}

test_parser_cargo_mutants() {
  local j; j="$(parse_fixture cargo-mutants "$FIX/cargo-mutants.json")"
  assert_json_field "$j" .score 75
  assert_json_field "$j" .killed 2
  assert_json_field "$j" .timeout 1
  assert_json_field "$j" '.survived[0].file' src/lib.rs
  assert_json_field "$j" '.survived[0].line' 12
  assert_json_field "$j" '.survived[0].mutator' ConditionalBoundary
  assert_json_field "$j" .tool cargo-mutants
  assert_json_field "$j" .mode tool
}

test_parsers_malformed_never_crash() {
  local p j
  for p in stryker pit muter mutmut go-mutesting cargo-mutants; do
    j="$(parse_fixture "$p" "$FIX/malformed.json")"
    assert_contains "$j" '"error"' "$p must return error"
  done
  j="$(parse_fixture pit "$FIX/stryker.json")"
  assert_contains "$j" '"error"'
}

test_run_source_extensions_and_test_exclusions() {
  python3 - "$MUT" <<'P'
import sys
sys.path.insert(0, sys.argv[1])
import run
for ok in ("src/calc.py", "pkg/calc.go", "src/lib.rs"):
    assert run.is_source(ok), f"expected source: {ok}"
for bad in ("src/test_calc.py", "src/calc_test.py", "pkg/calc_test.go", "tests/integration.rs", "tests/helper.py"):
    assert not run.is_source(bad), f"expected test excluded: {bad}"
P
}

test_run_skips_without_profile() {
  local r; r="$(make_mut_repo)"
  local out rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main)" || rc=$?
  assert_eq 0 "$rc" "skip exits 0"
  assert_json_field "$out" .status skipped
  assert_json_field "$out" .mode skipped
  assert_contains "$out" "no mutation profile"
}

test_run_skips_on_missing_tool() {
  local r; r="$(make_mut_repo)"
  write_override "$r" "$FIX/stryker.json" "exit 1"
  local out rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main)" || rc=$?
  assert_eq 0 "$rc"
  assert_json_field "$out" .status skipped
  assert_contains "$out" "not installing"
  [ ! -e "$r/reports" ] || { echo "run must not have executed"; return 1; }
}

test_run_threshold_pass_and_fail() {
  local r; r="$(make_mut_repo)"
  write_override "$r" "$FIX/stryker.json"
  local out rc=0 jf="$r/out/result.json"
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main --threshold 70 --json-out "$jf")" || rc=$?
  assert_eq 0 "$rc"
  assert_json_field "$out" .status pass
  assert_json_field "$out" .score 75
  assert_json_field "$out" .threshold 70
  assert_json_field "$out" .mode tool
  assert_json_field "$out" '.survived | length' 1
  assert_json_field "$out" '.changedFiles | join(",")' src/a.ts "tests must be excluded"
  assert_json_field "$out" '.generatedAt | length > 0' true
  assert_json_field "$jf" .status pass "json-out written"
  rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main --threshold 80)" || rc=$?
  assert_eq 1 "$rc" "fail exits 1"
  assert_json_field "$out" .status fail
}

test_run_malformed_report() {
  local r; r="$(make_mut_repo)"
  write_override "$r" "$FIX/malformed.json"
  local out rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main)" || rc=$?
  assert_eq 2 "$rc"
  assert_json_field "$out" .status error
}

test_run_llm_fallback_needs_llm() {
  local r; r="$(make_mut_repo)"
  local out rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --base main --llm-fallback)" || rc=$?
  assert_eq 0 "$rc"
  assert_json_field "$out" .status needs_llm
  assert_json_field "$out" .mode llm
  assert_json_field "$out" '.instructions.changedFiles[0]' src/a.ts
  assert_json_field "$out" '.instructions.mutantCount' 5-10
}

test_run_llm_report_ingestion() {
  local r; r="$(make_mut_repo)"
  local out rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --llm-report "$FIX/llm-report.json" --threshold 70)" || rc=$?
  assert_eq 0 "$rc"
  assert_json_field "$out" .status pass
  assert_json_field "$out" .mode llm
  assert_json_field "$out" .score 75
  rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --llm-report "$FIX/llm-report.json" --threshold 75)" || rc=$?
  assert_eq 0 "$rc" "exact boundary score == threshold must pass"
  assert_json_field "$out" .status pass
  rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --llm-report "$FIX/llm-report.json" --threshold 90)" || rc=$?
  assert_eq 1 "$rc"
  assert_json_field "$out" .status fail
  printf '{"killed":0,"survived":[]}\n' > "$r/empty.json"
  rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --llm-report "$r/empty.json")" || rc=$?
  assert_eq 2 "$rc" "empty mutant report (total == 0) must return error"
  assert_json_field "$out" .status error
  rc=0
  out="$(python3 "$MUT/run.py" --workspace "$r" --llm-report "$FIX/malformed.json")" || rc=$?
  assert_eq 2 "$rc"
}

run_tests
