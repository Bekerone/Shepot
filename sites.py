"""Сайты: показывает открытую вкладку или открывает новую в выбранном браузере."""

import subprocess
import winreg
from urllib.parse import urlsplit

import programs
import settings
import tabs
import undo

# «Вич» — это то, как модель часто слышит «твич». Остальные сайты пользователь добавляет сам.
BUILT_IN = {
    "YouTube": ("https://www.youtube.com", ["ютуб", "ютюб"]),
    "Twitch": ("https://www.twitch.tv", ["твич", "вич"]),
}
# Части заголовка, по которым узнаём вкладку, если сайт пишет своё имя внутри фразы: {сайт: (части)}.
TITLE_PARTS = {}


class SiteError(Exception):
    """Ошибка, текст которой показываем пользователю."""


def custom():
    """Добавленные сайты: {название: адрес}."""
    saved = settings.read().get("sites")
    return saved if isinstance(saved, dict) else {}


def words():
    """Все сайты и слова, на которые они отзываются помимо названия."""
    return {**{name: [] for name in custom()}, **{name: spoken for name, (_, spoken) in BUILT_IN.items()}}


def add(name, address):
    address = address.strip()
    if "://" not in address:
        address = "https://" + address
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
    except ValueError:
        host = ""
    if not host or " " in address or parts.scheme not in ("http", "https") or "." not in host and host != "localhost":
        raise SiteError("Не понял адрес. Пример: twitch.tv")
    name = " ".join(name.split()) or host.removeprefix("www.")
    if name in words() or name in programs.words():
        raise SiteError(f"{name} уже есть в списке.")
    settings.save(sites={**custom(), name: address})
    return name


def browsers():
    """Установленные браузеры: {название: путь к exe}."""
    found = {}
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            clients = winreg.OpenKey(root, r"SOFTWARE\Clients\StartMenuInternet")
        except OSError:
            continue
        with clients:
            for i in range(winreg.QueryInfoKey(clients)[0]):
                key = winreg.EnumKey(clients, i)
                try:
                    name = winreg.QueryValue(clients, key)
                    command = winreg.QueryValue(clients, key + r"\shell\open\command")
                except OSError:
                    continue
                path = command.split('"')[1] if command.startswith('"') else command
                if path.lower().endswith(".exe") and "iexplore" not in path.lower():
                    found[name or key] = path
    return found


def default_browser():
    """Путь к браузеру по умолчанию или None."""
    choice = r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, choice) as key:
            program = winreg.QueryValueEx(key, "ProgId")[0]
        return winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, program + r"\shell\open\command").split('"')[1]
    except (OSError, IndexError):
        return None


def browser():
    """Возвращает (название, путь) выбранного браузера.

    Пока выбора нет, берёт открытый сейчас и запоминает его, а если все закрыты, то браузер по умолчанию.
    """
    installed = browsers()
    if not installed:
        raise SiteError("Не нашёл ни одного браузера.")
    chosen = settings.read().get("browser")
    if chosen in installed:
        return chosen, installed[chosen]
    for name, path in installed.items():
        if programs.main_window(path):
            settings.save(browser=name)
            return name, path
    default = (default_browser() or "").lower()
    return next(((name, path) for name, path in installed.items() if path.lower() == default),
                next(iter(installed.items())))


def next_browser():
    """Переключает на следующий установленный браузер и возвращает его название."""
    names = sorted(browsers())
    name = names[(names.index(browser()[0]) + 1) % len(names)]
    settings.save(browser=name)
    return name


def site_host(address):
    return (urlsplit(address).hostname or "").removeprefix("www.")


def labels(name, address):
    """Как сайт подписывает свои вкладки. Для встроенных важны заглавные буквы, чтобы не принять
    за YouTube страницу поиска «youtube - Google Search»."""
    host = site_host(address)
    return {name} if name in BUILT_IN else {name.lower(), host, host.partition(".")[0]}


def show_open_tab(path, name, address):
    """Ищет сайт среди открытых вкладок. Возвращает окно, в котором он теперь показан, или None."""
    return next((window for window in programs.program_windows(path)
                 if tabs.show(window, labels(name, address), site_host(address), TITLE_PARTS.get(name, ()))), None)


def open_tab(command, path, address, monitor):
    """Открывает новую вкладку в уже открытом окне. Возвращает это окно или None, если его ещё нет."""
    windows = list(programs.program_windows(path))
    # Лучше окно без видео на весь экран и уже стоящее на нужном мониторе.
    best = min(windows, default=None, key=lambda window: (
        programs.is_fullscreen(window), not programs.is_on(window, monitor)))
    # Браузер добавляет вкладку в окно, которым пользовались последним: оно выше остальных.
    if best is not None and best != windows[0] and not programs.activate(best):
        best = windows[0]
    subprocess.Popen([*command, address])
    return best


def launch(name, number=None):
    address = BUILT_IN[name][0] if name in BUILT_IN else custom()[name]
    _, path = browser()
    monitor, note = programs.choose_monitor(name, number)
    before = {window: (programs.remember_place(window), *tabs.snapshot(window))
              for window in programs.program_windows(path)}
    window = show_open_tab(path, name, address)
    answer = "Показываю" if window else "Открываю"
    if window is None:
        try:
            window = open_tab([path], path, address, monitor)
        except OSError:
            raise SiteError("Не удалось запустить браузер.")
    find = lambda: window or programs.main_window(path)

    def remember():
        if answer == "Открываю" and find():
            tabs.remember_opened(find(), site_host(address))
    placement = programs.Placement(find, monitor, remember)

    def go_back():
        placement.cancel()
        shown = window or placement.window
        put_back, selected, old = before.get(shown, (None, None, set()))
        if answer == "Открываю" and not (shown and tabs.close_new(
                shown, old, site_host(address), labels(name, address), TITLE_PARTS.get(name, ()))):
            raise undo.UndoError(f"Не нашёл новую вкладку {name}. Закройте её сами.")
        if put_back:
            tabs.select(shown, selected)
            put_back()
        return f"Закрыл вкладку {name}." if answer == "Открываю" else f"Вернул {name} как было."
    undo.add(go_back)
    return f"{answer} {name}.{note}"
