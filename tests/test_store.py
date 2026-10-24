"""Tests for the data model, validation and atomic store."""

import json
import tempfile
import unittest
from functools import partial
from pathlib import Path

from rebind_me import store
from rebind_me.errors import RebindError
from rebind_me.store import (
    DEFAULT_MAPPING_STORE,
    DEFAULT_PRESETS,
    DEFAULT_SETTINGS,
    JsonStore,
    load_or_create_token,
    validate_mapping_store,
    validate_presets,
    validate_settings,
)


def mapping_doc_with(**overrides) -> dict:
    document = json.loads(json.dumps(DEFAULT_MAPPING_STORE))
    document.update(overrides)
    return document


class MappingValidationTest(unittest.TestCase):
    def test_preset_is_valid(self) -> None:
        result = validate_mapping_store(DEFAULT_MAPPING_STORE)
        self.assertTrue(result["enabled"])
        self.assertIn("cross", result["mappings"])

    def test_preset_mute_is_not_mappable(self) -> None:
        result = validate_mapping_store(DEFAULT_MAPPING_STORE)
        self.assertNotIn("mute", result["actions"])
        self.assertNotIn("mute", result["mappings"])

    def test_reserved_mute_entries_are_rejected(self) -> None:
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(
                mapping_doc_with(
                    mappings={"mute": {"mode": "single", "sequence": [["KeyK"]]}},
                )
            )
        self.assertEqual(ctx.exception.code, "UNKNOWN_BUTTON")
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(
                mapping_doc_with(
                    actions={"mute": {"action": "focus-terminal"}},
                )
            )
        self.assertEqual(ctx.exception.code, "UNKNOWN_BUTTON")

    def test_unknown_button(self) -> None:
        document = mapping_doc_with(mappings={"nope": {"mode": "single", "mouse": "MouseLeft"}})
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "UNKNOWN_BUTTON")

    def test_invalid_mode(self) -> None:
        document = mapping_doc_with(
            mappings={"cross": {"mode": "wobble", "sequence": [["KeyK"]]}}
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "INVALID_MODE")

    def test_chord_requires_single(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {
                    "mode": "repeat",
                    "sequence": [["KeyK"], ["KeyL"]],
                    "repeat": {"delayMs": 300, "intervalMs": 50},
                }
            }
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "INVALID_MODE")

    def test_too_many_segments(self) -> None:
        document = mapping_doc_with(
            mappings={"cross": {"mode": "single", "sequence": [["KeyA"], ["KeyB"], ["KeyC"]]}}
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "MAPPING_LIMIT")

    def test_too_many_keys_in_segment(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {
                    "mode": "single",
                    "sequence": [["KeyA", "KeyB", "KeyC", "KeyD", "KeyE", "KeyF"]],
                }
            }
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "MAPPING_LIMIT")

    def test_invalid_key_code(self) -> None:
        document = mapping_doc_with(
            mappings={"cross": {"mode": "single", "sequence": [["NotAKey"]]}}
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "INVALID_KEY_CODE")

    def test_mouse_not_a_keyboard_code(self) -> None:
        document = mapping_doc_with(
            mappings={"cross": {"mode": "single", "sequence": [["MouseLeft"]]}}
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "INVALID_KEY_CODE")

    def test_sequence_and_mouse_are_exclusive(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {"mode": "single", "sequence": [["KeyK"]], "mouse": "MouseLeft"}
            }
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")

    def test_repeat_only_for_repeat_mode(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {
                    "mode": "single",
                    "sequence": [["KeyK"]],
                    "repeat": {"delayMs": 300, "intervalMs": 50},
                }
            }
        )
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_repeat_range(self) -> None:
        document = mapping_doc_with(
            mappings={
                "circle": {
                    "mode": "repeat",
                    "sequence": [["Delete"]],
                    "repeat": {"delayMs": 5, "intervalMs": 50},
                }
            }
        )
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_repeat_random_window_is_kept(self) -> None:
        document = mapping_doc_with(
            mappings={
                "circle": {
                    "mode": "repeat",
                    "sequence": [["Delete"]],
                    "repeat": {
                        "delayMs": 300,
                        "intervalMs": 50,
                        "random": {"minMs": 40, "maxMs": 80},
                    },
                }
            }
        )
        repeat = validate_mapping_store(document)["mappings"]["circle"]["repeat"]
        self.assertEqual(repeat["random"], {"minMs": 40, "maxMs": 80})
        # intervalMs survives so switching back to fixed keeps the typed value.
        self.assertEqual(repeat["intervalMs"], 50)

    def test_repeat_without_random_stays_fixed(self) -> None:
        document = mapping_doc_with(
            mappings={
                "circle": {
                    "mode": "repeat",
                    "sequence": [["Delete"]],
                    "repeat": {"delayMs": 300, "intervalMs": 50},
                }
            }
        )
        repeat = validate_mapping_store(document)["mappings"]["circle"]["repeat"]
        self.assertEqual(repeat, {"delayMs": 300, "intervalMs": 50})

    def test_repeat_latch_is_opt_in(self) -> None:
        document = mapping_doc_with(
            mappings={
                "r2": {
                    "mode": "repeat",
                    "sequence": [["ShiftLeft", "Enter"]],
                    "repeat": {"delayMs": 300, "intervalMs": 50, "latch": True},
                }
            }
        )
        repeat = validate_mapping_store(document)["mappings"]["r2"]["repeat"]
        self.assertTrue(repeat["latch"])
        self.assertEqual(repeat["intervalMs"], 50)

    def test_repeat_latch_false_is_dropped(self) -> None:
        # Storing the key at all would change the mapping signature and make
        # preset comparisons noisy, so "off" has to normalise away.
        document = mapping_doc_with(
            mappings={
                "r2": {
                    "mode": "repeat",
                    "sequence": [["ShiftLeft"]],
                    "repeat": {"delayMs": 300, "intervalMs": 50, "latch": False},
                }
            }
        )
        repeat = validate_mapping_store(document)["mappings"]["r2"]["repeat"]
        self.assertEqual(repeat, {"delayMs": 300, "intervalMs": 50})

    def test_repeat_latch_combines_with_random(self) -> None:
        document = mapping_doc_with(
            mappings={
                "r2": {
                    "mode": "repeat",
                    "mouse": "MouseLeft",
                    "repeat": {
                        "delayMs": 300,
                        "intervalMs": 50,
                        "latch": True,
                        "random": {"minMs": 40, "maxMs": 80},
                    },
                }
            }
        )
        repeat = validate_mapping_store(document)["mappings"]["r2"]["repeat"]
        self.assertTrue(repeat["latch"])
        self.assertEqual(repeat["random"], {"minMs": 40, "maxMs": 80})

    def test_mouse_mapping_can_repeat(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {
                    "mode": "repeat",
                    "mouse": "MouseLeft",
                    "repeat": {
                        "delayMs": 300,
                        "intervalMs": 50,
                        "random": {"minMs": 40, "maxMs": 80},
                    },
                }
            }
        )
        result = validate_mapping_store(document)["mappings"]["cross"]
        self.assertEqual(result["mouse"], "MouseLeft")
        self.assertEqual(result["repeat"]["random"], {"minMs": 40, "maxMs": 80})

    def test_repeat_random_bounds(self) -> None:
        for window in ({"minMs": 5, "maxMs": 80}, {"minMs": 40, "maxMs": 5000}):
            document = mapping_doc_with(
                mappings={
                    "circle": {
                        "mode": "repeat",
                        "sequence": [["Delete"]],
                        "repeat": {
                            "delayMs": 300,
                            "intervalMs": 50,
                            "random": window,
                        },
                    }
                }
            )
            with self.assertRaises(RebindError):
                validate_mapping_store(document)

    def test_repeat_random_must_not_be_inverted(self) -> None:
        document = mapping_doc_with(
            mappings={
                "circle": {
                    "mode": "repeat",
                    "sequence": [["Delete"]],
                    "repeat": {
                        "delayMs": 300,
                        "intervalMs": 50,
                        "random": {"minMs": 200, "maxMs": 100},
                    },
                }
            }
        )
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_toggle_initial(self) -> None:
        document = mapping_doc_with(
            mappings={
                "cross": {"mode": "toggle", "sequence": [["KeyK"]], "toggleInitial": "on"}
            }
        )
        self.assertEqual(
            validate_mapping_store(document)["mappings"]["cross"]["toggleInitial"], "on"
        )

    def test_mapping_and_action_are_exclusive(self) -> None:
        document = mapping_doc_with(
            mappings={"l1": {"mode": "single", "sequence": [["KeyK"]]}},
            actions={"l1": {"action": "focus-terminal"}},
        )
        with self.assertRaises(RebindError) as ctx:
            validate_mapping_store(document)
        self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")

    def test_unknown_action(self) -> None:
        document = mapping_doc_with(actions={"l1": {"action": "explode"}})
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_switch_to_app_requires_process(self) -> None:
        document = mapping_doc_with(actions={"triangle": {"action": "switch-to-app"}})
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_sensitivity_range(self) -> None:
        document = mapping_doc_with(
            touchpad=dict(DEFAULT_MAPPING_STORE["touchpad"], sensitivity=99.0)
        )
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_preset_maps_the_touchpad_zones(self) -> None:
        result = validate_mapping_store(DEFAULT_MAPPING_STORE)
        self.assertEqual(result["mappings"]["touchpad_tap_left"]["mouse"], "MouseLeft")
        self.assertEqual(result["touchpad"], {"mouseControl": True, "sensitivity": 1.5})

    def test_touchpad_zone_accepts_any_mapping(self) -> None:
        document = mapping_doc_with(
            mappings={
                "touchpad_tap_left": {"mode": "single", "sequence": [["Space"]]},
                "touchpad_click_right": {"mode": "hold", "mouse": "MouseRight"},
            }
        )
        result = validate_mapping_store(document)
        self.assertEqual(
            result["mappings"]["touchpad_tap_left"]["sequence"], [["Space"]]
        )
        self.assertEqual(result["mappings"]["touchpad_click_right"]["mode"], "hold")

    def test_touchpad_zone_accepts_an_action(self) -> None:
        document = mapping_doc_with(
            mappings={},
            actions={"touchpad_tap_right": {"action": "open-config-ui"}},
        )
        result = validate_mapping_store(document)
        self.assertEqual(
            result["actions"]["touchpad_tap_right"]["action"], "open-config-ui"
        )

    def test_webhook_requires_an_http_url(self) -> None:
        document = mapping_doc_with(actions={"square": {"action": "webhook", "params": {"url": "ftp://x"}}})
        with self.assertRaises(RebindError):
            validate_mapping_store(document)

    def test_webhook_accepts_down_and_up_urls(self) -> None:
        document = mapping_doc_with(
            actions={
                "square": {
                    "action": "webhook",
                    "params": {
                        "url": "http://127.0.0.1:8978/v1/dictation/start",
                        "method": "POST",
                        "upUrl": "http://127.0.0.1:8978/v1/dictation/stop",
                    },
                }
            }
        )
        result = validate_mapping_store(document)
        self.assertEqual(
            result["actions"]["square"]["params"]["upUrl"],
            "http://127.0.0.1:8978/v1/dictation/stop",
        )

    def test_webhook_missing_url_is_rejected(self) -> None:
        document = mapping_doc_with(actions={"square": {"action": "webhook", "params": {}}})
        with self.assertRaises(RebindError):
            validate_mapping_store(document)


