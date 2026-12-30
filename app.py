"""Окно «Шёпота» в стиле Liquid Glass. Сами команды живут в shepot.py."""

import ctypes
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from pathlib import Path

import comtypes
import webview
from comtypes import COMError
from webview.platforms.edgechromium import EdgeChrome

import clr  # noqa: F401  (pythonnet, открывает доступ к .NET)

clr.AddReference("System.Drawing")
clr.AddReference("System.Windows.Forms")
from System import Action
from System.Drawing import Color
from System.Windows.Forms import CloseReason

import background
import commands
import games
import programs
import settings
import shepot
import sites
import voice

# В exe файлы лежат во временной папке PyInstaller, при обычном запуске рядом с app.py.
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))


LAUNCHABLE = {"programs": programs, "sites": sites}


class Api:
    """Методы, которые вызывает ui.html."""

    def __init__(self):
        # Один поток: команды идут по очереди, а звуковой COM инициализируется один раз.
        self._worker = ThreadPoolExecutor(1, initializer=comtypes.CoInitialize)

    def execute(self, text):
        if text.strip().lower() == "выход":
            shell.quit()
            return ""
        return self._worker.submit(shepot.execute, text).result()

    def volume(self):
        return self._worker.submit(shepot.get_volume).result()

    def minimize(self):
        webview.windows[0].minimize()

    def close(self):
        """Крестик прячет окно в значок у часов, «Шёпот» продолжает слушать."""
        shell.hide()

    def start_voice(self):
        """Вызывается один раз, когда страница готова показывать сообщения."""
        self._listener = voice.Listener(self.execute_voice, show, shell.show_state)

    def name(self):
        return self._listener.name.capitalize()

    def set_name(self, name):
        return self._listener.set_name(name)

    def microphones(self):
        """Микрофоны для вкладки: [{name, note, chosen}]. Пустое имя значит «как в Windows»."""
        try:
            names = self._worker.submit(voice.microphones).result()
            chosen = settings.read().get("microphone") or ""
        except (OSError, COMError, settings.SettingsError):
            return []
        rows = [{"name": "", "note": names[0] if names else "микрофон не найден", "chosen": not chosen}]
        rows += [{"name": name, "note": "", "chosen": name == chosen} for name in names]
        if chosen and chosen not in names:
            rows.append({"name": chosen, "note": "Не подключён, слушаю основной", "chosen": True})
        return rows

    def set_microphone(self, name):
        return self._change(lambda: self._listener.set_microphone(name or None) or "Микрофон выбран.")

    def level(self):
        return self._listener.level

    def sound_settings(self):
        os.startfile("ms-settings:sound")

    def items(self, tab):
        """Список для вкладки «commands», «games», «programs» или «sites» либо текст ошибки."""
        try:
            if tab == "commands":
                return commands.list_commands()
            return games.list_games() if tab == "games" else games.list_launchable(LAUNCHABLE[tab])
        except (games.GameError, settings.SettingsError) as error:
            return str(error)

    def set_nickname(self, number, nickname):
        """Возвращает текст ошибки или пустую строку."""
        try:
            if number.startswith(commands.PREFIX):
                commands.check_nickname(number.removeprefix(commands.PREFIX), nickname)
            games.set_nickname(number, nickname)
        except (commands.CommandNameError, games.GameError, settings.SettingsError) as error:
            return str(error)
        return ""

    def available_programs(self):
        return self._worker.submit(programs.available).result()

    def add_program(self, number):
        """Добавляет программу и возвращает ответ для пользователя."""
        return self._change(lambda: f"{programs.add_app(number)}: добавлено.")

    def add_file(self):
        """Предлагает выбрать файл. Пустая строка, если пользователь передумал."""
        chosen = webview.windows[0].create_file_dialog(
            webview.FileDialog.OPEN, file_types=("Программы и ярлыки (*.exe;*.lnk;*.url;*.bat)",))
        return self._change(lambda: f"{programs.add_file(chosen[0])}: добавлено.") if chosen else ""

    def add_site(self, name, address):
        return self._change(lambda: f"{sites.add(name, address)}: добавлено.")

    def browser(self):
        return self._change(lambda: sites.browser()[0])

    def next_browser(self):
        return self._change(sites.next_browser)

    def remove_program(self, name):
        return self._change(lambda: programs.remove(name) or f"{name}: убрано из списка.")

    def set_monitor(self, name, number):
        return self._change(lambda: programs.set_monitor(name, number) or "")

    def _change(self, action):
        try:
            return self._worker.submit(action).result()
        except (programs.ProgramError, sites.SiteError, settings.SettingsError) as error:
            return str(error)

    def execute_voice(self, text):
        return self._worker.submit(shepot.run, text).result()


