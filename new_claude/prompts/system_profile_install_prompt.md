<!--
Шаблон промпта "Установка набора" модального окна "Смена SystemProxy" (SYSTEM_PROFILE_SPEC.md, раздел 8.4).
GUI заменяет плейсхолдеры {{...}} данными SystemProfile (system_profiles.install_values); кнопка копирования
доступна только у SystemProfile с закреплённым узлом (I2). Этот комментарий в промпт не попадает:
GUI берёт текст после строки "---8<---".
-->
---8<---
Установи набор Vendor C (Claude Code CLI, WSL GUI Claude, WSL CLI Claude) для SystemProfile {{SP_LOGICAL}} · {{SP_NAME}} (служебный номер {{SP_ID}}) в vless2socks.

Закреплённый SystemProxy: {{CUR_NODE}}. Все три компонента ходят в сеть только через порт {{CUR_PORT}}.

Работай строго по {{HOWTO_PATH}} (разделы 5-7) и {{PROJECT_DIR}}\SYSTEM_PROFILE_SPEC.md (разделы 3, 5, 7.2, 14, 18) - прочитай их. Ничего не делай "по смыслу" сверх спек.

Данные на момент {{DATE}} (перепроверь по system_profiles.json и instances.json):
- уже установлено: {{INSTALLED}}
- профиль CLI (Windows): {{WIN_PROFILE}}, рабочая папка {{CLI_WORKDIR}}
- домашний каталог GUI и WSL CLI (WSL): {{WSL_HOME}}, Chrome-профиль {{CHROME_PROFILE}}
- ярлыки: {{SHORTCUTS}}

Обязательно:
1. Узел - по служебному названию Proxy-n (`pinned_sid`), не по имени. Перед установкой проверь: узел запущен, на порту {{CUR_PORT}} именно он, выходной IP через порт не пустой и отличается от прямого (замер по разделу 14). Иначе остановись и сообщи.
2. Ставь только мастерами `{{NEW_CLAUDE_DIR}}\add_vendor_c_cli_instance.py`, `add_vendor_c_gui_instance.py`, `add_vendor_c_wslcli_instance.py` с ключом `--profile {{SP_ID}}`; уже установленные компоненты не переставляй. До и после - `leak_check.py --baseline` / повторный замер.
3. До любых изменений покажи мне план (что создастся, где, какие ярлыки и каталоги) и жди моего "да". Сделай бэкап того, что перезаписывается; при ошибке остановись и откати по разделу 6 howToCreate.md.
4. В конце дай отчёт: что установлено (пути), выходной IP каждого компонента через порт {{CUR_PORT}}, бейджи карточки "CLI ✓ GUI ✓ WSL-CLI ✓", что осталось мне (вход `/login` в CLI, вход Google в WSL GUI).

Если ты запущен в профиле {{WIN_PROFILE}} (CLAUDE_CONFIG_DIR этого процесса) - не начинай: скажи, что промпт надо запустить из Claude Code другого профиля.
