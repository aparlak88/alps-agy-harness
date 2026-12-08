# Tasarım Spesifikasyonu: Birleşik Pre-PR İnceleme Kapısı, 2 Turlu Devre Kesici, `quick_fix` Muafiyeti ve Swarm Tasfiyesi

**Tarih:** 2026-12-08  
**Durum:** Taslak (Onay Bekliyor)  
**Kapsam:** `alps-agy-harness` (`scripts/lib/harness_core.py`, `scripts/stamp-gate.sh`, `sidecars/harness-daemon/daemon.py`, `rules/AGENTS.md`, `skills/{harness-orchestrator,pre-pr-readiness,review-pr,domain-canon}/SKILL.md`, `skills/pre-pr-readiness/templates/walkthrough-template.md`, `agents/{canon-auditor,security-reviewer,pr-auditor}.md`, `README.md` ve `tests/*.sh`)

---

## 1. Niyet (Intent) ve Problem Tanımı

Mevcut `alps-agy-harness` (`v1.3.2`) yaşam döngüsünde iki büyük karmaşıklık ve sürtünme kaynağı bulunmaktadır:

1. **Pre-PR & Post-PR Kaskad Döngüsü:**
   - Pre-PR aşamasında sırayla `canon-auditor` (`canon-pass.json`), `security-reviewer` (`security-pass.json`), `stamp-gate.sh review --kind tdd` (`tdd-pass.json`) ve koşullu `impeccable` (`ui-pass.json`) çalıştırılmaktadır.
   - Herhangi bir denetçi bulgu ürettiğinde yapılan düzeltme commit'i `codeTreeSha` (ve üretim dosyalarında `securityTreeSha`) özetini değiştirdiği için daha önce `PASS` almış damgalar bayatlamakta (`stale`) ve önceki denetçilerin tekrar tekrar koşmasına (**domino etkisine**) yol açmaktadır.
   - Mühendislik PR rehberi (`docs/walkthroughs/*.md`) incelemelerden **önce** yazıldığı için inceleme sırasında yeni bir test veya dosya eklendiğinde `validate_walkthrough()` dosya kapsama kontrolü de bozulmaktadır.
   - Üst tur sınırı (*circuit breaker*) bulunmadığından LLM inceleyicilerin her turda yeni kenar-durum talepleri üretmesiyle `10+` turluk düzeltme sarmalları oluşmakta; en küçük `quick_fix` görevleri dahi aynı ağır törene girmektedir.
2. **Swarm Koordinatör / İşçi / Kota Kurtarma Yükü ve Kontrol Parçalanması:**
   - Swarm modunda koordinatörü kısıtlamak için `harness_core.py`, `daemon.py`, `stamp-gate.sh`, kurallar ve testler genelinde ~1.500+ satırlık özel kabuk ayrıştırıcı, ortam değişkeni süzgeci, `swarm-coordinator.json` ve `swarm-quota-wait.json` watchdog katmanı taşınmakta; buna karşın işçilerin (`implementer`, `planner`, `integrator`) faz sınırları yalnızca yumuşak prompt başlıklarıyla tutulabilmektedir.

Bu tasarım:
1. **Swarm kullanımını fiziksel olarak kapatır** (`"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` hatasıyla keser) ve tüm Swarm koordinatör, işçi sözleşmesi ve kota kurtarma kodlarını harness'tan tamamen kaldırarak kullanıcıyı her zaman deterministik **Faz 2 (`jev_classify`)** akışına yönlendirir.
2. **Pre-PR incelemelerini tek bir birleşik `claude -p` CLI kapısında (`pr-review-pass.json`) toplar**, **maksimum 2 turlu deterministik bir devre kesici** kurar, **Walkthrough üretimini kod tamamen donduktan en sona taşır**, **`jev_classify` `quick_fix` görevlerine tam Pre-PR ve Walkthrough muafiyeti** tanır ve **PR açıldıktan sonra `stop-gate.sh` ile çalışan otomatik `review-pr` (`pr-auditor`) denetimini tek geçişli (single-pass) olarak korur**.

---

## 2. Hedefler, Kapsam Dışı (Non-Goals) ve Anti-Hedefler

### Hedefler (Goals)
- **Swarm Desteğinin Tamamen Kaldırılması ve Sert Fiziksel Engelleme:**
  - `hooks.json` içindeki `PreToolUse` (`invoke_subagent|swarm|run_workflow`) eşleşmesi korunur; `evaluate_pre_subagent` içinde `tool_name == "swarm"` olan **her** çağrı (`add`, `title`, `status`, `models`, `model`, `kill` dahil, `.harness-ignore` yoksa) koşulsuz olarak şu yanıtla reddedilir:
    ```json
    {
      "decision": "deny",
      "reason": "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."
    }
    ```
  - `SessionStart` (`build_session_start_payload`) sırasında `HOOK_INPUT.lastUserInput` içinde `/swarm` algılanırsa sistem mesajına `[SWARM UNSUPPORTED]` uyarısı enjekte edilir; `rules/AGENTS.md` ve `skills/harness-orchestrator/SKILL.md` ajanın derhal `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` mesajını gösterip Swarm başlatmadan durmasını emreder. Böylece tüm işler standart **Faz 2 (`jev_classify`)** rotaları üzerinden yürütülür.
  - `harness_core.py`, `daemon.py`, `stamp-gate.sh`, `AGENTS.md`, `SKILL.md` dosyaları, `README.md` ve test paketlerindeki tüm Swarm koordinatör kabuk süzgeçleri, `SWARM_*` prompt başlıkları, `swarm-coordinator` ve `swarm-quota` alt komutları ve arka plan kota uyandırma (`attempt_swarm_quota_resume`) mantığı tamamen silinir.
