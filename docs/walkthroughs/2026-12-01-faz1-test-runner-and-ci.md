# Pull Request Mühendislik Rehberi: Faz 1 — Test Runner Sağlamlaştırma ve Çapraz Platform CI

---

## 1. Problem Bağlamı ve Mimari Kararlar

### Çözülen Gerçek Problem ve Kök Bağlam
`alps-agy-harness` deposunda mevcut 9 test paketini yürüten `tests/run-all.sh` ve yardımcı test betikleri yalnızca yerel macOS `/bin/bash` (`3.2.57`) üzerinde manuel olarak koşulabiliyordu ve hem çapraz platform uyumluluğu hem de sürekli entegrasyon (CI) otomasyonu açısından 5 kritik kırılganlık taşıyordu:
1. **Bash 4+ `set -euo pipefail` Altında `((x++))` Çökmesi:** `tests/run-all.sh` (satır 37, 39, 42) ve `tests/test-sidecar-daemon.sh` (satır 49, 64, 468, 902, 1062) `set -euo pipefail` etkinken `total=0`, `passed=0`, `failed=0`, `i=0` gibi sıfır değerli sayaçlarda `((var++))` ifadesini kullanıyordu. macOS sistem `/bin/bash` `3.2.57` bu ifadeden `exit 1` döndürmesine rağmen tarihsel bir Bash 3.2 davranışı (*quirk*) nedeniyle betiği sonlandırmazken, **Bash 4.1+ (`ubuntu-latest` CI dahil)** üzerinde `((total++))` ifadesi ilk paketten önce betiği anında `exit 1` ile durduruyordu.
2. **Eksik Linux `AF_UNIX` `sun_path` Sınır Koruması:** `sidecars/harness-daemon/daemon.py` içindeki `validate_and_prepare_socket_dir()` fonksiyonu yalnızca `sys.platform == "darwin"` durumunda `MACOS_UNIX_PATH_MAX = 103` (`> 103`) kontrolü yapıyordu; Linux (`sun_path` sınırı `108` bayt, NUL sonlandırıcı dahil) üzerinde soket yolu uzunluğu denetlenmiyor ve `tests/test-sidecar-daemon.sh` içindeki `long_dir` kontrolü Linux'ta başarısız oluyordu.
3. **Sabit Performans Bütçesi ve `root` (`uid 0`) İzin Testi Kırılganlığı:** `tests/test-sidecar-daemon.sh` `session-start` otomatik başlatma süresini sabit `2000` ms eşiğiyle doğruluyordu; paylaşımlı CI runner'larında bu değer yalancı başarısızlık üretme riski taşıyordu. Ayrıca `chmod 0644` veya yürütülebilir olmayan betik testleri (`tests/test-sidecar-daemon.sh` ve `tests/test-stamp-and-common.sh`) konteyner içinde `id -u == 0` (`root`) olarak çalışırken çekirdeğin dosya modu kısıtını atlaması nedeniyle başarısız olabiliyordu.
4. **6 Statik Analiz (`shellcheck`) Uyarısı:** `tests/run-all.sh`, `tests/test-helpers.sh`, `tests/test-plugin-bundle.sh`, `tests/test-sidecar-daemon.sh`, `tests/test-stamp-and-common.sh` ve `tests/test-utilities.sh` dosyalarında `SC2207`, `SC2088` ve `SC2034` olmak üzere toplam 6 `shellcheck -S warning` uyarısı vardı.
5. **Eksik GitHub Actions CI İş Akışı:** Depoda `.github/workflows/` dizini bulunmadığı için `push` ve `pull_request` olaylarında `shellcheck` ve macOS/Ubuntu test matrisi otomatik koşulmuyordu.

### Seçilen Mimari Yaklaşım ve Gerekçesi
- **Taşınabilir Bash 3.2 Aritmetik ve Dizi Kalıpları (`ADR-01`):** Tüm sayaç artışları `var=$((var + 1))` biçimine dönüştürüldü ve `SC2207` dizi bölme uyarıları Bash 3.2'de bulunmayan `mapfile`/`readarray` yerine `while IFS= read -r ...; do ... done < <(printf '%s\n' ... | sort)` kalıbıyla giderildi. Böylece hem macOS `/bin/bash` `3.2.57` hem Ubuntu `bash 5.x` üzerinde sıfır sözdizimi farklılığı sağlandı.
- **Platform-Duyarlı `sun_path` NUL-Bayt Koruması (`ADR-02`):** `sidecars/harness-daemon/daemon.py` içinde `UNIX_PATH_MAX_DARWIN = 104` ve `UNIX_PATH_MAX_LINUX = 108` tanımlanarak `sock_bytes >= limit` (`darwin` için `<= 103`, diğer POSIX/Linux için `<= 107` bayt izinli) koşuluyla `ValueError` fırlatılması sağlandı.
- **Çekirdek Paket Sayısı Kilidinin Güncellenmesi (`ADR-03`) ve Kademeli CI:** `.github/workflows/test.yml` eklendiğinde `tests/test-plugin-bundle.sh` içindeki çekirdek dosya kilidi `53` değerinden `54` değerine güncellendi; `harness-doctor.sh` ise temiz CI runner'ında beklenen yerel araç eksiklikleri nedeniyle Faz 4 doktor katmanlaştırmasına kadar CI dışında bırakıldı.

### Değerlendirilen Alternatifler ve Ödünleşimler (Trade-offs)

