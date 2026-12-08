# Tasarım Spesifikasyonu: Birleşik Pre-PR İnceleme Kapısı, 2 Turlu Devre Kesici (Circuit Breaker) ve `quick_fix` Muafiyeti

**Tarih:** 2026-12-08  
**Durum:** Taslak (Onay Bekliyor)  
**Kapsam:** `alps-agy-harness` (`scripts/lib/harness_core.py`, `scripts/stamp-gate.sh`, `sidecars/harness-daemon/daemon.py`, `rules/AGENTS.md`, `skills/{harness-orchestrator,pre-pr-readiness,review-pr,domain-canon}/SKILL.md`, `agents/pr-auditor.md`, `README.md` ve `tests/*.sh`)

---

## 1. Niyet (Intent) ve Problem Tanımı

Mevcut `alps-agy-harness` (`v1.3.2`) yaşam döngüsünde PR öncesi (`pre-pr-readiness`) ve PR sonrası (`review-pr`) aşamaları birbiriyle örtüşen **5 ayrı denetim kapısından** oluşmaktadır:
1. Pre-PR aşamasında sırayla `canon-auditor` (`canon-pass.json`), `security-reviewer` (`security-pass.json`), `stamp-gate.sh review --kind tdd` (`tdd-pass.json`) ve koşullu `impeccable` (`ui-pass.json`) çalıştırılmaktadır.
2. Herhangi bir denetçi bulgu ürettiğinde yapılan düzeltme commit'i `codeTreeSha` (ve üretim dosyalarında `securityTreeSha`) özetini değiştirdiği için daha önce `PASS` almış damgalar bayatlamakta (`stale`) ve önceki denetçilerin tekrar tekrar koşmasına (**domino / kaskad etkisine**) yol açmaktadır.
3. Mühendislik PR rehberi (`docs/walkthroughs/*.md`) incelemelerden **önce** yazıldığı için, inceleme sırasında yeni bir test veya yardımcı dosya eklendiğinde `validate_walkthrough()` dosya kapsama kontrolü de bozulmaktadır.
4. Pre-PR inceleme döngüsünde deterministik bir üst tur sınırı (*circuit breaker*) bulunmadığından LLM inceleyicilerin her turda yeni kenar-durum talepleri üretmesiyle `10+` turluk düzeltme sarmalları yaşanmaktadır.
5. En küçük `quick_fix` görevlerinde dahi aynı ağır Pre-PR damga zinciri ve 2-Mermaid diyagramlı Walkthrough töreni dayatılmaktadır.

Bu tasarım; Faz 1–4 orkestrasyon katmanlarına dokunmadan **Pre-PR incelemelerini tek bir birleşik `claude -p` CLI kapısında (`pr-review-pass.json`) toplar**, **maksimum 2 turlu deterministik bir devre kesici** kurar, **Walkthrough üretimini kod tamamen donduktan en sona taşır**, **`jev_classify` `quick_fix` görevlerine tam Pre-PR ve Walkthrough muafiyeti** tanır ve **PR açıldıktan sonra `stop-gate.sh` ile çalışan otomatik `review-pr` (`pr-auditor`) denetimini tek geçişli (single-pass) olarak korur**.

---

## 2. Hedefler, Kapsam Dışı (Non-Goals) ve Anti-Hedefler

### Hedefler (Goals)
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
- Faz 1–4 bileşenlerini (`SessionStart`, `harness-daemon` Unix socket mimarisi, `jev_classify` giriş kapısı, `context7` paket doğrulama kapısı, `pre-edit-guard.sh`, `pre-subagent-guard.sh` ebeveyn-duyarlı model yönlendirmesi, Swarm Coordinator-Only ve kota kurtarma mekanizmaları) kaldırmak veya yeniden tasarlamak.
- Spec/Plan aşamasındaki `stamp-gate.sh review --kind spec-plan` incelemesini değiştirmek.
- `agents/canon-auditor.md` ve `agents/security-reviewer.md` dosyalarını eklenti paketinden silmek *(Builder Kararı: `entropy-sweep` veya kullanıcının isteğe bağlı manuel derin denetimleri için pakette on-demand uzman ajan olarak korunur; yalnızca zorunlu PR kapısından çıkarılır)*.

