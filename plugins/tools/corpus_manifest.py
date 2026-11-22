"""corpus_submit_manifest — 报告证据清单的**生产者**（A4 修订契约，评审 C3/C4）。

``corpus_search`` 给句柄、``corpus_fetch`` 给原文之后，结论要写进报告还需要一条
**可复算的溯源链**：结论 id、报告定位锚点、逐字引文及其在权威原文中的位置、必要
依赖（期间／单位／表头／脚注）。本工具是清单的生产入口：

- **schema 先行**：非法结论／证据条目在入口即拒绝（非对象、缺 doc_id/locator/quote、
  杜撰 purpose），绝不静默跳过——权威校验器（``plugins.corpus.ledger``）不信任清单，
  入口放进的垃圾只会在边界变成 unsupported；
- **独立落盘 + 同拥有者取代**：每次提交写独立子清单文件（``<APODEX_RUN_DIR>/corpus/
  manifests/manifest-NNN.json``），多代理／多次提交互不覆盖，最终报告边界统一汇总
  校验（评审 C4：共享单文件会被后提交的子代理整体覆盖）。落盘时写入 ``owner_role``
  （当前代理实例的 ``ExecutionScope.task_id``）；边界聚合**跨拥有者并集、同拥有者
  取最新**——同一代理「重新提交完整清单」取代自己先前的候选，不同代理之间互补；
- **即时回验**：提交后立即由账本 + 权威原文重算每条结论状态并随结果返回，
  问题（quote 编造／引文区间未送达／依赖缺失）直接反馈给模型驱动**环内修正**；
  新取片段尚未经过下一轮消息边界核验时如实标 ``pending``，提示下一轮重新提交
  确认（评审 C3：不靠退出时补账，也不诱发无效补取）；
- **报告锚点**：``report_quote`` 是该结论在**最终报告**里的逐字锚点，提交时可缺省
  （报告尚未成文），但边界汇总校验时缺锚点或锚点不在最终报告中会记
  ``not_in_report`` 并把发布状态压到 ``partial``。

纪律：本工具只写 run 工件目录，不碰语料库；重复提交以**新文件**追加，历史候选
全部保留供审计。
"""

from __future__ import annotations

import json
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Literal

from frontier_agent.core.execution_context import get_current_execution_scope
from frontier_agent.core.tool import tool
from plugins.corpus.ledger import (
    DEPENDENCY_PURPOSES,
    MANIFEST_SCHEMA_VERSION,
    SourceResolver,
    evidence_delivery_for_submit,
    get_run_ledger,
    load_manifest_files,
    verify_manifest,
    write_manifest_file,
)
from plugins.corpus.service import get_service
from plugins.corpus.structured.consumption import (
    ReportSemanticReference,
    reference_for_record,
)
from plugins.corpus.tool_refs import resolve_evidence_reference

logger = logging.getLogger(__name__)

_SUBMIT_HINT = (
    "未绑定报告时仅完成证据预检，不能宣称报告已通过；请先写报告，再传 report_path 提交。"
    "原文证据优先用 evidence_ref（search 的 excerpts.ref 或 fetch 的 evidence_ref），无需重写原文。"
    "对非 supported 的结论：按需补取原文、重新查询失效语义版本、修改表述或移除结论；"
    "已完整送达的语义证据不必例行 corpus_fetch。"
    "submission_mode=replace（默认）替换本任务的完整清单；分批添加或按 id 修正用 upsert，"
    "保留返回的 active_conclusion_ids。删除结论请 replace 提交保留的完整清单。"
    "本轮新取的片段需经过下一轮消息边界核验，pending 的结论请下一轮重新提交确认。"
)

#: 触发伴随绑定的语料检索工具（任一出现即注入清单生产者）。
CORPUS_RETRIEVAL_TOOLS = frozenset({"corpus_search", "corpus_fetch", "corpus_semantic_query"})
MANIFEST_TOOL_NAME = "corpus_submit_manifest"