| Yaklaşım / Seçenek | Avantajlar | Dezavantajlar / Riskler | Karar |
| :--- | :--- | :--- | :--- |
| **Seçenek A (Uygulanan):** `var=$((var + 1))`, `while IFS= read -r` sıralama, platform `sun_path` sabitleri ve `54` paket kilidi | macOS Bash 3.2 ve Linux Bash 5.x ile %100 uyumlu; `shellcheck -S warning` sıfır uyarı; `.github/workflows/test.yml` de korunan paket kapsamında kalır | Yeni bir CI dosyası eklendiğinde `test-plugin-bundle.sh` kilidinin güncellenmesini gerektirir | **Seçildi** |
| **Seçenek B:** `SC2207` için `mapfile -t` kullanmak ve `.github/` dizinini `test-plugin-bundle.sh` sayımından hariç tutmak | Ubuntu üzerinde biraz daha kısa kod | `mapfile` macOS `/bin/bash` (`3.2.57`) üzerinde `command not found` hatasıyla çöker; `.github/` hariç tutulursa workflow silinmesi fark edilmez | Elendi |
| **Seçenek C:** `shellcheck` hatalarını CI'da `|| true` ile bastırmak | İlk aşamada hızlı yeşil CI | Gerçek regresyonları gizler ve Faz 1 Anti-Hedef kuralını doğrudan ihlal eder | Elendi |

---

## 2. Mimari ve Veri Akışı Diyagramları

### Çapraz Platform CI ve Test Yürütücü Mimarisi
```mermaid
flowchart LR
    Trigger["GitHub Event (push/pull_request main, workflow_dispatch)"] --> Concurrency["concurrency: cancel-in-progress: true"]
    Concurrency --> Workflow[".github/workflows/test.yml"]

    subgraph UbuntuJob ["test Job (ubuntu-latest, HARNESS_PERF_BUDGET_MS=5000)"]
        SC["shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh"] --> LinuxRunner["bash tests/run-all.sh (Bash 5.x)"]
    end

    subgraph MacManualJob ["test-macos Job (workflow_dispatch only)"]
        MacRunner["/bin/bash tests/run-all.sh (Bash 3.2.57)"]
    end

    Workflow --> UbuntuJob
    Workflow -->|workflow_dispatch| MacManualJob

    MacRunner --> RunAll["tests/run-all.sh (sorted_files loop & $((... + 1)))"]
    LinuxRunner --> RunAll
    RunAll --> Helpers["tests/test-helpers.sh (run_tests & while read sort)"]
    Helpers --> Suites["9 Test Suites (test-manifest.sh, test-sidecar-daemon.sh, test-plugin-bundle.sh ...)"]
```

### Daemon `sun_path`, Performans Bütçesi ve Root `uid 0` Doğrulama Akışı
```mermaid
sequenceDiagram
    autonumber
    participant CI as tests/test-sidecar-daemon.sh
    participant Helpers as _resolve_perf_budget_ms / _should_skip_nonexec_mode_for_root
    participant Daemon as sidecars/harness-daemon/daemon.py

    CI->>Daemon: validate_and_prepare_socket_dir(sock_path)
    Daemon->>Daemon: limit = UNIX_PATH_MAX_DARWIN (104) if darwin else UNIX_PATH_MAX_LINUX (108)
    alt len(sock_path.encode("utf-8")) >= limit
        Daemon-->>CI: ValueError("AF_UNIX socket path exceeds ... sun_path limit")
    else len < limit
        Daemon-->>CI: Dizin gerçekliği, UID ve 0700 izin kontrolüne devam eder
    end

    CI->>Helpers: _should_skip_nonexec_mode_for_root()
    alt id -u == 0 (root konteyner)
        Helpers-->>CI: stderr: "SKIP: root (uid 0) ..." (alt izin testi güvenle atlanır)
    else non-root kullanıcı
        Helpers-->>CI: chmod 0644 sonrası gerçek hata/exitCode 1 doğrulanır
    end

    CI->>Helpers: _resolve_perf_budget_ms([default_ms])
    Helpers-->>CI: HARNESS_PERF_BUDGET_MS sayısal ise onu, boş/geçersizse default_ms (session-start 2000, post-command-hooks 500) döndürür
```

---

## 3. Dosya Bazlı Değişiklik Analizi

`git diff --name-status origin/main..HEAD` çıktısındaki (`docs/walkthroughs/*` ve `docs/parking-lot.md` hariç) **14 üretilen ve güncellenen dosyanın** tamamı aşağıda detaylandırılmıştır:

### `.github/workflows/test.yml` — [ÜRETİLDİ] (`CI / GitHub Actions İş Akışı`)
- **Ne Değişti / Ne Üretildi?:** `push: { branches: [main] }`, `pull_request: { branches: [main] }` ve `workflow_dispatch` olaylarıyla tetiklenen, yinelenen PR koşularını önleyen `concurrency` (`cancel-in-progress: true`) grubuna sahip ve en az yetki ilkesiyle `permissions: contents: read` tanımlı maliyet-eniyilenmiş GitHub Actions iş akışı oluşturuldu. Tüm `actions/checkout` adımları değişken etiket (`@v4`) yerine doğrulanmış 40 karakterlik değişmez commit SHA (`actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4`) ve `persist-credentials: false` ile sabitlendi. PR/`main` koşularında çalışan tek `test` işi (`ubuntu-latest`, `timeout-minutes: 30`, `HARNESS_PERF_BUDGET_MS: "5000"`) `shellcheck` ve `jq` paketlerini sağlayıp önce hatayı bastırmadan (`|| true` olmadan) `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh`, ardından `bash tests/run-all.sh` çalıştırır. `test-macos` işi (`macos-latest`, `timeout-minutes: 30`) ise yalnızca `if: github.event_name == 'workflow_dispatch'` koşulunda `/bin/bash tests/run-all.sh` çalıştıracak şekilde kapılandı.
  ```yaml
  on:
    push:
      branches: [main]
    pull_request:
      branches: [main]
    workflow_dispatch:

  concurrency:
    group: ${{ github.workflow }}-${{ github.ref }}
    cancel-in-progress: true

  permissions:
    contents: read
  ...
  jobs:
    test:
      runs-on: ubuntu-latest
      timeout-minutes: 30
      env:
        HARNESS_PERF_BUDGET_MS: "5000"
      steps:
        - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
          with:
            persist-credentials: false
        - name: Run shellcheck
          run: shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh
        - name: Run test suite (Linux)
          run: bash tests/run-all.sh

    test-macos:
      if: github.event_name == 'workflow_dispatch'
      runs-on: macos-latest
      timeout-minutes: 30
      env:
        HARNESS_PERF_BUDGET_MS: "5000"
      steps:
        - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
          with:
            persist-credentials: false
        - name: Run test suite (macOS /bin/bash 3.2)
          run: /bin/bash tests/run-all.sh
  ```
