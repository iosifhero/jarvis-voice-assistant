#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Джарвис — голосовой ассистент для OpenCode на Windows.

Слушает микрофон, ждёт слово «Джарвис», распознаёт команду локальным
whisper.cpp (CUDA), отправляет её в OpenCode через `opencode run` и
озвучивает ответ (edge-tts, запасной вариант — Windows SAPI).

Запуск:
    python asya.py

Полезные режимы:
    python asya.py --devices            список микрофонов
    python asya.py --levels             показывать уровень и порог VAD
    python asya.py --transcribe file.wav
    python asya.py --say "привет"       проверить озвучку
    python asya.py --test-audio file.wav [--force] [--no-tts]
    python asya.py --selftest           быстрые проверки без звука
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import ctypes
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import wave
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

try:
    import numpy as np
except ImportError:  # pragma: no cover
    print("Не установлен numpy. Выполните: python -m pip install numpy")
    raise

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover
    sd = None

try:
    import edge_tts
except ImportError:  # pragma: no cover
    edge_tts = None

try:
    import webrtcvad
except Exception:  # pragma: no cover
    webrtcvad = None

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None


APP_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = APP_DIR / "config.json"
STATE_PATH = APP_DIR / "state.json"
PID_PATH = APP_DIR / "asya.pid"
LOG_DIR = APP_DIR / "logs"
TEMP_DIR = Path(tempfile.gettempdir()) / "asya-voice"

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FRAME_MS = 30
SAMPLE_RATE = 16000

LOG = logging.getLogger("asya")

DEFAULTS: dict[str, Any] = {
    "assistant_name": "Джарвис",
    "wake_words": [
        "джарвис", "джарвиз", "жарвис", "зарвис",
        "джарви", "зарви", "жарви", "jarvis", "jarvice", "jarvi", "jarviz",
    ],
    "wake_phrases": ["джар вис", "зар вис", "жар вис"],
    "language": "ru",
    "model": "opencode-go/deepseek-v4.1-flash",
    "agent": "",
    "session_title": "Джарвис — голосовой ассистент",
    "workdir": str(APP_DIR),
    "auto_approve": True,
    "listen_mode": "wake",          # wake | always
    "followup_timeout_sec": 8,      # ожидание команды после одного имени
    "conversation_followup_sec": 0, # 0 = после ответа снова ждём имя
    "addressee_filter": True,       # не выполнять фразу, если она не считается обращённой к ассистенту
    "theme": "system",             # system | dark | light (панель управления)
    "greet_on_start": False,
    "beep": True,
    "tts_enabled": True,
    "tts_engine": "auto",          # auto | piper | edge | sapi
    "voice": "ru-RU-SvetlanaNeural",
    "piper_model": str(
        Path.home() / ".local/share/piper-voices/ru_RU-irina-medium.onnx"
    ),
    "piper_length_scale": 1.0,
    "tts_rate": "+5%",
    "tts_volume": "+0%",
    "tts_timeout_sec": 5,
    "max_speech_chars": 900,
    "sapi_voice": "Microsoft Irina Desktop",
    "sapi_rate": 0,
    "whisper": {
        "exe": "C:/Tools/whisper/cuda/Release/whisper-cli.exe",
        "model": str(Path.home() / ".local/share/whisper-cpp/ggml-large-v3-q5_0.bin"),
        "prompt": "Джарвис.",
        "threads": 8,
        "timeout_sec": 60,
    },
    "opencode": {
        "exe": "",
        "timeout_sec": 180,
    },
    "audio": {
        "input_device": None,
        "normalize_utterance": True,
        "max_gain": 8.0,
        "save_utterances": False,
    },
    "vad": {
        "start_frames": 3,
        "end_silence_ms": 1100,
        "min_speech_ms": 200,
        "min_total_speech_ms": 400,
        "max_utterance_sec": 20,
        "pre_roll_ms": 500,
        "margin_db": 8,
        "min_threshold_db": -65,
        "calibration_sec": 1.0,
    },
}

ALLOWED_PREFIXES = {
    "эй", "слушай", "послушай", "слышь", "окей", "ок", "алло", "привет",
    "здравствуй", "добрый", "доброе", "день", "утро", "вечер", "ну",
    "так", "ладно", "хорошо", "давай", "пожалуйста", "прости", "извини",
    "а", "о", "и", "э", "эм", "мм", "м", "хм",
}

EXIT_PHRASES = {
    "пока", "до свидания", "стоп", "хватит", "замолчи", "отбой",
    "выключись", "конец связи", "спасибо пока", "пока джарвис",
    "стоп джарвис", "хватит джарвис",
}

NEW_CHAT_PHRASES = (
    "новый разговор",
    "новый чат",
    "сбрось контекст",
    "забудь все",
    "забудь всё",
    "начни заново",
    "очисти контекст",
)

BAD_TRANSCRIPTS = {
    "продолжение следует",
    "субтитры",
    "спасибо за просмотр",
    "подпишитесь на канал",
    "музыка",
    "тишина",
    "аплодисменты",
    "смех",
    "звук",
}

# Типичные галлюцинации whisper на шуме/тишине.
BAD_TRANSCRIPT_PATTERNS = (
    "субтитры создавал",
    "спасибо за субтитры",
    "редактор субтитров",
    "продолжение следует",
    "подпишись",
    "подпишитесь",
    "dimatorzok",
    "dima torzok",
    "алексею дубровскому",
    "алексей дубровский",
    "корректор",
)

MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
WEEKDAYS = (
    "понедельник", "вторник", "среда", "четверг",
    "пятница", "суббота", "воскресенье",
)


# ---------------------------------------------------------------------------
# Утилиты
# ---------------------------------------------------------------------------


def setup_logging(debug: bool = False) -> None:
    if LOG.handlers:
        LOG.setLevel(logging.DEBUG if debug else logging.INFO)
        return
    LOG.setLevel(logging.DEBUG if debug else logging.INFO)
    LOG.propagate = False

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(message)s"))
    LOG.addHandler(console)

    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            LOG_DIR / "asya.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)-7s %(message)s")
        )
        LOG.addHandler(file_handler)
    except OSError:
        pass

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def expand_path(value: str) -> str:
    if not value:
        return value
    expanded = os.path.expandvars(os.path.expanduser(str(value)))
    if not os.path.isabs(expanded):
        expanded = str((APP_DIR / expanded).resolve())
    return expanded


def deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            cfg = deep_merge(cfg, raw)
        except Exception as exc:
            raise SystemExit(f"Не удалось прочитать {path}: {exc}") from exc

    cfg["workdir"] = expand_path(cfg["workdir"])
    cfg["whisper"]["exe"] = expand_path(cfg["whisper"]["exe"])
    cfg["whisper"]["model"] = expand_path(cfg["whisper"]["model"])
    cfg["opencode"]["exe"] = expand_path(cfg["opencode"]["exe"])
    cfg["wake_words"] = [str(w).strip() for w in cfg.get("wake_words", []) if str(w).strip()]
    if not cfg["wake_words"]:
        cfg["wake_words"] = ["ася"]
    return cfg


def _version_key(value: str) -> tuple:
    parts = re.findall(r"\d+", value)
    return tuple(int(p) for p in parts) if parts else (0,)


def find_opencode(explicit: str = "") -> str:
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return str(path)
        raise FileNotFoundError(f"opencode-cli.exe не найден по пути: {path}")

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
        candidates.sort(key=lambda p: _version_key(p.parent.name), reverse=True)
        return str(candidates[0])

    raise FileNotFoundError(
        "Не найден opencode-cli.exe. Укажите полный путь в config.json -> opencode.exe"
    )


def find_tool(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidate = Path(local) / "Microsoft" / "WinGet" / "Links" / f"{name}.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def rms_db(pcm: bytes) -> float:
    if not pcm:
        return -90.0
    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return -90.0
    rms = float(np.sqrt(np.mean(samples * samples)))
    if rms < 1.0:
        return -90.0
    return 20.0 * math.log10(rms / 32768.0)


def pid_running(pid: int) -> bool:
    if pid <= 0:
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


def beep(cfg: dict, kind: str = "wake") -> None:
    if not cfg.get("beep", True) or not winsound:
        return
    try:
        if kind == "wake":
            winsound.Beep(1100, 60)
        elif kind == "timeout":
            winsound.Beep(620, 90)
    except Exception:
        pass


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)


def normalize_pcm(pcm: bytes, max_gain: float = 8.0) -> tuple[bytes, float]:
    """Мягко усиливает тихую речь перед отправкой в whisper."""
    if not pcm:
        return pcm, 1.0
    samples = np.frombuffer(pcm, dtype=np.int16)
    if samples.size == 0:
        return pcm, 1.0
    peak = int(np.max(np.abs(samples.astype(np.int32))))
    if peak < 8:
        return pcm, 1.0
    target = 0.85 * 32767.0
    gain = min(max_gain, target / peak)
    if gain <= 1.15:
        return pcm, 1.0
    boosted = np.clip(samples.astype(np.float32) * gain, -32768, 32767)
    return boosted.astype(np.int16).tobytes(), gain


