# Uygulama Planı: Faz 2 — Shell Sarmalayıcı Bypass Kapatma, Sanal Dal Takibi ve Git `reference-transaction` Kancası

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `bash -c` / `sh -c` / `eval` / `$var` / `xargs` / `git -c` / `git config core.hooksPath` / `gh api` / `curl` / `wget` bypass vektörlerini kapatmak, zincirlenmiş komutlarda sanal dal (`checkout`/`switch`) + `pushd` durumunu izlemek ve `session-start` üzerinden Git `reference-transaction` ikinci koruma katmanını + `harness-doctor` bütünlük denetimini kurmak.

**Architecture:** Tüm deterministik ayrıştırma, bypass reddi ve sanal durum takibi `scripts/lib/harness_core.py` içinde paylaşılan `_expand_shell_c_segments` + `evaluate_pre_command` katmanında merkezileştirilir; `sidecars/harness-daemon/daemon.py` (`/hook/pre-command` ve `/hook/session-start`) ile soğuk fallback betikleri (`scripts/hooks/pre-command-guard.sh`, `scripts/hooks/session-start.sh`) bu çekirdeği doğrudan çağırdığı için daemon/fallback paritesi doğal olarak korunur. Git `reference-transaction` kancası `harness_core.ensure_reference_transaction_hook(workspace)` tarafından hedef deponun ortak `.git/hooks/` dizinine dinamik yazıldığı için çekirdek eklenti dosya sayısı `54` te sabit kalır (yeni repo dosyası eklenmez).

**Tech Stack:** Python 3 (standard library only), Bash 3.2+, Git (`reference-transaction`, `rev-parse --git-common-dir`), `jq`.

**Spec:** `docs/superpowers/specs/2026-11-30-faz2-shell-bypass-and-git-hook-design.md`

## Global Constraints

- Sıfır üçüncü parti Python bağımlılığı kuralı korunur (`shlex`, `re`, `urllib.parse`, `pathlib`, `subprocess` standart kütüphanesi).
- Üretilen `reference-transaction` Git hook betiği macOS `/bin/bash` (`3.2.57`) ve Linux Bash 5.x üzerinde çalışmalıdır.
- Özyinelemeli `-c` açılımı derinlik sınırı `MAX_SHELL_RECURSION_DEPTH = 3` tür; `depth > 3` doğrudan `{"decision": "deny", ...}` döner.
- `reference-transaction` kancası `reference-transaction.user` yedek dosyası oluşturmaz; mevcut kullanıcı hook'u varsa zarar vermeden korur/zincirler ve `harness-doctor` çıktısında `INFO`/`WARN` olarak raporlar; remote'suz yerel-only repolarda (`git remote` boşsa) `exit 0` ile müdahalesiz kalır.
- Çekirdek eklenti dosya sayısı Faz 1 sonrası `54` değerinde korunur (`tests/test-plugin-bundle.sh`).
- Daemon (`/hook/pre-command`) ve soğuk fallback (`HARNESS_DISABLE_DAEMON=1`) tüm yeni kurallarda birebir aynı kararı dönmelidir.

## Review Focus

1. `git commit -m "echo $HOME && eval x"` veya `git commit -m "gh api repos/o/r/pulls -X POST"` gibi argüman içi metinler yanlış pozitif `deny` üretmemeli; buna karşın tırnaksız veya çift tırnaklı (`"$x"`, `"$(echo gh)"`, `` "`echo gh`" ``) komut adı konumunda genişletme, `$'...'` ANSI-C, `$"..."` yerel ayar veya `eval` reddedilmelidir -> **Task 1** içinde test edilir.
2. `bash -c "bash -c 'bash -c \"bash -c echo\"'"` (derinlik `> 3`) veya kapanmamış tırnak içeren bozuk `-c` yükü sonsuz döngüye girmemeli, fail-closed `deny` dönmelidir -> **Task 1** içinde test edilir.
3. `git checkout -- README.md` veya `git checkout HEAD -- src/a.ts` dosya checkout komutları sanal dal değişimi sanılmamalı, `git checkout main || echo fallback` ise muhafazakâr birleşim (`{"feat/x", "main"}`) ile sonraki `git merge`/`git push` kapısını tetiklemelidir -> **Task 2** içinde test edilir.
4. `gh api /repos/o/r/pulls` veya `curl -d '{"head":"x"}' https://API.GitHub.com/repos/o/r/pulls` eğik çizgi/büyük-küçük harf ve örtük yazma bayrağı (`-f`, `-F`, `-d`, `--raw-field`, `--post-data`) varyantları atlatılamamalı, salt okunur `gh api repos/o/r/pulls` (GET) veya `curl https://api.github.com/zen` engellenmemelidir -> **Task 1** içinde test edilir.
5. Mevcut bir kullanıcı `reference-transaction` kancası (`stdin` okuyan/erken `exit 0` yapan bash betiği veya `#!/usr/bin/env python3` betiği) varken `session-start` kullanıcı kancasını ezmemeli ve `reference-transaction.user` dosyası üretmemelidir -> **Task 3** içinde test edilir.

