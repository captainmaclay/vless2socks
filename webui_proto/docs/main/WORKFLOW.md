# Web UI основного окна vless2socks - воркфлоу

Цель: веб-вид основного Tk-окна (gui.py) со всеми вкладками, опциями, контекстными меню, диалогами и треем -
по образцу уже сделанного веб-вида вкладки "Цепочки" (webui_proto, коммиты 8800791, 86446d2).
Старое Tk-окно остаётся рабочим ("Старый вид"), веб-вид - отдельный процесс (pywebview), как у цепочек.

## Архитектура (решение основного агента, 14.11.2026)
- Один бэкенд webui_proto/backend (FastAPI), одно SPA webui_proto/frontend. Цепочки - один из разделов
  (раздел "Моды" -> Цепочки), основное окно - новая оболочка (левая навигация по вкладкам).
- Бэкенд основного окна - пакет `backend/main_ui/`: роутер на вкладку (`overview.py`, `proxies.py`, `mods.py`,
  `options.py`, `backup.py`, `wsl.py`, `localization.py`, `update.py`, `tray.py`), общий `host_client.py`.
- Режимы как у цепочек: `live` - чтение instances.json/settings.json через модели проекта + действия через IPC
  хоста 127.0.0.1:10199 (существующие команды; недостающие - новые JSON-команды хоста, минимально, отдельным
  списком); `sandbox` - копии данных во временной папке + моки рантайма (`"mock": true`). Тесты - только sandbox.
- Фронтенд: `src/main/<tab>/*` на вкладку, общие компоненты `src/main/shared/`, мок `src/main/mock/<tab>.ts`,
  e2e `e2e/tests/ui.main.<tab>.spec.ts`, pytest `backend/main_ui/test_<tab>.py`.
- Запуск: `app_window.py --app main` (по умолчанию для main.py `--webui main`), кнопка "Новый интерфейс" в Tk.

## Фазы
| # | Фаза | Кто | Результат |
|---|------|-----|-----------|
| A | Требования: тщательный разбор Tk-кода по вкладкам (виджеты, опции, ключи settings, поведение, контекстные меню, диалоги, горячие клавиши, фоновые обновления, IPC) | 4 сабагента параллельно, только чтение | `docs/main/req_<группа>.md` |
| B | Сводная спека + контракт API + каркас (оболочка SPA, роутинг, общие компоненты, host_client, моки, тестовая обвязка) | основной агент | `docs/main/SPEC.md`, `docs/main/API_MAIN.md`, каркас |
| C | Реализация вкладок параллельно, у каждого сабагента свои файлы (без пересечений) | 4-5 сабагентов | роутер + UI + мок + e2e + pytest на вкладку |
| D | Интеграция: сборка, типы (gen_types --check), визуальная проверка headless, встраивание (кнопка, main.py), `run_shards.mjs --affected`, затем `--full` один раз до ALL GREEN | основной агент (+ сабагент визуальной проверки) | ALL GREEN, отчёт |
| E | Проверка пользователем на живых данных, коммит по команде | пользователь | |

## Группы фазы A
1. **overview** - вкладка Обзор (`_build_overview_tab` ~6776-9300, overview_view.py, overview_filter.py, ordering.py, tab_drag.py, proxy_groups.py, watcher bar 9324+, контекстные меню 7426, 9008, 10197-10956), фильтры, группы, перетаскивание, карточки узлов, IP/пинги, массовые действия.
2. **proxies** - вкладка Прокси: `_build_proxies_tab` 11486, `build_tab_ui` 1354 (вкладка узла), group_menu 1605, диалоги openvpn_dialog.py, conf_batch_dialog.py, onbridge_dialog.py, subscriptions.py, generate_proxys.py, chrome_launch.py, globe_check.py, server_health.py, auto_rotation.py.
3. **mods** - вкладка Моды: `_build_mod_page` 6682, `_build_profiles_tab` 6651, mod_cards.py, mod_host.py, mod_nodes.py, mod_update.py, app_list_page.py, MODS_CONTRACT.md; моды apps/profiles/chains - что видно в основном окне и что открывает их окна.
4. **settings-misc** - вкладки Настройки 11583, Бэкап 11940 (backup_manager.py), WSL-изоляция 12296, Локализация 12571 (i18n.py), Обновление 12603 (updater.py); трей `_build_tray_menu` 13608 (tray_widget.py), главное окно (`_build_main_ui` 6362: заголовок, статус-бар, горячие клавиши), полный список IPC-команд хоста (`_ipc_*`, `_ipc_on_other`, ~8000-8900, 13825-13950) с форматом ответа.

