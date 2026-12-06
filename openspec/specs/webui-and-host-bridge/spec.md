# Specification: WebView2 UI Shells, `host_web` RPC Bridge & Sharded E2E Testing (`webui-and-host-bridge`)

## Purpose

Описывает архитектуру современного пользовательского интерфейса `vless2socks` (`webui_proto/`, `host_web/`, `webui_proto/docs/main/SPEC.md`, `TESTING.md`): окна WebView2 по умолчанию (`main`, `chains`, `profiles`), подавление фонового потребления CPU/GPU контроллером WebView2 при сворачивании в трей, RPC-мост `host_web` поверх IPC-команды `WEB <json>`, единый реактивный SSE-канал `/api/main/events`, строгую паритетную песочницу `@sb_op` и шардированный контур автоматического тестирования `run_shards.mjs`.

---

## 1. Architecture & Data Flow

```mermaid
sequenceDiagram
    participant WV as WebView2 Window (React SPA: /main, /, /profiles)
    participant API as FastAPI Backend (:8765, live / sandbox)
    participant IPC as Host IPC (:10199, WEB <json>)
    participant Host as gui.py + host_web (@op handlers)

    WV->>API: GET /api/main/events (единый EventSource SSE)
    WV->>API: POST / PATCH / PUT /api/main/<tab>/...
    alt Режим live
        API->>IPC: WEB {"op": "<tab>.<name>", "args": {...}, "token": "..."}
        IPC->>Host: host_web.handle(app, raw) (Tk thread / safe worker)
        Host-->>IPC: {"ok": true, "data": {...}} (без утечки секретов)
        IPC-->>API: JSON reply
    else Режим sandbox (E2E тесты)
        API->>API: main_ui/sandbox/<tab>.py @sb_op (mock: true, свой PROTO_DATA_DIR)
    end
    API-->>WV: HTTP 200 JSON + SSE broadcast (nodes.states / status / changed)
```

### 1.1. Оболочки окон WebView2 и нулевой CPU в трее (`host_web/launch.py`, `app_window.py`)
- **WebUI по умолчанию (`webui_default: true`):** при старте хоста открывается современное окно WebView2 на общем локальном сервере `127.0.0.1:8765`:
  - `/main` (`#/overview`, `#/proxies`, `#/mods/chains`, `#/mods/apps`, `#/settings`, `#/backup`, `#/wsl`, `#/localization`) — основная оболочка приложения (`MainApp.tsx`).
  - `/` — специализированное окно редактора и мониторинга Цепочек (также встроено в `#/mods/chains`).
  - `/profiles` (`600×940`) — отдельное компактное окно «Пульт профилей» со своим заголовком и мьютексом.
- **Сворачивание в трей без обрыва SSE и с `0%` CPU:**
  - Нажатие на крестик (`CloseReason.UserClosing`) не убивает процесс окна и сервер `:8765`, а скрывает окно в трей; повторное открытие сигнализируется именованным событием `Local\vless2socks-webui-<app>-show` (полный выход — через `Local\vless2socks-webui-<app>-quit`).
  - Поскольку стандартный `Form.Hide()` в WinForms не переводит дочерний `CoreWebView2Controller.IsVisible` в `False`, `app_window.web_visible(wv, False)` принудительно скрывает контроллер WebView2 при уходе в трей, переводя `document.visibilityState` в `'hidden'` и останавливая анимации/поллинг на фронтенде (`visibility.ts`), а перед `Show()` синхронно возвращает видимость без белого кадра.

### 1.2. RPC-мост `host_web` и правила безопасности API
- Все мутации живого состояния (включая `settings.json` и `instances.json`) проходят строго через процесс-хост по IPC-команде `WEB <json>` (`host_web/__init__.py` `@op("<tab>.<name>", tk=True, danger=False)`), исключая гонки записи между веб-бэкендом и хостом.
- **Коды HTTP-ответов:** `404` (`not_found`), `422` (`bad_args`), `403` (`token` для `danger=True` операций без валидного `runtime/web_token`), `409` (бизнес-конфликты: `reserved`, `pinned`, `busy`, циклы резервов), `501` (`unknown_op` — хост требует перезапуска для новой операции), `503` (`host_down`).
- **Защита секретов:** списочные и статусные эндпоинты никогда не возвращают сырые ссылки VLESS/AWG, приватные ключи или пароль `.hbak`; раскрытие секрета узла выполняется только явным действием пользователя через `proxies.secret` / `proxies.export_conf`.

