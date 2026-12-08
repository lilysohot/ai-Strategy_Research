"""统一业务写入服务（DATA-03 / PR-BIZ-02/04）。

表单、聊天命令和 JSON/multipart 提交共用这一层；它是归属、真实输入准入、版本、
幂等和审计的强制方。契约见 docs/legacy/web/design/web-business-data-contract.md。

三条不可协商的规则：

1. **owner 由调用方（认证）传入**，请求体里的 ``user_id`` 一律拒绝——模型与客户端
   都不能指定他人的身份（PR-BIZ-04）。
2. **假设、估计和疑问中的候选值不是有效输入**。它们不写入有效字段，也不触发依赖
   这些字段的计算；用户明确提供的值才落库（PR-BIZ-02、§3.4）。
3. **版本只追加**：每次修改写一个新的 ``revision`` 行；``expected_revision`` 与当前
   版本不一致时返回冲突和当前值，绝不静默覆盖。

本模块的函数**不自行 commit**：它们假设调用方持有事务（见 :func:`business_transaction`），
这样“业务变更 + 版本 + 审计 + 幂等记录”要么一起生效，要么一起消失（DATA-06 的前提）。
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from plugins.investment_requirements import missing_facts
from server import capital_accounting, store

# ——— 契约常量 ——————————————————————————————————————————————————————————

#: 十进制文本：不接受科学计数法、千分位、前导 +、NaN/Infinity（契约 §1.1）。
DECIMAL_TEXT = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?$")

#: 幂等结果与操作记录的保留期；清理只影响“还能查多久”，不影响已发生的事实。
IDEMPOTENCY_TTL = timedelta(hours=24)

#: 请求体中出现的这些键一律拒绝：所有者只能来自认证上下文。
FORBIDDEN_OWNER_KEYS = frozenset({"user_id", "owner_id", "owner"})

#: 用户资料写入只接受“用户明确提供”；外部观测不得冒充用户事实。
EFFECTIVE_STATUSES = frozenset({"user_provided"})
PENDING_STATUSES = frozenset({"draft_pending", "pending_clarification", "absent"})

#: 假设 / 估计 / 疑问候选：一律拒绝写入有效字段（AC-02、AC-25、AC-28）。
REJECTED_STATUSES: dict[str, str] = {
    "assumed": "假设值不能作为真实资料，请填写实际值",
    "estimated": "估计值不能作为真实资料，请填写实际值",
    "questioned": "疑问中的候选值需要先明确，不能先写入再追问",
}

ACCOUNT_FIELDS = frozenset(
    {"total_capital", "available_capital", "capital_basis", "currency", "as_of"}
)
PLAN_FIELDS = frozenset(
    {
        "symbol",
        "market",
        "asset_type",
        "direction",
        #: plan_price/plan_price_low/plan_price_high 于 2026-10-08 取消：提交即 unknown_field_rejected。
        "target_price",
        #: 本标的规划资金（≤ 所属账户可用资金）。
        "allocated_capital",
        "risk_budget_value",
        "risk_budget_unit",
        "position_limit_value",
        "position_limit_unit",
        "time_window",
        "invalidation",
        "profit_loss_ratio",
        "profit_loss_ratio_definition",
        #: 期望盈利：数值与单位必须成对。
        "target_profit_value",
        "target_profit_unit",
        "currency",
        "as_of",
    }
)
TRADE_FIELDS = frozenset(
    {"symbol", "market", "side", "quantity", "price", "currency", "fees", "traded_at"}
)
#: 规划资金（会话 1:1）：只保存资金分配，不保存任何价格。
CAPITAL_PLAN_FIELDS = frozenset({"allocated_capital", "currency", "as_of"})
#: 买卖计划（规划资金 1:N）= 实际买卖价格：每笔买入/卖出一条。
BUY_SELL_PLAN_FIELDS = frozenset(
    {"symbol", "market", "asset_type", "side", "price", "quantity", "fees", "traded_at", "currency"}
)

#: 需要十进制校验并按精确数值存储的字段。
NUMERIC_FIELDS = frozenset(
    {
        "total_capital",
        "available_capital",
        "target_price",
        "allocated_capital",
        "risk_budget_value",
        "position_limit_value",
        "profit_loss_ratio",
        "target_profit_value",
        "quantity",
        "price",
        "fees",
    }
)
#: 时间字段：业务时点与成交时间，统一 UTC 存储（契约 §1.3）。
DATETIME_FIELDS = frozenset({"as_of", "traded_at"})

#: 数值必须带单位，否则 2% 与 2 无法区分（契约 §1.1）。
UNIT_REQUIRED_FIELDS = frozenset(
    {"risk_budget_value", "position_limit_value", "target_profit_value"}
)
UNIT_BY_FIELD = {
    "risk_budget_value": "risk_budget_unit",
    "position_limit_value": "position_limit_unit",
    "target_profit_value": "target_profit_unit",
}

GROUP_FIELDS: dict[str, frozenset[str]] = {
    "account": ACCOUNT_FIELDS,
    "plan": PLAN_FIELDS,
    "trade": TRADE_FIELDS,
    "capital_plan": CAPITAL_PLAN_FIELDS,
    "buy_sell_plan": BUY_SELL_PLAN_FIELDS,
}

_ACCOUNT_VALUE_COLUMNS = (
    "total_capital",
    "available_capital",
    "capital_basis",
    "currency",
    "as_of",
)
_PLAN_VALUE_COLUMNS = (
    "symbol",
    "market",
    "asset_type",
    "direction",
    "target_price",
    "allocated_capital",
    "risk_budget_value",
    "risk_budget_unit",
    "position_limit_value",
    "position_limit_unit",
    "time_window",
    "invalidation",
    "profit_loss_ratio",
    "profit_loss_ratio_definition",
    "target_profit_value",
    "target_profit_unit",
    "currency",
    "as_of",
)
_TRADE_COLUMNS = ("symbol", "market", "side", "quantity", "price", "currency", "fees", "traded_at")
_CAPITAL_PLAN_VALUE_COLUMNS = ("allocated_capital", "currency", "as_of")
_BUY_SELL_PLAN_VALUE_COLUMNS = (
    "symbol",
    "market",
    "asset_type",
    "side",
    "price",
    "quantity",
    "fees",
    "traded_at",
    "currency",
)

#: 供快照/解析器复用的版本值列名（见 :mod:`server.investment_snapshot`）。
ACCOUNT_VALUE_COLUMNS = _ACCOUNT_VALUE_COLUMNS
PLAN_VALUE_COLUMNS = _PLAN_VALUE_COLUMNS
CAPITAL_PLAN_VALUE_COLUMNS = _CAPITAL_PLAN_VALUE_COLUMNS
BUY_SELL_PLAN_VALUE_COLUMNS = _BUY_SELL_PLAN_VALUE_COLUMNS


# ——— 错误模型 ——————————————————————————————————————————————————————————


class BusinessError(Exception):
    """业务错误基类；``to_payload`` 即契约 §2 的错误信封。"""

    code = "validation_error"
    http_status = 400
    retryable = False
    remedy = "fix_fields"

    def __init__(
        self,
        message: str,
        *,
        fields: dict[str, str] | None = None,
        current: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.fields = fields or {}
        self.current = current or {}

    def to_payload(self) -> dict[str, Any]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "fields": self.fields,
                "current": self.current,
                "retryable": self.retryable,
                "remedy": self.remedy,
            }
        }


class ValidationError(BusinessError):
    code = "validation_error"


class UnknownFieldError(BusinessError):
    code = "unknown_field_rejected"
    remedy = "fix_fields"


class OwnerNotSettableError(BusinessError):
    code = "unknown_field_rejected"
    remedy = "fix_fields"


class PurposeRequirementError(BusinessError):
    """用途必需的真实字段缺失或尚未明确。"""

    code = "purpose_requirement_unmet"
    remedy = "clarify_value"


class AssumptionRejectedError(BusinessError):
    """假设 / 估计 / 疑问候选值：不写入有效字段，也不执行依赖计算。"""

    code = "assumption_rejected"
    remedy = "clarify_value"


class RevisionConflictError(BusinessError):
    """expected_revision 与当前版本不一致：返回当前版本，不静默覆盖。"""

    code = "revision_conflict"
    http_status = 409
    retryable = True
    remedy = "reload_and_resubmit"


class IdempotencyReuseError(BusinessError):
    code = "idempotency_key_reuse"
    http_status = 409
    remedy = "fix_fields"


class OperationPendingError(BusinessError):
    """同一幂等键的上一次写入还在进行：先查询，不盲目重发。"""

    code = "operation_pending"
    http_status = 409
    retryable = True
    remedy = "wait"


class ObjectArchivedError(BusinessError):
    code = "archived"
    http_status = 409
    remedy = "reload_and_resubmit"


class NotFoundOrForbiddenError(BusinessError):
    """不存在与无权一律同一结果，不泄漏差异（契约 §1.4）。"""

    code = "not_found"
    http_status = 404
    remedy = "contact_support"


class SnapshotAbsentError(BusinessError):
    """Run 没有业务快照（旧的非业务 Run）：明确报缺，不用当前资料回填。"""

    code = "snapshot_absent"
    http_status = 404
    remedy = "contact_support"


class QueueFullError(BusinessError):
    """同一研究的待执行队列已达上限：拒绝新建，先消化已有任务（DATA-06）。"""

    code = "quota_exceeded"
    http_status = 429
    retryable = True
    remedy = "wait"


class RequestAlreadyAnsweredError(BusinessError):
    code = "request_already_answered"
    http_status = 409
    remedy = "reload_and_resubmit"


class RequestCancelledError(BusinessError):
    code = "request_cancelled"
    http_status = 409
    remedy = "reload_and_resubmit"


class RequestExpiredError(BusinessError):
    code = "request_expired"
    http_status = 409
    remedy = "reload_and_resubmit"


class RuleCancelledError(BusinessError):
    """监控规则已取消（终态）：不可再编辑、暂停或恢复（DATA-09）。"""

    code = "rule_cancelled"
    http_status = 409
    remedy = "reload_and_resubmit"


# ——— 输入准入 ——————————————————————————————————————————————————————————


@dataclass(frozen=True)
class AdmittedValue:
    value: Decimal | str | datetime | None
    currency: str | None = None
    unit: str | None = None
    as_of: datetime | None = None
    status: str = "user_provided"


@dataclass(frozen=True)
class AdmissionResult:
    values: dict[str, AdmittedValue]
    #: 用户主动保存但字段缺失的项（field → 说明）。它们不进入有效字段。
    incomplete: dict[str, str]


def _normalise_spec(field: str, spec: Any) -> dict[str, Any]:
    if isinstance(spec, dict):
        unknown = set(spec) - {"value", "currency", "unit", "as_of", "status"}
        if unknown:
            raise UnknownFieldError(
                "字段声明包含未知键", fields={field: f"未知键：{', '.join(sorted(unknown))}"}
            )
        return spec
    if spec is None or isinstance(spec, str | int | float):
        return {"value": spec}
    raise ValidationError("字段声明格式无法识别", fields={field: "需要字符串或 {value,...} 对象"})


def _parse_datetime(field: str, raw: str) -> datetime:
    """时间统一按 UTC 解析；没有时区标记的输入按 UTC 处理并明确记录。"""
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError(
            "时间格式不正确", fields={field: "请使用 ISO 8601，例如 2026-10-02T00:00:00Z"}
        ) from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def admit_group(group: str, declared: dict[str, Any] | None) -> AdmissionResult:
    """按契约校验一组字段：未知字段、假设/估计值、十进制格式与单位。"""
    allowed = GROUP_FIELDS.get(group)
    if allowed is None:
        raise UnknownFieldError(f"未知字段组：{group}")

    declared = declared or {}
    # 所有者键先判：它是“不允许客户端设定”，而不是“字段不存在”。
    for name in FORBIDDEN_OWNER_KEYS:
        if name in declared:
            raise OwnerNotSettableError(
                "所有者由服务端绑定，不接受请求体指定", fields={name: "该字段不可由客户端设置"}
            )
    unknown = sorted(set(declared) - allowed)
    if unknown:
        raise UnknownFieldError(
            "业务结构包含未知字段", fields={name: "该字段不属于本对象的契约" for name in unknown}
        )

    values: dict[str, AdmittedValue] = {}
    incomplete: dict[str, str] = {}

    for name in sorted(declared):
        if name in FORBIDDEN_OWNER_KEYS:
            raise OwnerNotSettableError(
                "所有者由服务端绑定，不接受请求体指定", fields={name: "该字段不可由客户端设置"}
            )
        spec = _normalise_spec(name, declared[name])
        status = str(spec.get("status") or "user_provided")
        if status in REJECTED_STATUSES:
            # 假设/估计/疑问候选：拒绝写入，并说明需要什么。
            raise AssumptionRejectedError(
                REJECTED_STATUSES[status], fields={name: REJECTED_STATUSES[status]}
            )
        if status in PENDING_STATUSES:
            incomplete[name] = "该字段仍待补充或澄清"
            continue
        if status not in EFFECTIVE_STATUSES:
            raise ValidationError(
                "用户资料必须由用户明确提供",
                fields={name: "不接受未知状态、外部观测或系统计算冒充用户资料"},
            )
        raw = spec.get("value")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            incomplete[name] = "该字段尚未填写"
            continue
        if not isinstance(raw, str):
            # JS Number 直传在这里被挡住：浮点往返已经改变了用户输入的数字。
            raise ValidationError(
                "数值必须作为十进制字符串传输", fields={name: "请以字符串形式提交，不要使用 Number"}
            )
        text = raw.strip()
        if name in NUMERIC_FIELDS:
            if not DECIMAL_TEXT.match(text):
                raise ValidationError(
                    "数值格式不正确",
                    fields={name: "请填写非负十进制文本，不使用千分位或科学计数法"},
                )
            if text.startswith("-"):
                raise ValidationError("金额/价格/数量不接受负数", fields={name: "请填写非负数值"})
            value: Decimal | str | datetime = Decimal(text)
            integer_digits = max(value.adjusted() + 1, 0)
            exponent = value.as_tuple().exponent
            decimal_places = -exponent if isinstance(exponent, int) else 0
            if decimal_places > 10 or integer_digits > (10 if name == "profit_loss_ratio" else 20):
                raise ValidationError(
                    "数值超出可精确保存的范围", fields={name: "最多保留 10 位小数"}
                )
        elif name in DATETIME_FIELDS:
            value = _parse_datetime(name, text)
        else:
            value = text
        if name in {"side", "direction"} and value not in {"buy", "sell"}:
            raise ValidationError("方向不正确", fields={name: "请选择 buy 或 sell"})
        if name in UNIT_REQUIRED_FIELDS:
            unit_key = UNIT_BY_FIELD[name]
            if not str(declared.get(unit_key) or "").strip():
                raise ValidationError(
                    "数值缺少单位", fields={unit_key: "请说明该数值的单位（百分比 / 金额 / 比例）"}
                )
        values[name] = AdmittedValue(
            value=value,
            currency=spec.get("currency"),
            unit=spec.get("unit") or declared.get(UNIT_BY_FIELD.get(name, "")),
            as_of=spec.get("as_of"),
            status=status,
        )
    return AdmissionResult(values=values, incomplete=incomplete)


def evaluate_purpose(
    use_case: str,
    groups: dict[str, AdmissionResult],
    *,
    only_groups: tuple[str, ...] | None = None,
) -> dict[str, str]:
    """按用途检查必需字段；返回 ``字段 → 说明``，空表示满足。

    ``only_groups`` 用于对象级写入：创建账户时只裁决账户字段，计划字段由创建计划
    时裁决；完整分析准入在提交 Run 时一次校验全部组（DATA-05）。
    """
    missing = missing_facts(
        use_case,
        {f"{group}.{name}" for group, admission in groups.items() for name in admission.values},
    )

    if only_groups:
        allowed = set(only_groups)
        missing = {key: message for key, message in missing.items() if key.split(".")[0] in allowed}
    return missing


# ——— 幂等与事务 ————————————————————————————————————————————————————————


def _digest(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WriteOutcome:
    operation_id: str
    replayed: bool
    result: dict[str, Any]


@asynccontextmanager
async def business_transaction() -> AsyncIterator[AsyncSession]:
    """提供一个已开启事务的业务会话；异常即回滚，不留下半个写入。"""
    session = await store.session_scope()
    async with session, session.begin():
        yield session
        # Inner helpers only stage; this boundary owns the final seal so every
        # HTTP write path commits its Super-link events with the business rows.
        from server.super_link import events

        await events.seal_changes(session)


async def _claim_operation(
    session: AsyncSession,
    *,
    user_id: Any,
    scope: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> tuple[store.BusinessOperation | None, dict[str, Any] | None]:
    """占用幂等键。返回 ``(新记录, 命中重放的结果)``。

    插入放在 SAVEPOINT 里：唯一冲突时只需回滚保存点，外层事务仍可用于读旧结果。
    """
    digest = _digest(payload)
    row = store.BusinessOperation(
        user_id=user_id,
        scope=scope,
        idempotency_key=idempotency_key,
        request_digest=digest,
        status="in_progress",
        expires_at=datetime.now(UTC) + IDEMPOTENCY_TTL,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        existing = (
            await session.execute(
                select(store.BusinessOperation).where(
                    store.BusinessOperation.user_id == user_id,
                    store.BusinessOperation.idempotency_key == idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing is None:
            raise
        if existing.scope != scope or existing.request_digest != digest:
            raise IdempotencyReuseError(
                "同一幂等键携带了不同内容",
                current={"operation_id": str(existing.id), "scope": existing.scope},
            ) from None
        if existing.status != "succeeded":
            raise OperationPendingError(
                "上一次提交仍在处理或尚未确定结果，请先查询操作结果",
                current={"operation_id": str(existing.id)},
            ) from None
        return None, dict(existing.result_json or {})
    return row, None


async def run_write(
    session: AsyncSession,
    *,
    user_id: Any,
    scope: str,
    idempotency_key: str,
    payload: dict[str, Any],
    execute: Callable[[], Awaitable[dict[str, Any]]],
) -> WriteOutcome:
    """在一个事务内执行写入，并把结果记入幂等台账。

    ``execute`` 抛 :class:`BusinessError` 时调用方回滚：本次业务变更、版本、审计与
    幂等记录一起消失，客户端可修正后重新提交（DATA-06 的原子前提）。
    """
    row, replayed_result = await _claim_operation(
        session, user_id=user_id, scope=scope, idempotency_key=idempotency_key, payload=payload
    )
    if replayed_result is not None:
        return WriteOutcome(
            operation_id=str(replayed_result.get("operation_id", "")),
            replayed=True,
            result=replayed_result,
        )
    if row is None:  # pragma: no cover — _claim_operation 必返回记录或重放结果之一
        raise RuntimeError("幂等记录缺失，拒绝在无记录的情况下完成写入")
    result = await execute()
    result = dict(result)
    result["operation_id"] = str(row.id)
    row.status = "succeeded"
    row.result_json = result
    await session.flush()
    return WriteOutcome(operation_id=str(row.id), replayed=False, result=result)


async def get_operation(
    session: AsyncSession, *, user_id: Any, operation_id: Any
) -> dict[str, Any] | None:
    """按所有者读取操作结果；不存在与他人操作都返回 None（不泄漏差异）。"""
    row = (
        await session.execute(
            select(store.BusinessOperation).where(
                store.BusinessOperation.id == operation_id,
                store.BusinessOperation.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if row is None or row.status != "succeeded":
        return None
    return dict(row.result_json or {})


async def list_recent_operations(
    session: AsyncSession, *, user_id: Any, scope: str | None = None, limit: int = 20
) -> list[dict[str, Any]]:
    stmt = select(store.BusinessOperation).where(store.BusinessOperation.user_id == user_id)
    if scope:
        stmt = stmt.where(store.BusinessOperation.scope == scope)
    rows = (
        (
            await session.execute(
                stmt.order_by(store.BusinessOperation.created_at.desc()).limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "operation_id": str(r.id),
            "scope": r.scope,
            "status": r.status,
            "result": dict(r.result_json or {}),
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


# ——— 版本与审计辅助 ——————————————————————————————————————————————————————


def _column_values(admission: AdmissionResult, columns: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name in columns:
        value = admission.values.get(name)
        if value is None:
            continue
        out[name] = value.value
    return out


async def _load_revision_values(
    session: AsyncSession, model: type[Any], fk_column: str, object_id: Any, revision: int
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(model).where(getattr(model, fk_column) == object_id, model.revision == revision)
        )
    ).scalar_one_or_none()
    if row is None:
        return {}
    # 注意用列名而不是列对象：Column.__eq__ 返回 SQL 表达式，直接做集合比较会抛 TypeError。
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns
        if column.name not in {"id", fk_column, "revision", "created_at"}
    }


def _changed_fields(prev: dict[str, Any], nxt: dict[str, Any]) -> list[str]:
    keys = set(prev) | set(nxt)
    changed = []
    for key in sorted(keys):
        before, after = prev.get(key), nxt.get(key)
        if before == after:
            continue
        # Decimal("20") 与 Decimal("20.0000000000") 数值相等，不算变更。
        if (
            (isinstance(before, Decimal) or isinstance(after, Decimal))
            and before is not None
            and after is not None
            and Decimal(before) == Decimal(after)
        ):
            continue
        changed.append(key)
    return changed


def _append_audit(
    session: AsyncSession, *, user_id: Any, action: str, detail: dict[str, Any]
) -> None:
    """审计只记对象标识与变更字段名，不写资金/持仓正文（DATA-14）。"""
    session.add(store.AuditLog(user_id=user_id, action=action, detail_json=detail))


def _require_complete(
    admission: AdmissionResult, *, allow_incomplete: bool, missing: dict[str, str] | None = None
) -> tuple[str, list[str]]:
    """裁定本次保存是完整资料还是待补充记录。

    “用户主动保存的不完整资料”必须可读，但不得显示为可用于依赖计算的有效资料：
    因此它落成持久记录并带 ``record_state='incomplete'``，UI 不得把它当完整资料用。
    """
    pending: dict[str, str] = dict(admission.incomplete)
    pending.update(missing or {})
    if pending and not allow_incomplete:
        raise PurposeRequirementError("存在未填写的必要字段", fields=pending)
    return ("incomplete" if pending else "submitted"), sorted(pending)


def _merge_revision(
    group: str, prev: dict[str, Any], admission: AdmissionResult, *, allow_incomplete: bool
) -> tuple[dict[str, Any], str, list[str]]:
    """Apply a patch without forgetting unresolved fields from earlier versions."""
    columns = ACCOUNT_VALUE_COLUMNS if group == "account" else PLAN_VALUE_COLUMNS
    merged = {name: prev.get(name) for name in columns}
    merged.update(_column_values(admission, columns))
    # A submitted empty/pending value clears the effective field, never falls back.
    for name in admission.incomplete:
        if name in columns and name != "currency":
            merged[name] = None
    metadata = prev.get("changed_fields") or {}
    pending = set(metadata.get("pending_fields", []))
    pending.difference_update(admission.values)
    pending.update(admission.incomplete)
    # Old incomplete rows did not persist field-level blockers. Do not silently
    # promote their old numbers on an unrelated patch; require an explicit resubmit.
    if prev.get("record_state") == "incomplete" and "pending_fields" not in metadata:
        pending.update(
            name
            for name, value in merged.items()
            if value is not None and name not in admission.values
        )
    effective = AdmissionResult(
        values={
            name: AdmittedValue(value=value)
            for name, value in merged.items()
            if value is not None and name not in pending
        },
        incomplete={name: "该字段仍待补充或澄清" for name in pending},
    )
    missing = evaluate_purpose("plan_analysis", {group: effective}, only_groups=(group,))
    state, _ = _require_complete(effective, allow_incomplete=allow_incomplete, missing=missing)
    # Missing requirements are recalculated from the next merged revision. Only
    # explicit uncertain/cleared fields remain blockers until explicitly answered.
    return merged, state, sorted(pending)


async def _assert_allocation_within_available(
    session: AsyncSession, *, research_id: Any, allocated: Any
) -> None:
    """规划资金不得超过所属账户可用资金（2026-10-08 口径，PRD v0.7 §4.2）。

    边界（登记于本专项 spec）：研究未绑定账户、账户版本缺失、或既无可用资金也无总资金时，
    **写入侧不阻断**（依赖该项的分析按用途缺数阻断）；上限优先取可用资金，仅有总资金时退化为
    总资金。跨研究累计占用明确不做。
    """
    if allocated is None:
        return
    link = (
        await session.execute(
            select(store.ResearchInvestmentLink).where(
                store.ResearchInvestmentLink.research_id == research_id
            )
        )
    ).scalar_one_or_none()
    if link is None or link.account_id is None:
        return
    account = await session.get(store.InvestmentAccount, link.account_id)
    if account is None or account.current_revision <= 0:
        return
    revision = await _load_revision_values(
        session,
        store.InvestmentAccountRevision,
        "account_id",
        account.id,
        account.current_revision,
    )
    ceiling = revision.get("available_capital")
    if ceiling is None:
        ceiling = revision.get("total_capital")
    if ceiling is None:
        return
    if Decimal(str(allocated)) > Decimal(str(ceiling)):
        raise ValidationError(
            "规划资金不得超过账户可用资金",
            fields={"allocated_capital": f"不得超过账户可用资金 {ceiling}"},
        )


# ——— 写入入口 ————————————————————————————————————————————————————————


async def create_account(
    session: AsyncSession,
    *,
    user_id: Any,
    name: str,
    base_currency: str,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
    use_case: str = "general_reading",
    allow_incomplete: bool = False,
    make_default: bool = False,
) -> WriteOutcome:
    if not name.strip():
        raise ValidationError("账户名称不能为空", fields={"name": "请填写可识别的账户名称"})
    if not base_currency.strip():
        raise ValidationError("币种不能为空", fields={"base_currency": "请选择基础币种"})

    admission = admit_group("account", declared)
    missing = evaluate_purpose(use_case, {"account": admission}, only_groups=("account",))
    if missing and not allow_incomplete:
        raise PurposeRequirementError("用途必需字段未满足", fields=missing)

    payload = {
        "name": name,
        "base_currency": base_currency,
        "declared": declared,
        "use_case": use_case,
        "make_default": make_default,
    }

    async def _execute() -> dict[str, Any]:
        record_state, pending = _require_complete(
            admission, allow_incomplete=allow_incomplete, missing=missing
        )
        account = store.InvestmentAccount(
            user_id=user_id, name=name.strip(), base_currency=base_currency.strip()
        )
        session.add(account)
        await session.flush()
        values = _column_values(admission, _ACCOUNT_VALUE_COLUMNS)
        values.setdefault("currency", base_currency.strip())
        session.add(
            store.InvestmentAccountRevision(
                account_id=account.id,
                revision=1,
                record_state=record_state,
                source_kind=source_kind,
                source_ref=source_ref,
                changed_fields={
                    "fields": sorted(admission.values),
                    "pending_fields": sorted(admission.incomplete),
                },
                **values,
            )
        )
        account.current_revision = 1
        await session.flush()
        # Serialize preference creation through the user row. The first account
        # becomes the main account automatically; later accounts only replace it
        # after an explicit request.
        await session.get(store.User, user_id, with_for_update=True)
        preference = await session.get(
            store.UserInvestmentPreference, user_id, with_for_update=True
        )
        is_default = make_default or preference is None
        if is_default:
            if preference is None:
                session.add(
                    store.UserInvestmentPreference(user_id=user_id, default_account_id=account.id)
                )
            else:
                preference.default_account_id = account.id
        _append_audit(
            session,
            user_id=user_id,
            action="business.account.create",
            detail={
                "account_id": str(account.id),
                "revision": 1,
                "record_state": record_state,
                "is_default": is_default,
            },
        )
        await session.flush()
        return {
            "account_id": str(account.id),
            "revision": 1,
            "record_state": record_state,
            "incomplete": pending,
            "is_default": is_default,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="account.create",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def set_default_account(
    session: AsyncSession,
    *,
    user_id: Any,
    account_id: Any,
    idempotency_key: str,
) -> WriteOutcome:
    """Persist the user's explicit main account selection."""

    payload = {"account_id": str(account_id)}

    async def _execute() -> dict[str, Any]:
        account = (
            await session.execute(
                select(store.InvestmentAccount)
                .where(
                    store.InvestmentAccount.id == account_id,
                    store.InvestmentAccount.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if account is None:
            raise NotFoundOrForbiddenError("账户不存在或无权访问")
        if account.archived:
            raise ObjectArchivedError("已归档账户不能设为主账户", current={"archived": True})

        await session.get(store.User, user_id, with_for_update=True)
        preference = await session.get(
            store.UserInvestmentPreference, user_id, with_for_update=True
        )
        if preference is None:
            session.add(
                store.UserInvestmentPreference(user_id=user_id, default_account_id=account.id)
            )
        else:
            preference.default_account_id = account.id
        _append_audit(
            session,
            user_id=user_id,
            action="business.account.set_default",
            detail={"account_id": str(account.id)},
        )
        await session.flush()
        return {"account_id": str(account.id), "is_default": True}

    return await run_write(
        session,
        user_id=user_id,
        scope="account.set_default",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def update_account(
    session: AsyncSession,
    *,
    user_id: Any,
    account_id: Any,
    expected_revision: int | None,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
    allow_incomplete: bool = True,
) -> WriteOutcome:
    admission = admit_group("account", declared)
    payload = {
        "account_id": str(account_id),
        "declared": declared,
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        account = (
            await session.execute(
                select(store.InvestmentAccount)
                .where(
                    store.InvestmentAccount.id == account_id,
                    store.InvestmentAccount.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if account is None:
            raise NotFoundOrForbiddenError("账户不存在或无权访问")
        if account.archived:
            raise ObjectArchivedError("账户已归档，不能被新的分析采用", current={"archived": True})
        if expected_revision is None:
            raise ValidationError(
                "缺少预期版本", fields={"expected_revision": "修改必须携带当前版本号"}
            )
        if expected_revision != account.current_revision:
            raise RevisionConflictError(
                "账户已被其他窗口修改",
                current={"revision": account.current_revision},
                fields={"expected_revision": f"当前版本为 {account.current_revision}"},
            )
        prev = await _load_revision_values(
            session,
            store.InvestmentAccountRevision,
            "account_id",
            account.id,
            account.current_revision,
        )
        merged, record_state, pending = _merge_revision(
            "account", prev, admission, allow_incomplete=allow_incomplete
        )
        reserved = await capital_accounting.reservations(session, account.id)
        if reserved and (
            merged.get("available_capital") is None or merged["available_capital"] < reserved
        ):
            raise ValidationError(
                "账户现金不能低于会话已预留额度",
                fields={"available_capital": f"至少保留 {reserved}"},
            )
        if merged.get("currency") != account.base_currency:
            raise ValidationError(
                "账户资金币种必须与账户基础币种一致", fields={"currency": account.base_currency}
            )
        changed = _changed_fields(
            {k: v for k, v in prev.items() if k in _ACCOUNT_VALUE_COLUMNS}, merged
        )
        new_revision = account.current_revision + 1
        session.add(
            store.InvestmentAccountRevision(
                account_id=account.id,
                revision=new_revision,
                record_state=record_state,
                source_kind=source_kind,
                source_ref=source_ref,
                changed_fields={"fields": changed, "pending_fields": pending},
                **merged,
            )
        )
        account.current_revision = new_revision
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.account.update",
            detail={
                "account_id": str(account.id),
                "revision": new_revision,
                "changed_fields": changed,
                "record_state": record_state,
            },
        )
        await session.flush()
        return {
            "account_id": str(account.id),
            "revision": new_revision,
            "changed_fields": changed,
            "record_state": record_state,
            "incomplete": pending,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="account.update",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def create_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    research_id: Any,
    name: str,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
    allow_incomplete: bool = True,
) -> WriteOutcome:
    """在**指定研究**内创建计划：归属来自会话，不接受客户端选择研究。"""
    if not name.strip():
        raise ValidationError("计划名称不能为空", fields={"name": "请填写可识别的计划名称"})
    admission = admit_group("plan", declared)
    missing = evaluate_purpose("plan_analysis", {"plan": admission}, only_groups=("plan",))
    if missing and not allow_incomplete:
        raise PurposeRequirementError("用途必需字段未满足", fields=missing)
    payload = {"research_id": str(research_id), "name": name, "declared": declared}

    async def _execute() -> dict[str, Any]:
        research = (
            await session.execute(
                select(store.Session).where(
                    store.Session.id == research_id, store.Session.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        if research is None:
            raise NotFoundOrForbiddenError("研究不存在或无权访问")
        allocated = admission.values.get("allocated_capital")
        await _assert_allocation_within_available(
            session,
            research_id=research.id,
            allocated=allocated.value if allocated is not None else None,
        )
        record_state, pending = _require_complete(
            admission, allow_incomplete=allow_incomplete, missing=missing
        )
        plan = store.InvestmentPlan(research_id=research.id, user_id=user_id, name=name.strip())
        session.add(plan)
        await session.flush()
        session.add(
            store.InvestmentPlanRevision(
                plan_id=plan.id,
                revision=1,
                record_state=record_state,
                source_kind=source_kind,
                source_ref=source_ref,
                changed_fields={
                    "fields": sorted(admission.values),
                    "pending_fields": sorted(admission.incomplete),
                },
                **_column_values(admission, _PLAN_VALUE_COLUMNS),
            )
        )
        plan.current_revision = 1
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.plan.create",
            detail={
                "plan_id": str(plan.id),
                "research_id": str(research.id),
                "revision": 1,
                "record_state": record_state,
            },
        )
        await session.flush()
        return {
            "plan_id": str(plan.id),
            "research_id": str(research.id),
            "revision": 1,
            "record_state": record_state,
            "incomplete": pending,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="plan.create",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def update_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    plan_id: Any,
    expected_revision: int | None,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
    allow_incomplete: bool = True,
) -> WriteOutcome:
    admission = admit_group("plan", declared)
    payload = {
        "plan_id": str(plan_id),
        "declared": declared,
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        plan = (
            await session.execute(
                select(store.InvestmentPlan)
                .where(
                    store.InvestmentPlan.id == plan_id,
                    store.InvestmentPlan.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if plan is None:
            raise NotFoundOrForbiddenError("计划不存在或无权访问")
        if plan.archived:
            raise ObjectArchivedError("计划已归档", current={"archived": True})
        if expected_revision is None:
            raise ValidationError(
                "缺少预期版本", fields={"expected_revision": "修改必须携带当前版本号"}
            )
        if expected_revision != plan.current_revision:
            raise RevisionConflictError(
                "计划已被其他窗口修改",
                current={"revision": plan.current_revision},
                fields={"expected_revision": f"当前版本为 {plan.current_revision}"},
            )
        prev = await _load_revision_values(
            session, store.InvestmentPlanRevision, "plan_id", plan.id, plan.current_revision
        )
        merged, record_state, pending = _merge_revision(
            "plan", prev, admission, allow_incomplete=allow_incomplete
        )
        await _assert_allocation_within_available(
            session, research_id=plan.research_id, allocated=merged.get("allocated_capital")
        )
        changed = _changed_fields(
            {k: v for k, v in prev.items() if k in _PLAN_VALUE_COLUMNS}, merged
        )
        new_revision = plan.current_revision + 1
        session.add(
            store.InvestmentPlanRevision(
                plan_id=plan.id,
                revision=new_revision,
                record_state=record_state,
                source_kind=source_kind,
                source_ref=source_ref,
                changed_fields={"fields": changed, "pending_fields": pending},
                **merged,
            )
        )
        plan.current_revision = new_revision
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.plan.update",
            detail={
                "plan_id": str(plan.id),
                "revision": new_revision,
                "changed_fields": changed,
                "record_state": record_state,
            },
        )
        await session.flush()
        return {
            "plan_id": str(plan.id),
            "revision": new_revision,
            "changed_fields": changed,
            "record_state": record_state,
            "incomplete": pending,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="plan.update",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


# ——— 规划资金（会话 1:1）与买卖计划（规划资金 1:N） ————————————————————————


def _parse_decimal_input(raw: Any, field: str) -> Decimal:
    """解析直接提交的金额（累加增量/重置值），与字段准入同一套十进制口径。"""
    if not isinstance(raw, str):
        raise ValidationError(
            "数值必须作为十进制字符串传输", fields={field: "请以字符串形式提交，不要使用 Number"}
        )
    text = raw.strip()
    if not DECIMAL_TEXT.match(text):
        raise ValidationError(
            "数值格式不正确", fields={field: "请填写非负十进制文本，不使用千分位或科学计数法"}
        )
    if text.startswith("-"):
        raise ValidationError("金额不接受负数", fields={field: "请填写非负数值"})
    value = Decimal(text)
    exponent = value.as_tuple().exponent
    if value >= Decimal("1e20") or (isinstance(exponent, int) and exponent < -10):
        raise ValidationError(
            "金额超出可精确保存的范围", fields={field: "最多 20 位整数、10 位小数"}
        )
    return value


def _decimal_text(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _json_safe_values(values: dict[str, Any]) -> dict[str, Any]:
    """版本值转成可写入幂等台账 JSON 的形式（Decimal/时间不能直接序列化）。"""
    out: dict[str, Any] = {}
    for name, value in values.items():
        if isinstance(value, Decimal):
            out[name] = str(value)
        elif isinstance(value, datetime):
            out[name] = value.isoformat()
        else:
            out[name] = value
    return out


async def get_capital_plan(
    session: AsyncSession, *, user_id: Any, research_id: Any
) -> dict[str, Any] | None:
    """读取会话的规划资金（1:1）；没有则返回 None，由调用方决定 404 还是空态。"""
    plan = (
        await session.execute(
            select(store.CapitalPlan).where(
                store.CapitalPlan.research_id == research_id,
                store.CapitalPlan.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if plan is None:
        return None
    values = await _load_revision_values(
        session, store.CapitalPlanRevision, "capital_plan_id", plan.id, plan.current_revision
    )
    return {
        "capital_plan_id": str(plan.id),
        "research_id": str(plan.research_id),
        "account_id": str(plan.account_id) if plan.account_id else None,
        "revision": plan.current_revision,
        "record_state": plan.record_state,
        "funding": await capital_accounting.plan_summary(session, plan),
        "account_binding_locked": await capital_accounting.binding_locked(session, plan.id),
        "values": {
            name: values.get(name) for name in _CAPITAL_PLAN_VALUE_COLUMNS if name in values
        },
    }


async def create_capital_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    research_id: Any,
    declared: dict[str, Any],
    idempotency_key: str,
    account_id: Any | None = None,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """为会话创建唯一的规划资金（会话 ↔ 规划资金 1:1）。"""
    admission = admit_group("capital_plan", declared)
    payload = {"research_id": str(research_id), "declared": declared}
    if account_id is not None:
        payload["account_id"] = str(account_id)

    async def _execute() -> dict[str, Any]:
        research = (
            await session.execute(
                select(store.Session)
                .where(
                    store.Session.id == research_id,
                    store.Session.user_id == user_id,
                    store.Session.deleted_at.is_(None),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if research is None:
            raise NotFoundOrForbiddenError("研究不存在或无权访问")
        existing = (
            await session.execute(
                select(store.CapitalPlan).where(store.CapitalPlan.research_id == research.id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise RevisionConflictError(
                "本会话已有规划资金，请使用累加或重置",
                current={
                    "capital_plan_id": str(existing.id),
                    "revision": existing.current_revision,
                },
            )
        link = (
            await session.execute(
                select(store.ResearchInvestmentLink).where(
                    store.ResearchInvestmentLink.research_id == research.id
                )
            )
        ).scalar_one_or_none()
        account = None
        if account_id is not None:
            account = (
                await session.execute(
                    select(store.InvestmentAccount).where(
                        store.InvestmentAccount.id == account_id,
                        store.InvestmentAccount.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
            if account is None:
                raise NotFoundOrForbiddenError("账户不存在或无权访问")
        elif link is not None and link.account_id is not None:
            account = await session.get(store.InvestmentAccount, link.account_id)
        if account is None:
            preference = await session.get(store.UserInvestmentPreference, user_id)
            if preference is not None:
                account = await session.get(store.InvestmentAccount, preference.default_account_id)
        if account is not None:
            if link is None:
                link = store.ResearchInvestmentLink(research_id=research.id, user_id=user_id)
                session.add(link)
            link.account_id = account.id
        allocated_value = admission.values.get("allocated_capital")
        allocated = Decimal(str(allocated_value.value)) if allocated_value is not None else None
        missing = {} if allocated is not None else {"allocated_capital": "请填写本会话规划资金"}
        record_state, pending = _require_complete(admission, allow_incomplete=True, missing=missing)
        values = _column_values(admission, _CAPITAL_PLAN_VALUE_COLUMNS)
        currency = values.get("currency") or (account.base_currency if account else None)
        plan = store.CapitalPlan(
            research_id=research.id,
            user_id=user_id,
            account_id=account.id if account else None,
            allocated_capital=values.get("allocated_capital"),
            currency=currency,
            as_of=values.get("as_of"),
            record_state=record_state,
            source_kind=source_kind,
            source_ref=source_ref,
        )
        await capital_accounting.check_budget(session, plan=plan, amount=allocated)
        session.add(plan)
        await session.flush()
        session.add(
            store.CapitalPlanRevision(
                capital_plan_id=plan.id,
                revision=1,
                op_type="initial",
                allocation_delta=values.get("allocated_capital"),
                allocated_capital=values.get("allocated_capital"),
                currency=currency,
                account_id=plan.account_id,
                as_of=values.get("as_of"),
                record_state=record_state,
                source_kind=source_kind,
                source_ref=source_ref,
            )
        )
        plan.current_revision = 1
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.capital_plan.create",
            detail={
                "capital_plan_id": str(plan.id),
                "research_id": str(research.id),
                "revision": 1,
                "record_state": record_state,
            },
        )
        await session.flush()
        return {
            "capital_plan_id": str(plan.id),
            "research_id": str(research.id),
            "account_id": str(plan.account_id) if plan.account_id else None,
            "revision": 1,
            "record_state": record_state,
            "allocated_capital": _decimal_text(plan.allocated_capital),
            "incomplete": pending,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="capital_plan.create",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def _locked_capital_plan(
    session: AsyncSession, *, user_id: Any, capital_plan_id: Any
) -> store.CapitalPlan:
    existing = await _locked_capital_plan_read(
        session, user_id=user_id, capital_plan_id=capital_plan_id
    )
    original_account_id = existing.account_id
    await capital_accounting.lock_account(session, user_id=user_id, account_id=original_account_id)
    plan = (
        await session.execute(
            select(store.CapitalPlan)
            .where(
                store.CapitalPlan.id == capital_plan_id,
                store.CapitalPlan.user_id == user_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if plan is None:
        raise NotFoundOrForbiddenError("规划资金不存在或无权访问")
    if plan.account_id != original_account_id:
        raise RevisionConflictError(
            "资金账户已变更，请刷新后重试", current={"revision": plan.current_revision}
        )
    research = await session.get(store.Session, plan.research_id)
    if research is None or research.deleted_at is not None:
        raise NotFoundOrForbiddenError("研究已删除")
    return plan


async def bind_capital_account(
    session: AsyncSession,
    *,
    user_id: Any,
    capital_plan_id: Any,
    account_id: Any,
    expected_revision: int | None,
    idempotency_key: str,
) -> WriteOutcome:
    """Bind the session budget and research link atomically, before any cash is booked."""
    payload = {
        "capital_plan_id": str(capital_plan_id),
        "account_id": str(account_id),
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        plan = await _locked_capital_plan_read(
            session, user_id=user_id, capital_plan_id=capital_plan_id
        )
        research = await session.scalar(
            select(store.Session)
            .where(
                store.Session.id == plan.research_id,
                store.Session.user_id == user_id,
                store.Session.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if research is None:
            raise NotFoundOrForbiddenError("研究不存在或无权访问")
        old_account_id = plan.account_id
        # Same ordering for A -> B and B -> A transfers; regular writers lock
        # their account before the plan and reject a concurrently changed binding.
        target = None
        for aid in sorted({str(a) for a in (old_account_id, account_id) if a is not None}):
            account = await session.scalar(
                select(store.InvestmentAccount)
                .where(
                    store.InvestmentAccount.id == uuid.UUID(aid),
                    store.InvestmentAccount.user_id == user_id,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if account is None:
                raise NotFoundOrForbiddenError("账户不存在或无权访问")
            if str(account.id) == str(account_id):
                target = account
        assert target is not None
        plan = await session.scalar(
            select(store.CapitalPlan)
            .where(
                store.CapitalPlan.id == capital_plan_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert plan is not None
        _check_expected_revision(plan.current_revision, expected_revision)
        if plan.account_id != old_account_id:
            raise RevisionConflictError("资金账户已变更，请刷新后重试")
        if plan.account_id == target.id:
            return {
                "capital_plan_id": str(plan.id),
                "account_id": str(target.id),
                "revision": plan.current_revision,
            }
        if await capital_accounting.binding_locked(session, plan.id):
            raise ValidationError(
                "已有资金入账，不能切换账户", fields={"account_id": "请保留原资金账户"}
            )
        mismatched_fill = await session.scalar(
            select(store.BuySellPlanRevision.id)
            .join(
                store.BuySellPlan,
                store.BuySellPlan.id == store.BuySellPlanRevision.buy_sell_plan_id,
            )
            .where(
                store.BuySellPlan.capital_plan_id == plan.id,
                store.BuySellPlanRevision.revision == store.BuySellPlan.current_revision,
                store.BuySellPlan.archived.is_(False),
                store.BuySellPlanRevision.currency != target.base_currency,
            )
            .limit(1)
        )
        if mismatched_fill:
            raise ValidationError(
                "现有买卖记录与账户币种不一致", fields={"account_id": "不支持自动换汇"}
            )
        plan.account_id = target.id
        plan.currency = plan.currency or target.base_currency
        await capital_accounting.check_budget(session, plan=plan, amount=plan.allocated_capital)
        plan.current_revision += 1
        session.add(
            store.CapitalPlanRevision(
                capital_plan_id=plan.id,
                revision=plan.current_revision,
                op_type="bind_account",
                allocated_capital=plan.allocated_capital,
                currency=plan.currency,
                account_id=target.id,
                as_of=plan.as_of,
                record_state=plan.record_state,
                source_kind="form",
            )
        )
        link = await session.scalar(
            select(store.ResearchInvestmentLink).where(
                store.ResearchInvestmentLink.research_id == plan.research_id
            )
        )
        if link is None:
            link = store.ResearchInvestmentLink(research_id=plan.research_id, user_id=user_id)
            session.add(link)
        link.account_id = target.id
        _append_audit(
            session, user_id=user_id, action="business.capital_plan.bind_account", detail=payload
        )
        await session.flush()
        return {
            "capital_plan_id": str(plan.id),
            "account_id": str(target.id),
            "revision": plan.current_revision,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="capital_plan.bind_account",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def _locked_buy_sell_plan(
    session: AsyncSession, *, user_id: Any, buy_sell_plan_id: Any
) -> tuple[store.BuySellPlan, store.CapitalPlan]:
    query = select(store.BuySellPlan).where(
        store.BuySellPlan.id == buy_sell_plan_id, store.BuySellPlan.user_id == user_id
    )
    plan = (await session.execute(query)).scalar_one_or_none()
    if plan is None:
        raise NotFoundOrForbiddenError("买卖计划不存在或无权访问")
    capital = await _locked_capital_plan(
        session, user_id=user_id, capital_plan_id=plan.capital_plan_id
    )
    plan = (
        await session.execute(query.with_for_update().execution_options(populate_existing=True))
    ).scalar_one()
    return plan, capital


def _check_expected_revision(current: int, expected: int | None) -> None:
    if expected is None:
        raise ValidationError(
            "缺少预期版本", fields={"expected_revision": "修改必须携带当前版本号"}
        )
    if expected != current:
        raise RevisionConflictError(
            "对象已被其他窗口修改",
            current={"revision": current},
            fields={"expected_revision": f"当前版本为 {current}"},
        )


async def allocate_capital(
    session: AsyncSession,
    *,
    user_id: Any,
    capital_plan_id: Any,
    allocation_delta: Any,
    expected_revision: int | None,
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """累加分配资金：新累计 = 现值 + 本次增量，重复写入不再互相覆盖。"""
    delta = _parse_decimal_input(allocation_delta, "allocation_delta")
    if delta <= 0:
        raise ValidationError("累加金额必须大于 0", fields={"allocation_delta": "请填写正数金额"})
    payload = {
        "capital_plan_id": str(capital_plan_id),
        "allocation_delta": str(delta),
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        plan = await _locked_capital_plan(session, user_id=user_id, capital_plan_id=capital_plan_id)
        _check_expected_revision(plan.current_revision, expected_revision)
        current = (
            Decimal(plan.allocated_capital) if plan.allocated_capital is not None else Decimal(0)
        )
        new_total = capital_accounting.money_sum(current, delta)
        await capital_accounting.check_budget(session, plan=plan, amount=new_total)
        new_revision = plan.current_revision + 1
        session.add(
            store.CapitalPlanRevision(
                capital_plan_id=plan.id,
                revision=new_revision,
                op_type="alloc",
                allocation_delta=delta,
                allocated_capital=new_total,
                currency=plan.currency,
                account_id=plan.account_id,
                as_of=plan.as_of,
                record_state="submitted",
                source_kind=source_kind,
                source_ref=source_ref,
            )
        )
        plan.allocated_capital = new_total
        plan.record_state = "submitted"
        plan.current_revision = new_revision
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.capital_plan.allocate",
            detail={
                "capital_plan_id": str(plan.id),
                "revision": new_revision,
                "allocation_delta": str(delta),
                "allocated_capital": str(new_total),
            },
        )
        await session.flush()
        return {
            "capital_plan_id": str(plan.id),
            "revision": new_revision,
            "op_type": "alloc",
            "allocation_delta": str(delta),
            "allocated_capital": str(new_total),
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="capital_plan.allocate",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def reset_capital(
    session: AsyncSession,
    *,
    user_id: Any,
    capital_plan_id: Any,
    allocated_capital: Any,
    expected_revision: int | None,
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """重置规划资金为指定值（与累加同表同版本流，重置也可追溯）。"""
    amount = _parse_decimal_input(allocated_capital, "allocated_capital")
    payload = {
        "capital_plan_id": str(capital_plan_id),
        "allocated_capital": str(amount),
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        plan = await _locked_capital_plan(session, user_id=user_id, capital_plan_id=capital_plan_id)
        _check_expected_revision(plan.current_revision, expected_revision)
        await capital_accounting.check_budget(session, plan=plan, amount=amount)
        previous = plan.allocated_capital
        new_revision = plan.current_revision + 1
        session.add(
            store.CapitalPlanRevision(
                capital_plan_id=plan.id,
                revision=new_revision,
                op_type="reset",
                allocation_delta=None,
                allocated_capital=amount,
                currency=plan.currency,
                account_id=plan.account_id,
                as_of=plan.as_of,
                record_state="submitted",
                source_kind=source_kind,
                source_ref=source_ref,
            )
        )
        plan.allocated_capital = amount
        plan.record_state = "submitted"
        plan.current_revision = new_revision
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.capital_plan.reset",
            detail={
                "capital_plan_id": str(plan.id),
                "revision": new_revision,
                "previous_allocated_capital": _decimal_text(previous),
                "allocated_capital": str(amount),
            },
        )
        await session.flush()
        return {
            "capital_plan_id": str(plan.id),
            "revision": new_revision,
            "op_type": "reset",
            "previous_allocated_capital": _decimal_text(previous),
            "allocated_capital": str(amount),
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="capital_plan.reset",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def list_capital_plan_revisions(
    session: AsyncSession, *, user_id: Any, capital_plan_id: Any, limit: int, offset: int
) -> list[dict[str, Any]]:
    plan = await _locked_capital_plan_read(
        session, user_id=user_id, capital_plan_id=capital_plan_id
    )
    rows = (
        (
            await session.execute(
                select(store.CapitalPlanRevision)
                .where(store.CapitalPlanRevision.capital_plan_id == plan.id)
                .order_by(store.CapitalPlanRevision.revision.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    return [
        {
            "revision": row.revision,
            "op_type": row.op_type,
            "allocation_delta": _decimal_text(row.allocation_delta),
            "allocated_capital": _decimal_text(row.allocated_capital),
            "currency": row.currency,
            "record_state": row.record_state,
            "source_kind": row.source_kind,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


async def _locked_capital_plan_read(
    session: AsyncSession, *, user_id: Any, capital_plan_id: Any
) -> store.CapitalPlan:
    plan = (
        await session.execute(
            select(store.CapitalPlan).where(
                store.CapitalPlan.id == capital_plan_id,
                store.CapitalPlan.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if plan is None:
        raise NotFoundOrForbiddenError("规划资金不存在或无权访问")
    return plan


async def list_buy_sell_plans(
    session: AsyncSession, *, user_id: Any, capital_plan_id: Any, limit: int, offset: int
) -> list[dict[str, Any]]:
    capital = await _locked_capital_plan_read(
        session, user_id=user_id, capital_plan_id=capital_plan_id
    )
    rows = (
        (
            await session.execute(
                select(store.BuySellPlan)
                .where(store.BuySellPlan.capital_plan_id == capital.id)
                .order_by(store.BuySellPlan.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    out: list[dict[str, Any]] = []
    for row in rows:
        values = await _load_revision_values(
            session,
            store.BuySellPlanRevision,
            "buy_sell_plan_id",
            row.id,
            row.current_revision,
        )
        out.append(
            {
                "buy_sell_plan_id": str(row.id),
                "capital_plan_id": str(row.capital_plan_id),
                "research_id": str(row.research_id),
                "status": row.status,
                "archived": row.archived,
                "cash_effect": _decimal_text(row.cash_effect),
                "revision": row.current_revision,
                "values": {
                    name: values.get(name)
                    for name in _BUY_SELL_PLAN_VALUE_COLUMNS
                    if name in values
                },
            }
        )
    return out


async def create_buy_sell_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    capital_plan_id: Any,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """登记一笔实际买卖价格；一条规划资金下可有多条（1:N）。"""
    admission = admit_group("buy_sell_plan", declared)
    required = {"symbol", "side", "price", "currency"}
    absent = sorted(required - set(admission.values))
    if absent:
        raise PurposeRequirementError(
            "买卖计划缺少必要字段", fields={name: "请填写该笔实际买卖信息" for name in absent}
        )
    payload = {"capital_plan_id": str(capital_plan_id), "declared": declared}

    async def _execute() -> dict[str, Any]:
        capital = await _locked_capital_plan(
            session, user_id=user_id, capital_plan_id=capital_plan_id
        )
        values = _column_values(admission, _BUY_SELL_PLAN_VALUE_COLUMNS)
        plan = store.BuySellPlan(
            capital_plan_id=capital.id,
            research_id=capital.research_id,
            user_id=user_id,
        )
        session.add(plan)
        await session.flush()
        await capital_accounting.book_fill(session, capital=capital, fill=plan, values=values)
        session.add(
            store.BuySellPlanRevision(
                buy_sell_plan_id=plan.id,
                revision=1,
                source_kind=source_kind,
                source_ref=source_ref,
                **values,
            )
        )
        plan.current_revision = 1
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.buy_sell_plan.create",
            detail={
                "buy_sell_plan_id": str(plan.id),
                "capital_plan_id": str(capital.id),
                "revision": 1,
                "side": values.get("side"),
            },
        )
        await session.flush()
        return {
            "buy_sell_plan_id": str(plan.id),
            "capital_plan_id": str(capital.id),
            "research_id": str(capital.research_id),
            "cash_effect": _decimal_text(plan.cash_effect),
            "revision": 1,
            "values": _json_safe_values(
                {name: values.get(name) for name in _BUY_SELL_PLAN_VALUE_COLUMNS if name in values}
            ),
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="buy_sell_plan.create",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def update_buy_sell_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    buy_sell_plan_id: Any,
    expected_revision: int | None,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    admission = admit_group("buy_sell_plan", declared)
    payload = {
        "buy_sell_plan_id": str(buy_sell_plan_id),
        "declared": declared,
        "expected_revision": expected_revision,
    }

    async def _execute() -> dict[str, Any]:
        plan, capital = await _locked_buy_sell_plan(
            session, user_id=user_id, buy_sell_plan_id=buy_sell_plan_id
        )
        if plan.archived:
            raise ObjectArchivedError("买卖计划已归档", current={"archived": True})
        _check_expected_revision(plan.current_revision, expected_revision)
        prev = await _load_revision_values(
            session,
            store.BuySellPlanRevision,
            "buy_sell_plan_id",
            plan.id,
            plan.current_revision,
        )
        merged = {name: prev.get(name) for name in _BUY_SELL_PLAN_VALUE_COLUMNS}
        merged.update(_column_values(admission, _BUY_SELL_PLAN_VALUE_COLUMNS))
        for name in admission.incomplete:
            if name in merged:
                merged[name] = None
        absent = sorted(
            {"symbol", "side", "price", "currency"}
            - {name for name, value in merged.items() if value is not None}
        )
        if absent:
            raise PurposeRequirementError(
                "买卖计划缺少必要字段",
                fields={name: "请填写该笔实际买卖信息" for name in absent},
            )
        # An unrelated edit must not silently book a legacy fill whose amount
        # may already be included in the user's opening cash balance.
        if (
            plan.cash_effect is not None
            or prev.get("quantity") is None
            or "quantity" in admission.values
        ):
            await capital_accounting.book_fill(session, capital=capital, fill=plan, values=merged)
        new_revision = plan.current_revision + 1
        session.add(
            store.BuySellPlanRevision(
                buy_sell_plan_id=plan.id,
                revision=new_revision,
                source_kind=source_kind,
                source_ref=source_ref,
                **merged,
            )
        )
        plan.current_revision = new_revision
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.buy_sell_plan.update",
            detail={"buy_sell_plan_id": str(plan.id), "revision": new_revision},
        )
        await session.flush()
        return {
            "buy_sell_plan_id": str(plan.id),
            "capital_plan_id": str(plan.capital_plan_id),
            "cash_effect": _decimal_text(plan.cash_effect),
            "revision": new_revision,
            "values": _json_safe_values(
                {name: merged.get(name) for name in _BUY_SELL_PLAN_VALUE_COLUMNS if name in merged}
            ),
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="buy_sell_plan.update",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def archive_buy_sell_plan(
    session: AsyncSession,
    *,
    user_id: Any,
    buy_sell_plan_id: Any,
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    payload = {"buy_sell_plan_id": str(buy_sell_plan_id)}

    async def _execute() -> dict[str, Any]:
        plan, capital = await _locked_buy_sell_plan(
            session, user_id=user_id, buy_sell_plan_id=buy_sell_plan_id
        )
        if plan.archived:
            return {
                "buy_sell_plan_id": str(plan.id),
                "archived": True,
                "already_archived": True,
            }
        await capital_accounting.book_fill(session, capital=capital, fill=plan, values=None)
        plan.archived = True
        plan.status = "archived"
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.buy_sell_plan.archive",
            detail={"buy_sell_plan_id": str(plan.id)},
        )
        await session.flush()
        return {"buy_sell_plan_id": str(plan.id), "archived": True}

    return await run_write(
        session,
        user_id=user_id,
        scope="buy_sell_plan.archive",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def register_trade(
    session: AsyncSession,
    *,
    user_id: Any,
    account_id: Any,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """登记用户提供的成交：不生成持仓推算，也不触发任何交易动作。"""
    admission = admit_group("trade", declared)
    required = {"side", "quantity", "price", "currency"}
    absent = sorted(required - set(admission.values))
    if absent:
        raise PurposeRequirementError(
            "成交记录缺少必要字段",
            fields={name: "请填写该项真实成交信息" for name in absent},
        )
    payload = {"account_id": str(account_id), "declared": declared}

    async def _execute() -> dict[str, Any]:
        account = (
            await session.execute(
                select(store.InvestmentAccount)
                .where(
                    store.InvestmentAccount.id == account_id,
                    store.InvestmentAccount.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if account is None:
            raise NotFoundOrForbiddenError("账户不存在或无权访问")
        values = _column_values(admission, _TRADE_COLUMNS)
        trade = store.TradeRecord(
            user_id=user_id,
            account_id=account.id,
            symbol=str(values.get("symbol") or ""),
            market=values.get("market"),
            side=str(values["side"]),
            quantity=values["quantity"],
            price=values["price"],
            currency=str(values["currency"]),
            fees=values.get("fees"),
            traded_at=values.get("traded_at"),
            source_kind=source_kind,
            source_ref=source_ref,
        )
        session.add(trade)
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.trade.register",
            detail={"trade_id": str(trade.id), "account_id": str(account.id)},
        )
        await session.flush()
        return {"trade_id": str(trade.id), "status": "active"}

    return await run_write(
        session,
        user_id=user_id,
        scope="trade.register",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def correct_trade(
    session: AsyncSession,
    *,
    user_id: Any,
    trade_id: Any,
    declared: dict[str, Any],
    idempotency_key: str,
    source_kind: str = "form",
    source_ref: str | None = None,
) -> WriteOutcome:
    """更正成交：新建一行并保留原值，旧行标记为 corrected（AC-22）。"""
    admission = admit_group("trade", declared)
    _require_complete(admission, allow_incomplete=False)
    if not admission.values:
        raise PurposeRequirementError("更正内容为空", fields={"declared": "请填写更正后的字段"})
    payload = {"trade_id": str(trade_id), "declared": declared}

    async def _execute() -> dict[str, Any]:
        original = (
            await session.execute(
                select(store.TradeRecord)
                .where(
                    store.TradeRecord.id == trade_id,
                    store.TradeRecord.user_id == user_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if original is None:
            raise NotFoundOrForbiddenError("成交记录不存在或无权访问")
        if original.status != "active":
            raise RevisionConflictError(
                "该成交记录已被更正或取消", current={"status": original.status}
            )
        values = _column_values(admission, _TRADE_COLUMNS)
        corrected = store.TradeRecord(
            user_id=user_id,
            account_id=original.account_id,
            symbol=values.get("symbol") or original.symbol,
            market=values.get("market") or original.market,
            side=str(values.get("side") or original.side),
            quantity=values.get("quantity", original.quantity),
            price=values.get("price", original.price),
            currency=str(values.get("currency") or original.currency),
            fees=values.get("fees") if "fees" in values else original.fees,
            traded_at=values.get("traded_at") if "traded_at" in values else original.traded_at,
            source_kind=source_kind,
            source_ref=source_ref,
            corrects_id=original.id,
        )
        session.add(corrected)
        original.status = "corrected"
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.trade.correct",
            detail={
                "trade_id": str(corrected.id),
                "corrects_id": str(original.id),
                "changed_fields": sorted(admission.values),
            },
        )
        await session.flush()
        return {
            "trade_id": str(corrected.id),
            "corrects_id": str(original.id),
            "status": "active",
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="trade.correct",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )


async def set_research_link(
    session: AsyncSession,
    *,
    user_id: Any,
    research_id: Any,
    account_id: Any | None = None,
    primary_plan_id: Any | None = None,
    idempotency_key: str,
) -> WriteOutcome:
    """设置研究引用的账户与当前主计划；跨用户账户与跨研究计划在此被拦下。"""
    payload = {
        "research_id": str(research_id),
        "account_id": str(account_id) if account_id else None,
        "primary_plan_id": str(primary_plan_id) if primary_plan_id else None,
    }

    async def _execute() -> dict[str, Any]:
        research = (
            await session.execute(
                select(store.Session)
                .where(store.Session.id == research_id, store.Session.user_id == user_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if research is None:
            raise NotFoundOrForbiddenError("研究不存在或无权访问")
        capital = (
            await session.execute(
                select(store.CapitalPlan).where(store.CapitalPlan.research_id == research.id)
            )
        ).scalar_one_or_none()
        if (
            capital is not None
            and account_id is not None
            and str(capital.account_id) != str(account_id)
        ):
            raise ValidationError(
                "请通过会话规划资金绑定账户",
                fields={"account_id": "请在规划资金中绑定账户，以同步预留额度"},
            )
        if account_id is not None:
            account = (
                await session.execute(
                    select(store.InvestmentAccount).where(
                        store.InvestmentAccount.id == account_id,
                        store.InvestmentAccount.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
            if account is None:
                raise NotFoundOrForbiddenError("账户不存在或无权访问")
        if primary_plan_id is not None:
            plan = (
                await session.execute(
                    select(store.InvestmentPlan).where(
                        store.InvestmentPlan.id == primary_plan_id,
                        store.InvestmentPlan.research_id == research.id,
                        store.InvestmentPlan.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
            if plan is None:
                # 跨研究计划：不允许把别的研究的计划选为本研究主计划（AC-01）。
                raise NotFoundOrForbiddenError("计划不属于该研究或无权访问")

        link = (
            await session.execute(
                select(store.ResearchInvestmentLink).where(
                    store.ResearchInvestmentLink.research_id == research.id
                )
            )
        ).scalar_one_or_none()
        if link is None:
            link = store.ResearchInvestmentLink(research_id=research.id, user_id=user_id)
            session.add(link)
        if account_id is not None:
            link.account_id = account_id
        if primary_plan_id is not None:
            link.primary_plan_id = primary_plan_id
        await session.flush()
        _append_audit(
            session,
            user_id=user_id,
            action="business.research_link.set",
            detail=payload,
        )
        await session.flush()
        return {
            "research_id": str(research.id),
            "account_id": str(link.account_id) if link.account_id else None,
            "primary_plan_id": str(link.primary_plan_id) if link.primary_plan_id else None,
        }

    return await run_write(
        session,
        user_id=user_id,
        scope="research_link.set",
        idempotency_key=idempotency_key,
        payload=payload,
        execute=_execute,
    )
