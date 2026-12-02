# Tasarım Spesifikasyonu: Faz 1 — Test Runner Sağlamlaştırma ve Çapraz Platform CI

**Tarih:** 2026-11-30  
**Dal:** `feat/faz1-test-runner-and-ci`  
**Durum:** Onaylandı ve Uygulandı  
**Kapsam:** `tests/run-all.sh`, `tests/test-helpers.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-manifest.sh`, `tests/test-plugin-bundle.sh`, `tests/test-stamp-and-common.sh`, `tests/test-utilities.sh`, `sidecars/harness-daemon/daemon.py`, `.github/workflows/test.yml`

---

## 1. Niyet (Intent) ve Problem Tanımı

Mevcut test çalıştırıcısı (`tests/run-all.sh`) şu anda **9 test suite** çalıştıracak şekilde yapılandırılmıştır; ancak satır 37, 39 ve 42'de `set -euo pipefail` etkinken `total=0` durumunda `((total++))`, `((passed++))`, `((failed++))` ifadelerini kullanmaktadır.

- **Bash sürüm tuzağı:** Bu makinedeki macOS `/bin/bash` (`3.2.57`) `((total++))` ifadesinden `exit 1` döndürse de tarihsel bir Bash 3.2 davranışı nedeniyle `set -e` altında döngüyü sonlandırmamaktadır. Ancak **Bash 4.1+ (`ubuntu-latest` CI dahil)** üzerinde `((total++))` ifadesi `total=0` iken anında `exit 1` ile betiği durdurur ve hiçbir suite koşmadan runner'ı çökertir.
- **Ek platform ve CI boşlukları:**
  1. `tests/test-sidecar-daemon.sh` içinde 5 ayrı noktada (satır 49, 64, 468, 902, 1062) aynı `((i++))` kalıbı yer alır.
  2. `sidecars/harness-daemon/daemon.py` satır 139'da `sun_path` uzunluk korumasını yalnızca `sys.platform == "darwin"` için uygular (`MACOS_UNIX_PATH_MAX = 103`), ancak `tests/test-sidecar-daemon.sh` satır 243'te platform ayırt etmeden `"sun_path limit"` hatası bekler; bu durum Linux üzerinde kesin başarısızlığa yol açar.
  3. `tests/test-sidecar-daemon.sh` satır 1245'te daemon otomatik başlatma süresi için sabit `2000` ms eşiği kullanır; yavaş paylaşımlı CI runner'larında bu eşik kırılganlık yaratır.
  4. `chmod 0644` veya `0755` tabanlı izin reddi testleri konteyner içinde `root` (`id -u == 0`) ile çalıştırıldığında çekirdek izin kontrollerini atlayabilir.
  5. Depoda `.github/workflows/` dizini yoktur; `shellcheck -S warning` ise şu anda `tests/` altında **6 uyarı** (`SC2207`, `SC2088`, `SC2034`) üretmektedir.

---

## 2. Hedefler, Kapsam Dışı (Non-Goals) ve Anti-Hedefler

### Hedefler (Goals)
- `((x++))` kalıbının tamamını `x=$((x + 1))` biçimine dönüştürerek Bash 3.2 ve Bash 4.1+ (`set -euo pipefail`) üzerinde birebir deterministik davranış sağlamak.
- Ana runner (`tests/run-all.sh`) çıkış kodunu doğrulayan izole bir meta-test eklemek (geçen sahte suite → `exit 0`, kalan sahte suite → `exit 1`).
- `sidecars/harness-daemon/daemon.py` içinde platform-duyarlı `sun_path` sınırını uygulamak (`darwin` için `104` bayt `sun_path` alanı / güvenli sınır `103`, Linux için `108` bayt `sun_path` / güvenli sınır `107`) ve testi her iki platformda geçerli kılmak.
- `HARNESS_PERF_BUDGET_MS` (varsayılan `2000`) ortam değişkeni ile performans eşiğini yapılandırılabilir yapmak.
- `id -u` değeri `0` olan ortamlarda dosya/dizin izin reddi kontrollerini açık `SKIP` mesajıyla korumak.
- Mevcut 6 `shellcheck` uyarısını temizlemek ve `.github/workflows/test.yml` altında PR/main koşularını tek bir `ubuntu-latest` işinde (`shellcheck` + `bash tests/run-all.sh`) birleştirip `macos-latest` (`/bin/bash tests/run-all.sh`) işini isteğe bağlı `workflow_dispatch` kapısına bağlamak.