def with_manifest_tool(tools: list[Any], *, role_id: str) -> list[Any]:
    """语料检索工具的**伴随绑定**：绑定检索即绑定清单生产者（评审 C4 配套）。

    与 ``web_fetch``→``download_file`` 的伴随先例同构——profile 少配不会静默
    降级为「无清单报告」（发布边界恒 draft），而是补齐并记日志。
    """
    names = {getattr(item, "name", "") for item in tools}
    if not names & CORPUS_RETRIEVAL_TOOLS or MANIFEST_TOOL_NAME in names:
        return tools
    logger.info(
        "A4 manifest tool auto-bound for %s (companion of %s)",
        role_id, sorted(names & CORPUS_RETRIEVAL_TOOLS),
    )
    return [*tools, corpus_submit_manifest]


#: 系统提示附注：清单提交义务（仅在工具实际绑定时追加）。
MANIFEST_PROMPT_NOTE = (
    "\n\n## 报告证据清单（A4）\n"
    "本轮未检索或引用语料、仅使用行情或业务资料时，无需调用此工具，也不要提交空清单；"
    "语料校验将标记为 not_applicable，行情回执用于 submit_watch_intents 的 evidence_refs。\n"
    "你绑定了 `corpus_submit_manifest`。在产出基于语料库结论的报告或最终回复之前：\n"
    "本注只规定清单提交义务。交付内容若只有身份值（本轮实际检索到的 filename／"
    "document_title／已知发布日期），则没有清单提交义务，其**交付形状**由运行时的"
    "最终交付检查规定，此处不重复；一旦答案含正文判断或其余来源内容，仍按下述正文证据"
    "契约提交。\n"
    "1. 把每条基于语料的结论登记进清单：结论 id、`report_quote`（该结论在最终报告"
    "中的逐字锚点）、证据与必要依赖。证据优先只填 `evidence_ref`（search 的 excerpts.ref "
    "或 fetch 的 evidence_ref），系统补齐原文、文档及区间，不要重写引文。"
    "导航协议禁止重建内部坐标；只有兼容结果未提供 evidence_ref 时，才原样使用其"
    "已返回的 doc_id/locator/quote；证据的 purpose 是依赖作用（可省略），"
    "仅允许 value/period/unit/header/footnote/condition/negation/attribution，"
    "不要在证据 purpose 填 cite/compare/calculate；\n"
    "2. 按工具返回的逐条问题修正：补取原文（corpus_fetch）、修改表述或移除结论，"
    "分批提交用 submission_mode=upsert（每条必须有稳定 id），全量替换用 replace；"
    "以 active_conclusion_ids 确认当前完整清单，勿把分批提交误当全量替换；\n"
    "3. 新取片段下一轮才能确认送达（pending），届时重新提交确认；\n"
    "4. 交付文件时先写入 /outputs 报告，提交时指定 report_path；report_quote 必须逐字复制"
    "报告内容（保留 Markdown、标点与空格）。文件修改后重新提交。无 report_path 仅证据预检，"
    "不可宣称报告通过；聊天回复只概述交付结果，最终核验状态由发布边界给出。\n"
    "5. 若使用 corpus_semantic_query 已送达的完整原文，可用 semantic_references："
    "每项给 publication_id、record_id、purpose（cite/compare/calculate）；系统从本运行"
    "查询记录补齐精确原文范围及依赖，生成正式语义报告引用，无需例行 fetch。"
    "仍须填写结论 report_quote 与 text_location；用途许可不同于 value/condition 等依赖作用。"
    "pending 等待下一轮实际请求确认；裁剪缺口重查，版本失效须重查，不能把发布成功当送达。\n"
    "发布边界会对照最终报告与消费账本重算校验；缺清单或未通过都会被记录并"
    "（在启用阻断时）降级发布状态。"
    "团队最终聊天答复请在 deliver_answer 的 corpus_conclusions 中提交与 content 同版本的"
    "完整清单；report_quote 必须逐字来自该 content，不能直接沿用研究稿的旧锚点。"
)


