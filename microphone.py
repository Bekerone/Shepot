"""Микрофон и наушники в Discord: нажимает кнопки в его окне, не забирая фокус."""

import time

import tabs  # подключает библиотеки Windows для доступа к чужим окнам

from System import Exception as NetError
from System import IntPtr
from System.Windows.Automation import (
    AutomationElement, ControlType, InvokePattern, PropertyCondition, ToggleState, TogglePattern,
    TreeScope)

import programs
import undo

DISCORD = "discord.exe"
# Подписи кнопок, когда звук идёт и когда он выключен.
MICROPHONE = (("Mute", "Откл. микрофон", "Отключить микрофон", "Выключить микрофон"),
              ("Unmute", "Вкл. микрофон", "Включить микрофон"))
HEADPHONES = (("Deafen", "Откл. звук", "Отключить звук", "Выключить звук"),
              ("Undeafen", "Вкл. звук", "Включить звук"))
# В звонке на весь экран кнопки наушников нет, она появляется только в обычном виде.
EXIT_FULL_SCREEN = ("Exit Full Screen", "Выйти из полноэкранного режима")
FULL_SCREEN = ("Full Screen", "Enter Full Screen", "Fullscreen", "Полноэкранный режим",
               "На весь экран")
WAIT_SECONDS = 3  # Discord показывает кнопки другим программам не сразу после первого запроса


class MicrophoneError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def find_button(window, labels):
    """Возвращает (кнопка, выключена ли она) или None."""
    live, muted = labels
    root = AutomationElement.FromHandle(IntPtr(window))
    condition = PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.Button)
    for button in root.FindAll(TreeScope.Descendants, condition):
        name = button.Current.Name
        if name in live or name in muted:
            # Кнопка внизу слева работает как переключатель, а в окне звонка меняет подпись.
            if is_switch(button):
                state = button.GetCurrentPattern(TogglePattern.Pattern).Current.ToggleState
                return button, state == ToggleState.On or name in muted
            return button, name in muted
    return None


def is_switch(button):
    return button.GetCurrentPropertyValue(AutomationElement.IsTogglePatternAvailableProperty)


def push(button):
    if is_switch(button):
        button.GetCurrentPattern(TogglePattern.Pattern).Toggle()
    else:
        button.GetCurrentPattern(InvokePattern.Pattern).Invoke()


def wait_for(check):
    """Повторяет check, пока она не вернёт результат или не выйдет время."""
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        result = check()
        if result or time.monotonic() > deadline:
            return result
        time.sleep(0.05)


def press(window, labels, muted):
    """Приводит кнопку к состоянию muted и ждёт, пока Discord это покажет. Возвращает, менялась ли она."""
    button, was_muted = find_button(window, labels)
    if was_muted == muted:
        return False
    push(button)

    def changed():
        now = find_button(window, labels)
        return now and now[1] == muted
    if not wait_for(changed):
        raise MicrophoneError("Discord не переключился. Проверьте его сами.")
    return True


def discord_window():
    """Окно Discord, в котором уже видна кнопка микрофона."""
    window = programs.main_window(DISCORD)
    if window is None:
        raise MicrophoneError("Окно Discord закрыто. Откройте его и повторите.")
    if not wait_for(lambda: find_button(window, MICROPHONE)):
        raise MicrophoneError("Не нашёл кнопку микрофона в окне Discord.")
    return window


def set_microphone(muted=None):
    """Выключает (True) или включает (False) микрофон. Без аргумента переключает."""
    try:
        window = discord_window()
        if muted is None:
            muted = not find_button(window, MICROPHONE)[1]
        if press(window, MICROPHONE, muted):
            undo.add(lambda: set_microphone(not muted))
    except (NetError, TypeError):  # окно перерисовалось или закрылось, пока мы искали
        raise MicrophoneError("Discord не ответил. Проверьте микрофон и повторите.")
    return "Микрофон в Discord выключен." if muted else "Микрофон в Discord включён."


def click(window, names):
    """Нажимает кнопку с одной из подписей, если она есть. Возвращает, нашлась ли она."""
    found = find_button(window, (names, ()))
    if found:
        push(found[0])
    return bool(found)


def set_headphones(muted=None):
    """Включает (True) или выключает (False) Deafen: ни вас не слышно, ни вы не слышите."""
    try:
        window = discord_window()
        left_full_screen = not find_button(window, HEADPHONES) and click(window, EXIT_FULL_SCREEN)
        try:
            found = wait_for(lambda: find_button(window, HEADPHONES))
            if not found:
                raise MicrophoneError("Не нашёл кнопку Deafen в окне Discord.")
            if muted is None:
                muted = not found[1]
            if press(window, HEADPHONES, muted):
                undo.add(lambda: set_headphones(not muted))
        finally:
            if left_full_screen:
                wait_for(lambda: click(window, FULL_SCREEN))
    except (NetError, TypeError):
        raise MicrophoneError("Discord не ответил. Проверьте наушники и повторите.")
    return "Наушники в Discord выключены." if muted else "Наушники в Discord включены."
