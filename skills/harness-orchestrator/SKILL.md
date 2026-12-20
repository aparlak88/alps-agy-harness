---
name: harness-orchestrator
description: "Ana orkestrasyon: jev_classify ile rota seçer, phase-brief.md paralel Faz kapsüllerini ve orantılı PR kapılarını yönetir."
---

# Harness Orchestrator

`alps-agy-harness` eklentisinin ana giriş ve yönlendirme prosedürüdür. Her yeni özellik, hata analizi, teknik borç temizliği veya PR inceleme oturumunda işin boyutuna göre orantılı mühendislik kapılarını işletir. Tüm CLI çağrılarında `SessionStart` mesajındaki `cli` yolunu (`python3 .agents/plugins/alps-agy-harness/scripts/harness.py`) kullanın.

## 1. Paralel Faz Kapsülü Hızlı Yolu (`Faz 1..N` Worktree Oturumları)

Oturum başında aktif dal için `.harness/state/<branch-slug>/phase-brief.md` ve `track.json` dosyalarını kontrol edin:
1. Her iki dosya mevcutsa (`init-worktrees` tarafından ön-tohumlanmış paralel Faz oturumu):
   - **İlk iş olarak `phase-brief.md` kapsülünü `read_file` ile okuyun.**
   - **`jev_classify` ve `spec-governance` adımlarını tamamen atlayın** (0 tekrar keşif).
   - Yalnızca kapsülde ilan edilen `modifyFiles` ve `createFiles` yollarına dokunun (`maxNewFiles` ve `maxNetLoc` bütçelerine sadık kalın).
2. Her **Görev** tamamlanıp `quiet` testleri yeşil geçtiğinde özellik dalında atomik `git commit` atın; PR açılışı veya yerel `git merge --ff-only` işlemini yalnızca **Fazın tüm görevleri bittiğinde tek seferde** yürütün.

---

## 2. Standart İstek Sınıflandırması (`jev_classify` & Sıfır-Fallback)

Ön-tohumlanmış `phase-brief.md` yoksa `call_mcp_tool` ile `alps-jev` (`<pluginDir>_alps-jev`) sunucusundaki `jev_classify` aracını çağırın:

```json
{
  "classes": ["quick_fix", "bug_investigation", "small_change", "full_project", "pr_review", "entropy_sweep"],
  "query": "<Kullanıcı talebi>",
  "act_above": 0.80
}
```

- **Sıfır-Fallback Kuralı:** `alps-jev` veya `.harness/secrets.env` içindeki `TYPESAFE_API_KEY` erişilemezse **asla tahmin yürütmeyin**; derhal durup kullanıcıdan `python3 <cli> doctor` çalıştırmasını isteyin.
- Güven skoru `< 0.80` ise güvenli varsayılan olarak `full_project` rotasını seçin ve dal damgasını yazın:
  ```bash
  python3 <cli> track --class <quick_fix|bug_investigation|small_change|full_project|pr_review|entropy_sweep>
  ```
  *(Kısayol: `quick_fix` için `python3 <cli> quick-fix`; Spec/Plan veya inceleme kaydı oluşmuş dalda sonradan `quick-fix` basmak `PreToolUse` `force_ask` onayına tabidir.)*

---

## 3. İş Sınıfına Göre Orantılı Tören Matrisi (*Track Proportionality*)

