# vless2socks — OpenSpec Project Specification

## 1. Purpose & Domain Overview

**vless2socks** — полнофункциональная десктопная платформа маршрутизации, анти-DPI цепочек и изоляции окружений для Windows, объединяющая:
- **Многопрыжковый движок цепочек (`mods/chains`, `vless2socks/chain_*`)**: произвольные цепочки `ПК → мост 1 → … → выход → Интернет`, служебные цепочки `On-Bridge` (с жёстким замком назначения `15.7` и режимом `bridgeless` по несущим `@main` / `@reserve` / `@reserve2`), отказоустойчивые сабцепочки (`Chain Front` + `Units` с горячим переключением по gRPC API `bo`/`ado`/`rmo` без перезапуска публичного порта), приватные копии AmneziaWG 1.0–3.1 (`PrivateAWG` на `mihomo`) и локальный мультиплексор **`UdpBridgeMux`** для бесшовного UDP failover без разрыва `SOCKS5 UDP ASSOCIATE`.
- **Системный TUN и Двойной Главный узел (`v2s-system`, `Главный узел` / `Главный узел 2`)**: прозрачный перехват системного трафика Windows (`MTU 1500`, `redir-host` DNS + `direct_hosts` + DoH, горячая перезагрузка без UAC), независимое назначение слотов `1` (`:1888`) и `2` (`:1889`) между системным адаптером TUN (`tun_slot`) и цепочками (`chains_slot`), а также управляемые режимы Главного узла (`manual`, `triple_vless_awg`, `triple_awg_awg`, `dual_awg_dual_awg`).
- **Эшелонированное резервирование (`@reserve`, `@reserve2`, Доноры, Shared VLESS, UDP Dup)**: две полноценные служебные резервные цепочки (`Резервный узел` и `Резервный узел 2`), автоматическая выдача живого донорского прокси вне очереди (`donor_nodes`), координированное совместное использование рабочих VLESS-узлов между `{Главный, Р1, Р2}` (`main_reserve_shared_vless`) и дублирование пакетов WireGuard через две независимые трассы (`udp_dup` + `dup_vps`).
- **Поприложенческий TUN (`mods/apps`, `v2s-apps`), профильную изоляцию (`mods/profiles`, `SystemProfile` `I1–I7`), TelegramProxy MTProto и изоляцию WSL2**.
- **Единый WebView2 интерфейс (`webui_proto` + `host_web`)**: реактивное главное окно, встроенный редактор цепочек и компактный Пульт профилей с нулевым расходом CPU в трее и детерминированным песочным контуром E2E-тестов.

```mermaid
flowchart LR
    Apps["Windows System & Apps\n(v2s-system MTU 1500 / v2s-apps\nSystemProfile / Chrome / WSL2)"] --> Front["Chain Front & Units\n(bal-chain + bal-bridge -> bal-bridge-fb\nHot gRPC bo / ado / rmo)"]
    Apps --> MainTUN["Dual Main Node (:1888 / :1889)\n(manual / 3xVLESS->AWG /\n3xAWG->AWG / 2xAWG->2xAWG)"]
    Front --> Mux["UdpBridgeMux (4 MiB UDP, Batch 64,\nNon-Fatal OSError, Exp Failback)\n+ PrivateAWG (MTU 1200/1240)"]
    MainTUN --> Mux
    Mux --> Direct["Direct Hop-1 Layer\n(xray-direct.exe PROCESS-PATH bypass,\nsendThrough physical IP, @reserve / @reserve2)"]
    Direct --> Net["Интернет / Провайдер\n(защита от петель и шторма проб)"]
    WebUI["WebView2 UI (:8765)\n(Main / Chains / Profiles)"] <--> |"WEB <json> IPC (:10199)\n+ SSE /events"| Host["gui.py + mod_host.py\n+ Service Mods (:10196..10198)"]
    Host --> Front
    Host --> MainTUN
```

---

## 2. Process & Module Topology

