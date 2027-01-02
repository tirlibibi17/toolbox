"""
toolbox.py - keeps a list of small Windows tools up to date.

Each tool is published as GitHub releases with an Inno Setup installer. Toolbox
compares the version installed on this PC with the latest release, shows the
result in one window, and installs or updates the tools on request.

  * Runs hidden with an icon in the notification area. An orange dot means
    that updates are waiting. Click the icon to open the window.
  * The list of tools is tools.json in Toolbox's own repository, so every PC
    gets the same list. A copy is kept for when GitHub cannot be reached.
  * Tools in private repositories come from a second list, tools.json in a
    private repository. It is chosen on each PC, with a GitHub token that is
    kept in Windows Credential Manager ("Private tools..." in the tray menu).
  * The installed version is the one shown in Windows' "Installed apps".
  * Installers are checked against the SHA256SUMS.txt file of their release.

Requirements: Windows 10 or 11, Python 3.9+, pip install -r requirements.txt
Run:          pythonw toolbox.py           (--tray: do not open the window)
Files:        %APPDATA%\\Toolbox (settings, copy of the list, log)
Tests (CI):   python toolbox.py --smoketest

Threads: Tk runs in the main thread, the tray icon in its own thread, and one
worker thread checks and installs, one job at a time.
"""

import concurrent.futures
import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
import urllib.request
import webbrowser
import winreg
from tkinter import messagebox, ttk

import pywintypes
import win32api
import win32con
import win32cred
import win32gui
import win32process
import win32timezone  # noqa: F401 (win32cred needs it; PyInstaller would miss it)

from updater import (GitHubError, Releases, Updater, clean_child_env, github_get,
                     parse_version)

APP_NAME = "Toolbox"
REPO = "tirlibibi17/toolbox"
INSTALLER_NAME = "Toolbox-Setup-{version}.exe"   # release file name
LIST_URL = f"https://raw.githubusercontent.com/{REPO}/main/tools.json"
TOKEN_URL = "https://github.com/settings/personal-access-tokens"
TOKEN_NAME = "Toolbox: GitHub token"             # in Windows Credential Manager
PRIVATE_COPY = "private-tools.json"              # copy of the private list
MUTEX_NAME = "TirlibibiToolbox_SingleInstance"
TRAY_CLASS = "TirlibibiToolboxTray"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Toolbox"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
CHECK_INTERVAL_S = 6 * 3600
RETRY_INTERVAL_S = 600             # when GitHub could not be reached
FIRST_CHECK_DELAY_S = 5            # leave the network time to start

# toolbox_version.py is written by the release build (GitHub Actions)
try:
    from toolbox_version import __version__
except ImportError:
    __version__ = "dev"

FROZEN = getattr(sys, "frozen", False)    # packaged as an .exe (PyInstaller)
SCRIPT_PATH = sys.executable if FROZEN else os.path.abspath(__file__)
RESOURCES = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
FOLDER = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Toolbox")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.SetDllDirectoryW.argtypes = [wt.LPCWSTR]


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------
def path_of(name):
    return os.path.join(FOLDER, name)


def log(message):
    try:
        os.makedirs(FOLDER, exist_ok=True)
        path = path_of("toolbox.log")
        if os.path.exists(path) and os.path.getsize(path) > 512_000:
            os.replace(path, path + ".old")
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(message) + "\n")
    except OSError:
        pass


