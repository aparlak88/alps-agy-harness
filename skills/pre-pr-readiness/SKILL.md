---
name: pre-pr-readiness
description: "PR/merge öncesi pre-pr-run (exit 44 run_workflow --resume), artımlı mutasyon, koşullu browser UI ve walkthrough kapısını yürütür."
---

# Pre-PR Readiness: Birleşik PR ve Yerel FF-Merge Hazırlık Hattı

Kodlama görevleri tamamlandığında `gh pr create` veya `main` üzerinde yerel `git merge --ff-only <dal>` çalıştırılmadan hemen önce işletilen deterministik kalite orkestratörüdür. Ucuz kapıları önce, en pahalı kapı olan artımlı mutasyonu Pre-PR onayından sonra koşturur.

## 1. Adım 0: `quick_fix` Muafiyeti ve Sert Bütçe Sınırı

Aktif dalın `.harness/state/<branch-slug>/track.json` kaydını kontrol edin:
- Dal `quick_fix` ise **ve** bütçe sınırları içindeyse (`0` yeni dosya, `<= 80` net LOC): Pre-PR çapraz inceleme, mutasyon, `ui-pass.json` ve walkthrough adımlarından muaftır.
- Yalnızca **Adım 1 (`quiet` testleri)**, temiz `git status --porcelain`, (`glossary == "on"` ise) doküman sözlüğü ve `python3 <cli> verify-pr-stamps` (`OK`) zorunludur.
- **Bütçe Aşımı Engeli:** `quick_fix` dalı `0` yeni dosya veya `80` net LOC sınırını aşarsa `verify-pr-stamps` `STAMP_MISSING` ile birleştirmeyi kesin reddeder; bu durumda `python3 <cli> track --class small_change` ile tam incelemeli rotaya geçin.

---

## 2. Adım 1 & Adım 2: Sessiz Testler ve Koşullu `browser` UI Kapısı

1. **Sessiz Derleme, Test ve Fitness (`quiet`):**
   ```bash
   python3 <cli> quiet test-suite -- <proje-test-komutu>
   ```
   Mimari fitness (`REMEDIATION:`) testlerinin geçtiğini, mobil değişiklik varsa `mobile-logs` çıktısının temiz olduğunu ve tüm üretim/test değişikliklerinin commit edildiğini doğrulayın.
2. **Koşullu UI & Yerleşik `browser` Sıfır-Konsol Kapısı (`ui-pass.json`):**
   Dal farkında deterministik UI dosyası (`.html`, `.htm`, `.tsx`, `.jsx`, `.vue`, `.svelte`, `.astro`, `.css`, `.scss`, `.sass`, `.less`, `.component.ts` veya `res/layout/*.xml`) değiştiyse `verify-pr-stamps` `ui-pass.json` damgasını zorunlu tutar *(SwiftUI `.swift` ve Jetpack Compose `.kt` görünüm değişikliklerinde isteğe bağlı/önerilen kalite adımı olarak da çalıştırılabilir)*:
   - Antigravity'nin yerleşik `browser` alt ajanını (`[TIER: bounded_execution]`) ve varsa Playwright E2E paketini kullanarak **0 `pageerror`, 0 beklenmeyen `console.error`, 0 HTTP `5xx`** ve `P0 = 0, P1 = 0` erişilebilirlik/görsel uyumunu doğrulayın.
   - Commit sonrasında `codeTreeSha`-bağlı UI damgasını yazın:
     ```bash
     python3 <cli> ui --verdict PASS --p0 0 --p1 0
     ```

---

## 3. Adım 3: `pre-pr-run`, Kanca-Tanıklı `exit 44` (`agy_opus`) ve `maxReviewRounds`

Tek komutluk orkestratörü başlatın (sırasıyla `review --kind pre-pr --auto-stamp` → `mutation --auto-stamp` → `verify-pr-stamps` adımlarını yürütür):

```bash
python3 <cli> pre-pr-run [--plan PLAN.md]
```

### A. Kanca-Tanıklı `exit 44` (`AGENT_STEP_REQUIRED` — Sıfır Yankılı `agy_opus`) Protokolü
`agy_opus` aktif ve hazır olduğunda `pre-pr-run` (veya `review`), `.harness/state/<slug>/agy-opus-workflow.py` betiğini ve tek kullanımlık `nonce`/`scriptSha256` taşıyan `agent-step.json` kaydını üretip **`exit 44`** ile duraklar:
1. `run_workflow` aracını yalnızca üretilen `ScriptPath` (`.harness/state/<slug>/agy-opus-workflow.py`) ile çağırın (satır içi `Script` veya eşzamanlı ikinci `run_workflow` `PreToolUse` tarafından `deny` edilir). Betik hükmü kendi `python3` sürecinden doğrudan `workflow-verdict.json` dosyasına yazar; `PostToolUse` `STEP_INDEX == stepIdx` ve `nonce` eşleşmesini doğrulayarak bunu `workflow-executed.json` tanık kaydına yükseltir.
2. Ardından hattı kaldığı yerden sürdürün:
   ```bash
   python3 <cli> pre-pr-run --resume
   ```
