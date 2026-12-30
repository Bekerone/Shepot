"""Вкладки браузера: поиск открытого сайта и переключение на него.

Вкладки читаются через специальные возможности Windows, как это делают экранные дикторы.
"""

import ctypes
import re
import time
from ctypes import wintypes

import clr

import programs

for name in ("UIAutomationClient", "UIAutomationTypes", "WindowsBase"):
    clr.AddReference(f"{name}, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
from System import Exception as NetError
from System import IntPtr
from System.Windows.Automation import (
    AutomationElement, ControlType, PropertyCondition, SelectionItemPattern, TreeScope, TreeWalker,
    ValuePattern)

LOAD_SECONDS = 20
CLOSE_SECONDS = 3
WM_MBUTTONDOWN, WM_MBUTTONUP, MK_MBUTTON = 0x207, 0x208, 0x10
remembered = {}  # сайт: номер вкладки, в которой он открыт
SEPARATOR = re.compile(r"\s+[-–—|·•]\s+")


def has_label(title, labels):
    """Есть ли в заголовке отдельная часть с именем сайта: «Ролик - YouTube - Comet»."""
    title = re.sub(r"^\(\d+\+?\)\s*", "", title)  # число уведомлений: «(3) YouTube»
    return any(part in labels or part.lower() in labels for part in SEPARATOR.split(title.strip()))


def matches(title, labels, title_parts):
    return has_label(title, labels) or any(part in title.lower() for part in title_parts)


def in_page(element):
    """Вкладка нарисована на самой странице, а не в браузере."""
    while element is not None:
        if element.Current.ControlType == ControlType.Document:
            return True
        element = TreeWalker.ControlViewWalker.GetParent(element)
    return False


def all_tabs(root):
    condition = PropertyCondition(AutomationElement.ControlTypeProperty, ControlType.TabItem)
    return list(root.FindAll(TreeScope.Descendants, condition))


def tab_id(tab):
    """Номер вкладки, который не меняется, пока она открыта, даже если сменился заголовок."""
    return tuple(tab.GetRuntimeId())


def remember_current(root, host):
    for tab in all_tabs(root):
        if tab.GetCurrentPattern(SelectionItemPattern.Pattern).Current.IsSelected and not in_page(tab):
            remembered[host] = tab_id(tab)
            return


def remember_opened(window, host):
    """Ждёт, пока новая вкладка откроет сайт, и запоминает её."""
    deadline = time.monotonic() + LOAD_SECONDS
    try:
        root = AutomationElement.FromHandle(IntPtr(window))
        while time.monotonic() < deadline:
            if address_host(root) == host:
                return remember_current(root, host)
            time.sleep(0.5)
    except NetError:
        pass  # окно закрыли


def snapshot(window):
    """Возвращает (номер открытой сейчас вкладки, номера всех вкладок) или (None, None), если не прочитались."""
    for _ in range(3):  # вкладку могли закрыть, пока мы читали
        selected, numbers = None, set()
        try:
            for tab in all_tabs(AutomationElement.FromHandle(IntPtr(window))):
                numbers.add(tab_id(tab))
                if tab.GetCurrentPattern(SelectionItemPattern.Pattern).Current.IsSelected and not in_page(tab):
                    selected = tab_id(tab)
            return selected, numbers
        except NetError:
            pass
    return None, None


def select(window, number):
    """Переключает на вкладку с этим номером, если она ещё открыта."""
    try:
        for tab in all_tabs(AutomationElement.FromHandle(IntPtr(window))):
            if tab_id(tab) == number:
                tab.GetCurrentPattern(SelectionItemPattern.Pattern).Select()
    except NetError:
        pass


def middle_click(window, tab):
    """Щёлкает по вкладке средней кнопкой, чтобы закрыть её. Мышь не двигается, фокус не меняется.

    Кнопка-крестик не подходит: Comet прячет её, пока не навели мышь, и нажатие не срабатывает.
    """
    context = programs.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    box = tab.Current.BoundingRectangle
    if not box.IsEmpty:
        point = wintypes.POINT(int(box.X + box.Width / 2), int(box.Y + box.Height / 2))
        programs.user32.ScreenToClient(wintypes.HWND(window), ctypes.byref(point))
        place = (point.y & 0xFFFF) << 16 | point.x & 0xFFFF
        for message, button in ((WM_MBUTTONDOWN, MK_MBUTTON), (WM_MBUTTONUP, 0)):
            programs.user32.PostMessageW(wintypes.HWND(window), message, button, place)
    programs.user32.SetThreadDpiAwarenessContext(context)


def close_new(window, old, host, labels, title_parts=()):
    """Закрывает вкладку сайта, которой не было среди номеров old. Возвращает, получилось ли."""
    if old is None:
        return False
    try:
        new = [tab for tab in all_tabs(AutomationElement.FromHandle(IntPtr(window)))
               if tab_id(tab) not in old and not in_page(tab)]
        ours = [tab for tab in new if tab_id(tab) == remembered.get(host)]
        ours = ours or [tab for tab in new if matches(tab.Current.Name, labels, title_parts)] or new
        if len(ours) != 1:
            return False  # не знаем, какая из них наша
        tab = ours[0]
        number = tab_id(tab)
        tab.GetCurrentPattern(SelectionItemPattern.Pattern).Select()  # прокручивает полосу вкладок к ней
        time.sleep(0.3)
        middle_click(window, tab)
        deadline = time.monotonic() + CLOSE_SECONDS
        while programs.user32.IsWindow(wintypes.HWND(window)) and number in (snapshot(window)[1] or {number}):
            if time.monotonic() > deadline:
                return False
            time.sleep(0.1)
        return True
    except NetError:
        return False


def show(window, labels, host, title_parts=()):
    """Переключает окно браузера на вкладку сайта. Возвращает, нашлась ли она."""
    try:
        root = AutomationElement.FromHandle(IntPtr(window))
        # Открытая сейчас вкладка: в полном экране виден только заголовок окна, в обычном и адрес.
        address = address_host(root)
        if address == host:
            remember_current(root, host)
            return True
        if matches(root.Current.Name, labels, title_parts) and not address:
            return True
        tabs = all_tabs(root)
        for tab in tabs:
            if matches(tab.Current.Name, labels, title_parts) and not in_page(tab):
                tab.GetCurrentPattern(SelectionItemPattern.Pattern).Select()
                return True
        for tab in tabs:
            if tab_id(tab) == remembered.get(host):
                tab.GetCurrentPattern(SelectionItemPattern.Pattern).Select()
                time.sleep(0.3)
                # Во вкладке могли уйти на другой сайт, тогда она больше не подходит.
                return address_host(root) == host
    except NetError:  # вкладку или окно закрыли, пока мы искали
        pass
    return False


def address_host(root):
    """Сайт из адресной строки без www или пустая строка."""
    condition = PropertyCondition(AutomationElement.ClassNameProperty, "OmniboxViewViews")
    box = root.FindFirst(TreeScope.Descendants, condition)
    if box is None:
        return ""
    address = box.GetCurrentPattern(ValuePattern.Pattern).Current.Value
    return re.sub(r"^https?://", "", address).split("/")[0].split(":")[0].removeprefix("www.").lower()
