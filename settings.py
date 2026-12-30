"""Настройки в settings.json. Они лежат рядом с exe: в папке dist."""

import json
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    FOLDER = Path(sys.executable).parent
else:
    FOLDER = Path(__file__).parent / "dist"
FILE = FOLDER / "settings.json"


class SettingsError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def read():
    try:
        settings = json.loads(FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        settings = None
    if not isinstance(settings, dict):
        raise SettingsError("Не могу прочитать settings.json. Исправьте файл или удалите его.")
    return settings


def save(**changes):
    settings = {**read(), **changes}
    try:
        FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        raise SettingsError("Не удалось сохранить settings.json.")