def _validate_conclusions(conclusions: Any) -> list[str]:
    """入口 schema 校验：返回错误列表（空 = 通过）。绝不抛。"""
    errors: list[str] = []
    if not isinstance(conclusions, list) or not conclusions:
        return ["conclusions 必须是非空数组"]
    for index, row in enumerate(conclusions):
        label = f"conclusions[{index}]"
        if not isinstance(row, dict):
            errors.append(f"{label} 不是 JSON 对象")
            continue
        evidence = row.get("evidence")
        semantic = row.get("semantic_references")
        if semantic is not None:
            if not isinstance(semantic, list) or not semantic:
                errors.append(f"{label}.semantic_references 必须为非空数组")
            else:
                for semantic_index, item in enumerate(semantic):
                    try:
                        ref = ReportSemanticReference.model_validate(item)
                        if ref.report_quote != row.get("report_quote"):
                            errors.append(f"{label} 语义引用 report_quote 不一致")
                    except ValueError as exc:
                        errors.append(f"{label}.semantic_references[{semantic_index}] 语义引用无效: {exc}")
        if evidence is None and semantic is not None:
            evidence = []
        if not isinstance(evidence, list) or (not evidence and semantic is None):
            errors.append(f"{label} 缺少非空 evidence 数组")
            continue
        for ev_index, item in enumerate(evidence):
            ev_label = f"{label}.evidence[{ev_index}]"
            if not isinstance(item, dict):
                errors.append(f"{ev_label} 不是 JSON 对象")
                continue
            for field in ("doc_id", "locator", "quote"):
                if not str(item.get(field) or "").strip():
                    errors.append(f"{ev_label} 缺少 {field}")
            purpose = str(item.get("purpose") or "").strip()
            if purpose and purpose not in DEPENDENCY_PURPOSES:
                errors.append(
                    f"{ev_label}.purpose={purpose!r} 不在用途词表 "
                    f"{list(DEPENDENCY_PURPOSES)} 内",
                )
        for dep in row.get("required_dependencies") or []:
            if str(dep) not in DEPENDENCY_PURPOSES:
                errors.append(
                    f"{label}.required_dependencies 含未知依赖 {dep!r}"
                    f"（词表：{list(DEPENDENCY_PURPOSES)}）",
                )
    return errors


def _expand_evidence_references(conclusions: Any) -> Any:
    """Resolve selections before schema validation; conflicting overrides are errors."""
    if not isinstance(conclusions, list):
        return conclusions
    rows = []
    for row_index, row in enumerate(conclusions):
        if not isinstance(row, dict) or not isinstance(row.get("evidence"), list):
            rows.append(row)
            continue
        evidence = []
        for evidence_index, item in enumerate(row["evidence"]):
            if not isinstance(item, dict) or "evidence_ref" not in item:
                evidence.append(item)
                continue
            if set(item) - {"evidence_ref", "purpose"}:
                raise ValueError(
                    f"conclusions[{row_index}].evidence[{evidence_index}].evidence_ref "
                    "仅可附 purpose；doc_id/locator/quote/区间由系统填写"
                )
            try:
                resolved = resolve_evidence_reference(item["evidence_ref"])
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    f"conclusions[{row_index}].evidence[{evidence_index}].evidence_ref "
                    f"(id={row.get('id', '')!r}, ref={item['evidence_ref']!r}): {exc}. "
                    "复制 corpus_fetch 返回的完整 ce:/cpage:/cmeta: 引用；sref:、job ID 和网页哈希"
                    "都不是交付证据。若该结论只用网页来源，请从 corpus_conclusions 移除它并在正文"
                    "按 URL 引用；若最终答案完全不用资料库，直接传 corpus_conclusions: []。"
                    "整份提交未写入，请修正此字段后重试。"
                ) from exc
            evidence.append({**resolved, **({"purpose": item["purpose"]} if "purpose" in item else {})})
        rows.append({**row, "evidence": evidence})
    return rows


