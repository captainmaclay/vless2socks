# Мод "Приложения" (apps) - общий бриф для сабагентов (06.11.2026)

Репо `C:\proj\vless2socks` (то же, что `C:\myFiles\vless2socks` - junction), ветка `feature/apps-mod`. Python для
тестов - `.venv\Scripts\python.exe -X utf8 -m unittest tests.<модуль>` (у системного Python нет `cryptography`).
Контракт модов - `MODS_CONTRACT.md` (прочитать: Layout, manifest, Stage 3, Stage 4). Образец мода - `mods/profiles`.

## Задача пользователя (кратко)
Вкладка "Моды" -> мод "Приложения": туда переезжает существующий "TUN для приложений" (`vless2socks/app_tun.py`:
один mihomo через TUN, правила PROCESS-NAME -> локальный SOCKS прокси vless2socks). Нужно:
- Логический инстанс ("Приложение1", пользовательское имя) содержит несколько .exe; у каждого .exe своя логическая
  группа прокси со СЛУЖЕБНЫМ именем `<stem><N>` ("discord1", неизменное, номер по счётчику stem +1, не переиспользуется)
  и ПОЛЬЗОВАТЕЛЬСКИМ именем ("Discord"). Связи - по служебным именам, показ везде - по пользовательским.
- В группу добавляются подгруппы по типу прокси (vless, wireguard, amneziawg, socks5, openvpn): `discord1.vless`;
  в подгруппу выбираются прокси этого типа (по служебному имени прокси cfg "sid" = `Proxy-N`).
- Несколько прокси в группе: резерв по порядку (mihomo fallback) - подгруппы по порядку, прокси в них по порядку.
- Флаг автоподъёма - на инстансе. Общий Watcher - кнопка-переключатель (нажата/отжата): нажат - TUN поднят для
  инстансов с флагом и переподнимается сам; отжат - TUN выключен.
- UAC: один раз ставится задача планировщика с наивысшими правами (`app_tun.install_task()`), дальше без окон UAC.
- Настройки - в settings.json ключ "apps" (попадают в .hbak бэкап и восстановление сами).
- Обзор vless2socks: группы приложений видны как категория "📦 Приложения", в контекстном меню карточки прокси -
  подменю "Приложения ›", где видно, к какому приложению относится прокси.
- Старое поле "TUN для приложений" во вкладке прокси и его подменю в обзоре убираются; их списки программ
  переносятся в мод (миграция).

## Готово (не менять без согласования с основным агентом)
- `apps_model.py` (корень, без tkinter): схема "apps", normalize/load/save, add_instance/add_app/add_sub/set_proxies/
  remove_*/move, next_sys (нумерация), memberships(data) -> {sid: [Membership]}, member_sids, subgroups(data),
  rules(data, nodes) -> [GroupRule(group, apps, ports, sids, label)], needed_sids, signature, duplicate_exes,
  migrate_legacy(data, cfgs), proto_of_url, PROTOS/PROTO_IDS/proto_title, CATEGORY_ID "sys:apps".
- `vless2socks/app_tun.py`: AppRule(apps, port=0, host, label, ports=[...], group="") - несколько портов = группа
  fallback "app-<group>"; AppTunManager(use_task=True) - запуск через задачу (статус в secure_dir(), config/stop в
  request_dir()), AppTunManager() - прежний UAC-режим; task_state() -> "ok"|"outdated"|"missing"; install_task(),
  uninstall_task() (UAC один раз); traffic_report(port, name="app-discord1").

## Общие правила
- Не коммитить, не пушить. Не запускать рабочую программу vless2socks и не трогать её процессы, порты 10197-10199,
  её settings.json/instances.json (тесты изолируют данные через `tests/__init__.py`). Не поднимать настоящий TUN,
  не вызывать UAC (install_task / ShellExecuteW runas) - только моки.
- Править только свои файлы (список в задаче). Нужна правка чужого файла - написать предложение в отчёте.
- GUI-проверки в фоне (скилл gui-background-tests): окна Tk в тестах - withdraw / alpha 0, без фокуса, без SendKeys,
  модальные окна в тестах не показывать (строить и проверять без grab/wait_window), скриншоты - `tools/ui_shot.py`
  или рендером окна, никогда снимком экрана.
- Тексты UI и комментарии по-русски, прямые кавычки "", дефис -, без ёлочек и длинных тире (в коде можно «» только
  если так уже принято в окружающих строках). Код - английские идентификаторы, стиль соседних файлов.
- Окончания строк: рабочая копия с CRLF (autocrlf) - писать файлы в текстовом режиме, не смешивать.

## Межпакетные договорённости (интерфейсы)
- Мод: id "apps", папка `mods/apps`, порт управления 10197 (env `V2S_MOD_PORT_APPS`), manifest api 2,
  "service": true, иконка "📦", имя {"ru": "Приложения", "en": "Applications"}.
- Протокол порта мода: PING, SHOW, VERSION, QUIT, REFRESH, EVENT <name> <json> (backup_restored), и новое
  `FOCUS <app_sys>` - показать окно и прокрутить/подсветить приложение (хост шлёт после open_mod).
- NODE (host NODE_LIST) получает поля: "proto" (apps_model.proto_of_url(cfg url)), "groups" (id групп прокси),
  "workspaces" (id WorkSpace, в которые прокси входит по workspaces.py). Мод фильтрует по ним.
- Мод после сохранения "apps" шлёт хосту IPC `REFRESH` (хост перерисовывает обзор).
- В моде единственный вызов подъёма TUN - `self.tun.start(` внутри `Watcher.step` в `mods/apps/apps_watcher.py`, и
  только когда `data["watcher"]` истина (тест изоляции C проверяет это).
- Модули мода - с префиксом `apps_` (в exe все модули модов в одном пространстве имён).
