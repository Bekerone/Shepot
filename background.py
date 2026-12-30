"""Работа в фоне: значок у часов, автозапуск и защита от второй копии."""

import ctypes
import sys
import threading
import winreg
import zlib

import clr

clr.AddReference("System.Drawing")
clr.AddReference("System.Windows.Forms")
from System import Action
from System.Drawing import Bitmap, Color, Graphics, Icon, SolidBrush
from System.Drawing.Drawing2D import SmoothingMode
from System.Windows.Forms import (
    ContextMenuStrip, MouseButtons, NotifyIcon, SystemInformation, ToolStripMenuItem)

import settings

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Shepot"
ARGUMENT = "--background"  # запуск сразу в значок, без окна
COLORS = {
    "idle": (128, 132, 142),      # серый: ждёт имя
    "listening": (45, 125, 255),  # синий: услышал имя и слушает команду
    "done": (30, 175, 85),        # зелёный: выполнил
    "failed": (230, 55, 60),      # красный: не понял или не получилось
}
RESULT_SECONDS = 5  # сколько держится зелёный и красный
MAX_TIP = 63               # длиннее подсказку у значка Windows не принимает


def draw_icon(color):
    """Цветной круг с полосками звука, под размер значков у часов."""
    size = SystemInformation.SmallIconSize.Width
    bitmap = Bitmap(size, size)
    canvas = Graphics.FromImage(bitmap)
    canvas.SmoothingMode = SmoothingMode.AntiAlias
    canvas.FillEllipse(SolidBrush(Color.FromArgb(*color)), 0, 0, size - 1, size - 1)
    width = max(2, round(size / 8))
    for i, height in enumerate((0.3, 0.6, 0.4)):  # высота полосок в долях значка
        left = round(size / 2 - width * 2.5) + i * width * 2
        bar = round(size * height)
        canvas.FillRectangle(SolidBrush(Color.White), left, (size - bar) // 2, width, bar)
    canvas.Dispose()
    return Icon.FromHandle(bitmap.GetHicon())


class Tray:
    """Значок у часов. Создавать в потоке окна. Обработчики запускаются в отдельных потоках."""

    def __init__(self, form, on_open, on_quit):
        self._form = form
        self._icon = NotifyIcon()
        self._icons = {state: draw_icon(color) for state, color in COLORS.items()}
        self._icon.Icon = self._icons["idle"]
        self._timer = None
        self._icon.Text = "Шёпот"
        menu = ContextMenuStrip()
        menu.Items.Add(self._item("Открыть", on_open))
        self._autostart = self._item("Запускать вместе с Windows", self._toggle_autostart)
        self._autostart.Checked = autostart_enabled()
        menu.Items.Add(self._autostart)
        menu.Items.Add(self._item("Выход", on_quit))
        self._icon.ContextMenuStrip = menu

        def click(_, event):
            if event.Button == MouseButtons.Left:
                threading.Thread(target=on_open, daemon=True).start()
        self._icon.MouseClick += click
        self._icon.Visible = True

    def _item(self, text, action):
        item = ToolStripMenuItem(text)
        item.Click += lambda *_: threading.Thread(target=action, daemon=True).start()
        return item

    def _toggle_autostart(self):
        try:
            set_autostart(not autostart_enabled())
        except (OSError, settings.SettingsError):
            self.notify("Не удалось изменить автозапуск.")
        self._run(lambda: setattr(self._autostart, "Checked", autostart_enabled()))

    def _run(self, action):
        self._form.BeginInvoke(Action(action))

    def set_state(self, state):
        """Меняет цвет значка. Результат команды через несколько секунд сменяется серым."""
        if self._timer:
            self._timer.cancel()
        self._run(lambda: setattr(self._icon, "Icon", self._icons[state]))
        if state in ("done", "failed"):
            self._timer = threading.Timer(RESULT_SECONDS, self.set_state, ["idle"])
            self._timer.daemon = True
            self._timer.start()

    def set_tip(self, text):
        """Последнее сообщение видно, если навести мышь на значок."""
        tip = text if len(text) <= MAX_TIP else text[:MAX_TIP - 1] + "…"
        self._run(lambda: setattr(self._icon, "Text", tip))

    def notify(self, text):
        self._run(lambda: self._icon.ShowBalloonTip(5000, "Шёпот", text, 0))

    def remove(self):
        """Без этого значок остаётся у часов, пока на него не наведут мышь."""
        self._form.Invoke(Action(self._icon.Dispose))


def autostart_enabled():
    return settings.read().get("autostart", True) is True


def apply_autostart():
    """Приводит автозапуск Windows к настройке. Путь обновляется, если exe перенесли."""
    if not getattr(sys, "frozen", False):
        return  # из исходников в автозапуск не прописываемся
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if autostart_enabled():
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" {ARGUMENT}')
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def set_autostart(enabled):
    settings.save(autostart=enabled)
    apply_autostart()


def already_running(on_second_launch):
    """Если «Шёпот» уже работает, просит его показать окно и возвращает True.

    Иначе запоминает on_second_launch: она вызовется, когда программу запустят ещё раз.
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.restype = ctypes.c_void_p
    name = f"Local\\Shepot-{zlib.crc32(str(settings.FOLDER).lower().encode()):08x}"
    signal = ctypes.c_void_p(kernel32.CreateEventW(None, False, False, name))
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if ARGUMENT not in sys.argv:
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # иначе окно откроется позади других
            kernel32.SetEvent(signal)
        return True

    def wait():
        while kernel32.WaitForSingleObject(signal, -1) == 0:
            on_second_launch()
    threading.Thread(target=wait, daemon=True).start()
    return False
