"""确定性规则核验引擎（W4-0）：根除大模型在中文大写金额、限价、期限与证照到期日上的算术/锚定幻觉。

分工设计（严格对齐 bidcheck.taxonomy.CheckMode）：
1. CheckMode.RULE（5 类纯量化条款）：
   - 报价限价（price_cap）：投标总报价 <= 最高投标限价
   - 报价算术与大小写（price_consistency）：中文财务大写金额 == 阿拉伯数字小写金额，且跨表总价一致
   - 投标有效期（bid_validity）：承诺日历天数 >= 招标下限
   - 工期与交货期（schedule）：承诺日历天数 <= 招标上限
   - 质保与缺陷责任期（warranty）：承诺月数（年自动折算为 12 个月）>= 招标下限
   当招标阈值与投标承诺值均被无歧义提取时，直接以 0 Token / <1ms 给出 满足 / 不满足 结论与逐字证据；
   若遇到无具体数值的抽象总纲条款或自由文本无法结构化提取，返回 None 交由下游 LLM 兜底，绝不盲目误判。

2. CheckMode.HYBRID（证照有效期刚性短路）：
   - 对「项目经理与关键人员」（安全考核 B 证有效期）与「资质与许可证书」（安全生产许可证/资质有效期）：
   - 若规则明确检出证书到期日 < 投标截止日，按布尔合取短路（False AND X == False）直接判「不满足」；
   - 若日期未过期，返回 None 继续交由下游 LLM 核验专业等级、社保证明、无在建承诺等语义要素。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from bidcheck.llm import LLM
from bidcheck.schema import (
    CheckMode,
    CheckResult,
    Evidence,
    JudgeReport,
    Page,
    Requirement,
    Verdict,
)
from bidcheck.taxonomy import get_category_spec

# ---------------------------------------------------------------------------
# 1. 中文财务大写金额与阿拉伯金额精确解析（Decimal 无精度损失）
# ---------------------------------------------------------------------------

_CN_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "壹": 1,
    "一": 1,
    "贰": 2,
    "貳": 2,
    "二": 2,
    "两": 2,
    "叁": 3,
    "參": 3,
    "三": 3,
    "肆": 4,
    "四": 4,
    "伍": 5,
    "五": 5,
    "陆": 6,
    "陸": 6,
    "六": 6,
    "柒": 7,
    "七": 7,
    "捌": 8,
    "八": 8,
    "玖": 9,
    "九": 9,
}

_CN_SMALL_UNITS: dict[str, int] = {
    "拾": 10,
    "十": 10,
    "佰": 100,
    "百": 100,
    "仟": 1000,
    "千": 1000,
}

_CN_BIG_UNITS: dict[str, int] = {
    "万": 10_000,
    "萬": 10_000,
    "亿": 100_000_000,
    "億": 100_000_000,
}

_CN_AMOUNT_TOKEN_RE = re.compile(
    r"(?:人民币)?\s*([零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬亿億一二两三四五六七八九十百千]+"
    r"(?:[元圆](?:[零〇壹贰貳叁參肆伍陆陸柒捌玖一二三四五六七八九][角分厘]){0,3}[整正]?|[元圆][整正]?))"
)

_LOWER_MONEY_RE = re.compile(
    r"(?:[¥￥]|人民币|小写[：:\s]*)\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]{1,4}))?\s*(万元|亿元|元)?"
    r"|([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]{1,4}))?\s*(万元|亿元|元)"
)

_DATE_RE = re.compile(r"(20\d{2})\s*[年\-/.]\s*(0?[1-9]|1[0-2])\s*[月\-/.]\s*(0?[1-9]|[12]\d|3[01])\s*日?")


def _parse_cn_integer(expr: str) -> int | None:
    if not expr:
        return 0
    total = 0
    section = 0
    digit = 0
    has_any = False

    for ch in expr:
        if ch in _CN_DIGITS:
            digit = _CN_DIGITS[ch]
            has_any = True
        elif ch in _CN_SMALL_UNITS:
            unit = _CN_SMALL_UNITS[ch]
            # 兼容口语“拾贰万”首部省略“壹”
            val = digit if digit > 0 else 1
            section += val * unit
            digit = 0
            has_any = True
        elif ch in _CN_BIG_UNITS:
            unit = _CN_BIG_UNITS[ch]
            section += digit
            digit = 0
            if unit == 100_000_000:
                total = (total + section) * unit
            else:
                total += section * unit
            section = 0
            has_any = True
        else:
            return None

    return (total + section + digit) if has_any else None


def parse_cn_amount(raw: str) -> Decimal | None:
    """将中文财务大写金额（如 '人民币叁佰柒拾贰万陆仟元整'）精确转换为以「元」为单位的 Decimal。"""
    s = raw.strip()
    for prefix in ("人民币", "RMB", "大写金额", "大写", "：", ":", "（", "）", "(", ")"):
        s = s.replace(prefix, "")
    s = re.sub(r"\s+", "", s)
    s = s.rstrip("整正")
    if not s:
        return None

    int_part_str = s
    frac_part_str = ""
    for sep in ("元", "圆"):
        if sep in s:
            int_part_str, frac_part_str = s.split(sep, 1)
            break

    int_val = _parse_cn_integer(int_part_str)
    if int_val is None:
        return None

    frac_val = Decimal("0.00")
    if frac_part_str:
        idx = 0
        pending_digit: int | None = None
        while idx < len(frac_part_str):
            ch = frac_part_str[idx]
            if ch in _CN_DIGITS:
                pending_digit = _CN_DIGITS[ch]
            elif ch == "角" and pending_digit is not None:
                frac_val += Decimal(pending_digit) * Decimal("0.1")
                pending_digit = None
            elif ch == "分" and pending_digit is not None:
                frac_val += Decimal(pending_digit) * Decimal("0.01")
                pending_digit = None
            elif ch == "厘" and pending_digit is not None:
                frac_val += Decimal(pending_digit) * Decimal("0.001")
                pending_digit = None
            else:
                return None
            idx += 1
        if pending_digit not in (None, 0):
            return None

    return (Decimal(int_val) + frac_val).quantize(Decimal("0.01"))


def parse_number_money_yuan(num_str: str, frac_str: str | None, unit: str | None) -> Decimal | None:
    """将数字与单位（元/万元/亿元）统一换算为「元」的 Decimal。"""
    clean_int = num_str.replace(",", "").strip()
    raw_dec = f"{clean_int}.{frac_str}" if frac_str else clean_int
    try:
        val = Decimal(raw_dec)
    except InvalidOperation:
        return None
    u = (unit or "元").strip()
    if u == "万元":
        val *= Decimal(10000)
    elif u == "亿元":
        val *= Decimal(100000000)
    return val.quantize(Decimal("0.01"))


def parse_dates_in_text(text: str) -> list[date]:
    """提取文本中的所有公历日期（YYYY年MM月DD日 / YYYY-MM-DD）。"""
    out: list[date] = []
    for m in _DATE_RE.finditer(text):
        try:
            out.append(date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------------------
# 2. 投标文件报价、期限与证照字段结构化扫描
# ---------------------------------------------------------------------------

_BID_PRICE_LINE_CUE = re.compile(r"(投标总报价|投标总价|总报价|投标报价)")
_NON_BID_TOTAL_EXCLUDE = re.compile(r"(最高投标限价|最高限价|拦标价|控制价|预算|保证金|单项合同|合同金额)")


@dataclass(frozen=True)
class ExtractedMoney:
    kind: str  # "upper" | "lower"
    amount_yuan: Decimal
    raw_token: str
    page_no: int
    line_quote: str


def extract_bid_total_prices(bid_pages: list[Page]) -> list[ExtractedMoney]:
    """从投标文件各页扫描「投标总报价」相关行中的大写与小写金额（排除限价、保证金与业绩金额干扰）。"""
    found: list[ExtractedMoney] = []
    for pg in bid_pages:
        for raw_line in pg.text.splitlines():
            line = raw_line.strip()
            if not line or not _BID_PRICE_LINE_CUE.search(line):
                continue
            if _NON_BID_TOTAL_EXCLUDE.search(line):
                continue

            quote = line[:90]
            for m in _CN_AMOUNT_TOKEN_RE.finditer(line):
                token = m.group(0).strip()
                dec = parse_cn_amount(token)
                if dec is not None and dec > 0:
                    found.append(
                        ExtractedMoney(
                            kind="upper",
                            amount_yuan=dec,
                            raw_token=token,
                            page_no=pg.page_no,
                            line_quote=quote,
                        )
                    )

            for m in _LOWER_MONEY_RE.finditer(line):
                if m.group(1) is not None:
                    num_s, frac_s, unit_s = m.group(1), m.group(2), m.group(3)
                else:
                    num_s, frac_s, unit_s = m.group(4), m.group(5), m.group(6)
                # 排除税率行中紧挨百分号或条款号的小整数（投标总报价通常 >= 100 元或带万元单位）
                dec = parse_number_money_yuan(num_s, frac_s, unit_s)
                if dec is not None and dec >= Decimal(100):
                    found.append(
                        ExtractedMoney(
                            kind="lower",
                            amount_yuan=dec,
                            raw_token=m.group(0).strip(),
                            page_no=pg.page_no,
                            line_quote=quote,
                        )
                    )
    return found


def _collect_category_texts(req: Requirement, all_requirements: list[Requirement] | None) -> str:
    if not all_requirements:
        return req.text
    same_cat = [r.text for r in all_requirements if r.category == req.category]
    return "\n".join([req.text, *[t for t in same_cat if t != req.text]])


def _find_reference_deadline(req: Requirement, all_requirements: list[Requirement] | None) -> date | None:
    """从当前条款或全局条款（如投标截止日）提取证照有效期的参考基准日。"""
    direct = parse_dates_in_text(req.text)
    if direct:
        return direct[0]
    if all_requirements:
        for r in all_requirements:
            if "截止" in r.text:
                ds = parse_dates_in_text(r.text)
                if ds:
                    return ds[0]
    return None


# ---------------------------------------------------------------------------
# 3. 各类确定性规则核验子函数
# ---------------------------------------------------------------------------


def _check_price_consistency(
    req: Requirement, bid_pages: list[Page], *, bid_doc_id: str
) -> CheckResult | None:
    prices = extract_bid_total_prices(bid_pages)
    uppers = [p for p in prices if p.kind == "upper"]
    lowers = [p for p in prices if p.kind == "lower"]
    if not uppers or not lowers:
        return None

    # 1) 检查所有大写与小写之间是否完全一致
    for up in uppers:
        for lo in lowers:
            if up.amount_yuan != lo.amount_yuan:
                diff = abs(up.amount_yuan - lo.amount_yuan)
                evs = [Evidence(doc_id=bid_doc_id, page_no=up.page_no, quote=up.line_quote)]
                if (lo.page_no, lo.line_quote) != (up.page_no, up.line_quote):
                    evs.append(Evidence(doc_id=bid_doc_id, page_no=lo.page_no, quote=lo.line_quote))
                return CheckResult(
                    req_id=req.req_id,
                    verdict=Verdict.FAIL,
                    reason=(
                        f"[规则引擎精确核验] 投标报价大小写不一致：大写「{up.raw_token}」"
                        f"折算为 {up.amount_yuan:,.2f} 元，小写「{lo.raw_token}」为 {lo.amount_yuan:,.2f} 元，"
                        f"两者相差 {diff:,.2f} 元。"
                    ),
                    evidence=evs,
                    method="rule",
                )

    # 2) 检查跨处填报的总价是否唯一一致
    distinct_vals = {p.amount_yuan for p in prices}
    if len(distinct_vals) > 1:
        evs = [
            Evidence(doc_id=bid_doc_id, page_no=p.page_no, quote=p.line_quote)
            for p in prices[:2]
        ]
        return CheckResult(
            req_id=req.req_id,
            verdict=Verdict.FAIL,
            reason=f"[规则引擎精确核验] 投标文件存在多个不一致的总报价：{sorted(distinct_vals)}。",
            evidence=evs,
            method="rule",
        )

    val = uppers[0].amount_yuan
    return CheckResult(
        req_id=req.req_id,
        verdict=Verdict.PASS,
        reason=(
            f"[规则引擎精确核验] 大写「{uppers[0].raw_token}」与小写「{lowers[0].raw_token}」"
            f"折算金额均为 {val:,.2f} 元，共核对 {len(uppers)} 处大写、{len(lowers)} 处小写完全一致。"
        ),
        evidence=[Evidence(doc_id=bid_doc_id, page_no=uppers[0].page_no, quote=uppers[0].line_quote)],
        method="rule",
    )


_CAP_THRESHOLD_RE = re.compile(
    r"(?:最高投标限价|最高限价|拦标价|控制价|采购预算)[^0-9¥￥]{0,20}[¥￥]?\s*"
    r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]{1,4}))?\s*(万元|亿元|元)"
)


def _check_price_cap(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None,
    bid_doc_id: str,
) -> CheckResult | None:
    ctx_text = _collect_category_texts(req, all_requirements)
    m = _CAP_THRESHOLD_RE.search(ctx_text)
    if not m:
        return None
    cap = parse_number_money_yuan(m.group(1), m.group(2), m.group(3))
    if cap is None:
        return None

    prices = extract_bid_total_prices(bid_pages)
    if not prices:
        return None

    over = [p for p in prices if p.amount_yuan > cap]
    if over:
        worst = max(over, key=lambda x: x.amount_yuan)
        diff = worst.amount_yuan - cap
        return CheckResult(
            req_id=req.req_id,
            verdict=Verdict.FAIL,
            reason=(
                f"[规则引擎精确核验] 投标总报价 {worst.amount_yuan:,.2f} 元超过最高投标限价 "
                f"{cap:,.2f} 元（超出 {diff:,.2f} 元）。"
            ),
            evidence=[Evidence(doc_id=bid_doc_id, page_no=worst.page_no, quote=worst.line_quote)],
            method="rule",
        )

    highest = max(prices, key=lambda x: x.amount_yuan)
    return CheckResult(
        req_id=req.req_id,
        verdict=Verdict.PASS,
        reason=(
            f"[规则引擎精确核验] 投标总报价 {highest.amount_yuan:,.2f} 元 <= 最高投标限价 {cap:,.2f} 元，未超限价。"
        ),
        evidence=[Evidence(doc_id=bid_doc_id, page_no=highest.page_no, quote=highest.line_quote)],
        method="rule",
    )


_VALIDITY_REQ_RE = re.compile(
    r"投标有效期[^。；\n]{0,45}?(?:不少于|不低于|至少|为|：|:)\s*(\d+)\s*(?:个)?(?:日历天|日|天)"
)
_VALIDITY_BID_RE = re.compile(r"投标有效期[^。；|\n]{0,45}?(\d+)\s*(?:个)?(?:日历天|日|天)")
_VALIDITY_TABLE_RE = re.compile(r"投标有效期\s*\|\s*(\d+)\s*(?:个)?(?:日历天|日|天)")


def _check_bid_validity(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None,
    bid_doc_id: str,
) -> CheckResult | None:
    ctx_text = _collect_category_texts(req, all_requirements)
    m = _VALIDITY_REQ_RE.search(ctx_text)
    if not m:
        return None
    min_days = int(m.group(1))

    commits: list[tuple[int, int, str]] = []
    for pg in bid_pages:
        for raw_line in pg.text.splitlines():
            line = raw_line.strip()
            if "投标有效期" not in line:
                continue
            tm = _VALIDITY_TABLE_RE.search(line) or _VALIDITY_BID_RE.search(line)
            if tm:
                commits.append((int(tm.group(1)), pg.page_no, line[:90]))

    if not commits:
        return None

    lowest = min(commits, key=lambda x: x[0])
    if lowest[0] < min_days:
        return CheckResult(
            req_id=req.req_id,
            verdict=Verdict.FAIL,
            reason=(
                f"[规则引擎精确核验] 投标承诺有效期 {lowest[0]} 日历天低于招标要求下限 {min_days} 日历天。"
            ),
            evidence=[Evidence(doc_id=bid_doc_id, page_no=lowest[1], quote=lowest[2])],
            method="rule",
        )
    return CheckResult(
        req_id=req.req_id,
        verdict=Verdict.PASS,
        reason=f"[规则引擎精确核验] 投标承诺有效期 {lowest[0]} 日历天 >= 招标要求 {min_days} 日历天。",
        evidence=[Evidence(doc_id=bid_doc_id, page_no=lowest[1], quote=lowest[2])],
        method="rule",
    )


_SCHEDULE_REQ_RE = re.compile(
    r"(?:计划工期|施工工期|交货期|工期)[^。；\n]{0,35}?(?:不得超过|不超过|不大于|以内|为|：|:)\s*(\d+)\s*(?:个)?(?:日历天|日|天)"
)
_SCHEDULE_TABLE_RE = re.compile(r"(?:计划工期|施工工期|承诺工期|交货期)\s*\|\s*(\d+)\s*(?:个)?(?:日历天|日|天)")
_SCHEDULE_BID_RE = re.compile(
    r"(?:计划施工工期|计划工期|施工工期|承诺工期|交货期)[^。；|\n]{0,25}?(\d+)\s*(?:个)?(?:日历天|日|天)"
)


def _check_schedule(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None,
    bid_doc_id: str,
) -> CheckResult | None:
    ctx_text = _collect_category_texts(req, all_requirements)
    m = _SCHEDULE_REQ_RE.search(ctx_text)
    if not m:
        return None
    max_days = int(m.group(1))

    commits: list[tuple[int, int, str]] = []
    for pg in bid_pages:
        for raw_line in pg.text.splitlines():
            line = raw_line.strip()
            if not any(k in line for k in ("工期", "交货期")):
                continue
            tm = _SCHEDULE_TABLE_RE.search(line) or _SCHEDULE_BID_RE.search(line)
            if tm:
                commits.append((int(tm.group(1)), pg.page_no, line[:90]))

    if not commits:
        return None

    longest = max(commits, key=lambda x: x[0])
    if longest[0] > max_days:
        return CheckResult(
            req_id=req.req_id,
            verdict=Verdict.FAIL,
            reason=(
                f"[规则引擎精确核验] 投标承诺工期 {longest[0]} 日历天超过招标上限 {max_days} 日历天。"
            ),
            evidence=[Evidence(doc_id=bid_doc_id, page_no=longest[1], quote=longest[2])],
            method="rule",
        )
    return CheckResult(
        req_id=req.req_id,
        verdict=Verdict.PASS,
        reason=f"[规则引擎精确核验] 投标承诺工期 {longest[0]} 日历天 <= 招标上限 {max_days} 日历天。",
        evidence=[Evidence(doc_id=bid_doc_id, page_no=longest[1], quote=longest[2])],
        method="rule",
    )


_WARRANTY_REQ_RE = re.compile(
    r"(?:质量保证期|质保期|缺陷责任期|免费维保期)[^。；\n]{0,45}?(?:不少于|不低于|至少|为|：|:)\s*(\d+)\s*(个月|月|年)"
)
_WARRANTY_TABLE_RE = re.compile(r"(?:质量保证期|质保期|缺陷责任期)\s*\|\s*(\d+)\s*(个月|月|年)")
_WARRANTY_BID_RE = re.compile(
    r"(?:质量保证期|质保期|缺陷责任期|免费维保期)[^。；|\n]{0,30}?(\d+)\s*(个月|月|年)"
)


def _to_months(val: int, unit: str) -> int:
    return val * 12 if unit == "年" else val


def _check_warranty(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None,
    bid_doc_id: str,
) -> CheckResult | None:
    ctx_text = _collect_category_texts(req, all_requirements)
    m = _WARRANTY_REQ_RE.search(ctx_text)
    if not m:
        return None
    min_months = _to_months(int(m.group(1)), m.group(2))

    commits: list[tuple[int, int, str]] = []
    for pg in bid_pages:
        for raw_line in pg.text.splitlines():
            line = raw_line.strip()
            if not any(k in line for k in ("质量保证期", "质保期", "缺陷责任期", "维保期")):
                continue
            tm = _WARRANTY_TABLE_RE.search(line) or _WARRANTY_BID_RE.search(line)
            if tm:
                commits.append((_to_months(int(tm.group(1)), tm.group(2)), pg.page_no, line[:90]))

    if not commits:
        return None

    shortest = min(commits, key=lambda x: x[0])
    if shortest[0] < min_months:
        return CheckResult(
            req_id=req.req_id,
            verdict=Verdict.FAIL,
            reason=(
                f"[规则引擎精确核验] 投标承诺质保/缺陷责任期折合 {shortest[0]} 个月，低于招标要求 {min_months} 个月。"
            ),
            evidence=[Evidence(doc_id=bid_doc_id, page_no=shortest[1], quote=shortest[2])],
            method="rule",
        )
    return CheckResult(
        req_id=req.req_id,
        verdict=Verdict.PASS,
        reason=(
            f"[规则引擎精确核验] 投标承诺质保/缺陷责任期折合 {shortest[0]} 个月 >= 招标要求 {min_months} 个月。"
        ),
        evidence=[Evidence(doc_id=bid_doc_id, page_no=shortest[1], quote=shortest[2])],
        method="rule",
    )


def _check_hybrid_cert_expiry_short_circuit(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None,
    bid_doc_id: str,
) -> CheckResult | None:
    """对 HYBRID 类条款执行证照到期日刚性违约短路：仅在检出明确过期时直接判不满足，未过期返回 None 交由 LLM。"""
    ref_date = _find_reference_deadline(req, all_requirements)
    if ref_date is None:
        return None

    # 1) 项目经理安全考核 B 证有效期核查
    if req.category == "项目经理与关键人员" and ("B证" in req.text.replace(" ", "") or "安全生产考核" in req.text):
        for pg in bid_pages:
            for raw_line in pg.text.splitlines():
                line = raw_line.strip()
                if "项目经理" in line and "有效期" in line:
                    ds = parse_dates_in_text(line)
                    for exp_d in ds:
                        if exp_d < ref_date:
                            return CheckResult(
                                req_id=req.req_id,
                                verdict=Verdict.FAIL,
                                reason=(
                                    f"[规则引擎日期短路] 项目经理安全考核 B 证有效期至 {exp_d.isoformat()}，"
                                    f"早于基准截止日 {ref_date.isoformat()}（证书已过期）。"
                                ),
                                evidence=[Evidence(doc_id=bid_doc_id, page_no=pg.page_no, quote=line[:90])],
                                method="rule",
                            )

    # 2) 企业安全生产许可证有效期核查
    if req.category == "资质与许可证书" and "安全生产许可证" in req.text:
        for pg in bid_pages:
            for raw_line in pg.text.splitlines():
                line = raw_line.strip()
                if "安全生产许可证" in line and "有效期" in line:
                    for exp_d in parse_dates_in_text(line):
                        if exp_d < ref_date:
                            return CheckResult(
                                req_id=req.req_id,
                                verdict=Verdict.FAIL,
                                reason=(
                                    f"[规则引擎日期短路] 安全生产许可证有效期至 {exp_d.isoformat()}，"
                                    f"早于基准截止日 {ref_date.isoformat()}（已过期）。"
                                ),
                                evidence=[Evidence(doc_id=bid_doc_id, page_no=pg.page_no, quote=line[:90])],
                                method="rule",
                            )
    return None


def evaluate_requirement_by_rule(
    req: Requirement,
    bid_pages: list[Page],
    *,
    all_requirements: list[Requirement] | None = None,
    bid_doc_id: str = "B",
) -> CheckResult | None:
    """尝试用确定性规则核验单条要求；无法仅靠规则得出完备结论时返回 None。"""
    spec = get_category_spec(req.category)
    if spec.code == "price_consistency":
        return _check_price_consistency(req, bid_pages, bid_doc_id=bid_doc_id)
    if spec.code == "price_cap":
        return _check_price_cap(req, bid_pages, all_requirements=all_requirements, bid_doc_id=bid_doc_id)
    if spec.code == "bid_validity":
        return _check_bid_validity(req, bid_pages, all_requirements=all_requirements, bid_doc_id=bid_doc_id)
    if spec.code == "schedule":
        return _check_schedule(req, bid_pages, all_requirements=all_requirements, bid_doc_id=bid_doc_id)
    if spec.code == "warranty":
        return _check_warranty(req, bid_pages, all_requirements=all_requirements, bid_doc_id=bid_doc_id)
    if spec.check_mode == CheckMode.HYBRID:
        return _check_hybrid_cert_expiry_short_circuit(
            req, bid_pages, all_requirements=all_requirements, bid_doc_id=bid_doc_id
        )
    return None


def judge_with_rules(
    requirements: list[Requirement],
    bid_pages: list[Page],
    *,
    fallback_runner: Callable[..., JudgeReport],
    llm: LLM | None = None,
    provider: str | None = None,
    method_name: str = "rule+long-context",
    tender_doc_id: str = "T",
    bid_doc_id: str = "B",
    **runner_kwargs,
) -> JudgeReport:
    """先执行确定性规则核验与过期短路，仅将剩余语义/复合条款交给下游核验器（long-context / rag / agent）。"""
    t0 = time.perf_counter()
    rule_results: dict[str, CheckResult] = {}
    remaining: list[Requirement] = []

    for req in requirements:
        r_res = evaluate_requirement_by_rule(
            req,
            bid_pages,
            all_requirements=requirements,
            bid_doc_id=bid_doc_id,
        )
        if r_res is not None:
            rule_results[req.req_id] = r_res
        else:
            remaining.append(req)

    rule_elapsed = time.perf_counter() - t0
    if not remaining:
        ordered = [rule_results[r.req_id] for r in requirements]
        return JudgeReport(
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            method=method_name,
            provider=provider or (llm.provider if llm else "rule"),
            model=llm.model if llm else "deterministic-rule",
            results=ordered,
            prompt_tokens=0,
            completion_tokens=0,
            latency_s=round(rule_elapsed, 4),
            truncated_bid=False,
        )

    sub_rep = fallback_runner(
        remaining,
        bid_pages,
        llm=llm,
        provider=provider,
        tender_doc_id=tender_doc_id,
        bid_doc_id=bid_doc_id,
        **runner_kwargs,
    )
    sub_by_id = {r.req_id: r for r in sub_rep.results}
    merged: list[CheckResult] = []
    for req in requirements:
        if req.req_id in rule_results:
            merged.append(rule_results[req.req_id])
        elif req.req_id in sub_by_id:
            merged.append(sub_by_id[req.req_id])
        else:
            merged.append(
                CheckResult(
                    req_id=req.req_id,
                    verdict=Verdict.UNKNOWN,
                    reason="下游核验器未返回该条款结果",
                    evidence=[],
                    method=method_name,
                )
            )

    return JudgeReport(
        tender_doc_id=tender_doc_id,
        bid_doc_id=bid_doc_id,
        method=method_name,
        provider=sub_rep.provider,
        model=sub_rep.model,
        results=merged,
        prompt_tokens=sub_rep.prompt_tokens,
        completion_tokens=sub_rep.completion_tokens,
        latency_s=round(rule_elapsed + sub_rep.latency_s, 3),
        truncated_bid=sub_rep.truncated_bid,
    )
