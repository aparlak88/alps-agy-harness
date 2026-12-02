# Uygulama Planı: Faz 1 — Test Runner Sağlamlaştırma ve Çapraz Platform CI

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `tests/run-all.sh` ve test paketlerindeki Bash 4+ `((x++))` çökmesini, platform-bağımlı `sun_path` uzunluk kontrolünü, sabit zaman aşımı kırılganlığını, `root` (`id -u == 0`) izin atlamalarını ve 6 `shellcheck` uyarısını giderip maliyet-eniyilenmiş GitHub Actions CI iş akışını (`.github/workflows/test.yml`: PR/`main` için tek `ubuntu-latest` lint+test işi, elle `workflow_dispatch` ile `macos-latest`) kurmak.

**Architecture:** Mevcut 9 test paketindeki sonradan-artırmalı aritmetik (`((var++))`) tüm Bash sürümleriyle uyumlu `var=$((var + 1))` kalıbına dönüştürülür; `sidecars/harness-daemon/daemon.py` içindeki `sun_path` limiti Darwin (`104`) ve Linux (`108`) için platform-duyarlı hale getirilir; `HARNESS_PERF_BUDGET_MS` ve `id -u == 0` korumaları test kırılganlığını kaldırır. Yeni eklenen `.github/workflows/test.yml` dosyası çekirdek eklenti paket sayısını `53` ten `54` e çıkaracağından `tests/test-plugin-bundle.sh` kilidi buna göre güncellenir.

