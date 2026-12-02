# Tasarım Spesifikasyonu: Faz 2 — Shell Sarmalayıcı Bypass Kapatma, Sanal Dal Takibi ve Git `reference-transaction` Kancası

**Tarih:** 2026-11-30  
**Dal:** `feat/faz2-shell-bypass-and-git-hook` *(Faz 1 sonrası)*  
**Durum:** Onaylandı ve Uygulandı  
**Kapsam:** `scripts/lib/harness_core.py`, `scripts/hooks/common.sh`, `scripts/stamp-gate.sh`, `sidecars/harness-daemon/daemon.py`, `agents/security-reviewer.md`, `rules/AGENTS.md`, `skills/pre-pr-readiness/SKILL.md`, `tests/test-command-hooks.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-utilities.sh`, `tests/test-stamp-and-common.sh`, `tests/test-rules-and-agents.sh`

---

## 1. Niyet (Intent) ve Problem Tanımı

Remote tanımlı bir test deposunda (`feat/x` dalı, `HARNESS_DISABLE_DAEMON=1`) yapılan canlı testlerde düz `gh pr create --fill` ve `git push origin HEAD:main` doğru biçimde **`deny`** alırken, aşağıdaki komutların tamamı **`allow`** dönmektedir:

- `bash -c 'gh pr create --fill'`
- `sh -c 'git push origin HEAD:main'`
- `eval "gh pr create --fill"`
- `x=gh; $x pr create --fill`
- `git checkout main && git merge feat/x`
- `git -c core.hooksPath=/tmp/empty commit -m x`
- `gh api repos/o/r/pulls -X POST -f head=feat/x -f base=main`
- `curl -X POST https://api.github.com/repos/o/r/pulls`

Mevcut `scripts/lib/harness_core.py` içinde `cd` ve `git -C` takibi (`iter_command_segments_with_possible_cwds` ve `_parse_git_invocation`) halihazırda mevcuttur; ancak iç içe kabuk (`-c`), dinamik komut ikamesi, Git config üzerinden hook devre dışı bırakma, GitHub API yazma uç noktaları, `&&`/`;`/`||` boyunca sanal dal değişimi (`git checkout`/`git switch`) ve Git çekirdek düzeyinde ikinci koruma katmanı eksiktir.

---

## 2. Mimari Akış (Çift Katmanlı Koruma)

```mermaid
flowchart TD
    Cmd["run_command Komutu"] --> Pre["PreToolUse: pre-command-guard.sh"]
    Pre --> Parse["Özyinelemeli Shell Ayrıştırıcı (bash/sh/zsh/dash -c, derinlik <= 3)"]
    Parse --> Direct["Doğrudan Deny Kuralları (eval, $var, xargs, git -c, gh api, curl/wget POST)"]
    Direct --> Virt["Sanal Durum Takibi (cd, pushd, git -C, checkout/switch -> Etkin Dizin + Etkin Dal)"]
    Virt --> Gates["Gate 1-4 Değerlendirmesi (Daemon = Cold Fallback Parity)"]
    Gates -->|allow| Exec["Git / Shell Yürütme"]
    Exec --> GitHook["2. Katman: Git reference-transaction Hook (prepared aşaması)"]
    GitHook -->|refs/heads/main != origin/main| Block["Git Ref Güncellemesi Reddedilir (--no-verify ile atlatılamaz)"]
    GitHook -->|fast-forward / diğer dallar| CommitOK["Başarılı"]
```

---

## 3. Hedefler, Kapsam Dışı ve Anti-Hedefler

