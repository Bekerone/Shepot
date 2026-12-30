"""Команды без параметров и прозвища для них."""

import re

import settings
import sounds

# Команда и пояснение для окна.
COMMANDS = {
    "пауза": "Остановить или включить музыку",
    "следующий трек": "Следующая песня",
    "предыдущий трек": "Предыдущая песня",
    "микрофон": "Микрофон в Discord: переключить",
    "выключи микрофон": "Микрофон в Discord: выключить",
    "включи микрофон": "Микрофон в Discord: включить",
    "наушники": "Звук и микрофон в Discord: переключить",
    "выключи наушники": "Звук и микрофон в Discord: выключить",
    "включи наушники": "Звук и микрофон в Discord: включить",
    "включи режим лежебоки": "Открывать всё на первом мониторе",
    "выключи режим лежебоки": "Снова открывать на обычных мониторах",
    "отмена": "Вернуть всё, как было до последней команды",
}
DEFAULT_NICKNAMES = {"наушники": "мут"}  # действуют, пока пользователь не впишет своё
# Названия, которые сравниваем на слух, если модель слышит их неточно.
BY_SOUND = ()
# Слова «лежебока» в словаре модели нет, она слышит «ли же боку», «же баки», «лишь баке».
# Поэтому сравниваем фразу без пробелов и мягких знаков. Без «выключи» считаем, что режим включают.
LAZY = re.compile("(включ|выключ|выкач|отключ)?(?:ит?|а)?(режим)?и?(л[еи])?[жш][еи]?б[оау]л?к[аиеу]")
PREFIX = "command:"  # отличает прозвища команд от прозвищ игр в settings.json
MIN_SCORE = 0.8      # строже, чем у игр: команда не должна сработать от случайной фразы
MIN_SOUNDS = 3


class CommandNameError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def saved_nicknames():
    """Поля прозвищ, как их видит пользователь: {команда: прозвища через запятую}."""
    saved = settings.read().get("nicknames")
    saved = saved if isinstance(saved, dict) else {}
    return {command: saved.get(PREFIX + command, DEFAULT_NICKNAMES.get(command, "")) for command in COMMANDS}


def nicknames():
    """Прозвища команд: [(прозвище, команда)]."""
    return [(name.strip(), command) for command, names in saved_nicknames().items()
            for name in names.split(",") if name.strip()]


def list_commands():
    """Команды для окна."""
    saved = saved_nicknames()
    return [{"id": PREFIX + command, "title": command.capitalize(), "sound": text,
             "nickname": saved[command]} for command, text in COMMANDS.items()]


def check_nickname(command, nickname):
    """Не даёт задать прозвище, которое будет путаться с другими командами."""
    for name in filter(None, (part.strip().lower() for part in nickname.split(","))):
        if len(sounds.sound_key(name)) < MIN_SOUNDS:
            raise CommandNameError("Слишком короткое прозвище, оно будет срабатывать случайно.")
        if name.split()[0] in ("запусти", "громкость"):
            raise CommandNameError(f"Прозвище не может начинаться со слова «{name.split()[0]}».")
        taken = [(other, other) for other in COMMANDS] + nicknames()
        for other, owner in taken:
            if owner != command and sounds.similarity(name, other) >= MIN_SCORE:
                raise CommandNameError(f"«{name}» слишком похоже на «{other}».")


def find(phrase):
    """Команда, чьё прозвище прозвучало, или None."""
    if phrase in COMMANDS:
        return phrase
    lazy = LAZY.fullmatch(re.sub("[ ь]", "", phrase))
    if lazy and any(lazy.groups()):
        return "включи режим лежебоки" if lazy[1] in (None, "включ") else "выключи режим лежебоки"
    names = nicknames() + [(command, command) for command in BY_SOUND]
    ranked = [(sounds.similarity(phrase, name), command) for name, command in names]
    score, command = max(ranked, default=(0, None))
    return command if score >= MIN_SCORE else None