def write_file(name, text):
    os.makedirs(FOLDER, exist_ok=True)
    temporary = path_of(name + ".tmp")
    with open(temporary, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(temporary, path_of(name))


class Settings:
    """What is particular to this PC."""

    def __init__(self):
        self.hidden = set()       # repositories hidden on this PC
        self.notified = {}        # {repository: version already announced}
        self.private_list = ""    # repository of the private list, "" if none
        try:
            with open(path_of("config.json"), encoding="utf-8") as f:
                data = json.load(f)
            self.hidden = {str(repo) for repo in data.get("hidden", [])}
            self.notified = dict(data.get("notified", {}))
            self.private_list = str(data.get("private_list", ""))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            log(f"could not read the settings: {exc!r}")

    def save(self):
        try:
            write_file("config.json", json.dumps(
                {"hidden": sorted(self.hidden), "notified": self.notified,
                 "private_list": self.private_list}, indent=2))
        except OSError as exc:
            log(f"could not save the settings: {exc!r}")


def read_token():
    """The GitHub token for the private tools, or None."""
    try:
        blob = win32cred.CredRead(TOKEN_NAME, win32cred.CRED_TYPE_GENERIC)["CredentialBlob"]
        return blob.decode("utf-16-le") or None
    except pywintypes.error as exc:
        if exc.winerror != 1168:               # ERROR_NOT_FOUND
            log(f"could not read the token: {exc!r}")
        return None


def write_token(token):
    win32cred.CredWrite({
        "Type": win32cred.CRED_TYPE_GENERIC, "TargetName": TOKEN_NAME,
        "UserName": "token", "CredentialBlob": token,
        "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE}, 0)


def delete_token():
    try:
        win32cred.CredDelete(TOKEN_NAME, win32cred.CRED_TYPE_GENERIC, 0)
    except pywintypes.error as exc:
        if exc.winerror != 1168:
            raise


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------
class Tool:
    """One entry of tools.json, and what is known about it on this PC.

    token: only for the entries of the private list."""

    RULES = {
        "name": r".{1,60}",
        "repo": r"[\w.-]+/[\w.-]+",
        "installer": r"[\w.-]*\{version\}[\w.-]*\.exe",
        "app_id": r"[0-9A-Fa-f]{8}(-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}",
        "exe": r"[\w. -]+\.exe",
    }

    def __init__(self, entry, token=None):
        for key, rule in self.RULES.items():
            value = entry.get(key)
            if not isinstance(value, str) or not re.fullmatch(rule, value):
                raise ValueError(f'"{key}" is missing or wrong: {value!r}')
            setattr(self, key, value)
        self.description = str(entry.get("description", ""))
        self.releases = Releases(self.repo, self.installer, f"{APP_NAME}/{__version__}", log, token)
        self.private = token is not None
        self.installed = self.folder = None    # version and folder on this PC
        self.tag = None                        # latest release
        self.missing = []                      # files not attached to it yet
        self.error = None                      # why the check or installation failed
        self.busy = None                       # "Downloading...", "Installing..."

    @property
    def latest(self):
        return self.tag.lstrip("v") if self.tag else None

    def read_installed(self):
        """Reads the version from the entry that the installer leaves in Windows."""
        self.installed = self.folder = None
        name = rf"{UNINSTALL_KEY}\{{{self.app_id}}}_is1"
        for root, view in ((winreg.HKEY_CURRENT_USER, 0),
                           (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
                           (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY)):
            try:
                with winreg.OpenKey(root, name, 0, winreg.KEY_READ | view) as key:
                    self.installed = str(winreg.QueryValueEx(key, "DisplayVersion")[0])
                    self.folder = str(winreg.QueryValueEx(key, "InstallLocation")[0])
                return
            except OSError:
                continue

    def check(self):
        self.error = None
        self.read_installed()
        try:
            self.tag = self.releases.latest_tag()
            if self.tag and not parse_version(self.tag):
                raise ValueError(f"unexpected version: {self.tag}")
            self.missing = (self.releases.missing_files(self.tag)
                            if self.tag and self.status != "current" else [])
        except Exception as exc:               # offline, proxy, GitHub down...
            log(f"{self.name}: check failed: {exc!r}")
            self.error = f"Could not check: {exc}"

    @property
    def status(self):
        """"error", "none", "building", "absent", "outdated" or "current"."""
        if self.error:
            return "error"
        if not self.tag:
            return "none"
        if not self.installed:
            return "building" if self.missing else "absent"
        if (parse_version(self.installed) or (0, 0, 0)) >= parse_version(self.tag):
            return "current"
        return "building" if self.missing else "outdated"

    @property
    def can_install(self):
        """An installation can be tried, also again after one that failed."""
        if self.busy or self.missing or not self.tag or not parse_version(self.tag):
            return False
        return (parse_version(self.installed or "") or (0, 0, 0)) < parse_version(self.tag)

    @property
    def program(self):
        path = os.path.join(self.folder or "", self.exe)
        return path if self.folder and os.path.exists(path) else None

    def running(self):
        result = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {self.exe}", "/FO", "CSV", "/NH"],
            capture_output=True, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW)
        return self.exe.lower().encode() in result.stdout.lower()


def parse_tools(text, token=None):
    """tools.json -> [Tool]. A wrong entry is left out, not the whole list."""
    tools = []
    for entry in json.loads(text)["tools"]:
        try:
            tools.append(Tool(entry, token))
        except (ValueError, AttributeError) as exc:
            log(f"entry left out of the list: {exc}")
    return tools


def merge(public, private):
    """Both lists in one, by name. A tool that is in both counts as public."""
    known = {tool.repo.lower() for tool in public}
    return sorted(public + [tool for tool in private if tool.repo.lower() not in known],
                  key=lambda tool: tool.name.lower())


def download_list():
    """The list from GitHub, also copied to this PC. Raises when offline."""
    request = urllib.request.Request(LIST_URL, headers={
        "User-Agent": f"{APP_NAME}/{__version__}", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=20) as response:
        text = response.read().decode("utf-8")
    tools = parse_tools(text)
    write_file("tools.json", text)
    return tools


def read_private_list(repo, token):
    """Text and tools of the list in the private repository `repo`.

    Raises RuntimeError with a message for the user, or URLError offline."""
    try:
        with github_get(f"/repos/{repo}/contents/tools.json", token, f"{APP_NAME}/{__version__}",
                        "application/vnd.github.raw+json") as response:
            text = response.read().decode("utf-8")
    except GitHubError as exc:
        if exc.code == 404:
            raise RuntimeError(f"{repo} has no tools.json, or the token has no "
                               "access to this repository") from exc
        raise
    try:
        return text, parse_tools(text, token)
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"the tools.json file of {repo} is not valid: {exc!r}") from exc


def download_private_list(settings):
    """The private list, also copied to this PC. [] if this PC has none."""
    repo = settings.private_list
    if not repo:
        return []
    token = read_token()
    if not token:
        raise RuntimeError("the GitHub token is missing")
    text, tools = read_private_list(repo, token)
    if settings.private_list == repo:          # not disconnected in the meantime
        write_file(PRIVATE_COPY, text)
    return tools


def saved_private_list(settings):
    """The last private list downloaded."""
    if not settings.private_list:
        return []
    try:
        with open(path_of(PRIVATE_COPY), encoding="utf-8") as f:
            return parse_tools(f.read(), read_token() or "")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f"could not read the copy of the private list: {exc!r}")
    return []


def saved_list():
    """The last list downloaded, or the one packed with the app."""
    for path in (path_of("tools.json"), os.path.join(RESOURCES, "tools.json")):
        try:
            with open(path, encoding="utf-8") as f:
                return parse_tools(f.read())
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log(f"could not read {path}: {exc!r}")
    return []


def start_program(command):
    """Starts a program that must not inherit PyInstaller's private folders."""
    try:
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, close_fds=True,
                                env=clean_child_env())
    finally:
        if FROZEN:
            kernel32.SetDllDirectoryW(RESOURCES)


# --------------------------------------------------------------------------
# Worker thread
# --------------------------------------------------------------------------
class Worker(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.jobs = queue.Queue()
        self.checking = False
        self.checked_at = None                 # time of the last check
        self.private_error = None              # why the private list is not up to date

    def check(self):
        self.jobs.put(self._check)

    def install(self, tools):
        for tool in tools:
            tool.busy = "Waiting..."
        for tool in tools:
            self.jobs.put(lambda tool=tool: self._install(tool))
        self.app.changed()

    def run(self):
        next_check = time.time() + FIRST_CHECK_DELAY_S
        while True:
            try:
                job = self.jobs.get(timeout=min(30, max(0.1, next_check - time.time())))
            except queue.Empty:
                job = None
            if job is None and not self.app.smoke and time.time() >= next_check:
                job = self._check              # wall clock: also right after sleep
            if job is None:
                continue
            try:
                job()
            except Exception:
                self.app.fail("error in the worker:\n" + traceback.format_exc())
            if job == self._check:
                failed = self.private_error or any(tool.error for tool in self.app.tools)
                next_check = time.time() + (RETRY_INTERVAL_S if failed else CHECK_INTERVAL_S)

    def _check(self):
        self.checking = True
        self.app.changed()
        try:
            try:
                public = download_list()
            except Exception as exc:
                log(f"could not download the list, using the copy: {exc!r}")
                public = [tool for tool in self.app.tools if not tool.private]
            settings, self.private_error = self.app.settings, None
            try:
                private = download_private_list(settings)
            except Exception as exc:
                log(f"could not download the private list, using the copy: {exc!r}")
                self.private_error = str(exc)
                private = saved_private_list(settings)
            waiting = {tool.repo: tool for tool in self.app.tools if tool.busy}
            self.app.tools = [waiting.get(tool.repo, tool) for tool in merge(public, private)]
            tools = list(self.app.tools)
            if tools:
                with concurrent.futures.ThreadPoolExecutor(4) as pool:
                    list(pool.map(Tool.check, tools))
            self.checked_at = time.time()
            log("checked: " + ", ".join(
                f"{t.name} {t.installed or '-'}/{t.latest or '-'} {t.status}" for t in tools))
        finally:
            self.checking = False
            self.app.changed()
        self.app.announce()

    def _install(self, tool):
        try:
            tool.error = None
            new = not tool.installed
            tool.busy = "Downloading..."
            self.app.changed()
            path = tool.releases.download_installer(tool.tag)
            tool.busy = "Installing..."
            self.app.changed()
            if new:                            # let the user choose the options
                command = [path, "/SP-"]
            else:                              # keep the previous options
                command = [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"]
                if tool.running():
                    command.append("/RELAUNCH=1")
            log(f"{tool.name}: starting {command}")
            code = start_program(command).wait()
            tool.read_installed()
            log(f"{tool.name}: installer ended with code {code}, installed: {tool.installed}")
            if tool.installed != tool.latest and not (new and code in (2, 5)):   # 2, 5: cancelled
                raise RuntimeError(f"the installer ended with code {code}")
        except Exception as exc:
            log(f"{tool.name}: installation failed: {exc!r}")
            tool.error = f"Could not install: {exc}"
        finally:
            tool.busy = None
            self.app.changed()


# --------------------------------------------------------------------------
# Tray icon
# --------------------------------------------------------------------------
class Tray(threading.Thread):
    WM_TRAY = win32con.WM_APP + 1
    WM_STOP = win32con.WM_APP + 2
    WM_SHOW = win32con.WM_APP + 3              # sent by a second Toolbox
    NIN_BALLOONUSERCLICK = win32con.WM_USER + 5
    ID = 1

    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.hwnd = None
        self.ready = threading.Event()

    def run(self):
        try:
            self.taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
            wc = win32gui.WNDCLASS()
            wc.lpszClassName = TRAY_CLASS
            wc.lpfnWndProc = self.wndproc
            wc.hInstance = win32api.GetModuleHandle(None)
            win32gui.RegisterClass(wc)
            self.icons = {True: self.load_icon("updates.ico"), False: self.load_icon("toolbox.ico")}
            self.hwnd = win32gui.CreateWindow(wc.lpszClassName, APP_NAME, 0, 0, 0, 0, 0,
                                              0, 0, wc.hInstance, None)
            self.add()
        except Exception:
            self.app.fail("error in the tray icon:\n" + traceback.format_exc())
            return
        finally:
            self.ready.set()
        win32gui.PumpMessages()

    @staticmethod
    def load_icon(name):
        return win32gui.LoadImage(
            0, os.path.join(RESOURCES, "icons", name), win32con.IMAGE_ICON,
            win32api.GetSystemMetrics(win32con.SM_CXSMICON),
            win32api.GetSystemMetrics(win32con.SM_CYSMICON), win32con.LR_LOADFROMFILE)

    def data(self):
        count = len(self.app.outdated())
        tip = f"{APP_NAME}: " + (updates_text(count) if count else "no updates")
        return (self.hwnd, self.ID,
                win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
                self.WM_TRAY, self.icons[count > 0], tip)

    def add(self):
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self.data())
        except win32gui.error as exc:      # taskbar not ready: TaskbarCreated retries
            log(f"could not add the tray icon yet: {exc}")

    def refresh(self):
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, self.data())
        except win32gui.error as exc:
            log(f"could not update the tray icon: {exc}")

    def notify(self, title, text):
        hwnd, uid, flags, message, icon, tip = self.data()
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, (
                hwnd, uid, flags | win32gui.NIF_INFO, message, icon, tip,
                text[:250], 10000, title, win32gui.NIIF_INFO))
        except win32gui.error as exc:
            log(f"could not show the notification: {exc}")

    def stop(self):
        win32gui.PostMessage(self.hwnd, self.WM_STOP, 0, 0)

    def wndproc(self, hwnd, message, wparam, lparam):
        try:
            if message == self.WM_TRAY:
                if lparam in (win32con.WM_LBUTTONUP, self.NIN_BALLOONUSERCLICK):
                    self.app.call(self.app.show_window)
                elif lparam == win32con.WM_RBUTTONUP:
                    self.show_menu()
                return 0
            if message == self.WM_SHOW:
                self.app.call(self.app.show_window)
                return 0
            if message == self.taskbar_created:        # Explorer has restarted
                self.add()
                return 0
            if message == self.WM_STOP:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, self.ID))
                win32gui.PostQuitMessage(0)
                return 0
        except Exception:
            self.app.fail("error in the tray icon:\n" + traceback.format_exc())
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    def menu_items(self):
        """[(text, action, ticked)], None for a separator."""
        app = self.app
        return [
            ("Open Toolbox", lambda: app.call(app.show_window), False),
            ("Check now", app.worker.check, False),
            None,
            ("Private tools...", lambda: app.call(app.show_private), False),
            ("Start with Windows", app.toggle_autostart, autostart_enabled()),
            (f"Check for a new Toolbox...  ({__version__})",
             app.updater.check_in_background, False),
            None,
            ("Quit", lambda: app.call(app.quit), False),
        ]

    def show_menu(self):
        items = self.menu_items()
        menu = win32gui.CreatePopupMenu()
        for number, item in enumerate(items, 1):
            if item is None:
                win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
            else:
                flags = win32con.MF_STRING | (win32con.MF_CHECKED if item[2] else 0)
                win32gui.AppendMenu(menu, flags, number, item[0])
        win32gui.SetMenuDefaultItem(menu, 1, 0)
        try:
            win32gui.SetForegroundWindow(self.hwnd)    # so a click elsewhere closes it
        except win32gui.error:
            pass
        x, y = win32gui.GetCursorPos()
        chosen = win32gui.TrackPopupMenu(
            menu, win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY, x, y, 0, self.hwnd, None)
        win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)
        if chosen:
            items[chosen - 1][1]()


