"""Review parsing (strict schema) and termination decisions.

Design rules enforced here:
  * A review is only accepted if it validates against the schema. Keyword sniffing
    ("通过", "完成") is explicitly NOT a pass signal.
  * The model's own score is an auxiliary signal, never the sole acceptance criterion.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field, ValidationError, field_validator

from core.errors import OutputSchemaError

REVIEW_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["passed", "score", "confidence", "critical_issues", "major_issues",
                 "minor_issues", "required_changes", "next_instruction"],
    "properties": {
        "passed": {"type": "boolean"},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "critical_issues": {"type": "array", "items": {"type": "string"}},
        "major_issues": {"type": "array", "items": {"type": "string"}},
        "minor_issues": {"type": "array", "items": {"type": "string"}},
        "required_changes": {"type": "array", "items": {"type": "string"}},
        "next_instruction": {"type": "string"},
    },
}


class ReviewResult(BaseModel):
    passed: bool
    score: int = Field(ge=0, le=100)
    confidence: float = Field(ge=0.0, le=1.0)
    critical_issues: List[str] = Field(default_factory=list)
    major_issues: List[str] = Field(default_factory=list)
    minor_issues: List[str] = Field(default_factory=list)
    required_changes: List[str] = Field(default_factory=list)
    next_instruction: str = ""

    @field_validator("critical_issues", "major_issues", "minor_issues", "required_changes",
                     mode="before")
    @classmethod
    def _coerce_list(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        if isinstance(v, list):
            return [str(x) for x in v]
        return v

    @field_validator("score", mode="before")
    @classmethod
    def _coerce_score(cls, v):
        if isinstance(v, str):
            m = re.search(r"-?\d+", v)
            if m:
                v = int(m.group())
        if isinstance(v, float):
            v = int(round(v))
        return v

    @field_validator("confidence", mode="before")
    @classmethod
    def _coerce_conf(cls, v):
        if isinstance(v, str):
            try:
                v = float(re.search(r"-?\d+(?:\.\d+)?", v).group())
            except Exception:
                v = 0.5
        if isinstance(v, int):
            v = float(v)
        if isinstance(v, float) and v > 1.0:
            v = v / 100.0 if v <= 100 else 1.0
        return v

    @field_validator("passed", mode="before")
    @classmethod
    def _coerce_passed(cls, v):
        if isinstance(v, str):
            return v.strip().lower() in {"true", "yes", "1", "pass", "passed"}
        return bool(v)

    def to_dict(self) -> Dict[str, Any]:
        return self.model_dump()


def extract_json(text: str) -> Optional[Dict[str, Any]]:
    """Best-effort JSON extraction from a model answer."""
    if not text:
        return None
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    for candidate in (t, t[t.find("{"): t.rfind("}") + 1] if "{" in t and "}" in t else ""):
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue
    return None


def parse_review(payload: Any, context: str = "review") -> ReviewResult:
    """Validate a review. Raises OutputSchemaError when it cannot be trusted."""
    data: Optional[Dict[str, Any]] = None
    if isinstance(payload, dict):
        data = payload
    elif isinstance(payload, str):
        data = extract_json(payload)
    if data is None:
        raise OutputSchemaError(f"{context}: no JSON object found in reviewer output")
    try:
        return ReviewResult(**data)
    except ValidationError as e:
        raise OutputSchemaError(f"{context}: review failed schema validation: {e.errors()[:3]}") from e


def repair_instruction(raw: str, error: str) -> str:
    return (
        "你上一条回复没有通过结构化校验，错误如下：\n"
        f"{error}\n\n"
        "请只输出一个 JSON 对象，严格符合以下 Schema，不要输出任何其它文字：\n"
        + json.dumps(REVIEW_JSON_SCHEMA, ensure_ascii=False)
        + "\n\n这是你上一次的原始输出（仅供参考，可能包含无关内容）：\n"
        + raw[:3000]
    )


class Termination:
    def __init__(self, stop: bool, outcome: str, reason: str, missing: Optional[List[str]] = None):
        self.stop = stop
        self.outcome = outcome   # deliver | revise | fail | cancel
        self.reason = reason
        self.missing: List[str] = missing or []

    def __repr__(self) -> str:
        return f"Termination(stop={self.stop}, outcome={self.outcome}, reason={self.reason!r})"


def decide_termination(
    review: Optional[ReviewResult],
    *,
    threshold: int,
    iteration: int,
    max_iterations: int,
    required_files_present: bool,
    hard_conditions_met: bool,
    independent_verification_done: bool,
    user_stop: bool = False,
    quota_hit: bool = False,
    connection_lost: bool = False,
    timeout_hit: bool = False,
    no_improvement_streak: int = 0,
    needs_user_permission: bool = False,
    paid_cost_risk: bool = False,
    review_error: Optional[str] = None,
) -> Termination:
    if user_stop:
        return Termination(True, "cancel", "user requested stop")
    if quota_hit:
        return Termination(True, "fail", "client quota / rate limit reached")
    if connection_lost:
        return Termination(True, "fail", "client connection lost")
    if timeout_hit:
        return Termination(True, "fail", "task timeout")
    if needs_user_permission:
        return Termination(True, "fail", "additional user permission required")
    if paid_cost_risk:
        return Termination(True, "fail", "continuing may incur unauthorised cost")

    if review is None:
        # An unusable review must NOT silently bypass the iteration budget.
        detail = review_error or "审核输出未通过 Schema 校验"
        gap = ["审核输出未通过 Schema 校验，必须重新给出符合 Schema 的 JSON"]
        if iteration >= max_iterations:
            return Termination(
                True, "fail",
                f"达到最大迭代次数 ({iteration}/{max_iterations})，且审核结果持续无效：{detail}",
                gap)
        return Termination(False, "revise", f"本轮没有通过结构化校验的审核结果：{detail}", gap)

    missing: List[str] = []
    if not review.passed:
        missing.append("审核结论为未通过")
    if review.score < threshold:
        missing.append(f"评分 {review.score} 低于阈值 {threshold}")
    if review.critical_issues:
        missing.append("存在严重问题：" + "；".join(review.critical_issues[:3]))
    if not hard_conditions_met:
        missing.append("硬性验收条件未满足")
    if not required_files_present:
        missing.append("output/ 目录下没有交付文件")
    if not independent_verification_done:
        missing.append("独立验收尚未通过")

    if not missing:
        return Termination(True, "deliver",
                           f"accepted: score {review.score} >= {threshold}, "
                           f"no critical issues, files present, verification passed")

    reason = "；".join(missing)
    if iteration >= max_iterations:
        return Termination(True, "fail",
                           f"达到最大迭代次数 ({iteration}/{max_iterations})，仍未满足：{reason}",
                           missing)
    if no_improvement_streak >= 2:
        return Termination(True, "fail", f"连续 {no_improvement_streak} 轮无明显改进：{reason}",
                           missing)
    return Termination(False, "revise", reason, missing)
