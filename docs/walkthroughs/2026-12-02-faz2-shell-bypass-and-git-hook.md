# Pull Request Mühendislik Rehberi: Faz 2 — Shell Sarmalayıcı Bypass Kapatma, Sanal Dal Takibi ve Git `reference-transaction` Kancası

---

## 1. Problem Bağlamı ve Mimari Kararlar

### Çözülen Gerçek Problem ve Kök Bağlam
Faz 1 sonrasında `pre-command-guard.sh` ve `sidecars/harness-daemon/daemon.py` düz komutlarda (`gh pr create --fill`, `git push origin HEAD:main`, `git merge feat/x`) koruma kapılarını doğru biçimde uygularken, kabuk sarmalayıcıları ve zincirli durum değişimlerini kullanan 5 temel atlatma (*bypass*) sınıfına karşı savunmasızdı:
1. **Alt Kabuk (`-c`) ve Dinamik Komut Yürütme Kaçışları:** `bash -c 'gh pr create --fill'`, `sh -c -- 'git push origin main'`, `bash -O extglob -c '...'`, `eval "..."`, `source <(...)`, `x=gh; $x pr create` / `"$x" pr create` / `"$(echo gh)" pr create` ve `xargs` ile `git`/`gh`/`sh` çağrıları `allow` alabiliyordu.
2. **Git Yapılandırması ve Ağ API Atlatmaları:** `git -c core.hooksPath=/tmp/empty ...`, `git -c alias.p='!gh pr create' p`, `git --config-env=...`, `git config core.hooksPath ...` ile kancaların devre dışı bırakılması; ayrıca `gh api` (`pulls`, `merges`, `git/refs`, `refs` yazma uç noktaları) ve `curl`/`wget` ile `api.github.com` üzerine `POST`/`PUT`/`PATCH`/`DELETE` ya da örtük gövde (`-d`, `-f`, `-F`, `--post-data`) gönderimi engellenmiyordu.
3. **Zincirli Komutlarda Sanal Dal ve `pushd` Durum Körlüğü:** `git checkout main && git merge feat/x`, `git checkout -t origin/main && git merge feat/x`, `git switch main && git push`, `git checkout main || echo fallback; git merge feat/x` veya `pushd ../other-repo && git push` komutlarında başlangıç dalı `feat/x` olduğu için sonraki segmentlerde etkin dal `main` ya da hedef depo değişimi görülmüyordu.
4. **Git Çekirdek Seviyesinde İkinci Koruma Katmanı Eksikliği:** Yalnızca `PreToolUse` kabuk kancasına güvenildiğinde, `--no-verify` veya harici Git çağrılarıyla yerel `main`/`master` dallarının ilerletilmesi Git katmanında durdurulamıyordu.
5. **Doktor Denetimi Eksikliği:** `harness-doctor.sh`, `core.hooksPath` yönlendirmesini ve ortak `.git/hooks/reference-transaction` kancasının kurulu/zincirli olma durumunu raporlamıyordu.

### Seçilen Mimari Yaklaşım ve Gerekçesi
- **Merkezi Çekirdek Üzerinden Daemon/Fallback Paritesi (`ADR-01`):** Tüm özyinelemeli `-c` ayrıştırma (`_expand_shell_c_segments`), doğrudan bypass reddi (`_detect_direct_shell_bypass`), `pushd`/`popd` izleme (`_apply_pushd_popd_segment`) ve sanal dal durum makinesi (`_parse_git_branch_switch` + `virtual_branches`) yalnızca `scripts/lib/harness_core.py` içinde konumlandırıldı. Hem `sidecars/harness-daemon/daemon.py` (`/hook/pre-command`, `/hook/session-start`) hem soğuk fallback betikleri (`pre-command-guard.sh`, `session-start.sh`) aynı `harness_core` fonksiyonlarını çağırdığı için birebir JSON paritesi korundu.
- **Derinlik Sınırlı Fail-Closed Özyineleme (`ADR-02`):** `MAX_SHELL_RECURSION_DEPTH = 3` tanımlanarak `bash`/`sh`/`zsh`/`dash`/`ksh`/`mksh`/`ash`/`csh`/`tcsh`/`fish` `-c` (ve `fish -C` / `--command` / `--init-command`) yükleri en fazla 3 kat açılır; derinlik `> 3`, `--rcfile`/`--init-file` başlatma bayrakları, boş payload, tırnaksız heredoc açığı veya kapanmamış tırnaklı (`_has_unclosed_shell_quotes`) komutlar anında fail-closed `deny` döner.
- **Çift Tırnak, ANSI-C ve Yerel Ayar Genişletme Ayrımı (`ADR-03`):** `_scan_words_with_expansion()` tek tırnak (`'...'`) ve ters eğik çizgi (`\$x`) kaçışlarını sabit metin olarak ayırırken, ANSI-C `$'...'` dizilerini `has_ansi_c=True` ile etiketler (komut konumunda `_check_shell_wrapper_and_stdin_bypass` tarafından doğrudan reddedilir), `$"..."` yerel ayar dizgilerini de genişletme bağlamı içinde izler ve çift tırnak (`"..."`) veya tırnaksız komut adı konumunda yer alan `$` / `` ` `` genişletmelerini `has_shell_expansion=True` ile işaretler. Böylece `git commit -m "echo $HOME && eval x"` gibi argüman metinleri yanlış pozitif üretmez.
- **Ortak `.git/hooks/` İçinde `.user` Dosyasız Dinamik Hook Kurulumu (`ADR-04`):** `ensure_reference_transaction_hook(workspace)` hedef reponun `git rev-parse --git-common-dir` yoluna atomik (`_write_hook_atomic`, `0755`) olarak Bash 3.2 uyumlu `reference-transaction` kancası kurar; böylece eklenti çekirdek dosya sayısı (`54`) sabit kalır. Mevcut POSIX kabuk kullanıcı hook'u varsa `.user` yedeği oluşturmadan inline sarmalama (`# ALPS-AGY-HARNESS-USER-CHAIN`) uygular; Python gibi POSIX dışı kancalara ise dokunmaz (`user_hook_preserved`).