## Формат файла требований (каждый req_*.md)
1. Карта UI: дерево виджетов вкладки (кнопки, поля, чекбоксы, списки, таблицы) с текстами ru (ключ i18n).
2. Для каждого элемента: что делает, ключ settings.json / поле instances.json, валидация, побочные эффекты, когда disabled/скрыт.
3. Контекстные меню и диалоги: все пункты, условия показа, подтверждения.
4. Фоновое поведение: таймеры, обновление статусов, пинги, события от хоста/watcher.
5. Источники данных и действия: функции моделей (файл:строка), что уже есть в IPC хоста, чего нет (нужна новая команда).
6. Предлагаемые эндпоинты API (метод, путь, тело, ответ) и события SSE.
7. Предлагаемый состав React-компонентов и data-testid ключевых элементов.
8. Тест-сценарии e2e (sandbox) и что опасно (запуск xray, запись живых файлов, сеть) - как мокать.
9. Неясности и решения, которые нужно принять.

## Правила (для всех фаз и сабагентов)
- Модели сабагентов - по скиллу правил платформы (Claude: `claude-subagent-models`, Gemini: `subagent-models`).
- Рабочий vless2socks (хост gui.py, моды, IPC 10199 в тестах), живые instances.json/settings.json не трогать;
  тесты и проверки - sandbox и свои порты. Хост жёстко не перезапускать.
- GUI-проверки в фоне (скилл gui-background-tests): headless Chrome на своих портах 9260-9279, без окон и фокуса.
- Тесты (решение пользователя 15.11.2026) - только `webui_proto\e2e\run_shards.mjs` (скилл vless2socks-tests):
  `--affected` после правки, `--full` один раз до ALL GREEN перед отчётом / коммитом / после крупной правки; при правке
  фронтенда ещё `npx tsc --noEmit`. Tk-набор (tools\test_shards.py, run_tests.py, `python -m unittest tests.*`) устарел
  и не запускается - в том числе после правок gui.py. Полный прогон гоняет основной агент.
- Ничего не коммитить и не пушить без команды пользователя. У пользователя свои незакоммиченные правки в репо.
- curl к локальным серверам с --noproxy '*'.

## Шардированные тесты нового UI
Раннер `webui_proto\e2e\run_shards.mjs` (Node, без зависимостей): e2e ui/api/main + `tests\test_host_web_*.py`
(unittest, .venv проекта) + `backend\test_api.py` и `backend\test_parity.py` (pytest, webui_proto\.venv; test_live.py
не гоняется) + `tools\gen_types.py --check`. Состав находится сам: e2e - `playwright test --list` по всем
`e2e\tests\*.spec.ts` (новый main.proxies2 / main.backup.api подхватывается без правки раннера), py - glob
`tests\test_host_web_*.py`.
Это единственная команда тестов проекта (решение пользователя 15.11.2026); старые Tk-тесты (tools\test_shards.py)
устарели, раннер их не трогает и отдельно они не запускаются.

Команды (из `webui_proto\e2e`):
- `node run_shards.mjs` или `--full` - всё; `--affected` - только затронутое с последнего ALL GREEN;
- `--list` - план без запуска; `--only <re>` - фильтр по имени шарда; `--jobs N`; `--no-build` - взять прошлую сборку;
  `--timeout <мин>` - лимит на шард (10); `--ports lo-hi` (или env `V2S_SHARD_PORTS`) - свой пул портов вместо
  8800-8879: первая половина API, вторая UI (`--ports 8781-8789` = API 8781-8784, UI 8785-8788, 4 шарда сразу).
  Пул по умолчанию пересекается с портами сабагентов (8790-8879): `--full` без `--ports` - когда сабагенты не гоняют e2e.
- env `V2S_SHARDS_CACHE=<папка>` - другой каталог манифеста/времён (самопроверки раннера, не трогая `e2e\.cache`).
- Код выхода: 0 ALL GREEN, 1 FAILED, 2 ошибка сборки/плана.

Как устроено:
- Шард = spec-файл; файлы >10 тестов и main.proxies/overview/mods делятся на 2-3 части (через `--test-list`:
  `--shard` Playwright не делит serial-группы, а main.* все serial). Каждый e2e-шард - свой процесс playwright
  со своими серверами (workers 1 внутри): порт API из 8800-8839, UI из 8840-8879 (проверяется, что свободен),
  свой PROTO_DATA_DIR, E2E_OUTPUT_DIR, E2E_JSON (json-отчёт) во временной папке `%TEMP%\v2s_shards_*` (удаляется).
