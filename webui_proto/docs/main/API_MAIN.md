# API основного окна (/api/main/...)

Каркас и правила - SPEC.md. Каждый агент вкладки пишет СВОЙ файл docs/main/api_<tab>.md (основной агент сводит сюда): эндпоинты (метод, путь, тело,
ответ), операции хоста `WEB` (op, args, ответ, danger), события SSE. Разделы не править чужие.

## Общее (готово)
| Метод | Путь | Ответ |
|---|---|---|
| GET | /api/main/meta | `{mode, sandbox, host_up, tabs}` |
| GET | /api/main/events | SSE: `host {up}`, `nodes.states {states:[...]}`, `nodes.changed {reason}` + события вкладок |
| POST | /api/main/sandbox/reset | только песочница |
| POST | /api/main/navigate | `{route}` (хэш-маршрут без `#/`: `mods/profiles`, `mods/apps/discord`, `mods/chains/chain-8`, `overview`; `#/...`, `/main#/...` и %-кодирование тоже) или `{tab, sub:[...]}` -> SSE `navigate {tab, sub}` во все открытые оболочки; ответ `{ok, tab, sub, route, shells}` (shells=0 - оболочек нет). 422: пустой маршрут, неизвестная вкладка (overview/proxies/mods/settings/backup/wsl/localization/update), >6 сегментов, сегмент >200. main_ui/app.py. Вызывает `app_window --app main --route <r>` второго запуска (15.11.2026) |
| GET | /api/main/nodes | `{nodes:[NODE]}` (op `nodes.list`; NODE = gui._node_dict, без секретов) |
| GET | /api/main/nodes/states | `{states:[{sid,running,healthy,transitioning,ip,flag,country}]}` (op `nodes.states`) |
| POST | /api/main/nodes/{sid}/start, /stop, /restart | `{node}`; 409 code reserved |
| POST | /api/main/nodes/delete | `{sids}` -> `{deleted, refused:[{sid,reason}]}` |

## Обзор
Полный контракт: [api_overview.md](api_overview.md) (overview.*, groups.*, watcher.*, SSE overview.changed).

## Прокси
Полный контракт: [api_proxies.md](api_proxies.md) (proxies.*, секреты только /secret и export_conf; коды pinned/no_url/locked в ApiError.code).

## Моды
Полный контракт: [api_mods.md](api_mods.md).
Веб-разделы модов (#/mods/<id>, вместо страницы «Открыть окно»): «Цепочки» - окно цепочек (/api/..., API.md);
«Профиль» - [api_mod_profiles.md](api_mod_profiles.md) (/api/main/mod/profiles/..., live через порт мода 10198 `WEB <json>`);
«Приложения» - [api_mod_apps.md](api_mod_apps.md) (/api/main/mod/apps/..., settings "apps" правит бэкенд + REFRESH, состояние TUN/Watcher через порт мода 10197 `WEB <json>`).
Эти роутеры (main_ui/mod_profiles.py, mod_apps.py) ходят в моды, не в host_web ops - в test_parity они вне сверки хост/песочница.

## Настройки, Локализация, шапка, трей
Полный контракт: [api_settings.md](api_settings.md) (app.*, settings.*, localization.*, tray.*).

## Бэкап, WSL-изоляция, Обновление
Полный контракт: [api_backup.md](api_backup.md) (backup.*, wsl.*, update.*; сброс песочницы по вкладке: POST /backup|wsl|update/sandbox {reset:true}).

## Общее для e2e
Проект `main` в playwright.config.ts по-прежнему `workers: 1`: при обычном `run.mjs --project main` все spec ходят в ОДИН
sandbox-сервер, а spec сбрасывают общую песочницу (`/api/main/sandbox/reset`) - параллельные воркеры мешали бы друг другу.
Параллельность даёт раннер процессами: `node run_shards.mjs [--affected | --only <re>]` (WORKFLOW.md, "Шардированные тесты
нового UI"): каждый spec-файл (крупный - его часть по `--test-list`) - отдельный playwright (`--workers=1`, `E2E_WORKERS=1`)
со своими серверами на своей паре портов (пул 8800-8839 / 8840-8879 или `--ports`), своей песочницей (`PROTO_DATA_DIR`),
`E2E_OUTPUT_DIR`, `E2E_JSON` и общей сборкой `WEBUI_DIST`. Поэтому spec не должен зависеть от других spec-файлов, а
части крупного spec - от тестов из другой части (части идут в разных процессах; serial-группа рвётся по границе части).
Новый `tests\main.<tab>*.spec.ts` подхватывается раннером сам (`playwright test --list`).