| Подсистема / Модуль | Путь в репозитории | Назначение |
| --- | --- | --- |
| **Host & Core Runtime** | `gui.py`, `main.py`, `mod_host.py`, `vless2socks/` | Главное приложение-хост, управление инстансами прокси (`ProxyInstance`), системный TUN (`system_tun.py`), `UdpBridgeMux` (`udp_bridge_mux.py`), движки AmneziaWG (`amneziawg.py`, `awg_backends.py`, `chain_awg.py`), сборщик цепочек (`chain_runtime.py`, `chain_front.py`), страж часов WireGuard/AmneziaWG (`wg_clock_guard.py`, `TAI64N` anti-replay), Telegram MTProto (`telegram_proxy.py`), WSL2 watchdog (`wsl_watchdog.py`), страж эфемерных портов (`ephemeral_guard.py`). |
| **Host Web RPC Bridge** | `host_web/` | Тонкий RPC-слой (`@op("<tab>.<name>")`) поверх IPC-команды `WEB <json>` между процессом хоста (`gui.py`) и FastAPI-бэкендом нового интерфейса, плюс управление окнами WebView2 (`host_web/launch.py`). |
| **Mod `chains` (Цепочки)** | `mods/chains/`, `chains_model.py`, `chains_failover.py` | Отдельный сервисный процесс (`carries_traffic: true`, порт `10196`): `Watcher` и `Units` держат пользовательские цепочки, `On-Bridge`, Главные узлы `1/2`, `@reserve`/`@reserve2`, доноров и `SharedVlessCoordinator`. |
| **Mod `apps` (Приложения)** | `mods/apps/`, `apps_model.py`, `vless2socks/app_tun.py` | Отдельный сервисный процесс (`carries_traffic: true`, порт `10197`): маршрутизация выбранных `.exe`-приложений через цепочки и группы прокси (`v2s-apps` или правила внутри `v2s-system`). |
| **Mod `profiles` (Профиль)** | `mods/profiles/` | Сервисный процесс (`порт 10198`): хранилище `system_profiles.json`, строгие инварианты `I1–I7` для наборов CLI / WSL GUI / WSL CLI / Chrome, защита закреплённых узлов `System_Proxy`. |
| **WebUI Frontend & Backend** | `webui_proto/backend/`, `webui_proto/frontend/`, `webui_proto/e2e/` | FastAPI-сервер (`:8765`, режимы `live` и `sandbox`), SPA на React 18 / TypeScript / Vite (`/main`, `/`, `/profiles`) и шардированный раннер Playwright + Python тестов (`run_shards.mjs`). |

---

## 3. Tech Stack & Port Matrix

### Runtime Binaries & Stack
- **Control Plane & Core:** Python 3.10+, FastAPI / Uvicorn, `pywebview` (WinForms + Edge WebView2), Tkinter (фоновый хост трея и совместимости), `cryptography` (AES-256-GCM, PBKDF2-HMAC-SHA256).
- **Data Plane Engines (`bin/`):**
  - `xray.exe` и `xray-direct.exe` (Xray-core 26.10+, VLESS Reality / Vision / TLS / WS / gRPC / xHTTP, WireGuard userspace, SOCKS5/HTTP, `burstObservatory`, gRPC `RoutingService` + `HandlerService`).
  - `mihomo.exe` (Mihomo Meta v1.19+ с gVisor netstack: userspace AmneziaWG 1.0–3.1, системный адаптер `v2s-system` и поприложенческий адаптер `v2s-apps`).
  - Опционально: `awg-wireproxy.exe` (`amneziawg-go` v3.1) и `openvpn.exe`.
- **Frontend:** React 18, TypeScript, Vite, TanStack Query, `shadcn/ui`, SSE (`EventSource`), двуязычная локализация (RU/EN).

### Local Port & Interface Matrix

| Компонент | Диапазон / Порт / Имя | Назначение |
| --- | --- | --- |
| WebUI HTTP & SSE Server | `127.0.0.1:8765` | Общий сервер окон WebView2 (`/main`, `/`, `/profiles`) и REST/SSE API |
| Host IPC Server | `127.0.0.1:10199` | Линейный JSON-протокол хоста (`WEB`, `NODE_*`, `MOD_*`, релей команд модов) |
| Mod `chains` Control Port | `127.0.0.1:10196` | Управление модом «Цепочки» (`PING`, `SHOW`, `VERSION`, `QUIT`, `IPC`, `EVENT`) |
| Mod `apps` Control Port | `127.0.0.1:10197` | Управление модом «Приложения» |
| Mod `profiles` Control Port | `127.0.0.1:10198` | Управление модом «Профиль» (`SP_*`, `GET_SYSTEM_PROFILES`) |
| Главный узел 1 / Главный узел 2 | `127.0.0.1:1888` / `127.0.0.1:1889` | Зарезервированные SOCKS5-порты слотов `system_tun` и `system_tun_2` (`+10000` для HTTP: `11888` / `11889`) |
| Публичные порты цепочек | `127.0.0.1:1900–1999` (`+10000` HTTP) | Локальные SOCKS5 (`1900–1999`) и HTTP (`11900–11999`) входы цепочек |
| Мостовые порты цепочек (`bridge-in`) | `127.0.0.1:2000–2099` | Локальные SOCKS5-мосты для узлов в режиме `node_hop` / `On-Bridge` |
| Инстансы прокси (`instances.json`) | `127.0.0.1:P` и `127.0.0.1:(P+10000)` | Индивидуальные SOCKS5+HTTP и чистые HTTP порты каждого прокси-узла |
| UDP Packet Duplicator (`udp_dup`) | `127.0.0.1:51999` (по умолчанию) | Локальный вход дублирования WireGuard-датаграмм через две трассы к VPS |
| System TUN Adapter | `v2s-system` (`198.19.0.1/30`, **`MTU 1500`**) | Системный TUN (`0.0.0.0/1`, `128.0.0.0/1`), `redir-host` DNS |
| Applications TUN Adapter | `v2s-apps` (`198.18.0.1/30`, четыре `/2`) | Поприложенческий TUN (узкие маршруты `/2` приоритетнее `/1` системного TUN) |

