<!--
Шаблон промпта "Билдер установки окружения" карточки SystemProfile (мод "Профили").
GUI заменяет плейсхолдеры {{...}} данными SystemProfile и выбранными компонентами
(Claude-Win, Claude-Gui-wsl, Claude-Cli-wsl, agy, Chrome) через system_profiles.env_install_values.
Этот комментарий в промпт не попадает: GUI берёт текст после строки "---8<---".
-->
---8<---
Установи выбранное окружение ({{COMPONENTS_LIST}}) для SystemProfile {{SP_LOGICAL}} · {{SP_NAME}} (служебный номер {{SP_ID}}) в {{HOST_NAME}}.

{{PROXY_BLOCK}}

{{SPECS_BLOCK}}

Данные на момент {{DATE}} (перепроверь по system_profiles.json и instances.json):
- служебный номер: {{SP_ID}}, логический номер: {{SP_LOGICAL}}, имя: {{SP_NAME}}
- уже установлено / активно: {{INSTALLED}}
- выбрано к установке: {{COMPONENTS_LIST}}
{{PATHS_BLOCK}}

Обязательно:
1. {{PROXY_CHECK_STEP}}
2. {{INSTALL_STEPS}}
3. До любых изменений покажи мне план (что создастся и изменится, пути, ярлыки, каталоги) и жди моего "да". Сделай бэкап того, что перезаписывается; при любой ошибке остановись и откати изменения.
4. {{REPORT_STEP}}

Если ты запущен в профиле {{WIN_PROFILE}} (CLAUDE_CONFIG_DIR этого процесса) - не начинай: скажи, что промпт надо запустить из Claude Code другого профиля.
