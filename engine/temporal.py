"""
Pure, dependency-free temporal reasoning helpers.

Ported from services/scene_monitor.py's _build_numeric_window /
_age_seconds, which were correct but tangled up with a Firestore-poll
driven scene builder. Here they take an explicit history list instead
of reaching into a module-level dict, so they can run per (chat_id,
entity_id) against the engine's in-memory HISTORIAL and be unit
tested without any live Home Assistant or Firestore connection.

Nothing here decides what a value "means" (safe/unsafe/high/low) -
it only describes how a value has behaved over time (state age,
delta, rate of change, min/max/mean over a window). That
interpretation stays with the LLM reasoning layer and trusted
policies, never here.
"""

from datetime import datetime, timezone

TEMPORAL_WINDOWS_SECONDS = {
    "5m": 5 * 60,
    "10m": 10 * 60,
    "15m": 15 * 60,
    "30m": 30 * 60,
}


def parse_datetime_utc(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def age_seconds(timestamp, now):
    parsed = parse_datetime_utc(timestamp)
    if parsed is None:
        return None
    return max(0.0, (now - parsed).total_seconds())


def _numeric(value):
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def build_numeric_window(samples, now_ts, window_seconds):
    """
    samples: list of {"timestamp": <epoch seconds>, "value": <raw>},
    any order. Returns None when there isn't enough data in the
    window to say anything meaningful (fewer than 2 numeric samples).
    """
    if len(samples) < 2:
        return None

    start_limit = now_ts - window_seconds
    candidates = sorted((s for s in samples if s["timestamp"] >= start_limit), key=lambda s: s["timestamp"])
    if len(candidates) < 2:
        return None

    first, last = candidates[0], candidates[-1]
    first_value = _numeric(first.get("value"))
    last_value = _numeric(last.get("value"))
    if first_value is None or last_value is None:
        return None

    elapsed_seconds = last["timestamp"] - first["timestamp"]
    if elapsed_seconds <= 0:
        return None

    values = [v for v in (_numeric(sample.get("value")) for sample in candidates) if v is not None]
    if len(values) < 2:
        return None

    delta = last_value - first_value
    elapsed_minutes = elapsed_seconds / 60.0

    return {
        "sample_count": len(values),
        "elapsed_seconds": round(elapsed_seconds, 1),
        "start_value": first_value,
        "current_value": last_value,
        "delta": round(delta, 4),
        "rate_per_minute": round(delta / elapsed_minutes, 4),
        "minimum": min(values),
        "maximum": max(values),
        "mean": round(sum(values) / len(values), 4),
    }


def compute_temporal_context(history, *, last_changed, value, value_type, now=None):
    """
    history must already include the current sample - the caller
    appends to the rolling deque before calling this.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    now_ts = now.timestamp()

    temporal = {
        "observed_at": now.isoformat(),
        "last_changed": last_changed,
        "state_age_seconds": None,
        "state_age_minutes": None,
        "history_sample_count": len(history),
        "numeric_windows": {},
    }

    state_age = age_seconds(last_changed, now)
    if state_age is not None:
        temporal["state_age_seconds"] = round(state_age, 1)
        temporal["state_age_minutes"] = round(state_age / 60.0, 2)

    if value is None or value_type != "numeric":
        return temporal

    for label, seconds in TEMPORAL_WINDOWS_SECONDS.items():
        window = build_numeric_window(history, now_ts, seconds)
        if window is not None:
            temporal["numeric_windows"][label] = window

    return temporal