class PresetsValidationTest(unittest.TestCase):
    def test_empty_presets_valid(self) -> None:
        result = validate_presets({"version": 1, "presets": {}})
        self.assertEqual(result["presets"], {})

    def test_builtin_default_preset_is_valid(self) -> None:
        result = validate_presets(DEFAULT_PRESETS)
        self.assertIn(store.DEFAULT_PRESET_NAME, result["presets"])
        self.assertEqual(
            result["presets"][store.DEFAULT_PRESET_NAME]["mappings"],
            DEFAULT_MAPPING_STORE["mappings"],
        )

    def test_preset_round_trip(self) -> None:
        body = {
            "version": 1,
            "presets": {
                "openchamber": {
                    "enabled": True,
                    "mappings": {"cross": {"mode": "single", "sequence": [["Enter"]]}},
                    "actions": {
                        "triangle": {
                            "action": "switch-to-app",
                            "params": {"process": "OpenChamber"},
                        }
                    },
                    "touchpad": {"mouseControl": True, "sensitivity": 1.0},
                }
            },
        }
        preset = validate_presets(body)["presets"]["openchamber"]
        self.assertEqual(preset["mappings"]["cross"]["sequence"], [["Enter"]])
        self.assertEqual(preset["touchpad"]["sensitivity"], 1.0)
        self.assertEqual(
            preset["actions"]["triangle"]["params"]["process"], "OpenChamber"
        )

    def test_preset_name_is_trimmed(self) -> None:
        result = validate_presets({"version": 1, "presets": {"  openchamber  ": {}}})
        self.assertIn("openchamber", result["presets"])

    def test_preset_name_must_not_be_blank(self) -> None:
        with self.assertRaises(RebindError) as ctx:
            validate_presets({"version": 1, "presets": {"   ": {}}})
        self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")

    def test_preset_name_length_limit(self) -> None:
        with self.assertRaises(RebindError) as ctx:
            validate_presets({"version": 1, "presets": {"x" * 41: {}}})
        self.assertEqual(ctx.exception.code, "PRESET_LIMIT")

    def test_preset_body_is_validated_as_a_mapping(self) -> None:
        body = {
            "version": 1,
            "presets": {
                "bad": {
                    "mappings": {"cross": {"mode": "wobble", "sequence": [["KeyK"]]}}
                }
            },
        }
        with self.assertRaises(RebindError) as ctx:
            validate_presets(body)
        self.assertEqual(ctx.exception.code, "INVALID_MODE")

    def test_duplicate_normalized_names_rejected(self) -> None:
        with self.assertRaises(RebindError):
            validate_presets({"version": 1, "presets": {"open": {}, " open ": {}}})

    def test_bad_version(self) -> None:
        with self.assertRaises(RebindError):
            validate_presets({"version": 2, "presets": {}})


