# Specification: Multi-Process Mods Architecture, App TUN, AWG Backends & Auxiliary Guards (`mods-host-and-app-routing`)

## Purpose

Описывает слабосвязанную мультипроцессную систему модов `vless2socks` (`MODS_CONTRACT.md` v2, `mod_host.py`, `mod_update.py`, `mod_cards.py`), поприложенческий туннель (`mods/apps/`, `vless2socks/app_tun.py`), подключаемые бэкенды AmneziaWG (`vless2socks/awg_backends.py`), диспетчер `TelegramProxy` с проверкой настоящего протокола MTProto (`vless2socks/telegram_proxy.py`), изоляцию WSL2 (`vless2socks/wsl_watchdog.py`) и страж эфемерных TCP-портов (`vless2socks/ephemeral_guard.py`).

---

## 1. Multi-Process Mod Architecture (`mod_host.py`, `MODS_CONTRACT.md` v2)

### 1.1. Изоляция процессов и жизненный цикл сервисных модов
- Каждый мод (`mods/<id>/manifest.json`, API v2) работает в **отдельном процессе ОС**; хост (`gui.py`) никогда не импортирует код из `mods/` и общается с модами исключительно через линейный TCP-протокол (`control_port`: `10196` `chains`, `10197` `apps`, `10198` `profiles`) и центральный IPC-сервер хоста (`127.0.0.1:10199`).
- **`ServiceWatch`:** включённые сервисные моды (`"service": true`) автоматически запускаются хостом в фоне (`--background`) через `1.5 с` после старта IPC, проверяются `PING` каждые `15 с`, перезапускаются после `2` пропущенных ответов подряд (с backoff `30 / 60 / 120 / 300 с` при сбое старта) и штатно завершаются по `QUIT` при выходе из `vless2socks`.
- **`InstanceLock` (`runtime/mods/<id>/instance.lock`):** каждый экземпляр мода записывает `{"pid", "created", "name"}` и запускает трафиковую работу (`kill_orphans`, цепочки, TUN) только после завершения предыдущей копии (с проверкой `pid + время создания + имя exe`, ожидание до `30 с`), исключая гонки за порты и убийство переиспользованного ОС чужого PID.
- **Защита живых соединений при обновлении кода (`carries_traffic: true`, `mod_update.py`):** для модов `chains` и `apps` появление нового кода на диске **никогда не приводит к автоматическому рестарту и обрыву активных соединений** при открытии мода (`open_mod` возвращает `UPDATE_PENDING` и только показывает окно, а сам мод раз в `10 с` сверяет `code_stamp` и предлагает кнопку «Обновить сейчас» через отсоединяемый хелпер `--mod-restart <id>`).

### 1.2. Поприложенческая маршрутизация (`mods/apps`, `vless2socks/app_tun.py`)
- Позволяет направлять выбранные исполняемые файлы Windows (`PROCESS-NAME`, TCP + UDP — игры, голосовые чаты, браузеры, IDE) через конкретную цепочку (без дублирования при `apps_chain_clone: false`) или через упорядоченный список групп прокси с автоматическим `fallback`.
- **Два режима исполнения без конфликта с `v2s-system`:**
  1. Когда системный TUN выключен, мод `apps` поднимает собственный адаптер `v2s-apps` (`198.18.0.1/30`) с четырьмя маршрутами `/2` (`0.0.0.0/2`, `64.0.0.0/2`, `128.0.0.0/2`, `192.0.0.0/2`), которые перехватывают трафик выбранных процессов, отправляя остальные программы `DIRECT`.
  2. Когда системный TUN (`v2s-system`) включён, правила `AppRule` прозрачно встраиваются в единый конфиг `v2s-system` перед `MATCH,v2s-main` (либо `v2s-apps` выигрывает по более узкому префиксу `/2` против `/1`).

### 1.3. Подключаемые движки AmneziaWG (`vless2socks/awg_backends.py`)
Единый интерфейс `AwgBackend` поддерживает выбор (`auto` по умолчанию) и автоматический откат (`fallback_order`) между тремя реализациями:
1. **`mihomo` (`MihomoBackend`):** основной универсальный движок — полная поддержка AmneziaWG `1.0–3.1` (`Jc`, `Jmin`, `Jmax`, `S1–S4`, `H1–H4`, `I1–I5`, ключи `3.x`), работа через локальный мост `via` (`dialer-proxy`), привязка к физическому адаптеру (`interface-name`) и полный `SOCKS5 UDP`.
2. **`xray-native` (`XrayNativeBackend`):** запуск совместимых профилей WireGuard / базового AWG (`S*=0, H=1..4`) напрямую внутри `xray-core` (`noKernelTun: true` + `finalmask.udp`) без дополнительного процесса `mihomo`.
3. **`awg-wireproxy` (`AwgWireproxyBackend`):** опциональный референсный бинарник `amneziawg-go` v3.1 для прямых подключений (`supports_via = False`).

