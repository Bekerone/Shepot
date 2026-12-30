"""Голосовой ввод через Vosk: «Шёпот, пауза» без рук или фраза с зажатой клавишей.

Всё происходит на этом компьютере. Звук хранится только в памяти и только до конца фразы.
"""

import array
import ctypes
import json
import math
import queue
import re
import threading
import time
from ctypes import wintypes
from difflib import SequenceMatcher

import comtypes
import sounddevice
import vosk
from pycaw.constants import DEVICE_STATE, EDataFlow
from pycaw.utils import AudioUtilities

import commands
import settings

MODEL = settings.FOLDER / "model"

DEFAULT_HOTKEY = "f8"
DEFAULT_NAME = "Шёпот"
SAMPLE_RATE = 16000
BLOCK = SAMPLE_RATE // 10   # микрофон отдаёт звук кусками по 0,1 секунды
MAX_SECONDS = 15            # предел записи, если клавиша залипла
TAIL_BLOCKS = 2             # дописываем после отпускания, чтобы не обрезать конец слова
SILENCE_BLOCKS = 100        # после 10 секунд тишины начинаем запись заново
REFRESH_BLOCKS = 600        # раз в минуту обновляем распознаватель: он копит память
WAIT_SECONDS = 8            # сколько ждём команду, если назвали только имя

SOUND_API = "Windows DirectSound"  # у этих устройств полные названия, как в параметрах Windows
QUIET_DB = -60  # такой звук и тише показываем как пустую полоску