### Hedefler
- Önce tüm bypass komutlarını ve regresyon vektörlerini `tests/test-command-hooks.sh` içine `deny` beklentisiyle ekleyip mevcut kodda FAIL olduklarını görmek.
- `bash`/`sh`/`zsh`/`dash`/`ksh`/`mksh`/`ash`/`csh`/`tcsh`/`fish` `-c` (ve `fish -C` / `--command` / `--init-command`) alt kabuk yüklerini özyinelemeli olarak ayrıştırıp tüm kapılardan geçirmek (derinlik sınırı `3`; `> 3` veya `--rcfile`/`--init-file` başlatma dosyası bayrakları ise doğrudan `deny`).
- Aşağıdaki kaçış vektörlerini doğrudan `deny` etmek:
  - `eval`, `builtin`/`command`/`exec`/`env`/`sudo`/`time`/`nice` sarmalayıcı kaçışları ve sarmalayıcı bayraklarında küme/glob kullanımı
  - `source <(...)`, `. <(...)`, `source /dev/stdin`, `/dev/fd/*`, `bash -s` ve boru/heredoc/here-string ile kabuğa dinamik komut besleme
  - Tırnaksız veya çift tırnaklı komut konumunda `$var`, `${var}`, `$(...)`, `` `...` ``, `$'...'` ANSI-C ve `$"..."` yerel ayar dizgileri + özyinelemeli `\<satır sonu>` birleştirmeleri
  - Aritmetik indeks ikamesi yönlendirmeleri (`$((x))`, `(( x ))`, `let`, `declare -i`) ve korumalı ortamlara (`GIT_CONFIG_*`, `BASH_ENV`, `ENV`, `PS4` vb.) yazan `printf -v` / `read`
  - `xargs` (`-I`, `-J`, `--process-slot-var` dahil) ile `git`, `gh`, `sh`, `bash`, `zsh`, `dash`, `curl`, `wget` vb. çağrıları
  - `git -c` / `--config-env` / `git config` (`alias.*`, `core.hooksPath`, `include.path`, `push.default`, `remote.*.push`, `branch.*.merge` vb.) ve `git --exec-path`, `--attr-source`, `--git-dir` / `GIT_DIR` / `GIT_WORK_TREE` yönlendirmeleri
  - `git push` (`--all`, `--mirror`, `--branches`, `:`, wildcard refspec, `-fo`), `git merge` (`--no-ff` öncelik sırası) ve `gh pr -R owner/repo create` / `gh alias set|import`
  - `gh api` ile `pulls`, `merges`, `refs` (ve `graphql` mutasyonları) uç noktalarına yazma (`POST`/`PUT`/`PATCH`/`DELETE` veya örtük yazma bayrakları `-f`, `-F`, `--raw-field`, `--input`)
  - `curl` / `wget` ile `api.github.com` adresine `POST`/`PUT`/`PATCH`/`DELETE` (açık `-X`/`--request`/`--method` veya örtük `-d`/`--data*`/`--expand-data*`/`-F`/`--post-data`, `--no-get`, `--no-globoff`, `--variable`/`--expand-url`, `{a,b}` URL kümesi, `wget -e`/`--execute`/`--config` ve `-K`/yönlendirme TOCTOU)