**Tech Stack:** Bash 3.2+ (`macos-latest` `/bin/bash` & `ubuntu-latest` Bash 5.x), Python 3 (standard library only), `shellcheck`, `jq`, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-30-faz1-test-runner-and-ci-design.md`

## Global Constraints

- Sıfır üçüncü parti Python bağımlılığı kuralı korunur; yalnızca Python standart kütüphanesi kullanılır.
- Tüm kabuk betikleri macOS sistem `/bin/bash` (`3.2.57`) ile uyumlu olmalıdır (`mapfile`, `readarray`, `declare -A` yasaktır; `set -euo pipefail` altında `((var++))` kullanılamaz).
- `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` sıfır uyarı ve `exit 0` dönmelidir (`|| true` ile bastırma yasaktır).
- `.github/workflows/test.yml` eklendiğinde `tests/test-plugin-bundle.sh:108` çekirdek eklenti dosya sayısı kilidi `53` ten `54` e güncellenmelidir.
- `harness-doctor.sh --json` Faz 4 katmanlaştırmasına kadar CI iş akışına eklenmez.

## Review Focus

1. `tests/run-all.sh` veya `tests/test-sidecar-daemon.sh` içinde `set -euo pipefail` etkinken değeri `0` olan bir sayaçta `((x++))` kalması Bash 4.1+ (`ubuntu-latest`) üzerinde ilk suite'ten bile önce `exit 1` üretir -> **Task 1** içinde Bash 4+ davranışını simüle eden ve sahte suite'lerle `exit 0` / `exit 1` doğrulayan meta-test ile sabitlenir.
2. `sidecars/harness-daemon/daemon.py` içinde `sun_path` sınırı `>= limit` yerine `> limit` yazılır veya Linux dalı atlanırsa NUL sonlandırıcı taşması (`104` / `108` bayt sınır durumu) gözden kaçar -> **Task 2** içinde hem sınırda hem sınır aşımında `ValueError("... sun_path limit ...")` testiyle sabitlenir.
3. Konteyner ortamında `id -u == 0` (`root`) olarak koşarken `chmod 0644` yürütülebilirlik/izin kontrolleri çekirdek tarafından atlanabilir -> **Task 2** içinde `id -u == 0` için açık `SKIP` dalı ve sahte `id` ikilisiyle dal doğrulaması eklenir.
4. `HARNESS_PERF_BUDGET_MS` ortam değişkeni boş veya sayısal olmayan bir değerle verildiğinde Bash tamsayı karşılaştırması (`-ge`) sözdizimi hatası vermemelidir -> **Task 2** içinde varsayılan/doğrulamalı `budget_ms` okunması ve test kontrolü eklenir.
5. `.github/workflows/test.yml` eklendikten sonra `tests/test-plugin-bundle.sh:108` içindeki `53` dosya kilidi güncellenmezse CI'da `test-plugin-bundle.sh` kırılır -> **Task 4** içinde `54` kilidi ve workflow sözleşme testi eklenir.

---

### Task 1: Bash 3.2/4+ Aritmetik Düzeltmesi ve Runner Meta-Testi

**Files:**
- Modify: `tests/run-all.sh:37,39,42`
- Modify: `tests/test-sidecar-daemon.sh:49,64,468,902,1062`
- Test: `tests/test-manifest.sh`

**Interfaces:**
- Consumes: `tests/run-all.sh`, `tests/test-helpers.sh` (`run_tests`, `assert_eq`, `assert_contains`)
- Produces: `tests/run-all.sh` üzerinde `((...++))` içermeyen Bash 3.2/4+ deterministik çıkış sözleşmesi ve `tests/test-manifest.sh` içinde `test_master_runner_exit_codes_and_bash4_arithmetic()`

- [ ] **Step 1: Başarısız meta-testi `tests/test-manifest.sh` içine yaz**

`tests/test-manifest.sh` sonundaki `run_tests "$@"` satırından önce `test_master_runner_exit_codes_and_bash4_arithmetic()` fonksiyonunu ekle:
- Geçici dizinde `tests/` klasörü oluşturup `tests/run-all.sh` ve `tests/test-helpers.sh` dosyalarını kopyala.
- `test-pass.sh` (`#!/usr/bin/env bash\nexit 0\n`, `chmod +x`) ekle, `bash "$tmp_dir/tests/run-all.sh"` çalıştır: dönüş kodunun `0` olduğunu ve çıktının `"1 passed, 0 failed, 1 total"` içerdiğini doğrula.
- `test-fail.sh` (`#!/usr/bin/env bash\nexit 1\n`, `chmod +x`) ekle, `bash "$tmp_dir/tests/run-all.sh"` çalıştır: dönüş kodunun `1` olduğunu ve çıktının `"1 passed, 1 failed, 2 total"` içerdiğini doğrula.
- `grep -rnE '\(\([a-zA-Z_][a-zA-Z0-9_]*(\+\+|--)\)\)' "$REPO_ROOT/scripts" "$REPO_ROOT/tests"` çıktısının boş olduğunu (`assert_eq "" ...`) doğrula (Bash 4+ `set -euo pipefail` altında `0` değerli sayaçlarda `exit 1` tuzağına karşı regresyon kilidi).