def show(text):
    """Выводит сообщение голосового ввода в окно и в консоль, если она есть."""
    if not getattr(sys, "frozen", False):  # у exe консоли нет
        print(text, flush=True)
    shell.show_message(text)


class Shell:
    """Окно и значок у часов: показать, спрятать, выйти.

    Методы вызываются из фоновых потоков, иначе они остановили бы само окно.
    """

    def __init__(self):
        self.window = None
        self.tray = None
        self.hidden = background.ARGUMENT in sys.argv
        self.quitting = False
        self.message = ""
        self._switching = threading.Lock()

    def ready(self):
        """Страница загружена: добавляет значок у часов."""
        form = self.window.native
        make_glass()

        def closing(_, event):  # Alt+F4 и «Закрыть окно» на панели задач
            if not self.quitting and event.CloseReason == CloseReason.UserClosing:
                event.Cancel = True
                threading.Thread(target=self.hide, daemon=True).start()

        def add_tray():
            form.FormClosing += closing
            self.tray = background.Tray(form, self.open, self.quit)
        form.Invoke(Action(add_tray))
        if self.hidden:
            self._sleep_page()

    def show_message(self, text):
        self.message = text
        if self.tray:
            self.tray.set_tip(text)
        if not self.hidden:  # спящая страница не ответит
            self.window.evaluate_js(f"showVoice({json.dumps(text)})")

    def show_state(self, state):
        if self.tray:
            self.tray.set_state(state)

    def hide(self):
        with self._switching:
            if self.hidden:
                return
            self.hidden = True
            self._show_page(False)
            self.window.hide()
        if not settings.read().get("tray_hint"):
            self.tray.notify("Я работаю в фоне. Окно открывается по этому значку, выход тоже здесь.")
            settings.save(tray_hint=True)
        self._sleep_page()

    def _sleep_page(self):
        """Усыпляет спрятанную страницу, чтобы она не занимала память и процессор."""
        time.sleep(2)  # даём закончиться вызовам, которые страница уже начала
        with self._switching:
            if self.hidden and not self.quitting:
                view = self.window.native.browser.webview
                view.Invoke(Action(lambda: view.CoreWebView2.TrySuspendAsync()))

    def _show_page(self, visible):
        """Страница не замечает, что окно спрятано, а засыпает и просыпается только вместе с видимостью."""
        view = self.window.native.browser.webview
        view.Invoke(Action(lambda: setattr(view, "Visible", visible)))

    def open(self):
        with self._switching:
            if self.hidden:
                self.window.show()
                self._show_page(True)
                self.hidden = False
        self.window.restore()  # могло быть свёрнуто на панель задач
        programs.activate(self.window.native.Handle.ToInt64())
        self.window.evaluate_js(f"showVoice({json.dumps(self.message)})")

    def quit(self):
        self.quitting = True
        self.tray.remove()
        self.window.destroy()


shell = Shell()


class AccentPolicy(ctypes.Structure):
    _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int),
                ("color", ctypes.c_uint), ("animation", ctypes.c_int)]


class CompositionData(ctypes.Structure):
    _fields_ = [("attribute", ctypes.c_int), ("data", ctypes.c_void_p),
                ("size", ctypes.c_size_t)]


def make_glass():
    """Размывает рабочий стол за окном и скругляет углы средствами Windows."""
    form = webview.windows[0].native

    def paint_black():  # сквозь чёрный фон формы Windows показывает стекло
        form.BackColor = Color.Black

    form.Invoke(Action(paint_black))
    hwnd = wintypes.HWND(form.Handle.ToInt64())
    corner = ctypes.c_int(2)  # DWMWA_WINDOW_CORNER_PREFERENCE = 33, ROUND = 2
    ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner), 4)
    # ACRYLICBLURBEHIND = 4, цвет в формате ABGR: тёмная тонировка, чтобы текст читался.
    accent = AccentPolicy(4, 0, 0xB02A1A14, 0)
    data = CompositionData(19, ctypes.addressof(accent), ctypes.sizeof(accent))
    ctypes.windll.user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data))


def main():
    if background.already_running(shell.open):
        os._exit(0)
    try:
        background.apply_autostart()
    except (OSError, settings.SettingsError):
        pass  # не мешает работе, переключатель в меню значка покажет ошибку
    if shell.hidden:
        # pywebview сам показывает прозрачное окно при загрузке страницы, в фоне это не нужно.
        EdgeChrome.on_navigation_start = lambda *_: None
    shell.window = window = webview.create_window(
        "Шёпот", str(ROOT / "ui.html"), js_api=Api(),
        width=436, height=552, resizable=False,
        frameless=True, easy_drag=False, transparent=True, hidden=shell.hidden,
    )
    window.events.shown += make_glass
    window.events.loaded += shell.ready
    webview.start()
    os._exit(0)  # не ждём потоки, которые слушают микрофон


if __name__ == "__main__":
    main()
