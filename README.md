# `alps-agy-harness` — Google Antigravity Mühendislik ve Kalite Harness Eklentisi (`v1.2.3`)

`alps-agy-harness`, Google Antigravity (App, IDE ve `agy` CLI) için tasarlanmış; **%100 proje klasörü içi kum havuzu izolasyonu**, **Clean Architecture dikey dilim disiplini**, **parametrik çapraz ajan incelemesi**, **7 dilli artımlı mutasyon testi** ve **minimum token yakımı** sağlayan yerel (*project-scoped*) bir mühendislik eklentisidir.

---

## 1. Temel Mimari Özellikler

- **Yalnızca Proje Kapsamlı Kurulum & Sıfır Dış Erişim:** Yalnızca `<proje>/.agents/plugins/alps-agy-harness/` (veya öz-geliştirme depo kökü/worktree'si) altında çalışır; kullanıcı ev dizini, global yapılandırma/önbellek klasörleri, işletim sistemi tanılama raporları veya sistem geçici dizinleri gibi proje dışı hiçbir yola okuma/yazma yapmaz. Python `>= 3.9` standart kütüphanesiyle çalışır (`0` üçüncü parti `pip` bağımlılığı, `0` `.sh` betiği, `0` arka plan daemon'ı).
- **%80+ Sabit Bağlam Token Ekonomisi:** Tekil özlü `rules/AGENTS.md` (`<= 3 KB`), `PreInvocation` üzerinde idempotent JIT platform enjeksiyonu (`dotnet`, `android`, `angular`, `ios`), `run-jev-mcp.py` `tools/list <= 3.500` bayt JSON-RPC şema sıkıştırması, `SessionStart` sıfır-token `metadata.user_markdown` ayrımı ve `<= 140` karakterlik `SKILL.md` açıklamalarıyla Antigravity `20.000` token kural bütçesini korur.
- **Fail-Closed Kancalar & Fiziksel Git Dal Kilidi:** `hooks.json` (`timeout: 30` + `harness.py` 25 sn iç watchdog) beklenmeyen her hatada olaya-özel güvenli `protojson` zarfı (`PreToolUse` için `deny`) döndürür; `git rev-parse --git-path hooks` altındaki `reference-transaction` kilidi `main|master|trunk` üzerinde doğrudan commit ve *non-ff* güncellemeleri fiziksel olarak reddeder.
- **Yaşayan Kök `<proje>/AGENTS.md` ve Post-Merge Öz-Geliştirme (`evolve`):** Hedef proje kökünde kullanıcı kurallarını ve `sha256` korumalı `<!-- HARNESS_EVOLVED_START/END -->` bloğunu barındırır; her PR birleştirmesinden sonra boyut bazlı `escapeCount` ve `rule_hit` telemetrisine göre `AGR-<NNN>` ekleme-çıkarma analizi ve otomatik boyut mandalı (*ratchet*) uygular.

---

## 2. Kurulum ve İlk Hazırlık

1. Eklentiyi hedef projenin `.agents/plugins/alps-agy-harness/` dizinine yerleştirin.
2. Proje kökünde `.harness/secrets.env` dosyasını kendi editörünüzde oluşturun (ajan araçlarının bu dosyayı okuması `PreToolUse` tarafından engellenir):
   ```dotenv
   TYPESAFE_API_KEY=...
   OPENROUTER_API_KEY=...
   ```
3. Ortam doktorunu çalıştırarak `.gitignore` kurallarını, varsayılan `.harness/config.json` dosyasını ve yaşayan kök `<proje>/AGENTS.md` başlangıç dosyasını hazırlayın:
   ```bash
   python3 .agents/plugins/alps-agy-harness/scripts/harness.py doctor --fix --only gitignore --yes
   python3 .agents/plugins/alps-agy-harness/scripts/harness.py doctor --fix --only agents-md --yes
   python3 .agents/plugins/alps-agy-harness/scripts/harness.py doctor
   ```

---

## 3. Yapılandırma (`.harness/config.json`)

`.harness/config.json` mevcut değilse yerleşik güvenli varsayılanlar uygulanır:
- **Parametrik Törenler:** `walkthrough` ve `glossary` varsayılan olarak `"off"` değerindedir (`docs/canon/glossary.md` varsa kaynak koddaki deterministik `Forbidden Aliases` taraması `"off"` modunda da aktif kalır).
- **Çapraz Ajan Sağlayıcı Zinciri ve Devre Kesici:** `review.providers` varsayılan olarak `["agy_opus", "claude_cli", "openrouter"]` sırasını, `review.openrouterModel` ise `"nvidia/nemotron-3-ultra-550b-a55b:free"` modelini kullanır; `review.maxReviewRounds` (`1..5`, varsayılan `2`) aşıldığında `exit 43` devre kesicisi tetiklenir. Sağlayıcı/model sapmaları ve `config.json` üstü `--max-rounds` çağrıları *verdict shopping* engeli kapsamında `PreToolUse` `force_ask` onayına tabidir.
- **İş Sınıfı Bütçeleri (`budgets`):** `quick_fix` (`0` yeni dosya, `<= 80` LOC), `bug_investigation` (`<= 1` yeni, `<= 120` LOC), `small_change` (`<= 2` yeni, `<= 5` dosya, `<= 250` LOC), `entropy_sweep` (`0` yeni, `<= 5` dosya, `<= 150` LOC) ve `pr_review` (`0` dosya).

