"""Normalize synthetic quota samples into the window shape of contract v3."""

from datetime import UTC, datetime


def spent(raw):
    for key, scale, left in (
        ("utilization", 1, False),
        ("usedPercent", 100, False),
        ("remaining", 1, True),
        ("remainingPercent", 100, True),
    ):
        value = raw.get(key)
        if type(value) in (int, float) and 0 <= value <= scale:
            return (scale - value if left else value) / scale
    return None


def utc(seconds):
    if type(seconds) in (int, float):
        try:
            return datetime.fromtimestamp(seconds, UTC).isoformat().replace("+00:00", "Z")
        except (OverflowError, ValueError, OSError):
            pass
    return None


def windows(agent, data):
    found = {}

    def add(group_id, group, name, raw):
        if isinstance(raw, dict) and isinstance(name, str) and name:
            found[group_id, name] = dict(
                group_id=group_id, group=group, window=name, used=spent(raw), resets_at=utc(raw.get("resetsAt"))
            )

    if agent == "claude":
        items = data.get("unifiedWindows") or {}
        if not items and data.get("rateLimitType"):
            items = {data["rateLimitType"]: data}
        for name, raw in items.items():
            add("default", None, name, raw)
    elif agent == "codex":
        groups = data.get("rateLimitsByLimitId") or {}
        if not groups and isinstance(data.get("rateLimits"), dict):
            single = data["rateLimits"]
            groups = {single.get("limitId") or "default": single}
        for group_id, group in groups.items():
            if not isinstance(group, dict):
                continue
            for slot in ("primary", "secondary"):
                raw = group.get(slot)
                if isinstance(raw, dict):
                    minutes = raw.get("windowDurationMins")
                    name = {300: "five_hour", 10080: "seven_day"}.get(minutes, slot)
                    add(group_id, group.get("limitName"), name, raw)
    return list(found.values()) or None