### Anti-Hedefler (Anti-Goals)
- Ajanın 2. tur devre kesicisi (`exit 43`) tetiklendikten sonra kullanıcı onayı olmadan kendi kendine `--reset-rounds` veya `--circuit-breaker-override` çağırarak 3. tura devam etmesi (`pre-command-guard.sh` bu bayrakları fiziksel `force_ask` onayına bağlar).
- Ajanın `full_project` veya `small_change` olarak başlamış bir dalda PR kapısını atlatmak için sonradan sessizce `quick_fix` damgası basması *(Builder Kararı: dalda `docs/superpowers/specs/*` veya `docs/superpowers/plans/*` dosyası eklenmişse ya da daha önce `pre-pr-review.json` / `track != quick_fix` kaydı oluşmuşsa `quick-fix` damgası `force_ask` veya red ile korunur)*.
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
- **Bağlam:** LLM inceleyicilerin her turda yeni bulgu üretip sonsuz "bulgu → düzeltme → yeni bulgu" döngüsü yaratması fiziksel olarak engellenmelidir.
- **Karar:**
  1. `.harness/state/<branch-slug>/pre-pr-review.json` içinde `completedRounds` (`0..2`) ve 1. tur `headOid` / bulgu raporu tutulur.
  2. `exit 42` (`claude_unavailable`), `agy_error`, kirli çalışma ağacı veya ayrıştırılamayan `VERDICT_JSON` (`UNKNOWN`) durumları **tur hakkı tüketmez**; yalnızca geçerli `PASS`/`FAIL` kararı üreten temiz çalışmalar tur sayacını artırır.
  3. 1. tur `FAIL` sonrası ağaç değişmeden (`codeTreeSha == round1.codeTreeSha`) tekrar çağrı yapılırsa 2. tur harcanmaz; önce toplu düzeltme commit'i istenir (`exit 1`).
  4. 2. tur otomatik olarak **Regresyon Modu** prompt'u ile çalışır. 2. tur da `FAIL` dönerse `circuitBreakerTripped: true` yazılır ve `exit 43` dönülür.
  5. Devre kesiciyi sıfırlayan (`--reset-rounds`) veya kullanıcı onayıyla geçersiz kılan (`--circuit-breaker-override`) komutlar `pre-command-guard.sh` içinde **`decision: "force_ask"`** kuralına bağlanır; böylece ajan kullanıcıdan fiziksel onay almadan 3. tura geçemez veya kapıyı kendi kendine açamaz.

### ADR-03: Dosya/Satır Sınırsız `jev_classify` `quick_fix` Muafiyeti (`track.json`)
- **Durum:** Onaylandı (Kullanıcı Kararı A2)
- **Bağlam:** Küçük düzeltmelerde Pre-PR inceleme ve 2-Mermaid Walkthrough töreninin kaldırılması, ancak `pre-command-guard.sh` kancasının bu muafiyeti deterministik olarak bilmesi gerekmektedir.
- **Karar:** `jev_classify` sonucu `quick_fix` çıktığında çalıştırılan `stamp-gate.sh track --class quick_fix` (kısa yol: `stamp-gate.sh quick-fix`) komutu `.harness/state/<branch-slug>/track.json` dosyasını yazar; herhangi bir dosya veya satır sınırı uygulanmaz. `track == "quick_fix"` iken `verify-pr-stamps`, `gh pr create` ve yerel `git merge` kapıları Pre-PR damgalarını ve Walkthrough zorunluluğunu atlar. Suistimali önlemek için dal farkında (`<base>..HEAD`) yeni Spec/Plan dokümanı (`docs/superpowers/{specs,plans}/*`) bulunan dallarda `quick_fix` kaydı `pre-command-guard.sh` tarafından `force_ask` onayına tabi tutulur *(Builder Kararı)*.
- **Elenen Alternatifler:**
  - *`<= 2` dosya ve `<= 60` satır fiziksel eşiği:* Meşru çok-dosyalı mekanik isim/konfigürasyon düzeltmelerini gereksiz yere tam törene sokacağı için kullanıcı tarafından elendi.

