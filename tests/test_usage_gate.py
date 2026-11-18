"""usage_gate: parsing (legacy, limits list, null five_hour), sources, cache TTL, gate decision."""

import json
import sys

import pytest

from harnesses.usage_gate.usage_reader import (
    CachedReader,
    JsonSource,
    Usage,
    decide,
    parse_any,
    parse_claude,
)

LEGACY = {
    "five_hour": {"utilization": 42.0, "resets_at": "2026-11-18T20:00:00+00:00"},
    "seven_day": {"utilization": 63.0, "resets_at": "2026-11-21T08:00:00+00:00"},
}

# Shape seen from 2026-10-31: five_hour null, `limits` list is the source of truth.
LIMITS_NULL_5H = {
    "five_hour": None,
    "seven_day": {"utilization": 10.0, "resets_at": "old"},
    "limits": [
        {"kind": "weekly_scoped", "percent": 97, "resets_at": "s",  # no group: must NOT be read as 5h
         "scope": {"model": {"display_name": "Sonnet"}}},
        {"kind": "weekly_all", "group": "weekly", "percent": 71, "resets_at": "2026-11-21T08:00:00+00:00"},
        {"kind": "session", "group": "session", "percent": 93, "resets_at": "2026-11-18T19:00:00+00:00"},
    ],
    "extra_usage": {"is_enabled": False},
}

# Weekly only: no session window reported at all.
LIMITS_NO_5H = {"five_hour": None, "limits": [{"kind": "weekly_all", "group": "weekly", "percent": 55}]}


def test_parse_legacy():
    u = parse_claude(LEGACY)
    assert (u.five_hour_pct, u.seven_day_pct) == (42.0, 63.0)
    assert u.five_hour_resets.startswith("2026-11-18")


def test_parse_limits_list_wins_over_null_and_stale_legacy():
    u = parse_claude(LIMITS_NULL_5H)
    assert u.five_hour_pct == 93
    assert u.seven_day_pct == 71  # limits beats the stale legacy seven_day=10
    assert u.five_hour_resets.startswith("2026-11-18T19")


def test_weekly_scoped_without_group_is_not_5h():
    u = parse_claude({"limits": [{"kind": "weekly_scoped", "percent": 99}]})
    assert u.five_hour_pct is None


def test_parse_no_5h_window():
    u = parse_claude(LIMITS_NO_5H)
    assert u.five_hour_pct is None and u.seven_day_pct == 55
    assert u.windows() == [("7d", 55)]


def test_parse_all_null():
    assert parse_claude({"five_hour": None, "seven_day": None}).windows() == []


def test_parse_any_normalized_shape():
    u = parse_any({"five_hour_pct": "12.5", "seven_day_pct": None})
    assert u.five_hour_pct == 12.5 and u.seven_day_pct is None


@pytest.mark.parametrize(
    "usage,ok,needle",
    [
        (Usage(five_hour_pct=50, seven_day_pct=60), True, "ok"),
        (Usage(five_hour_pct=93, seven_day_pct=60, five_hour_resets="19:00"), False, "5h usage 93%"),
        (Usage(five_hour_pct=None, seven_day_pct=90), False, "7d usage 90%"),  # threshold inclusive
        (Usage(five_hour_pct=95, seven_day_pct=97), False, "7d usage 97%"),  # report the worst
    ],
)
def test_decide(usage, ok, needle):
    got_ok, reason = decide(usage, 90)
    assert got_ok is ok and needle in reason


def test_decide_unknown_fail_open_and_closed():
    assert decide(None, 90, fail_open=True)[0] is True
    assert decide(None, 90, fail_open=False)[0] is False
    assert decide(Usage(), 90, fail_open=False)[0] is False


def test_file_source_claude_payload(tmp_path):
    f = tmp_path / "usage.json"
    f.write_text("some log line\n" + json.dumps(LIMITS_NULL_5H) + "\ntrailer")
    u = JsonSource(file=f).read()
    assert u.five_hour_pct == 93 and u.source.startswith("file:")


def test_command_source(tmp_path):
    script = tmp_path / "other_cli_usage.py"
    script.write_text('import json; print(json.dumps({"five_hour_pct": 12, "seven_day_pct": 34}))')
    u = JsonSource(command=f"{sys.executable} {script}").read()
    assert (u.five_hour_pct, u.seven_day_pct) == (12, 34)


def test_command_source_failure(tmp_path):
    with pytest.raises(RuntimeError):
        JsonSource(command=f"{sys.executable} -c 'import sys; sys.exit(3)'").read()


def test_json_source_needs_exactly_one():
    with pytest.raises(ValueError):
        JsonSource()
    with pytest.raises(ValueError):
        JsonSource(command="x", file="y")


class FakeSource:
    name = "fake"

    def __init__(self, values):
        self.values, self.calls = list(values), 0

    def read(self):
        self.calls += 1
        v = self.values.pop(0)
        if isinstance(v, Exception):
            raise v
        return Usage(five_hour_pct=v, seven_day_pct=v, source=self.name)


def test_cache_ttl_and_stale_fallback(tmp_path):
    now = [1000.0]
    src = FakeSource([40, RuntimeError("429"), 80])
    r = CachedReader(src, tmp_path / "state" / "usage_cache.json", ttl_s=600, clock=lambda: now[0])

    assert r.read().five_hour_pct == 40 and src.calls == 1
    now[0] += 300
    assert r.read().five_hour_pct == 40 and src.calls == 1  # within TTL: cached

    now[0] += 400  # expired; fetch fails -> last good value, marked stale
    u = r.read()
    assert u.five_hour_pct == 40 and u.stale and src.calls == 2
    assert "(stale)" in decide(u, 90)[1]

    u = r.read()  # next call retries, succeeds
    assert u.five_hour_pct == 80 and not u.stale and src.calls == 3


def test_cache_no_prior_value_and_fetch_fails(tmp_path):
    r = CachedReader(FakeSource([RuntimeError("down")]), tmp_path / "c.json", ttl_s=60)
    assert r.read() is None


def test_refresh_bypasses_ttl(tmp_path):
    src = FakeSource([10, 20])
    r = CachedReader(src, tmp_path / "c.json", ttl_s=10_000)
    r.read()
    assert r.read(refresh=True).five_hour_pct == 20
