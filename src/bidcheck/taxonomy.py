"""招投标合规核验项分类体系（W1 定稿：四大维度 18 类核心核验项 + 兜底类）。

用途：
1. 条款抽取（extract）：约束 LLM 输出规范化的 category，避免自由发挥导致统计口径碎片化。
2. 核验路由（judge）：明确每类核验项优先走规则引擎（rule）、语义推理（llm）还是混合（rule+llm）。
3. 缺陷注入与评测（eval）：按类别组织合成缺陷模板，并支持分维度统计召回率与误报率。
"""

from __future__ import annotations

from dataclasses import dataclass

from bidcheck.schema import CheckMode


@dataclass(frozen=True)
class CategorySpec:
    code: str  # 稳定英文编码，便于配置与缺陷注入引用
    name: str  # 标准中文类别名（写入 Requirement.category）
    group: str  # 所属评审维度
    default_disqualifying: bool  # 常规公开招标中不满足时是否默认废标/否决
    check_mode: CheckMode  # 推荐核验分工：rule / llm / rule+llm
    definition: str  # 核验内容定义
    typical_cues: str  # 招标文件常见线索词
    notes: str = ""  # 核验边界说明（如图像签章局限）


CATEGORIES: tuple[CategorySpec, ...] = (
    # ---- 一、商务与报价红线 ----
    CategorySpec(
        code="price_cap",
        name="报价限价",
        group="商务与报价",
        default_disqualifying=True,
        check_mode=CheckMode.RULE,
        definition="投标总报价、分项限价或单价不得超过最高投标限价（拦标价/预算控制价），且报价唯一。",
        typical_cues="最高投标限价、拦标价、采购预算、控制价、唯一有效报价、超过最高限价的其投标将被否决",
        notes="规则引擎提取金额统一换算为「元」后比对，并检查是否存在多个矛盾总价。",
    ),
    CategorySpec(
        code="price_consistency",
        name="报价算术与大小写",
        group="商务与报价",
        default_disqualifying=False,
        check_mode=CheckMode.RULE,
        definition="投标函大写金额与小写金额一致，开标一览表总价与分项报价表/工程量清单合价勾稽一致，无漏报负值。",
        typical_cues="大写金额与小写金额不一致、算术错误修正、分项报价合计、单价与合价",
        notes="法定规则通常以大写为准修正，但若招标文件约定拒绝修正或修正后超限价则触发否决。",
    ),
    CategorySpec(
        code="bid_validity",
        name="投标有效期",
        group="商务与报价",
        default_disqualifying=True,
        check_mode=CheckMode.RULE,
        definition="投标文件承诺的投标有效期不少于招标文件规定的日历天数或截止日期。",
        typical_cues="投标有效期、自投标截止之日起、不少于90日历天、有效期不足",
        notes="规则引擎提取承诺天数或起止日期，与招标要求做数值/日期下限比对。",
    ),
    CategorySpec(
        code="bid_bond",
        name="投标保证金",
        group="商务与报价",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="按规定金额、允许形式（转账/银行保函/电子保函）、基本户来源及截止时间提交投标保证金。",
        typical_cues="投标保证金、基本账户转出、银行保函、担保机构、保证金有效期",
        notes="金额与有效期走规则比对；保函受益人、基本户一致性与凭证完整性由 LLM 核验。",
    ),
    CategorySpec(
        code="schedule",
        name="工期与交货期",
        group="商务与报价",
        default_disqualifying=True,
        check_mode=CheckMode.RULE,
        definition="承诺的施工工期、货物交货期或服务期限满足且不超过招标文件要求。",
        typical_cues="计划工期、交货期、服务期限、完工日期、日历天、不得超过",
        notes="统一折算日历天或比对最晚交付日期，承诺值 > 上限判为不满足。",
    ),
    CategorySpec(
        code="warranty",
        name="质保与缺陷责任期",
        group="商务与报价",
        default_disqualifying=True,
        check_mode=CheckMode.RULE,
        definition="承诺的质量保证期、缺陷责任期或免费运维期不低于招标文件规定下限。",
        typical_cues="质量保证期、质保期、缺陷责任期、免费维保期、个月、年",
        notes="统一折算为月数比对，承诺值 < 下限判为不满足。",
    ),
    CategorySpec(
        code="payment_terms",
        name="付款与结算响应",
        group="商务与报价",
        default_disqualifying=False,
        check_mode=CheckMode.LLM,
        definition="对付款节点、结算方式、税率发票、履约担保等商务条款实质性响应，无附加先决条件或负偏离。",
        typical_cues="付款方式、结算办法、增值税专用发票、履约保证金、商务条款偏离",
        notes="若招标文件将付款条件标为实质性/★条款，抽取时 is_disqualifying 置为 True。",
    ),
    # ---- 二、主体资格与信誉 ----
    CategorySpec(
        code="entity_license",
        name="营业执照与主体资格",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="具备独立法人或其他组织资格、有效营业执照（统一社会信用代码）及基本存款账户信息。",
        typical_cues="独立法人、营业执照、统一社会信用代码、事业单位法人证书、有效期内",
        notes="证照有效期与开标日比对走规则；主体名称一致性与经营资格语义走 LLM。",
    ),
    CategorySpec(
        code="qualification_cert",
        name="资质与许可证书",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="具备国家或行业规定的企业资质等级、安全生产许可证、生产/经营许可、3C 或权威检测认证。",
        typical_cues="施工总承包、专业承包、资质等级、安全生产许可证、制造许可证、强制性认证",
        notes="证书有效期走规则比对；资质专业类别、等级高低（如壹级≥贰级≥叁级）由规则词典+LLM 协同判断。",
    ),
    CategorySpec(
        code="financial_status",
        name="财务要求",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="提供规定年度经会计师事务所审计的财务报告，或满足净资产、资产负债率、营运资金等财务门槛。",
        typical_cues="经审计的财务报告、资产负债表、利润表、现金流量表、财务状况良好、净资产",
        notes="审计报告覆盖年份完整性与数值门槛走规则；审计意见类型与成立不足年限说明走 LLM。",
    ),
    CategorySpec(
        code="past_performance",
        name="类似业绩",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="满足规定时间窗口内的类似项目业绩数量、单项规模/金额要求，并附齐合同、中标通知书或验收证明。",
        typical_cues="近三年、类似业绩、单项合同金额、中标通知书、合同协议书、竣工验收报告",
        notes="仅抽取作为资格门槛的业绩要求（加分业绩不抽取）；时间窗口、金额与份数走规则，标的相似度与附件齐全性走 LLM。",
    ),
    CategorySpec(
        code="credit_standing",
        name="信誉与无重大违法",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.LLM,
        definition="未被列入失信被执行人、重大税收违法、政府采购严重违法失信名单，无骗取中标或严重违约记录并附声明。",
        typical_cues="信用中国、中国政府采购网、失信被执行人、重大违法记录、行贿犯罪、投标资格被暂停",
        notes="核验信用查询截图文本/网页记录与无重大违法书面声明是否齐全且无负面记录。",
    ),
    CategorySpec(
        code="consortium_subcontract",
        name="联合体与分包限制",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.LLM,
        definition="符合是否接受联合体投标的规定（若接受须附联合体协议书并明确牵头人及分工），遵守主体工程禁止分包/转包要求。",
        typical_cues="本次招标不接受联合体、联合体协议书、牵头人、分包、转包",
        notes="检查投标主体形态是否违反联合体禁令，或拟分包内容是否触碰关键工作禁令。",
    ),
    CategorySpec(
        code="conflict_integrity",
        name="关联关系与廉洁承诺",
        group="主体资格与信誉",
        default_disqualifying=True,
        check_mode=CheckMode.LLM,
        definition="单位负责人为同一人或存在控股/管理关系的不同单位不得同标段投标声明，与招标人/监理无利害关系及反串标廉洁承诺。",
        typical_cues="单位负责人为同一人、控股、管理关系、利害关系、不串通投标、廉洁承诺书",
        notes="单份投标文件内重点核验关联关系披露表与独立投标/廉洁承诺函是否按要求签署响应。",
    ),
    # ---- 三、人员配置 ----
    CategorySpec(
        code="key_personnel",
        name="项目经理与关键人员",
        group="人员配置",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="拟派项目经理/项目负责人及技术负责人的注册执业资格、安全考核 B 证、职称、社保证明与无在建项目承诺。",
        typical_cues="项目经理、项目负责人、注册建造师、安全生产考核合格证书、B证、无在建、社保证明",
        notes="注册证/B证有效期与社保缴纳月数走规则；专业等级匹配及无在建承诺走 LLM。",
    ),
    # ---- 四、形式要件与技术响应 ----
    CategorySpec(
        code="signature_authorization",
        name="签章与授权委托",
        group="形式与技术响应",
        default_disqualifying=True,
        check_mode=CheckMode.LLM,
        definition="投标函、开标一览表等规定位置由法定代表人或委托代理人签字并加盖单位公章；授权签署须附有效法定代表人身份证明及授权委托书。",
        typical_cues="法定代表人或其委托代理人、签字、加盖单位公章、法定代表人身份证明、授权委托书",
        notes="纯文本通道仅核验落款姓名、授权委托链条及委托期限；实体印章与手写签名真伪无法仅凭文本确认，缺失文本线索或需看图时应如实提示人工复核图像。",
    ),
    CategorySpec(
        code="star_technical",
        name="★号实质性技术条款",
        group="形式与技术响应",
        default_disqualifying=True,
        check_mode=CheckMode.HYBRID,
        definition="技术规范书中带 ★ / * / ▲ 等实质性标记或明确不可负偏离的关键技术指标、性能参数、强制标准及权威检测报告要求。",
        typical_cues="★、*、实质性要求、负偏离将被否决、国家强制性标准、检测报告、≥、≤",
        notes="含明确数值上下限的指标辅助规则比对；复杂技术方案描述与证明材料核对走 LLM，严防偏离表谎报「无偏离」而正文参数实为负偏离。",
    ),
    CategorySpec(
        code="deviation_completeness",
        name="偏离表与承诺函完整性",
        group="形式与技术响应",
        default_disqualifying=True,
        check_mode=CheckMode.LLM,
        definition="投标函、开标一览表、技术/商务偏离表及招标文件点名要求的各类专项承诺书齐全，格式合规且无附条件保留。",
        typical_cues="投标文件格式、技术偏离表、商务偏离表、承诺书、未按规定格式填写、附有招标人不能接受的条件",
        notes="核验核心组成文件是否缺失、偏离表是否漏项或前后自相矛盾。",
    ),
)

