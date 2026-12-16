#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Панель управления голосовым ассистентом «Джарвис»."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

APP_DIR = Path(__file__).resolve().parent
ASYA = APP_DIR / "asya.py"
CONFIG = APP_DIR / "config.json"
STATE = APP_DIR / "state.json"
PID_FILE = APP_DIR / "asya.pid"
LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "asya.log"
CONSOLE_LOG = LOG_DIR / "console.log"

STARTUP_DIR = (
    Path(os.environ.get("APPDATA", ""))
    / "Microsoft"
    / "Windows"
    / "Start Menu"
    / "Programs"
    / "Startup"
)
AUTOSTART_LNK = STARTUP_DIR / "Asya.lnk"

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_CONSOLE = 0x00000010

PYTHON = Path(sys.executable)
PYTHONW = PYTHON.with_name("pythonw.exe")
PYTHON_CONSOLE = PYTHON.with_name("python.exe")
if not PYTHONW.exists():
    PYTHONW = PYTHON
if not PYTHON_CONSOLE.exists():
    PYTHON_CONSOLE = PYTHON

THEMES = {
    "dark": {
        "bg": "#0f1217",
        "panel": "#151a21",
        "field": "#1c232d",
        "border": "#2b3543",
        "fg": "#e6edf3",
        "muted": "#8b98a9",
        "accent": "#5b9cf6",
        "accent_hover": "#74acfa",
        "accent_fg": "#07111f",
        "button": "#1f2733",
        "button_active": "#2b3646",
        "title_fg": "#ffffff",
        "trough": "#0b0e12",
        "scroll_trough": "#0b0e12",
        "scroll_thumb": "#3a4657",
        "scroll_thumb_active": "#53657d",
        "on_accent": "#08111f",
        "log_bg": "#0c1015",
        "log_fg": "#c9d4e0",
        "disabled_bg": "#171c24",
        "disabled_fg": "#5e6a7a",
    },
    "light": {
        "bg": "#f4f6fa",
        "panel": "#ffffff",
        "field": "#ffffff",
        "border": "#d5dce7",
        "fg": "#1b2430",
        "muted": "#667281",
        "accent": "#2563eb",
        "accent_hover": "#1d4fd7",
        "accent_fg": "#ffffff",
        "button": "#e8eef7",
        "button_active": "#d5e2f4",
        "title_fg": "#0f172a",
        "trough": "#e3e9f1",
        "scroll_trough": "#dde4ee",
        "scroll_thumb": "#9aa8bb",
        "scroll_thumb_active": "#6f819a",
        "on_accent": "#ffffff",
        "log_bg": "#ffffff",
        "log_fg": "#1e293b",
        "disabled_bg": "#eef1f6",
        "disabled_fg": "#a0aab7",
    },
}

THEME_LABELS = {"system": "Системная", "dark": "Тёмная", "light": "Светлая"}


def system_theme_key() -> str:
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return "light" if int(value) else "dark"
    except Exception:
        return "dark"


def resolve_theme(setting: str) -> str:
    if setting == "system":
        return system_theme_key()
    return setting if setting in THEMES else "dark"

MODEL_VARIANT_DEFAULT = "по умолчанию"
FAVORITES_KEY = "favorite_models"

LOCAL_MODEL_PORTS = {
    "unsloth/": 57790,
    "llamacpp/": 8081,
    "ollama/": 11434,
}

SETTINGS_TABS = [
    (
        "Основные",
        [
            (("assistant_name",), "Имя ассистента", "str", None),
            (("wake_words",), "Слова-обращения (через запятую)", "list", None),
            (("wake_phrases",), "Фразы-обращения (через запятую)", "list", None),
            (("language",), "Язык распознавания", "str", None),
            (("session_title",), "Название сессии", "str", None),
            (("listen_mode",), "Режим слушания", "choice",
             [("Только после имени", "wake"), ("Слушать постоянно", "always")]),
            (("followup_timeout_sec",), "Ожидание после имени, с", "float", None),
            (("conversation_followup_sec",), "Слушать после ответа, с", "float", None),
            (("addressee_filter",), "Не выполнять фразы, не обращённые ко мне", "bool", None),
            (("auto_approve",), "Авто-подтверждение инструментов OpenCode", "bool", None),
            (("beep",), "Звуковые сигналы", "bool", None),
            (("greet_on_start",), "Приветствие при запуске", "bool", None),
            (("panel_close_action",), "Действие при закрытии окна", "choice",
             [("Спрашивать", "ask"), ("Свернуть в трей", "tray"),
              ("Закрыть полностью", "close")]),
        ],
    ),
    (
        "Голос",
        [
            (("tts_enabled",), "Озвучка включена", "bool", None),
            (("tts_engine",), "Движок озвучки", "choice",
             [("Авто (Piper, затем SAPI)", "auto"), ("Piper (локально)", "piper"),
              ("Edge TTS (интернет)", "edge"), ("Windows SAPI", "sapi")]),
            (("piper_model",), "Модель Piper (.onnx)", "path", "file"),
            (("piper_length_scale",), "Скорость Piper (1.0 — обычно)", "float", None),
            (("voice",), "Голос Edge TTS", "str", None),
            (("tts_rate",), "Скорость Edge (например +5%)", "str", None),
            (("tts_volume",), "Громкость Edge (например +0%)", "str", None),
            (("tts_timeout_sec",), "Таймаут Edge TTS, с", "float", None),
            (("max_speech_chars",), "Максимум символов на ответ", "int", None),
            (("sapi_voice",), "Голос Windows SAPI", "str", None),
            (("sapi_rate",), "Скорость SAPI", "int", None),
        ],
    ),
    (
        "Распознавание",
        [
            (("whisper", "exe"), "whisper-cli.exe", "path", "file"),
            (("whisper", "model"), "Модель Whisper (.bin)", "path", "file"),
            (("whisper", "prompt"), "Подсказка Whisper", "str", None),
            (("whisper", "threads"), "Потоки Whisper", "int", None),
            (("whisper", "timeout_sec"), "Таймаут Whisper, с", "float", None),
            (("audio", "input_device"), "Микрофон", "mic", None),
            (("audio", "normalize_utterance"), "Усиливать тихую речь", "bool", None),
            (("audio", "max_gain"), "Максимальное усиление", "float", None),
            (("audio", "save_utterances"), "Сохранять последние фразы", "bool", None),
        ],
    ),
    (
        "VAD",
        [
            (("vad", "start_frames"), "Кадров для старта речи", "int", None),
            (("vad", "end_silence_ms"), "Пауза в конце фразы, мс", "int", None),
            (("vad", "min_speech_ms"), "Минимум речи, мс", "int", None),
            (("vad", "min_total_speech_ms"), "Минимум речи всего, мс", "int", None),
            (("vad", "max_utterance_sec"), "Максимум фразы, с", "float", None),
            (("vad", "pre_roll_ms"), "Предзапись до речи, мс", "int", None),
            (("vad", "margin_db"), "Запас над шумом, дБ (RMS)", "float", None),
            (("vad", "min_threshold_db"), "Минимальный порог, дБ (RMS)", "float", None),
            (("vad", "webrtc_aggressiveness"), "WebRTC VAD: агрессивность (0–3)", "int", None),
            (("vad", "webrtc_gain"), "WebRTC VAD: усиление", "float", None),
            (("vad", "webrtc_min_db"), "WebRTC VAD: минимальный уровень, дБ", "float", None),
            (("vad", "calibration_sec"), "Калибровка шума, с", "float", None),
        ],
    ),
    (
        "OpenCode",
        [
            (("workdir",), "Рабочая папка OpenCode", "path", "dir"),
            (("agent",), "Агент (пусто — по умолчанию)", "str", None),
            (("opencode", "exe"), "opencode-cli.exe (пусто — автопоиск)", "path", "file"),
            (("opencode", "timeout_sec"), "Таймаут ответа OpenCode, с", "float", None),
        ],
    ),
]


GENERIC_INPUT_RE = re.compile(
    r"(переназнач|первичный\s+драйвер|стерео\s*микшер|stereo\s*mix|"
    r"what\s*u\s*hear|digital\s*input|цифров|линейн|line\s*in|loopback|"
    r"virtual|vb-audio|voicemeeter|cable)",
    re.I,
)