---

## 4. Storage, Cryptography & Ephemeral Runtime Rules

### 4.1. Encrypted `.hbak` Backups (`backup_manager.py`)
- Контейнер резервных копий `.hbak` шифруется **AES-256-GCM** с выводом ключа **PBKDF2-HMAC-SHA256 (`600 000` итераций)** и случайными солью/nonce.
- В состав `.hbak` входят `instances.json`, `settings.json` (включая граф цепочек, наборы, настройки TUN и модов), `config.json`, `ip_history.json`, а также все файлы из `ModManifest.backup_files` установленных модов (`system_profiles.json`, `logs/profile_tails.log`).
- Пароль бэкапа никогда не возвращается через Web API (доступны только признак `has_password` и криптографический отпечаток).

### 4.2. Ephemeral Chain Configs & Zero Secret Leakage
- Конфигурации многопрыжковых цепочек (`runtime/mods/chains/<id>/config.json`) создаются только на время работы процесса и удаляются при остановке; в логи и тексты ошибок `ChainError` / `PrivateAWGError` ключи, UUID и ссылки прокси никогда не попадают.
- Приватные копии `PrivateAWG` (`runtime/mods/chains/<cid>/awg-<hop>-<n>/config.yaml`) удаляют `config.yaml` с ключом сразу после открытия локального SOCKS5-порта процессом `mihomo` (`PrivateAWG.wait()`).
- В Web API (`host_web`) ссылки, приватные ключи и пароли прокси исключены из всех обзорных и списочных ответов и запрашиваются только явными точечными операциями (`proxies.secret`, `proxies.export_conf`), а разрушающие действия требуют одноразовый/сессионный токен `runtime/web_token`.

---

## 5. Capability Specifications Index