- Frontend собирается один раз в `%TEMP%\v2s_shards_dist` (WEBUI_DIST: его отдаёт и бэкенд, и `vite preview --outDir`).
- Пул: min(шардов, ядер-1, --jobs, свободная RAM/0.6 ГБ); длинные шарды первыми (время прошлых прогонов в
  `e2e\.cache\shards_times.json`). Упавший шард перезапускается один раз в одиночку: прошёл = OK* (падает только
  под нагрузкой; лог прогона под нагрузкой в `e2e\test-results\shards\load_*`), упал = FAIL (лог, отчёт, трейсы в
  `e2e\test-results\shards\<шард>`).
- В конце серверы/браузеры шардов закрыты (дерево процессов), порты пула проверяются на свободу.
- Манифест sha1 файлов `e2e\.cache\shards_manifest.json` пишется только при ALL GREEN без `--only`.

Карта `--affected`. Сравниваются sha1 (не mtime: touch без правки = 0 шардов) файлов frontend\src + конфиги frontend,
backend\*.py, host_web\*.py, tests\test_host_web_*.py, e2e\tests\**, конфиг/раннеры e2e, tools\gen_types.py с манифестом
последнего ALL GREEN. Файл -> шарды (`main.<tab>` = все spec вкладки: main.mods, main.mods2, main.mods.api;
`py.test_host_web_<tab>` = и test_host_web_<tab>2; E2E = все playwright-шарды):
- `frontend\src\main\<tab>\**` -> main.<tab> (localization -> main.settings);
- `backend\main_ui\<tab>.py`, `main_ui\sandbox\<tab>.py` -> main.<tab> + gen_types + pytest.test_parity;
  `app.py` -> main.settings, main.shell, gen_types, test_parity;
- `host_web\<tab>.py` -> py.test_host_web_<tab> + main.<tab> + test_parity; proxies_extra -> proxies; wsl/update -> py backup
  и py wsl/update + main.wsl/main.update; launch -> py.test_host_web_launch; app -> py settings/app + main.settings + main.shell;
- `tests\test_host_web_<x>.py`, `e2e\tests\<spec>.spec.ts` -> только он сам (main.mods.spec -> не main.mods2);
  `backend\test_api.py`/`test_parity.py` -> свой pytest; `tools\gen_types.py` -> gen_types; `e2e\run.mjs` -> ничего;
- `frontend\src\**` вне src\main (окно Цепочек) -> ui.*, api.*;
- E2E: src\main\api.ts, MainApp.tsx, store.ts, tabs.tsx, src\main\shared, src\components, src\lib, main.tsx, index.css,
  frontend package.json/vite.config/index.html/tsconfig, playwright.config.ts, helpers.ts, e2e\package.json; src\gen -> E2E + gen_types;
- всё остальное -> все шарды: main_ui\__init__/ctx/nodes, sandbox\__init__/nodes, backend\server.py, app_window.py, runtime.py,
  mod_client.py, host_web\__init__/nodes, run_shards.mjs.
- Нет изменений -> 0 шардов. Нет манифеста -> полный прогон. Новый файл (spec, тест) - как изменённый, удалённый - тоже.
  Манифест пишется хэшами на момент старта: правки, сделанные во время прогона, попадут в следующий `--affected`.

Грабли и ориентиры (23.11.2026):
- Ориентир `--full`: 92 шарда, 967 тестов, ~11 мин при 8 jobs (включая `api.shared_vless`, `pytest.test_api` 109 тестов).
- `main.proxies.spec.ts:96` может упасть по таймауту 7 с на загруженной машине: PATCH `/api/main/proxies/Proxy-3` отвечает долго, а InlineEdit закрывается после ответа onSave (`NodePanel.tsx:141-171`).
- OK* под нагрузкой (каждый раз разные, проходят в одиночку): `api.chainspeed`, `api.reserve2#2/2`, `api.rsvnode`, `api.systun#2/2`, `main.overview2`, `main.proxies#2/3`, `main.proxies2`, `main.settings2`, `main.modprofiles#2/2`.
- Перезапуск шарда стирает `e2e\test-results\shards\<шард>` - сначала скопировать логи упавшего прогона.

## Живое окно - своя сборка (15.11.2026)
run_shards.mjs собирает фронт в %TEMP%2s_shards_dist, а живое веб-окно (launch.py / app_window) отдаёт `webui_proto/frontend/dist`. После правок фронта, которые должны дойти до пользователя, - `npm run build` в webui_proto/frontend, затем перезапуск веб-окна (app_window); иначе живое окно показывает старый UI (15.11: разделы модов «Профиль»/«Приложения» были видны как старая страница «Открыть окно»).