---

## 4. Paralel Faz Mimarisi ve Kalite Yaşam Döngüsü

1. **Üç Katmanlı Planlama (`spec-governance`):** Çok fazlı planlar `Plan -> Faz 0 -> Faz 1..N -> Görev 1..K` hiyerarşisini izler (alt fazlar yasaktır). Her Faz JSON bloğu ve 1'e 1 `createFiles` gerekçe tablosu `validate-plan --plan PLAN.md --check-assets` ile doğrulanır.
2. **Sıfır-Keşifli Worktree Kapsülleri (`init-worktrees`):** `Faz 0` `main` dalına birleştikten sonra `init-worktrees --plan PLAN.md` komutu `.worktrees/faz-<N>-<slug>` dizinlerini ve her Faz için ön-tohumlanmış `track.json` + `phase-brief.md` (`<= 6 KB`) kapsüllerini `0` LLM tokenı yakarak üretir.
3. **Görev Bazlı Commit, Faz Bazlı PR / `--ff-only` Merge (`pre-pr-readiness` & `review-pr`):**
   - Her görev sonunda `quiet` testleri yeşilken commit atılır; Faz tamamlandığında `pre-pr-run` çalıştırılır (`agy_opus` `exit 44` dönerse üretilen `.harness/state/<slug>/agy-opus-workflow.py` `run_workflow` ile koşturulup `pre-pr-run --resume` çağrılır).
   - `verify-pr-stamps == OK` sonrasında `gh pr create` veya `main` üzerinde `git merge --ff-only <dal>` yürütülür; `Stop` kancası tek geçişli `pr-auditor` (`clear-pr-audit --dimensions <d1..d7>`) tamamlanana kadar oturumu açık tutar.

---

## 5. Tekil CLI Alt Komut Özeti (`scripts/harness.py`)

```text
python3 .agents/plugins/alps-agy-harness/scripts/harness.py <alt-komut> [seçenekler] [--json]

Kanca & Planlama:
  hook <session-start|pre-invocation|pre-tool|post-tool|stop>
  track --class <quick_fix|bug_investigation|small_change|full_project|pr_review|entropy_sweep> [--confidence <0..1>]
  quick-fix [--confidence <0..1>]
  context7 --package <ad> --version <sürüm> --source <locked|greenfield-latest>
  validate-plan --plan <yol> [--check-assets]
  init-worktrees --plan <yol> [--phase <n> | --refresh]

Kalite Kapıları & Damgalar:
  pre-pr-run [--plan <yol>] [--target <yol> ...] [--resume]
  review --kind <spec-plan|pre-pr|tdd> [--prepare | --resume | --record-file <f> | --record-stdin | --agent-step-failed <neden>] [--auto-stamp]
  pr-review --verdict <PASS|FAIL> --critical <n> --important <n> --provider <ad> --model <id> [--circuit-breaker-override --reason <m>]
  mutation [--auto-stamp] [--threshold <n>] [--llm-report <dosya>] [--dry-run] [--full | --incremental] [--reset-rounds]
  ui --verdict <PASS|FAIL> --p0 <n> --p1 <n> [--target <yol> ...]
  security-scope
  security --verdict <PASS|FAIL> --critical <n> --important <n> [--audited-head <oid>]
  verify-pr-stamps [--branch <dal>]
  clear-pr-audit [--verdict <PASS|CHANGES_REQUESTED>] [--critical <n>] [--important <n>] [--dimensions <d1,d2,...>] [--branch <dal>]

Operasyon & Öz-Geliştirme:
  quiet <etiket> -- <komut...>
  mobile-logs --platform <ios|android> [--bundle-id <id>] [--package <pkg>] [--last <süre>] [--screenshot <yol>]
  doctor [--json] [--fix [--dry-run] [--yes] [--only <gitignore|config|agents-md>]]
  retro [--last <n>] [--out <dosya>]
  evolve [--check | --propose | --apply <öneri-id> | --rollback <evrim-id> | --close-branch <dal>] [--json]
  lessons-suggest
```

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **`codeTreeSha`** | Yerel yürütme çıktıları hariç tutularak hesaplanan ve kalite damgalarını çalışma ağacının tam durumuna bağlayan kriptografik özet. |
| **JIT Platform Enjeksiyonu** | `PreInvocation` kancasının yalnızca dokunulan platforma (`dotnet`, `android`, `angular`, `ios`) ait özlü katman kurallarını oturumda tek kez yüklemesi. |
| **`phase-brief.md`** | `Faz 0` sonrasında `init-worktrees` tarafından `0` LLM tokenıyla üretilen, görev satır işaretçili ve `<= 6 KB` tavanlı paralel Faz bağlam kapsülü. |
| **Boyut Mandalı (*Ratchet*)** | Örneklemeli bir `pr-auditor` boyutunda kaçak bulgu yakalandığında `evolve` motorunun o boyutu otomatik olarak tam denetim listesine yükseltmesi. |