MODIFIERS = {"alt": 1, "ctrl": 2, "shift": 4, "win": 8}
KEYS = {f"f{n}": 0x6F + n for n in range(1, 25)}
KEYS |= {c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"}
KEYS |= {"space": 0x20, "insert": 0x2D, "home": 0x24, "end": 0x23,
         "pageup": 0x21, "pagedown": 0x22, "pause": 0x13, "scrolllock": 0x91}
NO_REPEAT = 0x4000
WM_HOTKEY = 0x0312

UNITS = {word: n for n, word in enumerate(
    "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать "
    "тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split())}
TENS = {word: n * 10 for n, word in enumerate(
    "двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(), 2)}
# Словарь для уточнения. Лишние слова нужны, чтобы «двести» не превратилось в «шесть».
VOLUME_WORDS = [
    "громкость", *UNITS, *TENS, "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот",
    "семьсот", "восемьсот", "девятьсот", "тысяча", "минус",
    "больше", "меньше", "громче", "тише", "максимум", "минимум", "[unk]"]
# «Мут» — прозвище наушников по умолчанию. Слова «лежебоки» модель не знает, эти команды узнаёт commands.find.
SIMPLE_COMMANDS = (*(name for name in commands.COMMANDS if "лежебоки" not in name), "мут")
# Без этих слов в словаре «Джарвис тут» превращается в «Джарвис, мут».
SIMILAR_TO_MUTE = ("тут", "минуту", "идут", "ждут", "вот", "привет")
# То же для «отмена»: эти слова на неё похожи.
SIMILAR_TO_CANCEL = ("замена", "замены", "измена", "смена")
# Слов «мьют» и «размут» модель не знает и слышит вместо них другие.
ALIASES = {"отмени": "отмена", "отменить": "отмена", "минут": "мут", "раз мут": "включи наушники", "заглуши микрофон": "выключи микрофон",
           "мут наушников": "наушники", "мог наушников": "наушники",
           "муд наушников": "наушники", "заглуши наушники": "выключи наушники"}
# Если название начинается с «ф», слышится «запустив», поэтому возвращаем «в» названию.
LAUNCH_WORDS = {"запусти": [], "запустить": [], "запустите": [], "запустили": [], "запустив": ["в"]}


recognizers = {}  # готовые распознаватели для transcribe: {слова: распознаватель}


class VoiceError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def words_to_number(words):
    """["тридцать", "пять"] -> 35. Если это не число от 0 до 100, возвращает None."""
    if words == ["сто"]:
        return 100
    if len(words) == 1:
        return UNITS.get(words[0], TENS.get(words[0]))
    if len(words) == 2 and words[0] in TENS and 1 <= UNITS.get(words[1], 0) <= 9:
        return TENS[words[0]] + UNITS[words[1]]
    return None


def to_command(phrase):
    """Превращает «громкость тридцать» в «громкость 30», остальное не меняет."""
    phrase = ALIASES.get(phrase, phrase)
    first, *rest = phrase.split() or [""]
    if first in LAUNCH_WORDS:
        return " ".join(["запусти", *LAUNCH_WORDS[first], *rest])
    number = words_to_number(rest) if first == "громкость" else None
    return phrase if number is None else f"громкость {number}"


def is_command(text):
    return text in SIMPLE_COMMANDS or bool(re.fullmatch("громкость [0-9]+", text))


def parse_hotkey(name):
    """Возвращает модификаторы и код клавиши."""
    try:
        *modifiers, key = name.lower().replace(" ", "").split("+")
        return sum(MODIFIERS[m] for m in set(modifiers)), KEYS[key]
    except (KeyError, AttributeError):
        raise VoiceError('Не понял клавишу в settings.json. Пример: "hotkey": "ctrl+alt+m"')


def microphones():
    """Названия подключённых микрофонов, основной в Windows первым. Нужен инициализированный COM."""
    main = AudioUtilities.CreateDevice(AudioUtilities.GetMicrophone())
    devices = AudioUtilities.GetAllDevices(EDataFlow.eCapture.value, DEVICE_STATE.ACTIVE.value)
    names = sorted(device.FriendlyName for device in devices)
    if main and main.FriendlyName in names:
        names.remove(main.FriendlyName)
        names.insert(0, main.FriendlyName)
    return names


def find_device(name):
    """Номер микрофона для записи или None, то есть основной в Windows."""
    for device in sounddevice.query_devices():
        if name and device["name"] == name and device["max_input_channels"] \
                and sounddevice.query_hostapis(device["hostapi"])["name"] == SOUND_API:
            return device["index"]
    return None


def loudness(data):
    """Громкость куска звука от 0 до 100 по самому громкому месту."""
    samples = array.array("h", data)
    peak = max(max(samples), -min(samples), 1)
    return max(0, round(100 - 100 * 20 * math.log10(peak / 32768) / QUIET_DB))


def is_down(key):
    return bool(ctypes.windll.user32.GetAsyncKeyState(key) & 0x8000)


def transcribe(model, audio, words=None):
    """Распознаёт запись целиком. Со списком words выбирает только из этих слов."""
    # Распознаватели держим готовыми: если создавать новый на каждую фразу, Vosk изредка падает
    # вместе со всей программой.
    key = tuple(words or ())
    if key not in recognizers:
        options = [json.dumps(words, ensure_ascii=False)] if words else []
        recognizers[key] = vosk.KaldiRecognizer(model, SAMPLE_RATE, *options)
    recognizer = recognizers[key]
    recognizer.Reset()
    # Vosk делит речь по паузам, поэтому собираем все части в одну фразу.
    parts = []
    for start in range(0, len(audio), 8000):
        if recognizer.AcceptWaveform(audio[start:start + 8000]):
            parts.append(json.loads(recognizer.Result())["text"])
    parts.append(json.loads(recognizer.FinalResult())["text"])
    return " ".join(part for part in parts if part)


def refine(model, audio, phrase):
    """Возвращает команду из фразы без имени."""
    command = commands.find(phrase) or to_command(phrase)
    # Маленькая модель путает «громкость сорок» с «громко сорок». Число переслушиваем
    # с коротким словарём. Для всех фраз он не годится: чужие слова подгоняет под команды.
    if phrase.startswith("громко") and not is_command(command):
        exact = to_command(transcribe(model, audio, VOLUME_WORDS))
        if is_command(exact):
            return exact
    return command


def find_word(model, name):
    """Ищет имя в словаре модели, заодно исправляя «Шепот» на «Шёпот»."""
    word = name.strip().lower()
    variants = [word] + [word[:i] + "ё" + word[i + 1:] for i, c in enumerate(word) if c == "е"]
    for variant in variants:
        if re.fullmatch("[а-яё]{3,}", variant) and model.vosk_model_find_word(variant) >= 0:
            return variant
    return None


def is_similar(word, name):
    """Похоже ли слово на имя: его часто слышно с другим окончанием."""
    return SequenceMatcher(None, word, name).ratio() >= 0.7


def find_launch(words, name):
    """«джарвис запусти блокнот» -> «запусти блокнот». Имя должно стоять прямо перед «запусти»."""
    for i, word in enumerate(words[1:], 1):
        if word in LAUNCH_WORDS and SequenceMatcher(None, words[i - 1], name).ratio() >= 0.6:
            return to_command(" ".join(words[i:]))
    return None


def find_request(model, audio, phrase, name):
    """Ищет обращение по имени. Возвращает команду, "" (только имя) или None (не к нам)."""
    words = phrase.split()
    if not words:
        return None
    if len(words) == 1 and is_similar(phrase, name):
        return ""  # только имя, в том числе с другим окончанием
    launch = find_launch(words, name)
    if launch:
        return launch
    rest = " ".join(words[1:])
    if is_similar(words[0], name):
        known = ALIASES.get(rest) or commands.find(rest)
        if known:
            return known
    # Имя часто слышится с другим окончанием («шёпота») или искажается целиком («шопа пауза»).
    named = any(is_similar(word, name) for word in words)
    garbled = words[0][0] == name[0] and len(words) <= 6 and (
        phrase.endswith(tuple(f" {command}" for command in SIMPLE_COMMANDS)) or " громко" in phrase)
    if not named and not garbled:
        return None
    exact = transcribe(model, audio, [name, *" ".join(SIMPLE_COMMANDS).split(), *SIMILAR_TO_MUTE, *SIMILAR_TO_CANCEL, *VOLUME_WORDS])
    command = to_command(exact.rpartition(name)[2].strip()) if name in exact.split() else ""
    # Короткий словарь подгоняет под команды чужие слова, поэтому фраза должна и на слух кончаться
    # командой: «Джарвис, у тебя микрофон не работает» ничего не переключает.
    is_volume = command.startswith("громкость")
    if is_command(command) and (
            is_volume or SequenceMatcher(None, words[-1], command.split()[-1]).ratio() >= 0.5):
        return command
    if words[0] == name:
        return to_command(" ".join(words[1:]))
    return None


class Listener:
    """Слушает микрофон в своём потоке.

    execute выполняет команду и возвращает (получилось ли, ответ), show выводит текст.
    signal получает состояние: "idle", "listening", "done" или "failed".
    """

    def __init__(self, execute, show, signal=lambda state: None):
        self.execute = execute
        self.show = show
        self.signal = signal
        self.state = "idle"
        self.model = None
        self.name = DEFAULT_NAME.lower()
        self.hotkey = DEFAULT_HOTKEY
        self.launching = False  # сказали «запусти», ждём название
        self.level = 0  # громкость последнего куска звука для полоски в окне
        self.reopen = threading.Event()  # выбрали другой микрофон
        self.blocks = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def set_name(self, name):
        """Меняет имя сразу и сохраняет в settings.json. Возвращает ответ для пользователя."""
        if self.model is None:
            return "Модель речи ещё не загружена."
        word = find_word(self.model, name)
        if word is None:
            return "Такое имя я не распознаю. Нужно одно русское слово от трёх букв, например «Джарвис»."
        if word in " ".join(SIMPLE_COMMANDS).split() or word in VOLUME_WORDS:
            return "Это слово занято командой. Выберите другое имя."
        try:
            settings.save(name=word.capitalize())
        except settings.SettingsError as error:
            return str(error)
        self.name = word
        return f"Теперь я {word.capitalize()}. Скажите «{word.capitalize()}, пауза»."

    def set_microphone(self, name):
        """Переходит на другой микрофон и запоминает его. None — основной в Windows."""
        settings.save(microphone=name)
        self.reopen.set()

    def _receive(self, data, *_):
        data = bytes(data)
        self.level = loudness(data)
        self.blocks.put(data)

    def _set_state(self, state):
        if state != self.state or state in ("done", "failed"):
            self.state = state
            self.signal(state)

    def _finish(self, request):
        """Выполняет команду и показывает результат."""
        succeeded, answer = self.execute(request)
        self.show(f"Распознано: «{request}». {answer}")
        self._set_state("done" if succeeded else "failed")

    def _run(self):
        comtypes.CoInitialize()  # нужен для громкости: она меняется через COM
        try:
            key = self._prepare()
            while True:
                try:
                    self._listen(key)
                except (sounddevice.PortAudioError, queue.Empty):
                    self.show("Микрофон недоступен. Проверьте его в параметрах звука Windows.")
                    self._set_state("failed")
                    self.level = 0
                    time.sleep(3)
                # Только так PortAudio замечает подключённые и отключённые устройства.
                sounddevice._terminate()
                sounddevice._initialize()
        except (VoiceError, settings.SettingsError) as error:
            self.show(str(error))
            self._set_state("failed")

    def _prepare(self):
        """Читает настройки, загружает модель и занимает клавишу. Возвращает код клавиши."""
        saved = settings.read()
        self.hotkey = saved.get("hotkey", DEFAULT_HOTKEY)
        modifiers, key = parse_hotkey(self.hotkey)
        if not (MODEL / "am").is_dir():
            raise VoiceError(f"Нет модели речи в папке {MODEL}. Текстовые команды работают.")
        self.show("Загружаю модель речи…")
        vosk.SetLogLevel(-1)
        try:
            model = vosk.Model(str(MODEL))
        except Exception:  # Vosk бросает именно Exception
            raise VoiceError("Модель речи не загрузилась. Текстовые команды работают.")
        self.name = find_word(model, str(saved.get("name", ""))) or DEFAULT_NAME.lower()
        self.model = model
        # RegisterHotKey перехватывает только эту клавишу и не трогает фокус.
        if not ctypes.windll.user32.RegisterHotKey(None, 1, modifiers | NO_REPEAT, key):
            self.show(f"Клавиша {self.hotkey.upper()} занята другой программой, но имя работает.")
            time.sleep(3)
        return key

    def _ready(self):
        self._set_state("idle")
        self.show(f"Скажите «{self.name.capitalize()}, пауза» или удерживайте {self.hotkey.upper()}")

    def _listen(self, key):
        """Основной цикл: один микрофон на оба способа ввода. Заканчивается, когда выбрали другой."""
        self.reopen.clear()
        self.blocks = queue.Queue()
        message = wintypes.MSG()
        recognizer = vosk.KaldiRecognizer(self.model, SAMPLE_RATE)
        heard = 0        # сколько кусков получил текущий распознаватель
        audio = []       # звук текущей фразы
        deadline = None  # до какого времени ждём команду после одного имени
        with sounddevice.RawInputStream(
            samplerate=SAMPLE_RATE, blocksize=BLOCK, channels=1, dtype="int16",
            device=find_device(settings.read().get("microphone")), callback=self._receive,
        ):
            self._ready()
            while not self.reopen.is_set():
                audio.append(self.blocks.get(timeout=3))
                heard += 1
                pressed = False
                while ctypes.windll.user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                    pressed = pressed or message.message == WM_HOTKEY
                if pressed and is_down(key):
                    self._push_to_talk(key, audio[-1])
                elif recognizer.AcceptWaveform(audio[-1]):
                    phrase = json.loads(recognizer.Result())["text"]
                    if phrase:
                        deadline = self._handle(b"".join(audio), phrase, deadline)
                    if self.state == "listening" and deadline is None:
                        self._set_state("idle")  # имя прозвучало, но обращались не к нам
                    audio = []
                    if heard > REFRESH_BLOCKS:
                        recognizer = vosk.KaldiRecognizer(self.model, SAMPLE_RATE)
                        heard = 0
                    continue
                elif partial := json.loads(recognizer.PartialResult())["partial"]:
                    # Фраза ещё звучит, но имя уже слышно.
                    if any(is_similar(word, self.name) for word in partial.split()):
                        self._set_state("listening")
                    continue
                elif deadline is not None and time.monotonic() > deadline:
                    self._ready()
                elif len(audio) > SILENCE_BLOCKS:
                    # Тишину не копим, но последнюю секунду оставляем: там может быть начало фразы.
                    audio = audio[-10:]
                    recognizer.Reset()
                    recognizer.AcceptWaveform(b"".join(audio))
                    continue
                else:
                    continue
                recognizer.Reset()
                audio, deadline, self.launching = [], None, False

    def _handle(self, audio, phrase, deadline):
        """Разбирает законченную фразу. Возвращает новый срок ожидания команды."""
        request = find_request(self.model, audio, phrase, self.name)
        if request == "":
            self.launching = False
            self._set_state("listening")
            self.show("Слушаю…")
            return time.monotonic() + WAIT_SECONDS
        if request is None and deadline is not None:
            request = to_command(f"запусти {phrase}") if self.launching else refine(self.model, audio, phrase)
        self.launching = request == "запусти"
        if self.launching:
            self._set_state("listening")
            self.show("Слушаю… Что запустить?")
            return time.monotonic() + WAIT_SECONDS
        if request is not None:
            self._finish(request)
        return None

    def _push_to_talk(self, key, first_block):
        """Пишет, пока зажата клавиша, и выполняет фразу. Имя называть не обязательно."""
        self._set_state("listening")
        self.show("Слушаю…")
        audio = [first_block]
        while is_down(key) and len(audio) < MAX_SECONDS * 10:
            audio.append(self.blocks.get(timeout=3))
        for _ in range(TAIL_BLOCKS):
            audio.append(self.blocks.get(timeout=3))
        audio = b"".join(audio)
        phrase = transcribe(self.model, audio)
        request = find_request(self.model, audio, phrase, self.name) or refine(self.model, audio, phrase)
        if request:
            self._finish(request)
        else:
            self.show("Ничего не расслышал.")
            self._set_state("failed")