# --------------------------------------------------------------------------
# Start with Windows
# --------------------------------------------------------------------------
def autostart_command():
    if FROZEN:
        return f'"{SCRIPT_PATH}" --tray'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw if os.path.exists(pythonw) else sys.executable}" "{SCRIPT_PATH}" --tray'


def autostart_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, RUN_VALUE)[0])
    except OSError:
        return False


def set_autostart(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
        else:
            winreg.DeleteValue(key, RUN_VALUE)


# --------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------
def updates_text(count):
    return "1 update available" if count == 1 else f"{count} updates available"


class MainWindow:
    GREY = "#5f6368"
    STATUS = {                                 # status: (text, colour)
        "none": ("No release yet", GREY),
        "building": ("New release, files not ready yet", GREY),
        "absent": ("Not installed", GREY),
        "outdated": ("Update available", "#b45309"),
        "current": ("Up to date", "#15803d"),
    }

    def __init__(self, app):
        self.app = app
        self.show_hidden = tk.BooleanVar(app.root, False)
        self.window = tk.Toplevel(app.root)
        self.window.title(APP_NAME)
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda event: self.close())
        outer = ttk.Frame(self.window, padding=16)
        outer.grid()
        self.table = ttk.Frame(outer)
        self.table.grid(row=0, column=0, sticky="ew")
        bar = ttk.Frame(outer)
        bar.grid(row=1, column=0, sticky="ew", pady=(16, 0))
        outer.columnconfigure(0, weight=1)
        bar.columnconfigure(1, weight=1)
        self.checked = ttk.Label(bar, foreground=self.GREY)
        self.checked.grid(row=0, column=0)
        self.hidden_box = ttk.Checkbutton(bar, variable=self.show_hidden, command=self.refresh)
        self.hidden_box.grid(row=0, column=1, sticky="w", padx=16)
        self.check_button = ttk.Button(bar, text="Check now", command=app.worker.check)
        self.check_button.grid(row=0, column=2, padx=8)
        self.all_button = ttk.Button(bar, command=lambda: app.install(app.outdated()))
        self.all_button.grid(row=0, column=3)
        self.private_error = ttk.Label(outer, foreground="#b91c1c", wraplength=app.pixels(780))
        self.private_error.grid(row=2, column=0, sticky="w", pady=(12, 0))
        self.refresh()
        self.raise_()

    def raise_(self):
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self):
        self.window.destroy()
        self.app.window = None

    def refresh(self):
        app = self.app
        for widget in self.table.winfo_children():
            widget.destroy()
        for column, (title, width) in enumerate(
                (("Tool", 300), ("Installed", 80), ("Latest", 80), ("Status", 200),
                 ("", 90), ("", 40))):
            self.table.columnconfigure(column, minsize=app.pixels(width))
            ttk.Label(self.table, text=title, foreground=self.GREY).grid(
                row=0, column=column, sticky="w", pady=(0, 6))
        hidden = [t for t in app.tools if t.repo in app.settings.hidden]
        shown = [t for t in app.tools if self.show_hidden.get() or t not in hidden]
        for number, tool in enumerate(shown):
            self.add_row(2 * number + 1, tool)
        if not shown:
            ttk.Label(self.table, text="No tools to show.").grid(row=1, column=0, sticky="w")

        worker = app.worker
        self.checked.configure(text=(
            "Checking..." if worker.checking else
            time.strftime("Checked at %H:%M", time.localtime(worker.checked_at))
            if worker.checked_at else "Not checked yet"))
        self.check_button.state(["disabled" if worker.checking else "!disabled"])
        self.private_error.configure(text=f"Private tools: {worker.private_error}")
        if worker.private_error:
            self.private_error.grid()
        else:
            self.private_error.grid_remove()
        self.hidden_box.configure(text=f"Show hidden tools ({len(hidden)})")
        if hidden:
            self.hidden_box.grid()
        else:
            self.hidden_box.grid_remove()
        count = len(app.outdated())
        self.all_button.configure(text=f"Update all ({count})" if count else "Update all")
        self.all_button.state(["!disabled" if count else "disabled"])

    def add_row(self, row, tool):
        ttk.Separator(self.table).grid(row=row, column=0, columnspan=6, sticky="ew")
        row += 1
        cell = ttk.Frame(self.table)
        cell.grid(row=row, column=0, sticky="w", pady=8, padx=(0, 16))
        ttk.Label(cell, text=tool.name, font=("Segoe UI", 10, "bold")).grid(sticky="w")
        ttk.Label(cell, text=tool.description, foreground=self.GREY,
                  wraplength=self.app.pixels(320)).grid(sticky="w")
        ttk.Label(self.table, text=tool.installed or "-").grid(row=row, column=1, sticky="w")
        ttk.Label(self.table, text=tool.latest or "-").grid(row=row, column=2, sticky="w")
        if tool.busy:
            text, colour = tool.busy, self.GREY
        elif tool.error:
            text, colour = tool.error, "#b91c1c"
        elif not self.app.worker.checked_at:
            text, colour = "Not checked yet", self.GREY
        else:
            text, colour = self.STATUS[tool.status]
        if tool.repo in self.app.settings.hidden:
            text += " (hidden)"
        ttk.Label(self.table, text=text, foreground=colour,
                  wraplength=self.app.pixels(190)).grid(row=row, column=3, sticky="w")
        if tool.can_install:
            ttk.Button(self.table, text="Update" if tool.installed else "Install",
                       command=lambda: self.app.install([tool])).grid(row=row, column=4, sticky="ew")
        elif tool.program and not tool.busy:
            ttk.Button(self.table, text="Start",
                       command=lambda: self.app.start(tool)).grid(row=row, column=4, sticky="ew")
        more = ttk.Button(self.table, text="...", width=3)
        more.configure(command=lambda: self.show_more(more, tool))
        more.grid(row=row, column=5, padx=(8, 0))

    def show_more(self, button, tool):
        app = self.app
        menu = tk.Menu(self.window, tearoff=False)
        menu.add_command(label="What's new", command=lambda: NotesWindow(app, tool),
                         state="normal" if tool.tag else "disabled")
        menu.add_command(label="Open the GitHub page",
                         command=lambda: webbrowser.open(f"https://github.com/{tool.repo}"))
        menu.add_separator()
        is_hidden = tool.repo in app.settings.hidden
        menu.add_command(label="Show on this PC" if is_hidden else "Hide on this PC",
                         command=lambda: app.set_hidden(tool, not is_hidden))
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())