def _norm_device_name(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().casefold().replace("ё", "е")


def list_unique_microphones() -> list[tuple[int, str]]:
    """Уникальные физические микрофоны без дублей MME/DirectSound/WASAPI/WDM."""
    import sounddevice as sd

    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    candidates: list[tuple[int, str, str]] = []
    for index, info in enumerate(devices):
        if int(info.get("max_input_channels", 0)) <= 0:
            continue
        name = " ".join(str(info.get("name", "")).split())
        if not name or GENERIC_INPUT_RE.search(name):
            continue
        host_index = int(info.get("hostapi", -1))
        host = ""
        if 0 <= host_index < len(hostapis):
            host = str(hostapis[host_index].get("name", ""))
        candidates.append((index, name, host))

    mme = [row for row in candidates if "mme" in row[2].lower()]
    pool = mme or candidates
    all_names = [name for _, name, _ in candidates]

    def pretty_name(name: str) -> str:
        prefix = _norm_device_name(name)[:18]
        best = name
        for other in all_names:
            if _norm_device_name(other).startswith(prefix) and len(other) > len(best):
                best = other
        return best

    result: list[tuple[int, str]] = []
    used: set[str] = set()
    for index, name, _host in pool:
        label = pretty_name(name).strip()
        key = _norm_device_name(label)
        if key in used:
            continue
        used.add(key)
        result.append((index, label))
    return result


def cfg_get(cfg: dict, path: tuple, default=None):
    cur = cfg
    for key in path:
        if not isinstance(cur, dict) or key not in cur:
            return default
        cur = cur[key]
    return cur


def cfg_set(cfg: dict, path: tuple, value) -> None:
    cur = cfg
    for key in path[:-1]:
        nxt = cur.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[key] = nxt
        cur = nxt
    cur[path[-1]] = value


def parse_model_spec(value: str) -> tuple[str, str]:
    value = (value or "").strip()
    if "#" in value:
        base, variant = value.split("#", 1)
        return base.strip(), variant.strip()
    return value, ""


def _find_opencode_cli(explicit: str = "") -> str | None:
    if explicit:
        p = Path(os.path.expandvars(os.path.expanduser(explicit)))
        if p.is_file():
            return str(p)
    for name in ("opencode", "opencode-cli"):
        found = shutil.which(name)
        if found:
            return found
    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        root = Path(appdata) / "ai.opencode.desktop" / "cli"
        if root.is_dir():
            candidates.extend(root.glob("*/opencode-cli.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        root = Path(local) / "Programs" / "ai.opencode.desktop"
        if root.is_dir():
            candidates.extend(root.glob("opencode-cli.exe"))
            candidates.extend(root.glob("*/opencode-cli.exe"))
    if candidates:
        def _vkey(path: Path) -> tuple:
            parts = re.findall(r"\d+", path.parent.name)
            return tuple(int(x) for x in parts) if parts else (0,)
        candidates.sort(key=_vkey, reverse=True)
        return str(candidates[0])
    return None


def load_models_from_opencode(cfg: dict) -> list[dict]:
    """Спрашивает у OpenCode список моделей и их вариантов (low/high/max...)."""
    cli = _find_opencode_cli(str(cfg_get(cfg, ("opencode", "exe"), "") or ""))
    if not cli:
        raise RuntimeError("opencode-cli.exe не найден")
    proc = subprocess.run(
        [cli, "api", "get", "/api/model"],
        cwd=str(APP_DIR),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        creationflags=CREATE_NO_WINDOW,
    )
    models: list[dict] = []
    if proc.returncode == 0 and (proc.stdout or "").lstrip().startswith("{"):
        try:
            data = json.loads(proc.stdout)
            items = data.get("data", []) if isinstance(data, dict) else data
            seen = set()
            for item in items:
                if not isinstance(item, dict):
                    continue
                provider = str(item.get("providerID", "")).strip()
                model_id = str(item.get("modelID") or item.get("id") or "").strip()
                if not provider or not model_id:
                    continue
                key = f"{provider}/{model_id}"
                if key in seen:
                    continue
                seen.add(key)
                variants = []
                for v in item.get("variants") or []:
                    if isinstance(v, dict) and v.get("id"):
                        vid = str(v["id"])
                        if vid not in variants:
                            variants.append(vid)
                models.append({
                    "key": key,
                    "name": str(item.get("name") or key),
                    "provider": provider,
                    "variants": variants,
                })
        except Exception:
            models = []
    if not models:
        proc = subprocess.run(
            [cli, "models"],
            cwd=str(APP_DIR),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        for line in (proc.stdout or "").splitlines():
            key = line.strip()
            if not key or "/" not in key or " " in key:
                continue
            if key not in {m["key"] for m in models}:
                models.append({
                    "key": key,
                    "name": key,
                    "provider": key.split("/", 1)[0],
                    "variants": [],
                })
    if not models:
        raise RuntimeError("OpenCode не вернул список моделей")
    return models


def apply_theme(root: tk.Tk, theme: str = "system") -> ttk.Style:
    key = resolve_theme(theme)
    p = THEMES[key]
    root.configure(bg=p["bg"])
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(
        ".",
        background=p["bg"],
        foreground=p["fg"],
        fieldbackground=p["field"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        troughcolor=p["trough"],
        focuscolor=p["accent"],
        selectbackground=p["accent"],
        selectforeground=p["on_accent"],
    )
    style.configure("TFrame", background=p["bg"])
    style.configure("TLabel", background=p["bg"], foreground=p["fg"])
    style.configure(
        "Title.TLabel",
        background=p["bg"],
        foreground=p["title_fg"],
        font=("Segoe UI", 26, "bold"),
    )
    style.configure(
        "Subtitle.TLabel",
        background=p["bg"],
        foreground=p["muted"],
        font=("Segoe UI", 10),
    )
    style.configure("Muted.TLabel", background=p["bg"], foreground=p["muted"])
    style.configure(
        "TLabelframe",
        background=p["bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        relief="solid",
    )
    style.configure(
        "TLabelframe.Label", background=p["bg"], foreground=p["accent"]
    )
    style.configure(
        "TButton",
        background=p["button"],
        foreground=p["fg"],
        bordercolor=p["border"],
        padding=(10, 5),
        relief="flat",
        font=("Segoe UI", 9),
    )
    style.map(
        "TButton",
        background=[("active", p["button_active"]), ("disabled", p["disabled_bg"])],
        foreground=[("disabled", p["disabled_fg"])],
    )
    style.configure(
        "Accent.TButton",
        background=p["accent"],
        foreground=p["accent_fg"],
        bordercolor=p["accent"],
        padding=(10, 5),
        relief="flat",
        font=("Segoe UI", 9),
    )
    style.map(
        "Accent.TButton",
        background=[
            ("active", p["accent_hover"]),
            ("pressed", p["accent"]),
            ("disabled", p["disabled_bg"]),
        ],
        foreground=[("disabled", p["disabled_fg"])],
        bordercolor=[("active", p["accent_hover"])],
    )
    style.configure(
        "TCheckbutton",
        background=p["bg"],
        foreground=p["fg"],
        indicatorbackground=p["field"],
        indicatorforeground=p["accent_fg"],
        upperbordercolor=p["border"],
        lowerbordercolor=p["border"],
        focuscolor=p["bg"],
    )
    style.map(
        "TCheckbutton",
        background=[("active", p["bg"])],
        foreground=[("disabled", p["disabled_fg"])],
        indicatorbackground=[
            ("disabled", p["disabled_bg"]),
            ("selected", p["accent"]),
            ("!selected", p["field"]),
        ],
        indicatorforeground=[("selected", p["accent_fg"])],
        upperbordercolor=[("selected", p["accent"])],
        lowerbordercolor=[("selected", p["accent"])],
    )
    style.configure(
        "TRadiobutton",
        background=p["bg"],
        foreground=p["fg"],
        indicatorbackground=p["field"],
        indicatorforeground=p["accent_fg"],
        upperbordercolor=p["border"],
        lowerbordercolor=p["border"],
        focuscolor=p["bg"],
    )
    style.map(
        "TRadiobutton",
        background=[("active", p["bg"])],
        foreground=[("disabled", p["disabled_fg"])],
        indicatorbackground=[
            ("disabled", p["disabled_bg"]),
            ("selected", p["accent"]),
            ("!selected", p["field"]),
        ],
        indicatorforeground=[("selected", p["accent_fg"])],
        upperbordercolor=[("selected", p["accent"])],
        lowerbordercolor=[("selected", p["accent"])],
    )
    style.configure(
        "TCombobox",
        fieldbackground=p["field"],
        background=p["button"],
        foreground=p["fg"],
        arrowcolor=p["fg"],
        bordercolor=p["border"],
        padding=(8, 6),
        arrowsize=13,
        selectbackground=p["field"],
        selectforeground=p["fg"],
        insertcolor=p["fg"],
    )
    style.map(
        "TCombobox",
        fieldbackground=[
            ("disabled", p["disabled_bg"]),
            ("readonly", p["field"]),
            ("active", p["field"]),
            ("focus", p["field"]),
            ("hover", p["field"]),
        ],
        background=[
            ("disabled", p["disabled_bg"]),
            ("readonly", p["button"]),
            ("active", p["button"]),
            ("focus", p["button"]),
            ("pressed", p["button_active"]),
            ("hover", p["button"]),
        ],
        foreground=[
            ("disabled", p["disabled_fg"]),
            ("readonly", p["fg"]),
            ("active", p["fg"]),
            ("focus", p["fg"]),
        ],
        selectbackground=[
            ("readonly", p["field"]),
            ("active", p["field"]),
            ("focus", p["field"]),
        ],
        selectforeground=[
            ("readonly", p["fg"]),
            ("active", p["fg"]),
            ("focus", p["fg"]),
        ],
        arrowcolor=[
            ("disabled", p["disabled_fg"]),
            ("pressed", p["accent"]),
            ("active", p["fg"]),
            ("focus", p["fg"]),
        ],
        bordercolor=[
            ("focus", p["accent"]),
            ("active", p["border"]),
            ("pressed", p["accent"]),
        ],
    )
    style.configure(
        "Vertical.TScrollbar",
        background=p["scroll_thumb"],
        troughcolor=p["scroll_trough"],
        bordercolor=p["scroll_trough"],
        darkcolor=p["scroll_thumb"],
        lightcolor=p["scroll_thumb"],
        arrowcolor=p["muted"],
        relief="flat",
        gripcount=0,
        arrowsize=12,
    )
    style.map(
        "Vertical.TScrollbar",
        background=[
            ("active", p["scroll_thumb_active"]),
            ("pressed", p["accent"]),
        ],
        arrowcolor=[("active", p["fg"])],
    )
    style.configure("TPanedwindow", background=p["border"])
    style.configure(
        "TNotebook",
        background=p["bg"],
        bordercolor=p["border"],
        tabmargins=(2, 4, 2, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=p["button"],
        foreground=p["fg"],
        bordercolor=p["border"],
        padding=(12, 6),
    )
    style.map(
        "TNotebook.Tab",
        background=[
            ("selected", p["button_active"]),
            ("active", p["button"]),
        ],
        foreground=[
            ("selected", p["title_fg"]),
            ("active", p["fg"]),
        ],
    )
    root.option_add("*TCombobox*Listbox.background", p["field"])
    root.option_add("*TCombobox*Listbox.foreground", p["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["on_accent"])
    root.option_add("*TCombobox*Listbox.highlightThickness", 0)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)
    root.option_add("*TCombobox*Listbox.activeStyle", "none")
    root.option_add("*TCombobox*Listbox.selectBorderWidth", 0)
    return style


def style_combobox_popdown(combo: ttk.Combobox, palette: dict) -> None:
    """Красит выпадающий список ttk.Combobox (он не ttk и по умолчанию белый)."""
    try:
        pop = str(combo.tk.call("ttk::combobox::PopdownWindow", combo))
        listbox = f"{pop}.f.l"
        combo.tk.call(
            listbox, "configure",
            "-background", palette["field"],
            "-foreground", palette["fg"],
            "-selectbackground", palette["accent"],
            "-selectforeground", palette["on_accent"],
            "-highlightthickness", 0,
            "-borderwidth", 0,
            "-activestyle", "none",
        )
        scrollbar = f"{pop}.f.sb"
        if combo.tk.call("winfo", "exists", scrollbar):
            combo.tk.call(
                scrollbar, "configure",
                "-background", palette["scroll_thumb"],
                "-troughcolor", palette["scroll_trough"],
                "-activebackground", palette["scroll_thumb_active"],
                "-highlightthickness", 0,
                "-borderwidth", 0,
                "-relief", "flat",
            )
    except Exception:
        pass


PANEL_PORT = 47821


def send_show_to_panel() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", PANEL_PORT), timeout=0.25) as conn:
            conn.settimeout(0.35)
            conn.sendall(b"SHOW\n")
            data = conn.recv(16)
            return data.strip().startswith(b"OK")
    except OSError:
        return False


def start_panel_server(on_show) -> None:
    def server() -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind(("127.0.0.1", PANEL_PORT))
            srv.listen(5)
            srv.settimeout(0.5)
        except OSError:
            try:
                srv.close()
            except Exception:
                pass
            return
        while True:
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(0.3)
                data = conn.recv(64)
                if b"SHOW" in data:
                    on_show()
                conn.sendall(b"OK\n")
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    threading.Thread(target=server, name="jarvis-panel-ipc", daemon=True).start()


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.7):
            return True
    except OSError:
        return False


def enable_titlebar(window: tk.Misc, dark: bool = True) -> None:
    try:
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()
        value = ctypes.c_int(1 if dark else 0)
        for attribute in (20, 19):
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)
                )
            except Exception:
                pass
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Процессы
# ---------------------------------------------------------------------------


def pid_running(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
        )
        return str(pid) in (result.stdout or "")
    except Exception:
        return False


def read_pid() -> int | None:
    try:
        value = int(PID_FILE.read_text(encoding="ascii").strip())
        return value if value > 0 else None
    except Exception:
        return None


def running_pid() -> int | None:
    pid = read_pid()
    return pid if pid and pid_running(pid) else None


def kill_all_asya_processes() -> int:
    """Убивает все python/pythonw с asya.py, кроме самой панели."""
    powershell = shutil.which("powershell") or (
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    script = (
        "Get-CimInstance Win32_Process -Filter \"Name = 'python.exe' OR Name = 'pythonw.exe'\" | "
        "Where-Object { $_.CommandLine -match 'asya\\.py' -and "
        "$_.CommandLine -notmatch 'asya_control\\.py' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; "
        "$_.ProcessId }"
    )
    try:
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        return len((result.stdout or "").split())
    except Exception:
        return 0


def start_process() -> subprocess.Popen:
    kill_all_asya_processes()
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(CONSOLE_LOG, "ab", buffering=0)
    try:
        return subprocess.Popen(
            [str(PYTHONW), str(ASYA)],
            cwd=str(APP_DIR),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
            close_fds=True,
        )
    finally:
        log.close()


def stop_process() -> bool:
    pid = running_pid()
    killed = kill_all_asya_processes()
    try:
        PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    return bool(pid) or killed > 0


def run_powershell(script: str) -> None:
    powershell = shutil.which("powershell") or (
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=CREATE_NO_WINDOW,
    )
    if result.returncode != 0:
        raise RuntimeError(
            (result.stderr or result.stdout or "PowerShell завершился с ошибкой").strip()
        )


def create_autostart() -> None:
    vbs = APP_DIR / "start-asya-hidden.vbs"
    if not vbs.is_file():
        raise RuntimeError(f"Не найден {vbs}")

    def quote(value: Path | str) -> str:
        return "'" + str(value).replace("'", "''") + "'"

    script = f"""$ErrorActionPreference = 'Stop'
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut({quote(AUTOSTART_LNK)})
$lnk.TargetPath = {quote(vbs)}
$lnk.WorkingDirectory = {quote(APP_DIR)}
$lnk.WindowStyle = 7
$lnk.Description = 'Asya voice assistant'
$lnk.Save()
"""
    run_powershell(script)
    if not AUTOSTART_LNK.is_file():
        raise RuntimeError("Ярлык автозапуска не создался")


def remove_autostart() -> None:
    try:
        AUTOSTART_LNK.unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Не удалось удалить автозапуск: {exc}") from exc


# ---------------------------------------------------------------------------
# Окно
# ---------------------------------------------------------------------------


class AsyaControl:
    def __init__(self, root: tk.Tk):
        self.root = root
        self._last_log = ""
        self._starting_until = 0.0
        self._refresh_scheduled = False
        self._models_loading = False
        self._log_save_job = None
        self._show_requested = False
        self._topmost = tk.BooleanVar(value=False)
        self._autostart = tk.BooleanVar(value=AUTOSTART_LNK.exists())
        self._config = self._read_config()
        self._assistant_name = str(
            self._config.get("assistant_name") or "Джарвис"
        ).strip() or "Джарвис"
        self.root.title(f"{self._assistant_name} — управление")
        self.root.geometry("820x800")
        self.root.minsize(720, 640)
        self._mic_index: dict[str, int | None] = {}
        active_base, active_variant = parse_model_spec(
            str(self._config.get("model", ""))
        )
        self._favorites = self._read_favorites(self._config, active_base)
        self._models_by_key: dict[str, dict] = {}
        self._model_var = tk.StringVar(value=active_base)
        self._variant_var = tk.StringVar(
            value=active_variant or MODEL_VARIANT_DEFAULT
        )
        self._mic_var = tk.StringVar(value="Системный по умолчанию")
        self._mode_var = tk.StringVar(
            value=str(self._config.get("listen_mode", "wake"))
        )
        self._name_var = tk.StringVar(value=self._assistant_name)
        self._wake_label_var = tk.StringVar(
            value=f"Только после «{self._assistant_name}»"
        )
        theme = str(self._config.get("theme", "system"))
        if theme not in THEME_LABELS:
            theme = "system"
        self._theme_setting = theme
        self._theme_key = resolve_theme(theme)
        self._palette = THEMES[self._theme_key]
        self._theme_var = tk.StringVar(value=theme)

        self._build_ui()
        self._apply_log_height(330)
        self.refresh_microphones_ui()
        self.refresh_status()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(50, self._style_all_comboboxes)
        self.root.after(120, self._restore_log_height)
        self.root.after(150, self.refresh_models_ui)
        self.root.after(200, self._poll_show_requests)
        self.root.after(5000, self._system_theme_tick)

    # ---- UI ---------------------------------------------------------------

    def _build_ui(self) -> None:
        content = ttk.Frame(self.root, padding=(10, 8, 10, 8))
        content.pack(fill="x")
        self._content = content

        header = ttk.Frame(content, padding=(8, 2, 8, 2))
        header.pack(fill="x")
        left = ttk.Frame(header)
        left.pack(side="left", anchor="n")
        ttk.Label(
            left, textvariable=self._name_var, style="Title.TLabel"
        ).pack(anchor="w")

        right = ttk.Frame(header)
        right.pack(side="right", anchor="n")
        status_line = ttk.Frame(right)
        status_line.pack(anchor="e")
        self.status_dot = tk.Label(
            status_line,
            text="●",
            font=("Segoe UI", 16),
            foreground="#e74c3c",
            bg=self._palette["bg"],
        )
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_var = tk.StringVar(value="Проверяю…")
        ttk.Label(
            status_line,
            textvariable=self.status_var,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")
        self.session_var = tk.StringVar(value="")

        controls = ttk.Frame(content, padding=(8, 8, 8, 2))
        controls.pack(fill="x")
        buttons = ttk.Frame(controls)
        buttons.pack(fill="x")
        self.start_btn = ttk.Button(
            buttons, text="Запустить", command=self.start,
            style="Accent.TButton", width=14,
        )
        self.start_btn.pack(side="left", padx=(0, 6))
        self.stop_btn = ttk.Button(
            buttons, text="Остановить", command=self.stop, width=14
        )
        self.stop_btn.pack(side="left", padx=(0, 6))
        self.restart_btn = ttk.Button(
            buttons, text="Перезапустить", command=self.restart, width=14
        )
        self.restart_btn.pack(side="left")
        ttk.Checkbutton(
            buttons,
            text="Поверх всех окон",
            variable=self._topmost,
            command=self.apply_topmost,
        ).pack(side="right")
        ttk.Button(
            buttons, text="Настройки", command=self.open_settings, width=12
        ).pack(side="right", padx=(0, 14))

        mode_row = ttk.Frame(controls)
        mode_row.pack(fill="x", pady=(8, 0))
        ttk.Checkbutton(
            mode_row,
            text="Автозапуск при входе в Windows",
            variable=self._autostart,
            command=self.toggle_autostart,
        ).pack(side="left")
        ttk.Radiobutton(
            mode_row,
            textvariable=self._wake_label_var,
            variable=self._mode_var,
            value="wake",
            command=self.apply_mode,
        ).pack(side="left", padx=(18, 4))
        ttk.Radiobutton(
            mode_row,
            text="Слушать постоянно",
            variable=self._mode_var,
            value="always",
            command=self.apply_mode,
        ).pack(side="left", padx=(4, 0))

        settings = ttk.LabelFrame(
            content, text="Модель и голос", padding=(10, 8)
        )
        settings.pack(fill="x", padx=8, pady=(8, 4))

        model_grid = ttk.Frame(settings)
        model_grid.pack(fill="x")
        model_grid.columnconfigure(0, weight=1)
        self.model_combo = ttk.Combobox(
            model_grid,
            textvariable=self._model_var,
            values=self._favorites or ["Модель"],
            state="readonly",
        )
        self.model_combo.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=3)
        self.model_combo.bind("<<ComboboxSelected>>", self.on_model_selected)
        self.variant_combo = ttk.Combobox(
            model_grid,
            textvariable=self._variant_var,
            values=[MODEL_VARIANT_DEFAULT],
            width=15,
            state="readonly",
        )
        self.variant_combo.grid(row=0, column=1, sticky="w", pady=3)
        ttk.Button(
            model_grid, text="Применить", command=self.apply_model,
            style="Accent.TButton", width=12,
        ).grid(row=0, column=2, sticky="w", padx=(8, 0), pady=3)

        model_tools = ttk.Frame(settings)
        model_tools.pack(fill="x", pady=(6, 0))
        for col in range(3):
            model_tools.columnconfigure(col, weight=1, uniform="model_tools")
        ttk.Button(
            model_tools, text="Добавить модель…", command=self.add_model_dialog
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))
        ttk.Button(
            model_tools, text="Удалить из списка", command=self.remove_model
        ).grid(row=0, column=1, sticky="ew", padx=(0, 6))
        ttk.Button(
            model_tools, text="Обновить список", command=self.refresh_models_ui
        ).grid(row=0, column=2, sticky="ew")

        mic_grid = ttk.Frame(settings)
        mic_grid.pack(fill="x", pady=(8, 0))
        mic_grid.columnconfigure(0, weight=1)
        self.mic_combo = ttk.Combobox(
            mic_grid,
            textvariable=self._mic_var,
            values=["Системный по умолчанию"],
            state="readonly",
        )
        self.mic_combo.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=3)
        ttk.Button(
            mic_grid, text="Применить", command=self.apply_mic, width=12
        ).grid(row=0, column=1, sticky="w", pady=3)
        ttk.Button(
            mic_grid, text="Обновить", command=self.refresh_microphones_ui,
            width=12,
        ).grid(row=0, column=2, sticky="w", padx=(6, 0), pady=3)

        theme_row = ttk.Frame(settings)
        theme_row.pack(fill="x", pady=(8, 0))
        for value in ("system", "dark", "light"):
            ttk.Radiobutton(
                theme_row,
                text=THEME_LABELS[value],
                variable=self._theme_var,
                value=value,
                command=self.apply_theme_choice,
            ).pack(side="left", padx=(0 if value == "system" else 14, 0))

        self.info_var = tk.StringVar(value="")
        ttk.Label(
            content,
            textvariable=self.info_var,
            font=("Segoe UI", 9),
            style="Muted.TLabel",
            anchor="w",
        ).pack(fill="x", padx=8, pady=(2, 2))

        # Панель журнала: заполняет остаток окна, тянется за заголовок
        # «Журнал» и может раскрываться вверх поверх остальных элементов.
        self.log_panel = tk.Frame(
            self.root,
            bg=self._palette["bg"],
            highlightbackground=self._palette["border"],
            highlightthickness=1,
            bd=0,
            cursor="sb_v_double_arrow",
        )
        self.log_header = tk.Frame(
            self.log_panel,
            bg=self._palette["panel"],
            height=30,
            cursor="sb_v_double_arrow",
        )
        self.log_header.pack(fill="x")
        self.log_header.pack_propagate(False)
        self.log_title_label = tk.Label(
            self.log_header,
            text="Журнал",
            bg=self._palette["panel"],
            fg=self._palette["accent"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            cursor="sb_v_double_arrow",
        )
        self.log_title_label.pack(side="left", padx=(8, 4), pady=4)
        self.log_grip_label = tk.Label(
            self.log_header,
            text="⋮⋮",
            bg=self._palette["panel"],
            fg=self._palette["muted"],
            font=("Segoe UI", 9),
            anchor="e",
            cursor="sb_v_double_arrow",
        )
        self.log_grip_label.pack(side="right", padx=(4, 8), pady=4)
        for widget in (self.log_header, self.log_title_label, self.log_grip_label):
            widget.bind("<ButtonPress-1>", self._log_drag_start)
            widget.bind("<B1-Motion>", self._log_drag_motion)
            widget.bind("<ButtonRelease-1>", self._log_drag_end)
            widget.bind("<Double-Button-1>", self._log_toggle_expand)

        log_body = ttk.Frame(self.log_panel)
        log_body.pack(fill="both", expand=True)
        log_wrap = ttk.Frame(log_body)
        log_wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_wrap,
            height=8,
            wrap="word",
            font=("Consolas", 9),
            state="disabled",
            bg=self._palette["log_bg"],
            fg=self._palette["log_fg"],
            insertbackground=self._palette["log_fg"],
            selectbackground=self._palette["accent"],
            selectforeground=self._palette["on_accent"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=6,
            pady=4,
        )
        self.log_scroll = ttk.Scrollbar(
            log_wrap,
            orient="vertical",
            command=self.log_text.yview,
            style="Vertical.TScrollbar",
        )
        self.log_text.configure(yscrollcommand=self.log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_scroll.pack(side="right", fill="y")
        self._log_height = 330.0
        self._log_expanded_height = 330.0
        self._log_drag = None
        self._log_auto_fill = True
        self.root.bind("<Configure>", self._on_root_configure, add="+")


    def _max_log_height(self) -> float:
        try:
            return max(80.0, self.root.winfo_height() - 16.0)
        except Exception:
            return 600.0

    def _apply_log_height(self, height: float, lift: bool = True) -> None:
        height = max(34.0, min(float(height), self._max_log_height()))
        self._log_height = height
        try:
            self.log_panel.place(
                relx=0.0, rely=1.0, x=18, y=-8, anchor="sw",
                height=int(height),
                width=max(200, self.root.winfo_width() - 36),
            )
            if lift:
                self.log_panel.lift()
        except Exception:
            pass

    def _auto_log_height(self) -> float:
        try:
            content_h = max(200.0, float(self._content.winfo_reqheight()) + 8.0)
            return max(120.0, self.root.winfo_height() - content_h - 12.0)
        except Exception:
            return 330.0

    def _restore_log_height(self) -> None:
        try:
            self.root.update_idletasks()
            if self.root.winfo_height() <= 80:
                self.root.after(100, self._restore_log_height)
                return
            raw = self._read_config().get("panel_log_height")
            if raw is None:
                self._log_auto_fill = True
                desired = self._auto_log_height()
            else:
                self._log_auto_fill = False
                try:
                    desired = float(raw)
                except (TypeError, ValueError):
                    desired = self._auto_log_height()
            desired = max(34.0, min(desired, self._max_log_height()))
            self._log_expanded_height = max(desired, 120.0)
            self._apply_log_height(desired)
        except Exception:
            pass

    def _save_log_height(self) -> None:
        self._log_save_job = None
        if getattr(self, "_log_auto_fill", False):
            return
        try:
            value = int(round(self._log_height))
            cfg = self._read_config()
            if int(cfg.get("panel_log_height", -1) or -1) != value:
                cfg["panel_log_height"] = value
                self._write_config(cfg)
        except Exception:
            pass

    def _schedule_save_log_height(self, event=None) -> None:
        if self._log_save_job:
            try:
                self.root.after_cancel(self._log_save_job)
            except Exception:
                pass
        self._log_save_job = self.root.after(350, self._save_log_height)

    def _on_root_configure(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        if getattr(self, "log_panel", None) is None:
            return
        if getattr(self, "_log_auto_fill", False):
            self._apply_log_height(self._auto_log_height(), lift=False)
        else:
            self._apply_log_height(self._log_height, lift=False)

    def _log_drag_start(self, event) -> None:
        self._log_auto_fill = False
        self._log_drag = (float(event.y_root), float(self._log_height))
        self.log_panel.lift()

    def _log_drag_motion(self, event) -> None:
        if not self._log_drag:
            return
        start_y, start_h = self._log_drag
        delta = start_y - float(event.y_root)
        self._apply_log_height(start_h + delta)

    def _log_drag_end(self, event=None) -> None:
        if not self._log_drag:
            return
        self._log_drag = None
        self._log_expanded_height = max(self._log_height, 120.0)
        self._save_log_height()

    def _log_toggle_expand(self, event=None) -> str:
        if self._log_drag:
            self._log_drag = None
        if self._log_height <= 70:
            if getattr(self, "_log_auto_fill", False):
                self._apply_log_height(self._auto_log_height())
            else:
                self._apply_log_height(self._log_expanded_height)
        else:
            self._log_expanded_height = max(self._log_height, 120.0)
            self._log_auto_fill = False
            self._apply_log_height(34)
        self._save_log_height()
        return "break"

    def _iter_comboboxes(self, widget=None) -> list[ttk.Combobox]:
        result: list[ttk.Combobox] = []
        widget = widget or self.root
        for child in widget.winfo_children():
            if isinstance(child, ttk.Combobox):
                result.append(child)
            result.extend(self._iter_comboboxes(child))
        return result

    def _style_all_comboboxes(self) -> None:
        for combo in self._iter_comboboxes():
            style_combobox_popdown(combo, self._palette)

    def _system_theme_tick(self) -> None:
        try:
            if self._theme_var.get() == "system":
                key = resolve_theme("system")
                if key != self._theme_key:
                    self.set_theme("system")
        finally:
            try:
                self.root.after(5000, self._system_theme_tick)
            except Exception:
                pass

    def _set_assistant_name(self, name: str) -> None:
        name = str(name or "").strip() or "Джарвис"
        self._assistant_name = name
        self.root.title(f"{name} — управление")
        try:
            self._name_var.set(name)
            self._wake_label_var.set(f"Только после «{name}»")
        except Exception:
            pass

    def _update_agents_name(self, old_name: str, new_name: str) -> None:
        try:
            path = APP_DIR / "AGENTS.md"
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                text = text.replace(f"Ты — {old_name}", f"Ты — {new_name}")
                text = text.replace(f"# {old_name} —", f"# {new_name} —")
                path.write_text(text, encoding="utf-8")
        except Exception:
            pass

    def _read_config(self) -> dict:
        try:
            data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _write_config(self, cfg: dict) -> None:
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        tmp.replace(CONFIG)
        self._config = cfg

    def _read_favorites(self, cfg: dict, active_base: str = "") -> list[str]:
        raw = cfg.get(FAVORITES_KEY)
        favorites: list[str] = []
        if isinstance(raw, list):
            for item in raw:
                base, _ = parse_model_spec(str(item))
                if base and base not in favorites:
                    favorites.append(base)
        if active_base and active_base not in favorites:
            favorites.insert(0, active_base)
        return favorites

    def _save_favorites(self) -> None:
        cfg = self._read_config()
        cfg[FAVORITES_KEY] = list(self._favorites)
        self._write_config(cfg)

    def refresh_models_ui(self) -> None:
        if self._models_loading:
            return
        self._models_loading = True
        self._models_result = None
        self.info_var.set("Загружаю модели OpenCode…")
        cfg = self._read_config()

        def worker() -> None:
            try:
                models = load_models_from_opencode(cfg)
                error = ""
            except Exception as exc:
                models, error = [], str(exc)
            self._models_result = (models, error)

        threading.Thread(target=worker, name="jarvis-models", daemon=True).start()
        self.root.after(100, self._poll_models_result)

    def _poll_models_result(self) -> None:
        result = getattr(self, "_models_result", None)
        if result is None:
            self.root.after(100, self._poll_models_result)
            return
        self._models_result = None
        self._models_loading = False
        self._models_loaded(*result)

    def _models_loaded(self, models: list[dict], error: str) -> None:
        if models:
            self._models_by_key = {m["key"]: m for m in models}
            msg = f"Доступно моделей: {len(models)}"
            self.info_var.set(msg)
            self.root.after(5000, lambda: self._clear_info_if(msg))
        else:
            self.info_var.set(
                f"Не удалось получить модели: {error}"
                if error else "OpenCode не вернул модели"
            )
        cfg = self._read_config()
        active_base, _ = parse_model_spec(str(cfg.get("model", "")))
        self._favorites = self._read_favorites(cfg, active_base)
        selected = self._model_var.get().strip() or active_base
        self._refresh_model_choices(selected)

    def _refresh_model_choices(self, select: str = "") -> None:
        values = list(self._favorites)
        active_base, _ = parse_model_spec(
            str(self._read_config().get("model", ""))
        )
        if active_base and active_base not in values:
            values.insert(0, active_base)
        if not values:
            self.model_combo["values"] = ["Модель"]
            self._model_var.set("Модель")
            self._update_variants_for_selection()
            return
        self.model_combo["values"] = values
        chosen = (select or self._model_var.get().strip() or active_base).strip()
        if chosen not in values:
            chosen = values[0]
        self._model_var.set(chosen)
        self._update_variants_for_selection()

    def _clear_info_if(self, text: str) -> None:
        try:
            if self.info_var.get() == text:
                self.info_var.set("")
        except Exception:
            pass

    def _update_variants_for_selection(self) -> None:
        base = self._model_var.get().strip()
        info = self._models_by_key.get(base, {})
        variants = list(info.get("variants") or [])
        values = [MODEL_VARIANT_DEFAULT] + [v for v in variants if v]
        self.variant_combo["values"] = values
        current = self._variant_var.get().strip()
        if current not in values:
            active_base, active_variant = parse_model_spec(
                str(self._read_config().get("model", ""))
            )
            if base == active_base and active_variant in values:
                current = active_variant
            else:
                current = MODEL_VARIANT_DEFAULT
        self._variant_var.set(current)

    def on_model_selected(self, event=None) -> None:
        base = self._model_var.get().strip()
        active_base, active_variant = parse_model_spec(
            str(self._read_config().get("model", ""))
        )
        self._variant_var.set(
            active_variant if base == active_base and active_variant
            else MODEL_VARIANT_DEFAULT
        )
        self._update_variants_for_selection()

    def add_model_dialog(self) -> None:
        if not self._models_by_key:
            cfg = self._read_config()
            try:
                models = load_models_from_opencode(cfg)
                self._models_by_key = {m["key"]: m for m in models}
            except Exception as exc:
                messagebox.showerror(
                    "Модели",
                    f"Не удалось получить список моделей:\n{exc}",
                    parent=self.root,
                )
                return

        p = self._palette
        win = tk.Toplevel(self.root)
        win.title("Добавить модель")
        win.geometry("760x560")
        win.transient(self.root)
        win.grab_set()
        win.configure(bg=p["bg"])
        enable_titlebar(win, dark=(self._theme_key == "dark"))

        ttk.Label(win, text="Поиск:").pack(anchor="w", padx=12, pady=(12, 2))
        query_var = tk.StringVar()
        entry = ttk.Entry(win, textvariable=query_var)
        entry.pack(fill="x", padx=12)

        list_wrap = ttk.Frame(win)
        list_wrap.pack(fill="both", expand=True, padx=12, pady=8)
        listbox = tk.Listbox(
            list_wrap,
            bg=p["field"],
            fg=p["fg"],
            selectbackground=p["accent"],
            selectforeground=p["on_accent"],
            highlightthickness=0,
            bd=0,
            activestyle="none",
            font=("Consolas", 9),
            exportselection=False,
        )
        scroll = ttk.Scrollbar(
            list_wrap, orient="vertical", command=listbox.yview,
            style="Vertical.TScrollbar",
        )
        listbox.configure(yscrollcommand=scroll.set)
        listbox.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        shown_keys: list[str] = []

        def populate(*_args) -> None:
            q = query_var.get().strip().lower()
            listbox.delete(0, "end")
            shown_keys.clear()
            for key in sorted(self._models_by_key):
                info = self._models_by_key[key]
                variants = info.get("variants") or []
                hay = f"{key} {info.get('name', '')} {' '.join(variants)}".lower()
                if q and q not in hay:
                    continue
                label = key + (f"   [{', '.join(variants)}]" if variants else "")
                listbox.insert("end", label)
                shown_keys.append(key)

        def add_base(base: str) -> None:
            base_clean, _ = parse_model_spec(base)
            if not base_clean or "/" not in base_clean or " " in base_clean:
                messagebox.showerror(
                    "Модель", "Укажите модель в формате provider/model",
                    parent=win,
                )
                return
            if base_clean not in self._favorites:
                self._favorites.append(base_clean)
                self._save_favorites()
            self._refresh_model_choices(select=base_clean)
            self._variant_var.set(MODEL_VARIANT_DEFAULT)
            self._update_variants_for_selection()
            win.destroy()

        def add_selected() -> None:
            selected = listbox.curselection()
            if selected:
                add_base(shown_keys[selected[0]])

        query_var.trace_add("write", populate)
        populate()
        entry.bind("<Return>", lambda _e: add_selected())
        listbox.bind("<Double-Button-1>", lambda _e: add_selected())

        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Label(bottom, text="Своя модель:").pack(side="left")
        custom_var = tk.StringVar()
        ttk.Entry(bottom, textvariable=custom_var, width=28).pack(
            side="left", padx=(6, 6)
        )
        ttk.Button(
            bottom, text="Добавить свою",
            command=lambda: add_base(custom_var.get()),
        ).pack(side="left", padx=(0, 12))
        ttk.Button(bottom, text="Добавить", command=add_selected).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(bottom, text="Отмена", command=win.destroy).pack(side="right")

    def remove_model(self) -> None:
        base = self._model_var.get().strip()
        if not base:
            return
        active_base, _ = parse_model_spec(
            str(self._read_config().get("model", ""))
        )
        if base == active_base:
            messagebox.showinfo(
                "Модель",
                "Нельзя удалить активную модель. Сначала примените другую.",
                parent=self.root,
            )
            return
        if base in self._favorites:
            self._favorites.remove(base)
            self._save_favorites()
            self._refresh_model_choices(select=active_base)
            self.info_var.set(f"Модель «{base}» удалена из списка.")

    def _apply_saved_change(self, done_message: str, busy_message: str) -> None:
        done_message = done_message.rstrip(". ")
        if running_pid():
            self.info_var.set(busy_message)
            stop_process()
            time.sleep(0.6)
            try:
                start_process()
            except Exception as exc:
                messagebox.showerror(
                    self._assistant_name,
                    f"Не удалось запустить ассистента:\n{exc}",
                    parent=self.root,
                )
                return
            self.info_var.set(f"{done_message}. Перезапуск выполнен.")
            self.root.after(900, self.refresh_status)
        else:
            self.info_var.set(f"{done_message}. Сохранено.")

    def _mic_label_for(self, value) -> str:
        if value in (None, "", "default"):
            return "Системный по умолчанию"
        try:
            wanted = int(value)
        except (TypeError, ValueError):
            wanted = None
        for label, index in self._mic_index.items():
            if index == wanted:
                return label
        return "Системный по умолчанию"

    def _browse_path(self, var: tk.StringVar, kind: str) -> None:
        current = var.get().strip()
        if kind == "dir":
            chosen = filedialog.askdirectory(
                parent=self.root, initialdir=current or str(APP_DIR)
            )
        else:
            chosen = filedialog.askopenfilename(parent=self.root, initialdir=str(APP_DIR))
        if chosen:
            var.set(chosen)

    def open_settings(self) -> None:
        self.refresh_microphones_ui()
        cfg = self._read_config()
        p = self._palette
        win = tk.Toplevel(self.root)
        win.title(f"Настройки — {self._assistant_name}")
        win.geometry("760x580")
        win.minsize(700, 520)
        win.transient(self.root)
        win.configure(bg=p["bg"])
        enable_titlebar(win, dark=(self._theme_key == "dark"))

        notebook = ttk.Notebook(win)
        notebook.pack(fill="both", expand=True, padx=12, pady=(12, 6))
        fields = []
        mic_labels = list(self._mic_index.keys()) or ["Системный по умолчанию"]

        for title, specs in SETTINGS_TABS:
            tab = ttk.Frame(notebook, padding=(12, 10))
            notebook.add(tab, text=title)
            for row, (path, label, kind, extra) in enumerate(specs):
                value = cfg_get(cfg, path)
                ttk.Label(tab, text=label).grid(
                    row=row, column=0, sticky="w", padx=(0, 10), pady=4
                )
                if kind == "bool":
                    var = tk.BooleanVar(value=bool(value))
                    widget = ttk.Checkbutton(tab, variable=var)
                elif kind == "choice":
                    pairs = list(extra or [])
                    label_by_value = {v: l for l, v in pairs}
                    current = label_by_value.get(str(value), pairs[0][0] if pairs else "")
                    var = tk.StringVar(value=current)
                    widget = ttk.Combobox(
                        tab, textvariable=var, state="readonly", width=32,
                        values=[l for l, _ in pairs],
                    )
                elif kind == "list":
                    text_value = ", ".join(
                        str(x) for x in (value if isinstance(value, list) else [])
                    )
                    var = tk.StringVar(value=text_value)
                    widget = ttk.Entry(tab, textvariable=var, width=52)
                elif kind == "mic":
                    var = tk.StringVar(value=self._mic_label_for(value))
                    widget = ttk.Combobox(
                        tab, textvariable=var, state="readonly", width=48,
                        values=mic_labels,
                    )
                elif kind == "path":
                    var = tk.StringVar(value="" if value is None else str(value))
                    widget = ttk.Entry(tab, textvariable=var, width=48)
                elif kind in ("int", "float"):
                    var = tk.StringVar(value="" if value is None else str(value))
                    widget = ttk.Entry(tab, textvariable=var, width=18)
                else:
                    var = tk.StringVar(value="" if value is None else str(value))
                    widget = ttk.Entry(tab, textvariable=var, width=52)
                widget.grid(row=row, column=1, sticky="w", pady=4)
                if kind == "path":
                    ttk.Button(
                        tab, text="…", width=3,
                        command=lambda v=var, k=extra: self._browse_path(v, k),
                    ).grid(row=row, column=2, sticky="w", padx=(6, 0), pady=4)
                fields.append((path, label, kind, extra, var))

        self.root.after(50, self._style_all_comboboxes)
        bottom = ttk.Frame(win)
        bottom.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Button(bottom, text="Проверить голос", command=self.test_voice).pack(
            side="left"
        )
        ttk.Button(
            bottom, text="Уровень микрофона", command=self.open_levels
        ).pack(side="left", padx=(6, 0))
        ttk.Button(bottom, text="Открыть лог", command=self.open_log).pack(
            side="left", padx=(6, 0)
        )
        ttk.Button(bottom, text="Папка", command=self.open_folder).pack(
            side="left", padx=(6, 0)
        )

        def save_settings() -> None:
            new_cfg = self._read_config()
            for path, label, kind, extra, var in fields:
                raw = var.get()
                try:
                    if kind == "bool":
                        value = bool(var.get())
                    elif kind == "choice":
                        pairs = list(extra or [])
                        label_to_value = {l: v for l, v in pairs}
                        value = label_to_value.get(str(raw), str(raw))
                    elif kind == "list":
                        value = [
                            part.strip()
                            for part in re.split(r"[,\n;]+", str(raw))
                            if part.strip()
                        ]
                    elif kind == "mic":
                        if str(raw) not in self._mic_index:
                            raise ValueError("выберите микрофон из списка")
                        value = self._mic_index[str(raw)]
                    elif kind == "int":
                        txt = str(raw).strip()
                        if not txt:
                            raise ValueError("пустое значение")
                        value = int(txt)
                    elif kind == "float":
                        txt = str(raw).strip().replace(",", ".")
                        if not txt:
                            raise ValueError("пустое значение")
                        value = float(txt)
                    else:
                        value = str(raw).strip()
                except ValueError as exc:
                    messagebox.showerror(
                        "Настройки",
                        f"Поле «{label}»: неверное значение ({exc}).",
                        parent=win,
                    )
                    return
                if path == ("wake_words",) and not value:
                    messagebox.showerror(
                        "Настройки", "Нужно хотя бы одно слово-обращение.",
                        parent=win,
                    )
                    return
                if path == ("vad", "webrtc_aggressiveness") and not 0 <= value <= 3:
                    messagebox.showerror(
                        "Настройки", "Агрессивность WebRTC VAD должна быть от 0 до 3.",
                        parent=win,
                    )
                    return
                cfg_set(new_cfg, path, value)
            old_name = self._assistant_name
            new_name = str(new_cfg.get("assistant_name") or old_name).strip() or old_name
            new_cfg["assistant_name"] = new_name
            if new_name != old_name:
                words = new_cfg.get("wake_words")
                if not isinstance(words, list):
                    words = []
                name_key = new_name.casefold().replace("ё", "е")
                if not any(
                    str(w).casefold().replace("ё", "е") == name_key for w in words
                ):
                    words.insert(0, name_key)
                new_cfg["wake_words"] = words
                prompt = str(cfg_get(new_cfg, ("whisper", "prompt"), "") or "")
                if prompt.strip() in ("", f"{old_name}.", old_name):
                    cfg_set(new_cfg, ("whisper", "prompt"), f"{new_name}.")
                title = str(new_cfg.get("session_title", "") or "")
                if title.strip() in ("", f"{old_name} — голосовой ассистент"):
                    new_cfg["session_title"] = f"{new_name} — голосовой ассистент"
                self._update_agents_name(old_name, new_name)
            self._write_config(new_cfg)
            win.destroy()
            self._mode_var.set(str(new_cfg.get("listen_mode", "wake")))
            theme = str(new_cfg.get("theme", "system"))
            if theme in THEME_LABELS:
                self._theme_var.set(theme)
                self.set_theme(theme)
            if new_name != old_name:
                self._set_assistant_name(new_name)
            self.refresh_microphones_ui()
            self._apply_saved_change(
                "Настройки применены", "Перезапускаю ассистента…"
            )

        ttk.Button(bottom, text="Отмена", command=win.destroy).pack(
            side="right", padx=(6, 0)
        )
        ttk.Button(
            bottom, text="Сохранить", command=save_settings,
            style="Accent.TButton",
        ).pack(side="right")

    def refresh_microphones_ui(self) -> None:
        try:
            microphones = list_unique_microphones()
        except Exception as exc:
            self._mic_index = {"Системный по умолчанию": None}
            self.mic_combo["values"] = ["Системный по умолчанию"]
            self._mic_var.set("Системный по умолчанию")
            self.info_var.set(f"Не удалось получить микрофоны: {exc}")
            return

        values = ["Системный по умолчанию"]
        mapping: dict[str, int | None] = {"Системный по умолчанию": None}
        for index, name in microphones:
            label = name
            if label in mapping:
                label = f"{name} ({index})"
            values.append(label)
            mapping[label] = index
        self._mic_index = mapping
        self.mic_combo["values"] = values

        current = self._read_config().get("audio", {}).get("input_device")
        if current not in (None, "", "default"):
            try:
                current = int(current)
            except (TypeError, ValueError):
                pass
        else:
            current = None
        chosen = "Системный по умолчанию"
        for label, index in mapping.items():
            if index == current:
                chosen = label
                break
        self._mic_var.set(chosen)

    def apply_mode(self) -> None:
        mode = self._mode_var.get()
        if mode not in ("wake", "always"):
            return
        cfg = self._read_config()
        cfg["listen_mode"] = mode
        self._write_config(cfg)
        if running_pid():
            self.info_var.set("Переключаю режим…")
            stop_process()
            time.sleep(0.6)
            start_process()
            label = (
                "постоянно"
                if mode == "always"
                else f"только после «{self._assistant_name}»"
            )
            self.info_var.set(f"Режим: {label}. Перезапуск выполнен.")
        else:
            label = (
                "постоянно"
                if mode == "always"
                else f"только после «{self._assistant_name}»"
            )
            self.info_var.set(f"Режим: {label}. Сохранено.")
        self.root.after(900, self.refresh_status)

    def apply_model(self) -> None:
        base = self._model_var.get().strip()
        variant = self._variant_var.get().strip()
        if not base or base == "Модель":
            return
        model = (
            base
            if not variant or variant == MODEL_VARIANT_DEFAULT
            else f"{base}#{variant}"
        )
        for prefix, port in LOCAL_MODEL_PORTS.items():
            if base.startswith(prefix) and not port_open(port):
                messagebox.showwarning(
                    "Локальная модель",
                    f"{base}\n\nСервер 127.0.0.1:{port} не отвечает. "
                    "Модель сохранена, но ответы появятся только после "
                    "запуска сервера.",
                    parent=self.root,
                )
                break
        if base not in self._favorites:
            self._favorites.append(base)
        cfg = self._read_config()
        cfg["model"] = model
        cfg[FAVORITES_KEY] = list(self._favorites)
        self._write_config(cfg)
        self._apply_saved_change(
            f"Модель: {model}.", f"Переключаю модель на {model}…"
        )

    def apply_mic(self) -> None:
        label = self._mic_var.get()
        if label not in self._mic_index:
            self.refresh_microphones_ui()
            return
        index = self._mic_index[label]
        cfg = self._read_config()
        audio = cfg.get("audio")
        if not isinstance(audio, dict):
            audio = {}
            cfg["audio"] = audio
        audio["input_device"] = index
        self._write_config(cfg)
        self._apply_saved_change(
            f"Микрофон: {label}.", f"Переключаю микрофон на {label}…"
        )

    def apply_theme_choice(self) -> None:
        setting = self._theme_var.get()
        if setting not in THEME_LABELS:
            return
        self.set_theme(setting)
        cfg = self._read_config()
        cfg["theme"] = setting
        self._write_config(cfg)
        self.info_var.set(f"Тема: {THEME_LABELS[setting].lower()}.")

    def set_theme(self, setting: str) -> None:
        if setting not in THEME_LABELS:
            setting = "system"
        key = resolve_theme(setting)
        self._theme_setting = setting
        self._theme_key = key
        self._palette = THEMES[key]
        apply_theme(self.root, setting)
        self._recolor_widgets()
        enable_titlebar(self.root, dark=(key == "dark"))
        self._style_all_comboboxes()

    def _recolor_widgets(self) -> None:
        p = self._palette
        try:
            self.status_dot.configure(bg=p["bg"])
        except Exception:
            pass
        try:
            self.log_text.configure(
                bg=p["log_bg"],
                fg=p["log_fg"],
                insertbackground=p["log_fg"],
                selectbackground=p["accent"],
                selectforeground=p["on_accent"],
            )
            self.log_panel.configure(
                bg=p["bg"], highlightbackground=p["border"]
            )
            self.log_header.configure(bg=p["panel"])
            self.log_title_label.configure(bg=p["panel"], fg=p["accent"])
            self.log_grip_label.configure(bg=p["panel"], fg=p["muted"])
        except Exception:
            pass

    def apply_topmost(self) -> None:
        self.root.attributes("-topmost", bool(self._topmost.get()))

    # ---- Статус -----------------------------------------------------------

    def refresh_status(self) -> None:
        pid = running_pid()
        if pid:
            self._starting_until = 0.0
            self.status_dot.config(fg="#2ecc71")
            self.status_var.set(f"Работает · PID {pid}")
            self.start_btn.state(["disabled"])
            self.stop_btn.state(["!disabled"])
            self.restart_btn.state(["!disabled"])
        else:
            if self._starting_until and time.monotonic() < self._starting_until:
                self.status_dot.config(fg="#f39c12")
                self.status_var.set("Запускается…")
                self.start_btn.state(["disabled"])
                self.stop_btn.state(["disabled"])
                self.restart_btn.state(["disabled"])
            else:
                self._starting_until = 0.0
                self.status_dot.config(fg="#e74c3c")
                self.status_var.set("Остановлена")
                self.start_btn.state(["!disabled"])
                self.stop_btn.state(["disabled"])
                self.restart_btn.state(["!disabled"])

        try:
            state = json.loads(STATE.read_text(encoding="utf-8"))
            session = state.get("session_id") or "—"
        except Exception:
            session = "—"
        self.session_var.set(f"Сессия OpenCode: {session}")

        self._autostart.set(AUTOSTART_LNK.is_file())

        text = self._read_log_tail()
        if text != self._last_log:
            self._last_log = text
            self.log_text.config(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.insert("end", text)
            self.log_text.see("end")
            self.log_text.config(state="disabled")

        if not self._refresh_scheduled:
            self._refresh_scheduled = True
            self.root.after(2000, self._refresh_tick)

    def _refresh_tick(self) -> None:
        self._refresh_scheduled = False
        self.refresh_status()

    def _read_log_tail(self) -> str:
        for path in (LOG_FILE, CONSOLE_LOG):
            try:
                if path.is_file() and path.stat().st_size:
                    lines = path.read_text(
                        encoding="utf-8", errors="replace"
                    ).splitlines()
                    tail = "\n".join(lines[-80:])
                    return tail or "(пусто)"
            except Exception:
                continue
        return "Лог появится после запуска ассистента."

    # ---- Действия ---------------------------------------------------------

    def start(self) -> None:
        if running_pid():
            self.info_var.set(f"{self._assistant_name} уже работает.")
            self.refresh_status()
            return
        try:
            start_process()
        except Exception as exc:
            messagebox.showerror(self._assistant_name, f"Не удалось запустить ассистента:\n{exc}")
            return
        self._starting_until = time.monotonic() + 15
        self.info_var.set("Запускаю ассистента…")
        self.refresh_status()
        self.root.after(8000, self._verify_start)

    def _verify_start(self) -> None:
        if not running_pid():
            self._starting_until = 0.0
            self.info_var.set("Не удалось запустить. Откройте «Лог».")
            messagebox.showerror(
                self._assistant_name,
                "Ассистент не запустился.\n\n"
                "Откройте «Лог» в панели и посмотрите последние строки.",
            )
        else:
            self.info_var.set("Ассистент запущен.")
        self.refresh_status()

    def stop(self) -> None:
        was_running = stop_process()
        self._starting_until = 0.0
        self.info_var.set(
            "Ассистент остановлен." if was_running else "Ассистент не был запущен."
        )
        self.refresh_status()

    def restart(self) -> None:
        stop_process()
        self._starting_until = time.monotonic() + 15
        self.info_var.set("Перезапускаю ассистента…")
        self.refresh_status()
        self.root.after(900, self._restart_start)

    def _restart_start(self) -> None:
        try:
            start_process()
        except Exception as exc:
            messagebox.showerror(self._assistant_name, f"Не удалось запустить ассистента:\n{exc}")
            self._starting_until = 0.0
            return
        self.root.after(8000, self._verify_start)

    def show_microphones(self) -> None:
        try:
            microphones = list_unique_microphones()
        except Exception as exc:
            messagebox.showerror("Микрофоны", f"Не удалось получить список:\n{exc}")
            return
        lines = ["Системный по умолчанию"]
        lines.extend(name for _index, name in microphones)
        output = "\n".join(lines)

        p = self._palette
        window = tk.Toplevel(self.root)
        window.title("Микрофоны")
        window.geometry("660x460")
        window.transient(self.root)
        window.configure(bg=p["bg"])
        enable_titlebar(window, dark=(self._theme_key == "dark"))
        wrap = ttk.Frame(window)
        wrap.pack(fill="both", expand=True, padx=10, pady=10)
        text = tk.Text(
            wrap,
            wrap="word",
            font=("Consolas", 9),
            padx=8,
            pady=8,
            bg=p["field"],
            fg=p["fg"],
            insertbackground=p["fg"],
            selectbackground=p["accent"],
            selectforeground=p["on_accent"],
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        scroll = ttk.Scrollbar(
            wrap, orient="vertical", command=text.yview,
            style="Vertical.TScrollbar",
        )
        text.configure(yscrollcommand=scroll.set)
        text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        text.insert("1.0", output or "(нет вывода)")
        text.config(state="disabled")

    def open_levels(self) -> None:
        try:
            subprocess.Popen(
                [str(PYTHON_CONSOLE), str(ASYA), "--levels"],
                cwd=str(APP_DIR),
                creationflags=CREATE_NEW_CONSOLE,
            )
            self.info_var.set(
                "Открыто окно уровня микрофона. Говорите; Ctrl+C — закрыть."
            )
        except Exception as exc:
            messagebox.showerror("Микрофон", f"Не удалось открыть проверку:\n{exc}")

    def test_voice(self) -> None:
        try:
            subprocess.Popen(
                [
                    str(PYTHONW),
                    str(ASYA),
                    "--say",
                    (
                        f"Проверка голоса {self._assistant_name}. "
                        "Если вы это слышите, всё работает."
                    ),
                ],
                cwd=str(APP_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            self.info_var.set(
                "Озвучка запущена. Если не слышно — проверьте устройство вывода Windows."
            )
        except Exception as exc:
            messagebox.showerror("Озвучка", f"Не удалось запустить озвучку:\n{exc}")

    def open_config(self) -> None:
        try:
            if CONFIG.is_file():
                os.startfile(str(CONFIG))
            else:
                messagebox.showerror(self._assistant_name, f"Файл не найден:\n{CONFIG}")
        except Exception as exc:
            messagebox.showerror(self._assistant_name, f"Не удалось открыть config.json:\n{exc}")

    def open_log(self) -> None:
        path = LOG_FILE if LOG_FILE.is_file() else (
            CONSOLE_LOG if CONSOLE_LOG.is_file() else None
        )
        if not path:
            messagebox.showinfo(self._assistant_name, "Лог пока пуст — запустите ассистента.")
            return
        try:
            os.startfile(str(path))
        except Exception as exc:
            messagebox.showerror(self._assistant_name, f"Не удалось открыть лог:\n{exc}")

    def open_folder(self) -> None:
        try:
            os.startfile(str(APP_DIR))
        except Exception as exc:
            messagebox.showerror(self._assistant_name, f"Не удалось открыть папку:\n{exc}")

    def toggle_autostart(self) -> None:
        want = bool(self._autostart.get())
        try:
            if want:
                create_autostart()
                self.info_var.set("Автозапуск включён: ассистент будет стартовать при входе.")
            else:
                remove_autostart()
                self.info_var.set("Автозапуск выключен.")
        except Exception as exc:
            messagebox.showerror("Автозапуск", str(exc))
            self.info_var.set("Не удалось изменить автозапуск.")
        finally:
            self._autostart.set(AUTOSTART_LNK.is_file())

    def request_show(self) -> None:
        self._show_requested = True

    def _poll_show_requests(self) -> None:
        if getattr(self, "_show_requested", False):
            self._show_requested = False
            self.show_window()
        try:
            self.root.after(200, self._poll_show_requests)
        except Exception:
            pass

    def show_window(self) -> None:
        try:
            self.root.deiconify()
            try:
                if self.root.state() == "iconic":
                    self.root.state("normal")
            except Exception:
                pass
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(
                250,
                lambda: self.root.attributes("-topmost", bool(self._topmost.get())),
            )
            self.root.focus_force()
        except Exception:
            pass

    def hide_to_tray(self) -> None:
        self._save_log_height()
        try:
            self.root.withdraw()
        except Exception:
            pass

    def close_fully(self) -> None:
        self._save_log_height()
        try:
            if running_pid():
                stop_process()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def _show_close_dialog(self) -> None:
        p = self._palette
        win = tk.Toplevel(self.root)
        win.title(self._assistant_name)
        win.transient(self.root)
        win.resizable(False, False)
        win.configure(bg=p["bg"])
        enable_titlebar(win, dark=(self._theme_key == "dark"))
        frame = ttk.Frame(win, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(
            frame,
            text=f"Свернуть {self._assistant_name} в трей или закрыть полностью?",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text=(
                "В трее ассистент продолжит работать. "
                "«Закрыть полностью» остановит его."
            ),
            style="Muted.TLabel",
            wraplength=420,
        ).pack(anchor="w", pady=(6, 12))
        remember = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame, text="Запомнить выбор", variable=remember
        ).pack(anchor="w", pady=(0, 14))
        btns = ttk.Frame(frame)
        btns.pack(fill="x")

        def choose(action: str) -> None:
            if remember.get():
                cfg = self._read_config()
                cfg["panel_close_action"] = action
                self._write_config(cfg)
            try:
                win.grab_release()
                win.destroy()
            except Exception:
                pass
            if action == "tray":
                self.hide_to_tray()
            else:
                self.close_fully()

        ttk.Button(
            btns, text="Закрыть полностью", command=lambda: choose("close")
        ).pack(side="left")
        ttk.Button(btns, text="Отмена", command=win.destroy).pack(side="right")
        ttk.Button(
            btns, text="Свернуть в трей", command=lambda: choose("tray"),
            style="Accent.TButton",
        ).pack(side="right", padx=(0, 6))
        win.update_idletasks()
        try:
            x = self.root.winfo_rootx() + (
                self.root.winfo_width() - win.winfo_width()
            ) // 2
            y = self.root.winfo_rooty() + (
                self.root.winfo_height() - win.winfo_height()
            ) // 2
            win.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass
        win.grab_set()
        win.protocol("WM_DELETE_WINDOW", win.destroy)

    def on_close(self) -> None:
        self._save_log_height()
        if not running_pid():
            try:
                self.root.destroy()
            except Exception:
                pass
            return
        action = str(self._read_config().get("panel_close_action") or "ask")
        if action == "tray":
            self.hide_to_tray()
        elif action == "close":
            self.close_fully()
        else:
            self._show_close_dialog()


def main() -> int:
    if send_show_to_panel():
        return 0
    root = tk.Tk()
    theme = "system"
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        theme = str(cfg.get("theme", "system"))
    except Exception:
        pass
    if theme not in THEME_LABELS:
        theme = "system"
    apply_theme(root, theme)
    app = AsyaControl(root)
    start_panel_server(app.request_show)
    root.update_idletasks()
    enable_titlebar(root, dark=(app._theme_key == "dark"))
    width = root.winfo_width()
    height = root.winfo_height()
    x = max(0, (root.winfo_screenwidth() - width) // 2)
    y = max(0, (root.winfo_screenheight() - height) // 2)
    root.geometry(f"+{x}+{y}")
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
