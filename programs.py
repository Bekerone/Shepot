"""Обычные программы: запуск через меню «Пуск» и перенос окна на нужный монитор."""

import ctypes
import os
import re
import threading
import time
from ctypes import wintypes
from pathlib import Path

import comtypes.client
import psutil

import settings
import undo

# Встроенные программы: {имя ярлыка в меню «Пуск»: (файл процесса с окном, [слова, на которые она отзывается])}.
# Обычно программы добавляют в окне, тогда они лежат в settings.json.
BUILT_IN = {}
# У приложений из магазина ярлыка нет: вместо него номер, а вместо файла процесса имя пакета.
STORE_APPS = {}
DEFAULT_MONITOR = 2
APPS_FOLDER = "shell:AppsFolder"
SKIP = re.compile("uninstall|деинсталл|удалить |удаление", re.IGNORECASE)
MENUS = [Path(os.environ[name], "Microsoft/Windows/Start Menu/Programs")
         for name in ("APPDATA", "PROGRAMDATA")]
WAIT_SECONDS = 60    # программа может сначала обновляться
STABLE_SECONDS = 2   # программа может сама передвинуть окно сразу после запуска

user32 = ctypes.WinDLL("user32")  # своя копия, чтобы типы аргументов не мешали другим модулям
user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
WindowCallback = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.LPARAM)
MonitorCallback = ctypes.WINFUNCTYPE(
    ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.c_void_p, wintypes.LPARAM)

# Окна-накладки, например Discord поверх игры: пропускают щелчки, не активируются, нет на панели задач.
OVERLAY_STYLES = 0x20 | 0x08000000 | 0x80
SW_MAXIMIZE, SW_SHOW_NO_ACTIVATE, SW_SHOW_MINIMIZED_NO_ACTIVATE, SW_RESTORE = 3, 4, 7, 9
WM_CLOSE = 0x10
TOPMOST, NOT_TOPMOST = -1, -2
KEEP_PLACE = 0x0013    # не двигать, не менять размер, не забирать фокус
NO_ACTIVATE = 0x0014   # не менять порядок окон, не забирать фокус

closing = {}  # программы, которые закроем, как только появится их окно: {название: как передумать}


class ProgramError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def custom():
    """Добавленные программы: {название: {"open": что запускать, "window": чьё окно ждать}}."""
    saved = settings.read().get("programs")
    return saved if isinstance(saved, dict) else {}


def words():
    """Все программы и слова, на которые они отзываются помимо названия."""
    return {**{name: [] for name in custom()}, **{name: spoken for name, (_, spoken) in BUILT_IN.items()}}


def windows_apps():
    """Программы из меню «Пуск» и магазина: [(название, номер, файл)]. Игры Steam уже есть в списке."""
    folder = comtypes.client.CreateObject("Shell.Application", dynamic=True).NameSpace(APPS_FOLDER)
    items = folder.Items()
    apps = []
    for i in range(items.Count):
        item = items.Item(i)
        name, number = item.Name, item.Path
        if not SKIP.search(name) and not re.match("steam:|https?:", number):
            apps.append((name, number, item.ExtendedProperty("System.Link.TargetParsingPath") or ""))
    return sorted(apps, key=lambda app: app[0].lower())


def available():
    """Названия программ, которые ещё можно добавить."""
    known = words()
    return [{"id": number, "title": name} for name, number, _ in windows_apps() if name not in known]


def add_app(number):
    for name, app, target in windows_apps():
        if app == number:
            if target.startswith("::"):  # Проводник и другие части самой Windows
                target = "explorer.exe"
            # У приложений из магазина файла нет, узнаём их по имени пакета: «Имя_код!App».
            return add(name, f"{APPS_FOLDER}\\{app}", target or app.partition("_")[0])
    raise ProgramError("Эта программа больше не установлена.")


def add(name, target, window):
    if name in words():
        raise ProgramError(f"{name} уже есть в списке.")
    settings.save(programs={**custom(), name: {"open": target, "window": window}})
    return name


def add_file(path):
    return add(Path(path).stem, path, path if path.lower().endswith(".exe") else "")


def remove(name):
    """Убирает добавленную программу или сайт вместе с прозвищем и монитором. Саму программу не трогает."""
    saved = settings.read()
    changes = {}
    for key in ("programs", "sites", "nicknames", "monitors"):
        if name in saved.get(key, {}):
            changes[key] = {item: value for item, value in saved[key].items() if item != name}
    settings.save(**changes)


def default_monitor(name):
    return settings.read().get("monitors", {}).get(name, DEFAULT_MONITOR)


