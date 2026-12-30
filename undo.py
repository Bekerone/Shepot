"""Отмена последней команды.

Команда по ходу дела добавляет шаги отмены: функции, которые возвращают всё назад и дают ответ.
"""

import time

SAME_SECONDS = 2  # ползунок громкости шлёт много команд подряд, отменяем их одним разом

last = []      # шаги отмены последней команды
current = []   # шаги команды, которая выполняется сейчас
group = None   # чем были шаги в last, например «громкость»
finished = 0


class UndoError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def add(step):
    current.append(step)


def fail(text):
    """Шаг для действия, которое отменить нельзя."""
    def step():
        raise UndoError(text)
    add(step)


def begin():
    current.clear()


def finish(succeeded, name):
    """Запоминает команду. Неудачная, которая ничего не изменила, прошлую не вытесняет."""
    global group, finished
    now = time.monotonic()
    same = name == "громкость" and group == name and now - finished < SAME_SECONDS and last
    if (succeeded or current) and not same:
        last[:] = current
    if succeeded or current:
        group, finished = name, now


def cancel(errors):
    """Отменяет последнюю команду. Возвращает, получилось ли, и ответ. errors — ожидаемые ошибки."""
    global group
    group = None
    if not last:
        return False, "Отменять нечего."
    answers, failed = [], []
    for step in reversed(last):
        try:
            answers.append(step())
        except errors as error:
            answers.append(str(error))
            failed.insert(0, step)
    last[:] = failed  # что не вышло, можно попробовать отменить ещё раз
    return not failed, " ".join(answers)