- [ ] **Step 2: Testin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-manifest.sh test_master_runner_exit_codes_and_bash4_arithmetic`
Expected: FAIL — `grep` adımı `tests/run-all.sh` (satır 37, 39, 42) ve `tests/test-sidecar-daemon.sh` (satır 49, 64, 468, 902, 1062) içinde `((...++))` eşleşmeleri bulduğu için başarısız olur.

- [ ] **Step 3: `tests/run-all.sh` ve `tests/test-sidecar-daemon.sh` içindeki tüm `((...++))` ifadelerini dönüştür**

- `tests/run-all.sh`:
  - Satır 37: `((total++))` -> `total=$((total + 1))`
  - Satır 39: `((passed++))` -> `passed=$((passed + 1))`
  - Satır 42: `((failed++))` -> `failed=$((failed + 1))`
- `tests/test-sidecar-daemon.sh`:
  - Satır 49, 64, 468, 902, 1062: `((i++))` -> `i=$((i + 1))`

- [ ] **Step 4: Testi çalıştırıp geçtiğini doğrula**

Run: `bash tests/test-manifest.sh`
Expected: PASS (`test_master_runner_exit_codes_and_bash4_arithmetic` dahil tüm testler geçer).

- [ ] **Step 5: Commit**

```bash
git add tests/run-all.sh tests/test-sidecar-daemon.sh tests/test-manifest.sh
git commit -m "fix(tests): replace post-increment arithmetic for Bash 4+ safety"
```

---

### Task 2: Platform-Duyarlı `sun_path` Limiti, `HARNESS_PERF_BUDGET_MS` ve Root (`id -u == 0`) Korumaları

**Files:**
- Modify: `sidecars/harness-daemon/daemon.py:39,136-143`
- Modify: `tests/test-sidecar-daemon.sh:239-248,630-641,1245-1248`
- Modify: `tests/test-stamp-and-common.sh:1012-1024,1856-1866`

**Interfaces:**
- Consumes: `validate_and_prepare_socket_dir(sock_path: Path) -> None` (`sidecars/harness-daemon/daemon.py:136`)
- Produces:
  - `UNIX_PATH_MAX_DARWIN = 104` ve `UNIX_PATH_MAX_LINUX = 108` sabitleri (`sidecars/harness-daemon/daemon.py`)
  - `validate_and_prepare_socket_dir(sock_path: Path) -> None` (`sock_bytes >= limit` ise `ValueError("AF_UNIX socket path exceeds ... sun_path limit ...")` fırlatır)
  - `HARNESS_PERF_BUDGET_MS` ortam değişkeni desteği (varsayılan `2000`)

- [ ] **Step 1: Platform-duyarlı `sun_path` sınır testini ve performans/root testlerini yaz**

`tests/test-sidecar-daemon.sh` içinde `test_daemon_lifecycle_health_permissions_and_standby` (satır 239-265 civarı) altına:
- Python alt testinde `daemon.UNIX_PATH_MAX_DARWIN == 104` ve `daemon.UNIX_PATH_MAX_LINUX == 108` sabitlerini doğrula; `sys.platform` değerini geçici olarak `"linux"` ve `"darwin"` yapıp `108` bayt (`linux`) ve `104` bayt (`darwin`) uzunluğundaki socket yollarının `ValueError("... sun_path limit ...")` fırlattığını, `107` bayt (`linux`) ve `103` bayt (`darwin`) yollarının ise uzunluk sınırını geçip yalnızca gerçek dizin kontrolüne ilerlediğini doğrula.
- `tests/test-sidecar-daemon.sh:246` hata mesajını `"Daemon must refuse over-long Unix socket path on Darwin/Linux"` olarak güncelle.
- `tests/test-sidecar-daemon.sh` içinde `HARNESS_PERF_BUDGET_MS` değerinin boş/sayısal-dışı girdiğinde `2000`e döndüğünü ve özel bütçe değerini onurlandırdığını doğrulayan alt kontrol ekle.
- `id -u == 0` koruma dalını doğrulamak için `PATH` başına `echo 0` dönen sahte `id` betiği konulan bir alt kabukta `SKIP: root (uid 0)` mesajının üretildiğini doğrula.

- [ ] **Step 2: Testin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-sidecar-daemon.sh test_daemon_lifecycle_health_permissions_and_standby`
Expected: FAIL — `AttributeError: module 'daemon' has no attribute 'UNIX_PATH_MAX_DARWIN'` (ve Linux `sun_path` kontrolü olmadığı için `ValueError` fırlatılmaz).

- [ ] **Step 3: `daemon.py` ve test dosyalarındaki platform/bütçe/root korumalarını uygula**

- `sidecars/harness-daemon/daemon.py`:
  - Satır 39: `MACOS_UNIX_PATH_MAX = 103` yerine:
    ```python
    UNIX_PATH_MAX_DARWIN = 104
    UNIX_PATH_MAX_LINUX = 108
    ```
  - `validate_and_prepare_socket_dir(sock_path: Path) -> None` (satır 136-143):
    - `limit = UNIX_PATH_MAX_DARWIN if sys.platform == "darwin" else UNIX_PATH_MAX_LINUX`
    - `if sock_bytes >= limit:` ise `ValueError(f"AF_UNIX socket path exceeds {sys.platform} {limit}-byte sun_path limit ({sock_bytes} bytes): {sock_path}")` fırlat (NUL sonlandırıcı dahil edilerek `darwin` için `<= 103`, Linux için `<= 107` bayt izinli olur).