def set_monitor(name, number):
    settings.save(monitors={**settings.read().get("monitors", {}), name: number})


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("full", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def monitor_info(handle):
    info = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    user32.GetMonitorInfoW(wintypes.HMONITOR(handle), ctypes.byref(info))
    return info


def monitors():
    """Мониторы по порядку: первый всегда основной, остальные слева направо."""
    handles = []
    user32.EnumDisplayMonitors(None, None, MonitorCallback(lambda h, *_: handles.append(h) or 1), 0)

    def order(handle):
        info = monitor_info(handle)
        return not info.flags & 1, info.full.left
    return sorted(handles, key=order)


def window_rect(window):
    rect = wintypes.RECT()
    user32.GetWindowRect(wintypes.HWND(window), ctypes.byref(rect))
    return rect


def owns(window, name, path, title):
    """Принадлежит ли окно с заголовком title и файлом path программе name."""
    window, path = window.lower(), path.lower()
    if not window:
        return False
    if "\\" in window:  # полный путь: сам файл или его сосед, если программа открывает окно другим файлом
        folder = window.rpartition("\\")[0] + "\\"
        shared = folder.startswith(os.environ["SYSTEMROOT"].lower())
        return path == window or not shared and path.startswith(folder)
    if window.endswith(".exe"):
        return path.endswith("\\" + window)
    # Приложение из магазина. Окна старых приложений рисует сама Windows, их узнаём по заголовку.
    return f"\\{window}_" in path or path.endswith("\\applicationframehost.exe") and name.lower() in title.lower()


def program_windows(window, name=""):
    """Видимые окна программы {окно: площадь}, верхние первыми."""
    found = {}
    paths = {}

    def check(handle, _):
        style = user32.GetWindowLongW(wintypes.HWND(handle), -20)
        if user32.IsWindowVisible(wintypes.HWND(handle)) and not user32.GetWindow(handle, 4) \
                and not style & OVERLAY_STYLES:
            title = ctypes.create_unicode_buffer(200)
            user32.GetWindowTextW(wintypes.HWND(handle), title, 200)
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(wintypes.HWND(handle), ctypes.byref(owner))
            if owner.value not in paths:
                try:
                    paths[owner.value] = psutil.Process(owner.value).exe()
                except (psutil.Error, OSError):
                    paths[owner.value] = ""
            # Окошко обновления Discord пропускаем: главное окно откроется после него.
            if title.value and "Updater" not in title.value and title.value != "Program Manager" \
                    and owns(window, name, paths[owner.value], title.value):
                rect = window_rect(handle)
                found[handle] = (rect.right - rect.left) * (rect.bottom - rect.top)
        return 1

    user32.EnumWindows(WindowCallback(check), 0)
    return found


def main_window(window, name=""):
    """Самое большое видимое окно программы или None."""
    found = program_windows(window, name)
    return max(found, key=found.get, default=None)


def is_on(window, monitor):
    return user32.MonitorFromWindow(window, 2) == monitor


def is_fullscreen(window):
    """Занимает ли окно весь монитор вместе с панелью задач, как видео или игра."""
    before = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    rect, full = window_rect(window), monitor_info(user32.MonitorFromWindow(window, 2)).full
    user32.SetThreadDpiAwarenessContext(before)
    return bytes(rect) == bytes(full)


def activate(window):
    """Делает окно активным. Windows разрешает это не всегда, поэтому возвращает, удалось ли."""
    if user32.IsIconic(wintypes.HWND(window)):
        user32.ShowWindow(wintypes.HWND(window), SW_RESTORE)
    # Право сменить активное окно есть у потока, который сейчас получает ввод.
    current = user32.GetWindowThreadProcessId(wintypes.HWND(user32.GetForegroundWindow()), None)
    own = ctypes.windll.kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(own, current, True)
    user32.SetForegroundWindow(wintypes.HWND(window))
    user32.AttachThreadInput(own, current, False)
    time.sleep(0.2)
    return user32.GetForegroundWindow() == window


def unminimize(window):
    """Разворачивает свёрнутое окно и по возможности не забирает фокус."""
    placement = (ctypes.c_uint * 11)(44)  # WINDOWPLACEMENT: размер, флаги, состояние, координаты
    user32.GetWindowPlacement(wintypes.HWND(window), ctypes.byref(placement))
    was_maximized = placement[1] & 2
    # Вернуть окно сразу на весь экран Windows умеет только вместе с фокусом.
    user32.ShowWindow(wintypes.HWND(window), SW_RESTORE if was_maximized else SW_SHOW_NO_ACTIVATE)


def move(window, monitor):
    """Переносит окно в центр монитора. Развёрнутое на весь экран остаётся развёрнутым."""
    handle = wintypes.HWND(window)
    maximized = user32.IsZoomed(handle)
    if maximized:
        user32.ShowWindow(handle, SW_RESTORE)
    work = monitor_info(monitor).work
    # Второй проход нужен при разном масштабе мониторов: после переноса окно меняет размер.
    for _ in range(2):
        rect = window_rect(window)
        width = min(rect.right - rect.left, work.right - work.left)
        height = min(rect.bottom - rect.top, work.bottom - work.top)
        user32.SetWindowPos(
            window, None, work.left + (work.right - work.left - width) // 2,
            work.top + (work.bottom - work.top - height) // 2, width, height, NO_ACTIVATE)
        time.sleep(0.1)
    if maximized:
        user32.ShowWindow(handle, SW_MAXIMIZE)


class Placement(threading.Thread):
    """Ждёт окно, которое вернёт find, показывает его поверх других и держит на нужном мониторе.

    Потом вызывает then. Метод cancel останавливает всё это.
    """

    def __init__(self, find, monitor, then=lambda: None):
        super().__init__(daemon=True)
        self.find, self.monitor, self.then = find, monitor, then
        self.window = None  # окно, которое показали
        self.stopped = threading.Event()
        self.start()

    def cancel(self):
        self.stopped.set()
        self.join(1)

    def run(self):
        # Координаты в настоящих пикселях, иначе при разном масштабе окно промахнётся.
        user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        self._place()
        if not self.stopped.is_set():
            self.then()

    def _place(self):
        deadline = time.monotonic() + WAIT_SECONDS
        stable_since = None
        while time.monotonic() < deadline and not self.stopped.is_set():
            window = self.find()
            if window is None:
                stable_since = None
            else:
                if user32.IsIconic(wintypes.HWND(window)):
                    unminimize(window)
                if not is_on(window, self.monitor) and not is_fullscreen(window):
                    move(window, self.monitor)
                    stable_since = None
                if window != self.window:
                    user32.SetWindowPos(window, TOPMOST, 0, 0, 0, 0, KEEP_PLACE)
                    user32.SetWindowPos(window, NOT_TOPMOST, 0, 0, 0, 0, KEEP_PLACE)
                    self.window = window
                stable_since = stable_since or time.monotonic()
                if time.monotonic() - stable_since > STABLE_SECONDS:
                    return
            self.stopped.wait(0.25)


def windows_above(window):
    """Обычные окна, которые лежат поверх этого, ближайшее первым."""
    above = []

    def check(handle, _):
        if handle == window:
            return 0
        style = user32.GetWindowLongW(wintypes.HWND(handle), -20)
        if is_shown(handle) and not style & (OVERLAY_STYLES | 8):  # 8: всегда поверх остальных
            above.insert(0, handle)
        return 1
    user32.EnumWindows(WindowCallback(check), 0)
    return above


def is_shown(window):
    handle = wintypes.HWND(window)
    return bool(user32.IsWindowVisible(handle)) and not user32.IsIconic(handle)


def remember_place(window):
    """Запоминает, где и как стоит окно. Возвращает функцию, которая вернёт его обратно."""
    handle = wintypes.HWND(window)
    context = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    placement = (ctypes.c_uint * 11)(44)
    user32.GetWindowPlacement(handle, ctypes.byref(placement))
    rect, minimized, maximized = window_rect(window), user32.IsIconic(handle), user32.IsZoomed(handle)
    user32.SetThreadDpiAwarenessContext(context)
    above, active = windows_above(window), user32.GetForegroundWindow()

    def put_back():
        was_active = user32.GetForegroundWindow() == window
        context = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if minimized:
            placement[2] = SW_SHOW_MINIMIZED_NO_ACTIVATE
            user32.SetWindowPlacement(handle, ctypes.byref(placement))
        elif bytes(window_rect(window)) != bytes(rect):
            if maximized:
                placement[2] = SW_SHOW_NO_ACTIVATE
                user32.SetWindowPlacement(handle, ctypes.byref(placement))
                user32.ShowWindow(handle, SW_MAXIMIZE)
            else:
                if not is_shown(window) or user32.IsZoomed(handle):
                    user32.ShowWindow(handle, SW_SHOW_NO_ACTIVATE)
                for _ in range(2):  # при разном масштабе мониторов размер меняется после переноса
                    user32.SetWindowPos(window, None, rect.left, rect.top, rect.right - rect.left,
                                        rect.bottom - rect.top, NO_ACTIVATE)
        user32.SetThreadDpiAwarenessContext(context)
        cover = next((other for other in above if is_shown(other)), None)
        if cover and not minimized:
            user32.SetWindowPos(window, cover, 0, 0, 0, 0, KEEP_PLACE)
        if was_active and active and active != window and is_shown(active):
            activate(active)  # иначе печатали бы в окно, которого уже не видно
    return put_back


def close(window, name):
    """Просит окно закрыться, как крестик. Если есть несохранённое, программа сама об этом спросит."""
    if not user32.PostMessageW(wintypes.HWND(window), WM_CLOSE, None, None):
        raise ProgramError(f"{name} не даёт закрыть своё окно.")


def close_later(name, find):
    """Программа ещё открывается: ждёт её окно и закрывает, если её не запустят снова."""
    closing[name] = stopped = threading.Event()

    def wait():
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and not stopped.wait(0.25):
            window = find()
            if window:
                user32.PostMessageW(wintypes.HWND(window), WM_CLOSE, None, None)
                break
        if closing.get(name) is stopped:
            del closing[name]
    threading.Thread(target=wait, daemon=True).start()


def undo_open(name, placement):
    """Закрывает программу, которую открыла команда."""
    was_waiting = placement.is_alive()
    placement.cancel()
    window = placement.window if placement.window and user32.IsWindowVisible(placement.window) \
        else placement.find()
    if window:
        close(window, name)
    elif was_waiting:
        close_later(name, placement.find)
    else:
        return f"{name} уже закрыт."
    return f"Закрываю {name}."


def undo_show(name, placement, put_back):
    """Возвращает на место окно, которое было открыто и до команды."""
    placement.cancel()
    put_back()
    return f"Вернул {name} как было."


def is_lazy():
    """Включён ли режим лежебоки: всё открывается на первом мониторе."""
    return bool(settings.read().get("lazy"))


def set_lazy(lazy):
    if lazy != is_lazy():
        settings.save(lazy=lazy)
        undo.add(lambda: set_lazy(not lazy))
    return "Режим лежебоки включён: открываю всё на первом мониторе." if lazy \
        else "Режим лежебоки выключен: мониторы снова обычные."


def choose_monitor(name, number):
    """Монитор для программы или сайта и приписка к ответу, если названного монитора нет."""
    screens = monitors()
    wanted = number or (1 if is_lazy() else default_monitor(name))
    missing = number and number > len(screens)
    note = f" Монитора {number} нет, поэтому на последнем." if missing else ""
    return screens[min(wanted, len(screens)) - 1], note


def launch(name, number=None):
    """Открывает программу или показывает уже открытую. Без number монитор берётся из настроек."""
    if name in STORE_APPS:
        target = f"{APPS_FOLDER}\\{STORE_APPS[name]}"
        window = BUILT_IN[name][0]
    elif name in BUILT_IN:
        target = next((path for menu in MENUS for path in menu.rglob(f"{name}.lnk")), None)
        window = BUILT_IN[name][0]
    else:
        program = custom()[name]
        target, window = program["open"], program["window"]
    if target is None:
        raise ProgramError(f"Не нашёл {name} в меню «Пуск».")
    monitor, note = choose_monitor(name, number)
    # Многие игры ищут свои файлы в текущей папке, поэтому запускаем из папки программы.
    folder = {"cwd": os.path.dirname(target)} if os.path.isfile(target) else {}
    # Открытую программу второй раз не запускаем: place только покажет её окно. Свёрнутую
    # в значок у часов запускаем, тогда она сама откроет окно.
    opened = main_window(window, name) if window else None
    is_open = opened is not None
    waiting = closing.pop(name, None)  # уже открывается, но после «отмены» закрылась бы
    if waiting:
        waiting.set()
    try:
        if not is_open and not waiting:
            os.startfile(target, **folder)
    except OSError:
        raise ProgramError(f"Не удалось запустить {name}. Возможно, программу удалили или перенесли.")
    if window:
        put_back = remember_place(opened) if is_open else None
        placement = Placement(lambda: main_window(window, name), monitor)
        if is_open:
            undo.add(lambda: undo_show(name, placement, put_back))
        else:
            undo.add(lambda: undo_open(name, placement))
    else:
        undo.fail(f"Не знаю, какое окно у {name}. Закройте его сами.")
    return ("Показываю" if is_open else "Открываю") + f" {name}.{note}"