def _expand_semantic_references(conclusions: Any) -> Any:
    """Resolve short record selections to frozen references, never to delivered flags."""
    if not isinstance(conclusions, list):
        return conclusions
    rows = []
    for row_index, row in enumerate(conclusions):
        if not isinstance(row, dict) or not isinstance(row.get("semantic_references"), list):
            rows.append(row)
            continue
        references = []
        for semantic_index, item in enumerate(row["semantic_references"]):
            if not isinstance(item, dict) or set(item) != {"publication_id", "record_id", "purpose"}:
                references.append(item)
                continue
            observations = get_run_ledger().semantic.observations(
                item["publication_id"], item["record_id"],
            )
            if not observations:
                raise ValueError(
                    f"conclusions[{row_index}].semantic_references[{semantic_index}] "
                    "所选语义记录未由本运行的真实查询返回"
                )
            record = next(r for r in observations[0].page.records if r.record_id == item["record_id"])
            ref = reference_for_record(
                item["publication_id"], record, item["purpose"],
                str(row.get("text_location") or row.get("id") or ""),
                str(row.get("report_quote") or ""),
            )
            references.append(ref.model_dump(mode="json"))
        rows.append({**row, "semantic_references": references})
    return rows


def _current_owner() -> str:
    """当前代理实例的稳定标识，用作清单的拥有者（聚合键）。

    取当前 ``ExecutionScope`` 的 ``task_id``：每个代理实例一个，且在该代理的多次
    提交之间不变——于是「同代理重新提交」取代自己先前的候选，而不同代理／子代理
    之间仍跨拥有者并集（评审 C4）。取不到时返回空串，落盘退回文件名语义。
    """
    scope = get_current_execution_scope()
    if scope is None:
        return ""
    task_id = str(getattr(scope, "task_id", "") or "").strip()
    role_id = str(getattr(scope, "role_id", "") or "").strip()
    job_id = str(scope.metadata.get("agent_job_id") or "").strip()
    if job_id:
        return f"{role_id}:{task_id}:{job_id}"
    if task_id and role_id:
        return f"{role_id}:{task_id}"
    return task_id or role_id


def _prepared_conclusions(conclusions: Any) -> list[dict[str, Any]]:
    """Resolve real receipts and reject the entire invalid submission before writing."""
    rows = _expand_semantic_references(_expand_evidence_references(conclusions))
    errors = _validate_conclusions(rows)
    if errors:
        raise ValueError("; ".join(errors))
    numbered = []
    seen = set()
    for index, row in enumerate(rows):
        entry = dict(row)
        entry.setdefault("id", f"C{index + 1}")
        if not isinstance(entry["id"], str) or not entry["id"].strip() or entry["id"] in seen:
            raise ValueError(f"conclusions[{index}].id 必须是非空且不重复的字符串")
        seen.add(entry["id"])
        numbered.append(entry)
    return numbered


def _verbatim_prefix_len(anchor: str, content: str) -> int:
    """Longest leading slice of the quote that appears verbatim in content."""
    for size in range(len(anchor), 0, -1):
        if anchor[:size] in content:
            return size
    return 0


def _verbatim_prefix(anchor: str, content: str, limit: int = 40) -> str:
    """Deterministic repair hint: how much of the quote appears verbatim in content."""
    size = _verbatim_prefix_len(anchor, content)
    if size == 0:
        return "content 中没有任何逐字前缀"
    shown = min(size, limit)
    return f"content 中仅有前 {shown} 字逐字一致：{anchor[:shown]}"