- `tests/test-sidecar-daemon.sh`:
  - Satır 630-641 (`chmod 0644 "$mock_graphify"`): `if [ "$(id -u)" -eq 0 ]; then echo "SKIP: root (uid 0) bypasses non-executable file mode check" >&2; else ... fi` içine al.
  - Satır 1245-1248:
    ```bash
    local budget_ms="${HARNESS_PERF_BUDGET_MS:-2000}"
    case "$budget_ms" in
      ''|*[!0-9]*) budget_ms=2000 ;;
    esac
    if [ "$t_ms" -ge "$budget_ms" ]; then
    ```
- `tests/test-stamp-and-common.sh`:
  - Satır 1012-1024 (yürütülebilir olmayan `.agent/skills/impeccable/scripts/impeccable` kontrolü) ve satır 1856-1866 (`chmod 0644 "$nonexec_bin"` kontrolü): `if [ "$(id -u)" -eq 0 ]; then echo "SKIP: root (uid 0) bypasses non-executable file mode check" >&2; else ... fi` içine al.

- [ ] **Step 4: Testleri çalıştırıp geçtiğini doğrula**

Run: `bash tests/test-sidecar-daemon.sh && bash tests/test-stamp-and-common.sh`
Expected: PASS (tüm testler geçer).

- [ ] **Step 5: Commit**

```bash
git add sidecars/harness-daemon/daemon.py tests/test-sidecar-daemon.sh tests/test-stamp-and-common.sh
git commit -m "fix(daemon,tests): add cross-platform sun_path limit, perf budget env, and root skips"
```

---

### Task 3: 6 ShellCheck Uyarısının Temizlenmesi

**Files:**
- Modify: `tests/run-all.sh:25-26`
- Modify: `tests/test-helpers.sh:120-121`
- Modify: `tests/test-plugin-bundle.sh:198`
- Modify: `tests/test-sidecar-daemon.sh:1803`
- Modify: `tests/test-stamp-and-common.sh:1008`
- Modify: `tests/test-utilities.sh:659`

**Interfaces:**
- Consumes: `tests/test-helpers.sh` (`run_tests`), `tests/run-all.sh`
- Produces: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` sıfır uyarı ve `exit 0` sözleşmesi

- [ ] **Step 1: Mevcut 6 `shellcheck` uyarısını gözlemleyip başarısızlığı sabitle**

Run: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh`
Expected: FAIL (`exit 1`) — Tam olarak şu 6 uyarı basılır:
1. `tests/run-all.sh:25`: `SC2207` (`sorted_files`)
2. `tests/test-helpers.sh:120`: `SC2207` (`funcs`)
3. `tests/test-plugin-bundle.sh:198`: `SC2088` (`"~/.gemini/config/plugins"`)
4. `tests/test-sidecar-daemon.sh:1803`: `SC2034` (kullanılmayan `now_c`)
5. `tests/test-stamp-and-common.sh:1008`: `SC2034` (kullanılmayan `partial_err`)
6. `tests/test-utilities.sh:659`: `SC2088` (`"~/.gemini/config/plugins"`)

- [ ] **Step 2: Bash 3.2 uyumlu `shellcheck` düzeltmelerini uygula**

- `tests/run-all.sh:25-26`:
  ```bash
  sorted_files=()
  while IFS= read -r line; do
    [ -n "$line" ] && sorted_files+=("$line")
  done < <(printf '%s\n' "${test_files[@]}" | sort)
  ```
- `tests/test-helpers.sh:120-121`:
  ```bash
  local sorted_funcs=()
  local fn_line
  while IFS= read -r fn_line; do
    [ -n "$fn_line" ] && sorted_funcs+=("$fn_line")
  done < <(printf '%s\n' "${funcs[@]}" | sort)
  funcs=("${sorted_funcs[@]}")
  ```