class SettingsValidationTest(unittest.TestCase):
    def test_preset_is_valid(self) -> None:
        result = validate_settings(DEFAULT_SETTINGS)
        self.assertEqual(result["ui"]["language"], "zh-Hant")
        self.assertEqual(result["lighting"]["status"]["idle"]["effect"], "static")
        self.assertEqual(result["triggers"]["left"]["mode"], "off")

    def test_bad_language(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["ui"]["language"] = "fr"
        with self.assertRaises(RebindError):
            validate_settings(document)

    def test_auto_mute_seconds(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["autoMuteSeconds"] = 30
        result = validate_settings(document)
        self.assertEqual(result["lighting"]["autoMuteSeconds"], 30)

    def test_auto_mute_seconds_clamped(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["autoMuteSeconds"] = 999999
        result = validate_settings(document)
        self.assertEqual(result["lighting"]["autoMuteSeconds"], 3600)

    def test_mic_button_defaults_to_empty(self) -> None:
        result = validate_settings(DEFAULT_SETTINGS)
        self.assertEqual(result["lighting"]["micButton"], "")

    def test_mic_button_accepts_an_input(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["micButton"] = "ps"
        result = validate_settings(document)
        self.assertEqual(result["lighting"]["micButton"], "ps")

    def test_mic_button_rejects_unknown_or_reserved(self) -> None:
        for value in ("nope", "mute"):
            document = json.loads(json.dumps(DEFAULT_SETTINGS))
            document["lighting"]["micButton"] = value
            with self.assertRaises(RebindError):
                validate_settings(document)

    def test_mic_button_mode_defaults_to_push(self) -> None:
        result = validate_settings(DEFAULT_SETTINGS)
        self.assertEqual(result["lighting"]["micButtonMode"], "push")

    def test_mic_button_mode_rejects_unknown(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["micButtonMode"] = "latch"
        with self.assertRaises(RebindError):
            validate_settings(document)

    def test_bad_effect(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["status"]["idle"]["effect"] = "sparkle"
        with self.assertRaises(RebindError):
            validate_settings(document)

    def test_speed_clamped(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["lighting"]["status"]["idle"]["speed"] = 99
        result = validate_settings(document)
        self.assertEqual(result["lighting"]["status"]["idle"]["speed"], 5)

    def test_bad_trigger_mode(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["triggers"]["left"]["mode"] = "boom"
        with self.assertRaises(RebindError) as ctx:
            validate_settings(document)
        self.assertEqual(ctx.exception.code, "INVALID_TRIGGER_MODE")

    def test_port_range(self) -> None:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document["port"] = 70000
        with self.assertRaises(RebindError):
            validate_settings(document)


class SchemaCoercionTest(unittest.TestCase):
    def _settings_doc_with(self, **overrides) -> dict:
        document = json.loads(json.dumps(DEFAULT_SETTINGS))
        document.update(overrides)
        return document

    def _assert_schema_error(self, func, *args) -> None:
        with self.assertRaises(RebindError) as ctx:
            func(*args)
        self.assertEqual(ctx.exception.code, "SCHEMA_ERROR")
        self.assertEqual(ctx.exception.status, 400)

    def test_garbage_versions_are_schema_errors(self) -> None:
        self._assert_schema_error(
            validate_mapping_store, mapping_doc_with(version="x")
        )
        self._assert_schema_error(
            validate_presets, {"version": "x", "presets": {}}
        )
        self._assert_schema_error(
            validate_settings, self._settings_doc_with(version="x")
        )

    def test_garbage_port_is_schema_error(self) -> None:
        for bad in ("abc", None, "80x"):
            self._assert_schema_error(
                validate_settings, self._settings_doc_with(port=bad)
            )

    def test_garbage_touchpad_sensitivity_is_schema_error(self) -> None:
        document = mapping_doc_with(touchpad={"sensitivity": "high"})
        self._assert_schema_error(validate_mapping_store, document)

    def test_garbage_repeat_timings_are_schema_errors(self) -> None:
        for repeat in (
            {"delayMs": "fast", "intervalMs": 50},
            {"delayMs": 300, "intervalMs": None},
            {"delayMs": 300, "intervalMs": 50, "random": {"minMs": "x", "maxMs": 80}},
            {"delayMs": 300, "intervalMs": 50, "random": {"minMs": 40, "maxMs": None}},
        ):
            document = mapping_doc_with(
                mappings={
                    "circle": {
                        "mode": "repeat",
                        "sequence": [["Delete"]],
                        "repeat": repeat,
                    }
                }
            )
            self._assert_schema_error(validate_mapping_store, document)

    def test_garbage_light_values_are_schema_errors(self) -> None:
        for lighting in (
            {"status": {"idle": {"color": ["red", 0, 0]}}},
            {"status": {"idle": {"speed": "fast"}}},
            {"brightness": "bright"},
            {"playerLeds": "x"},
            {"autoMuteSeconds": "x"},
        ):
            document = self._settings_doc_with()
            document["lighting"].update(lighting)
            self._assert_schema_error(validate_settings, document)

    def test_garbage_trigger_values_are_schema_errors(self) -> None:
        for trigger in (
            {"start": "x"},
            {"strength": "x"},
            {"end": "x"},
        ):
            document = self._settings_doc_with()
            document["triggers"] = {"left": trigger}
            self._assert_schema_error(validate_settings, document)


class MappingMigrationTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "mapping-store.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _doc_with_mute(self) -> dict:
        return mapping_doc_with(
            mappings={
                "cross": {"mode": "single", "sequence": [["KeyK"]]},
                "mute": {"mode": "single", "sequence": [["KeyJ"]]},
            },
        )

    def test_load_drops_reserved_mute_but_keeps_the_rest(self) -> None:
        self.path.write_text(json.dumps(self._doc_with_mute()), encoding="utf-8")
        store_obj = JsonStore(
            self.path,
            validate_mapping_store,
            DEFAULT_MAPPING_STORE,
            load_validator=partial(validate_mapping_store, strict=False),
        )
        snapshot = store_obj.load()
        self.assertIn("cross", snapshot["mappings"])
        self.assertNotIn("mute", snapshot["mappings"])

    def test_replace_stays_strict(self) -> None:
        store_obj = JsonStore(
            self.path,
            validate_mapping_store,
            DEFAULT_MAPPING_STORE,
            load_validator=partial(validate_mapping_store, strict=False),
        )
        store_obj.load()
        with self.assertRaises(RebindError) as ctx:
            store_obj.replace(self._doc_with_mute(), base_version=1)
        self.assertEqual(ctx.exception.code, "UNKNOWN_BUTTON")

    def test_load_without_kwargs_resets_on_reserved(self) -> None:
        self.path.write_text(json.dumps(self._doc_with_mute()), encoding="utf-8")
        snapshot = JsonStore(
            self.path, validate_mapping_store, DEFAULT_MAPPING_STORE
        ).load()
        # Strict-on-load falls back to defaults: the user's KeyK-only cross
        # is replaced by the bundled preset entry.
        self.assertEqual(
            snapshot["mappings"]["cross"],
            DEFAULT_MAPPING_STORE["mappings"]["cross"],
        )

    def test_presets_load_drops_reserved_mute(self) -> None:
        path = self.dir / "presets.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "presets": {
                        "old": {
                            "mappings": {
                                "mute": {"mode": "single", "sequence": [["KeyK"]]}
                            },
                            "actions": {},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        store_obj = JsonStore(
            path,
            validate_presets,
            DEFAULT_PRESETS,
            load_validator=partial(validate_presets, strict=False),
        )
        preset = store_obj.load()["presets"]["old"]
        self.assertNotIn("mute", preset["mappings"])


class JsonStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.path = self.dir / "mapping-store.json"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _store(self) -> JsonStore:
        return JsonStore(self.path, validate_mapping_store, DEFAULT_MAPPING_STORE)

    def test_load_creates_preset_file(self) -> None:
        snapshot = self._store().load()
        self.assertTrue(self.path.exists())
        self.assertEqual(snapshot["baseVersion"], 1)
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(on_disk["baseVersion"], 1)

    def test_replace_increments_version(self) -> None:
        store_obj = self._store()
        store_obj.load()
        document = mapping_doc_with(enabled=False)
        result = store_obj.replace(document, base_version=1)
        self.assertEqual(result["baseVersion"], 2)
        self.assertFalse(result["enabled"])

    def test_stale_base_version(self) -> None:
        store_obj = self._store()
        store_obj.load()
        with self.assertRaises(RebindError) as ctx:
            store_obj.replace(mapping_doc_with(), base_version=99)
        self.assertEqual(ctx.exception.code, "STALE_STORE")

    def test_legacy_file_is_replaced_by_preset(self) -> None:
        self.path.write_text(json.dumps({"version": 0, "legacy": True}), encoding="utf-8")
        snapshot = self._store().load()
        self.assertIn("mappings", snapshot)
        self.assertNotIn("legacy", snapshot)

    def test_invalid_document_rejected(self) -> None:
        store_obj = self._store()
        store_obj.load()
        with self.assertRaises(RebindError):
            store_obj.replace(mapping_doc_with(mappings={"x": {"mode": "single"}}), 1)

    def test_reset(self) -> None:
        store_obj = self._store()
        store_obj.load()
        store_obj.replace(mapping_doc_with(enabled=False), 1)
        snapshot = store_obj.reset()
        self.assertEqual(snapshot["baseVersion"], 1)
        self.assertTrue(snapshot["enabled"])

    def test_atomic_no_temp_files_left(self) -> None:
        store_obj = self._store()
        store_obj.load()
        store_obj.replace(mapping_doc_with(), 1)
        leftovers = [p.name for p in self.dir.iterdir() if p.name.startswith(".")]
        self.assertEqual(leftovers, [])


class TokenTest(unittest.TestCase):
    def test_token_created_and_stable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bridge.token"
            first = load_or_create_token(path)
            self.assertTrue(first)
            self.assertEqual(load_or_create_token(path), first)


if __name__ == "__main__":
    unittest.main()
