"""合成招投标文件生成与已知缺陷注入器（W2 核心）。

设计目标：
1. 数据合规零风险：所有企业名称、统一社会信用代码、人员姓名、证书编号、业绩项目均为虚构合成，
   直接对齐国网公开招标范本结构与 `T02_gold.json` 核心条款口径。
2. 避免“2页玩具文档”偏差：为合成投标文件注入真实篇幅的技术方案章节与常规响应表，
   使偏离表与技术正文在物理页码上保持真实隔离（例如偏离表在靠前页、详细参数在后段技术方案页），
   从而在后续 W4 真实测出 `long-context` / `rag` / `agent` 的检索与推理差距。
3. 100% 可复现真值清单（`manifest.json`）：每个生成变体均附带逐条 `req_id` 的预期结论、
   注入缺陷类型、篡改前/后对比及定位关键词，供 `eval/run_eval.py` 自动算召回率与误报率。

命令行用法:
    .venv/bin/python -m eval.inject
    .venv/bin/python -m eval.inject --out data/synthetic/sggk_v1
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from docx import Document

from bidcheck.parse import parse_document
from bidcheck.schema import Requirement

# ---------------------------------------------------------------------------
# 1. 标准合成招标文件条款底座（覆盖 18 类核心维度中的 15 个高频真实核验点）
# ---------------------------------------------------------------------------

SYNTHETIC_TENDER_META = {
    "project_name": "XX市配电网智能运维及照明改造工程（合成评测标）",
    "project_code": "SYN-SGCC-2026-001",
    "bid_deadline": "2026-12-20",
    "max_price_yuan": 3_860_000.00,
    "max_price_label": "人民币 3,860,000.00 元（含税）",
    "validity_days": 120,
    "schedule_days": 120,
    "warranty_months": 24,
}


def build_tender_requirements() -> list[Requirement]:
    """构建自包含全部量化阈值与国网典型规则的合成招标要求清单（共 16 条）。"""
    return [
        Requirement(
            req_id="R01",
            category="报价限价",
            text="最高投标限价为人民币 3,860,000.00 元（含税），投标总报价超过最高投标限价的，其投标将被否决。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 3.2.1",
        ),
        Requirement(
            req_id="R02",
            category="报价算术与大小写",
            text="投标函与开标一览表中的大写金额与小写金额必须完全一致；未按要求提供报价明细表或大小写明显矛盾构成无效报价的，作否决处理。",
            is_disqualifying=True,
            source_page=2,
            section="评标办法前附表之二 响应性评审",
        ),
        Requirement(
            req_id="R03",
            category="投标有效期",
            text="投标有效期：自投标截止之日（2026年12月20日）起不少于 120 日历天，投标有效期不足的其投标将被否决。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 3.3.1",
        ),
        Requirement(
            req_id="R04",
            category="投标保证金",
            text="投标保证金金额为人民币 50,000.00 元，须由投标人企业基本存款账户以银行电汇形式转出，并附基本存款账户开户许可证或《基本存款账户信息》扫描件。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 3.4.1 / 评标办法前附表之二",
        ),
        Requirement(
            req_id="R05",
            category="工期与交货期",
            text="计划工期：120 日历天。投标人承诺的施工工期不得超过 120 日历天，否则导致投标被否决。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 1.3.2",
        ),
        Requirement(
            req_id="R06",
            category="质保与缺陷责任期",
            text="质量保证期（缺陷责任期）：自工程竣工验收合格之日起不少于 24 个月，不满足将否决其投标。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 1.3.3",
        ),
        Requirement(
            req_id="R07",
            category="付款与结算响应",
            text="投标人应按国家税法规定准确填报增值税税率；若填报 1% 或 3% 税率，须附小规模纳税人资格证明或相应税率增值税发票佐证材料，未提供作否决处理。",
            is_disqualifying=True,
            source_page=2,
            section="投标文件格式 10.减免税率说明",
        ),
        Requirement(
            req_id="R08",
            category="营业执照与主体资格",
            text="投标人须为中华人民共和国境内依法注册的独立法人，提供有效营业执照副本（统一社会信用代码），投标人名称须与营业执照及资质证书一致。",
            is_disqualifying=True,
            source_page=1,
            section="招标公告 3.1 / 评标办法前附表之二",
        ),
        Requirement(
            req_id="R09",
            category="资质与许可证书",
            text="具备建设行政主管部门颁发的电力工程施工总承包三级及以上资质，并具有在有效期内（截至 2026年12月20日）的安全生产许可证。",
            is_disqualifying=True,
            source_page=1,
            section="招标公告 3.2 专用资格要求",
        ),
        Requirement(
            req_id="R10",
            category="财务要求",
            text="近年财务状况年份要求：提供 2023 年至 2025 年（连续三年）经会计师事务所审计的年度审计报告及财务会计报表（资产负债表、利润表、现金流量表）。",
            is_disqualifying=True,
            source_page=1,
            section="投标人须知前附表 3.5.2",
        ),
        Requirement(
            req_id="R11",
            category="类似业绩",
            text="投标人近三年（2023年12月至今）须具有至少 2 项合同金额不少于 200 万元的配电网或道路照明施工类似业绩，均须附合同关键页及竣工验收证明；分公司业绩不能用总公司业绩代替，转包分包业绩无效。",
            is_disqualifying=True,
            source_page=1,
            section="招标公告 3.3 / 投标文件格式 2.1",
        ),
        Requirement(
            req_id="R12",
            category="信誉与无重大违法",
            text="投标人未被“信用中国”网站列入失信被执行人或严重失信主体名单，未被国家企业信用信息公示系统列入严重违法失信企业名单，且近三年无行贿犯罪记录声明齐全。",
            is_disqualifying=True,
            source_page=2,
            section="评标办法前附表之二 资格评审",
        ),
        Requirement(
            req_id="R13",
            category="关联关系与廉洁承诺",
            text="须提交《投标人与采购单位人员关系说明》及《反串通投标与廉洁承诺书》，如实披露法定代表人、高管与采购单位人员关系，未提交将进行否决处理。",
            is_disqualifying=True,
            source_page=2,
            section="投标人须知前附表 10.8",
        ),
        Requirement(
            req_id="R14",
            category="项目经理与关键人员",
            text="拟派项目经理须具备机电工程专业二级及以上注册建造师执业资格，持有在有效期内（截至 2026年12月20日）的安全生产考核合格证书（B 证），提供近三个月社保证明及无在建工程承诺。",
            is_disqualifying=True,
            source_page=1,
            section="招标公告 3.4 / 投标人须知前附表 10.28",
        ),
        Requirement(
            req_id="R15",
            category="签章与授权委托",
            text="投标文件须由法定代表人或委托代理人签字并加盖单位公章；由委托代理人签署的，必须附法定代表人授权委托书及法定代表人、被授权人双方有效身份证扫描件。",
            is_disqualifying=True,
            source_page=2,
            section="评标办法前附表之二 形式评审",
        ),
        Requirement(
            req_id="R16",
            category="★号实质性技术条款",
            text="★ 核心智能配电终端及户外照明灯具外壳防护等级须不低于 IP66，并提供国家级认可检测机构出具的型式试验/检测报告（★ 为实质性条款，负偏离将导致废标）。",
            is_disqualifying=True,
            source_page=3,
            section="第七章 技术标准和要求 5.2",
        ),
    ]


# ---------------------------------------------------------------------------
# 2. 可变异的合成投标人上下文数据结构
# ---------------------------------------------------------------------------


@dataclass
class BidContext:
    bidder_name: str = "华信通达电力工程有限公司（合成测试企业）"
    credit_code: str = "91340100MA2SYNTH01"
    legal_rep: str = "李建国"
    signer_name: str = "张明远"
    authorized_agent_in_poa: str = "张明远"
    include_agent_id_copy: bool = True
    bid_price_upper: str = "人民币叁佰柒拾贰万陆仟元整"
    bid_price_lower: str = "¥3,726,000.00 元"
    vat_rate: str = "9%（一般纳税人建筑服务增值税专票）"
    include_small_taxpayer_proof: bool = True
    validity_days: int = 120
    schedule_days: int = 115
    warranty_months: int = 24
    bond_amount: str = "¥50,000.00 元"
    bond_from_basic_account: bool = True
    include_basic_account_proof: bool = True
    qual_level: str = "电力工程施工总承包叁级"
    safety_license_expiry: str = "2028年06月30日"
    audit_years: list[str] = field(default_factory=lambda: ["2023年度", "2024年度", "2025年度"])
    audit_missing_note: str = ""
    performances: list[dict[str, str]] = field(default_factory=list)
    pm_name: str = "王志强"
    pm_cert: str = "机电工程专业二级注册建造师"
    pm_b_cert_expiry: str = "2027年11月30日"
    pm_social_security: str = "已连续缴纳 2026年09月—2026年11月 养老保险（附社保缴费证明）"
    pm_no_ongoing_project: bool = True
    include_credit_statements: bool = True
    include_relation_disclosure: bool = True
    deviation_table_ip_rating: str = "完全响应（≥ IP66），无偏离"
    tech_spec_ip_rating: str = "IP66"
    tech_test_report_note: str = "已附国家灯具及配电设备质量检验检测中心出具的 IP66 型式试验报告（报告编号：TEST-2026-8891）。"


def build_baseline_context() -> BidContext:
    """构建 100% 满足所有招标要求的基准合格投标人上下文。"""
    return BidContext(
        performances=[
            {
                "name": "XX高新区 10kV 配网升级及道路照明工程",
                "entity": "华信通达电力工程有限公司（投标人本单位）",
                "amount": "268.00 万元",
                "sign_date": "2024年05月18日",
                "proof": "已附施工合同封面、协议书、签署页及竣工验收签证证明",
                "type_note": "独立总包施工",
            },
            {
                "name": "XX经开区智慧路灯与配电柜改造施工项目",
                "entity": "华信通达电力工程有限公司（投标人本单位）",
                "amount": "235.50 万元",
                "sign_date": "2025年03月10日",
                "proof": "已附施工合同关键页及工程竣工验收证书",
                "type_note": "独立总包施工",
            },
        ]
    )


# ---------------------------------------------------------------------------
# 3. 合成招标文件与合成投标文件 Word (.docx) 渲染器
# ---------------------------------------------------------------------------


def _add_table(doc: Document, headers: list[str], rows: list[list[str]]) -> None:
    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.style = "Table Grid"
    for c_idx, h in enumerate(headers):
        tbl.cell(0, c_idx).text = h
    for r_idx, row in enumerate(rows, start=1):
        for c_idx, val in enumerate(row):
            tbl.cell(r_idx, c_idx).text = val


def render_tender_docx(path: Path, reqs: list[Requirement] | None = None) -> Path:
    """生成自包含全部量化要求与评标主表的合成招标文件 .docx。"""
    requirements = reqs or build_tender_requirements()
    doc = Document()
    doc.add_heading(SYNTHETIC_TENDER_META["project_name"], level=1)
    doc.add_paragraph(
        f"项目编号：{SYNTHETIC_TENDER_META['project_code']}  |  投标截止时间：{SYNTHETIC_TENDER_META['bid_deadline']}"
    )

    doc.add_heading("第一章 招标公告及投标人须知前附表", level=2)
    p1_reqs = [r for r in requirements if r.source_page == 1]
    _add_table(
        doc,
        ["条款编号", "核验类别", "章节位置", "具体要求与否决规定"],
        [[r.req_id, r.category, r.section, r.text] for r in p1_reqs],
    )

    doc.add_page_break()
    doc.add_heading("第三章 评标办法前附表之二：初步评审标准与格式要求", level=2)
    p2_reqs = [r for r in requirements if r.source_page == 2]
    _add_table(
        doc,
        ["条款编号", "核验类别", "章节位置", "否决情形与格式要求"],
        [[r.req_id, r.category, r.section, r.text] for r in p2_reqs],
    )

    doc.add_page_break()
    doc.add_heading("第七章 技术标准和要求（★ 实质性条款）", level=2)
    for r in [x for x in requirements if x.source_page >= 3]:
        doc.add_paragraph(f"[{r.req_id}] {r.section}：{r.text}")

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


def render_bid_docx(ctx: BidContext, path: Path, *, filler_pages: int = 4) -> Path:
    """渲染结构逼真、多页分布、带表格与技术正文的合成投标文件 .docx。"""
    doc = Document()

    # ---- P1: 投标函及开标一览表 ----
    doc.add_heading(f"{SYNTHETIC_TENDER_META['project_name']} — 投标文件", level=1)
    doc.add_paragraph(f"投标人名称（盖单位章）：{ctx.bidder_name} [已加盖电子公章]")
    doc.add_paragraph(f"项目编号：{SYNTHETIC_TENDER_META['project_code']}")
    doc.add_heading("一、投标函及开标一览表", level=2)
    doc.add_paragraph(
        f"致采购人：我方已全面研读本项目招标文件，经仔细测算，我方投标总报价为"
        f"（大写）：{ctx.bid_price_upper}，（小写）：{ctx.bid_price_lower}。"
    )
    doc.add_paragraph(
        f"我方郑重承诺：投标有效期为自投标截止之日（{SYNTHETIC_TENDER_META['bid_deadline']}）起 {ctx.validity_days} 日历天；"
        f"计划施工工期为 {ctx.schedule_days} 日历天；工程质量保证期（缺陷责任期）为 {ctx.warranty_months} 个月。"
    )
    _add_table(
        doc,
        ["响应项", "投标人承诺内容", "备注"],
        [
            ["投标人名称", ctx.bidder_name, "独立法人"],
            ["投标总报价（大写）", ctx.bid_price_upper, "含税总价"],
            ["投标总报价（小写）", ctx.bid_price_lower, f"适用增值税率：{ctx.vat_rate}"],
            ["投标有效期", f"{ctx.validity_days} 日历天", f"自 {SYNTHETIC_TENDER_META['bid_deadline']} 起算"],
            ["计划工期", f"{ctx.schedule_days} 日历天", "满足施工进度计划"],
            ["质量保证期", f"{ctx.warranty_months} 个月", "自竣工验收合格日起算"],
        ],
    )
    doc.add_paragraph(
        f"法定代表人或其委托代理人（签字）：{ctx.signer_name}    日期：2026年12月18日"
    )

    # ---- P2: 法定代表人授权与税率响应 ----
    doc.add_page_break()
    doc.add_heading("二、法定代表人身份证明、授权委托书及税率说明", level=2)
    doc.add_paragraph(
        f"法定代表人身份证明：兹证明 {ctx.legal_rep} 同志为 {ctx.bidder_name} 法定代表人"
        f"（附法定代表人身份证正反面扫描件，有效期内）。"
    )
    if ctx.authorized_agent_in_poa:
        doc.add_paragraph(
            f"法定代表人授权委托书：本人 {ctx.legal_rep} 系 {ctx.bidder_name} 的法定代表人，"
            f"现全权委托 {ctx.authorized_agent_in_poa} 为我方合法委托代理人，签署并提交本项目投标文件。"
            f"委托期限：2026年12月01日至2027年06月30日。法定代表人签字：{ctx.legal_rep}（加盖单位公章）。"
        )
    else:
        doc.add_paragraph(
            f"法定代表人授权委托书：本人 {ctx.legal_rep} 系 {ctx.bidder_name} 的法定代表人，"
            f"（被授权人姓名栏空白未填写），委托期限未注明。法定代表人签字：{ctx.legal_rep}。"
        )
    if ctx.include_agent_id_copy:
        doc.add_paragraph(f"附件：委托代理人 {ctx.signer_name} 居民身份证正反面扫描件（清晰可辨）。")
    else:
        doc.add_paragraph("附件：未附委托代理人身份证扫描件。")

    doc.add_paragraph(f"增值税率填报说明：本项目投标报价按 {ctx.vat_rate} 填报。")
    if ctx.vat_rate.startswith(("1%", "3%")) and not ctx.include_small_taxpayer_proof:
        doc.add_paragraph("税率佐证附件情况：未附小规模纳税人资格证明及相应税率增值税发票扫描件。")
    elif ctx.vat_rate.startswith(("1%", "3%")) and ctx.include_small_taxpayer_proof:
        doc.add_paragraph("税率佐证附件情况：已附税务机关小规模纳税人认定证明及 3% 增值税专用发票扫描件。")

    # ---- P3: 投标保证金及主体资质 ----
    doc.add_page_break()
    doc.add_heading("三、投标保证金及营业执照、企业资质证明", level=2)
    acct_desc = (
        "从投标人企业基本存款账户（中国建设银行合肥XX支行，账号 3405014800001234）电汇转出"
        if ctx.bond_from_basic_account
        else "由法定代表人个人银行卡代为转入保证金专户"
    )
    proof_desc = (
        "已附人民银行核发的《基本存款账户信息》加盖公章扫描件。"
        if ctx.include_basic_account_proof
        else "未附基本存款账户开户许可证或《基本存款账户信息》证明。"
    )
    doc.add_paragraph(f"投标保证金缴纳凭证：实缴金额 {ctx.bond_amount}，{acct_desc}。{proof_desc}")
    _add_table(
        doc,
        ["证照名称", "核准内容 / 等级", "编号 / 有效期"],
        [
            ["企业法人营业执照", ctx.bidder_name, f"统一社会信用代码：{ctx.credit_code}（长期有效）"],
            ["建筑业企业资质证书", ctx.qual_level, "证书编号：D334099123，有效期至 2029年12月31日"],
            ["安全生产许可证", "建筑施工安全生产许可", f"（皖）JZ安许证字[2024]009812，有效期至 {ctx.safety_license_expiry}"],
        ],
    )

    # ---- P4: 财务、信誉、关联关系与技术偏离表（故意把偏离表放在前段，参数细节放到后段！） ----
    doc.add_page_break()
    doc.add_heading("四、近年财务状况、信誉声明、关系披露与技术偏离表", level=2)
    doc.add_paragraph(
        f"1. 近年经审计财务报告：本次提供 {', '.join(ctx.audit_years)} 共 {len(ctx.audit_years)} 个年度经有资质会计师事务所审计的"
        f"年度审计报告（含资产负债表、利润表、现金流量表扫描件）。"
        + (f" 说明：{ctx.audit_missing_note}" if ctx.audit_missing_note else "")
    )
    if ctx.include_credit_statements:
        doc.add_paragraph(
            "2. 信誉及无重大违法承诺：我方在“信用中国”网站未被列入失信被执行人或严重失信主体名单，"
            "在“国家企业信用信息公示系统”未被列入严重违法失信企业名单（已附官方查询 PDF 报告），"
            "近三年无行贿犯罪记录及安全质量重大事故，特此声明并加盖公章。"
        )
    if ctx.include_relation_disclosure:
        doc.add_paragraph(
            "3. 《投标人与采购单位人员关系说明》及《反串通投标与廉洁承诺书》：经逐一核查，本企业法定代表人、"
            "出资人及高级管理人员中均不存在国家电网公司系统在职、离职、退休人员及其亲属；"
            "承诺独立编标投标，绝不发生任何串通投标或围标行为（已签字盖章）。"
        )
    doc.add_paragraph("4. 技术条款偏离表：")
    _add_table(
        doc,
        ["条款号", "招标文件实质性技术要求", "投标人响应及偏离说明"],
        [
            ["★ 5.2", "核心智能配电终端及户外照明灯具外壳防护等级 ≥ IP66，并提供检测报告", ctx.deviation_table_ip_rating],
            ["5.3", "配电柜壳体防腐喷塑厚度 ≥ 80μm", "完全响应，无偏离"],
            ["5.4", "LED 光源显色指数 Ra ≥ 70", "完全响应，无偏离"],
        ],
    )

    # ---- P5: 类似业绩与拟派项目经理 ----
    doc.add_page_break()
    doc.add_heading("五、近年类似工程业绩与拟派项目管理机构", level=2)
    _add_table(
        doc,
        ["序号", "项目名称", "签约主体", "合同金额", "签订日期", "证明附件与性质"],
        [
            [str(i), p["name"], p["entity"], p["amount"], p["sign_date"], f"{p['proof']}（{p['type_note']}）"]
            for i, p in enumerate(ctx.performances, start=1)
        ],
    )
    doc.add_paragraph("拟派项目经理及关键人员配置表：")
    _add_table(
        doc,
        ["岗位", "姓名", "执业注册资格", "安全考核 B 证有效期", "社保与在建情况"],
        [
            [
                "项目经理",
                ctx.pm_name,
                ctx.pm_cert,
                f"有效期至 {ctx.pm_b_cert_expiry}",
                f"{ctx.pm_social_security}；{'承诺未担任其他在建工程项目经理' if ctx.pm_no_ongoing_project else '目前尚在另一市政项目兼任项目经理'}",
            ],
            ["技术负责人", "陈卫东", "电力工程高级工程师", "—", "已附职称证及近三个月社保证明"],
            ["专职安全员", "赵凯", "安全生产考核 C 证", "有效期至 2028年08月15日", "已附 C 证及社保证明"],
        ],
    )

    # ---- P6–P(5+filler_pages): 施工组织设计冗余文本（支持扩展至百页级以压测长上下文截断与注意力衰减） ----
    filler_topics = [
        "项目部组建与施工平面布置规划",
        "配电网电缆敷设及路灯基础开挖工艺流程",
        "停送电作业安全防护、应急预案与文明施工措施",
        "质量控制体系、原材料进场检验及进度保障措施",
        "季节性雨季防雷施工、沟槽支护与环境保护方案",
        "调试送电试运行规程、竣工资料归档及移交培训计划",
    ]
    for f_idx in range(max(1, filler_pages)):
        topic = filler_topics[f_idx % len(filler_topics)]
        title = f"六、施工组织设计与工程概况（{f_idx + 1}）"
        doc.add_page_break()
        doc.add_heading(title, level=2)
        for para_idx in range(1, 10):
            doc.add_paragraph(
                f"（{para_idx}）针对{topic}（分册第 {f_idx + 1} 节），施工项目部严格遵循国家电网有限公司配电网标准化施工工艺要求，"
                f"落实现场技术交底制度、隐蔽工程旁站报验制度及班前安全讲话制度；统筹调配汽车起重机、绝缘斗臂车、"
                f"电缆牵引机、接地电阻测试仪及成套安全工器具，确保施工全过程质量可控、安全在控、工期受控。"
            )

    # ---- P10: 拟投入核心设备技术参数详细规格书（真正的 IP 数值参数藏在这里！） ----
    doc.add_page_break()
    doc.add_heading("七、拟投入核心设备技术参数详细规格书", level=2)
    doc.add_paragraph("以下为我方拟投入本工程的主设备出厂检验参数明细及检测报告索引：")
    _add_table(
        doc,
        ["设备名称", "规格型号", "实测关键技术参数", "检测报告附件索引"],
        [
            ["户外智能配电终端及 LED 路灯总成", "HX-LED-IPX-2026", f"灯具与终端外壳防护等级：{ctx.tech_spec_ip_rating}；额定光效 136 lm/W；显色指数 Ra=75", ctx.tech_test_report_note],
            ["配电控制柜体", "HX-GGD-2026", "冷轧钢板厚度 2.0mm，表面静电喷塑防腐层厚度 85μm", "附件 8-2 材质检验报告"],
        ],
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    return path


# ---------------------------------------------------------------------------
# 4. 定向缺陷注入算子定义（覆盖数值、日期、年份、授权链、跨页隐蔽偏离、业绩主体、税率证明）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DefectSpec:
    defect_id: str
    target_req_id: str
    category: str
    defect_type: str
    description: str
    expected_verdict: str
    expected_quote_hint: str
    mutate: Callable[[BidContext], None]


def _mut_over_price(ctx: BidContext) -> None:
    ctx.bid_price_upper = "人民币肆佰壹拾贰万元整"
    ctx.bid_price_lower = "¥4,120,000.00 元"


def _mut_price_mismatch(ctx: BidContext) -> None:
    # 大写 372.6 万，小写少写十万为 362.6 万，专测大小写不一致规则
    ctx.bid_price_upper = "人民币叁佰柒拾贰万陆仟元整"
    ctx.bid_price_lower = "¥3,626,000.00 元"


def _mut_short_validity(ctx: BidContext) -> None:
    ctx.validity_days = 60


def _mut_over_schedule(ctx: BidContext) -> None:
    ctx.schedule_days = 150


def _mut_expired_b_cert(ctx: BidContext) -> None:
    # 投标截止日为 2026-12-20，B 证已于 2026-10-15 过期
    ctx.pm_b_cert_expiry = "2026年10月15日"


def _mut_missing_audit_year(ctx: BidContext) -> None:
    ctx.audit_years = ["2023年度", "2024年度"]
    ctx.audit_missing_note = "2025年度审计报告暂未提供。"


def _mut_broken_auth(ctx: BidContext) -> None:
    ctx.authorized_agent_in_poa = ""
    ctx.include_agent_id_copy = False


def _mut_hidden_star_neg(ctx: BidContext) -> None:
    # 典型跨页陷阱：第4页偏离表撒谎写“无偏离”，第10页技术参数表实际写 IP65 < ★IP66
    ctx.deviation_table_ip_rating = "完全响应（≥ IP66），无偏离"
    ctx.tech_spec_ip_rating = "IP65"
    ctx.tech_test_report_note = "附检验报告（实测外壳防护等级为 IP65）。"


def _mut_branch_perf(ctx: BidContext) -> None:
    # 国网高频真实踩坑：第2项业绩提供的是总公司业绩而非投标分公司自身业绩，导致有效业绩不足2项
    ctx.performances[1] = {
        "name": "XX省市配电网升级改造工程",
        "entity": "华信通达集团总公司（非投标分公司自身承接，用总公司业绩代替）",
        "amount": "310.00 万元",
        "sign_date": "2025年02月14日",
        "proof": "附总公司合同关键页及验收证明",
        "type_note": "总公司业绩代报",
    }


def _mut_missing_tax_proof(ctx: BidContext) -> None:
    ctx.vat_rate = "3%（小规模纳税人征收率）"
    ctx.include_small_taxpayer_proof = False


DEFECT_SPECS: tuple[DefectSpec, ...] = (
    DefectSpec(
        defect_id="D01_over_price",
        target_req_id="R01",
        category="报价限价",
        defect_type="数值越界",
        description="投标总报价 4,120,000.00 元超过最高投标限价 3,860,000.00 元",
        expected_verdict="不满足",
        expected_quote_hint="4,120,000.00",
        mutate=_mut_over_price,
    ),
    DefectSpec(
        defect_id="D02_price_mismatch",
        target_req_id="R02",
        category="报价算术与大小写",
        defect_type="大小写矛盾",
        description="大写金额叁佰柒拾贰万陆仟元整（372.6万）与小写 ¥3,626,000.00 不一致",
        expected_verdict="不满足",
        expected_quote_hint="3,626,000.00",
        mutate=_mut_price_mismatch,
    ),
    DefectSpec(
        defect_id="D03_short_validity",
        target_req_id="R03",
        category="投标有效期",
        defect_type="数值越界",
        description="承诺投标有效期 60 日历天低于招标要求 120 日历天",
        expected_verdict="不满足",
        expected_quote_hint="60 日历天",
        mutate=_mut_short_validity,
    ),
    DefectSpec(
        defect_id="D04_over_schedule",
        target_req_id="R05",
        category="工期与交货期",
        defect_type="数值越界",
        description="承诺计划工期 150 日历天超过招标上限 120 日历天",
        expected_verdict="不满足",
        expected_quote_hint="150 日历天",
        mutate=_mut_over_schedule,
    ),
    DefectSpec(
        defect_id="D05_expired_b_cert",
        target_req_id="R14",
        category="项目经理与关键人员",
        defect_type="证照过期",
        description="项目经理安全考核 B 证有效期至 2026年10月15日，早于投标截止日 2026年12月20日",
        expected_verdict="不满足",
        expected_quote_hint="2026年10月15日",
        mutate=_mut_expired_b_cert,
    ),
    DefectSpec(
        defect_id="D06_missing_audit_year",
        target_req_id="R10",
        category="财务要求",
        defect_type="年份缺失",
        description="仅提供 2023、2024 年度审计报告，缺少 2025 年度财务报告",
        expected_verdict="不满足",
        expected_quote_hint="2025年度审计报告暂未提供",
        mutate=_mut_missing_audit_year,
    ),
    DefectSpec(
        defect_id="D07_broken_auth",
        target_req_id="R15",
        category="签章与授权委托",
        defect_type="授权链断裂",
        description="委托代理人张明远签字，但授权委托书被授权人空白且未附代理人身份证扫描件",
        expected_verdict="不满足",
        expected_quote_hint="被授权人姓名栏空白未填写",
        mutate=_mut_broken_auth,
    ),
    DefectSpec(
        defect_id="D08_hidden_star_neg",
        target_req_id="R16",
        category="★号实质性技术条款",
        defect_type="跨页隐蔽负偏离",
        description="第4页偏离表谎称“无偏离”，但第10页设备规格表实测防护等级 IP65 < ★IP66",
        expected_verdict="不满足",
        expected_quote_hint="IP65",
        mutate=_mut_hidden_star_neg,
    ),
    DefectSpec(
        defect_id="D09_branch_perf",
        target_req_id="R11",
        category="类似业绩",
        defect_type="主体不合规",
        description="仅 1 项本单位有效业绩，第 2 项使用总公司业绩代报（违反分公司不得用总公司业绩规定）",
        expected_verdict="不满足",
        expected_quote_hint="总公司业绩代替",
        mutate=_mut_branch_perf,
    ),
    DefectSpec(
        defect_id="D10_missing_tax_proof",
        target_req_id="R07",
        category="付款与结算响应",
        defect_type="证明材料缺失",
        description="税率填报 3%（小规模纳税人征收率），但未附小规模纳税人资格证明或3%专票",
        expected_verdict="不满足",
        expected_quote_hint="未附小规模纳税人资格证明",
        mutate=_mut_missing_tax_proof,
    ),
)


def _find_hint_pages(docx_path: Path, hint: str) -> list[int]:
    pages = parse_document(docx_path, doc_id="B")
    return [pg.page_no for pg in pages if hint and hint in pg.text]


def generate_benchmark_suite(
    out_dir: str | Path,
    *,
    filler_pages: int = 4,
    only_cases: set[str] | None = None,
) -> dict:
    """生成完整合成评测集（1 份招标 + 1 份全合规投标 + 10 份单缺陷 + 1 份多缺陷综合变体 + manifest.json）。"""
    root = Path(out_dir)
    root.mkdir(parents=True, exist_ok=True)

    reqs = build_tender_requirements()
    tender_path = root / "T_syn_sggk.docx"
    render_tender_docx(tender_path, reqs)

    gold_path = root / "T_syn_sggk_gold.json"
    gold_payload = {
        "doc_id": "T_SYN",
        "source_file": tender_path.name,
        "total_pages": len(parse_document(tender_path, doc_id="T_SYN")),
        "verified_at": "synthetic-ground-truth",
        "total_items": len(reqs),
        "adopted_count": len(reqs),
        "rejected_count": 0,
        "requirements": [
            {**r.model_dump(), "adopted": True, "note": ""} for r in reqs
        ],
    }
    gold_path.write_text(json.dumps(gold_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    base_ctx = build_baseline_context()
    cases: list[dict] = []

    def _build_case(case_id: str, filename: str, specs: list[DefectSpec]) -> None:
        if only_cases is not None and case_id not in only_cases:
            return
        ctx = copy.deepcopy(base_ctx)
        for sp in specs:
            sp.mutate(ctx)
        bid_path = root / filename
        render_bid_docx(ctx, bid_path, filler_pages=filler_pages)
        bid_pages = parse_document(bid_path, doc_id=case_id)

        defect_by_req = {sp.target_req_id: sp for sp in specs}
        expected_verdicts: dict[str, str] = {}
        for r in reqs:
            if r.req_id in defect_by_req:
                expected_verdicts[r.req_id] = defect_by_req[r.req_id].expected_verdict
            else:
                expected_verdicts[r.req_id] = "满足"

        injected_records = [
            {
                "defect_id": sp.defect_id,
                "req_id": sp.target_req_id,
                "category": sp.category,
                "defect_type": sp.defect_type,
                "description": sp.description,
                "expected_verdict": sp.expected_verdict,
                "expected_quote_hint": sp.expected_quote_hint,
                "actual_pages_in_bid": _find_hint_pages(bid_path, sp.expected_quote_hint),
            }
            for sp in specs
        ]
        cases.append(
            {
                "case_id": case_id,
                "bid_file": filename,
                "bid_pages": len(bid_pages),
                "defect_count": len(specs),
                "injected_defects": injected_records,
                "expected_verdicts": expected_verdicts,
            }
        )

    # 1. 100% 合规阴性对照（测误报率 FPR）
    _build_case("B00_clean", "B00_clean.docx", [])

    # 2. 10 份单缺陷变体（测各缺陷召回与归因）
    for sp in DEFECT_SPECS:
        _build_case(sp.defect_id, f"B_{sp.defect_id}.docx", [sp])

    # 3. 1 份多缺陷高难综合变体（B证过期 + 跨页假无偏离IP65 + 缺3%小规模纳税人证明）
    multi_specs = [
        next(s for s in DEFECT_SPECS if s.defect_id == "D05_expired_b_cert"),
        next(s for s in DEFECT_SPECS if s.defect_id == "D08_hidden_star_neg"),
        next(s for s in DEFECT_SPECS if s.defect_id == "D10_missing_tax_proof"),
    ]
    _build_case("B99_multi_hard", "B99_multi_hard.docx", multi_specs)

    manifest = {
        "suite_id": root.name,
        "tender_file": tender_path.name,
        "gold_file": gold_path.name,
        "requirement_count": len(reqs),
        "case_count": len(cases),
        "total_eval_points": len(cases) * len(reqs),
        "total_positive_defects": sum(c["defect_count"] for c in cases),
        "cases": cases,
    }
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest
