"""Validate the public configuration without importing AstrBot."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    pass


SCHEMA = json.loads(
    (Path(__file__).resolve().parents[1] / "_conf_schema.json").read_text("utf-8")
)
RANGES = {
    ("personal_context", "automatic_interval_rounds"): (2, 100),
    ("bot_context", "automatic_interval_rounds"): (2, 100),
    ("group_context", "automatic_interval_rounds"): (2, 100),
    ("retrieval", "message_max_characters"): (256, 20000),
    ("retrieval", "response_max_characters"): (2000, 200000),
    ("cross_group", "response_max_characters"): (2000, 400000),
    ("group_context", "max_characters"): (100, 3000),
    ("bot_context", "max_characters"): (100, 3000),
    ("retrieval", "recent_user_limit"): (1, 200),
    ("personal_context", "max_characters"): (100, 5000),
    ("personal_context", "draft_days"): (1, 365),
    ("personal_context", "retention_days"): (1, 3650),
    ("native_history", "max_tokens"): (1000, 256000),
    ("native_history", "trim_reserve_percent"): (0, 50),
    ("context", "recent_message_limit"): (1, 2000),
    ("retrieval", "result_limit"): (1, 100),
    ("semantic_search", "timeout_seconds"): (1, 180),
    ("storage", "retention_days"): (0, 3650),
}


@dataclass(frozen=True)
class Settings:
    values: dict
    signature: str

    def get(self, group, field):
        return self.values[group][field]

    @property
    def enabled(self):
        return self.get("basic", "enabled")

    def group_enabled(self, group):
        groups = self.get("basic", "group_ids")
        return self.enabled and bool(group) and (not groups or group in groups)

    def shared_groups(self, current):
        """None means all enabled groups, empty means no cross-group access."""
        if not self.group_enabled(current) or not self.get("cross_group", "enabled"):
            return ()
        if self.get("cross_group", "scope") == "全部已启用群聊":
            return tuple(self.get("basic", "group_ids")) or None
        groups = tuple(
            g for g in self.get("cross_group", "shared_group_ids")
            if self.group_enabled(g)
        )
        return groups if current in groups and len(groups) >= 2 else ()


def history_upgrade(raw):
    """Move old limits once. AstrBot drops unknown keys before plugin startup."""
    old = raw.get("context", {})
    new = raw.get("native_history", {})
    if not isinstance(old, dict) or not isinstance(new, dict):
        return {}
    limits = {}
    for key in ("max_tokens", "trim_reserve_percent"):
        default = SCHEMA["native_history"]["items"][key]["default"]
        if old.get(key, default) != default:
            limits[key] = default
    if not limits:
        return {}
    # AstrBot has already filled new fields with defaults. Prefer an explicit
    # nondefault new value, then reset the hidden keys so a later edit sticks.
    native = dict(new)
    for key, default in limits.items():
        if native.get(key, default) == default:
            native[key] = old[key]
    return {"context": {**old, **limits}, "native_history": native}


def parse_settings(raw):
    upgrade = history_upgrade(raw)
    if upgrade:
        raw = {**raw, **upgrade}
    result = {}
    for group, section in SCHEMA.items():
        source = raw.get(group, {})
        if not isinstance(source, dict):
            raise ConfigError(section["description"] + "必须为配置分组。")
        result[group] = {}
        for key, item in section["items"].items():
            if item.get("invisible"):
                continue
            value = source.get(key, item["default"])
            # Dormant limits must not disable archiving or group supplementation.
            if group == "native_history" and key != "enabled" and not source.get("enabled", False):
                low, high = RANGES[group, key]
                if type(value) is not int or not low <= value <= high:
                    value = item["default"]
            # Unused semantic fields must not block the basic mode.
            if group == "semantic_search" and key != "enabled" and not source.get("enabled", False):
                value = item["default"]
            label = item["description"]
            expected = {"bool": bool, "int": int, "string": str, "list": list}[item["type"]]
            if type(value) is not expected:
                raise ConfigError(label + "的值类型不正确。")
            if expected is str:
                value = value.strip()
            if expected is list:
                clean = []
                for entry in value:
                    if isinstance(entry, bool) or not isinstance(entry, (str, int)):
                        raise ConfigError(label + "请逐项填写纯数字群号。")
                    entry = str(entry).strip()
                    if not entry or not entry.isascii() or not entry.isdecimal():
                        raise ConfigError(label + "请逐项填写纯数字群号。")
                    if entry not in clean:
                        clean.append(entry)
                value = clean
            if "options" in item and value not in item["options"]:
                raise ConfigError(label + "请选择列表中的有效选项。")
            if (group, key) in RANGES:
                low, high = RANGES[group, key]
                if not low <= value <= high:
                    raise ConfigError(f"{label}应在 {low}–{high} 之间。")
            result[group][key] = value
    fingerprint = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return Settings(result, fingerprint)
