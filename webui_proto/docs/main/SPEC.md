# Web UI основного окна - сводная спека (фаза B, 14.11.2026)

Требования по вкладкам: req_overview.md, req_proxies.md, req_mods.md, req_settings_misc.md, реестр IPC req_ipc.md.
Контракт API: API_MAIN.md (каждый агент дописывает свой раздел). Здесь - архитектура каркаса и принятые решения.

## 1. Каркас (готов, не ломать)
**Хост (процесс gui.py)**
- IPC-команда `WEB <json>` (ipc_server.py: COMMANDS_WITH_ARGS, REST_OF_LINE 1, QUIET; mod_host.HOST_IPC_COMMANDS;
  gui.py `_ipc_on_command` -> `host_web.handle(app, raw)`). Это ЕДИНСТВЕННАЯ правка gui.py; в gui.py больше ничего не
  менять - нужные хуки делать в host_web (обёртки методов app при первом вызове, свои буферы).
- Пакет `host_web/` (корень репо): `__init__.py` - `@op("<tab>.<name>", tk=True, danger=False)`, `handle`, `call`,
  `WebError(text, code)`, токен `runtime/web_token` для danger-операций. Модуль на вкладку: `nodes.py` (общие узлы,
  готов), `app.py`, `overview.py`, `proxies.py`, `mods.py`, `settings.py`, `backup.py`, `wsl.py`, `update.py`.
- Обработчик: `fn(app, args) -> dict`; по умолчанию на Tk-потоке. Отказ - `raise WebError("русский текст", code)`;
  коды: `not_found`, `bad_args`, `reserved`, `pinned`, `busy`, свои. Секретов (ссылок, ключей, паролей) в ответах
  нет, кроме явно секретных операций (`proxies.secret`, `proxies.export_conf`).
- Живой режим требует перезапуска хоста (новая команда WEB). Старый хост отвечает UNKNOWN -> бэкенд 501
  "нужен перезапуск vless2socks". Перезапуск - только по команде пользователя.

**Бэкенд (webui_proto/backend)**
- Пакет `main_ui/`: `ctx.py` (`ctx.call(op, **args)`, `ctx.try_call`, `ctx.poller(every)` для SSE, `ctx.emit`,
  IpcHost/SandboxHost), `__init__.py` (роутер `/api/main`, `/meta`, `/events`, `/sandbox/reset`), `nodes.py` (готов).
  Вкладка: `main_ui/<tab>.py` с `router = APIRouter()` (пути относительно /api/main) - подключается автоматически.
- Песочница: `main_ui/sandbox/<tab>.py` - `seed()`/`SEED` (state["<tab>"]) и `@sb_op` с ТЕМИ ЖЕ именами операций и
  формами ответа, что host_web. Общие демо-узлы `state["nodes"]` (sandbox/nodes.py). Без сети, файлов пользователя,
  процессов. Ответы песочницы помечены `mock: true`.
- Ошибки: unknown_op 501, bad_args 422, token 403, not_found 404, host_down 503, остальное 409 `{detail}`.

**Фронтенд (webui_proto/frontend)**
- `/main` (или `?app=main`) -> `src/main/MainApp.tsx` (оболочка: шапка, левая навигация, вкладка). `/` - окно Цепочек.
- Маршрут = hash: `#/<tab>/<sub...>` (`useShell().go(tab, ...sub)`).
- Вкладка: `src/main/<tab>/index.tsx` (default export) + свои файлы в этой папке. `src/main/api.ts`: `mget/mpost/
  mput/mpatch/mdel` (префикс /api/main), `useMainEvent(name, fn)` (общий EventSource /api/main/events), `errText`.
- Компоненты UI: `@/components/ui/*` (shadcn: button, badge, dialog, dropdown-menu, context-menu, popover, switch,
  input, tooltip `Tip`, command), `@/components/ErrorBoundary`, toast из `sonner`, TanStack Query (ключи
  `["main", "<tab>", ...]`). Тексты по-русски в коде вкладки. Стиль - как у Цепочек (тёмная/светлая тема).
- Шапка: `src/main/shared/HeaderBar.tsx` - владелец агент settings.