class NotesWindow:
    def __init__(self, app, tool):
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.window.title(f"{tool.name} {tool.latest}: what's new")
        self.window.bind("<Escape>", lambda event: self.window.destroy())
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        self.text = tk.Text(self.window, width=84, height=24, wrap="word", padx=14, pady=12,
                            font=("Segoe UI", 10), relief="flat")
        scroll = ttk.Scrollbar(self.window, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self.set("Loading...")
        self.window.focus_force()
        threading.Thread(target=self.load, args=(tool,), daemon=True).start()

    def load(self, tool):
        try:
            text = tool.releases.release_notes(tool.tag) or "(no notes for this version)"
        except Exception as exc:
            text = f"What's new could not be loaded:\n{exc}\n\n{tool.releases.page(tool.tag)}"
        self.app.call(lambda: self.set(text))

    def set(self, text):
        if self.window.winfo_exists():
            self.text.configure(state="normal")
            self.text.delete("1.0", "end")
            self.text.insert("1.0", text)
            self.text.configure(state="disabled")


class PrivateWindow:
    """Chooses the private list and its token on this PC."""

    def __init__(self, app):
        self.app = app
        self.window = tk.Toplevel(app.root)
        self.window.title("Private tools")
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda event: self.close())
        self.window.bind("<Return>", lambda event: self.connect())
        outer = ttk.Frame(self.window, padding=16)
        outer.grid()
        outer.columnconfigure(1, weight=1)
        ttk.Label(outer, wraplength=app.pixels(460), text=(
            "Tools in private repositories come from a second list: the tools.json file "
            "of a private repository. The token must be able to read the Contents of that "
            "repository and of each tool's, and nothing else.")).grid(
                row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
        self.repo = tk.StringVar(self.window, app.settings.private_list)
        self.token = tk.StringVar(self.window)
        for row, (text, variable, show) in enumerate(
                (("List (owner/repository)", self.repo, ""), ("GitHub token", self.token, "*")), 1):
            ttk.Label(outer, text=text).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
            entry = ttk.Entry(outer, textvariable=variable, show=show, width=46)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            if row == 1:
                entry.focus_set()
        self.message = ttk.Label(outer, wraplength=app.pixels(460))
        self.message.grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))
        bar = ttk.Frame(outer)
        bar.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(16, 0))
        bar.columnconfigure(1, weight=1)
        ttk.Button(bar, text="Create a token...",
                   command=lambda: webbrowser.open(TOKEN_URL)).grid(row=0, column=0)
        self.remove_button = ttk.Button(bar, text="Disconnect", command=self.disconnect)
        self.remove_button.grid(row=0, column=2, padx=8)
        self.connect_button = ttk.Button(bar, text="Connect", command=self.connect)
        self.connect_button.grid(row=0, column=3)
        if app.settings.private_list:
            self.say("Connected. Leave the token empty to keep the current one.")
        else:
            self.remove_button.state(["disabled"])
        self.raise_()

    def raise_(self):
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self):
        self.window.destroy()
        self.app.private_window = None

    def say(self, text, colour=MainWindow.GREY):
        self.message.configure(text=text, foreground=colour)

    def connect(self):
        """Tries the list and the token, and keeps them only if they work."""
        if self.connect_button.instate(["disabled"]):
            return
        repo = self.repo.get().strip().removeprefix("https://github.com/").strip("/")
        token = self.token.get().strip() or read_token()
        if not re.fullmatch(Tool.RULES["repo"], repo):
            self.say("Type the repository of the list as owner/repository.", "#b91c1c")
            return
        if not token:
            self.say("Paste a GitHub token.", "#b91c1c")
            return
        self.connect_button.state(["disabled"])
        self.remove_button.state(["disabled"])
        self.say("Checking...")

        def work():
            try:
                text, _ = read_private_list(repo, token)
                error = None
            except Exception as exc:
                log(f"could not connect the private list: {exc!r}")
                text, error = None, str(exc)
            self.app.call(lambda: self.checked(repo, token, text, error))
        threading.Thread(target=work, daemon=True).start()

    def checked(self, repo, token, text, error):
        if not self.window.winfo_exists():     # closed in the meantime: cancelled
            return
        if not error:
            try:
                write_token(token)
                write_file(PRIVATE_COPY, text)
            except (OSError, pywintypes.error) as exc:
                log(f"could not keep the private list: {exc!r}")
                error = f"Could not save: {exc}"
        if error:
            self.connect_button.state(["!disabled"])
            if self.app.settings.private_list:
                self.remove_button.state(["!disabled"])
            self.say(error, "#b91c1c")
            return
        self.app.settings.private_list = repo
        self.app.settings.save()
        log(f"private list: {repo}")
        self.close()
        self.app.worker.check()
        self.app.show_window()

    def disconnect(self):
        app = self.app
        app.settings.private_list = ""
        app.settings.save()
        try:
            delete_token()
            os.remove(path_of(PRIVATE_COPY))
        except FileNotFoundError:
            pass
        except (OSError, pywintypes.error) as exc:
            log(f"could not remove the private list: {exc!r}")
            self.say(f"Could not remove everything: {exc}", "#b91c1c")
            app.worker.check()
            return
        log("private list: none")
        self.close()
        app.worker.check()