def ensure_wav16(path: Path) -> tuple[Path, bool]:
    """Возвращает (путь к wav 16k mono 16-bit, создан_ли_временный_файл)."""
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Файл не найден: {path}")

    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wav:
                if (
                    wav.getframerate() == SAMPLE_RATE
                    and wav.getnchannels() == 1
                    and wav.getsampwidth() == 2
                ):
                    return path, False
        except Exception:
            pass

    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Для конвертации нужен ffmpeg (winget install Gyan.FFmpeg)")
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TEMP_DIR / f"input-{uuid.uuid4().hex}.wav"
    subprocess.run(
        [ffmpeg, "-y", "-loglevel", "error", "-i", str(path),
         "-ar", str(SAMPLE_RATE), "-ac", "1", "-sample_fmt", "s16", str(out)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW,
    )
    return out, True


# ---------------------------------------------------------------------------
# Быстрые команды и проверка обращения
# ---------------------------------------------------------------------------

COMMANDS_PATH = APP_DIR / "commands.json"

DEFAULT_COMMANDS: list[dict[str, str]] = []

MEDIA_PHRASES: dict[str, tuple[str, ...]] = {
    "next": (
        "следующий трек", "следующая песня", "следующую песню",
        "следующий", "дальше", "переключи трек", "переключить трек",
        "включи следующий трек", "включи следующий",
    ),
    "prev": (
        "предыдущий трек", "предыдущая песня", "предыдущую песню",
        "предыдущий", "назад", "переключи назад",
        "включи предыдущий трек",
    ),
    "play_pause": (
        "пауза", "поставь на паузу", "плей", "плей пауза", "плей-пауза",
        "воспроизведение", "возобнови", "возобнови воспроизведение",
        "продолжи воспроизведение", "играй",
    ),
    "stop": (
        "стоп музыка", "останови музыку", "выключи музыку",
        "остановить музыку", "останови воспроизведение",
        "стоп воспроизведение", "останови трек",
    ),
    "volume_up": (
        "громче", "сделай громче", "увеличь громкость",
        "прибавь звук", "прибавь громкость", "добавь звук",
    ),
    "volume_down": (
        "тише", "сделай тише", "уменьши громкость",
        "убавь звук", "убавь громкость",
    ),
    "mute": (
        "выключи звук", "без звука", "заглуши звук",
        "отключи звук", "мьют",
    ),
}

MEDIA_DESCRIPTIONS = {
    "next": "следующий трек",
    "prev": "предыдущий трек",
    "play_pause": "пауза или воспроизведение",
    "stop": "остановить музыку",
    "volume_up": "сделать громче",
    "volume_down": "сделать тише",
    "mute": "выключить звук",
}

MEDIA_KEYS = {
    "next": 0xB0,
    "prev": 0xB1,
    "stop": 0xB2,
    "play_pause": 0xB3,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
}

COMMAND_LIST_PHRASES = {
    "какие команды", "список команд", "покажи команды",
    "какие у тебя команды", "мои команды", "озвучь команды",
    "какие есть команды",
}

COMMAND_HELP_PHRASES = {
    "помощь по командам", "как добавить команду", "как добавить команды",
    "как создать команду", "как удалить команду", "правила команд",
}

COMMAND_DELIM_RE = re.compile(
    r"(?i)(?:\s+(?:действие|делай|выполняй|отвечай|говори|скажи|то|тогда)\b"
    r"[\s:,—–-]*|\s*[:—–]\s*|\s+-\s+|,\s*|\.\s+)"
)

ACTION_START_RE = re.compile(
    r"(?i)\b(?:открой|открыть|запусти|запустить|скажи|сказать|ответь|ответить|"
    r"включи|включить|выключи|выключить|переключи|поставь|поставить|"
    r"найди|найти|покажи|показать|сделай|сделать|выполни|выполнить|"
    r"нажми|нажать|останови|остановить|создай|создать|напиши|написать|"
    r"расскажи|объясни|установи|проверь)\b"
)

NON_ADDRESSED_CUES = (
    "не тебе", "не для тебя", "не с тобой", "я не тебе", "я не с тобой",
    "я не тебя", "это не тебе", "это не для тебя", "отстань", "не мешай",
    "я не ей", "я не ему", "я сказал", "я сказала", "я же сказал",
    "я же сказала",
)

ADDRESS_IMPERATIVES = (
    "открой", "закрой", "включи", "выключи", "поставь", "запусти",
    "найди", "покажи", "скажи", "расскажи", "посчитай", "напиши",
    "создай", "удали", "убери", "добавь", "запомни", "переведи",
    "объясни", "проверь", "посмотри", "измени", "переключи", "сделай",
    "давай", "напомни", "позови", "вызови", "настрой", "почисти",
    "сверни", "разверни", "увеличь", "уменьши", "продолжай", "повтори",
    "ответь", "помоги", "подскажи", "забудь", "останови", "выключись",
    "замолчи", "поиграй", "дальше", "громче", "тише", "пауза", "стоп",
    "хватит", "пока",
)

QUESTION_WORDS = {
    "который", "сколько", "что", "кто", "где", "когда", "почему", "зачем",
    "как", "какой", "какая", "какое", "какие", "куда", "чей", "чья", "чьё",
    "можно", "нельзя", "можешь", "умеешь",
}

SHORT_ADDRESSED = {
    "да", "нет", "ок", "окей", "хорошо", "ладно", "спасибо", "пожалуйста",
    "привет", "здравствуй", "здравствуйте", "приветствую", "ага", "угу",
    "конечно", "понятно",
}


def _strip_quotes(value: str) -> str:
    return (value or "").strip().strip("«»\"'„“”‘’").strip()


def is_list_commands_query(text: str) -> bool:
    """«покажи команду/команды», «какие команды», «список команд» и т.п."""
    norm = normalize_text(text)
    if not norm:
        return False
    if norm in COMMAND_LIST_PHRASES:
        return True
    if re.fullmatch(
        r"(?:покажи|показать|выведи|назови|перечисли|озвучь|скажи)\s+"
        r"(?:мне\s+)?(?:список\s+|все\s+|мои\s+|твои\s+|какие\s+)?"
        r"команд[аыу]?(?:\s+есть)?",
        norm,
    ):
        return True
    if re.fullmatch(
        r"(?:какие|что\s+за)\s+(?:у\s+тебя\s+|мои\s+|твои\s+|есть\s+)*"
        r"команд[аыу]?(?:\s+есть)?",
        norm,
    ):
        return True
    if re.fullmatch(r"список\s+команд[аы]?", norm):
        return True
    return False


def press_media_action(action: str) -> bool:
    """Нажимает системную медиа-клавишу (Windows)."""
    vk = MEDIA_KEYS.get(str(action).lower())
    if not vk or os.name != "nt":
        return False
    repeats = 5 if action in ("volume_up", "volume_down") else 1
    try:
        user32 = ctypes.windll.user32
        for _ in range(repeats):
            user32.keybd_event(vk, 0, 0, 0)
            time.sleep(0.03)
            user32.keybd_event(vk, 0, 2, 0)
            time.sleep(0.05)
        return True
    except Exception as exc:
        LOG.debug("[команда] медиа-клавиша %s: %s", action, exc)
        return False


def classify_action(action: str) -> tuple[str, str]:
    """Превращает фразу действия в (тип, значение): reply / media / opencode."""
    raw = _strip_quotes(action).strip().rstrip(" .")
    norm = normalize_text(raw)
    for kind, phrases in MEDIA_PHRASES.items():
        for phrase in phrases:
            if norm == phrase or norm in (f"нажми {phrase}", f"нажать {phrase}"):
                return "media", kind
    m = re.match(r"(?i)^\s*(скажи|ответь|говори|произнеси|отвечай)\b[\s:,—–-]*(.*)$", raw)
    if m and m.group(2).strip():
        reply = _strip_quotes(m.group(2))
        if reply:
            return "reply", reply
    return "opencode", raw


def describe_command(action: str, value: str) -> str:
    if action == "media":
        return MEDIA_DESCRIPTIONS.get(value, value)
    if action == "reply":
        return f"отвечать: {value}"
    return f"выполнять: {value}"


class CommandBook:
    """Пользовательские быстрые команды в commands.json."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else COMMANDS_PATH

    def ensure(self) -> None:
        if not self.path.is_file():
            self._save([dict(item) for item in DEFAULT_COMMANDS])

    def _load(self) -> list[dict[str, str]]:
        if not self.path.is_file():
            return [dict(item) for item in DEFAULT_COMMANDS]
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            LOG.warning("[команды] не удалось прочитать %s: %s", self.path, exc)
            return [dict(item) for item in DEFAULT_COMMANDS]
        items = data.get("commands", []) if isinstance(data, dict) else data
        result: list[dict[str, str]] = []
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                phrase = normalize_text(str(item.get("phrase", "")))
                action = str(item.get("action", "opencode")).strip().lower()
                value = str(item.get("value", "")).strip()
                if not phrase or not value:
                    continue
                if action not in ("media", "reply", "opencode"):
                    action = "opencode"
                if action == "media" and value not in MEDIA_KEYS:
                    continue
                result.append({"phrase": phrase, "action": action, "value": value})
        return result

    def _save(self, commands: list[dict[str, str]]) -> None:
        try:
            self.path.write_text(
                json.dumps({"commands": commands}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            LOG.warning("[команды] не удалось сохранить %s: %s", self.path, exc)

    def all(self) -> list[dict[str, str]]:
        return self._load()

    def find(self, phrase: str) -> Optional[dict[str, str]]:
        key = normalize_text(phrase)
        if not key:
            return None
        for command in self._load():
            if command["phrase"] == key:
                return command
        return None

    def add(self, phrase: str, action: str, value: str) -> tuple[str, str]:
        key = normalize_text(phrase)
        commands = self._load()
        description = describe_command(action, value)
        for command in commands:
            if command["phrase"] == key:
                command["action"] = action
                command["value"] = value
                self._save(commands)
                return "updated", description
        commands.append({"phrase": key, "action": action, "value": value})
        self._save(commands)
        return "added", description

    def remove(self, phrase: str) -> bool:
        key = normalize_text(phrase)
        commands = self._load()
        kept = [command for command in commands if command["phrase"] != key]
        if len(kept) == len(commands):
            return False
        self._save(kept)
        return True

    def clear(self) -> int:
        commands = self._load()
        if not commands:
            return 0
        self._save([])
        return len(commands)


def parse_add_command(text: str) -> Optional[tuple[str, str]]:
    """Разбирает «добавь команду: на слово X — действие Y» → (фраза, действие)."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.search(
        r"(?i)\b(?:добавь|добавить|создай|создать|запомни|запиши)\b"
        r"(?:\s+новую)?\s+команду\b[\s:,—–-]*(.*)$",
        raw,
    )
    if m:
        rest = m.group(1)
    else:
        m = re.match(
            r"(?i)^\s*(?:добавь|добавить)\s+(?:на|по)\s+(?:слово|фразу)\b[\s:,—–-]*(.*)$",
            raw,
        )
        if not m:
            return None
        rest = m.group(1)
    rest = rest.strip()
    rest = re.sub(
        r"(?i)^(?:на|по)\s+(?:слово|фразу|команду)\b[\s:,—–-]*", "", rest
    )
    rest = re.sub(
        r"(?i)^(?:когда|если)\s+(?:я\s+)?(?:скажу|говорю|произнесу|услышишь)\b"
        r"[\s:,—–-]*",
        "",
        rest,
    )
    if not rest:
        return None
    mq = re.match(r"^[«\"„“'‘]([^»\"”’'‘]+)[»\"”’'‘]\s*(.*)$", rest)
    if mq:
        phrase = mq.group(1)
        tail = mq.group(2).strip()
        tail = re.sub(
            r"(?i)^(?:действие|делай|выполняй|отвечай|говори|скажи|то|тогда)\b"
            r"[\s:,—–-]*",
            "",
            tail,
        )
        action = tail.lstrip(" \t:,—–-.")
    else:
        md = COMMAND_DELIM_RE.search(rest)
        if md:
            phrase = rest[:md.start()]
            action = rest[md.end():]
        else:
            # Whisper иногда не ставит запятую/тире: «на слово браузер открой ...».
            ma = ACTION_START_RE.search(rest)
            if not ma or ma.start() == 0:
                return None
            phrase = rest[:ma.start()]
            action = rest[ma.start():]
    phrase = _strip_quotes(phrase).strip(" \t,.;:!?—–-")
    action = _strip_quotes(action).strip()
    if action.endswith(".") and not action.endswith("..."):
        action = action[:-1].rstrip()
    phrase_norm = normalize_text(phrase)
    if not phrase_norm or not action:
        return None
    if len(phrase_norm) > 80 or len(action) > 500:
        return None
    return phrase_norm, action


