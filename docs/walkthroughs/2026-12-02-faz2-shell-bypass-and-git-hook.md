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
- **Derinlik Sınırlı Fail-Closed Özyineleme (`ADR-02`):** `MAX_SHELL_RECURSION_DEPTH = 3` tanımlanarak `bash`/`sh`/`zsh`/`dash`/`fish` `-c` (ve `fish -C`) yükleri en fazla 3 kat açılır; derinlik `> 3`, boş payload, tırnaksız heredoc açığı veya kapanmamış tırnaklı (`_has_unclosed_shell_quotes`) komutlar anında fail-closed `deny` döner.
- **Çift Tırnak İçi Genişletme ve ANSI-C Ayrımı (`ADR-03`):** `_scan_words_with_expansion()` tek tırnak (`'...'`) ve ters eğik çizgi (`\$x`) kaçışlarını sabit metin olarak ayırırken, ANSI-C `$'...'` dizilerini `has_ansi_c=True` ile etiketler (komut konumunda `_detect_direct_shell_bypass` tarafından doğrudan reddedilir) ve çift tırnak (`"..."`) veya tırnaksız komut adı konumunda yer alan `$` / `` ` `` genişletmelerini `has_shell_expansion=True` ile işaretler. Böylece `git commit -m "echo $HOME && eval x"` gibi argüman metinleri yanlış pozitif üretmez.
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
    Direct -->|"Temiz"| PayloadCheck{"_extract_shell_c_payload != None?"}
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

`git diff --name-status origin/main..HEAD` çıktısındaki (`docs/walkthroughs/*` ve `docs/parking-lot.md` hariç) **6 eklenen ve güncellenen dosyanın** tamamı aşağıda detaylandırılmıştır:

### `docs/superpowers/specs/2026-11-30-faz2-shell-bypass-and-git-hook-design.md` — [ÜRETİLDİ] (`Tasarım Spesifikasyonu`)
- **Ne Değişti / Ne Üretildi?:** Faz 2 kapsamındaki shell sarmalayıcı bypass vektörlerini (`bash -c`, `eval`, `source <(...)`, `$var`, `xargs`, `git -c`, `git config core.hooksPath`, `gh api`, `curl`/`wget` POST), sanal dal/dizin (`cd`, `pushd`, `checkout`, `switch`) durum takibini, Git `reference-transaction` kancasının tasarımını, kapsam dışı/anti-hedefleri (`.user` dosyası üretmeme, remote'suz repoları bozmama), TDD kabul kriterlerini ve `## Teknik Terimler Sözlüğü` tablosunu tanımlayan tasarım spesifikasyonu eklendi.
- **Neden Değişti / Ne Üretildi?:** Faz 2 uygulama çalışmasına başlamadan önce güvenlik sınırlarını, mimari akışı ve parity/idempotency değişmezlerini tek bir onaylı referans belgesinde sabitlemek için üretildi.

### `docs/superpowers/plans/2026-12-01-faz2-shell-bypass-and-git-hook.md` — [ÜRETİLDİ] (`Uygulama Planı`)
- **Ne Değişti / Ne Üretildi?:** Faz 2 işini 3 atomik TDD görevine (Task 1: özyinelemeli `-c` açılımı ve doğrudan bypass reddi; Task 2: `pushd`/`popd` + `virtual_branches` sanal dal takibi ve daemon/fallback parity; Task 3: `ensure_reference_transaction_hook`, `session-start` entegrasyonu ve `harness-doctor` `git_hooks` denetimi) bölen, arayüz imzalarını (`MAX_SHELL_RECURSION_DEPTH`, `_extract_shell_c_payload`, `_detect_direct_shell_bypass`, `_expand_shell_c_segments`, `_apply_pushd_popd_segment`, `_parse_git_branch_switch`, `ensure_reference_transaction_hook`) ve önce-FAIL doğrulama komutlarını içeren uygulama planı eklendi.
- **Neden Değişti / Ne Üretildi?:** Uygulama aşamasında katı TDD sırasını (`FAIL` gözlemi -> en küçük çözüm -> `PASS` -> commit) korumak ve `canon-pass.json` plan bağlamını belgelemek için üretildi.

### `scripts/lib/harness_core.py` — [GÜNCELLENDİ] (`Çekirdek Kanca Motoru`)
- **Ne Değişti / Ne Üretildi?:**
  1. **Özyinelemeli `-c` Ayrıştırma ve Doğrudan Bypass Reddi:** `MAX_SHELL_RECURSION_DEPTH = 3`, `_SHELL_C_EXES` (`ksh`, `mksh`, `ash`, `csh`, `tcsh`, `fish` dahil), `_XARGS_BLOCKED_TARGETS` (`curl`/`wget` dahil), `_BLOCKED_GIT_ENV_EXACT`, `_is_blocked_git_env_key()`, `_is_blocked_git_config_key()`, `_strip_unquoted_redirections()` (tırnaksız POSIX I/O yönlendirmelerini `>|`, `&>>`, zincirli `</dev/null>/tmp/out`, `<"/dev/null"` ve komut ortası konumlarında soyarak), `_walk_raw_wrappers()` (hem `_first_command_word_info()` hem `_check_blocked_git_env_in_segment()` hem de `env -C` / `sudo -D` dizin geçersiz kılmaları için tek paylaşımlı yürütücü), `_extract_shell_c_payload()` (`-oo`/`-oO` çoklu bayrak tüketimi ve `fish -C`/`--command`/`--init-command` desteği), `_scan_words_with_expansion()`, `_has_unquoted_heredoc()`, `_extract_cmd_substitutions()` (`$'...'`, `#` yorumları, `case ... in ... esac` ve `$(( ... ); ...)` alt-kabuk geri izleme korumasıyla), `_curl_glob_host_matches_github()` / `_has_github_api_host()` (`{...}`/`[o-o]` URL globbing ve `--globoff`/`-g` saygısıyla), `_inspect_url_file()`, `_detect_direct_shell_bypass()`, `_strip_tokens_wrappers()` (`nice` dahil) ve `_expand_shell_c_segments()` eklendi/güncellendi. Önde ve komut ortasında POSIX yönlendirmeleri, `-c --` / `-c -` ve `-O`/`+O`/`-euo`/`-oo`/`+e` bayraklı kabuk çağrıları, boru grubu içi/dışı `| bash` / `| { true; bash; }` ve `source <<<` / `bash -s` yürütme kanalları, çift tırnak veya tırnaksız komut konumu genişletmeleri, ANSI-C `$'...'`, tırnaklı sarmalayıcılar (`'env'`, `'/usr/bin/time'`, `nice`, `\env`, `'command'`, `'exec'`, `env -S` 4-ekleme sınırı fail-closed), `eval`, `source`/`.` `<(...)`, `xargs` (boş sarmalayıcı `xargs env`/`nohup` fail-closed + `curl`/`wget` dahil), tüm segmentlerde `GIT_CONFIG_*`/`_HARNESS_REF_TX_*` (`export`/`set -a`/`readonly`/`local`/`env 'KEY=VAL'`/`env -S` dahil), `git -c` (`alias.*`, `core.hooksPath`, `include.path`, `includeIf.*.path`), `git config` (`set`/`--comment`/`--value`/`-t`/`unset`), `gh api` (`--paginate` boolean + `--preview` değer bayrağı, `--field`, `-iX`/`-if` + `graphql`) ve `curl`/`wget` (`-K`/`--config`, `-i`/`--input-file`, `--next`/`-:`, `-sX`/`-sd`, `{api}.github.com`, `api.github.c[o-o]m`) ayrıştırılıp reddedildi.
  2. **`pushd`/`popd`, Çapraz-Repo Dizin Çözümleme ve Sanal Dal Durum Makinesi:** `_apply_pushd_popd_segment()`, `_is_shell_builtin_dir_cmd()`, `_iter_command_segments_with_possible_cwds_detailed()` (`in_piped_group`, `env -C` / `sudo -D` segment CWD güncellemesi ve `delim != "&&"` geri yüklemesiyle), `_resolve_segment_workspace()` kardeş repo geri dönüşü ve `_parse_git_branch_switch()` (`git switch --`, trailing `git checkout main --`, `-t remotes/origin/main`, `git symbolic-ref -qm ... HEAD refs/heads/<branch>`, birleşik `-fB`/`-qC`/`-qt` bayrakları dahil) eklendi. `evaluate_pre_command()` içinde `virtual_branches: dict[str, set[str]]` haritası ve `branch_pipeline_entry` / `branch_pipeline_uncertain` geri yüklemesiyle (`seg_delim != "&&"` — `&& ... ||` dahil — ve koşullu dış kabuk korunumu) `git checkout`/`git switch`/`symbolic-ref` izlenerek `is_protected_branch` kontrolü dinamik hale getirildi (ek olarak koordinatör olmayan çağrılarda gereksiz ön ayrıştırma kaldırıldı).
  3. **`reference-transaction` Hook Yükleyicisi ve Doktor Denetimi:** `_build_reference_transaction_harness_block()`, `_write_hook_atomic()` (`tempfile.mkstemp` ile iş-parçacığı güvenli atomik yazım) ve `ensure_reference_transaction_hook()` (`.git/hooks` dizin + hook dosyası sembolik bağ koruması, `os.O_NOFOLLOW` + `os.fchmod`, yürütülebilir olmayan `0644` kullanıcı hook'larını etkinleştirmeden koruma, ters/bozuk sentinel işaretçilerinde `.find()` güvenliği ve yalnızca hook süreci içi `"pid:$$"` + `unset _HARNESS_REF_TX_BUFFERED _HARNESS_REF_TX_INPUT` ile ortam değişkeni sahteciliği engeli) eklenerek `build_session_start_payload()` içine bağlandı. Mevcut yürütülebilir POSIX kullanıcı hook'ları `(...) <<< "$_HARNESS_REF_TX_INPUT"` yapısıyla (`if (...)` kullanmadan `set -e` korunarak) inline zincirlendi. `run_doctor_checks()` içine `core.hooksPath` geçersiz kılma (boş `core.hooksPath = ""` ve `~/` genişletme dahil -> `FAIL`), `try/except OSError` dosya okuma koruması, boş yürütülebilir hook (`WARN`), yürütülebilir bit kontrolü (`WARN`), güncel olmayan/`unset` önekini yitirmiş/bozuk kanca bloğu (`WARN`) ve `reference-transaction` durumu (`OK` / `INFO` / `WARN`) denetleyen `git_hooks` kontrolü eklendi.
- **Neden Değişti / Ne Üretildi?:** Tüm kabuk sarmalayıcı kaçışlarını kapatmak, zincirlenmiş komutlarda değişen dizin ve etkin dalı tahmin etmek, hem daemon hem cold fallback motorlarının tek doğruluk kaynağından aynı kararı vermesini sağlamak ve `--no-verify` ile atlatılamayan Git seviyesi ikinci savunma hattını kurmak için güncellendi.

### `tests/test-command-hooks.sh` — [GÜNCELLENDİ] (`Komut Kancası Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** 4 yeni/genişletilmiş kapsamlı test fonksiyonu eklendi (`run_tests` toplamını `14`'ten `18`'e çıkardı):
  - `test_shell_wrapper_and_api_bypass_vectors_denied()`: `bash -c`, `sh -c`, `zsh -lc`, `/bin/bash -ec`, `-ic`, `--login -c`, `--rcfile`, `dash -c`, `zsh -fc`, `-c --`, `-c -`, `-euo`/`-co`/`-cO`, derinlik `=3` izin / `>3` reddi, bozuk/boş `-c`, `bash <(echo ...)`/`| bash`/`<<<`/`-s`/`<(echo foo)`, `eval`, `source`/` .` (izinli + `<(...)` reddi), `$x`/`"$x"`/`"$(echo gh)"`/`` "`echo gh`" ``, `$'...'` ANSI-C, tırnaklı sarmalayıcılar (`'env'`, `\env`, `'command'`, `'exec'`, `env -S`, `sudo`/`nohup`/`time`/`command -v`), argüman/atama içi `$(...)`/`` `...` ``, `xargs` (`-n 1`, `--`, `env`/`command`), `git -c` (`alias.*`, `core.hooksPath`, `include.path`), `git --config-env`, `GIT_CONFIG_*`/`_HARNESS_REF_TX_*` (`export` dahil), `git config` (`set`/`unset` dahil), `gh api` (REST + `graphql` mutasyon/okuma), `curl`/`wget` (`-sX`, `-sd`, `--next`, sondaki nokta FQDN + host sahteciliği korumaları) için `.decision` ve `.reason` doğrulamalarını yapar.
  - `test_virtual_branch_and_pushd_state_tracking()`: `git checkout main && git merge feat/x`, `git checkout -t`/`-qt`/`--track=direct`, `git switch -t`/`-- main`, `-fB`/`-qC`/`-B`/`-C`/`--orphan`/`-bmain`/`-cmain`, `git checkout -`/`git switch -`, `||`/`|`/`&`/subshell/başarısız `checkout` + `;` dalları, `git -C`, `pushd` (`-n`, `-`, swap, `popd`, `popd -n`, `builtin`/`command`, var olmayan dizin, subshell) ve ana daldan özellik dalına geçişte üzerine yazma (*override*) semantiğini **yalın `git push`** (totoloji olmayan `is_protected_branch` kontrolü) ile doğrular.
  - `test_reference_transaction_git_hook_blocks_local_main_and_chains_user_hook()`: bare remote, linked worktree idempotency (içerik + inode korunumu), `main` ve `master` (`@{upstream}` dahil) üzerinde `git commit --no-verify`, `_HARNESS_REF_TX_BUFFERED=1` ortam sahteciliği ve `git merge --no-verify` reddi + stderr mesajı doğrulaması, push'lanmış özellik dalında (`origin/feat/x`) yerel commit izni, `committed`/`aborted` fazları ile 40/64 sıfırlı dal silme izni, `git pull --ff-only`, remote'suz ve ilk-push öncesi repolar, stdin tüketen kullanıcı hook'u zincirleme (`.user` dosyası oluşmadan), `exit 7`, `set -e` altında `false` sonrası `SHOULD_NOT_RUN` çalıştırılmaması, Python hook koruması ve `.harness-ignore` muafiyetini doğrular.
  - `test_reference_transaction_hook_installer_branches()`: `ensure_reference_transaction_hook()` dönüş değerlerini (`not_git`, `ignored`, `installed`, `unchanged` + `chmod 0644` onarımı, `updated` + çevre yorum korunumu, dizin ve sembolik bağ çakışması, ters `END`-önce-`START` işaretçi, eşzamanlı `threading.Barrier(2)` iş parçacığı yarışı ve `#!/bin/sh`, `#!/usr/bin/env -S bash`, shebang'sız, boş gövde, bozuk START-only işaretçi ve `#!/bin/zsh`) doğrudan doğrular.
- **Neden Değişti / Ne Üretildi?:** Tüm yeni bypass kapatma kurallarını, kenar durum düzeltmelerini ve gerçek Git `reference-transaction` yürütme davranışını regresyonlara karşı kilitlemek için eklendi.

### `tests/test-sidecar-daemon.sh` — [GÜNCELLENDİ] (`Sidecar Daemon Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** `test_faz2_bypass_and_virtual_branch_daemon_parity()` testi eklendi (`run_tests` toplamını `19`'dan `20`'ye çıkardı). Canlı Unix soketi üzerinden çalışan `daemon.py` (`HARNESS_DAEMON_SOCK`) ile soğuk fallback (`HARNESS_DISABLE_DAEMON=1`) yollarını `bash -c`, `eval`, `$x`, `"$x"`, `bash -c --`, `bash -O extglob -c`, `git -c`, `gh api`, `curl`, `git checkout main && git merge feat/x`, `git checkout -t origin/main && git merge feat/x` ve izinli `bash -c 'git status'` üzerinde tam JSON eşitliği (`assert_eq "$off_out" "$on_out"`) ile test eder.
- **Neden Değişti / Ne Üretildi?:** `pre-command-guard.sh` ile `harness-daemon` arasındaki Faz 2 karar paritesini uçtan uca kanıtlamak için eklendi.

### `tests/test-utilities.sh` — [GÜNCELLENDİ] (`Yardımcı Betik Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** `test_harness_doctor_git_hooks_and_core_hooks_path_check()` testi eklendi (`run_tests` toplamını `11`'den `12`'ye çıkardı). Hook yokken (`WARN`, `healthy: true`), standart harness hook'u kuruluyken (`OK`), zincirli kullanıcı hook'u varken (`INFO`), `git config core.hooksPath /tmp/evil-hooks` ayarlıyken (`FAIL`, `healthy: false`, `exit 1`) ve Python hook varken (`WARN`) `harness-doctor.sh --json` çıktısını doğrular.
- **Neden Değişti / Ne Üretildi?:** `run_doctor_checks` içine eklenen `git_hooks` ve `core.hooksPath` bütünlük denetimlerinin tüm durum dallarını doğrulamak için eklendi.

---

## 4. Kritik İş Mantığı, Kenar Durumlar (Edge Cases) ve Hata Yönetimi

| Senaryo / Kenar Durum | Sistemin Davranışı ve Korunan Kural (*Invariant*) | Üretilen Hata / Yanıt Sözleşmesi |
| :--- | :--- | :--- |
| **Çift tırnak içi komut genişletme (`x=gh; "$x" pr create`, `"$(echo gh)"`, `` "`echo gh`" ``)** | `_scan_words_with_expansion` `in_double` içindeki kaçışsız `$` ve `` ` `` karakterlerinde `has_expansion=True` üretir; tek tırnak (`'$x'`) ve ters eğik çizgi (`\$x`) korunur; argüman konumları (`git commit -m "echo $HOME"`) taranmaz. | `decision: "deny"` (`Blocked dynamic variable or command substitution in command position`) |
| **`bash -c -- '<cmd>'`, `-c -` ve `bash -O <opt> -c '<cmd>'`** | `_extract_shell_c_payload` `-O`/`+O`, `-o`/`+o`, `--rcfile`, `--init-file` seçeneklerini 2 token atlar, `saw_c=True` sonrası `--`/`-` ayırıcısından ilk operandı payload olarak döndürür. | Payload özyinelemeli açılır (`gh pr create` yakalanıp `deny` alır) |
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
| `tests/test-command-hooks.sh` (`18/18`) | Tüm shell `-c`, `-c --`, `-O`, `eval`, `source <(...)`, `$x`/`"$x"`/`"$(...)"`, `xargs`, `git -c`, `GIT_CONFIG_*`, `git config` (`core.hooksPath`/`alias.*`), `gh api`, `curl`/`wget` bypass vektörleri, `virtual_branches` + `pushd` + `-t`/`--track` ve `reference-transaction` (`--no-verify` engeli, `master`/`@{upstream}`, `pull --ff-only`, user chaining, `set -e`, installer dönüş dalları) doğrulandı. | `PASS` |
| `tests/test-sidecar-daemon.sh` (`20/20`) | `test_faz2_bypass_and_virtual_branch_daemon_parity` ile canlı Unix soketi daemon (`activeWorkspaces` yükselişi ve `/hook/session-start` + read-only `OSError` dahil) ve `HARNESS_DISABLE_DAEMON=1` cold fallback JSON çıktılarının birebir eşitliği doğrulandı. | `PASS` |
| `tests/test-utilities.sh` (`12/12`) | `test_harness_doctor_git_hooks_and_core_hooks_path_check` ile `WARN`/`OK`/`INFO`/`FAIL` (göreli/mutlak `core.hooksPath`, `chmod 0644`, güncel olmayan kanca bloğu, git olmayan dizin) durumları doğrulandı. | `PASS` |
| `tests/test-plugin-bundle.sh` (`3/3`) | Dinamik hook kurulumu sayesinde çekirdek eklenti dosya sayısının `54` değerinde korunduğu ve tüm sözleşmelerin geçtiği doğrulandı. | `PASS` |
| `tests/test-edit-and-session-hooks.sh` (`14/14`), `tests/test-manifest.sh` (`11/11`), `tests/test-rules-and-agents.sh` (`3/3`), `tests/test-stamp-and-common.sh` (`18/18`), `tests/test-subagent-and-stop-hooks.sh` (`17/17`) | Mevcut tüm kanca, manifest, kural, damga ve swarm sözleşmelerinde sıfır regresyon kanıtlandı. | `PASS` |

### Çalıştırılan Komutlar ve Çıktı Özetleri
- **Statik Analiz (`shellcheck`):**
  - Komut: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh`
  - Gerçek Çıktı Özeti: `exit 0` (`0` uyarı, `0` hata).
- **Tam Depo Test Koşusu (macOS `/bin/bash`):**
  - Komut: `/bin/bash tests/run-all.sh`
  - Gerçek Çıktı Özeti: **Overall Result: `9 passed, 0 failed, 9 total`** (toplam `116` birim/entegrasyon testi `PASS`, `0` hata).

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