### 1.3. Паритетная песочница (`sandbox`) и шардированные E2E-тесты (`webui_proto/e2e/run_shards.mjs`)
- Каждая операция `@op` в `host_web/<tab>.py` имеет 1:1 зеркальную реализацию `@sb_op` в `webui_proto/backend/main_ui/sandbox/<tab>.py` с идентичной схемой аргументов, валидации и ответа (`mock: true`), проверяемую тестами паритета (`pytest.test_parity`).
- Раннер `webui_proto/e2e/run_shards.mjs` параллельно исполняет Playwright-шарды (`main.*`, `ui.*`, `api.*`) и Python-шарды веб-бэкенда (`PY_WEB`, `pytest.test_parity`) строго в песочнице (`--mode sandbox`, изолированный `PROTO_DATA_DIR`, выделенный пул портов `--ports lo-hi`, headless Chrome / `V2S_WEBUI_OFFSCREEN=1`), не затрагивая рабочую программу и файлы пользователя.

---

## Requirements

### Requirement: Host-Serialized Live Mutations & Danger-Token Enforcement
В режиме `live` веб-бэкенд MUST выполнять все изменения настроек, прокси и системного TUN через IPC-команду `WEB <json>` хоста, а операции с `danger=True` (заводской сброс с вводом `DELETE`, восстановление бэкапа, выход из приложения, обновление) MUST отклоняться с HTTP `403` без валидного токена `runtime/web_token`.

#### Scenario: Попытка вызвать опасную операцию без токена хоста
- **GIVEN** бэкенд работает в режиме `live`
- **WHEN** клиент отправляет запрос на заводской сброс или выход из приложения без действительного `runtime/web_token`
- **THEN** `host_web` отклоняет вызов, а HTTP API возвращает `403 Forbidden`

---

### Requirement: Zero Background WebView2 CPU in Tray via Controller Visibility Sync
При скрытии любого окна WebView2 (`main`, `chains`, `profiles`) по закрытию формы (`UserClosing`) оболочка MUST переводить `CoreWebView2Controller.IsVisible` в `False` до `Form.Hide()`, сохраняя процесс и сервер `:8765` активными, и восстанавливать `IsVisible = True` перед повторным показом окна.

#### Scenario: Сворачивание главного окна в трей и повторное открытие по маршруту
- **GIVEN** окно `/main` открыто на вкладке `#/overview`
- **WHEN** пользователь закрывает окно крестиком, а затем выбирает в трее переход к цепочке (`--route mods/chains/chain-22`)
- **THEN** при скрытии `CoreWebView2Controller.IsVisible` становится `False` (`document.visibilityState == 'hidden'`), сервер `:8765` не прерывает работу Пульта профилей, а при повторном вызове окно мгновенно показывается и переходит на `#/mods/chains/chain-22`

---

### Requirement: 1:1 Live/Sandbox Schema Parity & Isolated Sharded Verification
Все тестовые прогоны WebUI (`node run_shards.mjs --affected` / `--full`) MUST выполняться в изолированной песочнице (`--mode sandbox`, собственный `PROTO_DATA_DIR` и диапазон портов `--ports`), в фоновом headless-режиме без захвата фокуса и без обращения к рабочим файлам `instances.json` / `settings.json` или процессам живого `vless2socks`.

#### Scenario: Параллельный запуск шардов E2E во время работы живого `vless2socks`
- **GIVEN** на ПК пользователя работает боевой `vless2socks` (`:8765`, `:10199`, `v2s-system`)
- **WHEN** запускается `node run_shards.mjs --affected --ports 8900-8959`
- **THEN** все Playwright и Python шарды поднимают изолированные sandbox-серверы на портах `8900–8959` во временных директориях, не отправляя команд в `:10199` и не модифицируя рабочие данные пользователя