- Zincirlenmiş komutlarda (`&&`, `;`, `||`) `cd`, `pushd`, `popd`, `CDPATH` (`CDPATH+=`), `env -C`/`sudo -D`, `git -C <dir>`/`--git-dir`, `git checkout <b>` ve `git switch <b>` ifadeleriyle hem **etkin dizin** hem **etkin dal** sanal durumunu güncelleyip merge/push/commit kapılarını bu öngörülen duruma göre çalıştırmak.
- `session-start` üzerinden her Git deposunun ortak `.git/hooks/` dizinine (linked worktree'ler dahil) idempotent biçimde `reference-transaction` kancası (non-`origin` uzak depo ref yedeği `refs/remotes/*/<branch>` dahil) kurmak ve `harness-doctor` ile hook varlığını + `core.hooksPath` bütünlüğünü denetlemek.
- Daemon ve cold fallback (`HARNESS_DISABLE_DAEMON=1`) yollarının tüm yeni kurallarda birebir aynı sonucu vermesini parity testleriyle güvenceye almak.

### Kapsam Dışı
- `.harness/` dizini yazma koruması ve HMAC damga doğrulaması (Faz 3).
- Genel değişken veri akışı çözümlemesi (taint analysis) yapan tam bir POSIX/Bash yorumlayıcısı yazmak (komut konumundaki dinamik ikameler, korumalı ortam atamaları ve aritmetik indeks enjeksiyonları deterministik kurallarla reddedildiği için tam interpreter gerekmez).

### Anti-Hedefler
- Kullanıcının önceden var olan kendi `reference-transaction` hook'unun üzerine yazıp silmek (mevcut hook varsa zincirlenir).
- Uzak deposu (`remote`) olmayan yerel-only test/hobi repolarında `reference-transaction` üzerinden normal yerel dallanmayı veya mevcut `git merge` davranışını bozmak.

---

## 4. Teknik Tasarım Ayrıntıları

### 4.1 Özyinelemeli `-c` Ayrıştırma ve Doğrudan Deny Kuralları
- `scripts/lib/harness_core.py` içinde mevcut segment ayrıştırıcısı tek bir paylaşılan özyinelemeli değerlendirme katmanı ile sarmalanır (`_expand_shell_c_segments(...)`, tekil `_tokenize_raw_segments_with_heredocs` ve `_parse_segment_wrappers` üzerinde).
- `bash`, `sh`, `zsh`, `dash`, `ksh`, `mksh`, `ash`, `csh`, `tcsh`, `fish` (ve `/bin/bash`, `/usr/bin/env bash` vb. sarmalayıcılar + `fish -C`/`--command`/`--init-command`) `-c` veya `-lc` gibi birleşik kısa bayraklarla (`-ec`, `-xc`) verildiğinde payload string'i `depth + 1` ile yeniden ayrıştırılır. `depth > 3` olduğunda veya `--rcfile`/`--init-file` başlatma bayrağı kullanıldığında değerlendirme doğrudan `{"decision": "deny", "reason": "..."}` döner.
- Komut konumundaki `$var`, `${var}`, `$(...)`, `` `...` ``, `$'...'` ANSI-C ve `$"..."` yerel ayar dizgilerinin tespiti tırnaksız veya çift tırnaklı komut adı token'ında uygulanır (`git commit -m "echo $HOME"` gibi argüman içi metinlerde false-positive üretmez); ayrıca aritmetik indeks ikamesi yönlendirmeleri (`echo $((x))`, `(( x ))`, `let`, `declare -i`) ve korumalı ortam anahtarlarına (`GIT_CONFIG_*`, `BASH_ENV`, `ENV`, `PS4` vb.) yazan `printf -v` / `read` reddedilir.
- `gh api` analizinde uç nokta yolu normalleştirilip `pulls`, `merges`, `git/refs` / `refs` (ve `graphql` mutasyonları) eşleşmesi ve yazma metodu (`GET`/`HEAD` dışı veya gövde bayrağı) kontrol edilir; ayrıca `gh pr -R <repo> create` ve `gh alias set|import` engellenir.
- `reference-transaction` kancasında `origin/<branch>` ve `@{upstream}` boşsa diğer uzak depoların (`refs/remotes/*/<branch>`) öngörülen ref yedeği `git for-each-ref` ile taranır.

### 4.2 Sanal Durum Takibi (`Etkin Dizin` + `Etkin Dal`)
- `iter_command_segments_with_possible_cwds` genişletilerek `pushd` da `cd` gibi dizin yığınıyla izlenir.
- `evaluate_pre_command` içinde her çalışma alanı (`seg_ws`) için bir `virtual_branches: dict[str, set[str]]` haritası tutulur (başlangıçta `get_branch_name(seg_ws)`).
- Bir segment `git checkout <branch>` veya `git switch <branch>` (bayrakları ve `-b`/`-c` yeni dal argümanlarını doğru ayrıştırarak; dosya checkout'u `git checkout -- <file>` ile karıştırmadan) içerdiğinde `virtual_branches[ws_key]` güncellenir:
  - Yalnızca koşulsuz `&&` sonrasında yeni dal aktif kabul edilir.
  - `;`, `||` veya belirsiz akışta muhafazakâr yaklaşımla olası dallar birleşimi (`{"feat/x", "main"}`) korunur; herhangi biri `main`/`master` ise koruma tetiklenir.

### 4.3 Git Seviyesinde İkinci Katman: `reference-transaction`
- **Kurulum (`session-start`):** `git rev-parse --git-common-dir` ile ortak `.git/hooks` yolu bulunur (tüm linked worktree'leri otomatik kapsar). `.harness-ignore` yoksa idempotent olarak `hooks/reference-transaction` kurulur.
- **Zincirleme Güvenliği:** Eğer hedefte harness'a ait olmayan bir `reference-transaction` dosyası zaten varsa üzerine yazılmaz; kullanıcı kancası `reference-transaction.user` olarak yedeklenmez/bozulmaz, bunun yerine mevcut betiği bozmadan ya harness bloğu sentinel ile ayrılmış wrapper'a alınır ya da kullanıcı betiği ilk olarak çağrılıp çıkış kodu korunur. Kullanıcı hook'u saptandığında `harness-doctor` çıktısında `INFO`/`WARN` olarak raporlanır.
- **Hook Mantığı (`prepared` aşaması):**
  1. Yalnızca `$1 == "prepared"` olduğunda stdin'deki `<old_oid> <new_oid> <ref_name>` satırları okunur (diğer aşamalar `committed`/`aborted` → `exit 0`).
  2. Depoda yapılandırılmış bir `remote` yoksa (`git remote` boşsa) mevcut yerel-only davranış korunur → `exit 0`.
  3. `ref_name` değeri `refs/heads/main` (veya `refs/heads/master`) ise ve `new_oid` sıfır OID değilse:
     - `refs/remotes/origin/main` (veya `origin/master` / mevcut remote tracking ref) OID'si okunur.
     - `new_oid != remote_oid` ise stderr'e açıklayıcı mesaj basılıp **`exit 1`** dönülür. Böylece `git pull` / `git fetch && git merge --ff-only origin/main` serbest kalırken, yerel `git commit` ve yerel `git merge` `--no-verify` ile bile engellenir.
- **`harness-doctor` Denetimi:** `core.hooksPath` yapılandırılmışsa (ve `.git/hooks` dışına çekilmişse) `WARN`/`FAIL` üretir ve `reference-transaction` kancasının kurulu/zincirli olup olmadığını doğrular.

### 4.4 Üretim Odaklı `securityTreeSha` ve Artımlı Güvenlik Yeniden Denetimi (`auditedHeadOid`)
- **`compute_security_tree_sha(workspace, ref="HEAD")` (`scripts/lib/harness_core.py` & `harness_security_tree_sha` `scripts/hooks/common.sh`):** Yalnızca çalışma zamanı, koruma, kural, ajan, kanca ve eklenti yüzeylerini deterministik biçimde hash'ler; `tests/*`, `docs/superpowers/*`, `docs/walkthroughs/*`, `docs/canon/*`, `docs/parking-lot.md` ve `README.md` yollarını dışarıda bırakır.
- **Damga Ayrımı:** `canon-pass.json`, `tdd-pass.json` ve `ui-pass.json` tazelik denetiminde `codeTreeSha` kullanmayı sürdürür; `security-pass.json` ise `verify_pr_stamps()`, yerel `git merge` kapısı ve `harness-daemon` `tree-state.json` önbelleğinde `securityTreeSha` üzerinden doğrulanır. Böylece yalnızca test veya doküman commit'leri yapıldığında mevcut geçerli `security-pass.json` bozulmaz.
- **Artımlı Delta Kapsamı (`auditedHeadOid` + `mergeBaseOid`):** `stamp-gate.sh security` hem `PASS` hem `FAIL` durumlarında (izlenen `.harness-stamps/` dosyası oluşturmadan `.harness/state/<slug>/security-pass.json` içine) `auditedHeadOid` ve `mergeBaseOid` kaydeder; isteğe bağlı `--audited-head` bayrağı geçmiş bir ata commit üzerindeki temel bulgu sayısının tohumlanmasına (`PASS` engeli korunarak) izin verir.
- **`stamp-gate.sh security-scope`:** Mevcut `auditedHeadOid` geçerli `HEAD`'in atasıysa (`git merge-base --is-ancestor`) ve `merge-base <base> HEAD` değişmemişse `mode: "incremental"` (`diffRange: "<auditedHeadOid>..HEAD"` + önceki açık bulgular + `changedSecurityFiles`) döndürür; ilk denetim, amend/rebase (`non_ancestor_head`) veya taban dal ilerlemesi (`merge_base_changed`) durumlarında tam `<base>..HEAD` kapsamına geri düşer.
- **Yüzey Hizalaması:** `agents/security-reviewer.md`, `rules/AGENTS.md` (§10, `< 8 KB` sınırı korunarak) ve `skills/pre-pr-readiness/SKILL.md` artımlı `security-scope` + `securityTreeSha` protokolüne göre güncellenir; `daemon.py` sağlık imzasına `.git/config` ve `.git/hooks/reference-transaction` mtime takibi eklenir.

---

## 5. TDD Doğrulama Planı ve Kabul Kriterleri

### Önce FAIL Testleri
1. `tests/test-command-hooks.sh` içine 5 temel bypass + `xargs`, `git -c`, `git config core.hooksPath`, `gh api`, `curl`/`wget` POST senaryoları `deny` beklentisiyle eklenir ve mevcut kodda FAIL ettiği doğrulanır.
2. Daemon açık ve `HARNESS_DISABLE_DAEMON=1` kapalı modlarında parity testleri yazılır.
3. Temp remote'lu Git deposunda `reference-transaction` kancasının `git commit` ve `git merge --no-verify` girişimlerini reddedip `git pull --ff-only` işlemine izin verdiği test edilir.
4. `tests/test-stamp-and-common.sh` içinde `tests/*` ve `docs/*` değişikliklerinin `security-pass.json` damgasını bozmadığı, `scripts/*`/`sidecars/*`/`rules/*`/`agents/*`/`hooks/*` değişikliklerinin ise bozduğu ve `security-scope` artımlı/rebase geri dönüş dalları TDD ile doğrulanır.

### Kabul Kriterleri
- Tüm yeni bypass komutları hem daemon üzerinden hem cold fallback üzerinden `deny` döner.
- `git checkout main && git merge feat/x` (ve `git switch main && git push`) sanal dal takibiyle `deny` alır.
- `reference-transaction` hook'u yerel `main` ilerletme girişimlerini `--no-verify` olsa dahi Git düzeyinde reddeder; remote'suz repolarda mevcut davranışı bozmaz; kullanıcı hook'u varsa zincirler.
- `securityTreeSha` yalnız test/doküman değişiminde kararlıdır; `security-scope` artımlı ve tam kapsam geri dönüş kurallarını (`ancestor_same_merge_base`, `non_ancestor_head`, `merge_base_changed`) eksiksiz uygular.
- `tests/run-all.sh` üzerindeki tüm mevcut + yeni testler `PASS` ve `exit 0` döner (`rules/AGENTS.md < 8 KB`, core bundle `54` dosya).

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Daemon / Fallback Parity** | Arka plan Unix socket daemon'ı ile yerel Python fallback motorunun aynı girdiye birebir aynı kararı üretmesi güvencesi. |
| **Fast-Forward Merge** | Hedef dal geçmişini ek merge commit'i oluşturmadan doğrudan uzaktaki referans commit'ine ilerleten birleştirme. |
| **Process Substitution (`<(...)`)** | Kabuğun bir komutun çıktısını geçici dosya tanımlayıcısı üzerinden başka bir komuta dosya gibi sunması sözdizimi. |
| **`reference-transaction`** | Git'in referans güncellemelerini (`commit`, `merge`, `reset`, `update-ref`) `prepared`, `committed` ve `aborted` aşamalarında yakalayan ve `--no-verify` ile atlatılamayan çekirdek hook'u. |
| **Virtual Branch State (Sanal Dal Durumu)** | Zincirlenmiş kabuk komutları yürütülmeden önce `checkout`/`switch` adımlarının sonraki komutlara etkisini öngören durum takibi. |
| **Incremental Security Delta (`auditedHeadOid`)** | Daha önce tam denetimden geçmiş bir ata commit'ten (`auditedHeadOid`) güncel `HEAD` ucuna kadar yalnız değişen güvenlik yüzeylerini ve kapanan bulguları denetleyen artımlı tarama kipi. |
| **`securityTreeSha`** | Testler ve dokümanlar dışlanarak yalnız çalışma zamanı, kural, ajan, kanca ve eklenti dosyaları üzerinden hesaplanan deterministik Git ağaç SHA özeti. |