| Спецификация | Область ответственности |
| --- | --- |
| [chains-and-udp-bridge-mux/spec.md](./specs/chains-and-udp-bridge-mux/spec.md) | Многопрыжковый движок цепочек (`chain_runtime`, `chain_awg`, `chain_front`, `chains_units`, `chains_watcher`), **`UdpBridgeMux`** (4 МиБ UDP-буферы, `SIO_UDP_CONNRESET=False`, пачечное чтение по 64 пакета, выживание `UDP ASSOCIATE` при транзиентных `OSError`, `6.0 с` blackhole и экспоненциальный backoff failback-страйков), **зажим MTU в цепочках** (`1200` для padded AWG v3 / `S4>0`, `1240` для обычного AWG через мост, `1280` для WG), **приоритетный failover `bal-bridge → bal-bridge-fb`**, изоляция `chains_main_port()`, **failover несущей для bridgeless `On-Bridge`**, **закреплённая `GET / HTTP/1.1` split-проба `WorkProxy`** (`192.168.1.138` + `192.168.1.110:8080`), **страж часов `WgClockGuard` (`TAI64N` anti-replay по кворуму HTTP `Date:`)**, **полное восстановление `On-Bridge` при смене сети (`net_changed.ts` + `_net_gen` + пробуждение при подъёме носителя)**, политика `connIdle` (`45 с / 15 с`), `RUNAWAY_CULPRIT_PORTS = 3000` и атомарный `_sweep_lock` пула мостов. |
| [system-tun-and-main-nodes/spec.md](./specs/system-tun-and-main-nodes/spec.md) | Системный туннель `v2s-system` (**`TUN_MTU = 1500`**, `redir-host` DNS, `direct_hosts`, `reload()` без UAC, LeakGuard, `allow_tethering`), **устойчивый автозапуск при холодном старте и смене сети** (`ERR_NO_EGRESS` без расхода `SYSTEM_TUN_START_TRIES`, ожидание `15 с`, мгновенное пробуждение `_system_tun_on_network_change()` без спама UAC), **Двойной Главный узел** (слоты `1` `:1888` и `2` `:1889`, разделение `tun_slot` и `chains_slot`, режимы `manual` / `3×VLESS→AWG` / `3×AWG→AWG` / `2×AWG→2×AWG`, набор `Главный узел - прямые`), **защита от петли и шторма проб** (`bin\xray-direct.exe` в `direct_programs`, автоматический обход TUN для включённых `@reserve`/`@reserve2` в `tun_direct_plan`, троттлинг фоновых проб неактивных TUN-узлов до `180 с` и подавление `SelfRecovery`). |
| [reserves-donors-and-shared-vless/spec.md](./specs/reserves-donors-and-shared-vless/spec.md) | Служебные резервные цепочки `Резервный узел` (`@reserve`) и `Резервный узел 2` (`@reserve2`), детектор циклов `reserve_loop`, **Донор прокси вне очереди** (`donor_nodes`), **Общие VLESS-прокси Главного и Резервных узлов** (`main_reserve_shared_vless`, `SharedVlessCoordinator`, `reserve_stable_signal`), пресеты скорости (`chain_speed`) и дублирование UDP-пакетов через VPS (`dup_vps` + `udp_dup`). |
| [mods-host-and-app-routing/spec.md](./specs/mods-host-and-app-routing/spec.md) | Слабосвязанная мультипроцессная архитектура модов (`MODS_CONTRACT.md` v2, `ServiceWatch`, `InstanceLock`, `carries_traffic` без обрыва живых соединений), поприложенческий TUN (`mods/apps`, `v2s-apps` и единые правила в `v2s-system`), подключаемые бэкенды AmneziaWG (`mihomo`, `xray-native`, `awg-wireproxy`), диспетчер `TelegramProxy` (MTProto `resPQ`), изоляция WSL2 и `ephemeral_guard`. |
| [profiles-and-security-invariants/spec.md](./specs/profiles-and-security-invariants/spec.md) | Подсистема `SystemProfile` (`mods/profiles/`), инварианты безопасности `I1–I7` (строгая привязка к `System_Proxy`, запрет совпадения сервера и выходного IP между профилями, неизменность маршрута, контроль хвостов удалённых профилей), компоненты `{L}_CLI` / `{L}_GUI` / `{L}_WSL_CLI` / Chrome, 60-дневная история IP (`ip_history.json`), `WorkSpace` и авто-ротация `Watcher`. |
| [webui-and-host-bridge/spec.md](./specs/webui-and-host-bridge/spec.md) | Архитектура основного окна и окон модов на WebView2 (`webui_default`, `/main`, `/`, `/profiles`), скрытие контроллера WebView2 в трее (`IsVisible = False`, 0% CPU), RPC-мост `host_web` (`WEB <json>`), SSE-поток `/api/main/events`, песочница `@sb_op` и шардированный контур E2E/Python-тестов (`run_shards.mjs`). |

---

## 6. Operational & Testing Constraints

- **Изоляция пользовательских данных и секретов:** `instances.json`, `settings.json`, `config.json`, `system_profiles.json`, `dup_vps.json`, `ip_history.json`, `*.hbak`, `.env`, `runtime/` и `logs/` исключены из Git через `.gitignore` и никогда не модифицируются автотестами.
- **Шардированный контур тестов WebUI (`TESTING.md`):** единственная штатная команда верификации — `node run_shards.mjs --affected` (после точечной правки) и `node run_shards.mjs --full` (один прогон до `ALL GREEN` перед отчётом/коммитом) из `webui_proto/e2e/` плюс `npx tsc --noEmit` при правке фронтенда. Все шарды работают изолированно в `--mode sandbox` со своим `PROTO_DATA_DIR` и выделенным диапазоном портов (`--ports lo-hi`).
- **Безопасность живых процессов и фоновые проверки:** запрещено завершать процессы по имени образа (`taskkill /IM`, `Stop-Process -Name`) или трогать рабочие процессы `vless2socks` и его модов; любые GUI/WebUI проверки выполняются строго в фоне (headless Chrome / `V2S_WEBUI_OFFSCREEN=1`) без захвата фокуса пользователя.
