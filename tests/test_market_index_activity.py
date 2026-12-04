from __future__ import annotations

import json

import pytest

from plugins.market.index_activity import analyze_index_activity


def _rows(count: int = 26, *, spike_volume: bool = False) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for index in range(count):
        rows.append(
            {
                "trade_date": f"2026-10-{index + 1:02d}",
                "bar_status": "closed",
                "close_price": 3000,
                "high_price": 3010,
                "low_price": 2990,
                "volume": 100 if not (spike_volume and index >= count - 2) else 300,
            }
        )
    return rows


def test_no_event_result_is_compact_and_contains_trend_only() -> None:
    result = analyze_index_activity(
        _rows(), window_days=26, recent_days=5, baseline_days=20
    )

    assert result["status"] == "no_event"
    assert "event_days" not in result
    assert result["trend_summary"]["latest_closed_trade_date"] == "2026-10-26"
    assert result["observations"] == 26


def test_volume_spike_returns_only_event_day_evidence() -> None:
    result = analyze_index_activity(
        _rows(spike_volume=True), window_days=26, recent_days=5, baseline_days=20
    )

    assert result["status"] == "events"
    assert result["event_count"] == 2
    assert [row["trade_date"] for row in result["event_days"]] == [
        "2026-10-25",
        "2026-10-26",
    ]
    assert result["event_days"][0]["dimensions"][0]["dimension"] == "volume"


def test_insufficient_history_is_not_reported_as_no_event() -> None:
    result = analyze_index_activity(
        _rows(10), window_days=30, recent_days=5, baseline_days=20
    )

    assert result["status"] == "not_computable"
    assert result["reason"] == "insufficient_closed_observations"
    assert result["available_observations"] == 10


@pytest.mark.asyncio
async def test_tool_wraps_result_with_closed_data_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    module = __import__("plugins.tools.market_index_activity", fromlist=["market_index_activity"])

    class FakeService:
        def history(self, thscode: str, **_: object) -> dict[str, object]:
            return {"ok": True, "thscode": thscode, "items": []}

    rows = _rows()
    monkeypatch.setattr(module, "unavailability", lambda: None)
    monkeypatch.setattr(module, "build_service", lambda: FakeService())
    monkeypatch.setattr(module, "resolve_or_error", lambda service, query: ("000001.SH", None))
    monkeypatch.setattr(module, "annotate_history", lambda result, thscode, now_ms: {
        "items": rows,
        "provisional_items": [],
        "raw_count": len(rows),
        "count": len(rows),
        "latest_closed_trade_date": rows[-1]["trade_date"],
        "retrieved_at": "2026-12-03T10:00:00+08:00",
    })
    monkeypatch.setattr(module.time, "time", lambda: 1796263200)

    payload = json.loads(
        await module.market_index_activity.func("上证指数", window_days=25)
    )

    assert payload["ok"] is True
    assert payload["status"] == "no_event"
    assert payload["thscode"] == "000001.SH"
    assert payload["provisional_excluded"] == 0
    assert "event_days" not in payload
