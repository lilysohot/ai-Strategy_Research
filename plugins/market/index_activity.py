"""Deterministic index-activity calculations for the market tool surface."""

from __future__ import annotations

import itertools
from decimal import Decimal, InvalidOperation
from typing import Any


def _decimal(value: Any) -> Decimal | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _number(value: Decimal) -> int | float:
    """Return JSON-friendly numbers without introducing binary noise."""
    if value == value.to_integral_value():
        return int(value)
    return float(value)


def _mean(values: list[Decimal]) -> Decimal:
    return sum(values, Decimal(0)) / Decimal(len(values))


def _stddev(values: list[Decimal]) -> Decimal:
    mean = _mean(values)
    variance = sum((value - mean) ** 2 for value in values) / Decimal(len(values) - 1)
    return variance.sqrt()


def _valid_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    valid: list[dict[str, Any]] = []
    for row in rows:
        if row.get("bar_status") not in {None, "closed"}:
            continue
        date = row.get("trade_date")
        close = _decimal(row.get("close_price"))
        high = _decimal(row.get("high_price"))
        low = _decimal(row.get("low_price"))
        volume = _decimal(row.get("volume"))
        if not date or close is None or high is None or low is None or volume is None:
            continue
        if high < low or close <= 0 or volume < 0:
            continue
        valid.append(
            {
                "trade_date": str(date),
                "close_price": close,
                "high_price": high,
                "low_price": low,
                "volume": volume,
            }
        )
    return sorted(valid, key=lambda row: row["trade_date"])


def _trend_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    first, last = rows[0], rows[-1]
    first_close = first["close_price"]
    last_close = last["close_price"]
    change = (last_close / first_close - 1) * 100
    recent = rows[-min(5, len(rows)) :]
    recent_change = (recent[-1]["close_price"] / recent[0]["close_price"] - 1) * 100
    up_days = sum(
        row["close_price"] > previous["close_price"]
        for previous, row in itertools.pairwise(rows)
    )
    down_days = sum(
        row["close_price"] < previous["close_price"]
        for previous, row in itertools.pairwise(rows)
    )
    peak = rows[0]
    max_drawdown = Decimal(0)
    drawdown_date = peak["trade_date"]
    for row in rows:
        if row["close_price"] > peak["close_price"]:
            peak = row
        drawdown = row["close_price"] / peak["close_price"] - 1
        if drawdown < max_drawdown:
            max_drawdown = drawdown
            drawdown_date = row["trade_date"]
    return {
        "first_closed_trade_date": first["trade_date"],
        "latest_closed_trade_date": last["trade_date"],
        "first_close": _number(first_close),
        "last_close": _number(last_close),
        "window_change_pct": _number(change),
        "recent_change_pct": _number(recent_change),
        "up_days": up_days,
        "down_days": down_days,
        "flat_days": max(0, len(rows) - 1 - up_days - down_days),
        "max_drawdown_pct": _number(max_drawdown * 100),
        "max_drawdown_trade_date": drawdown_date,
    }


def _dimension(
    *,
    name: str,
    current: Decimal,
    baseline: list[Decimal],
    direction: str,
) -> dict[str, Any]:
    mean = _mean(baseline)
    if name in {"intraday_range", "volume"} and mean <= 0:
        return {
            "dimension": name,
            "status": "not_computable",
            "reason": "baseline_mean_non_positive",
        }
    deviation = _stddev(baseline)
    result: dict[str, Any] = {
        "dimension": name,
        "status": "calculated",
        "current": _number(current),
        "baseline_mean": _number(mean),
        "baseline_stddev": _number(deviation),
    }
    if name == "volume":
        ratio = current / mean
        result["ratio"] = _number(ratio)
        result["event"] = ratio >= Decimal("2") or ratio <= Decimal("0.5")
        result["rule"] = "volume_ratio>=2 or <=0.5"
    elif deviation == 0:
        result["event"] = False
        result["rule"] = "stddev_zero_no_outlier"
    elif direction == "two_sided":
        z = (current - mean) / deviation
        result["z_score"] = _number(z)
        result["event"] = abs(z) >= Decimal("2")
        result["rule"] = "abs(z_score)>=2"
    else:
        z = (current - mean) / deviation
        result["z_score"] = _number(z)
        result["event"] = z >= Decimal("2")
        result["rule"] = "z_score>=2"
    return result