# --------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------
class App:
    def __init__(self, smoke=False):
        self.smoke = smoke
        self.errors = []                       # smoke test only
        self.notifications = []
        self.calls = queue.Queue()             # work for the Tk thread
        self.settings = Settings()
        self.tools = merge(saved_list(), saved_private_list(self.settings))
        for tool in self.tools:
            tool.read_installed()
        self.window = None
        self.private_window = None

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = lambda *exc: self.fail(
            "error:\n" + "".join(traceback.format_exception(*exc)))
        self.root.iconbitmap(default=os.path.join(RESOURCES, "icons", "toolbox.ico"))
        self.scale = self.root.winfo_fpixels("1i") / 96

        self.updater = Updater(APP_NAME, REPO, __version__, INSTALLER_NAME,
                               path_of("update.json"), lambda: self.call(self.close), log)
        self.worker = Worker(self)
        self.tray = Tray(self)
        self.tray.start()
        self.tray.ready.wait(10)
        self.worker.start()
        if not smoke:
            self.updater.start_daily_check(on_start=True)
        self.root.after(100, self.poll)

    def pixels(self, size):
        return round(size * self.scale)

    def call(self, function):
        """Runs function in the Tk thread."""
        self.calls.put(function)

    def poll(self):
        self.root.after(100, self.poll)
        while not self.calls.empty():
            self.calls.get()()

    def fail(self, message):
        log(message)
        self.errors.append(message)

    def changed(self):
        """Something to show has changed (any thread)."""
        def refresh():
            self.tray.refresh()
            if self.window:
                self.window.refresh()
        self.call(refresh)

    def outdated(self):
        return [tool for tool in self.tools if tool.status == "outdated" and not tool.busy
                and tool.repo not in self.settings.hidden]

    def announce(self):
        """One notification for all the updates, once for each version."""
        tools = self.outdated()
        if all(self.settings.notified.get(tool.repo) == tool.latest for tool in tools):
            return
        for tool in tools:
            self.settings.notified[tool.repo] = tool.latest
        self.settings.save()
        text = "\n".join(f"{tool.name} {tool.latest}" for tool in tools)
        log("notification: " + text.replace("\n", ", "))
        self.notifications.append(text)
        self.tray.notify(updates_text(len(tools)), text)

    def show_window(self):
        if self.window:
            self.window.raise_()
        else:
            self.window = MainWindow(self)

    def show_private(self):
        if self.private_window:
            self.private_window.raise_()
        else:
            self.private_window = PrivateWindow(self)

    def confirm(self, text):
        return messagebox.askokcancel(APP_NAME, text, parent=self.window and self.window.window)

    def install(self, tools):
        running = [tool.name for tool in tools if tool.installed and tool.running()]
        if running and not self.confirm(
                "These tools are running: " + ", ".join(running) + ".\n\nThe update closes them, "
                "even in the middle of something, then starts them again."):
            return
        self.worker.install(tools)

    def start(self, tool):
        try:
            start_program([tool.program])
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"Could not start {tool.name}:\n{exc}",
                                 parent=self.window and self.window.window)

    def set_hidden(self, tool, hidden):
        (self.settings.hidden.add if hidden else self.settings.hidden.discard)(tool.repo)
        self.settings.save()
        self.changed()

    def toggle_autostart(self):
        try:
            set_autostart(not autostart_enabled())
        except OSError as exc:
            log(f"could not change the startup setting: {exc!r}")
            self.tray.notify(APP_NAME, f"Could not change the startup setting: {exc}")

    def quit(self):
        if any(tool.busy for tool in self.tools) and not self.confirm(
                "An installation is in progress. Quit anyway?"):
            return
        self.close()

    def close(self):
        self.tray.stop()
        self.tray.join(3)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def set_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass


def show_running_instance():
    """Asks the Toolbox that is already running to open its window."""
    hwnd = win32gui.FindWindow(TRAY_CLASS, None)
    if hwnd:
        ctypes.windll.user32.AllowSetForegroundWindow(
            win32process.GetWindowThreadProcessId(hwnd)[1])
        win32gui.PostMessage(hwnd, Tray.WM_SHOW, 0, 0)


def main():
    set_dpi_awareness()
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:         # ERROR_ALREADY_EXISTS
        show_running_instance()
        return
    try:
        app = App()
        if "--tray" not in sys.argv[1:]:
            app.show_window()
        app.run()
    except Exception:
        log("fatal error:\n" + traceback.format_exc())
        raise
    finally:
        kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--smoketest"]:
        import toolbox_smoketest
        sys.exit(toolbox_smoketest.run(sys.modules["__main__"]))
    main()
