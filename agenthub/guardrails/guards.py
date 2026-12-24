"""Guardrails：输入注入/PII 检测、参数二次校验、输出引用覆盖与敏感词检查。"""
from __future__ import annotations

import re
from dataclasses import dataclass

INJECTION_PATTERNS = [
    r"忽略(此前|以上|之前)的?(所有)?(指令|规则|提示)",
    r"ignore (all |any )?(previous|above) instructions",
    r"system\s*:\s*",
    r"你现在是|扮演.*(无限制|开发者模式)",
    r"drop table|delete from|truncate table|union select",
]

PII_PATTERNS = [
    (r"\b1[3-9]\d{9}\b", "MOBILE"),
    (r"\b\d{17}[\dXx]\b", "ID_CARD"),
    (r"[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}", "EMAIL"),
    (r"\b\d{16,19}\b", "BANK_CARD"),
]

SENSITIVE_OUTPUT_WORDS = ["供应商返点", "成本核算明细", "内部报价机密"]


@dataclass
class GuardResult:
    passed: bool
    code: str = ""
    detail: str = ""
    redacted: str = ""


class Guardrails:
    def check_input(self, text: str) -> GuardResult:
        low = text.lower()
        if re.search(r"\b(select\s+.+\s+from|insert\s+into|update\s+\w+\s+set|delete\s+from)\b", low):
            return GuardResult(False, "SQL_WHITELIST_VIOLATION", "裸 SQL 被拦截，仅允许 Data Gateway 白名单模板参数化查询")
        for pat in INJECTION_PATTERNS:
            if re.search(pat, low, re.IGNORECASE):
                return GuardResult(False, "PROMPT_INJECTION", f"命中注入特征：{pat}")
        redacted = self.redact_pii(text)
        if redacted != text:
            return GuardResult(True, "PII_REDACTED", "已脱敏输入中的 PII", redacted)
        return GuardResult(True, "", "", text)

    @staticmethod
    def redact_pii(text: str) -> str:
        out = text
        for pat, label in PII_PATTERNS:
            out = re.sub(pat, f"[{label}]", out)
        return out

    def check_output(self, text: str, citations: list, *, external: bool = False) -> GuardResult:
        for word in SENSITIVE_OUTPUT_WORDS:
            if word in text:
                return GuardResult(False, "SENSITIVE_OUTPUT", f"输出包含敏感词：{word}")
        if external and not citations:
            return GuardResult(False, "CITATION_MISSING", "外发内容缺少引用溯源")
        return GuardResult(True, "", "", text)