- `tests/test-plugin-bundle.sh:198`: `"~/.gemini/config/plugins"` -> `'~''/.gemini/config/plugins'`
- `tests/test-utilities.sh:659`: `"~/.gemini/config/plugins"` -> `'~''/.gemini/config/plugins'`
- `tests/test-sidecar-daemon.sh:1803`: `local c0 now_c cur_cyc waited_steps` -> `local c0 cur_cyc waited_steps`
- `tests/test-stamp-and-common.sh:1008`: `if partial_err=$(...)` -> `if HARNESS_CONFIG_DIR="$mock_cfg" HARNESS_IMPECCABLE_BIN="$repo/.missing-bin" "$STAMP_GATE" ui --workspace "$repo" --verdict PASS --p0 0 --p1 0 --target README.md >/dev/null 2>&1; then`

- [ ] **Step 3: `shellcheck` ve ilgili testlerin geçtiğini doğrula**

Run: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh && bash tests/test-plugin-bundle.sh && bash tests/test-utilities.sh`
Expected: PASS — `shellcheck` sıfır uyarı / `exit 0` döner ve test paketleri geçer.

- [ ] **Step 4: Commit**

```bash
git add tests/run-all.sh tests/test-helpers.sh tests/test-plugin-bundle.sh tests/test-sidecar-daemon.sh tests/test-stamp-and-common.sh tests/test-utilities.sh
git commit -m "chore(lint): resolve all 6 shellcheck warnings with Bash 3.2 compatibility"
```

---

### Task 4: GitHub Actions CI İş Akışı (`.github/workflows/test.yml`) ve Çekirdek Paket Sayısı Kilidi

**Files:**
- Create: `.github/workflows/test.yml`
- Modify: `tests/test-plugin-bundle.sh:108`
- Modify: `tests/test-manifest.sh`

**Interfaces:**
- Consumes: `tests/run-all.sh`, `shellcheck -S warning`, `tests/test-plugin-bundle.sh`
- Produces:
  - `.github/workflows/test.yml` (`push`/`pull_request` -> `[main]` + `workflow_dispatch`, `concurrency.cancel-in-progress: true`, tek `ubuntu-latest` `test` işi + manuel `workflow_dispatch` `test-macos` işi)
  - `tests/test-plugin-bundle.sh:108` üzerinde güncellenmiş `54` çekirdek eklenti dosya sayısı kilidi

- [ ] **Step 1: CI iş akışı sözleşme testini `tests/test-manifest.sh` içine ekle**

`tests/test-manifest.sh` içine `test_github_actions_ci_workflow_contract()` ekle:
- `[ -f "$REPO_ROOT/.github/workflows/test.yml" ]`
- İçerik kontrolleri:
  - `push` ve `pull_request` tetikleyicilerinin `[main]` ile sınırlı olması + `workflow_dispatch`
  - `concurrency` grubu ve `cancel-in-progress: true`
  - `test` (`ubuntu-latest`) işinde `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh` ve `bash tests/run-all.sh`
  - `test-macos` (`macos-latest`) işinin `if: github.event_name == 'workflow_dispatch'` ile sınırlı olması ve `/bin/bash tests/run-all.sh` çalıştırması
  - `HARNESS_PERF_BUDGET_MS: "5000"`
  - `|| true`, `continue-on-error`, `self-hosted`, `harness-doctor.sh` yokluğu

- [ ] **Step 2: Testin şu anda başarısız olduğunu doğrula**

Run: `bash tests/test-manifest.sh test_github_actions_ci_workflow_contract`
Expected: FAIL — `.github/workflows/test.yml` henüz mevcut değil.

- [ ] **Step 3: `.github/workflows/test.yml` oluştur ve `tests/test-plugin-bundle.sh:108` dosya sayısını `54` yap**

- `.github/workflows/test.yml`:
  ```yaml
  name: Harness Test Suite & Lint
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
        - name: Ensure shellcheck and jq are installed
          run: |
            if ! command -v shellcheck >/dev/null 2>&1 || ! command -v jq >/dev/null 2>&1; then
              sudo apt-get update && sudo apt-get install -y shellcheck jq
            fi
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
- `tests/test-plugin-bundle.sh:108`:
  - `assert_eq "53" "$bundle_count" ...` -> `assert_eq "54" "$bundle_count" "Plugin bundle must have exactly 54 core files (excluding docs/superpowers/, docs/walkthroughs/, docs/canon/, docs/parking-lot.md)"`