def _bold_view(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Remove paired strong markers with offsets; leave code and all words intact."""
    chars = list(text)
    spans = [(index, index + 1) for index in range(len(text))]
    removed: set[int] = set()
    offset = 0
    fenced = False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if not fenced and "`" not in line:
            for match in re.finditer(r"(?<![\\*])\*\*(?=\S)([^*\n]*?\S)\*\*(?!\*)", line):
                start, end = offset + match.start(), offset + match.end()
                removed.update((start, start + 1, end - 2, end - 1))
                spans[start + 2] = (start, spans[start + 2][1])
                spans[end - 3] = (spans[end - 3][0], end)
        offset += len(line)
    return (
        "".join(char for index, char in enumerate(chars) if index not in removed),
        [span for index, span in enumerate(spans) if index not in removed],
    )


def _bind_formatting_anchor(anchor: str, content: str) -> str | None:
    """Only a unique formatting-only match may bind to exact final-body bytes."""
    for view in (_bold_view, _bold_layout_view):
        plain, offsets = view(content)
        quote, _ = view(anchor)
        bound = _unique_slice(plain, quote, content, offsets)
        if bound is not None:
            return bound
    return None


def _unique_slice(
    plain: str, quote: str, content: str, offsets: list[tuple[int, int]],
) -> str | None:
    if not quote.strip():
        return None
    start = plain.find(quote)
    if start < 0 or plain.find(quote, start + 1) >= 0:
        return None
    end = start + len(quote)
    # Do not create a new match inside a word/number (e.g. 超过 inside 不超过).
    if (start and plain[start - 1].isalnum() and quote[0].isalnum()) or (
        end < len(plain) and plain[end].isalnum() and quote[-1].isalnum()
    ):
        return None
    return content[offsets[start][0]:offsets[start + len(quote) - 1][1]]


#: Width-only equivalences that never change wording: full-width punctuation and
#: spaces. Typing a quote from a draft that used 「，」 where the body uses 「,」 is
#: a formatting difference, not a semantic one, so a UNIQUE match may bind.
_WIDTH_FOLD = str.maketrans({
    "，": ",", "。": ".", "：": ":", "；": ";", "！": "!", "？": "?",
    "（": "(", "）": ")", "「": '"', "」": '"', "“": '"', "”": '"',
    "‘": "'", "’": "'", "、": ",", "\u3000": " ", "\u00a0": " ",
    # Invisible formatting characters: dropping them changes no wording.
    "\u00ad": "", "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": "",
})


#: Characters whose neighbouring spaces are purely cosmetic (CJK text and
#: punctuation do not use them for word separation).
_SPACE_INSENSITIVE = frozenset(",.:;!?()[]{}\"'<>/\\|-–—·、")


def _cosmetic_neighbour(char: str) -> bool:
    return not char or char in _SPACE_INSENSITIVE or ord(char) > 0x2E80


def _layout_view(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Collapse whitespace runs and fold character width, keeping offsets."""
    folded = [(index, char.translate(_WIDTH_FOLD)) for index, char in enumerate(text)]
    folded = [(index, char) for index, char in folded if char]
    out: list[str] = []
    offsets: list[tuple[int, int]] = []
    for position, (index, char) in enumerate(folded):
        if char.isspace():
            following = folded[position + 1][1] if position + 1 < len(folded) else ""
            # A space between CJK/punctuation neighbours is a layout artifact:
            # dropping it folds 「提出： 在轨」 and 「提出:在轨」 to the same view.
            if not out or out[-1] == " " or _cosmetic_neighbour(out[-1]) or _cosmetic_neighbour(following):
                continue
            char = " "
        out.append(char)
        offsets.append((index, index + 1))
    return "".join(out), offsets


def _bold_layout_view(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Strong markers removed AND layout folded; offsets still index ``text``."""
    plain, spans = _bold_view(text)
    folded, offsets = _layout_view(plain)
    return folded, [(spans[start][0], spans[end - 1][1]) for start, end in offsets]


def _anchor_repair_candidate(anchor: str, content: str, budget: int) -> tuple[str, float]:
    """Closest exact line and its similarity; a binding is never taken from it."""
    if not anchor or budget <= 0:
        return "", 0.0
    quote = _bold_view(anchor)[0]
    lines = [line for line in content.splitlines() if line.strip() and len(line) <= min(600, budget)]
    scored = [(SequenceMatcher(None, quote, _bold_view(line)[0], autojunk=False).ratio(), line)
              for line in lines]
    if not scored:
        return "", 0.0
    score, line = max(scored, key=lambda item: item[0])
    return line, score


class ManifestAnchorError(ValueError):
    """Anchor binding failed, with per-conclusion detail the caller can act on.

    Carries enough machine-readable information (ids, first-difference offsets and
    exact body candidates) that a retry can fix the anchor list without
    regenerating the whole answer. ``content_sha256`` pins the body the caller
    already settled on.
    """

    def __init__(self, issues: list[dict[str, Any]], content_sha256: str) -> None:
        self.issues = issues
        self.content_sha256 = content_sha256
        super().__init__(json.dumps({"issues": issues, "content_sha256": content_sha256},
                                    ensure_ascii=False))


def _first_difference(anchor: str, candidate: str) -> dict[str, Any]:
    """Where the submitted quote and the body candidate stop agreeing."""
    limit = min(len(anchor), len(candidate))
    index = next((i for i in range(limit) if anchor[i] != candidate[i]), limit)
    return {
        "offset": index,
        "submitted": anchor[index:index + 1],
        "candidate": candidate[index:index + 1],
    }


def prepare_final_manifest(conclusions: Any, content: str) -> dict[str, Any]:
    """Bind coordinator claims to the exact body accepted in the same delivery call."""
    import hashlib

    content_sha256 = hashlib.sha256(content.encode()).hexdigest()
    # Canonicalize only report formatting before expanding semantic references,
    # so generated references bind to the same exact final-body substring.
    if isinstance(conclusions, list):
        conclusions = [dict(row) if isinstance(row, dict) else row for row in conclusions]
        for row in conclusions:
            if not isinstance(row, dict):
                continue
            anchor = row.get("report_quote")
            if isinstance(anchor, str) and anchor.strip() and anchor not in content:
                bound = _bind_formatting_anchor(anchor, content)
                if bound is not None:
                    row["report_quote"] = bound
    rows = _prepared_conclusions(conclusions) if conclusions != [] else []
    issues: list[dict[str, Any]] = []
    candidate_budget = 2_000
    for index, row in enumerate(rows):
        anchor = row.get("report_quote")
        if isinstance(anchor, str) and anchor.strip() and anchor in content:
            continue
        issue: dict[str, Any] = {
            "index": index,
            "id": row.get("id"),
            "reason": "empty_report_quote"
            if not isinstance(anchor, str) or not anchor.strip()
            else "no_verbatim_match",
        }
        if isinstance(anchor, str) and anchor.strip():
            issue["first_mismatch_offset"] = _verbatim_prefix_len(anchor, content)
            issue["verbatim_prefix"] = _verbatim_prefix(anchor, content)
            line, score = _anchor_repair_candidate(anchor, content, candidate_budget)
            if line:
                issue["nearest_line"] = line
                issue["nearest_line_offset"] = content.find(line)
                issue["similarity"] = round(score, 3)
            if line and score >= 0.5:
                # High enough to quote back as the real body line; still never
                # auto-bound, because the wording itself may differ.
                candidate_budget -= len(line)
                issue["candidate"] = line
                issue["candidate_offset"] = content.find(line)
                issue["first_mismatch"] = _first_difference(anchor, line)
        issues.append(issue)
    if issues:
        raise ManifestAnchorError(issues, content_sha256)
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "report_target": "final_answer",
        "report_binding": {"kind": "inline", "text": content,
                           "sha256": content_sha256},
        "conclusions": rows,
    }


def commit_final_manifest(payload: dict[str, Any]) -> None:
    """Persist only after all delivery gates pass; never certify evidence here."""
    if write_manifest_file(payload, owner=_current_owner() + ":final_answer") is None:
        raise ValueError("最终证据清单写入失败，交付未接受，请重试")


@tool
async def corpus_submit_manifest(
    conclusions: list[dict[str, Any]], report_path: str | None = None,
    submission_mode: Literal["replace", "upsert"] = "replace",
) -> str:
    """提交报告结论证据清单（A4），立即回验并返回逐条问题以驱动环内修正。

    在报告成稿（或最终回复撰写）**之前**调用：把报告中每条基于语料的结论登记成
    可复算的溯源链。每次提交生成独立候选文件，重复提交不覆盖历史；最终发布边界
    会汇总全部候选并对照最终报告与消费账本重算校验。

    Args:
        submission_mode: replace 全量替换本任务清单（默认）；upsert 按稳定 id 增量添加或修改，
            保留其他结论。删除结论请用 replace 提交需要保留的完整清单。
        report_path: 已写入的 /outputs/*.md 或 *.txt 报告；填写后立即核验逐字锚点，
            并绑定文件哈希供发布时复核。未填写仅核验证据，不代表报告通过。
        conclusions: 结论数组。每条结论：
            ``id``（可选，缺省自动编号）、``text_location``（结论文本位置描述）、
            ``report_quote``（该结论在**最终报告**中的逐字锚点；报告未成文时可先
            缺省，边界校验时必须能定位）、``evidence``（非空数组，每项
            优先只填 ``evidence_ref``（search 的 excerpts.ref 或 fetch 的 evidence_ref），
            系统自动绑定文档、块、字符区间和逐字原文，不要再抄写或整理原文。
            仅兼容结果无引用句柄时，才复制已返回的 ``doc_id``／``locator``／``quote``。
            导航模式不要求且不得重建隐藏坐标。可选
            ``purpose``：value|period|unit|header|footnote|condition|negation|attribution）、
            ``required_dependencies``（可选，结论成立必需的用途列表，须与某条
            证据的 purpose 对应）。语义查询证据可改用 ``semantic_references``
            数组（可与 evidence 并存），每项含 ``publication_id/record_id/purpose``；
            purpose 为 cite|compare|calculate，非依赖作用。必须同时给 report_quote
            和 text_location（或 id）。也可提交完整 corpus-report-semantic-reference-v1
            引用，但状态字段不被信任，精确范围/依赖/送达/版本均由后台重算。

    Returns:
        JSON：``ok``、``active_conclusion_ids``（当前清单结论编号）、
        ``publish_status``（supported/partial/unsupported 计数汇总）、
        ``conclusions``（逐条状态与问题，pending=新取片段待下一轮边界核验）、
        ``hint``（修正指引）；schema 不合法时 ``ok=false`` 且 ``errors`` 逐条列出。
    """
    numbered: list[dict[str, Any]] = []
    try:
        if submission_mode not in {"replace", "upsert"}:
            raise ValueError("submission_mode 必须是 replace 或 upsert")
        if submission_mode == "upsert" and (
            not isinstance(conclusions, list)
            or any(not isinstance(row, dict) or not row.get("id") for row in conclusions)
        ):
            raise ValueError("upsert 的每条结论必须提供稳定 id")
        numbered = _prepared_conclusions(conclusions)
        errors = []
    except (ValueError, TypeError) as exc:
        errors = [str(exc)]
    if errors:
        return json.dumps(
            {
                "ok": False,
                "errors": errors,
                "hint": "修正上述 schema 问题后重新提交完整清单",
            },
            ensure_ascii=False,
        )

    report_text = None
    binding = None
    if report_path is not None:
        from plugins.corpus.report_binding import read_report
        try:
            report_text, binding = read_report(report_path)
        except (OSError, ValueError) as exc:
            return json.dumps({"ok": False, "error_kind": "report_binding", "errors": [str(exc)]},
                              ensure_ascii=False)
    owner = _current_owner()
    if submission_mode == "upsert":
        if not owner:
            return json.dumps({"ok": False, "errors": ["upsert 需要当前任务身份"]}, ensure_ascii=False)
        previous = next((p for _, p in reversed(load_manifest_files())
                         if p.get("owner_role") == owner and p.get("report_target") != "final_answer"), {})
        if previous.get("report_binding") and binding is None:
            return json.dumps({"ok": False, "errors": ["此清单已绑定报告，upsert 也须提供 report_path"]},
                              ensure_ascii=False)
        old_path = (previous.get("report_binding") or {}).get("path")
        if old_path and binding and old_path != binding["path"]:
            return json.dumps({"ok": False, "errors": ["不能 upsert 到另一报告，请用 replace"]},
                              ensure_ascii=False)
        combined = {row["id"]: row for row in previous.get("conclusions", [])}
        combined.update({row["id"]: row for row in numbered})
        numbered = list(combined.values())
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "conclusions": numbered,
    }
    if binding is not None:
        payload["report_binding"] = binding
    path = write_manifest_file(payload, owner=owner)

    # 即时回验（评审 C3）：用当前送达快照重算，新取片段标 pending；环内无最终
    # 报告文本，不做 report_quote 锚点检查（那是发布边界的事）。
    ledger = get_run_ledger()
    resolve = _resolver()
    try:
        verification = verify_manifest(
            payload, ledger, resolver=resolve, pending_aware=True, final_text=report_text,
        )
    except Exception as exc:
        return json.dumps(
            {
                "ok": True,
                "manifest_file": str(path) if path else None,
                "owner": owner or None,
                "verification_error": f"{type(exc).__name__}: {exc}",
                "hint": "校验基础设施故障；请稍后重新提交确认",
            },
            ensure_ascii=False,
        )

    conclusions_out = []
    for row in verification.get("conclusions") or []:
        problems = []
        for problem in row.get("problems") or []:
            problems.append({"code": problem.get("code"), "message": problem.get("message")})
        conclusions_out.append({
            "id": row.get("id"),
            "status": row.get("status"),
            "delivery": row.get("delivery"),
            "missing_dependencies": row.get("missing_dependencies", []),
            # Original text already lives in receipts and the persisted verification;
            # repeated submissions must not replay entire source pages into context.
            "matched_evidence": [
                {key: value for key, value in item.items() if key != "quote"}
                for item in row.get("matched_evidence", [])
            ],
            "semantic_references": row.get("semantic_references", []),
            "problems": problems,
        })
    return json.dumps(
        {
            "ok": True,
            "manifest_file": str(path) if path else None,
            "owner": owner or None,
            "submission_mode": submission_mode,
            "active_conclusion_ids": [row["id"] for row in numbered],
            "evidence_status": verification.get("status"),
            "report_bound": binding is not None,
            "publish_status": (
                verification.get("status") if binding is not None
                else "pending_report" if verification.get("status") == "verified"
                else verification.get("status")
            ),
            "counts": verification.get("counts"),
            "conclusions": conclusions_out,
            "hint": _SUBMIT_HINT,
        },
        ensure_ascii=False,
    )


# The generic decorator currently maps Literal to string; expose the actual
# choices to the model as well as enforcing them at the callable boundary.
corpus_submit_manifest.parameters["properties"]["submission_mode"]["enum"] = ["replace", "upsert"]


def _resolver() -> SourceResolver:
    """权威原文 resolver：延迟构造，异常交给 verify_manifest 逐条分类。"""
    def resolve(doc_id: str, locator: str) -> str | None:
        return get_service().fetch_verbatim(doc_id, locator).text

    return resolve


def submit_delivery_status(
    ledger: Any, doc_id: str, locator: str, quote: str, source_text: str | None,
) -> str:
    """单条证据的送达状态（供测试与诊断用）：把 quote 定位到区间再查覆盖。"""
    if source_text is None:
        return "unknown"
    offset = source_text.find(quote)
    if offset < 0:
        return "unknown"
    return evidence_delivery_for_submit(
        ledger, doc_id, locator, offset, offset + len(quote),
    )