def parse_delete_command(text: str) -> Optional[tuple[str, str]]:
    """Разбирает «удали команду X» / «удали все команды»."""
    raw = (text or "").strip()
    m = re.match(
        r"(?i)^\s*(?:удали|удалить|убери|убрать|забудь|сотри|очисти)\s+"
        r"(?:(все|всю)\s+)?команд[ауы]?\b[\s:,—–-]*(.*)$",
        raw,
    )
    if not m:
        return None
    if m.group(1):
        return "all", ""
    rest = m.group(2).strip()
    rest = re.sub(r"(?i)^(?:на|по)\s+(?:слово|фразу)\b[\s:,—–-]*", "", rest)
    if not rest:
        return None
    phrase = _strip_quotes(rest).strip(" \t,.;:!?—–-")
    key = normalize_text(phrase)
    return ("one", key) if key else None


def looks_like_add_command_intent(text: str) -> bool:
    norm = normalize_text(text)
    return bool(
        re.search(
            r"(?:добавь|добавить|создай|создать|запомни|запиши)", norm
        )
        and re.search(r"(?:команду|на слово|на фразу)", norm)
    )


def looks_like_delete_command_intent(text: str) -> bool:
    norm = normalize_text(text)
    return bool(
        re.match(r"^(?:удали|удалить|убери|убрать|забудь|сотри|очисти)\b", norm)
        and "команд" in norm
    )


def looks_addressed_to_assistant(
    text: str, commands: Optional[CommandBook] = None
) -> bool:
    """Грубая проверка: похоже ли продолжение после имени на обращение к Джарвису.

    Нужна только после одинокого «Джарвис», чтобы не выполнять реплики
    фонового разговора. Явная команда после имени обрабатывается всегда.
    """
    raw = (text or "").strip()
    if not raw:
        return False
    norm = normalize_text(raw)
    if not norm:
        return False
    if any(cue in norm for cue in NON_ADDRESSED_CUES):
        return False
    if commands is not None and commands.find(norm):
        return True
    if parse_add_command(raw) or parse_delete_command(raw):
        return True
    if is_list_commands_query(raw) or norm in COMMAND_HELP_PHRASES:
        return True
    if is_exit(norm) or is_new_chat(norm) or local_answer(raw):
        return True
    words = norm.split()
    if any(norm == verb or norm.startswith(verb + " ") for verb in ADDRESS_IMPERATIVES):
        return True
    if any(word in QUESTION_WORDS for word in words):
        return True
    if raw.rstrip().endswith("?"):
        return True
    if norm in SHORT_ADDRESSED:
        return True
    if any(tok in words for tok in ("пожалуйста", "скажи", "подскажи", "помоги", "нужно", "надо", "хочу")):
        return True
    return False


# ---------------------------------------------------------------------------
# Распознавание речи
# ---------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    text = (text or "").replace("ё", "е").replace("Ё", "Е").casefold()
    text = re.sub(r"[^\w\s'-]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _norm_word(word: str) -> str:
    return word.replace("ё", "е").replace("Ё", "Е").casefold().strip("'-")


def _within_edit_distance(a: str, b: str, limit: int) -> bool:
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def _is_wake_word(word: str, variants: set[str]) -> bool:
    if word in variants:
        return True
    # Whisper иногда обрезает или слегка искажает имя: «джарви», «джарвиз».
    if len(word) < 4:
        return False
    for variant in variants:
        if len(variant) < 5:
            continue
        if (
            abs(len(word) - len(variant)) <= 2
            and len(word) >= 4
            and (variant.startswith(word) or word.startswith(variant))
        ):
            return True
        limit = 1 if len(variant) <= 7 else 2
        if _within_edit_distance(word, variant, limit):
            return True
    return False


def strip_wake(
    text: str,
    wake_words: list[str],
    wake_phrases: list[str] | None = None,
) -> tuple[bool, str, str]:
    """Ищет wake word в начале фразы (допускаются «эй», «слушай» и т.п.).

    Возвращает (найдено, остаток_команды, само_слово). Остаток берётся из
    исходного текста, поэтому пути, цифры и пунктуация не теряются.
    """
    variants = {_norm_word(w) for w in wake_words}
    tokens = list(re.finditer(r"[0-9A-Za-zА-Яа-яЁё_]+(?:[-'][0-9A-Za-zА-Яа-яЁё_]+)*", text))

    # Многословные алиасы вроде «джар вис» (whisper иногда так слышит «Джарвис»).
    for phrase in wake_phrases or []:
        phrase_words = [_norm_word(part) for part in str(phrase).split() if part.strip()]
        if not phrase_words:
            continue
        for start in range(0, min(3, len(tokens))):
            end = start + len(phrase_words)
            if end > len(tokens):
                continue
            if any(
                _norm_word(tokens[start + i].group()) != phrase_words[i]
                for i in range(len(phrase_words))
            ):
                continue
            if start > 0:
                prefixes = [
                    _norm_word(tokens[j].group()) for j in range(start)
                ]
                if any(prefix not in ALLOWED_PREFIXES for prefix in prefixes):
                    continue
            remainder = text[tokens[end - 1].end():].lstrip(" \t,.;:!?—-\n")
            return True, remainder, " ".join(phrase_words)

    for index, match in enumerate(tokens[:3]):
        word = _norm_word(match.group())
        if not _is_wake_word(word, variants):
            continue
        if index > 0:
            prefixes = [_norm_word(tokens[j].group()) for j in range(index)]
            if any(prefix not in ALLOWED_PREFIXES for prefix in prefixes):
                continue
        remainder = text[match.end():].lstrip(" \t,.;:!?—-\n")
        return True, remainder, word
    return False, "", ""


def is_exit(text: str) -> bool:
    norm = normalize_text(text)
    return norm in EXIT_PHRASES or norm in {"пока джарвис", "стоп джарвис", "хватит джарвис"}


def is_new_chat(text: str) -> bool:
    norm = normalize_text(text)
    return any(phrase in norm for phrase in NEW_CHAT_PHRASES)


def local_answer(text: str) -> Optional[str]:
    """Мгновенные ответы на время/дату без обращения к OpenCode."""
    query = normalize_text(text)
    now = datetime.now()

    if any(
        phrase in query
        for phrase in (
            "который час",
            "сколько времени",
            "сколько время",
            "скажи время",
            "подскажи время",
            "текущее время",
        )
    ):
        return f"Сейчас {now.hour}:{now.minute:02d}."

    if any(
        phrase in query
        for phrase in (
            "какое сегодня число",
            "какая сегодня дата",
            "какое число",
            "какая дата",
        )
    ):
        return f"Сегодня {now.day} {MONTHS[now.month - 1]} {now.year} года."

    if any(
        phrase in query
        for phrase in (
            "какой сегодня день",
            "какой день недели",
            "какой сегодня день недели",
        )
    ):
        return f"Сегодня {WEEKDAYS[now.weekday()]}."

    return None


class Transcriber:
    def __init__(self, cfg: dict):
        self.exe = Path(cfg["whisper"]["exe"])
        self.model = Path(cfg["whisper"]["model"])
        self.language = cfg["language"]
        self.threads = int(cfg["whisper"].get("threads", 8))
        self.timeout = float(cfg["whisper"].get("timeout_sec", 60))
        self.prompt = str(cfg["whisper"].get("prompt", "")).strip()
        if not self.exe.is_file():
            raise RuntimeError(f"Не найден whisper-cli.exe: {self.exe}")
        if not self.model.is_file():
            raise RuntimeError(f"Не найден модель whisper: {self.model}")

    def transcribe(self, wav_path: Path) -> str:
        cmd = [
            str(self.exe),
            "-m", str(self.model),
            "-f", str(wav_path),
            "-l", self.language,
            "-nt",
            "-np",
            "-bs", "5",
            "-bo", "5",
            "-t", str(self.threads),
        ]
        if self.prompt:
            cmd.extend(["--prompt", self.prompt])
        LOG.debug("[whisper] %s", " ".join(cmd))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired:
            LOG.warning("[whisper] Превышено время ожидания")
            return ""
        except FileNotFoundError:
            LOG.error("[whisper] Не найден исполняемый файл: %s", self.exe)
            return ""

        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        text = clean_transcript(stdout)
        if not text and stderr:
            tail = stderr[-400:].replace("\n", " ")
            if "error" in tail.lower() or "failed" in tail.lower():
                LOG.error("[whisper] %s", tail)
        LOG.debug("[whisper] stderr: %s", stderr[-300:].replace("\n", " "))
        return text


def clean_transcript(text: str) -> str:
    text = re.sub(r"\[[^\]]*\]", " ", text)
    text = re.sub(
        r"\([^)]*(?:музык|тишин|аплодис|смех|шум)[^)]*\)",
        " ",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+", " ", text).strip(" \t\r\n.,;:!?—-\"'")
    if not text:
        return ""
    norm = normalize_text(text)
    if norm in BAD_TRANSCRIPTS:
        return ""
    if any(pattern in norm for pattern in BAD_TRANSCRIPT_PATTERNS):
        return ""
    return text


def transcribe_pcm(
    pcm: bytes,
    transcriber: Transcriber,
    normalize: bool = True,
    max_gain: float = 8.0,
    save: bool = False,
) -> str:
    if normalize:
        pcm, gain = normalize_pcm(pcm, max_gain)
        if gain > 1.15:
            LOG.debug("[audio] усиление x%.1f", gain)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    path = TEMP_DIR / f"utt-{uuid.uuid4().hex}.wav"
    try:
        write_wav(path, pcm)
        if save:
            try:
                utter_dir = LOG_DIR / "utterances"
                utter_dir.mkdir(parents=True, exist_ok=True)
                dest = utter_dir / (
                    time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6] + ".wav"
                )
                shutil.copyfile(path, dest)
                for old in sorted(utter_dir.glob("*.wav"))[:-20]:
                    old.unlink(missing_ok=True)
                LOG.info("[stt] запись сохранена: %s", dest)
            except OSError as exc:
                LOG.debug("[stt] не удалось сохранить запись: %s", exc)
        return transcriber.transcribe(path)
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Микрофон и VAD
# ---------------------------------------------------------------------------