- [ ] **Step 4: Tüm test paketlerini ve `shellcheck` kontrolünü çalıştır**

Run: `shellcheck -S warning scripts/*.sh scripts/hooks/*.sh tests/*.sh && ./scripts/run-quiet.sh faz1-tests -- /bin/bash tests/run-all.sh`
Expected: PASS — `shellcheck` `exit 0` ve tüm 9 test paketi `9 passed, 0 failed, 9 total` döner.

- [ ] **Step 5: Commit**

```bash
git add .github/workflows/test.yml tests/test-plugin-bundle.sh tests/test-manifest.sh
git commit -m "ci: add macOS/Ubuntu test and shellcheck GitHub Actions workflow"
```

---

## Self-Review Özeti

1. **Spec Kapsamı:** `((x++))` aritmetik düzeltmesi (Task 1), `run-all.sh` meta-testi (Task 1), Darwin/Linux `sun_path` koruması (Task 2), `HARNESS_PERF_BUDGET_MS` (Task 2), `id -u == 0` izin koruma atlamaları (Task 2), 6 `shellcheck` uyarısı temizliği (Task 3), `.github/workflows/test.yml` ve `tests/test-plugin-bundle.sh` `54` dosya kilidi güncellemesi (Task 4) eksiksiz kapsanmıştır.
2. **Adım Tarama:** Her görev somut test adı, tam dosya/satır referansı, tam imza ve çalıştırılacak doğrulama komutu içerir; belirsiz ifade yoktur.
3. **Tür ve Arayüz Tutarlılığı:** `UNIX_PATH_MAX_DARWIN`, `UNIX_PATH_MAX_LINUX`, `validate_and_prepare_socket_dir`, `HARNESS_PERF_BUDGET_MS` ve `54` çekirdek dosya sayısı plan boyunca tutarlıdır.

---

## Teknik Terimler Sözlüğü

| Terim | Açıklama |
| :--- | :--- |
| **`set -euo pipefail`** | Bash betiklerinde herhangi bir komut sıfır dışı döndüğünde, tanımsız değişken okunduğunda veya pipe hatasında yürütmeyi durduran katı güvenlik modu. |
| **Bash 3.2 Quirk** | macOS `/bin/bash` 3.2.57 sürümünün `0` değerli `((x++))` ifadesinde `set -e` tetiklemeyip Bash 4.1+ sürümlerinin `exit 1` ile durması uyumsuzluğu. |
| **Meta-Test** | Doğrudan üretim kodunu değil, `tests/run-all.sh` test çalıştırıcısının kendi çıkış kodu ve sayım davranışını doğrulayan test. |
| **ShellCheck (`SC2207`, `SC2088`, `SC2034`)** | Kabuk betiklerindeki dizi bölme, tırnak içi `~` ve kullanılmayan değişken uyarılarını yakalayan statik analiz aracı. |
| **`sun_path`** | `AF_UNIX` socket adres yapısında dosya yolunu tutan sabit boyutlu alan (`darwin` için 104, Linux için 108 bayt NUL dahil). |
| **Core Bundle Count** | `tests/test-plugin-bundle.sh` tarafından korunan ve `docs/superpowers/`, `docs/walkthroughs/`, `docs/canon/`, `docs/parking-lot.md` dışındaki izlenen eklenti dosyalarının toplam sayısı (`53` -> `54`). |