| İş Sınıfı (`track`) | Dosya / Net LOC Bütçesi | Plan & `spec-plan` Kapısı | Pre-PR & Mutasyon Kapısı | Post-PR / Merge Denetimi |
| :--- | :--- | :--- | :--- | :--- |
| **`quick_fix`** | `0` yeni, `<= 80` LOC | Yok (`track.json` bütçe kilidi) | Muaf (`quiet` test + temiz ağaç zorunlu; bütçe aşımı `STAMP_MISSING` ile **reddedilir**) | **`pr-auditor-lite`** (`<= 6` tur; güvenlik dosyası değiştiyse otomatik tam `pro` moda yükselir) |
| **`bug_investigation`** | `<= 1` yeni, `<= 120` LOC | Deterministik `validate-plan` (`0` LLM tokenı) | `pre-pr-run` (`maxReviewRounds` Pre-PR + regresyon testi + `mutation`) | Damga-duyarlı **Hibrit `pr-auditor`** (+ boyut mandalı) |
| **`small_change`** | `<= 2` yeni, `<= 5` dosya, `<= 250` LOC | `createFiles > 0` veya ADR varsa `spec-plan`; yoksa `validate-plan` | `pre-pr-run` (`Pre-PR` + `mutation` + koşullu `ui`) | Damga-duyarlı **Hibrit `pr-auditor`** (+ boyut mandalı) |
| **`full_project`** | Faz JSON `maxNewFiles` / `maxNetLoc` | `Faz 0` öncesi 1 kez `spec-plan` + `validate-plan`; `Faz 1..N` kapsül miras alır | Faz başına tek PR öncesi `pre-pr-run` (+ koşullu `ui`) | Faz PR'ı başına **Hibrit `pr-auditor`** (+ boyut mandalı) |
| **`entropy_sweep`** | `0` yeni, `<= 5` dosya, `<= 150` LOC | Deterministik bütçe kilidi (`entropy-sweep` skill'i) | `pre-pr-run` (`Pre-PR` + `mutation`) | Damga-duyarlı **Hibrit `pr-auditor`** |
| **`pr_review`** | `0` dosya (salt-okunur) | Yok (üretim/test yazımı engelli) | Muaf (mevcut PR incelenir) | **Tam 7-Boyutlu `pr-auditor`** (`pro`, `HIGH` efor) |

---

## 4. Dal İzolasyonu, Bağlam Kalkanı, Alt Ajanlar ve Yaşam Döngüsü

1. **Korumalı Dal Kilidi (`main|master|trunk`):**
   - `main` üzerinde üretim kodu düzenlemek veya referansı doğrudan hareket ettirmek (`git commit`, `git reset`, `git rebase`, `--ff-only` dışı `git merge`, `git push . <dal>:main`, `git update-ref`) `reference-transaction` ve `PreToolUse` tarafından engellenir.
   - Üretim koduna dokunmadan önce özellik dalına (`feat/<konu>`, `fix/<konu>`) veya `.worktrees/faz-<N>-<slug>` ortamına geçin (`main` üzerinde yalnızca `/AGENTS.md`, `PRODUCT.md`, `DESIGN.md`, `docs/superpowers/specs/*` ve `docs/canon/*` taslaklanabilir).
2. **Otomatik Bağlam Kalkanı & JIT Platform Kuralları:**
   - `PreInvocation`, dokunulan ilk platform dosyasında (`dotnet`, `android`, `angular`, `ios`) özlü katman değişmezlerini oturumda tek kez enjekte eder.
   - Derleme/test komutlarını `python3 <cli> quiet <etiket> -- <komut...>` (`.harness/logs/last.log`), mobil logları `python3 <cli> mobile-logs --platform ios|android` üzerinden çalıştırın (`shield.autoQuiet == "on"` iken `PreToolUse` gürültülü komutları otomatik sarar).
3. **Alt Ajan Katman Etiketi & Toplu `jev` Disiplini:**
   - Her `invoke_subagent` promptunun başına işin karmaşıklığına uygun `[TIER: trivial_lookup|bounded_execution|multi_module_integration|critical_architecture_or_audit]` etiketi ekleyin (`workspace="branch"` yasaktır; `.harness/config.json` `routingProfile: "quality"|"economy"` katmanı kilitler).
   - `<= 8` dosyalık değişikliklerde `jev_triage` çağrısını atlayın; aday bulgu doğrulama ve puanlamalarını `1 + 2k` tekil çağrı yerine **tek toplu `jev_ask`** çağrısında gönderin.
4. **Kapsam Kilidi ve Kapanış:**
   - Görev dışı iyileştirmeleri koda sokmayın; tek satır olarak yerel `docs/parking-lot.md` dosyasına not edin (`.harness/` ve `docs/{canon,superpowers,walkthroughs,parking-lot.md}` asla `git add` edilmez).
   - Kodlama bitince `pre-pr-readiness` skill'i ile damgaları tamamlayın, ardından `gh pr create` veya `main` üzerinde `git merge --ff-only <dal>` çalıştırın ve `Stop` kancası tetiklendiğinde `review-pr` (`pr-auditor` + `clear-pr-audit`) ile döngüyü kapatın.