def list_input_devices() -> None:
    if sd is None:
        raise SystemExit("Не установлен sounddevice: python -m pip install sounddevice")
    default = sd.default.device
    default_input = default[0] if isinstance(default, (tuple, list)) else default
    print("Микрофоны (входы):")
    for index, info in enumerate(sd.query_devices()):
        if int(info["max_input_channels"]) <= 0:
            continue
        mark = "*" if index == default_input else " "
        print(f"{mark}{index:3d}  {info['name']}  "
              f"(входов: {info['max_input_channels']}, "
              f"частота: {int(info['default_samplerate'])} Гц)")


def resolve_input_device(value: Any) -> Optional[int]:
    if value is None or value == "" or str(value).casefold() == "default":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    if sd is None:
        raise RuntimeError("sounddevice не установлен")
    matches = []
    needle = str(value).casefold()
    for index, info in enumerate(sd.query_devices()):
        if int(info["max_input_channels"]) > 0 and needle in info["name"].casefold():
            matches.append(index)
    if not matches:
        raise RuntimeError(
            f"Микрофон «{value}» не найден. Посмотрите список: python asya.py --devices"
        )
    return matches[0]


class AudioListener:
    def __init__(self, cfg: dict):
        if sd is None:
            raise RuntimeError("Не установлен sounddevice: python -m pip install sounddevice")
        self.cfg = cfg
        vad = cfg["vad"]
        self.device = resolve_input_device(cfg["audio"].get("input_device"))
        self.paused = threading.Event()
        self.stream = None
        self.capture_rate = SAMPLE_RATE
        self.factor = 1
        self.read_samples = SAMPLE_RATE // 2
        self.frame_samples = SAMPLE_RATE * FRAME_MS // 1000
        self._read_buf = np.empty(0, dtype=np.int16)
        self.last_status: Any = None
        self.noise_db = -60.0
        self.threshold_db = -45.0

        self.start_frames = max(1, int(vad["start_frames"]))
        self.end_frames = max(1, int(float(vad["end_silence_ms"]) / FRAME_MS))
        self.min_speech_ms = int(vad["min_speech_ms"])
        self.min_total_speech_ms = int(vad.get("min_total_speech_ms", 600))
        self.max_frames = int(float(vad["max_utterance_sec"]) * 1000 / FRAME_MS)
        self.pre_frames = max(1, int(float(vad["pre_roll_ms"]) / FRAME_MS))
        self.margin_db = float(vad["margin_db"])
        self.min_threshold_db = float(vad["min_threshold_db"])
        self.calibration_sec = float(vad["calibration_sec"])
        self.webrtc = None
        self.webrtc_gain = float(vad.get("webrtc_gain", 4.0))
        self.webrtc_min_db = float(vad.get("webrtc_min_db", -72.0))
        if webrtcvad is not None:
            try:
                self.webrtc = webrtcvad.Vad(int(vad.get("webrtc_aggressiveness", 1)))
            except Exception as exc:
                LOG.debug("[vad] webrtcvad не инициализирован: %s", exc)
                self.webrtc = None

    def _is_speech_frame(self, pcm: bytes, level: float) -> bool:
        if self.webrtc is not None and len(pcm) == SAMPLE_RATE * FRAME_MS // 1000 * 2:
            if level < self.webrtc_min_db:
                return False
            try:
                if self.webrtc_gain != 1.0:
                    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
                    samples = np.clip(samples * self.webrtc_gain, -32768, 32767)
                    vad_pcm = samples.astype(np.int16).tobytes()
                else:
                    vad_pcm = pcm
                return bool(self.webrtc.is_speech(vad_pcm, SAMPLE_RATE))
            except Exception:
                pass
        return level > self.threshold_db

    def _open_stream(self) -> None:
        errors = []
        # MME/DirectSound лучше работают на 16 кГц, WASAPI — на 48 кГц.
        try:
            info = (
                sd.query_devices(self.device, "input")
                if self.device is not None
                else sd.query_devices(kind="input")
            )
            host_name = sd.query_hostapis(info["hostapi"])["name"].lower()
        except Exception:
            host_name = ""
        if "wasapi" in host_name:
            rates = (48000, 32000, SAMPLE_RATE)
        else:
            rates = (SAMPLE_RATE, 48000, 32000)
        for rate in rates:
            try:
                self.read_samples = int(rate * 0.5)
                self.frame_samples = int(rate * FRAME_MS / 1000)
                self.stream = sd.InputStream(
                    samplerate=rate,
                    channels=1,
                    dtype="int16",
                    blocksize=self.read_samples,
                    device=self.device,
                )
                self.stream.start()
                self.capture_rate = rate
                self.factor = rate // SAMPLE_RATE
                self._read_buf = np.empty(0, dtype=np.int16)
                LOG.info(
                    "[audio] частота захвата %s Гц (фактор %s)",
                    rate,
                    self.factor,
                )
                return
            except Exception as exc:
                errors.append(f"{rate} Гц: {exc}")
                try:
                    if self.stream is not None:
                        self.stream.close()
                except Exception:
                    pass
                self.stream = None
        raise RuntimeError(
            "Не удалось открыть микрофон. Попробуйте выбрать другое устройство "
            "в config.json -> audio.input_device. Ошибки: " + "; ".join(errors)
        )

    def read_frame(self) -> Optional[bytes]:
        if self.stream is None:
            return None
        need = self.frame_samples
        try:
            while len(self._read_buf) < need:
                data, overflowed = self.stream.read(self.read_samples)
                samples = data[:, 0] if getattr(data, "ndim", 1) > 1 else data
                self._read_buf = np.concatenate(
                    [self._read_buf, samples.astype(np.int16, copy=False)]
                )
        except Exception as exc:
            LOG.debug("[audio] ошибка чтения: %s", exc)
            return None
        frame = self._read_buf[:need]
        self._read_buf = self._read_buf[need:]
        if self.factor > 1:
            frame = frame.reshape(-1, self.factor).mean(axis=1)
            frame = np.clip(frame, -32768, 32767).astype(np.int16)
        return frame.tobytes()

    def __enter__(self) -> "AudioListener":
        self._open_stream()
        self.calibrate()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                pass
            try:
                self.stream.close()
            except Exception:
                pass
            self.stream = None

    def calibrate(self) -> None:
        values: list[float] = []
        started = time.monotonic()
        while True:
            now = time.monotonic()
            if len(values) >= 5 and now - started >= max(0.3, self.calibration_sec):
                break
            if now - started > max(0.3, self.calibration_sec) + 2.5:
                break
            pcm = self.read_frame()
            if pcm is None:
                break
            values.append(rms_db(pcm))

        if values:
            self.noise_db = float(np.percentile(values, 25))
        else:
            self.noise_db = -60.0
        self.threshold_db = max(self.min_threshold_db, self.noise_db + self.margin_db)
        self._read_buf = np.empty(0, dtype=np.int16)

        try:
            info = sd.query_devices(self.device, "input") if self.device is not None \
                else sd.query_devices(kind="input")
            name = info["name"]
        except Exception:
            name = "по умолчанию"
        LOG.info("[микрофон] %s", name)
        LOG.info("[vad] фон %.0f дБ, порог %.0f дБ", self.noise_db, self.threshold_db)
        LOG.info(
            "[vad] старт=%s тишина=%s макс=%s преролл=%s минречь=%s/%s мс",
            self.start_frames,
            self.end_frames,
            self.max_frames,
            self.pre_frames,
            self.min_speech_ms,
            self.min_total_speech_ms,
        )

    def pause(self) -> None:
        self.paused.set()
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                pass
        self._read_buf = np.empty(0, dtype=np.int16)

    def resume(self) -> None:
        self._read_buf = np.empty(0, dtype=np.int16)
        if self.stream is not None:
            try:
                self.stream.start()
            except Exception as exc:
                LOG.debug("[audio] не удалось возобновить: %s", exc)
        self.paused.clear()

    def utterances(self, stop_event: threading.Event):
        pre: deque[bytes] = deque(maxlen=self.pre_frames)
        buffer: list[bytes] = []
        in_speech = False
        votes = 0
        silence = 0
        speech_run = 0
        max_speech_run = 0
        total_speech_frames = 0

        while not stop_event.is_set():
            pcm = self.read_frame()
            if pcm is None:
                time.sleep(0.1)
                continue

            level = rms_db(pcm)
            speech_frame = self._is_speech_frame(pcm, level)

            if not in_speech:
                pre.append(pcm)
                if level < self.threshold_db:
                    self.noise_db = 0.995 * self.noise_db + 0.005 * level
                    self.noise_db = min(max(self.noise_db, -80.0), -25.0)
                    self.threshold_db = max(
                        self.min_threshold_db, self.noise_db + self.margin_db
                    )
                if speech_frame:
                    votes += 1
                    if votes >= self.start_frames:
                        in_speech = True
                        buffer = list(pre)
                        pre.clear()
                        silence = 0
                        speech_run = self.start_frames
                        max_speech_run = speech_run
                        total_speech_frames = speech_run
                        LOG.info(
                            "[vad] речь (%.0f дБ, порог %.0f дБ%s)",
                            level,
                            self.threshold_db,
                            ", webrtc" if self.webrtc is not None else "",
                        )
                else:
                    votes = 0
            else:
                buffer.append(pcm)
                if speech_frame:
                    speech_run += 1
                    total_speech_frames += 1
                    if speech_run > max_speech_run:
                        max_speech_run = speech_run
                    # Одиночный всплеск шума не должен сбрасывать паузу.
                    if speech_run >= 2:
                        silence = 0
                else:
                    silence += 1
                    speech_run = 0

                duration_ms = len(buffer) * FRAME_MS
                speech_ms = max_speech_run * FRAME_MS
                total_speech_ms = total_speech_frames * FRAME_MS
                if silence >= self.end_frames or len(buffer) >= self.max_frames:
                    if (
                        speech_ms >= self.min_speech_ms
                        and total_speech_ms >= self.min_total_speech_ms
                    ):
                        LOG.info(
                            "[vad] фраза %.1f c (речь %.1f c / всего %.1f c, "
                            "тишина=%s/%s, макс=%s, кадров=%s)",
                            duration_ms / 1000.0,
                            speech_ms / 1000.0,
                            total_speech_ms / 1000.0,
                            silence,
                            self.end_frames,
                            self.max_frames,
                            len(buffer),
                        )
                        yield b"".join(buffer)
                    else:
                        LOG.info(
                            "[vad] пропуск: речь %.0f мс (непрерывно %.0f мс)",
                            total_speech_ms,
                            speech_ms,
                        )
                    in_speech = False
                    buffer = []
                    votes = 0
                    silence = 0
                    speech_run = 0
                    max_speech_run = 0
                    total_speech_frames = 0
                    pre.clear()


