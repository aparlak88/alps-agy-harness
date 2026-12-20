# `alps-agy-harness`

Google Antigravity (App, IDE ve `agy` CLI) için geliştirilmiş, proje klasörü içinde izole çalışan (`0` harici bağımlılık, `0` proje dışı erişim) mühendislik ve kalite eklentisidir.

## Ne İşe Yarar?

- **Dal ve Güvenlik Koruması:** `main|master|trunk` dallarına doğrudan commit ve güvenli olmayan referans hareketlerini fiziksel git kancası (`reference-transaction`) ve `PreToolUse` kancalarıyla engeller; `.harness/secrets.env` ve yapılandırma dosyalarını korur.
- **Orantılı Kalite Kapıları:** İşin boyutuna göre (`quick_fix`, `small_change`, `full_project` vb.) dosya/LOC bütçesi uygular, gürültülü derleme/test çıktılarını `quiet` ile sıkıştırır ve UI değişikliklerinde tarayıcı doğrulama damgası ister.
- **Çapraz Ajan İncelemesi ve Mutasyon Testi:** PR/birleştirme öncesinde bağımsız çapraz ajan incelemesi (`agy_opus` → `claude_cli` → `openrouter`) ve artımlı mutasyon testi çalıştırır.
- **Paralel Faz ve Kendi Kendini Geliştirme:** Çok fazlı planları doğrular, her faz için izole worktree kapsülleri açar ve birleştirme sonrası telemetriye göre projenin `AGENTS.md` kurallarını (`AGR-NNN`) güncelleyebilir.

## Çalışma Akışı

1. **Sınıflandırma ve Planlama:** Talep boyutuna göre iş sınıfı seçilir (`track`). Büyük işlerde 3 katmanlı plan (`Plan → Faz 0..N → Görev 1..K`) `validate-plan` ile doğrulanır; `Faz 0` sonrası paralel fazlar için `init-worktrees` ile izole worktree'ler açılır.
2. **Geliştirme ve Test:** Çalışma yalnızca özellik dalında veya faz worktree'sinde yapılır. Derleme ve testler `quiet` üzerinden çalıştırılır, her yeşil görev sonunda commit atılır.
3. **Pre-PR Kalite Kapıları (`pre-pr-run`):** Sırasıyla çapraz ajan incelemesi, artımlı mutasyon testi, (varsa) UI doğrulaması ve `verify-pr-stamps` kontrolü tamamlanır.
4. **Birleştirme ve Denetim:** Damgalar `OK` olduğunda PR açılır veya `main` üzerine `git merge --ff-only` ile birleştirilir. Sonrasında `pr-auditor` tek geçişli son denetimi yapıp `clear-pr-audit` ile döngüyü kapatır; gerektiğinde `evolve` ile proje kuralları güncellenir.

## Kurulum

1. Eklentiyi hedef projenin `.agents/plugins/alps-agy-harness/` dizinine klonlayın veya kopyalayın:
   ```bash
   git clone https://github.com/aparlak88/alps-agy-harness.git .agents/plugins/alps-agy-harness
   ```
2. Proje kökünde `.harness/secrets.env` dosyasını oluşturup kullandığınız anahtarları ekleyin (ajan araçları bu dosyayı okuyamaz):
   ```dotenv
   TYPESAFE_API_KEY=...
   OPENROUTER_API_KEY=...
   ```
3. Ortam doktoruyla `.gitignore` kurallarını, varsayılan yapılandırmayı, kök `AGENTS.md` dosyasını ve git dal kilidini kurun:
   ```bash
   python3 .agents/plugins/alps-agy-harness/scripts/harness.py doctor --fix --yes
   python3 .agents/plugins/alps-agy-harness/scripts/harness.py doctor
   ```