### Kapsam Dışı (Non-Goals)
- Yeni güvenlik kancası mantığı, HMAC imzalama veya `harness-doctor` katman ayrımı yapmak (bunlar Faz 2–4 kapsamındadır).
- CI içinde `harness-doctor.sh --json` çalıştırmak (temiz runner'da 13 `FAIL` ürettiği doğrulandığından Faz 4'teki doctor katmanlaştırmasına kadar CI'a konmaz).

### Anti-Hedefler (Anti-Goals)
- `shellcheck ... || true` ile lint hatalarını sessizce yutmak.
- Bash 3.2 uyumsuz `mapfile` veya ilişkisel dizi (`declare -A`) sözdizimi kullanmak.

---

## 3. Mimari Kararlar (ADR)

### ADR-01: Bash 3.2 Uyumlu Aritmetik ve Dizi Sıralama
- **Karar:** Tüm sayaç artışları `var=$((var + 1))` olarak yazılır; `SC2207` uyarılarını gidermek için Bash 3.2'de `mapfile` bulunmadığından `while IFS= read -r line; do ... done < <(printf '%s\n' ... | sort)` kalıbı kullanılır.
- **Gerekçe:** `macos-latest` üzerindeki `/bin/bash` (`3.2.57`) `mapfile` ve `readarray` desteklemez; `read -r` döngüsü hem macOS 3.2 hem Ubuntu Bash 5.x üzerinde uyumludur.

### ADR-02: Platform-Duyarlı `sun_path` Limiti
- **Karar:** `sidecars/harness-daemon/daemon.py` içinde `sun_path` sınırı platformdan türetilir: `darwin` için `104` (`sock_bytes >= 104`, yani `<= 103` izinli), Linux (`linux*`) için `108` (`sock_bytes >= 108`, yani `<= 107` izinli); testler ise limitin üzerinde bir yol uzunluğu üreterek her iki platformda `"sun_path limit"` mesajını doğrular.

### ADR-03: Çekirdek Paket Sayısı Kilidinin Güncellenmesi
- **Karar:** `.github/workflows/test.yml` eklendiğinde `tests/test-plugin-bundle.sh` satır 108'deki çekirdek dosya sayısı kilidi (`53`) repo gerçekliğine uygun şekilde güncellenir (ya `^\\.github/` dokümantasyon/CI hariç tutulur ya da beklenen sayı `54` yapılır — tasarım tercihi olarak CI workflow'larını da korumalı kapsamda sayıp beklenen sayıyı açıkça güncellemek veya açık bir kategori filtresi eklemek plan aşamasında netleştirilir).

---

## 4. Teknik Tasarım Ayrıntıları

1. **Aritmetik Düzeltme:**
   - `tests/run-all.sh`: `((total++))` → `total=$((total + 1))`, `((passed++))` → `passed=$((passed + 1))`, `((failed++))` → `failed=$((failed + 1))`.
   - `tests/test-sidecar-daemon.sh`: satır 49, 64, 468, 902, 1062 içindeki `((i++))` → `i=$((i + 1))`.
   - `tests/` ve `scripts/` altında kalan başka `((...++))` / `((...--))` kullanımları `grep -rnE` ile taranıp sıfırlanır.
2. **Runner Çıkış Kodu Meta-Testi (`tests/test-manifest.sh`):**
   - Geçici bir test dizinine `tests/run-all.sh` ve `tests/test-helpers.sh` referansıyla geçen sahte bir `test-pass.sh` koyulup `bash run-all.sh` çalıştırılır → çıkış `0` doğrulanır.
   - Kalan sahte bir `test-fail.sh` eklendiğinde çıkış `1` ve özet çıktısında `1 passed, 1 failed, 2 total` doğrulanır.
