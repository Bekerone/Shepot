"""Что можно запустить: список игр Steam и программ, прозвища и поиск по услышанному."""

import os
import re
import winreg
from pathlib import Path

import commands
import programs
import settings
import sites
import sounds
import undo

MONITOR = re.compile(r"\bна (перв|втор|трет)\w*(?: (?:монитор|экран)\w*)?")
SERVICE = re.compile("Steamworks|Proton|Steam Linux Runtime|SteamVR")
MIN_SCORE = 0.76    # с этого сходства запускаем
MAYBE_SCORE = 0.66  # с этого только подсказываем, на что похоже
MIN_GAP = 0.04      # если две игры почти одинаково похожи, просим уточнить
PART_PENALTY = 0.05  # за неполное название: начало вместо названия целиком


class GameError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def installed():
    """Возвращает {номер: название} установленных игр изо всех библиотек Steam."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            steam = Path(winreg.QueryValueEx(key, "SteamPath")[0])
        libraries = (steam / "steamapps/libraryfolders.vdf").read_text(encoding="utf-8")
    except OSError:
        raise GameError("Steam не найден.")
    games = {}
    for folder in re.findall(r'"path"\s+"([^"]+)"', libraries):
        for manifest in Path(folder.replace("\\\\", "\\"), "steamapps").glob("appmanifest_*.acf"):
            try:
                text = manifest.read_text(encoding="utf-8")
            except OSError:
                continue
            fields = dict(re.findall(r'"(appid|name|StateFlags)"\s+"([^"]*)"', text))
            is_installed = int(fields.get("StateFlags") or 0) & 4
            if is_installed and fields.get("name") and not SERVICE.search(fields["name"]):
                games[fields["appid"]] = fields["name"]
    return games


def nicknames():
    saved = settings.read().get("nicknames")
    return saved if isinstance(saved, dict) else {}


def list_games():
    """Игры Steam для окна: название, русское звучание и прозвище."""
    saved = nicknames()
    return [
        {"id": number, "title": title, "nickname": saved.get(number, ""), "sound": sounds.show(title)}
        for number, title in sorted(installed().items(), key=lambda game: game[1].lower())
    ]


def list_launchable(source):
    """Программы или сайты для окна: то же самое, а ещё монитор и можно ли убрать из списка."""
    saved = nicknames()
    return [
        {"id": name, "title": name, "nickname": saved.get(name, ""),
         "sound": words[0] if words else sounds.show(name),
         "monitor": programs.default_monitor(name), "custom": name not in source.BUILT_IN}
        for name, words in source.words().items()
    ]


def set_nickname(number, nickname):
    """Сохраняет прозвище, пустая строка его удаляет. Можно несколько через запятую."""
    saved = nicknames()
    saved.pop(number, None)
    if number.startswith(commands.PREFIX):
        saved[number] = ""  # иначе вернулось бы прозвище по умолчанию
    nickname = nickname.strip().lower()
    if nickname:
        if not sounds.sound_key(nickname):
            raise GameError("Прозвище нужно написать русскими буквами.")
        saved[number] = nickname
    settings.save(nicknames=saved)


def score(heard, title, nickname):
    best = max((sounds.similarity(heard, name) for name in nickname.split(",") if name.strip()), default=0)
    for words in sounds.readings(title):
        best = max(best, sounds.similarity(heard, " ".join(words)))
        for count in range(1, len(words)):
            part = " ".join(words[:count])
            if len(sounds.sound_key(part)) >= 4:
                best = max(best, sounds.similarity(heard, part) - PART_PENALTY)
    return best


def find(heard):
    """Возвращает (номер, название) самой похожей игры. У программ и сайтов номер равен названию."""
    if re.search("[a-z]", heard):  # название напечатали по-английски
        heard = " ".join(sounds.readings(heard)[0])
    saved = nicknames()
    try:
        steam_games = installed()
    except GameError:
        steam_games = {}  # программы запускаются и без Steam
    spoken = {**sites.words(), **programs.words()}
    titles = {**{name: name for name in spoken}, **steam_games}
    names = {number: ",".join([saved.get(number, ""), *spoken.get(number, [])]) for number in titles}
    ranked = sorted(((score(heard, titles[number], names[number]), number, titles[number])
                     for number in titles), reverse=True)
    if ranked[0][0] < MAYBE_SCORE:
        raise GameError("Не нашёл такую игру, программу или сайт. Прозвище можно задать в списке.")
    if ranked[0][0] < MIN_SCORE:
        raise GameError(f"Не уверен, похоже на {ranked[0][2]}. Повторите или задайте прозвище в списке.")
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < MIN_GAP:
        first, second = sorted((ranked[0], ranked[1]), key=lambda game: len(game[2]))
        if second[2].startswith(first[2]):  # игра и её демоверсия: берём игру
            return first[1:]
        raise GameError(f"Похожи сразу две: {ranked[0][2]} и {ranked[1][2]}. Назовите точнее.")
    return ranked[0][1:]


def split_monitor(text):
    """«блокнот на первом мониторе» -> ("блокнот", 1). Без монитора вернёт None."""
    match = MONITOR.search(text)
    if not match:
        return text, None
    rest = " ".join((text[:match.start()] + " " + text[match.end():]).split())
    return rest, {"перв": 1, "втор": 2, "трет": 3}[match[1]]


def launch(heard):
    """Игры открываются как обычно, на основном мониторе. Монитор выбираем только программам."""
    heard, monitor = split_monitor(heard)
    if not heard:
        raise GameError("Скажите, что запустить, например: запусти блокнот на первом.")
    number, title = find(heard)
    if number in programs.words():
        return programs.launch(number, monitor)
    if number in sites.words():
        return sites.launch(number, monitor)
    try:
        os.startfile(f"steam://rungameid/{number}")
    except OSError:
        raise GameError("Не удалось обратиться к Steam.")
    undo.fail(f"{title}: закройте игру сами, чтобы не потерять прогресс.")
    return f"Запускаю {title}."