### Değerlendirilen Alternatifler ve Ödünleşimler (Trade-offs)

| Yaklaşım / Seçenek | Avantajlar | Dezavantajlar / Riskler | Karar |
| :--- | :--- | :--- | :--- |
| **Seçenek A (Uygulanan):** `harness_core.py` içinde özyinelemeli `-c` açılımı + sanal dal kümesi + dinamik ortak `reference-transaction` kancası | Daemon ve cold fallback paritesi %100 korunur; çekirdek eklenti dosya sayısı `54`'te sabit kalır; linked worktree'ler tek ortak kancadan korunur | `harness_core.py` ayrıştırıcı yardımcıları karmaşıklaşır (kapsamlı birim ve parity testleriyle dengelendi) | **Seçildi** |
| **Seçenek B:** Tüm kabuk betiklerini çalıştırmak için tam bir Bash AST/taint yorumlayıcısı yazmak | Karmaşık değişken veri akışını izleyebilir | Bakım maliyeti çok yüksek ve üçüncü parti kütüphane gereksinimi doğurur; komut konumunda `$var`/`eval` reddi deterministik olarak daha güvenlidir | Elendi |
| **Seçenek C:** Mevcut kullanıcı hook'unu `reference-transaction.user` dosyasına taşıyıp üzerine yazmak | Kurulum betiği biraz daha kısa olur | Kullanıcının git hooks dizininde beklenmeyen `.user` dosyası bırakır ve Faz 2 Anti-Hedef kuralını ihlal eder | Elendi |

---

## 2. Mimari ve Veri Akışı Diyagramları

### Çift Katmanlı Komut Koruması ve Sanal Durum Makinesi
```mermaid
flowchart TD
    Cmd["run_command Girdisi"] --> CoordCheck["Coordinator Allowlist Kontrolü (Açılmamış Segmentler)"]
    CoordCheck --> Expand["_expand_shell_c_segments (depth <= 3)"]
    Expand -->|"depth > 3 veya tırnak/heredoc hatası"| DenyEarly["deny (Fail-Closed)"]
    Expand --> CwdTrack["_iter_command_segments_with_possible_cwds_detailed (cd, pushd, popd, env -C)"]
    CwdTrack --> Direct["_detect_direct_shell_bypass (eval, $var, glob/brace, xargs, git -c/rename-section, gh api, curl/wget)"]
    Direct -->|"Bypass tespit edildi"| DenyEarly
    Direct -->|"Temiz"| PayloadCheck{"_inspect_shell_invocation_detailed payload != None?"}
    PayloadCheck -->|"Evet"| Expand
    PayloadCheck -->|"Hayır"| BranchTrack["evaluate_pre_command: virtual_branches Kümesi (_parse_git_branch_switch)"]
    BranchTrack -->|"&& koşulsuz"| ReplaceSet["virtual_branches[ws] = {switched}"]
    BranchTrack -->|"; / || / | belirsiz veya -"| UnionSet["virtual_branches[ws].add(switched veya main)"]
    ReplaceSet --> Gates["Gate 1-4 (push, merge, gh pr create -> is_protected_branch)"]
    UnionSet --> Gates
    Gates -->|"allow"| GitExec["Git / Shell Yürütme"]
    GitExec --> RefTx["2. Katman: .git/hooks/reference-transaction (prepared aşaması)"]
    RefTx -->|"remote var & new_oid != remote_oid"| BlockRef["exit 1 (refs/heads/main|master engellenir)"]
    RefTx -->|"fast-forward veya remote yok"| AllowRef["exit 0 (İzin verilir)"]
```

### `ensure_reference_transaction_hook` İdempotent Kurulum ve Kullanıcı Kancası Zincirleme Akışı
```mermaid
sequenceDiagram
    autonumber
    participant SS as session-start.sh / daemon
    participant Core as ensure_reference_transaction_hook
    participant Git as "git rev-parse --git-common-dir"
    participant Hook as ".git/hooks/reference-transaction"

    SS->>Core: workspace ile çağır
    Core->>Git: Ortak .git dizinini çöz (.harness-ignore yoksa)
    alt Hook dosyası yok
        Core->>Hook: #!/usr/bin/env bash + sentinel bloğu atomik yaz (0755) -> installed
    else Harness sentinel işaretçisi zaten var
        Core->>Hook: Yalnızca START..END bloğunu karşılaştır -> unchanged veya updated
    else Kullanıcı kancası var (POSIX sh/bash)
        Core->>Hook: _HARNESS_REF_TX_INPUT tamponu + alt kabuk (...) + exit code koruyucu sarmalayıcı yaz -> chained
    else Kullanıcı kancası var (python3 vb. POSIX dışı)
        Core-->>SS: Dosyaya dokunma -> user_hook_preserved
    end
```

---

## 3. Dosya Bazlı Değişiklik Analizi

`git diff --name-status origin/main..HEAD` çıktısındaki (`docs/walkthroughs/*` ve `docs/parking-lot.md` hariç) **14 eklenen ve güncellenen dosyanın** tamamı aşağıda detaylandırılmıştır:

### `docs/superpowers/specs/2026-11-30-faz2-shell-bypass-and-git-hook-design.md` — [ÜRETİLDİ] (`Tasarım Spesifikasyonu`)
- **Ne Değişti / Ne Üretildi?:** Faz 2 kapsamındaki shell sarmalayıcı bypass vektörlerini (`bash -c`, `eval`, `source <(...)`, `$var`, `xargs`, `git -c`, `git config core.hooksPath`, `gh api`, `curl`/`wget` POST), sanal dal/dizin (`cd`, `pushd`, `checkout`, `switch`) durum takibini, Git `reference-transaction` kancasının tasarımını, kapsam dışı/anti-hedefleri (`.user` dosyası üretmeme, remote'suz repoları bozmama), TDD kabul kriterlerini ve `## Teknik Terimler Sözlüğü` tablosunu tanımlayan tasarım spesifikasyonu eklendi.
- **Neden Değişti / Ne Üretildi?:** Faz 2 uygulama çalışmasına başlamadan önce güvenlik sınırlarını, mimari akışı ve parity/idempotency değişmezlerini tek bir onaylı referans belgesinde sabitlemek için üretildi.

### `docs/superpowers/plans/2026-12-01-faz2-shell-bypass-and-git-hook.md` — [ÜRETİLDİ] (`Uygulama Planı`)
- **Ne Değişti / Ne Üretildi?:** Faz 2 işini 4 atomik TDD görevine (Task 1: özyinelemeli `-c` açılımı ve doğrudan bypass reddi; Task 2: `pushd`/`popd` + `virtual_branches` sanal dal takibi ve daemon/fallback parity; Task 3: `ensure_reference_transaction_hook`, `session-start` entegrasyonu ve `harness-doctor` `git_hooks` denetimi; Task 4: üretim odaklı `securityTreeSha`, artımlı `auditedHeadOid` kapsamı ve güvenlik/TDD/kanon sertleştirmeleri) bölen, arayüz imzalarını (`MAX_SHELL_RECURSION_DEPTH`, `compute_security_tree_sha`, `security_stamp_register`, `compute_security_audit_scope`, `ensure_reference_transaction_hook`) ve önce-FAIL doğrulama komutlarını içeren uygulama planı eklendi.
- **Neden Değişti / Ne Üretildi?:** Uygulama aşamasında katı TDD sırasını (`FAIL` gözlemi -> en küçük çözüm -> `PASS` -> commit) korumak ve `canon-pass.json` plan bağlamını belgelemek için üretildi.

### `scripts/lib/harness_core.py` — [GÜNCELLENDİ] (`Çekirdek Kanca Motoru`)
- **Ne Değişti / Ne Üretildi?:**
  1. **Birleştirilmiş Özyinelemeli `-c` Ayrıştırma ve Doğrudan Bypass Reddi:** `MAX_SHELL_RECURSION_DEPTH = 3`, `_SHELL_C_EXES` (`ksh`, `mksh`, `ash`, `csh`, `tcsh`, `fish` dahil), `_XARGS_BLOCKED_TARGETS` (`xargs`, `curl`/`wget`, Gate 1/3 ikilileri `adb`/`simctl`/`xcrun`/`npm`/`pnpm`/`yarn`/`uv`/`cargo`/`dotnet` dahil + `-J`/`-I`/`--max-lines`/`--process-slot-var`), `_BLOCKED_GIT_ENV_EXACT` (`VISUAL`/`EDITOR`/`PAGER`/`GH_CONFIG_DIR`/`GH_PAGER` dahil), `_BLOCKED_SHELL_ENV_EXACT` / `_is_blocked_shell_env_key()` (`BASH_ENV`, `ENV`, `PS4`, `PROMPT_COMMAND`, `SHELLOPTS`, `BASHOPTS`, `ZDOTDIR`, `FPATH`, `CURL_HOME`, `WGETRC`, `BASH_FUNC_*`), `_is_blocked_git_config_key()` (`push.default`, `remote.*.push`, `remote.*.mirror`, `branch.*.merge`, `protocol.allow`, `core.alternaterefscommand`, `difftool.*.path`, `mergetool.*.path`, `submodule.*.update` dahil; `git clone -c`/`--config` üzerinde de zorunlu), `_count_redirect_lt()` / `_parse_heredoc_spec()` / `_strip_shell_line_continuations()` (`<\<LF>` heredoc operatör bölme + `${...}`/`$(...)`/`` `...` ``/heredoc/`$"..."` içinde `\<nl>` temizleme), `_tokenize_raw_segments_with_heredocs()`, `_advance_shell_expansion()` (`_skip_param_exp_span`, `_scan_cmd_sub_span` / `_skip_cmd_sub_span`, `_skip_backtick_span`), `_has_unclosed_shell_quotes()`, `_strip_unquoted_redirections()`, `_split_env_split_string()`, `_decode_ansi_c_chunk()`, `_expand_word_braces()`, tek-geçişli birleştirilmiş `_parse_segment_wrappers()` (soldan sağa `env` (`-` ve `--` sonrası tırnaklı/tireli atamalar dahil)/`sudo` (`'a-b=1'` / `BASH_FUNC_*` dahil) taraması, `zsh` `noglob`/`nocorrect`/`-`/`=cmd` soyma, `sudo -s`/`-i` -> `bash -c`, `time`/`builtin`/`command` `dir_cmd_portable` koruması, `GIT_DIR` izleme), `_parse_git_invocation()` (`--work-tree` varken `--git-dir` verilmediyse `.git` keşfini `cwd_target` üzerinde tutma), `_inspect_shell_invocation_detailed()` (`csh`/`tcsh`/`fish -c`, `zsh -b`/`--shinstdin`/`-o shinstdin`/`+o noshinstdin`, `tcsh -t`, inline `-o<opt>`, `--rcfile`/`--init-file` `startup_flag`, `bash //dev/stdin`, globlu `/dev/fd/*`), `_scan_words_with_expansion()`, `_extract_cmd_substitutions()` (`_scan_cmd_sub_span` + kontrol anahtar sözcükleri `if`/`while`/`until`/`time`/`repeat`/`coproc` + tırnaklı `case` öznesi), `_curl_glob_host_matches_github()` / `_expand_url_brace_candidates()` (`max_items=32` ve özyineleme derinliği > `4` fail-closed, `-K` `variable`/`expand-url`/yazma yönergesi ve birleşik kısa bayraklar `-sd`/`-sX`/`-sK` yayılımı, `--expand-data`/`--expand-config`/`--expand-request`, `wget -e` `-`/`_` normalizasyonu), `_extract_output_redirect_targets()` (dinamik hedef `*` TOCTOU tespiti), ayrıştırılmış `_detect_direct_shell_bypass()` alt yardımcıları (`_check_shell_wrapper_and_stdin_bypass` — `for`/`select`/`mapfile`/`readarray -C`, `declare PS4[0]`, `[[ ... -eq ]]`/`${a[x]}`/`${@:$x:1}`/`! ((...))`/`{ ((...)); }` dahil, `_check_git_bypass` — `--upload-pack`/`--receive-pack`/`--exec`/`git branch -dr`/`update-ref`/`git clone -u/-c/--config` dahil, `_check_gh_api_bypass` — `/contents/` & `/merge-upstream` & dinamik uç/sorgu dahil, `_check_http_client_bypass`), `_is_gh_pr_create()` (`gh pr -R` desteği) ve `dash`/`sh` `((...))` (`!`/`{` ön ekli dahil) açılımı + özyinelemeli `written_targets` / `evaluate_post_command()` Faz 2 paritesi eklendi/güncellendi.
  2. **`pushd`/`popd`, `CDPATH`, Çapraz-Repo Dizin Çözümleme, `git` Kapıları ve Sanal Dal Durum Makinesi:** `_apply_pushd_popd_segment()`, `_iter_command_segments_with_possible_cwds_detailed()` (`CDPATH+=`, `printf`/`read`/`for`/yalın `export` ile `GIT_DIR` bulaşması), `_parse_git_invocation()` (`--git-dir` + `--work-tree` önceliği), `evaluate_pre_command()` Gate 2 (`git push --all/--mirror/--branches/:/HEAD:heads/main/rsplit(':',1)/wildcard/-fo`, `git merge -m`/`-S`/`--no-ff`/yerel `--ff-only`) ve `_parse_git_branch_switch()` (`@{-N}` dahil) eklendi/güncellendi.
  3. **`reference-transaction` Hook Yükleyicisi ve Doktor Denetimi:** `_build_reference_transaction_harness_block()` (`origin`/`@{upstream}`/non-`origin` `for-each-ref` + remote ref silinmişken `_harness_old_oid` sıfır dışı veya `HEAD` doğmuşsa fail-closed `exit 1`), `_inspect_reference_transaction_block()` (zincirli kancada `) <<< "$_HARNESS_REF_TX_INPUT"` sınırı sonrası tarama), `_is_reference_transaction_block_current()`, `_write_hook_atomic()`, `ensure_reference_transaction_hook()` ve `run_doctor_checks()` (`O_NOFOLLOW`, `0o100`, `git_hooks`) güncellendi.
  4. **Üretim Odaklı `securityTreeSha` ve Artımlı `auditedHeadOid` Kapsam Motoru:** `compute_security_tree_sha()`, `_is_security_tree_excluded()`, `security_stamp_register()` (`--audited-head` doğrulamalı, `PASS`/`FAIL` her ikisinde `securityTreeSha`, `auditedHeadOid` ve `mergeBaseOid` kaydı), `compute_security_audit_scope()`, `security-tree-sha` / `security-stamp` / `security-scope` CLI alt komutları, `_evaluate_stamp_status(sha_field="securityTreeSha")`, `verify_pr_stamps()` ve yerel merge `securityTreeSha` kapısı eklendi; gölgelenmiş `_expand_url_brace_candidates` tanımı ve yinelenen `noglob`/`nocorrect` token'ları temizlendi.
- **Neden Değişti / Ne Üretildi?:** Tüm kabuk sarmalayıcı kaçışlarını kapatmak, zincirlenmiş komutlarda değişen dizin ve etkin dalı tahmin etmek, hem daemon hem cold fallback motorlarının tek doğruluk kaynağından aynı kararı vermesini sağlamak, `--no-verify` ile atlatılamayan Git seviyesi ikinci savunma hattını kurmak ve test/doküman dokunuşlarında `security-pass.json` damgasını gereksiz yere yakmadan artımlı delta güvenlik denetimini desteklemek için güncellendi.

### `scripts/hooks/common.sh` — [GÜNCELLENDİ] (`Ortak Hook Kütüphanesi`)
- **Ne Değişti / Ne Üretildi?:** `harness_code_tree_sha()` yanına `harness_security_tree_sha()` Bash yardımcısı eklendi (`tests/*`, `docs/superpowers/*`, `docs/walkthroughs/*`, `docs/canon/*`, `docs/parking-lot.md` ve `README.md` yollarını `git ls-tree -r HEAD` çıktısından dışlayarak `git hash-object --stdin` ile hash üretir).
- **Neden Değişti / Ne Üretildi?:** Kabuk betikleri ve `stamp-gate.sh` ile Python `compute_security_tree_sha()` arasında bayt düzeyinde birebir aynı `securityTreeSha` çıktısını sağlamak için güncellendi.

### `scripts/stamp-gate.sh` — [GÜNCELLENDİ] (`Damga ve Kapsam CLI`)
- **Ne Değişti / Ne Üretildi?:** `security-tree-sha` (`cmd_security_tree_sha`), `security-scope` (`cmd_security_scope`) alt komutları ve `security --audited-head <commit>` seçeneği eklendi; `cmd_security` artık doğrudan `harness_core.py security-stamp` çağrısı ile hem `PASS` hem `FAIL` durumlarında `securityTreeSha`, `auditedHeadOid` ve `mergeBaseOid` alanlarını `.harness/state/<slug>/security-pass.json` dosyasına atomik yazar.
- **Neden Değişti / Ne Üretildi?:** Yalnız test veya doküman güncellendiğinde `security-pass.json` damgasını geçerli tutmak, izlenen `.harness-stamps/` dosyası eklemeden denetlenen commit sınırını saklamak ve `security-reviewer`'a deterministik artımlı/tam kapsam JSON'u sunmak için güncellendi.

### `sidecars/harness-daemon/daemon.py` — [GÜNCELLENDİ] (`Sidecar Daemon`)
- **Ne Değişti / Ne Üretildi?:** `_signature_for_workspace()` içindeki `cfg_mtimes` izleme listesine `.git/config` ve `.git/hooks/reference-transaction` eklendi; `refresh_workspace()` önbellekte `securityTreeSha` eksikse `tree-state.json` yenilemesini zorlayacak ve `security-pass.json` tazeliğini `compute_security_tree_sha()` üzerinden izleyecek şekilde güncellendi.
- **Neden Değişti / Ne Üretildi?:** Arka plan daemon `tree-state.json` önbelleğinin soğuk CLI `verify-pr-stamps` davranışı ile birebir uyumlu kalması ve Git hook/yapılandırma değişikliklerinin `health.json` önbelleğini anında yenilemesi için güncellendi.

### `agents/security-reviewer.md` — [GÜNCELLENDİ] (`Güvenlik Denetçisi Alt Ajanı`)
- **Ne Değişti / Ne Üretildi?:** Adım 1, Adım 3 ve çıktı şablonu her çalıştırma başında `./scripts/stamp-gate.sh security-scope` çağrısını zorunlu kılacak şekilde güncellendi (`mode == "incremental"` ise yalnızca `<auditedHeadOid>..HEAD` + dokunulan fonksiyonlar/çağrıcılar + açık bulgu kapanışı; `mode == "full"` ise tam `<base>..HEAD` denetimi; damga bağlamı olarak `securityTreeSha` + `auditedHeadOid`).
- **Neden Değişti / Ne Üretildi?:** Küçük düzeltme ve test/doküman commit'lerinden sonra `security-reviewer`'ın her seferinde tüm dal farkını en baştan taramasını önleyip artımlı güvenlik denetimi akışını standartlaştırmak için güncellendi.

### `rules/AGENTS.md` — [GÜNCELLENDİ] (`Evrensel Orkestrasyon Kuralı`)
- **Ne Değişti / Ne Üretildi?:** §10 içindeki Pre-PR güvenlik damgası adımı, `stamp-gate.sh security-scope` artımlı `<auditedHeadOid>..HEAD` protokolünü, hem `PASS` hem `FAIL` taban kaydı zorunluluğunu ve `securityTreeSha` (`tests/*`/docs dışlama) kuralını `< 8 KB` (`7968` bayt) sınırını koruyarak belgeleyecek şekilde güncellendi.
- **Neden Değişti / Ne Üretildi?:** Ana orkestratörün ve alt ajanların PR öncesi güvenlik denetimlerinde artımlı kapsam yardımcısını kullanmasını evrensel sözleşme düzeyinde zorunlu kılmak için güncellendi.

### `skills/pre-pr-readiness/SKILL.md` — [GÜNCELLENDİ] (`Pre-PR Hazırlık Becerisi`)
- **Ne Değişti / Ne Üretildi?:** Adım 4 (`security-reviewer` Taraması) ve Son Kapı Doğrulaması bölümleri `securityTreeSha` kapsam ayrımı ile `stamp-gate.sh security-scope` artımlı yeniden denetim akışını anlatacak şekilde güncellendi.
- **Neden Değişti / Ne Üretildi?:** PR öncesi hazırlık akışını yeni iki parçalı ağaç özeti (`codeTreeSha` + `securityTreeSha`) ve artımlı güvenlik denetimi davranışıyla senkronize tutmak için güncellendi.

### `tests/test-command-hooks.sh` — [GÜNCELLENDİ] (`Komut Kancası Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** 5 yeni/genişletilmiş kapsamlı test fonksiyonu eklendi (`run_tests` toplamını `14`'ten `19`'a çıkardı):
  - `test_shell_wrapper_and_api_bypass_vectors_denied()`: `bash -c`, `sh -c`, `zsh -lc`/`-cb`/`--shinstdin`/`-o shinstdin`/`+o noshinstdin`/`noglob`/`nocorrect`/`-`/`=cmd`, `csh`/`tcsh`/`fish -c`, `dash -c '((...))'`, `--rcfile`, `env -`/`--`/`-S`, `sudo FOO=1`/`'a-b=1'`, `<\\LF>` heredoc, `$(if case ...)`, `for`/`declare` `PS4[0]`, `FPATH`/`CURL_HOME`/`WGETRC`/`PROMPT_COMMAND`/`BASHOPTS`/`BASH_FUNC_*`, `eval`, `source`/` .`/`//dev/stdin`/`//proc/self/fd/0`, `xargs`, `git -c`/`--upload-pack`/`--receive-pack`/`--git-dir --work-tree`/`git -C ... --work-tree`/`git config`/`git branch -dr`/`git update-ref`/`git clone -u/-c/--config`, `gh alias`/`gh api` (`/contents/` & `/merge-upstream` & dinamik query/ep), `curl -K` (birleşik `-sd`/`-sX`/`-sK` dahil)/`--variable`/`--expand-*`/`{...}` aşımı, `wget -e postdata`/`input`, yerel `git merge -S`/`--ff-only` ve yanlış-pozitif izin kontrollerini; ayrıca `test_tdd_gate_...` içinde yerel `git merge` `security-pass.json` negatif + test-only commit senaryoları ve `test_reference_transaction_...` içinde `git remote` hata fail-closed + 40/64-sıfır sınır durumlarını doğrular.
  - `test_virtual_branch_and_pushd_state_tracking()`: `git checkout main && git merge feat/x`, `git checkout -t`/`@{-1}`, `git switch @{-1}`, `pushd`/`popd`, `CDPATH+=` ve üzerine yazma semantiğini doğrular.
  - `test_reference_transaction_git_hook_blocks_local_main_and_chains_user_hook()`: bare remote, linked worktree idempotency, `main`/`master` (`commit --no-verify`, `merge --no-verify`, `branch -f`, `update-ref`, `checkout -B`, `reset --hard`, uzak ref silinmişken fail-closed), çok satırlı/newline'sız stdin, benzer non-protected ref adları izni, non-origin `git pull --ff-only`, kullanıcı kancası zincirleme (`exit 7`, `set -e`, `stderr`/`stdin` doğrulaması) ve Python kanca korumasını doğrular.
  - `test_reference_transaction_hook_installer_branches()`: tüm `ensure_reference_transaction_hook()` dönüş dallarını, bozuk/ters işaretçi ikinci çalıştırma (`unchanged` + `bash -n`) idempotency'sini, `_write_hook_atomic` `OSError` geri almasını ve `Barrier(2)` eşzamanlılık bütünlüğünü doğrular.
  - `test_git_failure_and_timeout_paths_fail_closed()`: sahte `git` shim ile `remote` zaman aşımı (`HARNESS_GIT_TIMEOUT_SEC=1` -> rc 124), `remote`/`status`/`diff` hataları, çözülemeyen taban dal ve `allowedFiles` diff hatasında fail-closed `deny` kararlarını doğrular.
  - Ayrıca `test_pr_only_main_blocks_direct_push_and_local_merge_when_remote_exists` `.reason` doğrulamaları ve `test_post_command_sets_pr_audit_flag_and_triggers_graphify_on_merge` `PostToolUse` `gh pr -R` / `bash -c` paritesi güçlendirildi.
- **Neden Değişti / Ne Üretildi?:** Tüm yeni bypass kapatma kurallarını, kenar durum düzeltmelerini ve gerçek Git `reference-transaction` yürütme davranışını regresyonlara karşı kilitlemek için eklendi.

### `tests/test-sidecar-daemon.sh` — [GÜNCELLENDİ] (`Sidecar Daemon Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** `test_faz2_bypass_and_virtual_branch_daemon_parity()` testi eklendi (`run_tests` toplamını `19`'dan `20`'ye çıkardı); ayrıca `test_tree_state_and_stale_stamp_safety` içine test-only commit sonrası `securityStampStatus == "fresh"` kalıcılığı + yalnız `canon`/`tdd` tazeleyip `gh pr create` açma doğrulaması, `test_fail_closed_fallback_on_timeout_and_corrupt_socket` içine `4.0s` askı soketi + `< 2000ms` süre kanıtı, `test_client_refuses_unsafe_socket_dir_and_symlink` içine izole soket `0666` reddi + `HARNESS_AUTO_START_DAEMON=0` + `curl rc=7` recover + `HARNESS_DAEMON_STARTUP_WAIT_TICKS=0` + `enrich_startup_path()` testleri ve read-only hook atlama sonrası `harness-doctor.sh` `git_hooks WARN` kontrolü eklendi.
- **Neden Değişti / Ne Üretildi?:** `pre-command-guard.sh` ile `harness-daemon` arasındaki Faz 2 karar paritesini, daemon zaman aşımı sınırını ve `securityTreeSha` tazelik ayrımını uçtan uca kanıtlamak için eklendi.

### `tests/test-rules-and-agents.sh` — [GÜNCELLENDİ] (`Kural ve Alt Ajan Sözleşme Testleri`)
- **Ne Değişti / Ne Üretildi?:** `rules/AGENTS.md` (§10 `PASS`/`FAIL`, `mergeBaseOid`, `auditedHeadOid`) ve `agents/security-reviewer.md` (§2-3 artımlı `<auditedHeadOid>..HEAD` + `mergeBaseOid` geri dönüş + `FAIL` açık bulgu kapatma kontratları) için semantik sözleşme testleri (`< 8192` bayt ve YAML frontmatter yasak denetimi korunarak) eklendi.
- **Neden Değişti / Ne Üretildi?:** Artımlı güvenlik denetimi ve üretim odaklı ağaç hash sözleşmesinin kural ve alt ajan dosyalarında kalıcı olarak korunmasını doğrulamak için güncellendi.

### `tests/test-stamp-and-common.sh` — [GÜNCELLENDİ] (`Damga ve Ortak Kütüphane Testleri`)
- **Ne Değişti / Ne Üretildi?:** `test_security_tree_sha_ignores_tests_and_docs_but_invalidates_on_runtime_surfaces` (`tests/*`, `docs/*`, `README.md` muafiyeti ve çalışma zamanı dosya geçersizleştirme) ile `test_security_incremental_audit_scope_and_rebase_fallback` (`initial_audit`, `FAIL` kaydıyla `auditedHeadOid`+`mergeBaseOid`, eski/eksik `auditedHeadOid` ve `HEX_OID_RE` negatifleri, `ancestor_same_merge_base`, `--audited-head`, `non_ancestor_head`, `merge_base_changed`, flag enjeksiyon koruması) testleri eklendi.
- **Neden Değişti / Ne Üretildi?:** Yeni `compute_security_tree_sha` ve `compute_security_audit_scope` davranışlarının tüm kabul ve rebase/amend geri dönüş dallarını TDD ile kilitlemek için güncellendi.

### `tests/test-utilities.sh` — [GÜNCELLENDİ] (`Yardımcı Betik Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** `test_harness_doctor_git_hooks_and_core_hooks_path_check()` testi eklendi (`run_tests` toplamını `11`'den `12`'ye çıkardı). Hook yokken (`WARN`, `healthy: true`), standart harness hook'u kuruluyken (`OK`), zincirli kullanıcı hook'u varken (`INFO`), `git config core.hooksPath` geçersiz kılındığında (göreli/mutlak ve boş `""` -> `FAIL`, `healthy: false`, `exit 1`), sembolik bağ (`.git/hooks` dizini ve hook dosyası) / boş yürütülebilir (`0755`) / `0644` / legacy zincirli veya bozuk bloklarda (`WARN`) ve Python hook varken (`WARN`) `harness-doctor.sh --json` çıktısını doğrular.
- **Neden Değişti / Ne Üretildi?:** `run_doctor_checks` içine eklenen `git_hooks` ve `core.hooksPath` bütünlük denetimlerinin tüm durum dallarını doğrulamak için eklendi.

---

## 4. Kritik İş Mantığı, Kenar Durumlar (Edge Cases) ve Hata Yönetimi

| Senaryo / Kenar Durum | Sistemin Davranışı ve Korunan Kural (*Invariant*) | Üretilen Hata / Yanıt Sözleşmesi |
| :--- | :--- | :--- |
| **Çift tırnak içi komut genişletme (`x=gh; "$x" pr create`, `"$(echo gh)"`, `` "`echo gh`" ``)** | `_scan_words_with_expansion` `in_double` içindeki kaçışsız `$` ve `` ` `` karakterlerinde `has_expansion=True` üretir; tek tırnak (`'$x'`) ve ters eğik çizgi (`\$x`) korunur; argüman konumları (`git commit -m "echo $HOME"`) taranmaz. | `decision: "deny"` (`Blocked dynamic variable or command substitution in command position`) |
| **`bash -c -- '<cmd>'`, `bash -O <opt> -c '<cmd>'`, `zsh -o<opt>` ve `--rcfile`/`--init-file`** | `_inspect_shell_invocation_detailed` `-O`/`+O`, `-o`/`+o` (inline bitişik biçimler dahil) seçeneklerini atlar; `--rcfile`/`--init-file` başlatma bayrağını (`startup_flag`) doğrudan reddeder; `saw_c=True` sonrası `--`/`-` ayırıcısından ilk operandı payload olarak döndürür. | Başlatma bayrakları doğrudan `deny` alır; geçerli payload özyinelemeli açılır (`gh pr create` yakalanıp `deny` alır) |
| **Derinlik `> 3` veya bozuk `-c` yükü (`bash -c 'unterminated`, `bash -c`)** | `_expand_shell_c_segments` `depth > 3` durumunda hemen durur; `_has_unclosed_shell_quotes(raw_seg)` kapanmamış tırnak/ANSI-C saptadığında, tırnaksız heredoc kapanmadığında veya `payload.strip()` boş olduğunda fail-closed reddeder. | `decision: "deny"` |
| **`git checkout -t origin/main` / `git switch --track origin/main`** | `_parse_git_branch_switch` `-t`/`--track`/`--track=*` gördüğünde `refs/remotes/<remote>/` veya `<remote>/` önekini soyup yerel dal adını (`main`) çıkarır; `--` veya `--detach` varsa `None` döner. | `virtual_branches` içine `main` eklenir; sonraki `merge`/`push` `deny` alır |
| **Koşullu `\|\|` sonrası dal (`git checkout main \|\| echo fallback; git merge feat/x`)** | `unconditional` bayrağı `seg_delim` veya `prev_delim` `\|\|` olduğunda `False` kalır; `cur_set.add("main")` ile önceki ve yeni dalın birleşimi korunur. | `is_protected_branch == True` ve sonraki `merge`/`push` `deny` alır |
| **`_HARNESS_REF_TX_BUFFERED=1` ortam değişkeni sahteciliği** | Standalone ve zincirli hook'lar başta `unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT` çalıştırır ve tamponlama yalnızca hook sürecinin kendi PID'sine bağlı `"pid:$$"` değeriyle açılır; Layer 1'de `_HARNESS_REF_TX_*` atamaları da engellenir. | Harici süreçten enjekte edilen değişken yok sayılır, Layer 2 tam blok uygular |
| **Zincirlenmiş kullanıcı `reference-transaction` hook'unda `set -e` korunumu** | Kullanıcı gövdesi `if ( ... ); then` içine alınmaz (Bash bileşik koşul bağlamında `set -e`'yi yok sayar). Bunun yerine bağımsız `( user_body ) <<< "$_HARNESS_REF_TX_INPUT"` alt kabuğu çalıştırılıp `_harness_user_rc=$?` kontrol edilir. | `set -e` altında hata veren kullanıcı hook'u sonraki satırları çalıştırmadan tam çıkış koduyla durur |
| **Remote'suz yerel repo vs. `git pull --ff-only origin main`** | `reference-transaction` hook'u `git remote` boşsa hemen `exit 0` döner; remote varsa yalnızca `new_oid != remote_oid` olduğunda yerel `main`/`master` ilerletmesini reddeder. | Yerel-only repolar ve `git pull --ff-only` sorunsuz `exit 0` ile tamamlanır |