### 1.4. TelegramProxy MTProto, WSL2 Isolation & Ephemeral Port Guard
- **`TelegramProxy` (`vless2socks/telegram_proxy.py`):** здоровье каждого узла с флагом `Telegram_Proxy` проверяется настоящим рукопожатием **MTProto `resPQ`** к датацентрам Telegram через локальный SOCKS5-порт (таймаут `6 с`, каждые `20 с`). После `3` отказов подряд диспетчер мгновенно переводит локальный вход Telegram на первый живой `TelegramProxy`, а при смене IP физического адаптера автоматически перезапускает затронутые прокси.
- **WSL2 Proxy Isolation (`vless2socks/wsl_watchdog.py`, `wsl-proxy-isolation/`):** настраивает маршрутизацию и переменные прокси внутри дистрибутива WSL2 с возможностью чистой деизоляции (включая режим полной очистки).
- **Страж эфемерных портов (`vless2socks/ephemeral_guard.py`):** раз в `30 с` (`10 с` при нагрузке) снимает снимок `GetExtendedTcpTable` для динамического диапазона Windows (`49152–65535`); при порогах `act (75%)` / `critical (90%)` с правами администратора точечно закрывает зависшие старше `5 мин` внутренние loopback-соединения `ESTABLISHED` между собственными процессами `xray` (оставляя 64 самых свежих на пару и никогда не трогая внешние IP, порты IPC `10199`, `10198` и WebUI `8765`), а без прав передаёт отчёт `Watcher` для штатного рестарта самого «жадного» процесса.

### 1.5. Универсальные пакеты модов (`.v2smod`), портативные бэкапы (`.v2smodbak`) и CLI (`vless2socks/mod_package.py`, `tools/mod_cli.py`, `main.py --mod-cli`)
- **Единый формат пакетов `.v2smod` для всех 3 модов (`chains`, `apps`, `profiles`):**
  - Готовые дистрибутивные архивы (`C:\proj\vless2socks_mods_pkg\dist\vless2socks-{chains,apps,profiles}-mod.v2smod`) на 100% совместимы с **обоими хостами** (`compatible_hosts: ["vless2socks", "vless2socksLite"]`).
  - Состав архива: `mod_manifest.json` (`id`, `name`, `version`, `compatible_hosts`, `entry: "main.py"`, `backup_files`), `checksums.json` (SHA-256 каждого файла) и `<mod_id>/*` (строго без `__pycache__`, `*.pyc`, `*.pyo`, пользовательских JSON, логов и секретов).
  - При упаковке `chains_console.py` / `apps_console.py` нормализуются в памяти (без изменения файлов на диске), чтобы `APP_ID` и `CONSOLE_PORT` вычислялись динамически от `DEFAULT_IPC_PORT`, а в `<mod_id>/manifest.json` сохраняется канонический `control_port` (`10196`/`10197`/`10198`, который `vless2socksLite/mod_host.py` автоматически сдвигает на `+100`).
  - Установка (`install_mod_package`) проверяет архив, контрольные суммы SHA-256, защиту от path traversal / симлинков и отсутствие секретов, штатно останавливает запущенный мод через `QUIT` на control port (без убийства процессов по имени образа) и атомарно распаковывает в `<app_dir>/mods/<mod_id>/` (включая полностью пустой каталог `mods/`).
  - Удаление (`uninstall_mod`) штатно останавливает мод, удаляет `<app_dir>/mods/<mod_id>/`; при `keep_data=True` сохраняет пользовательские данные и кладёт резервную `.v2smodbak`-копию в `<app_dir>/runtime/mod_backups/`, при `--purge-data` очищает данные мода.
