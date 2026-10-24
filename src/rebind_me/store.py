"""Persistent data model, preset and atomic store.

Version 1 only. There is no legacy migration: on first start (or after
"restore defaults") the bundled preset is written and any unrecognised file is
replaced. Writes are atomic (temp + rename) and guarded by a ``baseVersion``
optimistic lock.
"""

from __future__ import annotations

import copy
import json
import os
import secrets
import threading
from pathlib import Path
from typing import Callable

from .errors import RebindError, to_float, to_int
from .keys import MOUSE_BUTTON_CODES, SCROLL_CODES, is_keyboard_code
from .protocol import BUTTON_NAMES
from .triggers import normalize_triggers

MAPPING_VERSION = 1
SETTINGS_VERSION = 1
PRESETS_VERSION = 1

MAPPING_STORE_FILENAME = "mapping-store.json"
SETTINGS_FILENAME = "settings.json"
PRESETS_FILENAME = "presets.json"
TOKEN_FILENAME = "bridge.token"
LOGS_DIRNAME = "logs"
DEFAULT_PORT = 4173

STICK_DIRECTIONS = (
    "left_stick_up",
    "left_stick_right",
    "left_stick_down",
    "left_stick_left",
    "right_stick_up",
    "right_stick_right",
    "right_stick_down",
    "right_stick_left",
)
INPUT_NAMES = BUTTON_NAMES + STICK_DIRECTIONS

# The touchpad's tap and click zones are not buttons: the bridge drives them
# from touch gestures. Each one is still a full mapping / action target, so
# they extend the set of names a mapping document may address.
TOUCHPAD_ZONE_INPUTS = (
    "touchpad_tap_left",
    "touchpad_tap_right",
    "touchpad_click_left",
    "touchpad_click_right",
)
MAPPABLE_INPUTS = INPUT_NAMES + TOUCHPAD_ZONE_INPUTS

MAPPING_MODES = ("single", "repeat", "hold", "toggle")
ACTIONS = (
    "focus-terminal",
    "switch-to-app",
    "toggle-mouse-mode",
    "open-config-ui",
    "webhook",
)

# The mic button is a fixed hardware control owned by the bridge: it is never
# a mapping or action target, and any stale entry for it is dropped.
RESERVED_INPUTS = ("mute",)

MAX_CHORD_SEGMENTS = 2
MAX_KEYS_PER_SEGMENT = 5
MAX_PRESETS = 50
MAX_PRESET_NAME = 40
REPEAT_MIN_MS = 10
REPEAT_MAX_MS = 2000
# How the gap between two repeat fires is chosen. "fixed" always waits
# ``intervalMs``; "random" draws a fresh value inside ``random``'s window on
# every fire, which spreads the load instead of arriving in a steady burst.
REPEAT_TIMINGS = ("fixed", "random")
# The default cadence is deliberately unhurried: one fire, then roughly one per
# second. Anything mapped to repeat is usually driving something that counts
# requests, so a fast default is more likely to hit a rate limit than to be
# useful.
DEFAULT_REPEAT = {"delayMs": 1000, "intervalMs": 1000}
DEFAULT_CHORD_DELAY_MS = 80
_EFFECTS = ("static", "breathe", "blink")
_STATUS_STATES = ("idle", "working", "approval", "error")


def runtime_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local"
    )
    return Path(base) / "RebindMe"


# The bundled default mapping is a preset, not an inline special case: it is
# the single source of truth for both the first-run mapping store and the
# built-in entry in the presets store. Keeping one copy here means a change to
# the defaults only has to be made in one place.
DEFAULT_PRESET_NAME = "Default"

DEFAULT_MAPPING_PRESET: dict = {
    "enabled": True,
    "mappings": {
        "cross": {"mode": "single", "sequence": [["ControlLeft", "KeyK"], ["KeyL"]]},
        "circle": {
            "mode": "repeat",
            "sequence": [["Delete"]],
            "repeat": dict(DEFAULT_REPEAT),
        },
        "right_stick_up": {"mode": "single", "scroll": "ScrollUp"},
        "touchpad_tap_left": {"mode": "single", "mouse": "MouseLeft"},
        "touchpad_tap_right": {"mode": "single", "mouse": "MouseRight"},
        "touchpad_click_left": {"mode": "single", "mouse": "MouseLeft"},
        "touchpad_click_right": {"mode": "single", "mouse": "MouseRight"},
    },
    "actions": {
        "triangle": {"action": "switch-to-app", "params": {"process": "OpenChamber"}},
        "l1": {"action": "focus-terminal"},
    },
    "touchpad": {
        "mouseControl": True,
        "sensitivity": 1.5,
    },
}

