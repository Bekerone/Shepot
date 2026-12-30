"""Русское звучание английских названий и сравнение слов на слух."""

import re
import sys
from functools import lru_cache
from pathlib import Path

# Словарь произношений CMU: «diver D AY1 V ER0».
DICTIONARY = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "cmudict.dict"

PHONEMES = {
    "AA": "о", "AE": "э", "AH": "а", "AO": "о", "AW": "ау", "AY": "ай", "EH": "е", "ER": "ер",
    "EY": "ей", "IH": "и", "IY": "и", "OW": "о", "OY": "ой", "UH": "у", "UW": "у",
    "B": "б", "CH": "ч", "D": "д", "DH": "з", "F": "ф", "G": "г", "HH": "х", "JH": "дж",
    "K": "к", "L": "л", "M": "м", "N": "н", "NG": "нг", "P": "п", "R": "р", "S": "с", "SH": "ш",
    "T": "т", "TH": "с", "V": "в", "W": "в", "Y": "й", "Z": "з", "ZH": "ж",
}
# Чтение по буквам, для слов вне словаря и для тех, кто читает как написано. Длинные сочетания первыми.
SPELLING = [(re.compile(pattern), sound) for pattern, sound in [
    ("tion", "шен"), ("igh", "ай"), ("sch", "ш"), ("tch", "ч"), ("ph", "ф"), ("sh", "ш"), ("ch", "ч"),
    ("ck", "к"), ("th", "т"), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ou", "ау"), ("qu", "кв"),
    ("wh", "в"), ("c(?=[eiy])", "с"), ("(?<=[a-z]{2})e(?![a-z])", ""), ("^y", "й"), ("a", "а"),
    ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"), ("g", "г"), ("h", "х"), ("i", "и"),
    ("j", "дж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"),
    ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"), ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "и"),
    ("z", "з"),
]]
LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz", (
    "эй би си ди и эф джи эйч ай джей кей эл эм эн о пи кью ар эс ти ю ви дабл икс вай зет").split()))
RUSSIAN_NUMBERS = "ноль один два три четыре пять шесть семь восемь девять десять".split()
ENGLISH_NUMBERS = "зиро ван ту фри фор файв сикс севен эйт найн тен".split()
ROMAN = {"II": "2", "III": "3", "IV": "4", "VI": "6", "VII": "7", "VIII": "8", "IX": "9"}


def split_title(title):
    """«CloverPit™ IV» -> ["Clover", "Pit", "4"]"""
    title = re.sub("(?<=[a-z])(?=[A-Z])", " ", title.replace("'", "").replace("’", ""))
    words = re.findall("[A-Za-z]+|[А-Яа-яЁё]+|[0-9]+", title)
    return [ROMAN.get(word, word) for word in words]


def halves(word):
    return [(word[:i], word[i:]) for i in range(3, len(word) - 2)]


@lru_cache(maxsize=None)
def pronunciations(words):
    """Читает из словаря только нужные слова, чтобы не держать в памяти все 135 тысяч."""
    wanted = {part for word in words for part in [word, *sum(halves(word), ())]}
    found = {}
    with open(DICTIONARY, encoding="utf-8") as file:
        for line in file:
            word, _, sounds = line.partition(" ")
            if word in wanted:
                sound = "".join(PHONEMES[s.rstrip("012")] for s in sounds.partition("#")[0].split())
                for pair, letter in ("йу", "ю"), ("йа", "я"), ("йо", "ё"), ("йе", "е"):
                    sound = sound.replace(pair, letter)
                found[word] = sound
    found["the"] = "зе"
    return found


def spell(word):
    result, position = "", 0
    while position < len(word):
        for pattern, sound in SPELLING:
            match = pattern.match(word, position)
            if match:
                result += sound
                position = match.end()
                break
        else:
            position += 1
    return result


def pronounce(word, known):
    """Как слово произносится по-английски, русскими буквами."""
    lower = word.lower()
    if re.search("[а-яё]", lower):
        return lower
    if len(word) == 1 and lower not in "ai" or word.isupper() and len(word) <= 4 and lower not in known:
        return " ".join(LETTERS[letter] for letter in lower)
    if lower in known:
        return known[lower]
    # Слитные слова: Soundpad = sound + pad. Берём самое ровное деление.
    pairs = [(a, b) for a, b in halves(lower) if a in known and b in known]
    if pairs:
        a, b = min(pairs, key=lambda pair: abs(len(pair[0]) - len(pair[1])))
        return known[a] + known[b]
    return spell(lower)


@lru_cache(maxsize=None)
def readings(title):
    """Варианты звучания названия. Первый показываем пользователю."""
    words = split_title(title)
    known = pronunciations(frozenset(word.lower() for word in words))
    variants = []
    for numbers in (RUSSIAN_NUMBERS, ENGLISH_NUMBERS):
        for read in (lambda word: pronounce(word, known), lambda word: spell(word.lower()) or word.lower()):
            spoken = []
            for word in words:
                if word.isdigit():
                    word = numbers[int(word)] if int(word) <= 10 else ""
                else:
                    word = read(word)
                if word:
                    spoken.append(word)
            if spoken and spoken not in variants:
                variants.append(spoken)
    return variants


def show(title):
    """Русское звучание для показа в окне. Для названий без букв пустая строка."""
    return " ".join((readings(title) or [[""]])[0])


# Для сравнения звуки объединены в группы: глухие со звонкими, «е» с «и».
GROUPS = str.maketrans({
    "б": "п", "в": "ф", "г": "к", "д": "т", "з": "с", "ж": "ш", "щ": "ш",
    "е": "и", "э": "и", "ы": "и", "й": "и", "ё": "о", "я": "а", "ю": "у"})
VOWELS = "аиоу"
CLOSE = [set("мн"), set("лр"), set("сшчц"), set("хк"), set("фу"), set("тс")]


@lru_cache(maxsize=4096)
def sound_key(text):
    text = re.sub("[^а-яё]|[ьъ]", "", text.lower()).translate(GROUPS)
    return re.sub(r"(.)\1+", r"\1", text)


def similarity(first, second):
    """Насколько похожи на слух две фразы: от 0 до 1."""
    a, b = sound_key(first), sound_key(second)
    if not a or not b:
        return 0.0

    def skip(sound):
        return 0.5 if sound in VOWELS else 0.8

    row = [0.0]
    for sound in b:
        row.append(row[-1] + skip(sound))
    for x in a:
        previous, row = row, [row[0] + skip(x)]
        for j, y in enumerate(b, 1):
            if x == y:
                change = 0.0
            elif {x, y} == {"а", "о"}:
                change = 0.2
            elif x in VOWELS and y in VOWELS:
                change = 0.4
            elif any(x in pair and y in pair for pair in CLOSE):
                change = 0.5
            else:
                change = 1.0
            row.append(min(previous[j - 1] + change, previous[j] + skip(x), row[-1] + skip(y)))
    return max(0.0, 1 - row[-1] / max(len(a), len(b)))