- **Neden Değişti / Neden Üretildi?:** PR'larda aynı commit için çift (`push` + `pull_request`) koşu ve maliyetli `macos-latest` (10x tarife) ile ayrı `lint` VM başlatma giderlerini ortadan kaldırıp her PR/`main` itişinde `shellcheck` + tüm 9 test paketini tek bir `ubuntu-latest` koşucusunda doğrulamak, buna karşılık isteğe bağlı macOS `/bin/bash 3.2.57` CI doğrulamasını `workflow_dispatch` altında saklamak ve üçüncü parti CI eylemlerinde değişmez SHA sabitlemesi + `persist-credentials: false` + `contents: read` (`security-reviewer` Kural 7b) sağlamak için üretildi; temiz CI runner'da yerel eklenti/araç eksikliklerinden beklenen başarısızlıklar üreten `harness-doctor.sh` Faz 4'e kadar kapsam dışında bırakıldı.

### `docs/superpowers/specs/2026-11-30-faz1-test-runner-and-ci-design.md` — [ÜRETİLDİ] (`Tasarım Spesifikasyonu`)
- **Ne Değişti / Ne Üretildi?:** Faz 1 kapsamındaki Bash 3.2/4+ aritmetik tuzağı, platform-duyarlı `sun_path` limiti, `HARNESS_PERF_BUDGET_MS`, `id -u == 0` koruma dalları, 6 `shellcheck` uyarısı ve `.github/workflows/test.yml` tasarım kararlarını (`ADR-01`–`ADR-03`), kapsam dışı/anti-hedefleri ve TDD kabul kriterlerini belgeleyen spesifikasyon dosyası eklendi ve sonuna `## Teknik Terimler Sözlüğü` konuldu.
- **Neden Değişti / Neden Üretildi?:** Faz 1 uygulama dalında tekil kaynak gerçeği (*single source of truth*) oluşturmak ve `canon-auditor` niyet çapası denetiminde teknik gereksinimleri kanıtlamak için PR dalına dahil edildi.

### `docs/superpowers/plans/2026-12-01-faz1-test-runner-and-ci.md` — [ÜRETİLDİ] (`Uygulama Planı`)
- **Ne Değişti / Ne Üretildi?:** Faz 1 işini 4 atomik TDD görevine (Task 1: aritmetik düzeltme ve runner meta-testi; Task 2: Darwin/Linux `sun_path`, `HARNESS_PERF_BUDGET_MS` ve root `SKIP` korumaları; Task 3: 6 `shellcheck` uyarısı temizliği; Task 4: `.github/workflows/test.yml` ve `54` paket kilidi) bölen, her adımın `Files`, `Interfaces` ve önce-FAIL doğrulama komutlarını tanımlayan uygulama planı eklendi.
- **Neden Değişti / Neden Üretildi?:** Paralel Swarm işçilerinin (`impl-daemon` ve `impl-runner-ci`) çakışmasız dosya sahipliğiyle test-güdümlü geliştirme yapabilmesi ve `canon-pass.json` plan referansının bağlanması için PR dalına eklendi.

### `scripts/hooks/common.sh` — [GÜNCELLENDİ] (`Ortak Kanca Altyapısı`)
- **Ne Değişti / Ne Üretildi?:** `harness_read_stdin()` fonksiyonunun son satırındaki `export HOOK_INPUT WORKSPACE_ROOT` ifadesi `export WORKSPACE_ROOT` olarak güncellendi; `HOOK_INPUT` artık yalnızca çağıran kabuk içinde tanımlı (export edilmemiş) bir değişken olarak tutulur.
  ```bash
  # Keep HOOK_INPUT unexported: hooks pipe it via stdin, and exporting >= 128 KiB triggers E2BIG on Linux.
  export WORKSPACE_ROOT
  ```
