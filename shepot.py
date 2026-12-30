"""«Шёпот»: команды для Apple Music и консольный режим с текстом и голосом.

Запуск:  python shepot.py            (диалоговый режим)
         python shepot.py пауза      (одна команда)
"""

import asyncio
import re
import sys

import psutil
from comtypes import COMError
from pycaw.api.audiopolicy import IAudioSessionControl2
from pycaw.constants import DEVICE_STATE, EDataFlow
from pycaw.utils import AudioSession, AudioUtilities
from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as MediaManager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status,
)

import commands
import games
import microphone
import programs
import settings
import sites
import undo

# Имя пакета Apple Music из Microsoft Store. По нему отличаем плеер от браузера и других.
APP_PACKAGE = "AppleInc.AppleMusicWin"
UNAVAILABLE = "Apple Music недоступен. Откройте плеер и включите трек."
# Поток с музыкой Apple Music открывает с пустым GUID, и только при первом включении трека.
# До этого у плеера есть лишь служебный поток: громкость на нём на музыку не влияет.
MUSIC_STREAM = "{00000000-0000-0000-0000-000000000000}"
HELP = "Команды: пауза, следующий трек, предыдущий трек, громкость N (от 0 до 100), запусти <игра, программа или сайт>, микрофон, выключи микрофон, включи микрофон, наушники, включи режим лежебоки, выключи режим лежебоки, отмена, выход."

# Discord: выключить (True), включить (False) или переключить (None).
MICROPHONE = {"микрофон": None, "выключи микрофон": True, "включи микрофон": False}
# Свои команды, которые открывают сразу несколько окон: (чем открыть, что, на каком мониторе). Пример:
# "режим работы": [(programs.launch, "Блокнот", 1), (sites.launch, "YouTube", 2)]
# Такую же строку с пояснением нужно добавить в COMMANDS в commands.py.
SCENARIOS = {}
LAZY = {"включи режим лежебоки": True, "выключи режим лежебоки": False}
HEADPHONES = {"наушники": None, "выключи наушники": True, "включи наушники": False}


class CommandError(Exception):
    """Ошибка, текст которой показываем пользователю."""


# Ошибки с понятным текстом. Остальные означают, что не ответил сам плеер.
ERRORS = (CommandError, games.GameError, microphone.MicrophoneError, programs.ProgramError,
          sites.SiteError, settings.SettingsError, undo.UndoError)


async def get_player():
    """Медиасеанс Apple Music: тот же механизм, что у медиаклавиш, но с точным адресатом."""
    manager = await MediaManager.request_async()
    for session in manager.get_sessions():
        if session.source_app_user_model_id.startswith(APP_PACKAGE):
            return session
    raise CommandError(UNAVAILABLE)


async def toggle_pause(play=None):
    """Играет: ставит на паузу. Не играет: включает. С play приводит к нужному состоянию."""
    player = await get_player()
    playing = player.get_playback_info().playback_status == Status.PLAYING
    if play is None:
        play = not playing
    if play != playing:
        undo.add(lambda: asyncio.run(toggle_pause(playing)))
    if play:
        if not await player.try_play_async():
            raise CommandError("Не удалось включить музыку. Выберите трек в Apple Music.")
        return "Играет."
    if not await player.try_pause_async():
        raise CommandError("Apple Music не выполнил паузу.")
    return "Пауза."


async def next_track():
    player = await get_player()
    if not player.get_playback_info().controls.is_next_enabled:
        raise CommandError("Следующий трек недоступен. Включите музыку в Apple Music.")
    if not await player.try_skip_next_async():
        raise CommandError("Apple Music не переключил трек.")
    undo.add(lambda: asyncio.run(previous_track()))
    return "Следующий трек."


async def track_id(player):
    media = await player.try_get_media_properties_async()
    return media.title, media.artist, media.album_title, media.track_number


async def previous_track():
    player = await get_player()
    if not player.get_playback_info().controls.is_previous_enabled:
        raise CommandError("Предыдущий трек недоступен. Включите музыку в Apple Music.")
    # В середине трека Apple Music сначала возвращается в его начало и только
    # со второго раза включает предыдущий. Поэтому при необходимости повторяем.
    current = await track_id(player)
    for _ in range(2):
        if not await player.try_skip_previous_async():
            raise CommandError("Apple Music не переключил трек.")
        for _ in range(15):
            await asyncio.sleep(0.1)
            if await track_id(player) != current:
                undo.add(lambda: asyncio.run(next_track()))
                return "Предыдущий трек."
    return "Предыдущего трека нет, включил этот сначала."


