# Out-of-Scope Technical Debt Parking Lot

- Pre-existing `tests/test-sidecar-daemon.sh` sleep-based concurrency/TTL loops (`:649-659`, `:946`, `:962`, `:1874-1890`, `:2055-2062`) and non-discriminating iOS crash-watcher test (`:996-1021`) should be refactored to deterministic barriers and strict bundle-ID ordering assertions in a dedicated follow-up.
- Pre-existing `sidecars/harness-daemon/daemon.py` and `tests/test-helpers.sh` branches lacking mutation coverage (`envKeyPresent`, health-cache TTL/force invalidation, `git_head_changed`, exact `MAX_REQUEST_BYTES` boundary, assertion helper negative self-tests) should be covered in a dedicated daemon/test-framework hardening task.
- `scripts/lib/harness_core.py` (`_build_external_review_prompt`, line 5725) passes full touched filenames rather than scoping TDD audits strictly to `git diff <base>..HEAD` hunks; scope external TDD prompts to branch diff hunks in a follow-up.