DEFAULT_MAPPING_STORE: dict = {
    "version": MAPPING_VERSION,
    **copy.deepcopy(DEFAULT_MAPPING_PRESET),
}

DEFAULT_SETTINGS: dict = {
    "version": SETTINGS_VERSION,
    "ui": {"language": "zh-Hant", "theme": "dark"},
    "logging": {"level": "info"},
    "lighting": {
        "mode": "status",
        "brightness": 100,
        "playerLeds": 0,
        "muteLedInvert": False,
        "autoMuteSeconds": 60,
        "micButton": "",
        "micButtonMode": "push",
        "status": {
            "idle": {"color": [0, 255, 0], "effect": "static", "speed": 3},
            "working": {"color": [255, 0, 0], "effect": "breathe", "speed": 3},
            "approval": {"color": [255, 255, 0], "effect": "blink", "speed": 3},
            "error": {"color": [255, 0, 0], "effect": "blink", "speed": 5},
        },
        "manual": {"color": [0, 0, 255], "effect": "static", "speed": 3},
    },
    "triggers": {
        "left": {"mode": "off", "start": 3, "end": 6, "strength": 5},
        "right": {"mode": "off", "start": 3, "end": 6, "strength": 5},
    },
    "port": DEFAULT_PORT,
    "autostart": {"bridge": False, "tray": False},
}

# Named snapshots of the mapping document. Each preset stores the same fields
# the mapping store owns (enabled / mappings / actions / touchpad), so applying
# one is a mapping replace. The bundled default mapping is shipped as a
# read-only-ish built-in preset so "restore defaults" is just applying it; user
# presets are added on top of this.
DEFAULT_PRESETS: dict = {
    "version": PRESETS_VERSION,
    "presets": {
        DEFAULT_PRESET_NAME: copy.deepcopy(DEFAULT_MAPPING_PRESET),
    },
}


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _schema(message: str) -> RebindError:
    return RebindError("SCHEMA_ERROR", message)


def _validate_sequence(value: object) -> list[list[str]]:
    if not isinstance(value, list):
        raise _schema("sequence must be a list of segments")
    if len(value) > MAX_CHORD_SEGMENTS:
        raise RebindError("MAPPING_LIMIT", "a chord may have at most 2 segments")
    segments: list[list[str]] = []
    for segment in value:
        if not isinstance(segment, list):
            raise _schema("each chord segment must be a list of key codes")
        if not 1 <= len(segment) <= MAX_KEYS_PER_SEGMENT:
            raise RebindError(
                "MAPPING_LIMIT", "each chord segment must have 1..5 key codes"
            )
        for code in segment:
            if not isinstance(code, str) or not is_keyboard_code(code):
                raise RebindError(
                    "INVALID_KEY_CODE", f"unknown keyboard code: {code!r}"
                )
        segments.append(list(segment))
    return segments


def _validate_repeat_window(value: object) -> dict[str, int]:
    """Validate the optional random gap window of a repeat mapping."""
    if not isinstance(value, dict):
        raise _schema("repeat.random must be an object")
    low = to_int(value.get("minMs", REPEAT_MIN_MS), "repeat.random.minMs must be an integer")
    high = to_int(value.get("maxMs", REPEAT_MAX_MS), "repeat.random.maxMs must be an integer")
    if not REPEAT_MIN_MS <= low <= REPEAT_MAX_MS:
        raise _schema(f"repeat.random.minMs must be {REPEAT_MIN_MS}..{REPEAT_MAX_MS}")
    if not REPEAT_MIN_MS <= high <= REPEAT_MAX_MS:
        raise _schema(f"repeat.random.maxMs must be {REPEAT_MIN_MS}..{REPEAT_MAX_MS}")
    if low > high:
        raise _schema("repeat.random.minMs must not exceed repeat.random.maxMs")
    return {"minMs": low, "maxMs": high}


