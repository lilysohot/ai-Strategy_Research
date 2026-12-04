"""Compact, deterministic recent-activity analysis for a market index."""

from __future__ import annotations

import json
import time
from typing import Any, Literal

from frontier_agent.core.tool import tool
from plugins.market.evidence import record_market_result
from plugins.market.factory import build_service, resolve_or_error, unavailability
from plugins.market.failure import translate
from plugins.market.index_activity import analyze_index_activity
from plugins.market.ports import MarketUnavailable
from plugins.market.temporal import annotate_history

MAX_DAYS = 90
DEFAULT_WINDOW_DAYS = 30
DEFAULT_RECENT_DAYS = 5
DEFAULT_BASELINE_DAYS = 20
_DAY_MS = 24 * 60 * 60 * 1000


def _valid_int(value: Any, default: int, *, minimum: int, maximum: int | None = None) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        return default
    return min(value, maximum) if maximum is not None else value


@tool
async def market_index_activity(
    query: str,
    window_days: int = DEFAULT_WINDOW_DAYS,
    recent_days: int = DEFAULT_RECENT_DAYS,
    baseline_days: int = DEFAULT_BASELINE_DAYS,
    adjust: Literal["none", "forward", "backward"] = "none",
) -> str:
    """判断指数近期是否存在可计算的异常活动，并返回紧凑事实。

    该工具只做确定性计算，不给出投资建议。它会排除未收盘日线，使用前一段
    已收盘日作为基线，检查收盘价异常、日内振幅异常和成交量异常。无异常时
    只返回判定与趋势摘要；有异常时才附上异常日及其必要证据；数据不足或基线
    不可用时返回 ``not_computable``，不会把它误报成“无异动”。

    Args:
        query: 指数名称、代码或 thscode，例如“上证指数”或“000001.SH”。
        window_days: 取最近多少个已收盘交易日参与分析，最大 90；工具会自动多取自然日
            以覆盖周末与节假日。
        recent_days: 用于判定的最近已收盘日数量。
        baseline_days: 异常基线的已收盘日数量。
        adjust: 复权方式；指数通常使用 ``none``。
    """
    if not isinstance(query, str) or not query.strip():
        return json.dumps(
            {"ok": False, "status": "not_computable", "reason": "query 必须是非空字符串"},
            ensure_ascii=False,
        )
    window_days = _valid_int(window_days, DEFAULT_WINDOW_DAYS, minimum=1, maximum=MAX_DAYS)
    requested_window_days = window_days
    recent_days = _valid_int(recent_days, DEFAULT_RECENT_DAYS, minimum=1)
    baseline_days = _valid_int(baseline_days, DEFAULT_BASELINE_DAYS, minimum=2)
    minimum_window = recent_days + baseline_days + 1
    if window_days < minimum_window:
        window_days = minimum_window
    if window_days > MAX_DAYS:
        return json.dumps(
            {
                "ok": True,
                "status": "not_computable",
                "reason": "requested_recent_and_baseline_days_exceed_window_limit",
                "max_window_days": MAX_DAYS,
                "recent_days": recent_days,
                "baseline_days": baseline_days,
            },
            ensure_ascii=False,
        )

    denied = unavailability()
    if denied is not None:
        denied = {**denied, "status": "not_computable"}
        return json.dumps(denied, ensure_ascii=False)
    service = build_service()
    if service is None:
        return json.dumps(
            {"ok": False, "status": "not_computable", "reason": "market 服务不可用"},
            ensure_ascii=False,
        )
    thscode, error = resolve_or_error(service, query)
    if error is not None:
        return json.dumps({**error, "status": "not_computable"}, ensure_ascii=False)

    end_ms = int(time.time() * 1000)
    # ``window_days`` is an observation count, while the market adapter accepts
    # calendar timestamps.  Fetch extra calendar days so a 30-session request
    # does not become a false ``not_computable`` after weekends/holidays.
    fetch_days = min(
        MAX_DAYS,
        max(window_days * 2, window_days + recent_days + baseline_days + 5),
    )
    start_ms = end_ms - fetch_days * _DAY_MS
    try:
        raw = service.history(str(thscode), start_ms=start_ms, end_ms=end_ms, adjust=adjust)
    except MarketUnavailable as exc:
        return json.dumps(
            {**translate(exc, tool="market_index_activity"), "status": "not_computable"},
            ensure_ascii=False,
        )
    annotated = annotate_history(raw, str(thscode), end_ms)
    result = analyze_index_activity(
        list(annotated.get("items", [])),
        window_days=window_days,
        recent_days=recent_days,
        baseline_days=baseline_days,
    )
    payload: dict[str, Any] = {
        **result,
        "tool": "market_index_activity",
        "computed_by": "market_index_activity@v1",
        "producer": "deterministic_tool",
        "query": query,
        "thscode": str(thscode),
        "window_start_ms": start_ms,
        "window_end_ms": end_ms,
        "fetch_calendar_days": fetch_days,
        "retrieved_at": annotated.get("retrieved_at"),
        "latest_closed_trade_date": annotated.get("latest_closed_trade_date"),
        "raw_count": annotated.get("raw_count", 0),
        "closed_count": annotated.get("count", 0),
        "adjust": adjust,
        "provisional_excluded": len(annotated.get("provisional_items", [])),
        "note": "仅使用已收盘日线；盘中临时柱不参与异常判定。",
    }
    if requested_window_days != window_days:
        payload["requested_window_days"] = requested_window_days
        payload["window_adjustment"] = "为满足基线与最近日判定，自动补足至少一个前置收盘日"
    return json.dumps(record_market_result("market_index_activity", payload), ensure_ascii=False)