---

## 5. Somut Doğrulama Kanıtları

### Test Senaryoları ve Kanıtlanan Davranışlar

| Test Dosyası / Senaryo | Kanıtladığı İş Kuralı veya Mimari Sınır | Sonuç |
| :--- | :--- | :--- |
| `tests/test-command-hooks.sh` (`19/19`) | Tüm shell `-c`, `env -`, `zsh` `noglob`/`nocorrect`/`=cmd`, `eval`, `source <(...)`, `$x`/`"$x"`/`"$(...)"`, `xargs`, `git -c`/`--upload-pack`/`--git-dir --work-tree`, `git config`, `gh api` (`/contents/` & `/merge-upstream`), `curl`/`wget` bypass vektörleri, `virtual_branches` (`@{-1}` dahil) + `pushd`, `git` hata/zaman aşımı fail-closed kapıları ve `reference-transaction` (`--no-verify`, `branch -f`, `update-ref`, `reset`, uzak ref silme, non-origin `pull --ff-only`, user chaining, installer dalları) doğrulandı. | `PASS` |
| `tests/test-sidecar-daemon.sh` (`20/20`) | `test_faz2_bypass_and_virtual_branch_daemon_parity` ile canlı Unix soketi daemon (`activeWorkspaces` yükselişi ve `/hook/session-start` + read-only `OSError` dahil) ve `HARNESS_DISABLE_DAEMON=1` cold fallback JSON çıktılarının birebir eşitliği doğrulandı. | `PASS` |
| `tests/test-utilities.sh` (`12/12`) | `test_harness_doctor_git_hooks_and_core_hooks_path_check` ile `WARN`/`OK`/`INFO`/`FAIL` (göreli/mutlak `core.hooksPath`, `chmod 0644`, güncel olmayan kanca bloğu, git olmayan dizin) durumları doğrulandı. | `PASS` |
| `tests/test-plugin-bundle.sh` (`3/3`) | Dinamik hook kurulumu sayesinde çekirdek eklenti dosya sayısının `54` değerinde korunduğu ve tüm sözleşmelerin geçtiği doğrulandı. | `PASS` |
| `tests/test-rules-and-agents.sh` (`3/3`), `tests/test-stamp-and-common.sh` (`20/20`) | `rules/AGENTS.md` `< 8 KB` / artımlı güvenlik belirteçleri, `securityTreeSha` test/doküman izolasyonu ve `security-scope` artımlı/rebase geri dönüş dalları doğrulandı. | `PASS` |
| `tests/test-edit-and-session-hooks.sh` (`14/14`), `tests/test-manifest.sh` (`11/11`), `tests/test-subagent-and-stop-hooks.sh` (`17/17`) | Mevcut tüm kanca, manifest, ve swarm sözleşmelerinde sıfır regresyon kanıtlandı. | `PASS` |