- **Neden Değişti / Neden Üretildi?:** Tüm kancalar `HOOK_INPUT` değerini ortam değişkeniyle değil `printf '%s' "$HOOK_INPUT" | jq` / `python3` üzerinden stdin ile aktarır; Linux çekirdeğinde tek bir ortam değişkeni `MAX_ARG_STRLEN` (`128 KiB`) sınırını aştığında alt süreç başlatması `E2BIG` (`Argument list too long`) hatasıyla çöktüğünden (`ubuntu-latest` CI'daki `>= 120 KB` UTF-8 yük testi dahil) `HOOK_INPUT` export'u kaldırıldı.

### `scripts/lib/harness_core.py` — [GÜNCELLENDİ] (`Çekirdek Kanca Motoru`)
- **Ne Değişti / Ne Üretildi?:** `_is_trusted_coordinator_exe(raw_exe: str)` içinde `norm` değeri `COORDINATOR_TRUSTED_BIN_PREFIXES` ile doğrulandıktan sonra `os.path.realpath(norm)` hedefi mevcut `trusted_real` öneklerine ek olarak `("/usr/lib/", "/usr/libexec/")` altındaysa yalnızca `os.stat(real).st_uid == 0` (root sahipli sistem hedefi) olduğunda izin verilir; `st_uid != 0` veya `os.stat` `OSError` fırlattığında fail-closed `False` döner.
  ```python
        trusted_real = COORDINATOR_TRUSTED_BIN_PREFIXES + ("/opt/homebrew/Cellar/", "/usr/local/Cellar/", "/System/")
        if not any(real.startswith(pref) for pref in trusted_real):
            if any(real.startswith(pref) for pref in ("/usr/lib/", "/usr/libexec/")):
                try:
                    if os.stat(real).st_uid != 0:
                        return False
                except OSError:
                    return False
            else:
                return False
  ```
- **Neden Değişti / Neden Üretildi?:** `ubuntu-latest` CI üzerinde `uutils-coreutils` nedeniyle `/usr/bin/cat` sembolik bağlantısı `/usr/lib/cargo/bin/coreutils/cat` konumuna çözülüyor ve önceki `trusted_real` listesi yalnızca Homebrew `Cellar/` ile macOS `/System/` öneklerini tanıdığı için Swarm Koordinatörü `/usr/bin/cat README.md` komutunda yanlış biçimde engelleniyordu; yalnızca `st_uid == 0` kısıtıyla `/usr/lib/` ve `/usr/libexec/` hedeflerine izin verilerek Ubuntu uyumluluğu sağlanırken kullanıcı-yazılabilir kaçış yolları kapalı tutuldu.

### `sidecars/harness-daemon/daemon.py` — [GÜNCELLENDİ] (`Sidecar Daemon Altyapısı`)
- **Ne Değişti / Ne Üretildi?:** Satır 39'daki `MACOS_UNIX_PATH_MAX = 103` sabiti yerine `UNIX_PATH_MAX_DARWIN = 104` ve `UNIX_PATH_MAX_LINUX = 108` sabitleri tanımlandı. `validate_and_prepare_socket_dir(sock_path: Path) -> None` içinde platforma göre `limit = UNIX_PATH_MAX_DARWIN if sys.platform == "darwin" else UNIX_PATH_MAX_LINUX` seçilerek NUL sonlandırıcı dahil `sock_bytes >= limit` durumunda `ValueError(f"AF_UNIX socket path exceeds {sys.platform} {limit}-byte sun_path limit ({sock_bytes} bytes): {sock_path}")` fırlatıldı.
  ```python
  UNIX_PATH_MAX_DARWIN = 104
  UNIX_PATH_MAX_LINUX = 108
  ...
  limit = UNIX_PATH_MAX_DARWIN if sys.platform == "darwin" else UNIX_PATH_MAX_LINUX
  if sock_bytes >= limit:
      raise ValueError(
          f"AF_UNIX socket path exceeds {sys.platform} {limit}-byte sun_path limit ({sock_bytes} bytes): {sock_path}"
      )
  ```
- **Neden Değişti / Neden Üretildi?:** Önceki `sys.platform == "darwin" and sock_bytes > 103` koşulu Linux'ta hiç çalışmıyor ve `sockaddr_un.sun_path` yapısındaki NUL sonlandırıcı baytı platformdan bağımsız modellemiyordu; `>= 104` (Darwin) ve `>= 108` (Linux) sınırı her iki işletim sisteminde `bind()` aşamasından önce deterministik hata üretmek için güncellendi.

### `tests/run-all.sh` — [GÜNCELLENDİ] (`Ana Test Yürütücüsü`)
- **Ne Değişti / Ne Üretildi?:** Satır 25–26'daki `IFS=$'\n' sorted_files=($(sort <<<"${test_files[*]}"))` (`SC2207`) komutu Bash 3.2 uyumlu `while IFS= read -r line; do [ -n "$line" ] && sorted_files+=("$line"); done < <(printf '%s\n' "${test_files[@]}" | sort)` döngüsüyle değiştirildi. Satır 37, 39 ve 42'deki `((total++))`, `((passed++))` ve `((failed++))` ifadeleri `total=$((total + 1))`, `passed=$((passed + 1))` ve `failed=$((failed + 1))` biçimine dönüştürüldü. Ayrıca satır 40'taki alt suite çalıştırması `if bash "$tf"; then` yerine `if "${BASH:-bash}" "$tf"; then` olarak güncellendi.
- **Neden Değişti / Neden Üretildi?:** Bash 4.1+ altında `set -euo pipefail` etkinken `total=0` durumunda `((total++))` ifadesinin `exit 1` döndürüp tüm test koşusunu ilk suite'ten önce çökertmesini önlemek, `SC2207` `shellcheck` uyarısını `mapfile` kullanmadan temizlemek ve `/bin/bash tests/run-all.sh` ile başlatılan macOS koşularının alt paketleri `PATH`'teki Homebrew Bash 5 yerine aynı `/bin/bash` `3.2.57` yorumlayıcısıyla yürütmesini garantilemek için güncellendi.

### `tests/test-command-hooks.sh` — [GÜNCELLENDİ] (`Komut Kancası Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** `test_swarm_coordinator_only_command_allowlist_and_bypass_guards()` sonundaki `_is_trusted_coordinator_exe` birim testi `os.path.lexists`, `os.path.realpath` ve `os.stat` sahtelemeleriyle genişletildi: `/usr/bin/cat -> /usr/lib/cargo/bin/coreutils/cat` (`st_uid=0` -> `True`, `st_uid=1000` -> `False`), `/usr/bin/git-helper -> /usr/libexec/git-core/git-helper` (`st_uid=0` -> `True`, `os.stat` `OSError` -> `False`) ve `/usr/bin/cat -> /tmp/evil/cat` (`False`) durumları `PYTHONOPTIMIZE`'dan bağımsız açık `AssertionError` kontrolleriyle doğrulandı.
- **Neden Değişti / Neden Üretildi?:** Ubuntu `uutils-coreutils` `/usr/lib/` ve sistem `/usr/libexec/` sembolik bağlantı hedeflerinin yalnızca root sahipliği (`st_uid == 0`) durumunda kabul edildiğini ve `/tmp` kaçışlarının veya `stat` hatalarının reddedildiğini regresyonlara karşı kilitlemek için güncellendi.

### `tests/test-helpers.sh` — [GÜNCELLENDİ] (`Paylaşımlı Test Çerçevesi`)
- **Ne Değişti / Ne Üretildi?:** `run_tests()` içindeki `IFS=$'\n' funcs=($(sort <<<"${funcs[*]}"))` sıralama komutu (`SC2207`), `sorted_funcs=()` dizisini `while IFS= read -r fn_line; do [ -n "$fn_line" ] && sorted_funcs+=("$fn_line"); done < <(printf '%s\n' "${funcs[@]}" | sort)` ile doldurup `funcs=("${sorted_funcs[@]}")` ataması yapan Bash 3.2 uyumlu döngüye dönüştürüldü. Ayrıca `status -eq 0` olduğunda test çıktısındaki `SKIP:` satırlarını bastırmayıp doğrudan raporlayan görünürlük bloğu ve `id -u == 0` olduğunda standart `"SKIP: root (uid 0) bypasses non-executable file mode check"` mesajını yazarak `0` dönen (aksi durumda `1` dönen) ortak `_should_skip_nonexec_mode_for_root()` yardımcısı eklendi.
- **Neden Değişti / Neden Üretildi?:** Tüm 9 test paketinin ortak giriş noktası olan `run_tests()` içinde `shellcheck` `SC2207` uyarısını macOS `/bin/bash` `3.2.57` uyumluluğunu bozmadan sıfırlamak, root ortamında atlanan alt kontrolleri yeşil çalıştırmada bile görünür kılmak ve `test-sidecar-daemon.sh` ile `test-stamp-and-common.sh` içindeki root `SKIP` mantığını tek yerde paylaşarak kod tekrarını önlemek için güncellendi.

### `tests/test-manifest.sh` — [GÜNCELLENDİ] (`Manifest ve Sözleşme Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** İki yeni regresyon/sözleşme testi eklendi: (1) `test_master_runner_exit_codes_and_bash4_arithmetic()` tek tırnaklı `<<'EOF'` heredoc ve ortam değişkenleri kullanarak geçici bir test deposunda `run-all.sh` ve `test-helpers.sh` kopyalarıyla boş `tests/` dizini (`exit 1` ve `"No test suites found"`), alfabetik yürütme sırası (`test-a.sh` sonra `test-b.sh` -> `"ab"` + `| sort` varlığı), `test-pass.sh` (`exit 0`, `"1 passed, 0 failed, 1 total"`), `#!/bin/sh` shebang'lı sahte `PATH` `bash` tuzağı altında `/bin/bash` yorumlayıcı yayılımı (`"${BASH:-bash}"`), `test-fail.sh` (`exit 1`, `"1 passed, 1 failed, 2 total"`), `run_tests()` fonksiyonunun 6 karışık isimli test fonksiyonunu (`test_m`, `test_z`, `test_b`, `test_y`, `test_a`, `test_c`) `"abcmyz"` sırasıyla çalıştırması, `run_tests ""` varsayılan desen davranışı, `SKIP:` satırlarının yeşil çalışmada yüzeye çıkarılırken normal satırların (`NORMAL_OUTPUT_SHOULD_STAY_HIDDEN`) gizli kalması ve eşleşmeyen desenle (`exit 1`, `"No tests found matching pattern"`) durmasını doğrular; ayrıca `scripts/` ve `tests/` içinde boşluklu ve ön-artırmalı `((++i))`/`(( i++ ))` kalıplarını yakalayıp `grep` çıkış kodu `2` hatasını gizlemeyen kontrolü uygular; (2) `test_github_actions_ci_workflow_contract()` `.github/workflows/test.yml` dosyasını harici bağımlılık olmadan özlü bölüm-kapsamlı Python 3 kontrolleriyle (`PYTHONOPTIMIZE`'dan etkilenmeyen açık `fail()` denetimleriyle) doğrulayarak `main` dalına kapsamlı `push`/`pull_request` + `workflow_dispatch` tetikleyicilerini, `cancel-in-progress: true` eşzamanlılık grubunu, tekil üst düzey `permissions: contents: read`, tam iş kümesini (`{"test", "test-macos"}`), `jobs:` sonrası sütun-0 üst düzey anahtar yokluğunu, yinelemeli iş anahtarı yokluğunu, tüm `uses:` satırlarında doğrulanmış `actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4` + adım-bazlı `persist-credentials: false`, `concurrency.group` dışında çok satırlı olanlar dahil hiçbir `${{ ... }}` ifadesi olmaması, `continue-on-error`/`|| true`/`self-hosted`/`harness-doctor.sh` yokluğu, `test` (`ubuntu-latest`, `timeout-minutes: 30`, `HARNESS_PERF_BUDGET_MS: "5000"`, `if:` olmadan tam `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` ve `bash tests/run-all.sh`) ve `test-macos` (`macos-latest`, `if: github.event_name == 'workflow_dispatch'`, `timeout-minutes: 30`, `HARNESS_PERF_BUDGET_MS: "5000"`, `/bin/bash tests/run-all.sh`) sözleşmelerini sabitler.
- **Neden Değişti / Neden Üretildi?:** `run-all.sh` (`${BASH:-bash}` yayılımı dahil) ve `run_tests()` sıralama/`SKIP:` semantiğinin, Bash 4+ aritmetik güvenliğinin ve `.github/workflows/test.yml` sözleşmesinin ek bağımlılık veya gereksiz özel ayrıştırıcı karmaşıklığı olmadan korunmasını sağlamak için eklendi.

### `tests/test-plugin-bundle.sh` — [GÜNCELLENDİ] (`Eklenti Paketi Doğrulama Testleri`)
- **Ne Değişti / Ne Üretildi?:** Satır 108'deki çekirdek dosya sayısı kilidi `assert_eq "53" "$bundle_count" ...` ifadesinden `assert_eq "54" "$bundle_count" ...` değerine yükseltildi; satır 198'deki `"~/.gemini/config/plugins"` metni tırnak içinde tilde açılımı yapılmadığını açık kılan `'~''/.gemini/config/plugins'` biçimine çevrildi (`SC2088`).
- **Neden Değişti / Neden Üretildi?:** Yeni izlenen `.github/workflows/test.yml` dosyası `docs/{superpowers,walkthroughs,canon}` dışındaki çekirdek repo dosyası sayısını `53`'ten `54`'e çıkardığı ve `shellcheck` satır 198'de `SC2088` uyarısı verdiği için güncellendi.

### `tests/test-sidecar-daemon.sh` — [GÜNCELLENDİ] (`Sidecar Daemon Test Paketi`)
- **Ne Değişti / Ne Üretildi?:**
  1. 5 ayrı noktadaki `((i++))` ifadeleri (orijinal satırlar 49, 64, 468, 902, 1062) `i=$((i + 1))` ile değiştirildi ve kullanılmayan `now_c` değişkeni (`SC2034`) kaldırıldı.
  2. `_resolve_perf_budget_ms([default_ms])` (önde sıfırlı bütçeleri `10#$budget_ms` ile onluk tabana normalize eden, `"0800"` -> `"800"` ve `799ms` sınırını da test eden) ve girdi doğrulamalı (`10#$elapsed_ms` ile onluk taban + boş/sayısal-dışı `elapsed_ms` durumunda fail-closed `return 1` dönen) `_assert_perf_budget_ms(elapsed_ms, default_ms, label)` yardımcıları eklendi; hem `session-start` (`2000`) hem `post-command-hooks` (`500`) eşiklerinde kullanıldı, `session-start` `subprocess.run(..., timeout=...)` üst sınırı `10#$(_resolve_perf_budget_ms 2000)` değerinden türetildi (`max(5, ceil(budget_ms / 1000) + 2)`) ve satır-başı çıpalı (`^[[:space:]]+_assert_perf_budget_ms`) çağrı noktası sözleşmeleri ile birlikte test edildi.
  3. `tests/test-helpers.sh` içindeki ortak `_should_skip_nonexec_mode_for_root` yardımcısı kullanılarak `chmod 0644 "$mock_graphify"` alt testi `id -u == 0` durumunda korundu; sahte `id` (`echo 0` ve `echo 1000`) ikilileriyle hem root (`rc=0`, `"SKIP: root (uid 0)"`) hem non-root (`rc=1`, boş çıktı) kutupluluğu, `test-helpers.sh` pozitif kontrolüyle birlikte tırnaklı `[ "$(id -u)" -eq 0 ]` / `EUID` tekrarlarının sıfır olduğu ve `fi` sınırına kadar okuyan yapısal denetimle `test-sidecar-daemon.sh` (1 nokta) + `test-stamp-and-common.sh` (2 nokta) bloklarının `then: :` ve siteye özgü `else` gövdelerini (`all(...)`) koruduğu doğrulandı.
  4. `long_dir` uzunluğu Linux `108` bayt sınırını aşacak biçimde `x*110` yapıldı; `daemon.UNIX_PATH_MAX_DARWIN == 104`, `daemon.UNIX_PATH_MAX_LINUX == 108`, tam sınır (`104`/`108` -> platform+bayt içeren `ValueError`), sınır altı (`103`/`107` -> geçer), karakter sayısı `< limit` iken UTF-8 bayt uzunluğu `== limit` olan çok-baytlı (`\u00e9`) yol ve gerçek işletim sistemi `AF_UNIX` `socket.socket().bind()` (`limit - 1` başarılı, `limit` -> `too long` / `ENAMETOOLONG` `OSError`) birim testleri `PYTHONOPTIMIZE`'dan etkilenmeyen `check()` doğrulamalarıyla eklendi.
  5. `test_harness_doctor_daemon_check_and_zero_secret_leakage()` içinde `$bin_dir/uv` sahte ikilisi (`echo "uv 0.5.0"`) oluşturularak her iki `harness-doctor.sh` çağrısı `PATH="$bin_dir:$PATH"` ile konak sistemdeki `uv` varlığından yalıtıldı.
- **Neden Değişti / Neden Üretildi?:** Bash 4+ uyumluluğunu sağlamak, Darwin ve Linux `sun_path` bayt uzunluğu sınırlarını çok-baytlı UTF-8 yolları ve gerçek soket bağlama kontrolü dahil kanıtlamak, CI runner süre dalgalanmalarına karşı fail-closed ve çağrı noktası kilitli performans bütçesi sunmak, `harness-doctor` testlerini `uv` bulunmayan CI koşucularından yalıtmak ve `root` konteynerlerinde yalancı test kırılmalarını önlemek için güncellendi.

### `tests/test-stamp-and-common.sh` — [GÜNCELLENDİ] (`Damga ve Ortak Kanca Testleri`)
- **Ne Değişti / Ne Üretildi?:** Satır 1008'deki kullanılmayan `partial_err` değişken ataması (`SC2034`) kaldırılarak komut çıktısı `>/dev/null 2>&1` ile doğrudan test edildi; yürütülebilir olmayan `.agent/skills/impeccable/scripts/impeccable` ve `chmod 0644 "$nonexec_bin"` (`HARNESS_AGY_BIN`) kontrollerinin her ikisi de `tests/test-helpers.sh` içindeki ortak `_should_skip_nonexec_mode_for_root` korumasına alındı. Ayrıca `test_harness_read_stdin_whitespace_and_large_utf8_on_bin_bash()` içinde `HOOK_INPUT` değişkeninin alt süreç `env` ortamına export edilmediğini (`'HOOK_INPUT' not in os.environ`), buna karşılık `WORKSPACE_ROOT` değişkeninin export edildiğini ve `HOOK_INPUT`'un kabukta dolu kaldığını doğrulayan denetim eklendi.
- **Neden Değişti / Neden Üretildi?:** `SC2034` `shellcheck` uyarısını gidermek, `root` (`uid 0`) kullanıcı olarak çalışan CI/konteyner ortamlarında oluşacak sahte başarısızlıkları ortak test yardımcısıyla önlemek ve `common.sh` içindeki Linux `E2BIG` (`MAX_ARG_STRLEN`) düzeltmesini regresyona karşı kilitlemek için güncellendi.

### `tests/test-utilities.sh` — [GÜNCELLENDİ] (`Yardımcı Betik Test Paketi`)
- **Ne Değişti / Ne Üretildi?:** Satır 659'daki `assert_contains "$advisory_msg" "~/.gemini/config/plugins"` çağrısı `assert_contains "$advisory_msg" '~''/.gemini/config/plugins'` biçimine dönüştürüldü (`SC2088`). Ayrıca paylaşımlı `_write_mock_uv()` yardımcısı eklenerek `test_harness_doctor_json_and_zero_secret_leakage`, `test_harness_doctor_mobile_workspace_detection`, `test_harness_doctor_validates_subagent_frontmatter_and_forbids_call_mcp_tool`, `test_harness_doctor_project_install_emits_swarm_advisory_info`, `test_harness_doctor_impeccable_ui_states` ve `test_harness_doctor_plugins_json_entries_schema_and_autodiscovery` testlerindeki tüm `harness-doctor.sh` çağrıları `$mock_bin_dir/uv` + `PATH="$mock_bin_dir:$PATH"` ile konak sistem `uv` kurulumundan yalıtıldı.
- **Neden Değişti / Neden Üretildi?:** `shellcheck -S warning` altındaki `SC2088` uyarısını temizlemek ve `uv` ikilisinin kurulu olmadığı `macos-latest` / `ubuntu-latest` GitHub Actions koşucularında `harness-doctor.sh` birim testlerinin konak ortama bağımlılık duymadan deterministik geçmesini sağlamak için güncellendi.

---

## 4. Kritik İş Mantığı, Kenar Durumlar (Edge Cases) ve Hata Yönetimi

| Senaryo / Kenar Durum | Sistemin Davranışı ve Korunan Kural (*Invariant*) | Üretilen Hata / Yanıt Sözleşmesi |
| :--- | :--- | :--- |
| **`set -euo pipefail` altında sıfır değerli sayaç (`total=0`, `i=0`)** | `((var++))` yerine `var=$((var + 1))` kullanılır; aritmetik atama her zaman çıkış kodu `0` verir. | Bash 3.2 ve Bash 4.1+/5.x üzerinde erken `exit 1` oluşmaz |
| **Tam sınır uzunlukta `AF_UNIX` socket yolu (`104` Darwin / `108` Linux)** | `validate_and_prepare_socket_dir()` `sock_bytes >= limit` ile NUL baytını hesaba katar; `103` (Darwin) ve `107` (Linux) geçer, `104`/`108` reddedilir. | `ValueError("AF_UNIX socket path exceeds <platform> <limit>-byte sun_path limit ...")` |
| **Geçersiz / boş `HARNESS_PERF_BUDGET_MS`** | `_resolve_perf_budget_ms([default_ms])` `case "$budget_ms"` ile `''|*[!0-9]*` durumlarını yakalar ve çağrı noktasının `default_ms` değerine (`session-start` için `2000`, `post-command-hooks` için `500`) düşer. | Tamsayı karşılaştırması (`-ge`) sözdizimi hatası vermez |
| **`root` (`id -u == 0`) konteyner çalıştırması** | `test-sidecar-daemon.sh` ve `test-stamp-and-common.sh` içindeki yürütülebilirlik/izin reddi kontrolleri açık `SKIP` mesajı yazarak atlanır. | `SKIP: root (uid 0) bypasses non-executable file mode check` (`stderr`) |
| **macOS Bash 3.2 üzerinde sıralama (`mapfile` yokluğu)** | `run-all.sh` ve `test-helpers.sh` `while IFS= read -r` process substitution döngüsü kullanır. | `SC2207` uyarısı sıfırlanır ve Bash 3.2'de hatasız çalışır |
| **Linux `MAX_ARG_STRLEN` (`128 KiB`) ve `HOOK_INPUT` (`>= 120 KB`)** | `scripts/hooks/common.sh` yalnızca `WORKSPACE_ROOT` değişkenini export eder; `HOOK_INPUT` kabukta tutulup `stdin` ile `jq`/`python3`'e aktarılır. | Alt süreç `E2BIG` (`Argument list too long`) hatası oluşmaz |
| **Ubuntu `uutils-coreutils` `/usr/bin/*` -> `/usr/lib/*` sembolik bağı** | `_is_trusted_coordinator_exe` `COORDINATOR_TRUSTED_BIN_PREFIXES` kontrolünden sonra `("/usr/lib/", "/usr/libexec/")` hedeflerine yalnızca `os.stat(real).st_uid == 0` ise izin verir; `OSError` veya non-root `st_uid` reddedilir. | Root sahipli `/usr/bin/cat` izinli; kullanıcı-yazılabilir/`/tmp` hedefleri `False` |
| **CI ortamında konak `uv` yokluğu** | `test-utilities.sh` (`6` test) ve `test-sidecar-daemon.sh` (`1` test) `PATH="$mock_bin_dir:$PATH"` ile sahte `uv 0.5.0` ikilisi enjekte eder. | Konak `uv` olmasa dahi doktor birim testleri deterministik `PASS` verir |

---

## 5. Somut Doğrulama Kanıtları

### Test Senaryoları ve Kanıtlanan Davranışlar

| Test Dosyası / Senaryo | Kanıtladığı İş Kuralı veya Mimari Sınır | Sonuç |
| :--- | :--- | :--- |
| `tests/test-manifest.sh` (`test_master_runner_exit_codes_and_bash4_arithmetic`) | Sahte geçen/kalan suite'lerle `run-all.sh` çıkış kodlarını (`0` / `1`) ve repo genelinde `((var++))` yokluğunu kanıtlar (`11/11`). | `PASS` |
| `tests/test-manifest.sh` (`test_github_actions_ci_workflow_contract`) | `.github/workflows/test.yml` `main`-kapsamlı tetikleyici, `concurrency`, tek `ubuntu-latest` (`shellcheck` + `tests/run-all.sh`), `workflow_dispatch` kapılı `macos-latest`, `HARNESS_PERF_BUDGET_MS` ve `harness-doctor.sh` yokluğu sözleşmesini kanıtlar. | `PASS` |
| `tests/test-sidecar-daemon.sh` | Darwin (`104`) / Linux (`108`) tam sınır `sun_path` `ValueError` korumasını, `HARNESS_PERF_BUDGET_MS` yedeklemesini, sahte `id=0` `SKIP` dalını ve doktor `uv` yalıtımını kanıtlar (`19/19`). | `PASS` |
| `tests/test-stamp-and-common.sh` | `root` izin kontrolü korumasını, `SC2034` temizliğini ve `HOOK_INPUT` değişkeninin alt süreç `env`'ine export edilmediğini kanıtlar (`18/18`). | `PASS` |
| `tests/test-plugin-bundle.sh` | `.github/workflows/test.yml` sonrası `54` çekirdek eklenti dosyası kilidini ve `SC2088` düzeltmesini kanıtlar (`3/3`). | `PASS` |
| `tests/test-utilities.sh` | `SC2088` düzeltmesi sonrası `harness-doctor` (`uv` yalıtımlı 6 test) ve `run-quiet` sözleşmelerini kanıtlar (`11/11`). | `PASS` |
| `tests/test-command-hooks.sh` | `/usr/bin/cat -> /usr/lib/cargo/bin/coreutils/cat` (`st_uid=0` izinli / `1000` reddedilen), `/usr/libexec/` (`st_uid=0` / `OSError`) ve `/tmp` kaçışı koruması dahil komut kancalarını kanıtlar (`14/14`). | `PASS` |
| `tests/test-edit-and-session-hooks.sh`, `tests/test-rules-and-agents.sh`, `tests/test-subagent-and-stop-hooks.sh` | Tüm mevcut kanca, kural ve alt-ajan sözleşmelerinde sıfır regresyon olduğunu kanıtlar (`14/14`, `3/3`, `17/17`). | `PASS` |

### Çalıştırılan Komutlar ve Çıktı Özetleri
- **Statik Analiz (`shellcheck`):**
  - Komut: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh`
  - Gerçek Çıktı Özeti: `exit 0` (`0` uyarı, `0` hata).
- **Tam Depo Test Koşusu (macOS `/bin/bash` `3.2.57`):**
  - Komut: `./scripts/run-quiet.sh faz1-ci-cost -- /bin/bash tests/run-all.sh`
  - Gerçek Çıktı Özeti: `✅ PASS [faz1-ci-cost] (süre: 394.4s, warnings: 0 — log: .harness/logs/last.log)` — **Overall Result: `9 passed, 0 failed, 9 total`**.

---

## 6. Kapsam Dışı (`docs/parking-lot.md`) ve Operasyonel Notlar

- **Kapsam Dışı Bırakılanlar (`docs/parking-lot.md`):**
  - `tests/test-sidecar-daemon.sh` içindeki Faz 1 öncesi uyku-tabanlı eşzamanlılık/TTL döngüleri (`:649-659`, `:946`, `:962`, `:1874-1890`, `:2055-2062`) ile ayırt edici olmayan iOS crash-watcher testi (`:996-1021`).
  - `sidecars/harness-daemon/daemon.py` ve `tests/test-helpers.sh` içindeki Faz 1 öncesi test edilmemiş dallar (`envKeyPresent`, `health_ttl_sec`, `git_head_changed`, tam `MAX_REQUEST_BYTES` sınırı, yardımcı doğrulama negatif testleri).
  - `scripts/lib/harness_core.py` (`_build_external_review_prompt`, satır 5725) dış TDD denetim isteminin tüm dosya listesi yerine yalnızca `git diff <base>..HEAD` farkına odaklanması.
- **Operasyonel ve Dağıtım Notları:**
  - `.github/workflows/test.yml` eklendiği için Ubuntu üzerinde çalışacak CI koşucularının `jq` ve `shellcheck` paketlerini kurması iş akışı adımlarına dahil edilmiştir.
  - Yavaş paylaşımlı CI makineleri için `HARNESS_PERF_BUDGET_MS` ortam değişkeni CI iş akışında `"5000"` olarak ayarlanırken yerel varsayılan değerler (`session-start` için `2000` ms, `post-command-hooks` için `500` ms) korunmuştur.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **`set -euo pipefail`** | Bash betiklerinde herhangi bir komut sıfır dışı döndüğünde, tanımsız değişken okunduğunda veya pipe hatası oluştuğunda yürütmeyi durduran katı güvenlik modu. |
| **Bash 3.2 Quirk** | macOS `/bin/bash` `3.2.57` sürümünün değeri `0` olan `((var++))` ifadesinde `set -e` tetiklemeyip Bash 4.1+ sürümlerinin `exit 1` ile sonlanması uyumsuzluğu. |
| **Meta-Test** | Doğrudan üretim kodunu değil, `tests/run-all.sh` test çalıştırıcısının kendi çıkış kodu ve sayım davranışını doğrulayan test. |
| **ShellCheck (`SC2207`, `SC2088`, `SC2034`)** | Kabuk betiklerindeki dizi bölme, tırnak içinde tilde açılımı ve kullanılmayan değişken hatalarını yakalayan statik analiz aracı. |
| **`sun_path`** | `AF_UNIX` socket adres yapısında dosya yolunu tutan sabit boyutlu alan (NUL sonlandırıcı dahil Darwin üzerinde `104`, Linux üzerinde `108` bayt). |
| **Core Bundle Count** | `tests/test-plugin-bundle.sh` tarafından korunan ve `docs/superpowers/`, `docs/walkthroughs/`, `docs/canon/`, `docs/parking-lot.md` dışındaki izlenen çekirdek eklenti dosyalarının toplam sayısı (`53` -> `54`). |
| **Walkthrough** | Bir PR'ın mimari kararlarını, diff içindeki tüm dosyaların *Ne*/*Neden* analizlerini ve somut doğrulama kanıtlarını sunan mühendislik rehberi. |