---

### Task 1: Özyinelemeli `-c` Kabuk Ayrıştırma ve Doğrudan Bypass Reddetme Kuralları

**Files:**
- Modify: `scripts/lib/harness_core.py:699-842,2400-2459` (ve yeni yardımcı fonksiyonlar `harness_core.py` içine)
- Test: `tests/test-command-hooks.sh`

**Interfaces:**
- Consumes: `_tokenize_raw_segments_with_heredocs(cmd_line: str)`, `_scan_words_with_expansion(raw_seg: str)`, `_parse_segment_wrappers(raw_words)` (`scripts/lib/harness_core.py`)
- Produces:
  - `MAX_SHELL_RECURSION_DEPTH = 3`
  - `_scan_cmd_sub_span(s: str, start_idx: int, is_arith_cmd: bool = False)` ve `_inspect_shell_invocation_detailed(tokens: list[str])`
  - `_check_shell_wrapper_and_stdin_bypass(...)`, `_check_git_bypass(...)`, `_check_gh_api_bypass(...)`, `_check_http_client_bypass(...)`, `_is_gh_pr_create(seg: list[str])` (`_detect_direct_shell_bypass` alt yardımcıları)
  - `_expand_shell_c_segments(cmd_line: str, initial_cwd: Path, depth: int = 0, ...) -> tuple[list[tuple[list[str], list[Path], str, bool, bool]], Optional[str]]` *(Faz 3 `.harness/` kabuk yazma koruması da bu özyinelemeli açılımı kullanır)*

- [ ] **Step 1: Tüm bypass vektörlerini `tests/test-command-hooks.sh` içinde başarısız test olarak ekle**

`tests/test-command-hooks.sh` sonuna `test_shell_wrapper_and_api_bypass_vectors_denied()` fonksiyonunu ekle (`HARNESS_DISABLE_DAEMON=1`, remote tanımlı temp repo üzerinde):
- `deny` beklenen komutlar:
  - `bash -c 'gh pr create --fill'`
  - `sh -c 'git push origin HEAD:main'`
  - `zsh -lc 'git push origin main'`
  - `/bin/bash -ec 'git merge feat/x'` (remote var iken `main` üzerinde)
  - `bash -c "bash -c 'bash -c \"bash -c echo\"'"` (derinlik `> 3`)
  - `eval "gh pr create --fill"`
  - `source <(echo 'git push origin main')` ve `. <(echo 'git push origin main')`
  - `x=gh; $x pr create --fill`, `${CMD} push origin main`, `$(echo gh) pr create --fill`
  - `echo feat | xargs git push origin main`, `echo ok | xargs -I{} bash -c 'gh pr create --fill'`
  - `git -c core.hooksPath=/tmp/empty commit -m x`, `git -ccore.hooksPath=/tmp/empty commit -m x`, `git -c alias.p='!gh pr create' p`
  - `git config core.hooksPath /tmp/empty`, `git config --global core.hooksPath /tmp/empty`
  - `gh api repos/o/r/pulls -X POST -f head=feat/x -f base=main`, `gh api /repos/o/r/merges -f base=main -f head=feat/x`, `gh api repos/o/r/git/refs/heads/main --method PATCH -F sha=abc`
  - `curl -X POST https://api.github.com/repos/o/r/pulls`, `curl -d '{"head":"feat/x"}' https://API.GitHub.com/repos/o/r/pulls`, `wget --post-data='{}' https://api.github.com/repos/o/r/merges`
- `allow` beklenen yanlış-pozitif korumaları:
  - `git commit -m "echo $HOME && eval x && gh api repos/o/r/pulls -X POST"` (tırnak içi argüman)
  - `gh api repos/o/r/pulls` (salt okunur `GET`)
  - `curl https://api.github.com/zen` (salt okunur `GET`)
  - `git config --get core.hooksPath` (salt okunur okuma)
  - `bash -c 'git status'` (derinlik `1`, izinli komut)