def is_apple_music(session):
    # Звук выводит вспомогательный процесс AMPLibraryAgent.exe. Такой же есть у
    # Apple TV, поэтому проверяем папку пакета, а не имя процесса.
    try:
        return session.Process is not None and APP_PACKAGE in session.Process.exe()
    except psutil.Error:
        return False


def music_sessions():
    """Звуковые потоки Apple Music в микшере Windows на всех устройствах вывода."""
    apple_sessions = []
    for device in AudioUtilities.GetAllDevices(
        EDataFlow.eRender.value, DEVICE_STATE.ACTIVE.value
    ):
        sessions = device.AudioSessionManager.GetSessionEnumerator()
        for i in range(sessions.GetCount()):
            control = sessions.GetSession(i).QueryInterface(IAudioSessionControl2)
            session = AudioSession(control)
            if is_apple_music(session):
                apple_sessions.append(session)
    if not apple_sessions:
        raise CommandError(UNAVAILABLE)
    if not any(s.Identifier.endswith(MUSIC_STREAM) for s in apple_sessions):
        raise CommandError("Сначала включите трек в Apple Music, затем повторите команду.")
    return apple_sessions


def set_volume(percent):
    before = get_volume()
    if before is not None and before != percent:
        undo.add(lambda: set_volume(before))
    for session in music_sessions():
        session.SimpleAudioVolume.SetMasterVolume(percent / 100, None)
    return f"Громкость Apple Music: {percent}%."


def get_volume():
    """Текущая громкость от 0 до 100 или None, если плеер недоступен."""
    try:
        for session in music_sessions():
            if session.Identifier.endswith(MUSIC_STREAM):
                return round(session.SimpleAudioVolume.GetMasterVolume() * 100)
    except (CommandError, OSError, COMError):
        return None


def execute(text):
    """Выполняет команду и возвращает ответ для пользователя."""
    return run(text)[1]


def run_scenario(steps):
    """Открывает всё по очереди. Если что-то не вышло, остальное всё равно открывается."""
    succeeded, answers = True, []
    for launch, name, monitor in steps:
        try:
            answers.append(launch(name, 1 if programs.is_lazy() else monitor))
        except (programs.ProgramError, sites.SiteError) as error:
            succeeded = False
            answers.append(str(error))
    return succeeded, " ".join(answers)


def run(text):
    """Выполняет команду. Возвращает, получилось ли, и ответ. Сюда же приходит распознанная речь."""
    command = " ".join(text.lower().split())
    try:
        command = commands.find(command) or command
    except settings.SettingsError as error:
        return False, str(error)
    undo.begin()
    if command == "отмена":
        return undo.cancel((*ERRORS, OSError, COMError))
    succeeded, answer = perform(command)
    undo.finish(succeeded, command.split(" ")[0])
    return succeeded, answer


def perform(command):
    try:
        if command == "пауза":
            return True, asyncio.run(toggle_pause())
        if command == "следующий трек":
            return True, asyncio.run(next_track())
        if command == "предыдущий трек":
            return True, asyncio.run(previous_track())
        if command in SCENARIOS:
            return run_scenario(SCENARIOS[command])
        if command in MICROPHONE:
            return True, microphone.set_microphone(MICROPHONE[command])
        if command in LAZY:
            return True, programs.set_lazy(LAZY[command])
        if command in HEADPHONES:
            return True, microphone.set_headphones(HEADPHONES[command])
        if command.split(" ")[0] == "запусти":
            title = command.removeprefix("запусти").strip()
            if not title:
                raise CommandError("Скажите, что запустить, например: запусти блокнот.")
            if title in ("музыку", "трек"):  # на слух похоже на названия некоторых игр
                raise CommandError("Чтобы включить музыку, скажите «пауза».")
            return True, games.launch(title)
        if command.split(" ")[0] == "громкость":
            match = re.fullmatch(r"громкость ([0-9]{1,3})", command)
            if not match or int(match[1]) > 100:
                raise CommandError("Укажите целое число от 0 до 100, например: громкость 30.")
            return True, set_volume(int(match[1]))
        raise CommandError(f"Не знаю такую команду. {HELP}")
    except ERRORS as error:
        return False, str(error)
    except (OSError, COMError):
        return False, "Не удалось связаться с Apple Music. Перезапустите плеер и попробуйте снова."


def main():
    if len(sys.argv) > 1:
        print(execute(" ".join(sys.argv[1:])))
        return
    import voice  # здесь, чтобы одиночная команда не ждала загрузки Vosk

    print(f"Шёпот. {HELP}")
    voice.Listener(run, lambda text: print(f"\n{text}\n> ", end="", flush=True))
    while True:
        try:
            text = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() == "выход":
            break
        if text:
            print(execute(text))


if __name__ == "__main__":
    main()
