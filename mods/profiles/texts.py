"""Texts of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 9).

t(key, **kw): the mod's own strings (TEXTS below, ru / en) first, then the host's i18n.TRANSLATIONS (the sp_* /
tails_* / sid_* keys stay in the host's i18n.py - the mod reads them). The language is the app's (settings.json
"language"), not a process-wide setting: the mod is a process of its own.
"""

from __future__ import annotations

from typing import Any, Callable, Optional

LANGS = ("ru", "en")

try:
    from host_api import HOST_NAME as _HOST_NAME
except Exception:
    _HOST_NAME = "vless2socks"

TEXTS: dict[str, dict[str, str]] = {
    "ru": {
        "tag_attach": "🧩 Прикрепить к SystemProfile…",
        "node_menu_title": "🧩 SystemProxy :{port}",
        "node_menu_open_console": "🧩 Показать в пульте",
        "err_host_down": f"{_HOST_NAME} не запущен - список узлов недоступен",
        "err_title": "Пульт профилей",
        "bulk_wsl_gui": "⬆ GUI_WSL",
        "bulk_delete": "🗑",
        "settings_menu": "⚙",
        "settings_tails": "🧹 Хвосты удалённых профилей…",
        "check_ip_started": "Check IP запущен (узел :{port})",
        "services_restarted": "Перезапущено: {which}",
        "backup_restored": "Восстановлен бэкап - данные профилей перечитаны",
        "no_such_node": "нет узла на порту :{port}",
        "wsl_via_host": f"WSL перезапускается в {_HOST_NAME}…",
    },
    "en": {
        "tag_attach": "🧩 Pin to a SystemProfile…",
        "node_menu_title": "🧩 SystemProxy :{port}",
        "node_menu_open_console": "🧩 Show in the console",
        "err_host_down": f"{_HOST_NAME} is not running - no node list",
        "err_title": "Profiles console",
        "bulk_wsl_gui": "⬆ GUI_WSL",
        "bulk_delete": "🗑",
        "settings_menu": "⚙",
        "settings_tails": "🧹 Tails of deleted profiles…",
        "check_ip_started": "Check IP started (node :{port})",
        "services_restarted": "Restarted: {which}",
        "backup_restored": "Backup restored - profile data re-read",
        "no_such_node": "no node on port :{port}",
        "wsl_via_host": f"WSL is being restarted by {_HOST_NAME}…",
    },
}


def settings_language(get: Optional[Callable[..., Any]] = None) -> str:
    """The app's language (settings.json "language", as i18n.load_language_preference); en when unknown."""
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    try:
        lang = get("language", "en")
    except Exception:
        lang = "en"
    return lang if lang in LANGS else "en"


def tr(key: str, lang: str, **kwargs: Any) -> str:
    """Text of key in lang: the mod's own, then the host's i18n; en when missing in lang; the key itself last."""
    lang = lang if lang in LANGS else "en"
    val = TEXTS.get(lang, {}).get(key)
    if val is None:
        import i18n
        val = i18n.TRANSLATIONS.get(lang, {}).get(key)
        if val is None:
            val = TEXTS["en"].get(key) or i18n.TRANSLATIONS["en"].get(key, key)
    if kwargs:
        try:
            return val.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return val
    return val


def t(key: str, **kwargs: Any) -> str:
    """tr() in the app's language now."""
    return tr(key, settings_language(), **kwargs)


def has(key: str, lang: str = "en") -> bool:
    """The key exists (mod texts or host i18n) in lang."""
    if key in TEXTS.get(lang, {}):
        return True
    import i18n
    return key in i18n.TRANSLATIONS.get(lang, {})