**e2e**: проект `main` (playwright) - против sandbox-бэкенда, файлы `e2e/tests/main.<tab>.spec.ts`. Для
параллельной работы у агента свои порт и сборка: `E2E_API_PORT=<порт>`, `WEBUI_DIST=<папка сборки>`
(`npx vite build --outDir <папка>` в frontend). `node run.mjs --project main --grep <tab>`.

## 2. Решения по неясностям (по умолчанию, пользователь может поменять)
1. Все правки живых данных - через хост (WEB), включая settings.json (гонки записи; Tk не перечитывает файл).
   Бэкенд сам читает файлы только для чтения (ip_history.json, списки бэкапов, манифесты модов).
2. Вид Обзора (режим, фильтр, вкладки групп) - свои ключи веба `webui_main.overview.*` в settings.json через хост;
   `sort_default` - общий с Tk. Строки Обзора считает хост (одна логика с Tk), веб получает готовые rows.
3. Опрос статусов - лёгкая `nodes.states` раз в 1 с (SSE `nodes.states`, готово); тяжёлое состояние - по `rev`.
4. Прокси: вместо страниц по 10 - список-сайдбар с поиском + панель узла. Валидация host/port строже Tk.
   Секретные поля - маска, раскрытие явным действием отдельным запросом, пустое поле = "оставить как есть".
   Удаление - строгая логика (как NODE_DELETE / delete_proxies_flow с WorkSpace). Классический Bridge-диалог не
   делать, только перенос On-Bridge и OnBridge-диалог. vmess/trojan/ss - "не поддерживается".
5. Моды: клик по моду - страница мода с кнопкой "Открыть окно" (MOD_OPEN через хост); Цепочки - встроенный
   раздел `#/mods/chains` (существующий App). Перезапуска/вкл-выкл модов нет, только статус.
6. Подтверждения: "Остановить все" - с вопросом; заводской сброс - ввод DELETE; выход из приложения, восстановление
   бэкапа, обновление - подтверждение + danger-операция с токеном.
7. Пароль бэкапа наружу не отдаётся (has_password + отпечаток), только задать новый.
8. WSL: "Снять изоляцию" с чекбоксом "полная очистка". Тексты WSL - русские строки как в Tk.
9. Статус-бара нет (в Tk он не работает) - тосты. Раскладки окна Ctrl+1..5 - не переносим (адаптивная вёрстка).
10. Файловые диалоги - поле пути + загрузка файла (upload), без pywebview-диалогов в v1.
11. Тексты SPA - русские (как Цепочки); вкладка Локализация меняет язык приложения (хост).
12. Трей остаётся у Tk-хоста; в вебе - настройки трея и его действия.
13. `POST /api/main` (Цепочки -> показать главное окно) остаётся как есть; новые пути - только с подпутями.
14. Запуск веб-вида из Tk (14.11.2026, фаза D): вторая и последняя правка gui.py - кнопка "🌐 Новый интерфейс" в шапке
    и пункт трея; вся логика в `host_web/launch.py` (`open_main_webui(app)`: frozen `<exe> --webui main`, dev
    `pythonw app_window.py --app main --mode live`), тест `tests/test_host_web_launch.py`. SSE: один фоновый поток
    поллеров на все потоки /events (main_ui/__init__.py `_poll_loop`), рассылка через ctx.emit.