def analyze_index_activity(
    rows: list[dict[str, Any]],
    *,
    window_days: int,
    recent_days: int,
    baseline_days: int,
) -> dict[str, Any]:
    """Calculate a compact, auditable activity result from closed daily bars."""
    valid = _valid_rows(rows)
    required = max(window_days, recent_days + baseline_days + 1)
    if len(valid) < required:
        return {
            "ok": True,
            "status": "not_computable",
            "reason": "insufficient_closed_observations",
            "required_observations": required,
            "available_observations": len(valid),
            "window_days": window_days,
            "recent_days": recent_days,
            "baseline_days": baseline_days,
            "trend_summary": _trend_summary(valid) if len(valid) >= 2 else None,
        }

    selected = valid[-window_days:]
    recent_start = len(selected) - recent_days
    event_days: list[dict[str, Any]] = []
    uncomputable: list[dict[str, Any]] = []
    for index in range(recent_start, len(selected)):
        row = selected[index]
        previous = selected[index - 1]
        baseline_rows = selected[index - baseline_days : index]
        close_values = [
            selected[pos]["close_price"] / selected[pos - 1]["close_price"] - 1
            for pos in range(index - baseline_days, index)
        ]
        range_values = [
            (selected[pos]["high_price"] - selected[pos]["low_price"])
            / selected[pos - 1]["close_price"]
            for pos in range(index - baseline_days, index)
        ]
        volume_values = [item["volume"] for item in baseline_rows]
        close_return = row["close_price"] / previous["close_price"] - 1
        intraday_range = (row["high_price"] - row["low_price"]) / previous["close_price"]
        dimensions = [
            _dimension(
                name="close_return",
                current=close_return,
                baseline=close_values,
                direction="two_sided",
            ),
            _dimension(
                name="intraday_range",
                current=intraday_range,
                baseline=range_values,
                direction="one_sided",
            ),
            _dimension(
                name="volume",
                current=row["volume"],
                baseline=volume_values,
                direction="one_sided",
            ),
        ]
        bad = [item for item in dimensions if item["status"] != "calculated"]
        if bad:
            uncomputable.extend(
                {"trade_date": row["trade_date"], **item} for item in bad
            )
        if any(item.get("event") is True for item in dimensions):
            event_days.append(
                {
                    "trade_date": row["trade_date"],
                    "previous_close": _number(previous["close_price"]),
                    "close_price": _number(row["close_price"]),
                    "close_return": _number(close_return),
                    "high_price": _number(row["high_price"]),
                    "low_price": _number(row["low_price"]),
                    "intraday_range": _number(intraday_range),
                    "volume": _number(row["volume"]),
                    "dimensions": [item for item in dimensions if item.get("event") is True],
                }
            )

    result: dict[str, Any] = {
        "ok": True,
        "status": "events" if event_days else "no_event",
        "window_days": window_days,
        "recent_days": recent_days,
        "baseline_days": baseline_days,
        "observations": len(selected),
        "trend_summary": _trend_summary(selected),
        "rules": {
            "close_return": "abs(z_score)>=2",
            "intraday_range": "z_score>=2",
            "volume": "volume_ratio>=2 or <=0.5",
            "baseline": f"前{baseline_days}个已收盘日，最近{recent_days}日逐日比较",
        },
    }
    if uncomputable:
        result["status"] = "not_computable"
        result["reason"] = "non_positive_baseline_or_invalid_dimension"
        result["uncomputable_dimensions"] = uncomputable
    elif event_days:
        result["event_count"] = len(event_days)
        result["event_days"] = event_days
    return result