### ADR-04: Kod-Donması Sonrası Walkthrough ve Tek Geçişli Post-PR `review-pr`
- **Durum:** Onaylandı
- **Karar:** `pre-pr-readiness` akışında sıralama **(1) Sessiz derleme/test → (2) Koşullu `stamp-gate.sh ui` → (3) Birleşik `stamp-gate.sh review --kind pre-pr --auto-stamp` (maks. 2 tur) → (4) `docs/parking-lot.md` temizliği ve `docs/walkthroughs/*.md` üretimi + commit → (5) `gh pr create`** olarak değiştirilir. `gh pr create` sonrasında `stop-gate.sh` ile tetiklenen `pr-auditor` otomatik çalışmaya devam eder, `quick_fix` dallarında Walkthrough aramaz ve tek geçişte (`clear-pr-audit` + gerekirse tek düzeltme push'u) tamamlanır.

---

## 5. CLI, Durum Şemaları ve Kanca (Hook) Sözleşmeleri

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

*(Builder Kararı — Geriye Dönük CLI Uyumluluğu: `stamp-gate.sh canon`, `security`, `security-scope`, `security-tree-sha`, `tdd` ve `review --kind tdd` alt komutları doğrudan çağrıldığında bozulmaması için CLI'da korunabilir, ancak `verify-pr-stamps`, `gh pr create`, yerel `git merge` ve `pre-pr-readiness` artık yalnızca `pr-review-pass.json` + koşullu `ui-pass.json` [veya `track.json == quick_fix`] arar.)*

#### Çıkış Kodları (`stamp-gate.sh review --kind pre-pr`)
- `0`: İnceleme tamamlandı (1. tur `PASS`, 1. tur `FAIL` [2. tur hakkı açık], veya 2. tur `PASS`). `--auto-stamp` aktif ve `verdict == "PASS"` (`criticalCount == 0`, `importantCount == 0`, temiz çalışma ağacı, tam dal kapsamı) ise `pr-review-pass.json` otomatik yazılır.
- `42`: Birincil `claude` CLI bulunamadı veya hata verdi (`status: "claude_unavailable"`, tur sayacı artmaz).
- `43`: 2. tur incelemesi de `FAIL` döndü veya devre kesici zaten açık (`status: "circuit_breaker_tripped"`, `completedRounds: 2`).
- `1`: Geçersiz argüman, `agy` fallback hatası veya 1. tur `FAIL` sonrası hiç kod değişikliği yapılmadan (`codeTreeSha` aynıyken) yeniden çağrı.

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
*(Not: Dal `mergeBaseOid` değişirse [ör. `main` üzerine rebase edilirse] yeni temel oluştuğu için önceki turlar sıfırlanmaz; yalnızca açık `--reset-rounds` ile sıfırlanır. `--allow-file` / `--plan` 1. turda verilmişse 2. turda tekrar verilmese bile `pre-pr-review.json` içinden miras alınır.)*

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
*(Not: `VERDICT_JSON` ayrıştırıcısı hem `criticalCount`/`importantCount` hem de mevcut `spec-plan` şemasındaki `criticalGaps`/`importantGaps` anahtarlarını kabul eder.)*

### 5.3 Kanca (`PreToolUse`, `Stop`, `SessionStart`) ve Daemon Güncellemeleri

1. **`verify_pr_stamps(workspace, ...)`:**
   - `.harness/state/<branch-slug>/track.json` içinde `"track": "quick_fix"` varsa doğrudan `(True, "")` döner.
   - Aksi halde:
     - `pr-review-pass.json` varlığını, `verdict == "PASS"`, `criticalCount == 0`, `importantCount == 0` ve `codeTreeSha == current_sha` eşleşmesini doğrular.
     - Dal farkında UI dosyası değişmiş ve `impeccable` kuruluysa mevcut `ui-pass.json` (`codeTreeSha == current_sha`, `p0Count == 0`, `p1Count == 0`, `detectorFindings == 0`, `scannedWebFiles`) doğrulamasını uygular.
2. **`evaluate_pre_command` (`pre-command-guard.sh`):**
   - **Devre Kesici & Muafiyet Koruması (`force_ask`):**
     - `stamp-gate.sh` çağrısında `--reset-rounds` veya `--circuit-breaker-override` bayrağı varsa `decision: "force_ask"` döner (kullanıcı onayı zorunlu).
     - `stamp-gate.sh quick-fix` veya `track --class quick_fix` çağrıldığında dal farkında `docs/superpowers/specs/` veya `docs/superpowers/plans/` altında eklenmiş/değişmiş dosya varsa ya da dalda zaten `pre-pr-review.json` mevcutsa `decision: "force_ask"` döner.
   - **`gh pr create` ve Remote'suz Yerel `git merge` (`main`/`master`):**
     - `track.json` içinde `"track": "quick_fix"` aktifse: Walkthrough doğrulaması, `verify_pr_stamps` ve `allowedFiles` kontrolü atlanır; yalnızca korumalı dal, temiz `git status` (`gh pr create` için) ve diff içindeki `.md` dokümanlarının `## Teknik Terimler Sözlüğü` kontrolü çalıştırılır.
     - Standart rotalarda (`track != "quick_fix"`): Walkthrough doğrulaması (`>= 2` Mermaid + %100 diff dosya kapsama + Ne/Neden), doküman sözlük kontrolü, `verify_pr_stamps` (`pr-review-pass.json` + koşullu `ui-pass.json`) ve `pr-review-pass.json` içindeki `allowedFiles` (boş olmayan liste tanımlıysa) kapsam kontrolü çalıştırılır.
   - **Swarm Coordinator İzinleri (`_evaluate_coordinator_stamp_gate`):**
     - Koordinatör `verify-pr-stamps`, `tree-sha`, `swarm-coordinator`, `swarm-quota`, `dispatch`, `select-model` okuyabilir; `pr-review`, `track`, `quick-fix` ve `review` yazma/inceleme komutlarını ise Swarm işçilerine (`planner` / `integrator`) devreder.
3. **`compute_tree_and_stamp_state` (`daemon.py` & `SessionStart`):**
   - `tree-state.json` içine `track` (`str`), `prReviewStampStatus` (`fresh|stale|missing|invalid`), `prReviewStampValid` (`bool`), `prReviewStampSha` (`str`) ve `prePrCircuitBreakerTripped` (`bool`) alanları eklenir.
   - `build_session_start_payload`: `track != "quick_fix"` iken bayatlayan `pr-review-pass` ve koşullu `ui-pass` damgalarını `[DAEMON STAMP NOTICE]` altında bildirir; devre kesici tetiklenmişse `[PRE-PR CIRCUIT BREAKER]` uyarısı gösterir.

---

## 6. Builder Kararları ve Builder'a Bırakılan Detaylar

### Tasarımda Benim Verdiğim Kararlar (Builder Calls — Kontrolüne Sunulanlar)
1. **`pre-pr` Model Profili:** Birleşik Pre-PR incelemesi hem mimari hem güvenlik hem TDD kapsadığı için birincil `claude -p --model opus --effort high`, `exit 42` fallback seçenekleri ise `claude-opus-5-5-high` ve 30 sn varsayılanı `gemini-4-carbon-high` olarak seçildi.
2. **Devre Kesici Manipülasyon Koruması (`force_ask`):** `--reset-rounds`, `--circuit-breaker-override` ve Spec/Plan bulunan bir dalda sonradan `quick_fix` işaretleme girişimleri `pre-command-guard.sh` üzerinde Antigravity `force_ask` kullanıcı onayına bağlandı.
3. **`quick_fix` Altında `ui-pass.json` Muafiyeti:** Seçtiğin *"tam Pre-PR ve Walkthrough muafiyeti"* doğrultusunda `quick_fix` dallarında `ui-pass.json` da bloklayıcı kapıdan muaf tutuldu.
4. **Uzman Alt Ajan Dosyalarının Pakette Korunması:** `agents/canon-auditor.md` ve `agents/security-reviewer.md` dosyaları zorunlu PR kapısından çıkarılırken, 54 dosyalık eklenti paket yapısını bozmamak ve `entropy-sweep` / isteğe bağlı manuel denetimlerde kullanılabilmek üzere pakette isteğe bağlı (on-demand) olarak bırakıldı.

### Uygulayıcıya (Builder'a) Bırakılanlar
- `_build_external_review_prompt` içinde 1. Tur (Tam Denetim) ve 2. Tur (Regresyon Modu) İngilizce prompt metinlerinin kesin ifadeleri ve Round 1 rapor özetinin kırpma (*truncation*) boyutu (ör. maks. `16 KB`).
- Mevcut 10 Bash test dosyasındaki (`test-command-hooks.sh`, `test-stamp-and-common.sh`, `test-sidecar-daemon.sh`, `test-plugin-bundle.sh`, `test-rules-and-agents.sh`, vb.) uçtan uca PR oluşturma ve merge senaryolarının `pr-review-pass.json`, 2-tur devre kesici ve `quick_fix` muafiyetini test edecek şekilde güncellenmesi.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **Unified Pre-PR Gate (`pr-review-pass.json`)** | PR açılışı veya yerel merge öncesinde Canon, Clean Architecture, 7-Yüzey Güvenlik ve TDD test kapsamını tek geçişte doğrulayan birleşik kriptografik ağaç damgası. |
| **Circuit Breaker (Devre Kesici)** | Birleşik Pre-PR incelemesini en fazla 2 turla (`1. Tur Tam Denetim + 2. Tur Regresyon Kontrolü`) sınırlayan ve 2. tur sonunda `exit 43` dönerek sonsuz düzeltme döngüsünü durduran deterministik koruma. |
| **Batch Fix (Toplu Düzeltme)** | 1. tur incelemesinde tespit edilen tüm bloklayıcı bulguların tek tek damga yakmak yerine tek bir düzeltme diliminde topluca çözülüp commit edilmesi. |
| **Regression-Only Mode (Yalnızca Regresyon Modu)** | 2. inceleme turunda yeni stil veya spekülatif kenar-durum talebi üretmeyi yasaklayıp yalnızca 1. tur bulgularının kapanışını ve düzeltme farkının yeni hata sokmadığını denetleyen inceleme kipi. |
| **Track Exemption (`track.json`)** | `jev_classify` tarafından `quick_fix` olarak sınıflandırılan dalları Pre-PR damgaları ve Walkthrough zorunluluğundan muaf tutan dal bazlı durum kaydı. |
| **Single-Pass Post-PR Audit** | `gh pr create` sonrasında `stop-gate.sh` tarafından tetiklenen `pr-auditor` incelemesinin yeniden döngüye girmeden tek geçişte tamamlanıp kapatılması ilkesi. |