- **Tek Birleşik Pre-PR LLM Kapısı (`pr-review-pass.json`):**
  - Ayrı `canon-pass.json`, `security-pass.json` ve `tdd-pass.json` PR açma / yerel merge zorunlulukları kaldırılarak tek bir **`stamp-gate.sh review --kind pre-pr --auto-stamp`** kapısında birleştirilir.
  - Birincil sağlayıcı yerel **`claude -p`** (salt-okunur `--permission-mode plan --no-session-persistence --tools Read,Grep,Glob`) olur; `claude` CLI ulaşılamaz veya hatalıysa mevcut şeffaf **`exit 42`** protokolüyle kullanıcıya sebep açıklanıp Antigravity modelleri sorulur ve **30 saniyelik `schedule(DurationSeconds=30, TimerCondition="any")`** sonrasında `agy -p` fallback çalıştırılır.
  - Tek geçişte 3 alanı birlikte denetler: (1) Domain Canon (`glossary`, `flows`, `lessons`), Clean Architecture sınırları, İngilizce `REMEDIATION:` fitness kuralları, `allowedFiles` kapsam kilidi ve YAGNI / Rule of Three; (2) 7-Yüzey Güvenlik (Authn/Authz/IDOR/fail-closed, enjeksiyon/cache-key, secret/`RequestUri` sızıntısı, serileştirme, Firebase kuralları, mobil Keychain/Keystore, CI/CD SHA pinleme); (3) Kod/betik dosyası değiştiyse TDD davranışsal test kapsamı (salt doküman PR'larında TDD bölümü otomatik `N/A` olur).
- **Deterministik Ön Kontroller (LLM Döngüsü Dışı):**
  - Birleşik Pre-PR incelemesinden önce `run-quiet.sh` ile derleme/test geçişi ve UI/Frontend dosyası değişmiş + `impeccable` kuruluysa deterministik `stamp-gate.sh ui` (`ui-pass.json`) çalıştırılır.
- **Toplu Düzeltme (Batch Fix) + Maksimum 2 Tur Devre Kesici (`maxRounds = 2`):**
  - **1. Tur (Tam Denetim):** Tüm bloklayıcı (`Critical` ve `Important`) bulgular tek raporda toplanır. `PASS` ise doğrudan `pr-review-pass.json` yazılır. `FAIL` ise ajan tüm bulguları **tek bir toplu düzeltme diliminde** giderip commit eder.
  - **2. Tur (Yalnızca Regresyon ve Kapanış Kontrolü):** Dalda tamamlanmış 1. tur kaydı varken yeni bir `codeTreeSha` üzerinde çağrıldığında inceleyici otomatik olarak **Regresyon Moduna** geçer: yalnızca 1. turdaki `Critical`/`Important` bulguların kapanıp kapanmadığını ve `<round1HeadOid>..HEAD` farkının yeni bir `Critical`/`Important` güvenlik veya çalışma zamanı hatası sokup sokmadığını doğrular; dokunulmamış kod üzerinde yeni stil, soyutlama veya spekülatif kenar-durum testi icat etmesi açıkça yasaklanır.
  - **Devre Kesici (`exit 43`):** 2. tur sonunda karar hâlâ `FAIL` ise (veya `completedRounds >= 2` iken 3. kez çağrılırsa) CLI **`exit 43`** (`status: "circuit_breaker_tripped"`) döner. Ajan otomatik düzeltme/inceleme döngüsünü derhal durdurup kalan bulguları kullanıcıya sunar.
- **Kod Donması Sonrası Walkthrough Sıralaması:**
  - `docs/walkthroughs/YYYY-MM-DD-<konu>.md` üretimi ve `docs/parking-lot.md` temizliği, `pr-review-pass.json` (ve varsa `ui-pass.json`) damgaları alınıp kod tamamen donduktan **sonra**, `gh pr create` öncesindeki son adım olarak tek seferde yapılır (`compute_code_tree_sha` bu iki yolu hariç tuttuğu için damgalar bozulmaz).
- **`quick_fix` Tam Pre-PR ve Walkthrough Muafiyeti:**
  - `jev_classify` görevi `quick_fix` olarak sınıflandırdığında ajan `./scripts/stamp-gate.sh track --class quick_fix` (veya `./scripts/stamp-gate.sh quick-fix`) komutuyla `.harness/state/<branch-slug>/track.json` yazar.
  - Dosya veya satır sayısına bakılmaksızın `track == "quick_fix"` olan dallarda `verify-pr-stamps`, `gh pr create` ve yerel `git merge` kapıları `pr-review-pass.json`, `ui-pass.json` ve `docs/walkthroughs/*.md` zorunluluklarından **tamamen muaftır** (temiz çalışma ağacı `git status --porcelain`, `main`/`master` dal kilidi ve değiştirilen `.md` dokümanlarında `## Teknik Terimler Sözlüğü` kontrolü devam eder).
- **Otomatik ve Tek Geçişli Post-PR `review-pr` (`pr-auditor`):**
  - `gh pr create` sonrasında `post-command-hooks.sh` yine `pr-audit-pending.json` yazar ve `stop-gate.sh` oturum kapanmadan önce otomatik `review-pr` (`pr-auditor`) denetimini tetikler (`quick_fix` dahil tüm PR'larda).
  - Post-PR denetimi kesin olarak **tek geçişlidir (single-pass)**: `pr-auditor` 7 boyutlu incelemesini tamamlayıp `stamp-gate.sh clear-pr-audit` çalıştırır (`quick_fix` dallarında Walkthrough boyutunu `N/A (quick_fix exempt)` olarak değerlendirir); `CHANGES_REQUESTED` varsa ana ajan açık PR dalına en fazla tek bir düzeltme commit + `git push` uygulayıp yeniden Pre-PR/Post-PR inceleme döngüsüne girmeden oturumu sonlandırır.

### Kapsam Dışı (Non-Goals)
- Swarm dışındaki Faz 1–4 bileşenlerini (`SessionStart`, `harness-daemon` Unix socket önbellek/graphify/mobil-crash mimarisi, `jev_classify` giriş kapısı, `context7` paket doğrulama kapısı, `pre-edit-guard.sh`, `invoke_subagent` ve `run_workflow` ebeveyn-duyarlı model/AST korumaları) kaldırmak veya yeniden tasarlamak.
- Spec/Plan aşamasındaki `stamp-gate.sh review --kind spec-plan` incelemesini değiştirmek.
- `agents/canon-auditor.md` ve `agents/security-reviewer.md` dosyalarını eklenti paketinden silmek *(Builder Kararı: `entropy-sweep` veya kullanıcının isteğe bağlı manuel derin denetimleri için pakette on-demand uzman ajan olarak korunur; yalnızca zorunlu PR kapısından çıkarılır)*.

### Anti-Hedefler (Anti-Goals)
- Herhangi bir `swarm` eylemine (`status`, `models`, `title`, `add`) kısmi izin vermek; `.harness-ignore` bulunmayan tüm çalışma alanlarında `swarm` aracı istisnasız engellenir.
- Ajanın 2. tur devre kesicisi (`exit 43`) tetiklendikten sonra veya hiç `review --kind pre-pr` çalıştırmadan kendi kendine manuel `pr-review --verdict PASS`, `--reset-rounds`, `--circuit-breaker-override` çağırması ya da `.harness/state/` altındaki korumalı damga dosyalarını doğrudan `write_file`/`edit_file`/`rm`/kabuk yönlendirmesiyle değiştirmesi (`pre-edit-guard.sh` doğrudan yazmayı `deny` eder; `pre-command-guard.sh` manuel `PASS`, sıfırlama, geçersiz kılma ve durum dosyası silme/yönlendirme komutlarını fiziksel `force_ask` onayına bağlar).
- Ajanın `quick_fix` dışı bir sınıfla (`small_change`, `full_project`, `bug_investigation`, `pr_review`, `entropy_sweep`) başlamış bir dalda PR kapısını atlatmak için sonradan sessizce `quick_fix` damgası basması (`track.json` içinde farklı bir sınıf kayıtlıysa, `pre-pr-review.json` oluşmuşsa veya dal farkı / çalışma ağacında `docs/superpowers/{specs,plans}/*` dosyası varsa `quick-fix` damgası `force_ask` kullanıcı onayına tabi tutulur).
- Post-PR `pr-auditor` düzeltmesinden sonra yeni bir Pre-PR veya ikinci bir `pr-auditor` döngüsü başlatmak.

---

## 3. Global Constraints

- **Çalışma Zamanı ve Taşınabilirlik:** Yalnızca Python 3 standart kütüphanesi (sıfır harici Python paketi) ve macOS/Linux uyumlu POSIX / Bash `3.2+` kabuk betikleri.
- **Paket ve Boyut Sınırları:**
  - `rules/AGENTS.md` `< 8192` bayt ve YAML frontmatter içermez.
  - Tüm `skills/*/SKILL.md`, `rules/*.md` ve `agents/*.md` dosyaları `< 24000` bayt Antigravity sınırında kalır.
  - Çekirdek eklenti dosya sayısı `54` olarak korunur (`tests/test-plugin-bundle.sh`).
- **Salt-Okunur CLI İzolasyonu:** `claude -p` ve `agy -p` süreçleri `shell=False`, `HARNESS_REVIEW_TIMEOUT_SEC` (varsayılan `300` sn) zaman aşımı, hassas ortam değişkeni temizliği (`REVIEW_SCRUB_ENV_KEYS`) ve salt-okunur plan modunda çalışır.
- **Kriptografik Ağaç Kilidi:** `pr-review-pass.json` ve koşullu `ui-pass.json`, `compute_code_tree_sha(workspace)` özetiyle (`docs/walkthroughs/*` ve `docs/parking-lot.md` hariç) doğrulanır.

---

## 4. Architectural Decisions (ADR)

### ADR-01: Birleşik Pre-PR Denetim Motoru Olarak `stamp-gate.sh review --kind pre-pr` (`claude -p` + 30 sn `agy -p` Fallback)
- **Durum:** Onaylandı (Kullanıcı Kararı A1)
- **Bağlam:** Pre-PR aşamasında 3 ayrı denetçiyi (`canon-auditor`, `security-reviewer`, `tdd`) tek bir `pr-review-pass.json` kapısında birleştirirken incelemenin Antigravity alt ajanıyla mı yoksa harici CLI ile mi koşulacağı belirlendi.
- **Karar:** Birleşik Pre-PR incelemesi `stamp-gate.sh review --kind pre-pr [--allow-file <path> ...] --auto-stamp` komutuyla birincil olarak `claude -p` (varsayılan profil: `--model opus --effort high`; `exit 42` + 30 sn `schedule` sonrası Antigravity Claude `claude-opus-5-5-high` veya varsayılan Gemini 4 `gemini-4-carbon-high` *— Builder Kararı*) üzerinden çalıştırılır.
- **Elenen Alternatifler:**
  - *Birleşik `pre-pr-reviewer` Antigravity alt ajanı:* Antigravity oturum kotasını hem Pre-PR hem Post-PR'da tüketir ve farklı model ailesi (çift göz) avantajını kaybeder.
  - *Hibrit (`claude -p` + ayrı `security-reviewer` alt ajanı):* İki ayrı damga ve sıralı bayatlama riskini kısmen devam ettirir.
- **Sonuçlar:** Pre-PR'da `claude -p` (Claude ailesi), Post-PR'da otomatik `pr-auditor` (Antigravity + `jev` kalibrasyonu) çalışarak sıfır `subagent-dispatch` töreniyle gerçek çift-göz denetimi sağlanır.

### ADR-02: Deterministik 2 Turlu Devre Kesici (`exit 43`) ve `force_ask` Kilitli Kullanıcı Eskalasyonu
- **Durum:** Onaylandı (Kullanıcı Kararı + Builder Kararı)
- **Bağlam:** LLM inceleyicilerin her turda yeni bulgu üretip sonsuz "bulgu → düzeltme → yeni bulgu" döngüsü yaratması ve salt-okunur CLI'nin (`--tools Read,Grep,Glob`) diff görememesi fiziksel olarak çözülmelidir.
- **Karar:**
  1. `.harness/state/<branch-slug>/pre-pr-review.json` içinde `completedRounds` (`0..2`), `consecutiveErrors` (`0..3`) ve 1. tur `headOid` / bulgu raporu tutulur.
  2. **Diff Dosyası Materyalizasyonu (`ARG_MAX` Güvenli):** `claude -p` ve `agy -p` kabuk komutu çalıştıramadığı için inceleme başlamadan önce Python motoru tam dal farkını `.harness/state/<branch-slug>/pre-pr-diff.patch` dosyasına (2. turda ek olarak `<round1.headOid>..HEAD` farkını `pre-pr-fix-diff.patch` dosyasına) yazar; kısa prompt (< 4 KB) inceleyiciye bu dosyaları `Read` aracıyla okumasını söyler.
  3. **Tur Döngüsü Yaşam Döngüsü:**
     - Önceki döngü `latestVerdict == "PASS"` ile kapanmışsa ve sonradan yeni bir commit ile `codeTreeSha` değişmişse yeni bir 2-turlu inceleme döngüsü başlar (`completedRounds` `0`'a sıfırlanır, 1. Tur tam denetim koşar).
     - `completedRounds == 1` (`latestVerdict == "FAIL"`) iken yalnızca gerçek bir taban dal ilerlemesi / rebase nedeniyle `mergeBaseOid` değişmişse (ve daha önce otomatik rebase sıfırlaması kullanılmamışsa, `rebaseResets < 1`) döngü 1 kez 1. Tur Tam Denetime sıfırlanır; aynı `mergeBaseOid` üzerindeki `git commit --amend` ise devre kesiciyi **sıfırlamaz** ve 2. Tur Regresyon Moduna ilerler.
     - 1. tur `FAIL` sonrası ağaç değişmeden (`codeTreeSha == round1.codeTreeSha`) tekrar çağrı yapılırsa 2. tur harcanmaz; önce toplu düzeltme commit'i istenir (`exit 1`).
  4. **Hata Sınırı (`consecutiveErrors`):** `exit 42` (`claude_unavailable`), kirli çalışma ağacı veya `staleDuringReview` tur hakkı yakmaz; ancak `agy_error`, bozuk `VERDICT_JSON` (`UNKNOWN`) veya ardışık çalıştırma hataları `consecutiveErrors` sayacını artırır ve `consecutiveErrors >= 3` olduğunda sonsuz hata döngüsünü önlemek için `exit 43` ile devre kesici açılır (geçerli bir `PASS`/`FAIL` kararı `consecutiveErrors`'ı `0` yapar).
  5. **2. Tur Regresyon Modu ve `allowedFiles` Birleşimi (Union):** 2. tur otomatik olarak Regresyon Modu prompt'u ile çalışır; 2. turda verilen `--allow-file` argümanları (ör. 1. turun istediği yeni test dosyası) 1. turdaki `allowedFiles` kümesiyle **birleştirilir (union)**. 2. tur da `FAIL` dönerse `circuitBreakerTripped: true` yazılır ve `exit 43` dönülür.
  6. **Tamper-Proof Fiziksel Kilit (Büyük/Küçük Harf Duyarsız):** Manuel `stamp-gate.sh pr-review --verdict PASS`, `--reset-rounds` ve `--circuit-breaker-override` komutları ile `.harness/state/` altındaki korumalı durum, tur raporu ve diff dosyalarını (`pr-review-pass.json`, `pre-pr-review.json`, `pre-pr-review*.md`, `pre-pr-*diff.patch`, `track.json`, `ui-pass.json`, `pr-audit-pending.json`) silen/yönlendiren kabuk komutları (macOS büyük/küçük harf duyarsız yol varyantları dahil) `pre-command-guard.sh` içinde **`decision: "force_ask"`** (ve `pre-edit-guard.sh` içinde doğrudan yazmaya karşı **`decision: "deny"`**) kuralına bağlanır; ayrıca `pr_review_stamp_register` içinde `provider == "manual"` iken veya devre kesici tetiklenmişken (`circuitBreakerTripped == true`) `PASS` yazılması `--circuit-breaker-override --reason <metin>` olmadan reddedilir.

### ADR-03: Dosya/Satır Sınırsız `jev_classify` `quick_fix` Muafiyeti (`track.json`)
- **Durum:** Onaylandı (Kullanıcı Kararı A2)
- **Bağlam:** Küçük düzeltmelerde Pre-PR inceleme ve 2-Mermaid Walkthrough töreninin kaldırılması, ancak `pre-command-guard.sh` kancasının bu muafiyeti deterministik olarak bilmesi gerekmektedir.
- **Karar:** `jev_classify` sonucu `quick_fix` çıktığında çalıştırılan `stamp-gate.sh track --class quick_fix` (kısa yol: `stamp-gate.sh quick-fix`) komutu `.harness/state/<branch-slug>/track.json` dosyasını (`recordedHeadOid` soy doğrulamasıyla birlikte) yazar; herhangi bir dosya veya satır sınırı uygulanmaz. `track == "quick_fix"` (ve `recordedHeadOid` mevcut `HEAD`'in atası) iken `verify-pr-stamps`, `gh pr create` ve yerel `git merge` kapıları Pre-PR damgalarını ve Walkthrough zorunluluğunu atlar. Suistimali önlemek için (1) dalda zaten `quick_fix` dışı bir `track.json` sınıfı kayıtlıysa, (2) `pre-pr-review.json` mevcutsa veya (3) dal farkında (`<base>..HEAD`) ya da çalışma ağacında (`git status --porcelain`) `docs/superpowers/{specs,plans}/*` dosyası varsa `quick_fix` kaydı `pre-command-guard.sh` tarafından `force_ask` onayına tabi tutulur.
- **Elenen Alternatifler:**
  - *`<= 2` dosya ve `<= 60` satır fiziksel eşiği:* Meşru çok-dosyalı mekanik isim/konfigürasyon düzeltmelerini gereksiz yere tam törene sokacağı için kullanıcı tarafından elendi.

### ADR-04: Kod-Donması Sonrası Walkthrough ve Tek Geçişli Post-PR `review-pr`
- **Durum:** Onaylandı
- **Karar:** `pre-pr-readiness` akışında sıralama **(1) Sessiz derleme/test → (2) Koşullu `stamp-gate.sh ui` → (3) Birleşik `stamp-gate.sh review --kind pre-pr --auto-stamp` (maks. 2 tur) → (4) `docs/parking-lot.md` temizliği ve `docs/walkthroughs/*.md` üretimi + commit → (5) `gh pr create`** olarak değiştirilir. `gh pr create` sonrasında `stop-gate.sh` ile tetiklenen `pr-auditor` otomatik çalışmaya devam eder, `quick_fix` dallarında Walkthrough aramaz ve tek geçişte (`clear-pr-audit` + gerekirse tek düzeltme push'u) tamamlanır.

### ADR-05: Swarm Desteğinin Tamamen Tasfiyesi ve Fiziksel `deny` Kapısı
- **Durum:** Onaylandı (Kullanıcı Kararı)
- **Bağlam:** Swarm modunda koordinatör üzerinde ~1.500 satırlık ağır bir kabuk/env kafesi taşınmasına rağmen işçilerin faz sınırları yalnızca yumuşak prompt başlıklarıyla tutulabilmekte ve harness içinde paralel ikinci bir orkestrasyon evreni yaratmaktadır.
- **Karar:** Swarm orkestrasyonu, Coordinator-Only kabuk süzgeci, Worker/Integrator prompt enjeksiyonları, `stamp-gate.sh swarm-coordinator|swarm-quota` komutları ve `daemon.py` kota watchdog iş parçacıkları tamamen kaldırılır. `hooks.json` içindeki `swarm` eşleşmesi korunarak `pre-subagent-guard.sh` üzerinde tüm `swarm` araç çağrıları `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` mesajıyla fiziksel olarak reddedilir (`deny`) ve `/swarm` girişimlerinde `SessionStart` + `AGENTS.md` aynı mesajla akışı kesip kullanıcıyı standart **Faz 2 (`jev_classify`)** rotasına yönlendirir.

---

## 5. CLI, Durum Şemaları, Kanca Sözleşmeleri ve Tasfiye Haritası

### 5.1 `stamp-gate.sh` Alt Komutları

```bash
# 1. İş rotası (track) kaydı ve quick_fix kısa yolu
./scripts/stamp-gate.sh track --class quick_fix|bug_investigation|small_change|full_project|pr_review|entropy_sweep [--confidence <0.0-1.0>] [--workspace <dir>]
./scripts/stamp-gate.sh quick-fix [--confidence <0.0-1.0>] [--workspace <dir>]

# 2. Harici CLI incelemesi (spec-plan ve birleşik pre-pr)
./scripts/stamp-gate.sh review \
  --kind spec-plan|pre-pr \
  [--provider claude|agy] \
  [--model <id>] \
  [--effort <low|medium|high|xhigh|max>] \
  [--plan <relpath>] \
  [--allow-file <relpath> ...] \
  [--target <relpath> ...] \
  [--auto-stamp] \
  [--reset-rounds] \
  [--workspace <dir>]

# 3. Birleşik Pre-PR damga yönetimi (manuel damga / devre kesici kontrolü)
./scripts/stamp-gate.sh pr-review \
  --verdict PASS|FAIL \
  --critical <n> \
  --important <n> \
  --provider claude-cli|agy-cli|manual \
  --model <id> \
  [--effort <level>] \
  [--plan <relpath>] \
  [--allow-file <relpath> ...] \
  [--circuit-breaker-override --reason <text>] \
  [--workspace <dir>]
./scripts/stamp-gate.sh pr-review --reset-rounds [--workspace <dir>]
```

- **Kaldırılan `stamp-gate.sh` Alt Komutları:** `swarm-coordinator` ve `swarm-quota` tamamen kaldırılır (çağrıldığında standart bilinmeyen alt komut hatası `exit 1` döner); eski `.harness/state/swarm/` dizini artık okunmaz veya oluşturulmaz.
- **Korunan On-Demand Alt Komutlar (Kesin Sözleşme):** `canon`, `security`, `security-scope`, `security-tree-sha`, `tdd` ve `review --kind tdd` alt komutları `stamp-gate.sh` ve `harness_core.py` CLI yüzeyinde isteğe bağlı (on-demand) kullanım için **korunur**; buna karşılık `verify-pr-stamps`, `gh pr create`, yerel `git merge`, `compute_tree_and_stamp_state` (`tree-state.json`), `SessionStart` bayat damga bildirimleri ve `daemon.py` `state_mtimes` listesinden `canon-pass.json`, `security-pass.json` ve `tdd-pass.json` takibi **tamamen kaldırılır** ve yerini `pr-review-pass.json` + `pre-pr-review.json` + `track.json` (+ koşullu `ui-pass.json` ve `pr-audit-pending.json`) alır.

#### Çıkış Kodları (`stamp-gate.sh review --kind pre-pr`)
- `0`: İnceleme tamamlandı (1. tur `PASS`, 1. tur `FAIL` [2. tur hakkı açık], veya 2. tur `PASS`). `--auto-stamp` aktif ve `verdict == "PASS"` (`criticalCount == 0`, `importantCount == 0`, temiz çalışma ağacı, tam dal kapsamı) ise `pr-review-pass.json` otomatik yazılır ve `consecutiveErrors = 0` yapılır.
- `42`: Birincil `claude` CLI bulunamadı veya sıfır dışı çıkış / zaman aşımı verdi (`status: "claude_unavailable"`, `completedRounds` artmaz, `consecutiveErrors` artar; `consecutiveErrors >= 3` olursa `exit 43` döner).
- `43`: 2. tur incelemesi de `FAIL` döndü, `consecutiveErrors >= 3` oldu veya devre kesici zaten açık (`status: "circuit_breaker_tripped"`).
- `1`: Geçersiz argüman, kirli çalışma ağacı (`dirtyWorkingTree: true`), ayrıştırılamayan `VERDICT_JSON` (`status: "invalid_verdict_output"`), `agy` fallback hatası (`status: "agy_error"`) veya 1. tur `FAIL` sonrası hiç kod değişikliği yapılmadan (`codeTreeSha` aynıyken) yeniden çağrı.

### 5.2 Durum Dosyası Şemaları (`.harness/state/<branch-slug>/`)

#### 1. `track.json`
```json
{
  "track": "quick_fix",
  "confidence": 0.94,
  "branch": "fix/button-label",
  "recordedHeadOid": "<git-oid>",
  "timestamp": "2026-12-08T09:00:00Z"
}
```

#### 2. `pre-pr-review.json` (Tur ve Devre Kesici Durumu)
```json
{
  "status": "ok",
  "kind": "pre-pr",
  "mergeBaseOid": "<merge-base-oid>",
  "completedRounds": 1,
  "maxRounds": 2,
  "circuitBreakerTripped": false,
  "latestVerdict": "FAIL",
  "plan": "docs/superpowers/plans/2026-12-08-feature.md",
  "allowedFiles": ["src/App.ts", "tests/App.spec.ts"],
  "rounds": [
    {
      "round": 1,
      "mode": "full",
      "headOid": "<sha1>",
      "codeTreeSha": "<tree-sha1>",
      "provider": "claude-cli",
      "model": "opus",
      "effort": "high",
      "verdict": "FAIL",
      "criticalCount": 0,
      "importantCount": 2,
      "summary": "Missing auth guard test and forbidden glossary alias.",
      "reportPath": ".../pre-pr-review-round-1.md",
      "timestamp": "2026-12-08T09:10:00Z"
    }
  ],
  "timestamp": "2026-12-08T09:10:00Z"
}
```
*(Not: `--allow-file` 2. turda verilirse 1. turdaki `allowedFiles` kümesiyle birleştirilir [union]; `--plan` verilmezse 1. turdaki `plan` miras alınır. `track.json` için `recordedHeadOid`, mevcut `HEAD`'in atası değilse bayat dal-adı tekrarı sayılarak yok sayılır.)*

#### 3. `pr-review-pass.json` (Birleşik Sert PR Damgası)
```json
{
  "gate": "pr-review",
  "verdict": "PASS",
  "round": 2,
  "criticalCount": 0,
  "importantCount": 0,
  "provider": "claude-cli",
  "model": "opus",
  "effort": "high",
  "branch": "feat/unified-pre-pr-gate",
  "headOid": "<head-oid>",
  "codeTreeSha": "<code-tree-sha>",
  "plan": "docs/superpowers/plans/2026-12-08-feature.md",
  "allowedFiles": ["src/App.ts", "tests/App.spec.ts"],
  "circuitBreakerOverride": false,
  "overrideReason": "",
  "timestamp": "2026-12-08T09:15:00Z"
}
```
*(Not: `VERDICT_JSON` ayrıştırıcısı hem `criticalCount`/`importantCount` hem de `criticalGaps`/`importantGaps` anahtarlarını kabul eder.)*

### 5.3 Kanca (`PreToolUse`, `Stop`, `SessionStart`) ve Daemon Güncellemeleri

1. **`evaluate_pre_subagent` (`pre-subagent-guard.sh`):**
   - `if tool_name == "swarm":` (`.harness-ignore` yoksa) her zaman `{"decision": "deny", "reason": "Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."}` döner.
   - `is_active_swarm_coordinator` kontrolü kaldırılır (`invoke_subagent` ve `run_workflow` kendi standart model/AST kurallarıyla çalışmaya devam eder).
2. **`evaluate_pre_edit` (`pre-edit-guard.sh`):**
   - `is_active_swarm_coordinator` kontrolü kaldırılır; `.harness/state/` altındaki korumalı kapı durum dosyalarına (`pr-review-pass.json`, `pre-pr-review.json`, `track.json`, `ui-pass.json`, `pr-audit-pending.json`) doğrudan `write_file` / `edit_file` erişimi `decision: "deny"` ile engellenir; `main`/`master` dal kilidi, Türkçe doküman sözlük kuralı ve tehlikeli kod deseni taraması aynen korunur.
3. **`evaluate_pre_command` (`pre-command-guard.sh`):**
   - Swarm Coordinator kabuk/komut beyaz listesi tamamen kaldırılır.
   - **Devre Kesici, Durum Dosyası ve Muafiyet Koruması (`force_ask`):**
     - `stamp-gate.sh` veya `harness_core.py` çağrısında `pr-review` / `pr-review-stamp` (`--verdict PASS`), `--reset-rounds`, `pr-review-reset` veya `--circuit-breaker-override` varsa `decision: "force_ask"` döner.
     - Korumalı `.harness/state/` durum dosyalarını doğrudan silen (`rm`, `unlink`, `mv`) veya üzerine kabuk yönlendirmesi (`>`) yapan komutlarda `decision: "force_ask"` döner.
     - `stamp-gate.sh quick-fix` veya `track --class quick_fix` (ya da `harness_core.py track-register --class quick_fix`) çağrıldığında dalda `quick_fix` dışı bir `track.json` varsa, `pre-pr-review.json` mevcutsa veya dal farkı / çalışma ağacında (`git status --porcelain`) `docs/superpowers/specs/` ya da `docs/superpowers/plans/` dosyası varsa `decision: "force_ask"` döner.
   - **`gh pr create` ve Remote'suz Yerel `git merge` (`main`/`master`):**
     - Yerel `git merge` sırasında hedef dal aktif bir bağlı worktree'de (`wt_for_branch`) açıksa durum dizini önceliği **önce `wt_for_branch/.harness/state/<target_slug>`**, bulunamazsa `seg_ws/.harness/state/<target_slug>` olarak çözümlenir.
     - `track.json` içinde geçerli `"track": "quick_fix"` aktifse: Walkthrough doğrulaması, `verify_pr_stamps` ve `allowedFiles` kontrolü atlanır; yalnızca korumalı dal, temiz `git status` (`gh pr create` için) ve diff içindeki `.md` dokümanlarının `## Teknik Terimler Sözlüğü` kontrolü çalıştırılır.
     - Standart rotalarda (`track != "quick_fix"`): Walkthrough doğrulaması (`>= 2` Mermaid + %100 diff dosya kapsama + Ne/Neden), doküman sözlük kontrolü, `verify_pr_stamps` (`pr-review-pass.json` + koşullu `ui-pass.json`) ve `pr-review-pass.json` içindeki `allowedFiles` (boş olmayan liste tanımlıysa) kapsam kontrolü çalıştırılır.
4. **`evaluate_stop_gate` (`stop-gate.sh`):**
   - `term_reason == "ERROR"` altındaki Swarm kota bekleme (`record_swarm_quota_pause`) dalı kaldırılır; yalnızca `term_reason == "NO_TOOL_CALL"` iken `pr-audit-pending.json` (`stopRetries < 2`, `auditDispatched == False`) kontrolü korunur.
5. **`compute_tree_and_stamp_state`, `build_session_start_payload` ve `daemon.py`:**
   - `daemon.py` içinden `_quota_resume_inflight`, `has_active_swarm_quota_wait` TTL muafiyeti ve `attempt_swarm_quota_resume` iş parçacıkları kaldırılır.
   - `tree-state.json` içine `track`, `prReviewStampStatus` (`fresh|stale|missing|invalid`), `prReviewStampValid`, `prReviewStampSha` ve `prePrCircuitBreakerTripped` alanları eklenir.
   - `build_session_start_payload`: Swarm Worker/Coordinator/Quota satırları silinir; `HOOK_INPUT.lastUserInput` içinde `/swarm` algılanırsa `[SWARM UNSUPPORTED] Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor.` direktifi enjekte edilir; `track != "quick_fix"` iken bayat `pr-review-pass` ve koşullu `ui-pass` damgaları ile devre kesici durumu bildirilir.

### 5.4 Test Paketi Güncelleme Haritası
Swarm tasfiyesi ve birleşik Pre-PR kapısı kapsamında güncellenecek 8 test dosyası (`tests/test-manifest.sh` `hooks.json` içindeki `invoke_subagent|swarm|run_workflow` eşleşmesini ve `1.3.2` sürüm kilidini doğrulamaya olduğu gibi devam eder):
- `tests/test-subagent-and-stop-hooks.sh`: Swarm brief/kota testleri silinip her `swarm` eyleminin tam `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` mesajıyla `deny` edildiği doğrulanır.
- `tests/test-command-hooks.sh`: Swarm koordinatör kabuk testleri silinir; `gh pr create` ve yerel `git merge` testleri `pr-review-pass.json`, `track.json == quick_fix` muafiyeti ve `--reset-rounds` / `--circuit-breaker-override` `force_ask` kurallarına güncellenir.
- `tests/test-edit-and-session-hooks.sh`: Swarm koordinatör edit/session testleri silinir; `/swarm` girdi uyarısı ve yeni `pr-review-pass` bayat damga bildirimi test edilir.
- `tests/test-stamp-and-common.sh`: `swarm-coordinator`/`swarm-quota` testleri silinir; `track` / `quick-fix`, `pr-review`, 2-tur devre kesici (`Round 1 FAIL -> Batch Fix -> Round 2 Regression -> exit 43`) testleri eklenir.
- `tests/test-sidecar-daemon.sh`: Swarm kota watchdog testleri silinir; `tree-state.json` `prReviewStampStatus` ve `track` önbellek testleri güncellenir.
- `tests/test-plugin-bundle.sh` & `tests/test-rules-and-agents.sh` & `tests/test-utilities.sh`: `AGENTS.md`, `SKILL.md` ve uçtan uca yaşam döngüsü sözleşmeleri yeni Swarm-yasaklı ve tekli Pre-PR kapılı yapıya uyarlanır (`54` dosya kilidi korunur).

---

## 6. Builder Kararları ve Builder'a Bırakılan Detaylar

### Tasarımda Benim Verdiğim Kararlar (Builder Calls — Kontrolüne Sunulanlar)
1. **Çift Katmanlı Swarm Kesici (`SessionStart` + `PreToolUse`):** Hem kullanıcı `/swarm` yazdığında `SessionStart` + `AGENTS.md` üzerinden, hem de ajan `swarm(...)` aracını herhangi bir `action` ile çağırdığında `pre-subagent-guard.sh` üzerinden birebir `"Bu harness'ın kurulu olduğu projelerde swarm kullanımı desteklenmiyor."` mesajıyla kesilmesi (`.harness-ignore` olan projeler muaf).
2. **`pre-pr` Model Profili:** Birleşik Pre-PR incelemesi için birincil `claude -p --model opus --effort high`, `exit 42` 30 sn fallback seçenekleri `claude-opus-5-5-high` ve varsayılan `gemini-4-carbon-high`.
3. **Devre Kesici Manipülasyon Koruması (`force_ask`):** `--reset-rounds`, `--circuit-breaker-override` ve Spec/Plan bulunan bir dalda sonradan `quick_fix` işaretleme girişimlerinin `pre-command-guard.sh` üzerinde Antigravity `force_ask` kullanıcı onayına bağlanması.
4. **`quick_fix` Altında Tam Muafiyet ve `pr-auditor` Uyumu:** `quick_fix` dallarında `pr-review-pass.json`, `ui-pass.json` ve Walkthrough zorunluluklarının tamamının atlanması ve Post-PR `pr-auditor` Dimension 7'nin bu dallarda Walkthrough'u `N/A (quick_fix exempt)` kabul etmesi.
5. **Uzman Alt Ajan Dosyalarının Pakette Korunması:** `agents/canon-auditor.md` ve `agents/security-reviewer.md` dosyalarının zorunlu PR kapısından çıkarılıp 54 dosyalık paket bütünlüğü ve on-demand kullanım için pakette bırakılması.

### Uygulayıcıya (Builder'a) Bırakılanlar
- `_build_external_review_prompt` içinde 1. Tur (Tam Denetim) ve 2. Tur (Regresyon Modu) İngilizce prompt metinlerinin kesin ifadeleri ve 1. tur raporunun kırpma boyutu (ör. maks. `16 KB`).
- Test dosyalarındaki yardımcı fonksiyonların (`test-helpers.sh` veya yerel stamp yardımcılarının) yeni `pr-review-pass.json` şemasına göre düzenlenmesi.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Unified Pre-PR Gate (`pr-review-pass.json`)** | PR açılışı veya yerel merge öncesinde Canon, Clean Architecture, 7-Yüzey Güvenlik ve TDD test kapsamını tek geçişte doğrulayan birleşik kriptografik ağaç damgası. |
| **Circuit Breaker (Devre Kesici)** | Birleşik Pre-PR incelemesini en fazla 2 turla (`1. Tur Tam Denetim + 2. Tur Regresyon Kontrolü`) sınırlayan ve 2. tur sonunda `exit 43` dönerek sonsuz düzeltme döngüsünü durduran deterministik koruma. |
| **Batch Fix (Toplu Düzeltme)** | 1. tur incelemesinde tespit edilen tüm bloklayıcı bulguların tek bir düzeltme diliminde topluca çözülüp commit edilmesi. |
| **Regression-Only Mode (Yalnızca Regresyon Modu)** | 2. inceleme turunda yeni stil veya spekülatif kenar-durum talebi üretmeyi yasaklayıp yalnızca 1. tur bulgularının kapanışını ve düzeltme farkının yeni hata sokmadığını denetleyen inceleme kipi. |
| **Track Exemption (`track.json`)** | `jev_classify` tarafından `quick_fix` olarak sınıflandırılan dalları Pre-PR damgaları ve Walkthrough zorunluluğundan muaf tutan dal bazlı durum kaydı. |
| **Swarm Hard Deny** | Harness kurulu projelerde `/swarm` ve `swarm` araç çağrılarını fiziksel kancayla reddedip tüm görevleri standart Faz 2 (`jev_classify`) akışına zorlayan güvenlik sınırı. |