### Çalıştırılan Komutlar ve Çıktı Özetleri
- **Statik Analiz (`shellcheck`):**
  - Komut: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh`
  - Gerçek Çıktı Özeti: `exit 0` (`0` uyarı, `0` hata).
- **Tam Depo Test Koşusu (macOS `/bin/bash`):**
  - Komut: `/bin/bash tests/run-all.sh`
  - Gerçek Çıktı Özeti: **Overall Result: `9 passed, 0 failed, 9 total`** (toplam `119` birim/entegrasyon testi `PASS`, `0` hata).

---

## 6. Kapsam Dışı ve Operasyonel Notlar

- **Kapsam Dışı:** `.harness/` dizini yazma koruması ve HMAC damga doğrulaması Faz 3 kapsamındadır; Faz 2 yalnızca komuttan kaynaklanan shell/API bypass vektörleri, sanal dal/`pushd` takibi ve `reference-transaction` kancasıyla sınırlıdır.
- **Operasyonel Not:** `session-start.sh` her Git deposunda (linked worktree'ler dahil) ortak `.git/hooks/reference-transaction` dosyasını otomatik kurar; `.harness-ignore` dosyası bulunan çalışma alanları bundan muaftır.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Daemon / Fallback Parity** | Arka plan `harness-daemon` Unix soket sunucusu ile yerel Python fallback motorunun (`HARNESS_DISABLE_DAEMON=1`) aynı komuta birebir aynı JSON kararını vermesi güvencesi. |
| **Fail-Closed** | Ayrıştırma hatası, kapanmamış tırnak, eksik `-c` yükü veya derinlik aşımı (`> 3`) gibi belirsiz durumlarda izin vermek yerine güvenli tarafta kalarak `deny` döndürme ilkesi. |
| **Fast-Forward Merge** | Hedef dal geçmişini ek merge commit oluşturmadan doğrudan uzaktaki referans commit'ine ilerleten birleştirme (`git pull --ff-only`). |
| **Process Substitution (`<(...)`)** | Kabuğun bir komut çıktısını dosya tanımlayıcısı üzerinden başka bir komuta dosya yolu gibi sunması sözdizimi. |
| **`reference-transaction`** | Git'in tüm referans güncellemelerini (`commit`, `merge`, `reset`, `update-ref`) `prepared` aşamasında yakalayan ve `--no-verify` ile atlatılamayan çekirdek hook katmanı. |
| **Sentinel Marker** | Mevcut kullanıcı kancalarını ezmeden veya `.user` yedeği üretmeden harness kod bloğunu ayıran başlangıç/bitiş yorum işaretçisi (`# >>> ALPS-AGY-HARNESS-REF-TX-START`). |
| **Virtual Branch State (Sanal Dal Durumu)** | Zincirlenmiş kabuk komutları (`&&`, `;`, `||`) yürütülmeden önce `git checkout`/`git switch` adımlarının sonraki komutlara etkisini öngören etkin dal kümesi takibi. |
| **Incremental Security Delta (`auditedHeadOid`)** | Daha önce tam güvenlik denetiminden geçmiş bir ata commit'ten (`auditedHeadOid`) güncel `HEAD`'e kadar yalnızca değişen güvenlik yüzeylerini ve açık bulgu kapanışını inceleyen artımlı yeniden denetim kipi. |
| **`securityTreeSha`** | `tests/*`, `docs/*` ve `README.md` dışlanarak yalnızca çalışma zamanı, kural, ajan, kanca ve eklenti dosyaları üzerinden hesaplanan deterministik Git ağaç SHA özeti. |