3. **Gerçek İş Akışı Hatası Düşmesi:** Yalnızca `run_workflow` hata verdiyse ve `workflow-executed.json` oluşmadıysa `python3 <cli> review --kind pre-pr --agent-step-failed "<neden>"` çalıştırıp `pre-pr-run --resume` ile tur yakmadan `claude_cli` → `openrouter` zincirine düşün (`workflow-executed.json` mevcutken `--agent-step-failed` veya yeni başlatma çağırmak *verdict shopping* olarak `deny` edilir).

### B. Parametrik `review.maxReviewRounds` (`1..5`, Varsayılan `2`) ve Artımlı Mutasyon
- **Tur ve Sağlayıcı Kilidi:** 1. turda (`full`) etkin tur tavanı (`maxRoundsLocked`) ve sağlayıcı zinciri (`providersLocked`: `["agy_opus", "claude_cli", "openrouter"]`) `review-rounds-pre-pr.json` içine kilitlenir (`PASS` alındığında sayaç arşivlenip sıfırlanır).
- **Regresyon ve Devre Kesici:** 1. tur `FAIL` dönerse tüm `Critical`/`Important` bulguları **tek toplu düzeltme commit'inde** giderin (UI varsa `ui` damgasını tazeleyin) ve `pre-pr-run` komutunu yeniden çalıştırın (`2..maxRoundsLocked` turları yalnızca açık bulguları + `fix_diff ±20` kesitini gönderir). Son turda da `FAIL` olursa **`exit 43`** devre kesicisi tetiklenir: otomatik döngüyü durdurup kullanıcıya raporlayın (`review --reset-rounds`, `pr-review ... --circuit-breaker-override --reason "<gerekçe>"`, `review` üzerindeki `--provider`/`--model` sapmaları ve `config.json` üstü `--max-rounds` `force_ask` gerektirir). Tüm sağlayıcılar erişilemezse tur yakmadan **`exit 42`** döner.
- **7 Dilli Artımlı Mutasyon (`schemaVersion: 2`, Eşik `>= 70`):** Pre-PR `PASS` sonrasında yalnızca etkilenen üretim birimleri mutasyona girer (`test-only` ve `/AGENTS.md` değişikliklerinde `carried` olarak anında geçer). Hayatta kalan mutant varsa yalnızca testleri güçlendirip commit edin ve yeniden koşturun (`needs_llm` durumunda `--llm-report <dosya>` `force_ask` onayına tabidir).

---

## 4. Adım 4 & Adım 5: Kod Donması Sonrası Walkthrough ve Son Doğrulama

1. **Yerel Otopark ve Parametrik Walkthrough (`walkthrough == "on"`):**
   - Bu dalda çözülmüş maddeleri yerel `docs/parking-lot.md` içinden temizleyin.
   - `.harness/config.json` içinde `walkthrough` varsayılan olarak `"off"` değerindedir (`"off"` iken walkthrough üretmeyin). **`walkthrough == "on"`** ise [walkthrough-template.md](./resources/walkthrough-template.md) şablonunu kullanarak yerel `docs/walkthroughs/YYYY-MM-DD-<konu>.md` dosyasını (`>= 2` gerçek bileşenli Mermaid diyagramı + `## 3. Dosya Bazlı Değişiklik Analizi` altında `%100` diff dosyaları için somut *Ne/Neden* analizi; `glossary == "on"` ise sonda `## Teknik Terimler Sözlüğü`) oluşturun. Yerel çıktıları asla `git add` etmeyin.
2. **Son Damga Kapısı ve PR / Yerel FF-Merge:**
   ```bash
   python3 <cli> verify-pr-stamps
   ```
   `OK` döndüğünde (`BUDGET_EXCEEDED` yalnızca kullanıcı `force_ask` onayıyla geçebilir) `gh pr create` veya `main` üzerinde `git merge --ff-only <dal>` çalıştırın; ardından `Stop` kancasının tetiklediği `review-pr` denetimini tamamlayın.