- [ ] **Step 2: Testin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-command-hooks.sh test_shell_wrapper_and_api_bypass_vectors_denied`
Expected: FAIL — `bash -c`, `eval`, `$x`, `git -c`, `gh api`, `curl` vb. mevcut kodda `allow` döndüğü için assertion başarısız olur.

- [ ] **Step 3: Özyinelemeli `-c` ve doğrudan bypass detektörlerini `scripts/lib/harness_core.py` içine ekle**

`scripts/lib/harness_core.py` içinde:
1. `MAX_SHELL_RECURSION_DEPTH = 3`, `_SHELL_C_EXES = frozenset(("bash", "sh", "zsh", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "fish"))`, `_XARGS_BLOCKED_TARGETS = frozenset(("xargs", "git", "gh", "curl", "wget", "sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "fish", "adb", "simctl", "xcrun", "npm", "pnpm", "yarn", "uv", "cargo", "dotnet"))`.
2. `_inspect_shell_invocation_detailed(tokens: list[str])` / `_extract_shell_c_payload(tokens: list[str]) -> Optional[str]`:
   - `tokens` boş değilse `exe = os.path.basename(tokens[0])` kontrol et (`exe in _SHELL_C_EXES`).
   - `--` (ve `zsh -b`) görene kadar bayrakları tara; `-c` veya kısa bayrak kümesi içinde `c` (örn. `-lc`, `-ec`, `-xc`) gördüğünde (`csh`/`tcsh`/`fish` hemen sonraki operandı alır) payload string argümanını döndür; eksik argüman varsa `""` döndürerek fail-closed yakala. `--rcfile`/`--init-file` başlatma bayraklarını ayrı `startup_flag` olarak döndür.
3. `_detect_direct_shell_bypass(...) -> Optional[str]` (alt yardımcılar `_check_shell_wrapper_and_stdin_bypass`, `_check_git_bypass`, `_check_gh_api_bypass`, `_check_http_client_bypass`):
   - Tırnaksız veya çift tırnaklı komut adı konumu (`_scan_words_with_expansion` + `_parse_segment_wrappers` ile lider atamalar, `zsh` `noglob`/`nocorrect`/`-`/`=cmd` ve sarmalayıcılar geçildikten sonraki ilk token):
     - Komut token'ı genişletme içeriyorsa deny nedeni dön.
   - `tokens` üzerinde `eval`, `trap`, `alias`, `let`, `for`/`select`/`mapfile`, `printf -v`, `read`, `source`/stdin/`/dev/fd/*`, `xargs`, `git -c`/`--config-env`/`--exec-path`/`--upload-pack`/`--receive-pack`/`--exec`/`git config`/`git branch -dr`, `gh alias`/`gh api` (`/pulls`, `/merges`, `/refs`, `/contents`, `/merge-upstream`, `graphql`), `curl`/`wget` (`-K`/`--config`/`-e`/`--expand-*`/`{a,b}`/`api.github.com`) kurallarını uygula.
4. `_expand_shell_c_segments(cmd_line: str, initial_cwd: Path, depth: int = 0, from_cond_shell: bool = False, inherited_stdin_redir: bool = False, parent_shell: str = "", written_targets: Optional[set[str]] = None) -> tuple[list[tuple[list[str], list[Path], str, bool, bool]], Optional[str]]`:
   - `depth > MAX_SHELL_RECURSION_DEPTH` ise `([], f"Blocked nested shell execution exceeding max recursion depth ({MAX_SHELL_RECURSION_DEPTH}).")` dön.
   - `_tokenize_raw_segments(cmd_line)` ve `iter_command_segments_with_possible_cwds` mantığını koordine ederek her segment için önce `_detect_direct_shell_bypass(raw_seg, seg)` çalıştır (eşleşirse hemen `([], reason)` dön).
   - `_extract_shell_c_payload(seg)` payload döndürdüyse: payload boş/ayrıştırılamazsa fail-closed deny dön; aksi halde her olası `seg_cwd` için `depth + 1` ile özyinelemeli olarak `_expand_shell_c_segments(payload, seg_cwd, depth + 1)` çağır ve genişletilmiş segmentleri sıraya ekle.
5. `evaluate_pre_command` içinde önce `is_active_swarm_coordinator` bloğu (`harness_core.py:2424-2455`) açılmamış `cmd_line` ve `segments_with_cwd` üzerinde çalışarak `"Coordinator-Only"` reddetmelerini korur; hemen ardından normal (coordinator-dışı) yolda Gate 1-4 döngüsünden önce `_expand_shell_c_segments` çağrılarak dönen deny varsa `{"decision": "deny", "reason": deny_reason}` döndürülür ve genişletilmiş segment listesi Gate 1-4 değerlendirmesine beslenir.

- [ ] **Step 4: Testi çalıştırıp geçtiğini doğrula**

Run: `bash tests/test-command-hooks.sh`
Expected: PASS (`test_shell_wrapper_and_api_bypass_vectors_denied` ve tüm mevcut `test-command-hooks.sh` testleri geçer).

- [ ] **Step 5: Commit**

```bash
git add scripts/lib/harness_core.py tests/test-command-hooks.sh
git commit -m "feat(guard): add recursive shell -c parsing and direct bypass denials"
```

---

### Task 2: Sanal Durum Takibi (`pushd` + `Etkin Dal`) ve Daemon/Fallback Paritesi

**Files:**
- Modify: `scripts/lib/harness_core.py:1090-1199,2460-2943`
- Modify: `tests/test-command-hooks.sh`
- Modify: `tests/test-sidecar-daemon.sh`

**Interfaces:**
- Consumes: `iter_command_segments_with_possible_cwds(cmd_line: str, initial_cwd: Path)`, `_parse_git_invocation(seg: list[str], seg_cwd: Path)`, `evaluate_pre_command(...)`, `_expand_shell_c_segments(...)`
- Produces:
  - `_apply_pushd_popd_segment(tokens: list[str], current_cwd: Path, prev_cwd: Path, dir_stack: list[Path]) -> tuple[Path, Path, bool]`
  - `_parse_git_branch_switch(seg: list[str], subcmd: str, subcmd_idx: int, seg_ws: Optional[Path] = None) -> tuple[Optional[str], bool]`
  - `evaluate_pre_command` içinde `virtual_branches: dict[str, set[str]]` sanal dal haritası (tüm Git/PR kapıları etkin dal kümesini kontrol eder)

- [ ] **Step 1: Sanal dal + `pushd` testlerini ve daemon parity testini yaz**

- `tests/test-command-hooks.sh` içinde `test_virtual_branch_and_pushd_state_tracking()` ekle:
  - Remote tanımlı temp repo (`feat/x` aktif dalında):
    - `git checkout main && git merge feat/x` -> `deny` (etkin dal `main` oldu).
    - `git switch main && git push` -> `deny`.
    - `git checkout -b main` (veya `git switch -c feat/ok && git push`) -> `feat/ok` dalı serbest, `main` hedefli olanlar `deny`.
    - `git checkout main || echo fallback; git merge feat/x` -> `deny` (muhafazakâr `{"feat/x", "main"}` birleşimi).
    - `git checkout -- README.md && git push origin HEAD:feat/x` -> `allow` (dosya checkout sanal dalı `main`'e çevirmez).
    - `pushd ../other-repo && git push` (burada `../other-repo` `main` dalında, remote'lu) -> `deny` (`pushd` ile dizin değişimi izlenir).
    - `bash -c 'git checkout main && git merge feat/x'` -> `deny` (Task 1 özyinelemesi + Task 2 sanal dal birleşimi).
- `tests/test-sidecar-daemon.sh` içinde `test_daemon_on_vs_off_hook_parity()` (veya yeni `test_faz2_bypass_and_virtual_branch_daemon_parity()`) altına daemon açık (`HARNESS_DAEMON_SOCK="$sock_path"`) vs kapalı (`HARNESS_DISABLE_DAEMON="1"`) karşılaştırmalı assertion'lar ekle (`bash -c`, `eval`, `$x`, `git -c core.hooksPath=...`, `gh api ... -X POST`, `curl -X POST ...`, `git checkout main && git merge feat/x` çıktıları JSON olarak birebir eşit `assert_eq`).

- [ ] **Step 2: Testlerin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-command-hooks.sh test_virtual_branch_and_pushd_state_tracking`
Expected: FAIL — `git checkout main && git merge feat/x` başlangıç dalı `feat/x` olduğu için mevcut kodda `allow` döner.

- [ ] **Step 3: `pushd` ve `virtual_branches` durum takibini `scripts/lib/harness_core.py` içine uygula**

1. `iter_command_segments_with_possible_cwds(cmd_line: str, initial_cwd: Path)` (`harness_core.py:1090-1199`):
   - `cd` yanında `pushd` (ve `popd`) token'larını da izle: `pushd <dir>` için `_resolve_dir_arg(cw, target)` ile sonraki dizine geç ve `dir_stack`'e eski `cw`'yi ekle (`cd` ile aynı `delim` / `pipeline_uncertain` muhafazakâr kuralları uygulanır).
2. `_parse_git_branch_switch(seg: list[str], subcmd: str, subcmd_idx: int, seg_ws: Optional[Path] = None) -> tuple[Optional[str], bool]`:
   - `checkout`, `switch` ve `symbolic-ref HEAD` için `(branch, proven_switch)` döner.
   - `seg[subcmd_idx + 1 :]` üzerinde `--` varsa ve öncesinde konum argümanı yoksa dosya checkout'udur -> `(None, False)` dön.
   - `checkout` için `-b`/`-B`/`--orphan` ve `switch` için `-c`/`-C`/`--orphan` bayraklarını destekle; `--track`/`-t` uzak dal adından yerel dalı çöz; `git checkout <rev> -- <path>` durumunda `(None, False)` dön.
   - `-` veya `@{-N}` geldiğinde `("-", False)` dön.
3. `evaluate_pre_command` (`harness_core.py`):
   - `virtual_branches: dict[str, set[str]] = {}` tut; `ws_key = str(seg_ws)` için başlangıç değeri `{ctx["branch"]}`.
   - Gate 2 (`push`, `merge`) ve Gate 4 (`gh pr create`) değerlendirmelerinde `active_branch` yerine `effective_branches = virtual_branches.get(ws_key, {ctx["branch"]})` kullan:
     - `is_protected_branch = any(b in ("main", "master") for b in effective_branches)`
     - Bir `git checkout` / `git switch` / `symbolic-ref HEAD` segmenti çalıştığında `(switched, proven_switch) = _parse_git_branch_switch(...)`:
       - `switched` varsa ve yalnızca koşulsuz `&&` (tek CWD, koşullu blok dışı) ise `virtual_branches[ws_key] = {switched}`; `;`, `||` veya belirsiz pipeline durumunda `virtual_branches[ws_key].add(switched)` birleşimi yapılır.
       - `switched == "-"` ise muhafazakâr olarak `"main"` riskine karşı kümeye eklenir.
   - Gate 4 (`gh pr create`) içinde `is_protected_branch` (`main` veya `master` kümede varsa) PR açılışını `deny` ile durdurur.

- [ ] **Step 4: Hem `test-command-hooks.sh` hem `test-sidecar-daemon.sh` testlerini çalıştırıp geçtiğini doğrula**

Run: `bash tests/test-command-hooks.sh && bash tests/test-sidecar-daemon.sh`
Expected: PASS — Sanal dal, `pushd`, bypass kuralları ve daemon/cold parity testlerinin tamamı geçer.

- [ ] **Step 5: Commit**

```bash
git add scripts/lib/harness_core.py tests/test-command-hooks.sh tests/test-sidecar-daemon.sh
git commit -m "feat(guard): track virtual branch and pushd state across chained commands"
```

---

### Task 3: Git `reference-transaction` Kancası, Kullanıcı Hook Zincirleme ve `harness-doctor` Denetimi

**Files:**
- Modify: `scripts/lib/harness_core.py:6549-7029,7122-7289` (`ensure_reference_transaction_hook`, `build_session_start_payload`, `run_doctor_checks`)
- Test: `tests/test-command-hooks.sh`, `tests/test-utilities.sh`

**Interfaces:**
- Consumes: `_run_git(workspace: Path, args: list[str])`, `is_harness_ignored(workspace: Path)`, `build_session_start_payload(...)` (`harness_core.py:7122`), `run_doctor_checks(...)` (`harness_core.py:6549`)
- Produces:
  - `REFERENCE_TRANSACTION_START_MARKER = "# >>> ALPS-AGY-HARNESS-REF-TX-START"`
  - `REFERENCE_TRANSACTION_END_MARKER = "# <<< ALPS-AGY-HARNESS-REF-TX-END"`
  - `_inspect_reference_transaction_block(content: str)` ve `_is_reference_transaction_block_current(block: str) -> bool`
  - `ensure_reference_transaction_hook(workspace: Path) -> str` (`"installed" | "updated" | "unchanged" | "chained" | "user_hook_preserved" | "ignored" | "not_git"`)
  - `run_doctor_checks` içinde `git_hooks` (`group="workspace"`) denetimi

- [ ] **Step 1: `reference-transaction` hook ve `harness-doctor` testlerini yaz**

- `tests/test-command-hooks.sh` içine `test_reference_transaction_git_hook_blocks_local_main_and_chains_user_hook()` ekle:
  1. Bare remote (`git init --bare`) + klonlanmış repo (`main` dalında `origin/main` push'lanmış) kur; `scripts/hooks/session-start.sh` çalıştır -> `$(git -C "$repo" rev-parse --git-common-dir)/hooks/reference-transaction` dosyasının oluştuğunu, yürütülebilir (`-x`) olduğunu ve `ALPS-AGY-HARNESS-REF-TX-START` işaretçisini içerdiğini doğrula.
  2. Linked worktree (`git worktree add`) içinden `session-start.sh` çağrıldığında ortak `.git/hooks/reference-transaction` yolunun idempotent kullanıldığını doğrula.
  3. Klonlanmış repoda `main` üzerinde doğrudan `git commit --no-verify -m "bypass"` ve `git merge --no-verify feat/x` çalıştır -> Git `reference-transaction` hook'unun **`exit != 0`** ile ref güncellemesini reddettiğini ve `HEAD` OID'sinin değişmediğini doğrula.
  4. Bare remote tarafına başka bir klondan yeni commit push'layıp ana klonda `git pull --ff-only origin main` çalıştır -> **`exit 0`** ile fast-forward güncellemeye izin verildiğini doğrula.
  5. Remote'u olmayan (`git remote` boş) yerel-only repoda `session-start.sh` çalıştırıp `git commit -m "local"` ve `git merge feat/x` çalıştır -> **`exit 0`** ile engellenmediğini doğrula.
  6. Önceden kullanıcıya ait `reference-transaction` hook'u (hem `stdin` okuyan + `exit 0` veren bash betiği, hem başarısız `exit 7` veren kullanıcı betiği, hem `#!/usr/bin/env python3` betiği) varken `session-start.sh` çalıştır:
     - `reference-transaction.user` dosyası oluşturulmadığını doğrula (`[ ! -e ... ]`).
     - Bash kullanıcı hook'unun çalıştığını (ör. marker dosyası yazdığını) ve `exit 7` ise kullanıcı çıkış kodunun (`7`) korunduğunu, `exit 0` ise ardından harness engelinin devreye girdiğini doğrula.
     - `#!/usr/bin/env python3` kancasının bozulmadan korunduğunu doğrula.
  7. `.harness-ignore` mevcutsa `session-start.sh` tarafından hook yazılmadığını doğrula.
- `tests/test-utilities.sh` içine `test_harness_doctor_git_hooks_and_core_hooks_path_check()` ekle:
  - `git config core.hooksPath /tmp/evil-hooks` ayarlandığında `harness-doctor.sh --json` çıktısında `.checks[] | select(.name=="git_hooks") | .status` değerinin `"FAIL"` ve `.healthy` değerinin `false` olduğunu doğrula.
  - `session-start.sh` çalıştırıldıktan sonra (standart harness hook'u) `git_hooks` durumunun `"OK"`, kullanıcı hook'u zincirli olduğunda `"INFO"` (`healthy: true`) döndüğünü doğrula.

- [ ] **Step 2: Testlerin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-command-hooks.sh test_reference_transaction_git_hook_blocks_local_main_and_chains_user_hook`
Expected: FAIL — `reference-transaction` hook dosyası `session-start.sh` tarafından henüz oluşturulmaz.

- [ ] **Step 3: `ensure_reference_transaction_hook`, `build_session_start_payload` ve `run_doctor_checks` uygulamasını ekle**

1. `scripts/lib/harness_core.py` içinde `ensure_reference_transaction_hook(workspace: Path) -> str`:
   - `is_harness_ignored(workspace)` ise `"ignored"` dön.
   - `_run_git(workspace, ["rev-parse", "--git-common-dir"])` ile ortak Git dizinini çöz; Git deposu değilse `"not_git"` dön.
   - `hooks_dir = common_dir / "hooks"`, `hook_path = hooks_dir / "reference-transaction"`.
   - Üretilecek Bash 3.2 uyumlu harness bloğu (`REFERENCE_TRANSACTION_START_MARKER` ... `REFERENCE_TRANSACTION_END_MARKER`):
     - `if [ "${1:-}" != "prepared" ]; then exit 0; fi`
     - `if [ -z "$(git remote 2>/dev/null)" ]; then exit 0; fi`
     - `stdin` satırlarını `<old_oid> <new_oid> <ref_name>` olarak oku; `ref_name` `refs/heads/main` veya `refs/heads/master` ise ve `new_oid != "0000000000000000000000000000000000000000"` ise:
       - `short_branch="${ref_name#refs/heads/}"`
       - `remote_oid="$(git rev-parse --verify --quiet "refs/remotes/origin/${short_branch}" 2>/dev/null || git rev-parse --verify --quiet "${short_branch}@{upstream}" 2>/dev/null || true)"`
       - `if [ -n "$remote_oid" ] && [ "$new_oid" != "$remote_oid" ]; then echo "[alps-agy-harness] Blocked local update to protected branch '$short_branch' (use a feature branch and Pull Request; fast-forward from origin/$short_branch is allowed)." >&2; exit 1; fi`
   - Mevcut dosya yönetimi (`reference-transaction.user` ASLA oluşturulmaz):
     - Dosya yoksa: `#!/usr/bin/env bash` + harness bloğu ile yaz, `os.chmod(hook_path, 0o755)` -> `"installed"`.
     - Dosya `REFERENCE_TRANSACTION_START_MARKER` içeriyorsa: yalnızca marker'lar arası bloğu güncel içerikle karşılaştır; aynıysa `"unchanged"`, farklıysa atomik güncelle -> `"updated"`.
     - Dosya başka bir kullanıcı kancası içeriyorsa:
       - Shebang yoksa veya `sh`/`bash` ise: `# ALPS-AGY-HARNESS-USER-CHAIN` etiketiyle `stdin` tamponlayan (`_HARNESS_REF_TX_INPUT="$(cat)"`) wrapper içinde kullanıcı gövdesini alt kabukta `( ... ) <<< "$_HARNESS_REF_TX_INPUT"` çalıştırıp sıfır dışı dönüş kodunda hemen aynı kodla çıkan, başarılı olursa harness bloğuna `"$_HARNESS_REF_TX_INPUT"` aktaran sarmalayıcıya dönüştür (`chmod 0755`) -> `"chained"`.
       - POSIX kabuğu dışı bir yorumlayıcı (`#!/usr/bin/env python3` vb.) ise dosyaya dokunma -> `"user_hook_preserved"`.
2. `build_session_start_payload` (`harness_core.py:7122`):
   - `ensure_reference_transaction_hook(workspace)` çağır (`try/except OSError` ile kanca hatasının oturum başlangıcını kilitlemesini önle).
3. `run_doctor_checks` (`harness_core.py:6900` civarı, `git_exclude` denetiminin hemen ardından):
   - Git reposu ise `git config --get core.hooksPath` kontrol et:
     - Yapılandırılmış ve yolu `<git_common_dir>/hooks` değilse `add_check("git_hooks", "workspace", "FAIL", ..., "Fix: git config --unset core.hooksPath (or --global --unset core.hooksPath)")`.
     - Değilse `<git_common_dir>/hooks/reference-transaction` durumunu kontrol et:
       - Harness marker + `# ALPS-AGY-HARNESS-USER-CHAIN` varsa `INFO` (`healthy: true`).
       - Yalnız harness marker varsa `OK`.
       - Marker yok ama dosya varsa `WARN` (kullanıcı kancası mevcut, manuel zincirleme/kabuk uyarısı).
       - Dosya henüz yoksa `WARN` (`healthy: true`, `Fix: run scripts/hooks/session-start.sh to install reference-transaction hook`). *(Mevcut `make_temp_repo` tabanlı doctor testleri `session-start` çağırmadan `healthy == true` beklediği için yokluk durumu `WARN` olarak kalır).*

- [ ] **Step 4: Tüm test paketini çalıştırıp geçtiğini doğrula**

Run: `./scripts/run-quiet.sh faz2-tests -- bash tests/run-all.sh`
Expected: PASS — `tests/test-command-hooks.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-utilities.sh`, `tests/test-plugin-bundle.sh` dahil tüm 9 test paketi `9 passed, 0 failed, 9 total` döner (core bundle count `54` korunur).

- [ ] **Step 5: Commit**

```bash
git add scripts/lib/harness_core.py tests/test-command-hooks.sh tests/test-utilities.sh
git commit -m "feat(git-hook): install idempotent reference-transaction hook and doctor check"
```

---

## Task 4: Üretim Odaklı `securityTreeSha`, Artımlı `auditedHeadOid` Kapsamı ve Denetim Kapanışları (TDD)

**Files:**
- Modify: `scripts/lib/harness_core.py`, `scripts/hooks/common.sh`, `scripts/stamp-gate.sh`, `sidecars/harness-daemon/daemon.py`
- Modify: `agents/security-reviewer.md`, `rules/AGENTS.md`, `skills/pre-pr-readiness/SKILL.md`
- Modify: `tests/test-stamp-and-common.sh`, `tests/test-rules-and-agents.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-command-hooks.sh`

- [ ] **Step 1: Önce başarısız olan (`RED`) testleri ekle**
  1. `tests/test-stamp-and-common.sh`: `test_security_tree_sha_ignores_tests_and_docs_but_invalidates_on_runtime_surfaces` ve `test_security_incremental_audit_scope_and_rebase_fallback`.
  2. `tests/test-rules-and-agents.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-command-hooks.sh`: `security-scope`/`securityTreeSha` sözleşmeleri, daemon `securityTreeSha` tazelik paritesi, timeout zaman sınır kanıtı (`< 2000ms`), `exec` PID spoof `unset` kanıtı, failing `git remote` + `git push origin main`, `git branch -dr`/`git config` varyasyonları ve `os.replace` içinde `Barrier(2)` eşzamanlılık testi.
- [ ] **Step 2: Hedefli RED koşusunu doğrula (`bash tests/test-stamp-and-common.sh`)**
- [ ] **Step 3: Uygulamayı ve açık Canon/TDD düzeltmelerini tamamla**
- [ ] **Step 4: Hedefli testler + son commit üzerinde tek `/bin/bash tests/run-all.sh` koşusunu geçir ve artımlı `3e76667..HEAD` denetimiyle damgala.**

---

## Self-Review Özeti

1. **Spec Kapsamı:** Özyinelemeli `-c` açılımı (derinlik `<= 3`) ve `eval`/`source <(...)`/`$var`/`xargs`/`git -c`/`git config core.hooksPath`/`gh api`/`curl`/`wget` bypass kuralları (Task 1), `pushd` + sanal dal (`checkout`/`switch`) takibi ve daemon/fallback paritesi (Task 2), `session-start` üzerinden ortak `.git/hooks/reference-transaction` kurulumu, `.user` dosyası üretmeden kullanıcı hook zincirleme, remote'suz repo muafiyeti ve `harness-doctor` `git_hooks` / `core.hooksPath` denetimi (Task 3) eksiksiz kapsanmıştır.
2. **Adım Tarama:** Her görev başarısız test yazımı, başarısızlığın gözlenmesi, tam dosya/fonksiyon imzalı uygulama, test doğrulama ve commit adımlarını içerir.
3. **Tür ve Arayüz Tutarlılığı:** `MAX_SHELL_RECURSION_DEPTH`, `_tokenize_raw_segments_with_heredocs`, `_parse_segment_wrappers`, `_scan_cmd_sub_span`, `_inspect_shell_invocation_detailed`, `_detect_direct_shell_bypass` (`_check_shell_wrapper_and_stdin_bypass`, `_check_git_bypass`, `_check_gh_api_bypass`, `_check_http_client_bypass`), `_is_gh_pr_create`, `_expand_shell_c_segments`, `_apply_pushd_popd_segment`, `_parse_git_branch_switch`, `_inspect_reference_transaction_block`, `ensure_reference_transaction_hook` ve `REFERENCE_TRANSACTION_START_MARKER` / `REFERENCE_TRANSACTION_END_MARKER` adları görevler ve sonraki fazlar arasında tutarlıdır.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Daemon / Fallback Parity** | Arka plan `harness-daemon` Unix socket sunucusu ile yerel Python fallback motorunun (`HARNESS_DISABLE_DAEMON=1`) aynı komuta birebir aynı JSON kararını vermesi güvencesi. |
| **Fast-Forward Merge** | Hedef dal geçmişini yeni merge commit oluşturmadan doğrudan uzaktaki referans commit'ine ilerleten birleştirme (`git pull --ff-only`). |
| **Process Substitution (`<(...)`)** | Kabuğun bir komutun çıktısını dosya tanımlayıcısı üzerinden başka bir komuta dosya yolu gibi sunması sözdizimi. |
| **`reference-transaction`** | Git'in tüm referans güncellemelerini (`commit`, `merge`, `reset`, `update-ref`) `prepared` aşamasında yakalayan ve `--no-verify` ile atlatılamayan çekirdek hook katmanı. |
| **Virtual Branch State (Sanal Dal Durumu)** | Zincirlenmiş kabuk komutları (`&&`, `;`, `||`) yürütülmeden önce `git checkout`/`git switch` adımlarının sonraki komutlara etkisini öngören etkin dal kümesi takibi. |
| **Sentinel Marker** | Mevcut kullanıcı kancalarını ezmeden veya `.user` yedeği üretmeden harness kod bloğunu ayıran başlangıç/bitiş yorum işaretçisi. |
| **Incremental Security Delta (`auditedHeadOid`)** | Ata commit (`auditedHeadOid`) ile `HEAD` arasındaki yalnız değişen güvenlik yüzeylerini ve açık bulgu kapanışını denetleyen artımlı tarama kipi. |
| **`securityTreeSha`** | `tests/*` ve dokümanlar dışlanarak yalnız çalışma zamanı, kural, ajan, kanca ve eklenti dosyalarından hesaplanan deterministik Git ağaç SHA özeti. |