def _validate_repeat(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise _schema("repeat must be an object")
    delay = to_int(value.get("delayMs", DEFAULT_REPEAT["delayMs"]), "repeat.delayMs must be an integer")
    interval = to_int(value.get("intervalMs", DEFAULT_REPEAT["intervalMs"]), "repeat.intervalMs must be an integer")
    if not REPEAT_MIN_MS <= delay <= REPEAT_MAX_MS:
        raise _schema(f"repeat.delayMs must be {REPEAT_MIN_MS}..{REPEAT_MAX_MS}")
    if not REPEAT_MIN_MS <= interval <= REPEAT_MAX_MS:
        raise _schema(f"repeat.intervalMs must be {REPEAT_MIN_MS}..{REPEAT_MAX_MS}")
    result: dict[str, object] = {"delayMs": delay, "intervalMs": interval}
    # ``intervalMs`` is kept even in random mode so switching back to fixed
    # timing in the editor does not lose the value the user had typed.
    if "random" in value:
        result["random"] = _validate_repeat_window(value["random"])
    # Latching is opt-in: without the key a repeat follows the button, which is
    # what every repeat mapping has always done. Storing ``false`` is dropped so
    # the document stays canonical and preset comparisons stay stable.
    if value.get("latch"):
        result["latch"] = True
    return result


def _validate_mapping(entry: object) -> dict:
    if not isinstance(entry, dict):
        raise _schema("mapping entry must be an object")

    mode = str(entry.get("mode", "single")).strip().lower()
    if mode not in MAPPING_MODES:
        raise RebindError("INVALID_MODE", f"unknown mode: {mode!r}")

    present = [key for key in ("sequence", "mouse", "scroll") if key in entry]
    if len(present) != 1:
        raise _schema("a mapping needs exactly one of sequence, mouse or scroll")

    result: dict = {"mode": mode}
    if present[0] == "sequence":
        sequence = _validate_sequence(entry["sequence"])
        if len(sequence) > 1 and mode != "single":
            raise RebindError("INVALID_MODE", "a chord must use mode single")
        result["sequence"] = sequence
    elif present[0] == "mouse":
        mouse = entry["mouse"]
        if mouse not in MOUSE_BUTTON_CODES:
            raise RebindError("INVALID_KEY_CODE", f"unknown mouse code: {mouse!r}")
        result["mouse"] = mouse
    else:
        scroll = entry["scroll"]
        if scroll not in SCROLL_CODES:
            raise RebindError("INVALID_KEY_CODE", f"unknown scroll code: {scroll!r}")
        result["scroll"] = scroll

    if mode == "repeat":
        result["repeat"] = _validate_repeat(entry.get("repeat", {}))
    elif "repeat" in entry:
        raise _schema("repeat is only valid for mode repeat")

    if mode == "toggle":
        initial = str(entry.get("toggleInitial", "off")).strip().lower()
        if initial not in ("off", "on"):
            raise _schema("toggleInitial must be off or on")
        result["toggleInitial"] = initial
    elif "toggleInitial" in entry:
        raise _schema("toggleInitial is only valid for mode toggle")

    return result


def _validate_action(entry: object) -> dict:
    if not isinstance(entry, dict):
        raise _schema("action entry must be an object")
    action = str(entry.get("action", "")).strip()
    if action not in ACTIONS:
        raise _schema(f"unknown action: {action!r}")
    params = entry.get("params", {})
    if not isinstance(params, dict):
        raise _schema("action params must be an object")
    if action == "switch-to-app":
        process = params.get("process")
        if not isinstance(process, str) or not process:
            raise _schema("switch-to-app requires params.process")
        return {"action": action, "params": {"process": process}}
    if action == "webhook":
        return _validate_webhook_action(params)
    if params:
        raise _schema(f"action {action!r} takes no params")
    return {"action": action}


def _validate_webhook_action(params: dict) -> dict:
    """Validate a generic HTTP ``webhook`` action.

    ``url`` is required and must be an http(s) URL; ``upUrl`` is optional and
    likewise restricted. Methods are normalised by the client, so any value is
    accepted and defaulted. Bodies are opaque strings.
    """
    url = params.get("url")
    if not isinstance(url, str) or not _is_http_url(url):
        raise _schema("webhook requires a http(s) params.url")
    clean: dict = {"url": url}
    for key in ("method", "body"):
        value = params.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise _schema(f"webhook {key!r} must be a string")
            clean[key] = value
    up_url = params.get("upUrl")
    if up_url is not None:
        if not isinstance(up_url, str) or not _is_http_url(up_url):
            raise _schema("webhook upUrl must be a http(s) URL")
        clean["upUrl"] = up_url
        for key in ("upMethod", "upBody"):
            value = params.get(key)
            if value is not None:
                if not isinstance(value, str):
                    raise _schema(f"webhook {key!r} must be a string")
                clean[key] = value
    return {"action": "webhook", "params": clean}


def _is_http_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


def _validate_touchpad(value: object) -> dict:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise _schema("touchpad must be an object")

    sensitivity = to_float(value.get("sensitivity", 1.5), "touchpad.sensitivity must be a number")
    if not 0.1 <= sensitivity <= 5.0:
        raise _schema("touchpad.sensitivity must be 0.1..5.0")

    return {
        "mouseControl": bool(value.get("mouseControl", True)),
        "sensitivity": sensitivity,
    }


def validate_mapping_store(document: object, *, strict: bool = True) -> dict:
    """Validate a mapping document.

    ``strict=False`` is the load-time migration path: stale ``mute`` entries
    are dropped so the rest of the file survives. Writes (``replace``) stay
    strict and reject reserved inputs with ``UNKNOWN_BUTTON``.
    """
    if not isinstance(document, dict):
        raise _schema("mapping store must be an object")
    version = to_int(
        document.get("version", 0),
        f"unsupported mapping store version: {document.get('version')!r}",
    )
    if version != MAPPING_VERSION:
        raise _schema(f"unsupported mapping store version: {document.get('version')!r}")

    mappings_in = document.get("mappings", {})
    actions_in = document.get("actions", {})
    if not isinstance(mappings_in, dict) or not isinstance(actions_in, dict):
        raise _schema("mappings and actions must be objects")

    mappings: dict[str, dict] = {}
    for name, entry in mappings_in.items():
        if name in RESERVED_INPUTS:
            if strict:
                raise RebindError("UNKNOWN_BUTTON", f"{name!r} is reserved and cannot be mapped")
            continue
        if name not in MAPPABLE_INPUTS:
            raise RebindError("UNKNOWN_BUTTON", f"unknown button: {name!r}")
        mappings[name] = _validate_mapping(entry)

    actions: dict[str, dict] = {}
    for name, entry in actions_in.items():
        if name in RESERVED_INPUTS:
            if strict:
                raise RebindError("UNKNOWN_BUTTON", f"{name!r} is reserved and cannot be mapped")
            continue
        if name not in MAPPABLE_INPUTS:
            raise RebindError("UNKNOWN_BUTTON", f"unknown button: {name!r}")
        if name in mappings:
            raise _schema(f"{name!r} cannot have both a mapping and an action")
        actions[name] = _validate_action(entry)

    return {
        "version": MAPPING_VERSION,
        "enabled": bool(document.get("enabled", True)),
        "mappings": mappings,
        "actions": actions,
        "touchpad": _validate_touchpad(document.get("touchpad")),
    }


def _validate_preset_name(name: object) -> str:
    if not isinstance(name, str):
        raise _schema("preset name must be a string")
    cleaned = name.strip()
    if not cleaned:
        raise _schema("preset name must not be empty")
    if len(cleaned) > MAX_PRESET_NAME:
        raise RebindError(
            "PRESET_LIMIT",
            f"preset name must be at most {MAX_PRESET_NAME} characters",
        )
    if any(ord(character) < 32 for character in cleaned):
        raise _schema("preset name must not contain control characters")
    return cleaned


def _validate_preset(body: object, *, strict: bool = True) -> dict:
    """Validate one preset by reusing the mapping rules on its payload."""
    if not isinstance(body, dict):
        raise _schema("preset must be an object")
    normalized = validate_mapping_store(
        {
            "version": MAPPING_VERSION,
            "enabled": bool(body.get("enabled", True)),
            "mappings": body.get("mappings", {}),
            "actions": body.get("actions", {}),
            "touchpad": body.get("touchpad"),
        },
        strict=strict,
    )
    return {
        "enabled": normalized["enabled"],
        "mappings": normalized["mappings"],
        "actions": normalized["actions"],
        "touchpad": normalized["touchpad"],
    }


def validate_presets(document: object, *, strict: bool = True) -> dict:
    if not isinstance(document, dict):
        raise _schema("presets store must be an object")
    version = to_int(
        document.get("version", 0),
        f"unsupported presets version: {document.get('version')!r}",
    )
    if version != PRESETS_VERSION:
        raise _schema(f"unsupported presets version: {document.get('version')!r}")

    presets_in = document.get("presets", {})
    if not isinstance(presets_in, dict):
        raise _schema("presets must be an object")
    if len(presets_in) > MAX_PRESETS:
        raise RebindError("PRESET_LIMIT", f"at most {MAX_PRESETS} presets are allowed")

    presets: dict[str, dict] = {}
    for name, body in presets_in.items():
        key = _validate_preset_name(name)
        if key in presets:
            raise _schema(f"duplicate preset name: {key!r}")
        presets[key] = _validate_preset(body, strict=strict)
    return {"version": PRESETS_VERSION, "presets": presets}


def _validate_light(value: object) -> dict:
    if not isinstance(value, dict):
        raise _schema("light entry must be an object")
    color = value.get("color", [0, 0, 0])
    if not isinstance(color, list) or len(color) != 3:
        raise _schema("light color must be [r, g, b]")
    rgb = [_clamp(to_int(channel, "light color channels must be integers"), 0, 255) for channel in color]
    effect = str(value.get("effect", "static")).strip().lower()
    if effect not in _EFFECTS:
        raise _schema(f"unknown light effect: {effect!r}")
    speed = _clamp(to_int(value.get("speed", 3), "light speed must be an integer"), 1, 5)
    return {"color": rgb, "effect": effect, "speed": speed}


def validate_settings(document: object) -> dict:
    if not isinstance(document, dict):
        raise _schema("settings must be an object")
    version = to_int(
        document.get("version", 0),
        f"unsupported settings version: {document.get('version')!r}",
    )
    if version != SETTINGS_VERSION:
        raise _schema(f"unsupported settings version: {document.get('version')!r}")

    ui_in = document.get("ui", {})
    if not isinstance(ui_in, dict):
        raise _schema("ui must be an object")
    language = str(ui_in.get("language", "zh-Hant"))
    if language not in ("zh-Hant", "en"):
        raise _schema(f"unknown ui.language: {language!r}")
    theme = str(ui_in.get("theme", "dark"))
    if theme not in ("dark", "light"):
        raise _schema(f"unknown ui.theme: {theme!r}")

    logging_in = document.get("logging", {})
    if not isinstance(logging_in, dict):
        raise _schema("logging must be an object")
    level = str(logging_in.get("level", "info"))
    if level not in ("debug", "info", "warning", "error"):
        raise _schema(f"unknown logging.level: {level!r}")

    lighting_in = document.get("lighting", {})
    if not isinstance(lighting_in, dict):
        raise _schema("lighting must be an object")
    mode = str(lighting_in.get("mode", "status"))
    if mode not in ("status", "manual"):
        raise _schema(f"unknown lighting.mode: {mode!r}")
    brightness = _clamp(to_int(lighting_in.get("brightness", 100), "lighting.brightness must be an integer"), 0, 100)
    player_leds = _clamp(to_int(lighting_in.get("playerLeds", 0), "lighting.playerLeds must be an integer"), 0, 0x1F)
    auto_mute_seconds = _clamp(to_int(lighting_in.get("autoMuteSeconds", 60), "lighting.autoMuteSeconds must be an integer"), 0, 3600)
    mic_button = str(lighting_in.get("micButton", "") or "").strip()
    if mic_button and (mic_button in RESERVED_INPUTS or mic_button not in INPUT_NAMES):
        raise RebindError("UNKNOWN_BUTTON", f"unknown mic button: {mic_button!r}")
    mic_button_mode = str(lighting_in.get("micButtonMode", "push") or "push").strip().lower()
    if mic_button_mode not in ("push", "toggle"):
        raise _schema(f"unknown lighting.micButtonMode: {mic_button_mode!r}")
    status_in = lighting_in.get("status", {})
    if not isinstance(status_in, dict):
        raise _schema("lighting.status must be an object")
    status = {
        state: _validate_light(status_in.get(state, {})) for state in _STATUS_STATES
    }
    manual = _validate_light(lighting_in.get("manual", {}))

    port = to_int(document.get("port", DEFAULT_PORT), "port must be an integer")
    if not 1 <= port <= 65535:
        raise _schema("port must be 1..65535")
    autostart_in = document.get("autostart", {})
    if not isinstance(autostart_in, dict):
        raise _schema("autostart must be an object")

    return {
        "version": SETTINGS_VERSION,
        "ui": {"language": language, "theme": theme},
        "logging": {"level": level},
        "lighting": {
            "mode": mode,
            "brightness": brightness,
            "playerLeds": player_leds,
            "muteLedInvert": bool(lighting_in.get("muteLedInvert", False)),
            "autoMuteSeconds": auto_mute_seconds,
            "micButton": mic_button,
            "micButtonMode": mic_button_mode,
            "status": status,
            "manual": manual,
        },
        "triggers": normalize_triggers(document.get("triggers")),
        "port": port,
        "autostart": {
            "bridge": bool(autostart_in.get("bridge", False)),
            "tray": bool(autostart_in.get("tray", False)),
        },
    }


def atomic_write_text(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` atomically (temp file + os.replace)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def atomic_write_json(path: Path, document: object) -> None:
    atomic_write_text(path, json.dumps(document, ensure_ascii=False, indent=2) + "\n")


def load_or_create_token(path: Path) -> str:
    """Return the bridge token, creating it on first use."""
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_hex(32)
    atomic_write_text(path, token + "\n")
    return token


class JsonStore:
    """A validated JSON document with atomic writes and a baseVersion lock.

    ``load_validator`` is used on load only (e.g. a tolerant migration
    wrapper built with :func:`functools.partial`); ``replace`` always uses
    the strict ``validator`` so bad writes get a 4xx instead of silently
    landing on disk.
    """

    def __init__(
        self,
        path: Path,
        validator: Callable[[object], dict],
        default: dict,
        load_validator: Callable[[object], dict] | None = None,
    ):
        self.path = path
        self.validator = validator
        self.default = default
        self._load_validator = load_validator or validator
        self._lock = threading.RLock()
        self._document: dict = copy.deepcopy(default)
        self._base_version = 1

    def load(self) -> dict:
        """Load from disk; fall back to the preset on missing/invalid data."""
        with self._lock:
            if self.path.exists():
                try:
                    raw = json.loads(self.path.read_text(encoding="utf-8"))
                    document = self._load_validator(raw)
                    version = int(raw.get("baseVersion", 1))
                except (OSError, ValueError, RebindError):
                    document = self.validator(copy.deepcopy(self.default))
                    version = 1
                    self._document = document
                    self._base_version = version
                    self._write()
                    return self.snapshot()
                self._document = document
                self._base_version = version
            else:
                self._document = self.validator(copy.deepcopy(self.default))
                self._base_version = 1
                self._write()
            return self.snapshot()

    def snapshot(self) -> dict:
        with self._lock:
            document = copy.deepcopy(self._document)
            document["baseVersion"] = self._base_version
            return document

    def replace(self, document: object, base_version: int) -> dict:
        """Replace the document if ``base_version`` matches; else STALE_STORE."""
        with self._lock:
            if base_version != self._base_version:
                raise RebindError(
                    "STALE_STORE",
                    "baseVersion does not match the current document",
                )
            normalized = self.validator(document)
            self._document = normalized
            self._base_version += 1
            self._write()
            return self.snapshot()

    def reset(self) -> dict:
        with self._lock:
            self._document = self.validator(copy.deepcopy(self.default))
            self._base_version = 1
            self._write()
            return self.snapshot()

    def _write(self) -> None:
        document = copy.deepcopy(self._document)
        document["baseVersion"] = self._base_version
        atomic_write_json(self.path, document)


__all__ = [
    "ACTIONS",
    "DEFAULT_CHORD_DELAY_MS",
    "DEFAULT_MAPPING_PRESET",
    "DEFAULT_MAPPING_STORE",
    "DEFAULT_PORT",
    "DEFAULT_PRESET_NAME",
    "DEFAULT_PRESETS",
    "DEFAULT_REPEAT",
    "DEFAULT_SETTINGS",
    "INPUT_NAMES",
    "JsonStore",
    "MAPPABLE_INPUTS",
    "MAPPING_STORE_FILENAME",
    "MAPPING_VERSION",
    "MAX_PRESET_NAME",
    "MAX_PRESETS",
    "PRESETS_FILENAME",
    "PRESETS_VERSION",
    "REPEAT_MAX_MS",
    "REPEAT_MIN_MS",
    "REPEAT_TIMINGS",
    "RESERVED_INPUTS",
    "SETTINGS_FILENAME",
    "SETTINGS_VERSION",
    "STICK_DIRECTIONS",
    "TOKEN_FILENAME",
    "TOUCHPAD_ZONE_INPUTS",
    "atomic_write_json",
    "atomic_write_text",
    "load_or_create_token",
    "runtime_dir",
    "validate_mapping_store",
    "validate_presets",
    "validate_settings",
]