15. Новый вид по умолчанию (решение пользователя 15.11.2026: "по умолчанию открываются только новые версии компонентов
    vless2socks, включая все моды"). settings.json `webui_default` (bool, нет ключа = True; settings_manager
    DEFAULT_SETTINGS; галочка Tk "Открывать новый интерфейс по умолчанию" под "Запускать в трее").
    `host_web/launch.py`: `wants_web()`, `open_main_webui(app, route=None)` -> argv `+ ["--route", route]`
    (frozen `<exe> --webui main --route X` - main.run_webui передаёт `route=` в app_window.run, если тот его принимает;
    dev `app_window.py --app main --mode live --route X`), `mod_route(id, focus)` = `mods/<id>[/<focus>]` (focus
    URL-quoted), `open_view(app, route, show_tk)` - развилка web/Tk. Маршруты: `overview`, `mods/profiles`,
    `mods/apps/<sys>`, `mods/chains/<cid>`. app_window: окно main уже открыто -> маршрут ему (SSE navigate), выход.
    При True (gui.py): старт хоста - Tk не показывается, веб-окно через 1 с (`WEBUI_START_MS`), при
    `start_minimized_tray` - только трей; трей "Показать окно"/двойной клик, IPC SHOW (= второй запуск exe) ->
    `_show_main_view` -> веб; `open_mod` (вкладка/кнопка мода в Tk, трей "Моды", "▶ Запустить" в Обзоре),
    `open_apps_mod(sys)`, `open_chains_mod(cid)` (бейджи, меню, OnBridge "Дополнительно") -> веб на `mods/...` +
    мод в фоне (`_start_service_mod` -> ensure_running `--background`); автозапуск пульта профилей
    (`profiles_console_autostart`) -> мод в фоне + отдельное окно Пульта профилей (см. ниже). При False - всё как раньше.
    Всегда Tk: `_do_show` (веб "Старый вид" = op `app.show`, NODE_SHOW / NODE_BRIDGE_SETUP), пункт трея
    "🖥 Старый вид (Tk)" (`_show_tk_from_tray`), op `mods.open` -> `app.show_mod_tk(id, focus)` (всем модам
    `SHOW_TK`: SHOW мода = его вид по умолчанию - у Цепочек собственный веб, у Профиля и Приложений веб-раздел
    `mods/<id>` основного окна, show_default; пункт трея мода "🖥 Старый вид (Tk)"). Тест `tests/test_host_web_launch.py` (GuiBranchTests).
    **Пульт профилей - отдельное окно** (15.11.2026, "меню профилей в отдельном окне на веб вью"): мод "profiles"
    открывается не в оболочке main, а своим компактным окном `app_window --app profiles` (страница `/profiles`,
    600x940, свой заголовок "Пульт профилей - vless2socks" и мьютекс; сервер общий - окно цепляется к нашему на 8765
    или поднимает его). launch: `command(app="main"|"profiles")` (`--route` только у main), `open_profiles_webui(app)`,
    `window_app(mod_id)` / `open_mod_view` (frozen `<exe> --webui profiles`, main.py WEBUI_TABS). Пути: gui `open_mod
    ("profiles")` (трей "Моды → Профиль", "▶ Запустить", "Открыть", `open_profiles_console`) и автозапуск
    (`profiles_console_autostart`) при webui_default -> `open_mod_window("profiles")` = окно + мод в фоне; SHOW мода /
    "Показать пульт" -> `show_default` -> `open_profiles_webui`; веб ⚙ -> `POST /api/main/mods/profiles/window`
    (op `mods.window`). Остальные моды - как выше (оболочка main).
    **Крестик сворачивает в трей** (16.11.2026, "при нажатии на крестик перестаёт передавать информацию в пульт
    профилей"): X / Alt+F4 / "Закрыть окно" на панели задач (FormClosing, CloseReason.UserClosing) у всех веб-окон
    (main, profiles, chains) только ПРЯЧЕТ окно (`app_window._on_form_closing`, лог "window hidden to tray") -
    процесс и его сервер на 8765 живут, остальные окна и SSE не теряют данные. Показ: второй запуск (трей "Показать
    окно", SHOW мода, `--route`) -> `_focus_existing`: скрытая форма не восстанавливается снаружи, а ставится
    именованное событие `Local\vless2socks-webui-<app>-show` (+ AllowSetForegroundWindow); процесс окна
    (`_tray_events`) показывает его только если страница уже грузилась (`state["shown"]`), маршрут main - как раньше
    POST navigate. Настоящий выход: gui `_exit` (трей "Выход", op `app.exit`) -> `host_web.launch.quit_webui()` ставит
    `...-<app>-quit` всем трём окнам -> `win.destroy()` без отмены. Выключение/выход из Windows (WindowsShutDown) и
    WM_CLOSE извне (TaskManagerClosing) закрывают окно как раньше. Для проверок: `V2S_WEBUI_INSTANCE=<tag>` (свои
    мьютекс/события/заголовок), `V2S_WEBUI_OFFSCREEN=1` (окно за экраном, без фокуса). Тесты
    `tests/test_host_web_window.py` (TrayTest), `tests/test_host_web_launch.py` (QuitWebuiTests).
    **В трее WebView2 скрыт** (19.11.2026, CPU): `Form.Hide()` не доходит до WebView2 (WinForms зовёт OnVisibleChanged
    дочернего элемента, только пока тот Visible), `CoreWebView2Controller.IsVisible` оставался True - страница не
    получала `visibilityState 'hidden'`, окно в трее ело ~2.3% CPU и 6 МБ/с I/O (замер 19.11.2026). Теперь
    `app_window.web_visible(wv, visible)`: ставит `wv.Visible`, запасной путь - прямая запись `IsVisible` контроллера
    через `_controller(wv)` (закрытое поле `_coreWebView2Controller`, SDK 1.0.3856.49; нет поля -> None, без падения).
    `_on_form_closing` ставит `state["tray"]` и скрывает WebView2 ДО `Hide()`; `_on_visible_changed` (VisibleChanged
    формы) возвращает видимость при любом показе (`_bring_up`, show() pywebview, ShowWindow извне) и будит surface
    watch; `_bring_up` ставит видимость до `Show()` (без белого кадра); `_hook` скрывает пересозданный контроллер,
    если окно в трее. Старт `hidden=True` (Show+Hide до загрузки) и свёрнутое окно не затрагиваются. Окно Цепочки -
    тот же код. Фронт по `hidden` останавливает анимации и опросы (`frontend/src/lib/visibility.ts`, `lib/motion.ts`).
    Расхождение (не менялось): внешний WM_CLOSE (TaskManagerClosing) закрывает окно, а docstring `close_action`
    обещает прятать. Эффект в бою не подтверждён - окно после правки не перезапускалось; проверить CPU окна в трее
    после перезапуска. Тест `tests/test_host_web_tray_visibility.py` (WebVisibleTest, TrayHideShowTest).
16. Цепочки и Приложения, 18-23.11.2026 (суть - req_mods.md раздел 10, ключи settings - api_settings.md раздел "Цепочки и
    Приложения: ключи settings.json вне /options"). **Резервный узел 2** - вторая служебная резервная цепочка (`"@reserve2"`,
    `reserve_node: 2`, settings `reserve2 {enabled, default_all}`, в ⚙ сразу после «Резервного узла», только при
    `parallel_nodes`); на одно звено через «＋ резерв» - до двух резервов `"@reserve"` + `"@reserve2"`. **Донор прокси
    вне очереди** (settings `donor_nodes`, по умолчанию вкл): Главному узлу и Р1/Р2 при мёртвом >= 6 с уровне -
    чужой живой прокси последним членом лестницы, только в памяти мода; снятие через 60 с работы своего, плохой донор -
    в сторону на 120 с. **Общие VLESS-прокси Главного и Резервных узлов** (23.11.2026, settings `main_reserve_shared_vless`,
    по умолчанию вкл): Главный и Р1/Р2 могут занимать одни и те же VLESS-прокси (`bridge_holders`/`BridgeClaims`/fallback-донор),
    стремятся к рабочим VLESS и при получении донорского VLESS или смене на сабцепочку постепенно (по одному, с паузой
    15 с и только после подтверждённого e2e до конечной точки + 10 с) сходятся на один рабочий прокси; после 15 с
    устойчивой работы цепочки Р1/Р2 отправляют сигнал донорам и сабцепочкам (`reserve_stable_signal`, снимают bad-метки,
    сбрасывают backoff и будят переподбор), чтобы получить реальный рабочий VLESS. Обычные цепочки и не-VLESS остаются
    строго эксклюзивными. Контракты - docs/RESERVE2_DONOR_CONTRACT.md и docs/SHARED_VLESS_MAIN_RESERVE_CONTRACT.md, API -
    webui_proto/API.md, testid - frontend/TESTIDS.md; ⚙ ряда модов - api_mods.md. **Блок Watcher** (пауза / стоп-лист):
    держанный узел на время блока вне пула авто-подбора цепочек, 🔒 / ручное звено держит свой узел (req_mods.md 10.3).
    **Приложения**: settings `apps_chain_clone` (по умолчанию выкл - приложение подключается к цепочке без дубля), ⚙ раздела -
    модальное окно (api_mod_apps.md).