3. **Daemon `sun_path` & Performans & Root Korumaları:**
   - `sidecars/harness-daemon/daemon.py`: `UNIX_PATH_MAX_DARWIN = 104`, `UNIX_PATH_MAX_LINUX = 108` sabitleri tanımlanır; `NUL` sonlandırıcı dahil edilerek `sock_bytes >= limit` ise `ValueError("AF_UNIX socket path exceeds ... sun_path limit ...")` fırlatılır.
   - `tests/test-sidecar-daemon.sh`: `long_dir` uzunluğu platform sınırını kesin aşacak biçimde (`115` karakter) kurulur; `t_ms` kontrolü `budget_ms="${HARNESS_PERF_BUDGET_MS:-2000}"` kullanır; `id -u` `0` ise dosya/dizin izin reddi alt kontrolleri `SKIP` mesajı basarak atlanır.
   - `tests/test-stamp-and-common.sh` ve `tests/test-sidecar-daemon.sh` içindeki yürütülebilirlik/izin testlerinde `if [ "$(id -u)" -eq 0 ]; then ... fi` koruması eklenir.
4. **Shellcheck Temizliği ve GitHub Actions (`.github/workflows/test.yml`):**
   - `tests/run-all.sh` (L25), `tests/test-helpers.sh` (L120), `tests/test-plugin-bundle.sh` (L198), `tests/test-sidecar-daemon.sh` (L1803), `tests/test-stamp-and-common.sh` (L1008), `tests/test-utilities.sh` (L659) içindeki 6 uyarı düzeltilir.
   - `.github/workflows/test.yml`:
     - Tetikleyiciler: `push: { branches: [main] }`, `pull_request: { branches: [main] }`, `workflow_dispatch:` + `concurrency` (`cancel-in-progress: true`) ile yinelenen PR koşuları engellenir.
     - `test` işi (`ubuntu-latest`): `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` (hatada CI kırılır) ve `bash tests/run-all.sh` (`HARNESS_PERF_BUDGET_MS: "5000"`).
     - `test-macos` işi (`macos-latest`, `if: github.event_name == 'workflow_dispatch'`): elle tetiklendiğinde `/bin/bash tests/run-all.sh` çalıştırır (rutin PR maliyetini sıfırlar).

---

## 5. TDD Doğrulama Planı ve Kabul Kriterleri

### Önce FAIL Testi
1. Bash 4+ (veya mevcut kalıp altında `bash -c 'set -euo pipefail; total=0; ((total++))'`) ile `run-all.sh` hatasını yeniden üreten ve `test-pass.sh` / `test-fail.sh` runner testini ekle → mevcut `run-all.sh` ile başarısızlığını gör.
2. Linux `sun_path` kontrolü eksikliği ve 6 `shellcheck` uyarısının mevcut durumda hata verdiğini kaydet.

### Kabul Kriterleri
- `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` sıfır uyarı / `exit 0` döner.
- Hem macOS (`/bin/bash`) hem Linux (`ubuntu-latest` Bash 5.x) üzerinde `tests/run-all.sh` **9/9 suite PASS** ve `exit 0` verir.
- Runner meta-testi geçen sahte suite'te `0`, kalan sahte suite'te `1` döndüğünü kanıtlar.
- `.github/workflows/test.yml` GitHub Actions üzerinde yeşil geçer.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **`set -euo pipefail`** | Bash'te herhangi bir komut sıfır dışı döndüğünde, tanımsız değişken okunduğunda veya pipe içinde hata oluştuğunda betiği durduran güvenlik modu. |
| **Bash 3.2 Quirk** | macOS sistemindeki `/bin/bash` 3.2 sürümünün bazı aritmetik `((...))` ifadelerinde `set -e` tetiklememesi davranışı. |
| **Meta-Test** | Doğrudan üretim kodunu değil, test çalıştırıcı altyapısının kendisini (ör. çıkış kodlarını) doğrulayan test. |
| **ShellCheck** | POSIX ve Bash kabuk betiklerindeki sözdizimi hatalarını, alıntılama açıklarını ve taşınabilirlik risklerini yakalayan statik analiz aracı. |
| **`sun_path`** | `struct sockaddr_un` içinde Unix domain socket dosya yolunu tutan sabit boyutlu alan (Darwin'de 104, Linux'ta 108 bayt). |