- **Двунаправленный Zero-Export бэкап настроек модов (`.v2smodbak`, `vless2socks` ↔ `vless2socksLite`):**
  - Формат `v2s-mod-backup-v1` поддерживает выгрузку/перенос отдельно для `chains` (`settings.json["chains"]`, `split_probe_targets`, `system_tun`), `apps` (`settings.json["apps"]`), `profiles` (`system_profiles.json` + `logs/profile_tails.log`, полностью совместим с `.v2sprof`) и `all` (все 3 мода вместе).
  - Строгий **Zero-Export**: любые `url`, `vless://`, `amneziawg://`, `wireguard://`, `pk`, `peer_pk`, `PrivateKey`, `secret`, `token`, `password`, `vault` вырезаются до сериализации.
  - Шифрование `V2SBAK1` (PBKDF2-HMAC-SHA256 `200_000` итераций + AES-256-GCM + gzip) при заданном пароле и открытый UTF-8 JSON без пароля (автоопределение при импорте по магику `b"V2SBAK1"`).
  - Импорт (`import_mod_settings`) автоматически распознаёт `.v2smodbak` и `.v2sprof`, перед записью создаёт страховочную копию (`settings.pre_import.json` / `system_profiles.pre_import.json`), поддерживает режимы `merge` (по умолчанию) и `replace`, а также сверяет привязанные прокси с локальными узлами (`unbound_proxies` + предупреждения на русском языке, без падения при переносе между Full и Lite).
- **Единый CLI (`tools/mod_cli.py` и `main.py --mod-cli` / `vless2socks.exe --mod-cli`):**
  - `list [--app-dir <dir>] [--no-ping] [--json]`
  - `pack <chains|apps|profiles|all> [--app-dir <dir>] [--out <dir|file>] [--version <ver>] [--verify] [--json]`
  - `verify <pkg.v2smod> [--json]`
  - `install <pkg.v2smod|chains|apps|profiles|all> [--app-dir <dir>] [--pkg-dir <dir>] [--host-app <host>] [--force|--no-force] [--json]`
  - `uninstall <chains|apps|profiles|all> [--app-dir <dir>] [--keep-data|--purge-data] [--json]`
  - `backup <chains|apps|profiles|all> --out <file> [--app-dir <dir>] [--password <str>|--password-env <ENV>] [--source-app <name>] [--json]`
  - `import <file> [--mod <chains|apps|profiles|all>] [--app-dir <dir>] [--mode merge|replace] [--password <str>|--password-env <ENV>] [--json]`

---

## Requirements

### Requirement: Zero-Drop Traffic Continuity on Mod Code Updates (`carries_traffic`)
Для модов с `"carries_traffic": true` (`chains`, `apps`) вызов `mod_host.open_mod()` при несовпадении `VERSION` работающего процесса и `code_stamp` на диске MUST НЕ отправлять `QUIT` и НЕ обрывать активные соединения, а только показывать интерфейс мода со статусом `UPDATE_PENDING`.

#### Scenario: Открытие мода «Цепочки» после обновления `.py`-файлов на диске
- **GIVEN** сервисный мод `chains` запущен и держит активные цепочки, а файлы в `mods/chains/` обновились
- **WHEN** вызывается `mod_host.open_mod(manifest_chains)`
- **THEN** работающий процесс `chains` остаётся живым без разрыва соединений, `open_mod` возвращает `"UPDATE_PENDING"`, а пользователь может применить перезапуск вручную по кнопке «Обновить сейчас»

---

### Requirement: Safe Process Ownership in `InstanceLock` & `ephemeral_guard`
Ни `mod_host.InstanceLock`, ни `ephemeral_guard` MUST НИКОГДА не завершать и не сбрасывать соединения процессов по одному лишь имени образа (`xray.exe`, `mihomo.exe`, `pythonw.exe`): принадлежность процесса обязательно верифицируется по полному пути исполняемого файла внутри `APP_DIR` и времени создания процесса (`pid + created + exe`).

#### Scenario: Переиспользование PID операционной системой после падения мода
- **GIVEN** в `runtime/mods/chains/instance.lock` записан старый `pid`, который ОС уже выдала стороннему процессу с другим временем создания или другим путём `exe`
- **WHEN** запускается новый экземпляр мода `chains`
- **THEN** `InstanceLock` распознаёт несовпадение метаданных процесса, не трогает чужой процесс и немедленно захватывает блокировку

---

### Requirement: Real MTProto `resPQ` Health Probe for `TelegramProxy`
Проверка здоровья инстансов `Telegram_Proxy` MUST выполнять реальный обмен MTProto `resPQ` с серверами Telegram через локальный порт прокси, переводя диспетчер на резервный `TelegramProxy` после `3` неудачных проб подряд даже если обычный веб-трафик (HTTP 204) через этот сервер проходит.

#### Scenario: Сервер прокси открывает веб-сайты, но блокирует датацентры Telegram
- **GIVEN** активный узел `Telegram_Proxy` пропускает HTTP, но не доставляет пакеты до DC Telegram
- **WHEN** `probe_mtproto()` фиксирует `3` таймаута `resPQ` подряд
- **THEN** узел помечается нездоровым, диспетчер переключает Telegram на другой живой `Telegram_Proxy`, а самовосстановление перезапускает сбойный узел