FALLBACK_CATEGORY = CategorySpec(
    code="other_substantive",
    name="其他实质性条款",
    group="形式与技术响应",
    default_disqualifying=True,
    check_mode=CheckMode.LLM,
    definition="不属于上述 18 类但招标文件明确规定不满足将导致废标/否决或必须实质性响应的特殊要求（如样品递交、踏勘回执、保密或信创名录要求）。",
    typical_cues="否决其投标、作废标处理、实质性响应、样品、现场踏勘、保密协议",
    notes="兜底类别，防止罕见行业特定否决项在结构化抽取时被丢弃或强行错分。",
)

ALL_CATEGORIES: tuple[CategorySpec, ...] = (*CATEGORIES, FALLBACK_CATEGORY)
CATEGORY_BY_NAME: dict[str, CategorySpec] = {c.name: c for c in ALL_CATEGORIES}
CATEGORY_BY_CODE: dict[str, CategorySpec] = {c.code: c for c in ALL_CATEGORIES}

# 兼容简写别名（包括前端演示原型 web/index.html 已使用的简短名称及常见模型同义词）
CATEGORY_ALIASES: dict[str, str] = {
    "报价要求": "报价限价",
    "最高限价": "报价限价",
    "算术修正": "报价算术与大小写",
    "大小写一致": "报价算术与大小写",
    "保证金": "投标保证金",
    "工期": "工期与交货期",
    "交货期": "工期与交货期",
    "服务期": "工期与交货期",
    "缺陷责任期": "质保与缺陷责任期",
    "质保期": "质保与缺陷责任期",
    "付款方式": "付款与结算响应",
    "营业执照": "营业执照与主体资格",
    "主体资格": "营业执照与主体资格",
    "资格条件": "资质与许可证书",
    "资质要求": "资质与许可证书",
    "企业资质": "资质与许可证书",
    "财务状况": "财务要求",
    "业绩要求": "类似业绩",
    "企业业绩": "类似业绩",
    "信誉要求": "信誉与无重大违法",
    "无重大违法": "信誉与无重大违法",
    "联合体": "联合体与分包限制",
    "分包限制": "联合体与分包限制",
    "关联关系": "关联关系与廉洁承诺",
    "围串标": "关联关系与廉洁承诺",
    "项目经理": "项目经理与关键人员",
    "人员要求": "项目经理与关键人员",
    "拟派人员": "项目经理与关键人员",
    "签章": "签章与授权委托",
    "签字盖章": "签章与授权委托",
    "授权委托": "签章与授权委托",
    "★号条款": "★号实质性技术条款",
    "星号条款": "★号实质性技术条款",
    "技术条款": "★号实质性技术条款",
    "偏离表": "偏离表与承诺函完整性",
    "形式要件": "偏离表与承诺函完整性",
    "其他": "其他实质性条款",
}


def normalize_category(raw: str) -> str:
    """将模型输出或外部标注的类别名归一化为标准 18+1 类中文名称。"""
    cleaned = raw.strip()
    if cleaned in CATEGORY_BY_NAME:
        return cleaned
    if cleaned in CATEGORY_BY_CODE:
        return CATEGORY_BY_CODE[cleaned].name
    if cleaned in CATEGORY_ALIASES:
        return CATEGORY_ALIASES[cleaned]
    for alias, target in CATEGORY_ALIASES.items():
        if alias in cleaned:
            return target
    return FALLBACK_CATEGORY.name


def get_category_spec(category: str) -> CategorySpec:
    """根据类别名称或别名获取对应的 CategorySpec。"""
    norm = normalize_category(category)
    return CATEGORY_BY_NAME[norm]


def format_taxonomy_for_prompt() -> str:
    """生成嵌入抽取 Prompt 的紧凑类别对照说明。"""
    lines: list[str] = []
    for idx, c in enumerate(ALL_CATEGORIES, start=1):
        dq = "常为废标项" if c.default_disqualifying else "视原文明示"
        lines.append(f"{idx}. {c.name}（{dq}）：{c.definition}")
    return "\n".join(lines)