# ---------------------------------------------------------------------------
# Озвучка
# ---------------------------------------------------------------------------


def sanitize_for_speech(text: str, max_chars: int = 900) -> str:
    text = text or ""
    text = re.sub(r"```.*?```", " Код на экране. ", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "ссылка", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_~>|#]", " ", text)
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", "", text)
    text = re.sub(r"\s+", " ", text).strip()

    if len(text) > max_chars:
        cut = text[:max_chars]
        boundary = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
        if boundary > max_chars * 0.45:
            cut = cut[: boundary + 1]
        text = cut.rstrip() + " Подробности на экране."
    return text


class Speaker:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.engine = cfg.get("tts_engine", "auto")
        self.proc: Optional[subprocess.Popen] = None
        self.lock = threading.Lock()
        self.ffplay = find_tool("ffplay")
        self.ffmpeg = find_tool("ffmpeg")
        self.powershell = shutil.which("powershell") or shutil.which("powershell.exe")
        self.tts_timeout = float(cfg.get("tts_timeout_sec", 5))
        self.edge_failures = 0
        self.edge_blocked_until = 0.0
        piper_model = cfg.get("piper_model", "")
        self.piper_model = Path(expand_path(piper_model)) if piper_model else None
        self.piper_length_scale = float(cfg.get("piper_length_scale", 1.0))
        self._piper_voice = None
        self._piper_config = None

    def stop(self) -> None:
        with self.lock:
            proc = self.proc
            self.proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def speak(self, text: str) -> bool:
        if not self.cfg.get("tts_enabled", True):
            return False
        speech = sanitize_for_speech(
            text, int(self.cfg.get("max_speech_chars", 900))
        )
        if not speech:
            return False
        LOG.debug("[озвучка] %s", speech)

        fallback_needed = False

        if self.engine in ("auto", "piper"):
            try:
                if self._speak_piper(speech):
                    return True
            except Exception as exc:
                fallback_needed = True
                LOG.warning(
                    "[озвучка] Piper не сработал: %s: %r",
                    type(exc).__name__,
                    exc,
                )

        if self.engine == "edge" and edge_tts is not None:
            if time.monotonic() < self.edge_blocked_until:
                LOG.debug("[озвучка] edge-tts на паузе после сбоев")
                fallback_needed = True
            else:
                try:
                    if self._speak_edge(speech):
                        self.edge_failures = 0
                        self.edge_blocked_until = 0.0
                        return True
                except Exception as exc:
                    fallback_needed = True
                    self.edge_failures += 1
                    LOG.warning(
                        "[озвучка] edge-tts не сработал: %s: %r",
                        type(exc).__name__,
                        exc,
                    )
                    if self.edge_failures >= 2:
                        self.edge_blocked_until = time.monotonic() + 600
                        LOG.warning(
                            "[озвучка] edge-tts временно отключён на 10 минут"
                        )

        try:
            spoken = self._speak_sapi(speech)
            if spoken and fallback_needed:
                LOG.info("[озвучка] использую офлайн-голос SAPI")
            return spoken
        except Exception as exc:
            LOG.warning(
                "[озвучка] SAPI не сработал: %s: %r", type(exc).__name__, exc
            )
        return False

    def _speak_piper(self, text: str) -> bool:
        if not self.piper_model or not self.piper_model.is_file():
            raise RuntimeError(f"не найден голос Piper: {self.piper_model}")
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        wav_path = TEMP_DIR / f"piper-{uuid.uuid4().hex}.wav"
        try:
            if self._piper_voice is None:
                from piper_tts import PiperVoice, SynthesisConfig

                self._piper_voice = PiperVoice.load(self.piper_model)
                self._piper_config = SynthesisConfig(
                    length_scale=self.piper_length_scale
                )
            with wave.open(str(wav_path), "wb") as wav_file:
                self._piper_voice.synthesize_wav(
                    text, wav_file, self._piper_config
                )
            if not wav_path.is_file() or wav_path.stat().st_size <= 44:
                raise RuntimeError("Piper вернул пустой WAV")
            if not self._play_file(wav_path):
                raise RuntimeError("не удалось воспроизвести WAV")
            return True
        finally:
            try:
                wav_path.unlink(missing_ok=True)
            except OSError:
                pass

    async def _edge_save(self, text: str, path: Path) -> None:
        communicate = edge_tts.Communicate(
            text,
            self.cfg["voice"],
            rate=self.cfg.get("tts_rate", "+0%"),
            volume=str(self.cfg.get("tts_volume", "+0%")),
        )
        await asyncio.wait_for(communicate.save(str(path)), timeout=self.tts_timeout)

    def _speak_edge(self, text: str) -> bool:
        if not self.cfg.get("voice"):
            return False
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        mp3 = TEMP_DIR / f"tts-{uuid.uuid4().hex}.mp3"
        proxy_keys = (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
            "http_proxy", "https_proxy", "all_proxy",
        )
        saved_proxy = {key: os.environ.pop(key) for key in proxy_keys if key in os.environ}
        try:
            asyncio.run(self._edge_save(text, mp3))
            if not mp3.is_file() or mp3.stat().st_size < 1000:
                raise RuntimeError("edge-tts вернул пустой файл")
            if not self._play_file(mp3):
                raise RuntimeError("не удалось воспроизвести mp3")
            return True
        finally:
            os.environ.update(saved_proxy)
            try:
                mp3.unlink(missing_ok=True)
            except OSError:
                pass

    def _play_file(self, path: Path) -> bool:
        if self.ffplay:
            proc = subprocess.Popen(
                [self.ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            return self._wait_proc(proc)

        # Запасной вариант для WAV без ffmpeg: встроенный проигрыватель Windows
        if winsound and path.suffix.lower() == ".wav":
            try:
                winsound.PlaySound(str(path), winsound.SND_FILENAME)
                return True
            except Exception as exc:
                LOG.debug("[озвучка] winsound: %s", exc)
                return False

        # Запасной вариант: ffmpeg -> wav -> winsound
        if not winsound:
            return False
        if self.ffmpeg:
            wav = path.with_suffix(".wav")
            try:
                subprocess.run(
                    [self.ffmpeg, "-y", "-loglevel", "error", "-i", str(path), str(wav)],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    creationflags=CREATE_NO_WINDOW,
                )
                winsound.PlaySound(str(wav), winsound.SND_FILENAME)
                return True
            except Exception as exc:
                LOG.debug("[озвучка] ffmpeg/winsound: %s", exc)
                return False
            finally:
                try:
                    wav.unlink(missing_ok=True)
                except OSError:
                    pass
        return False

    def _wait_proc(self, proc: subprocess.Popen) -> bool:
        with self.lock:
            self.proc = proc
        try:
            code = proc.wait(timeout=300)
            return code == 0
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return False
        except KeyboardInterrupt:
            try:
                proc.terminate()
            except Exception:
                pass
            raise
        finally:
            with self.lock:
                if self.proc is proc:
                    self.proc = None

    def _speak_sapi(self, text: str) -> bool:
        if not self.powershell:
            return False
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        txt = TEMP_DIR / f"sapi-{uuid.uuid4().hex}.txt"
        txt.write_text(text, encoding="utf-8")
        escaped = str(txt).replace("'", "''")
        voice = str(self.cfg.get("sapi_voice", "")).replace("'", "''")
        rate = max(-10, min(10, int(self.cfg.get("sapi_rate", 0))))
        select = f"try {{ $s.SelectVoice('{voice}') }} catch {{}}" if voice else ""
        script = (
            "$ErrorActionPreference = 'Stop'\n"
            f"$text = [IO.File]::ReadAllText('{escaped}', [Text.Encoding]::UTF8)\n"
            "Add-Type -AssemblyName System.Speech\n"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer\n"
            f"{select}\n"
            f"$s.Rate = {rate}\n"
            "$s.Speak($text)\n"
            "$s.Dispose()\n"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        proc = subprocess.Popen(
            [self.powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        with self.lock:
            self.proc = proc
        try:
            _, stderr = proc.communicate(timeout=300)
            if proc.returncode != 0:
                LOG.debug("[озвучка] SAPI: %s", (stderr or b"").decode("utf-8", "replace")[-300:])
                return False
            return True
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            return False
        finally:
            with self.lock:
                if self.proc is proc:
                    self.proc = None
            if proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            try:
                txt.unlink(missing_ok=True)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# OpenCode
# ---------------------------------------------------------------------------


def assistant_name(cfg: dict) -> str:
    return str(cfg.get("assistant_name") or "Джарвис").strip() or "Джарвис"


def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(state: dict) -> None:
    try:
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    except OSError as exc:
        LOG.debug("[state] Не удалось сохранить: %s", exc)


def parse_opencode_output(stdout: str) -> tuple[list[str], Optional[str], list[str]]:
    texts: dict[str, str] = {}
    order: list[str] = []
    session_id: Optional[str] = None
    errors: list[str] = []

    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        sid = event.get("sessionID")
        if isinstance(sid, str) and sid:
            session_id = sid

        kind = event.get("type")
        if kind == "text":
            part = event.get("part") or {}
            if part.get("type") != "text":
                continue
            value = part.get("text") or ""
            part_id = part.get("id") or f"text-{len(order)}"
            if part_id not in texts:
                order.append(part_id)
            previous = texts.get(part_id, "")
            if value.startswith(previous):
                texts[part_id] = value
            elif value:
                texts[part_id] = value
        elif kind == "error":
            error = event.get("error") or event
            try:
                errors.append(json.dumps(error, ensure_ascii=False)[:500])
            except Exception:
                errors.append(str(error)[:500])

    result = [texts[pid] for pid in order if texts[pid].strip()]
    return result, session_id, errors


class OpenCodeClient:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.exe = find_opencode(cfg["opencode"].get("exe", ""))
        self.workdir = Path(cfg["workdir"]).resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.timeout = float(cfg["opencode"].get("timeout_sec", 180))
        self.session_title = cfg.get("session_title", "Джарвис")

        state = load_state()
        old_workdir = state.get("workdir")
        if old_workdir and Path(old_workdir) != self.workdir:
            LOG.info("[opencode] Рабочая папка изменилась — начинаю новую сессию")
            state = {}
        self.session_id = state.get("session_id")
        self._save_state()

    def _save_state(self) -> None:
        state = {
            "session_id": self.session_id,
            "workdir": str(self.workdir),
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        save_state(state)

    def reset(self) -> None:
        self.session_id = None
        self._save_state()

    def ask(self, text: str) -> str:
        args = [self.exe, "run", "--format", "json"]
        if self.cfg.get("auto_approve", True):
            args.append("--auto")
        if self.cfg.get("agent"):
            args.extend(["--agent", str(self.cfg["agent"])])
        if self.cfg.get("model"):
            args.extend(["--model", str(self.cfg["model"])])
        if self.session_id:
            args.extend(["--session", self.session_id])
        else:
            args.extend(["--title", self.session_title])
        args.append(text)

        LOG.debug("[opencode] %s", args)
        try:
            proc = subprocess.Popen(
                args,
                cwd=str(self.workdir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
        except FileNotFoundError:
            return "Не нашла OpenCode. Проверьте путь в настройках."

        try:
            stdout, stderr = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            stdout, stderr = proc.communicate()
            LOG.warning("[opencode] Превышено время ожидания")
            if stderr:
                LOG.debug("[opencode] stderr: %s", stderr[-500:])
            return "OpenCode слишком долго думает. Попробуйте ещё раз."

        texts, session_id, errors = parse_opencode_output(stdout)
        if session_id and session_id != self.session_id:
            self.session_id = session_id
            self._save_state()

        if texts:
            answer = "\n\n".join(texts).strip()
            if answer:
                return answer

        if errors:
            LOG.warning("[opencode] ошибки: %s", " | ".join(errors))
            return "Не получилось. OpenCode сообщил об ошибке, подробности в логе."

        if proc.returncode != 0:
            LOG.warning("[opencode] код %s, stderr: %s", proc.returncode, (stderr or "")[-500:])
            return "OpenCode завершился с ошибкой. Подробности в логе."

        LOG.debug("[opencode] пустой ответ, stderr: %s", (stderr or "")[-500:])
        return "Готово."


# ---------------------------------------------------------------------------
# Разговорный режим
# ---------------------------------------------------------------------------


class ConversationState:
    def __init__(self, timeout_sec: float, on_timeout):
        self.timeout = float(timeout_sec)
        self.on_timeout = on_timeout
        self.active = False
        self.mode = ""              # wake_pending | followup
        self.until = 0.0
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=self._run, name="asya-conversation-timeout", daemon=True
        )

    def start(self) -> None:
        if self.timeout > 0:
            self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def activate(self, timeout: Optional[float] = None, mode: str = "followup") -> None:
        seconds = self.timeout if timeout is None else float(timeout)
        with self.lock:
            if seconds <= 0:
                self.active = False
                self.mode = ""
                self.until = 0.0
                return
            self.active = True
            self.mode = mode
            self.until = time.monotonic() + seconds

    def deactivate(self) -> None:
        with self.lock:
            self.active = False
            self.mode = ""
            self.until = 0.0

    def is_active(self) -> bool:
        with self.lock:
            return self.active

    def get_mode(self) -> str:
        with self.lock:
            return self.mode if self.active else ""

    def _run(self) -> None:
        while not self.stop_event.wait(0.5):
            expired = False
            with self.lock:
                if self.active and time.monotonic() >= self.until:
                    self.active = False
                    self.mode = ""
                    expired = True
            if expired:
                try:
                    self.on_timeout()
                except Exception:
                    LOG.debug("[state] on_timeout error", exc_info=True)


def answer_query(
    query: str,
    cfg: dict,
    client: OpenCodeClient,
    speaker: Speaker,
    no_tts: bool,
    stt_sec: Optional[float] = None,
) -> str:
    suffix = f"  [STT {stt_sec:.1f} c]" if stt_sec is not None else ""
    LOG.info("[вы] %s%s", query, suffix)
    started = time.monotonic()
    answer = client.ask(query)
    answered = time.monotonic()
    LOG.info("[Джарвис] %s", answer)
    if not no_tts:
        speaker.speak(answer)
    finished = time.monotonic()
    LOG.info(
        "[тайминг] OpenCode %.1f c, озвучка %.1f c",
        answered - started,
        finished - answered,
    )
    return answer


def handle_text(
    text: str,
    cfg: dict,
    client: OpenCodeClient,
    speaker: Speaker,
    state: ConversationState,
    no_tts: bool,
    stt_sec: Optional[float] = None,
    commands: Optional[CommandBook] = None,
) -> bool:
    mode = str(cfg.get("listen_mode", "wake"))
    if commands is None:
        commands = CommandBook()

    def say(message: str) -> None:
        LOG.info("[Джарвис] %s", message)
        if not no_tts:
            speaker.speak(message)

    def end_turn() -> None:
        if mode == "always":
            state.deactivate()
            return
        follow = float(cfg.get("conversation_followup_sec", 0) or 0)
        if follow > 0:
            state.activate(follow, "followup")
        else:
            state.deactivate()

    def do_new_chat() -> None:
        client.reset()
        state.deactivate()
        say("Начинаем новый разговор.")

    def answer(query: str) -> None:
        query = query.strip(" \t,.;:—-\n")
        if not query:
            say("Слушаю.")
            return
        query_norm = normalize_text(query)
        if not query_norm:
            say("Не расслышала, повтори, пожалуйста.")
            return

        # 1. Управление быстрыми командами голосом.
        if is_list_commands_query(query):
            items = commands.all()
            if items:
                names = [c["phrase"] for c in items]
                shown = ", ".join(names[:20])
                if len(names) > 20:
                    shown += f" и ещё {len(names) - 20}"
                say(f"Мои команды: {shown}.")
            else:
                say("Пока нет ни одной команды.")
            end_turn()
            return

        if query_norm in COMMAND_HELP_PHRASES:
            say(
                "Скажите: добавь команду на слово «работа» — открой Visual Studio Code. "
                "Или: добавь команду на слово «привет» — скажи «Здравствуйте, сэр»."
            )
            end_turn()
            return

        add_parsed = parse_add_command(query)
        if add_parsed:
            phrase, action_text = add_parsed
            action, value = classify_action(action_text)
            status, desc = commands.add(phrase, action, value)
            verb = "Обновила" if status == "updated" else "Запомнила"
            say(f"{verb} команду «{phrase}»: {desc}.")
            end_turn()
            return
        if looks_like_add_command_intent(query):
            say(
                "Не поняла команду. Скажите так: добавь команду на слово «работа» — "
                "открой Visual Studio Code."
            )
            end_turn()
            return

        delete_parsed = parse_delete_command(query)
        if delete_parsed:
            kind, phrase = delete_parsed
            if kind == "all":
                count = commands.clear()
                say("Удалила все команды." if count else "Команд и так нет.")
            elif commands.remove(phrase):
                say(f"Удалила команду «{phrase}».")
            else:
                say(f"Не нашла команду «{phrase}».")
            end_turn()
            return
        if looks_like_delete_command_intent(query):
            say(
                "Не поняла, какую команду удалить. Скажите: удали команду на слово «работа»."
            )
            end_turn()
            return

        # 2. Пользовательская быстрая команда.
        command = commands.find(query_norm)
        if command:
            action = command.get("action")
            value = command.get("value", "")
            LOG.info("[команда] «%s» → %s: %s", query_norm, action, value)
            if action == "media":
                ok = press_media_action(value)
                LOG.info("[команда] медиа %s: %s", value, "ok" if ok else "не сработало")
            elif action == "reply":
                say(value)
            elif action == "opencode":
                suffix = f"  [STT {stt_sec:.1f} c]" if stt_sec is not None else ""
                LOG.info("[вы] %s%s", query, suffix)
                answer_query(value, cfg, client, speaker, no_tts, stt_sec)
            end_turn()
            return

        # 3. Встроенные локальные действия.
        if is_exit(query):
            state.deactivate()
            if mode == "always":
                say("Хорошо. Если нужно, остановите меня в панели.")
            else:
                say("Хорошо. Если понадоблюсь, позовите.")
            return
        if is_new_chat(query):
            do_new_chat()
            return

        local = local_answer(query)
        if local:
            suffix = f"  [STT {stt_sec:.1f} c]" if stt_sec is not None else ""
            LOG.info("[вы] %s%s", query, suffix)
            LOG.info("[Джарвис] %s", local)
            if not no_tts:
                speaker.speak(local)
            end_turn()
            return

        answer_query(query, cfg, client, speaker, no_tts, stt_sec)
        end_turn()

    if mode == "always":
        # Режим постоянного слушания: обращение «Джарвис» не обязательно.
        found, remainder, _ = strip_wake(
            text, cfg["wake_words"], cfg.get("wake_phrases", [])
        )
        answer(remainder if found else text)
        return True

    active_mode = state.get_mode()
    found, remainder, _ = strip_wake(
        text, cfg["wake_words"], cfg.get("wake_phrases", [])
    )

    if active_mode == "followup":
        # Дополнительное окно после ответа (по умолчанию выключено).
        answer(remainder if found else text)
        return True

    if active_mode == "wake_pending":
        if found:
            query = remainder.strip(" \t,.;:—-\n")
            if not query:
                wait = float(cfg.get("followup_timeout_sec", 8) or 0)
                say("Слушаю.")
                state.activate(wait, "wake_pending")
                return True
            answer(query)
            return True
        query = text.strip()
        if bool(cfg.get("addressee_filter", True)) and not looks_addressed_to_assistant(
            query, commands
        ):
            LOG.info("[фон] не обращена ко мне: %s", text)
            state.deactivate()
            return True
        answer(query)
        return True

    if not found:
        LOG.info("[фон] %s", text)
        return False

    beep(cfg, "wake")
    query = remainder.strip(" \t,.;:—-\n")
    if not query:
        wait = float(cfg.get("followup_timeout_sec", 8) or 0)
        say("Слушаю.")
        if wait > 0:
            state.activate(wait, "wake_pending")
        return True

    answer(query)
    return True


def create_tray(cfg: dict, stop_event: threading.Event):
    """Иконка в системном трее Windows (если установлен pystray)."""
    try:
        import pystray
        from PIL import Image, ImageDraw, ImageFont
    except Exception as exc:
        LOG.debug("[tray] недоступен: %s", exc)
        return None
    name = assistant_name(cfg)
    image = None
    icon_path = APP_DIR / "asya.ico"
    if icon_path.is_file():
        try:
            image = Image.open(icon_path).convert("RGBA")
        except Exception:
            image = None
    if image is None:
        try:
            image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle([2, 2, 62, 62], radius=14, fill=(37, 99, 235, 255))
            try:
                font = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 36)
            except Exception:
                font = ImageFont.load_default()
            letter = ((name[:1] or "J").upper())
            bbox = draw.textbbox((0, 0), letter, font=font)
            w = bbox[2] - bbox[0]
            h = bbox[3] - bbox[1]
            draw.text(
                ((64 - w) / 2 - bbox[0], (64 - h) / 2 - bbox[1]),
                letter, font=font, fill=(255, 255, 255, 255),
            )
        except Exception as exc:
            LOG.debug("[tray] не удалось нарисовать иконку: %s", exc)
            return None

    def launch_panel(icon=None, item=None) -> None:
        try:
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            exe = pythonw if pythonw.is_file() else Path(sys.executable)
            subprocess.Popen(
                [str(exe), str(APP_DIR / "asya_control.py")],
                cwd=str(APP_DIR),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception as exc:
            LOG.debug("[tray] не удалось открыть панель: %s", exc)

    def stop_assistant(icon=None, item=None) -> None:
        stop_event.set()
        try:
            if icon is not None:
                icon.stop()
        except Exception:
            pass

        def force_exit() -> None:
            time.sleep(2.0)
            try:
                PID_PATH.unlink(missing_ok=True)
            except Exception:
                pass
            os._exit(0)

        threading.Thread(target=force_exit, name="jarvis-exit", daemon=True).start()

    try:
        menu = pystray.Menu(
            pystray.MenuItem("Открыть панель", launch_panel, default=True),
            pystray.MenuItem("Остановить и выйти", stop_assistant),
        )
        tray = pystray.Icon(
            "jarvis-tray", image, f"{name} — голосовой ассистент", menu
        )
        threading.Thread(target=tray.run, name="jarvis-tray", daemon=True).start()
        LOG.info("[tray] иконка добавлена в трей")
        return tray
    except Exception as exc:
        LOG.warning("[tray] не удалось создать иконку: %s", exc)
        return None


def run_daemon(cfg: dict, args: argparse.Namespace) -> int:
    if sd is None:
        raise SystemExit("Не установлен sounddevice: python -m pip install sounddevice")

    if PID_PATH.exists():
        try:
            old_pid = int(PID_PATH.read_text(encoding="ascii").strip())
        except Exception:
            old_pid = 0
        if pid_running(old_pid):
            print(f"Ассистент уже запущен (PID {old_pid}). Остановите: stop-asya.cmd")
            return 0

    name = assistant_name(cfg)
    client = OpenCodeClient(cfg)
    if args.new:
        client.reset()
        LOG.info("[opencode] Контекст очищен")

    commands = CommandBook()
    commands.ensure()
    speaker = Speaker(cfg)

    def on_timeout() -> None:
        LOG.info("[%s] Пауза после имени закончилась. Снова жду «%s».", name, name)
        beep(cfg, "timeout")

    state = ConversationState(float(cfg.get("followup_timeout_sec", 10)), on_timeout)
    state.start()

    transcriber = Transcriber(cfg)
    stop_event = threading.Event()
    tray = create_tray(cfg, stop_event)

    mode_label = (
        "постоянно" if cfg.get("listen_mode") == "always" else f"только после «{name}»"
    )
    print("=" * 64)
    print(f"  {name} — голосовой ассистент для OpenCode")
    print(f"  Wake word: «{cfg['wake_words'][0]}»")
    print(f"  Режим: {mode_label}")
    print(f"  Модель: {cfg.get('model') or 'по умолчанию'}")
    print(f"  Папка OpenCode: {client.workdir}")
    print(f"  Сессия: {client.session_id or 'будет создана при первом запросе'}")
    print("  Выход: Ctrl+C")
    print("=" * 64)

    PID_PATH.write_text(str(os.getpid()), encoding="ascii")

    try:
        with AudioListener(cfg) as listener:
            if cfg.get("greet_on_start") and not args.no_tts:
                speaker.speak(f"{name} на связи.")
            if cfg.get("listen_mode") == "always":
                LOG.info("[%s] Слушаю постоянно. Говорите.", name)
            else:
                LOG.info("[%s] Слушаю. Скажите «%s»...", name, cfg["wake_words"][0])
            for pcm in listener.utterances(stop_event):
                if stop_event.is_set():
                    break
                listener.pause()
                try:
                    stt_started = time.monotonic()
                    text = transcribe_pcm(
                        pcm,
                        transcriber,
                        bool(cfg["audio"].get("normalize_utterance", True)),
                        float(cfg["audio"].get("max_gain", 8.0)),
                        bool(cfg["audio"].get("save_utterances", False)),
                    )
                    stt_sec = time.monotonic() - stt_started
                    if not text:
                        LOG.info("[stt] пусто")
                        continue
                    LOG.info("[stt] %s", text)
                    handled = handle_text(
                        text,
                        cfg,
                        client,
                        speaker,
                        state,
                        args.no_tts,
                        stt_sec,
                        commands,
                    )
                    if handled and args.once:
                        break
                finally:
                    listener.resume()
    except KeyboardInterrupt:
        print(f"\n[{name}] Выключаюсь.")
    finally:
        stop_event.set()
        state.stop()
        speaker.stop()
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            PID_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    return 0


# ---------------------------------------------------------------------------
# Режимы диагностики
# ---------------------------------------------------------------------------


def run_selftest(cfg: dict) -> int:
    cases = [
        ("Джарвис, который час?", True, "который час?"),
        ("Эй, Джарвис, открой блокнот", True, "открой блокнот"),
        ("Слушай, Джарвис, расскажи анекдот", True, "расскажи анекдот"),
        ("Я люблю Джарвиса", False, ""),
        ("Просто фраза без обращения", False, ""),
        ("Джарвис", True, ""),
        ("Джар вис, привет", True, "привет"),
        ("Зарвис, привет", True, "привет"),
        ("Jarvice, привет", True, "привет"),
        ("Джарви, открой блокнот", True, "открой блокнот"),
        ("Джарвиз, покажи команды", True, "покажи команды"),
        ("Дарвис, привет", True, "привет"),
        ("Так, слушай, Джарвис, открой блокнот", True, "открой блокнот"),
        ("Ася, который час?", False, ""),
        ("Я люблю Джарвиса", False, ""),
        ("Дарвин был учёным", False, ""),
    ]
    for text, expected_found, expected_rest in cases:
        found, rest, _ = strip_wake(
            text, cfg["wake_words"], cfg.get("wake_phrases", [])
        )
        assert found is expected_found, (text, found, expected_found)
        assert rest == expected_rest, (text, rest, expected_rest)

    assert normalize_text("Пока!") == "пока"
    assert is_exit("Пока!")
    assert not is_exit("Покажи файлы")
    assert is_new_chat("Джарвис, новый разговор")

    speech = sanitize_for_speech("```python\nprint(1)\n```\nГотово!", 100)
    assert "Код на экране" in speech
    assert "print" not in speech

    quiet = (np.sin(np.linspace(0, 3.14, 1000)) * 200).astype(np.int16).tobytes()
    boosted, gain = normalize_pcm(quiet)
    assert gain > 1.5, gain
    assert len(boosted) == len(quiet)

    assert local_answer("который час").startswith("Сейчас")
    assert local_answer("какое сегодня число").startswith("Сегодня")
    assert local_answer("какой день недели").startswith("Сегодня")
    assert local_answer("привет") is None

    found, rest, _ = strip_wake(
        "Джарвиз, привет!", cfg["wake_words"], cfg.get("wake_phrases", [])
    )
    assert found, "ASR-алиас «Джарвиз» должен считаться обращением"
    assert rest == "привет!", rest

    # Быстрые команды: разбор, классификация и изменение через голос.
    parsed = parse_add_command(
        "добавь команду: на слово «работа» — открой Visual Studio Code."
    )
    assert parsed == ("работа", "открой Visual Studio Code"), parsed
    assert classify_action(parsed[1]) == ("opencode", "открой Visual Studio Code")
    parsed = parse_add_command(
        "добавить на слово «привет» действие «скажи Здравствуйте, сэр»"
    )
    assert parsed == ("привет", "скажи Здравствуйте, сэр"), parsed
    assert classify_action(parsed[1]) == ("reply", "Здравствуйте, сэр")
    parsed = parse_add_command(
        "добавь команду на слово 'дальше' — следующий трек"
    )
    assert parsed == ("дальше", "следующий трек"), parsed
    assert classify_action(parsed[1]) == ("media", "next")
    parsed = parse_add_command(
        "добавь команду на слово браузер. Открой Яндекс.Браузер"
    )
    assert parsed == ("браузер", "Открой Яндекс.Браузер"), parsed
    assert classify_action(parsed[1]) == ("opencode", "Открой Яндекс.Браузер")
    parsed = parse_add_command("добавить на слово браузер открой яндекс браузер")
    assert parsed == ("браузер", "открой яндекс браузер"), parsed
    parsed = parse_add_command(
        "добавь команду на слово «браузер». Открой Яндекс.Браузер"
    )
    assert parsed == ("браузер", "Открой Яндекс.Браузер"), parsed
    assert parse_delete_command("удали команду на слово «работа»") == ("one", "работа")
    assert parse_delete_command("удали все команды") == ("all", "")
    assert is_list_commands_query("покажи команду")
    assert is_list_commands_query("покажи команды")
    assert is_list_commands_query("какие у тебя команды")
    assert is_list_commands_query("список команд")
    assert not is_list_commands_query("покажи команду shutdown")

    assert looks_addressed_to_assistant("открой блокнот")
    assert looks_addressed_to_assistant("который час?")
    assert not looks_addressed_to_assistant("я не тебе это говорю")
    assert not looks_addressed_to_assistant("вчера ходили в кино с друзьями")

    class _FakeClient:
        def __init__(self):
            self.calls = []

        def ask(self, text):
            self.calls.append(text)
            return "ok"

        def reset(self):
            pass

    class _FakeSpeaker:
        def __init__(self):
            self.spoken = []

        def speak(self, text):
            self.spoken.append(text)
            return True

    with tempfile.TemporaryDirectory() as tmp:
        book = CommandBook(Path(tmp) / "commands.json")
        book.ensure()
        assert book.all() == [], book.all()

        test_cfg = copy.deepcopy(cfg)
        test_cfg.update({
            "listen_mode": "wake",
            "beep": False,
            "tts_enabled": False,
            "conversation_followup_sec": 0,
            "followup_timeout_sec": 8,
            "addressee_filter": True,
        })
        fake_client = _FakeClient()
        fake_speaker = _FakeSpeaker()
        test_state = ConversationState(8, lambda: None)

        # «Джарвис» без команды → ждём; фоновая реплика не обработана.
        assert handle_text(
            "Джарвис", test_cfg, fake_client, fake_speaker, test_state, False,
            None, book,
        )
        assert test_state.get_mode() == "wake_pending"
        assert fake_speaker.spoken[-1] == "Слушаю."
        assert handle_text(
            "вчера ходили в кино с друзьями", test_cfg, fake_client,
            fake_speaker, test_state, False, None, book,
        )
        assert not test_state.is_active()
        assert fake_client.calls == []
        assert fake_speaker.spoken == ["Слушаю."]

        # Одинокая фраза после имени, похожая на команду, выполняется.
        assert handle_text(
            "Джарвис", test_cfg, fake_client, fake_speaker, test_state, False,
            None, book,
        )
        assert handle_text(
            "открой блокнот", test_cfg, fake_client, fake_speaker, test_state,
            True, None, book,
        )
        assert fake_client.calls == ["открой блокнот"], fake_client.calls

        # После ответа слушание выключается (ждём имя заново).
        assert not test_state.is_active()
        assert not handle_text(
            "спасибо", test_cfg, fake_client, fake_speaker, test_state, False,
            None, book,
        )

        # Добавление, использование и удаление команды голосом.
        fake_speaker.spoken.clear()
        fake_client.calls.clear()
        assert handle_text(
            "Джарвис, добавь команду: на слово «работа» — открой Visual Studio Code",
            test_cfg, fake_client, fake_speaker, test_state, False, None, book,
        )
        assert book.find("работа")["action"] == "opencode"
        assert handle_text(
            "Джарвис, работа", test_cfg, fake_client, fake_speaker, test_state,
            False, None, book,
        )
        assert fake_client.calls == ["открой Visual Studio Code"], fake_client.calls

        assert handle_text(
            "Джарвис, добавь команду на слово «привет» — скажи «Здравствуйте, сэр»",
            test_cfg, fake_client, fake_speaker, test_state, False, None, book,
        )
        fake_speaker.spoken.clear()
        assert handle_text(
            "Джарвис, привет", test_cfg, fake_client, fake_speaker, test_state,
            False, None, book,
        )
        assert fake_speaker.spoken == ["Здравствуйте, сэр"], fake_speaker.spoken
        assert handle_text(
            "Джарвис, удали команду на слово «работа»", test_cfg, fake_client,
            fake_speaker, test_state, False, None, book,
        )
        assert book.find("работа") is None

    samples, sid, errors = parse_opencode_output(
        '{"type":"text","sessionID":"ses_test","part":{"id":"p1","type":"text","text":"привет"}}\n'
        '{"type":"step_finish","sessionID":"ses_test"}\n'
    )
    assert samples == ["привет"], samples
    assert sid == "ses_test", sid
    assert errors == [], errors

    print("Selftest OK")
    return 0


def run_transcribe(cfg: dict, filename: str) -> int:
    transcriber = Transcriber(cfg)
    wav, temporary = ensure_wav16(Path(filename))
    try:
        text = transcriber.transcribe(wav)
        print(text or "(пусто)")
    finally:
        if temporary:
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


def run_test_audio(cfg: dict, filename: str, force: bool, no_tts: bool) -> int:
    client = OpenCodeClient(cfg)
    transcriber = Transcriber(cfg)
    speaker = Speaker(cfg)
    wav, temporary = ensure_wav16(Path(filename))
    try:
        text = transcriber.transcribe(wav)
    finally:
        if temporary:
            try:
                wav.unlink(missing_ok=True)
            except OSError:
                pass

    print(f"[stt] {text or '(пусто)'}")
    if not text:
        return 1

    found, remainder, _ = strip_wake(
        text, cfg["wake_words"], cfg.get("wake_phrases", [])
    )
    if not found and not force:
        print("[asya] Wake word не найдено. Используйте --force, чтобы обработать как команду.")
        return 1

    query = remainder if found else text
    query = query.strip(" \t,.;:—-\n")
    if not query:
        print("[asya] Пустая команда.")
        return 1

    local = local_answer(query)
    if local:
        LOG.info("[вы] %s", query)
        LOG.info("[Джарвис] %s", local)
        if not no_tts:
            speaker.speak(local)
        return 0

    answer_query(query, cfg, client, speaker, no_tts)
    return 0


def run_levels(cfg: dict) -> int:
    with AudioListener(cfg) as listener:
        print("Показываю уровень микрофона. Говорите и молчите. Ctrl+C — выход.")
        last = 0.0
        try:
            while True:
                pcm = listener.read_frame()
                if pcm is None:
                    time.sleep(0.1)
                    continue
                now = time.monotonic()
                if now - last < 0.35:
                    continue
                last = now
                print(
                    f"уровень {rms_db(pcm):6.1f} дБ   "
                    f"порог {listener.threshold_db:6.1f} дБ"
                )
        except KeyboardInterrupt:
            return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Джарвис — голосовой ассистент для OpenCode",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="путь к config.json")
    parser.add_argument("--debug", action="store_true", help="подробный лог")
    parser.add_argument("--devices", action="store_true", help="список микрофонов")
    parser.add_argument("--levels", action="store_true", help="уровень микрофона и порог VAD")
    parser.add_argument("--transcribe", metavar="FILE", help="распознать wav-файл")
    parser.add_argument("--test-audio", metavar="FILE", help="прогнать файл через весь пайплайн")
    parser.add_argument("--say", metavar="TEXT", help="озвучить текст и выйти")
    parser.add_argument(
        "--tts-engine",
        choices=["auto", "piper", "edge", "sapi"],
        help="движок озвучки",
    )
    parser.add_argument("--no-tts", action="store_true", help="не озвучивать ответы")
    parser.add_argument("--once", action="store_true", help="обработать одну фразу и выйти")
    parser.add_argument("--new", action="store_true", help="начать новую сессию OpenCode")
    parser.add_argument(
        "--force", action="store_true", help="в --test-audio обработать без wake word"
    )
    parser.add_argument("--selftest", action="store_true", help="быстрые проверки")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(args.debug)
    TEMP_DIR.mkdir(parents=True, exist_ok=True)

    cfg = load_config(Path(args.config))
    if args.tts_engine:
        cfg["tts_engine"] = args.tts_engine
    if args.no_tts:
        cfg["tts_enabled"] = False

    try:
        if args.selftest:
            return run_selftest(cfg)
        if args.devices:
            list_input_devices()
            return 0
        if args.say:
            speaker = Speaker(cfg)
            return 0 if speaker.speak(args.say) else 1
        if args.transcribe:
            return run_transcribe(cfg, args.transcribe)
        if args.test_audio:
            return run_test_audio(cfg, args.test_audio, args.force, args.no_tts)
        if args.levels:
            return run_levels(cfg)
        return run_daemon(cfg, args)
    except KeyboardInterrupt:
        print("\nПрервано.")
        return 130
    except Exception as exc:
        LOG.error("Ошибка: %s", exc)
        if args.debug:
            LOG.debug("Подробности:", exc_info=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
