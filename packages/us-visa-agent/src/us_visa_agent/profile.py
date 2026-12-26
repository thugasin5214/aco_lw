"""Applicant profile: the answers the DS-160 and the AIS profile ask for, grouped like the DS-160.

The profile is a plain {section: {field: value}} dict so the UI and the local agent can both edit
it. `FIELDS` drives the form, `missing()` lists what is still empty, `checklist()` builds the
document list for a visa category.
"""

from __future__ import annotations

# section -> [(field, English label, Chinese label, required)]
FIELDS: dict[str, list[tuple[str, str, str, bool]]] = {
    "personal": [
        ("surname", "Surname (as in passport)", "姓（与护照一致）", True),
        ("given_names", "Given names", "名", True),
        ("native_name", "Full name in native alphabet", "母语姓名", False),
        ("other_names", "Other names used", "曾用名", False),
        ("sex", "Sex", "性别", True),
        ("marital_status", "Marital status", "婚姻状况", True),
        ("date_of_birth", "Date of birth (YYYY-MM-DD)", "出生日期", True),
        ("birth_city", "City of birth", "出生城市", True),
        ("birth_country", "Country of birth", "出生国家", True),
        ("nationality", "Nationality", "国籍", True),
        ("other_nationalities", "Other nationalities / PR elsewhere", "其他国籍 / 永居", False),
        ("national_id", "National ID number", "身份证号", False),
    ],
    "passport": [
        ("number", "Passport number", "护照号", True),
        ("book_number", "Passport book number", "护照本号", False),
        ("issuing_country", "Issuing country", "签发国", True),
        ("issue_place", "Place of issue", "签发地", True),
        ("issue_date", "Issue date", "签发日期", True),
        ("expiry_date", "Expiry date", "有效期至", True),
        ("lost_passports", "Ever lost a passport?", "护照遗失记录", False),
    ],
    "contact": [
        ("home_address", "Home address", "住址", True),
        ("mailing_address", "Mailing address (if different)", "邮寄地址", False),
        ("phone", "Primary phone", "电话", True),
        ("email", "Email", "邮箱", True),
        ("social_media", "Social media handles (last 5 years)", "社交媒体账号（近 5 年）", True),
    ],
    "canada_status": [
        ("status", "Status in Canada (PR / study / work / visitor)", "在加身份", True),
        ("document_number", "PR card / permit number", "PR 卡 / 许可编号", False),
        ("document_expiry", "Status expiry", "身份有效期", False),
    ],
    "trip": [
        ("visa_category", "Visa category (B1/B2, F-1, J-1, H-1B ...)", "签证类别", True),
        ("purpose", "Purpose of trip", "赴美目的", True),
        ("arrival_date", "Intended arrival date", "计划入境日期", True),
        ("length_of_stay", "Length of stay", "停留时间", True),
        ("us_address", "Address in the US", "在美地址", True),
        ("payer", "Who pays for the trip", "费用承担人", True),
        ("companions", "Travel companions", "同行人", False),
    ],
    "us_contact": [
        ("name", "US contact person or organization", "在美联系人 / 机构", True),
        ("relationship", "Relationship", "关系", True),
        ("address", "Address", "地址", True),
        ("phone", "Phone", "电话", True),
    ],
    "family": [
        ("father", "Father: name, date of birth, in the US?", "父亲：姓名、生日、是否在美", True),
        ("mother", "Mother: name, date of birth, in the US?", "母亲：姓名、生日、是否在美", True),
        ("spouse", "Spouse: name, date / place of birth, address", "配偶信息", False),
        ("relatives_in_us", "Immediate relatives in the US", "在美直系亲属", False),
    ],
    "work_education": [
        ("occupation", "Primary occupation", "职业", True),
        ("employer", "Current employer / school, address, phone", "现工作单位 / 学校", True),
        ("start_date", "Start date", "入职 / 入学日期", True),
        ("monthly_income", "Monthly income (local currency)", "月收入", False),
        ("duties", "Duties", "工作内容", True),
        ("previous_employers", "Previous employers (last 5 years)", "过往雇主（近 5 年）", False),
        ("education", "Schools attended (secondary and above)", "教育经历", True),
        ("languages", "Languages spoken", "语言", True),
        ("countries_visited", "Countries visited in the last 5 years", "近 5 年去过的国家", True),
    ],
    "us_history": [
        ("previous_visits", "Previous US visits (dates, length)", "以往赴美记录", True),
        ("previous_visa", "Previous US visa (number, date)", "以往美签", False),
        ("refusals", "Ever refused a US visa / entry?", "被拒签 / 拒入境记录", True),
        ("immigrant_petition", "Ever had an immigrant petition filed?", "移民申请记录", True),
    ],
    "security": [
        ("all_no", "All security / background questions answered No", "安全背景问题全部为否", True),
        ("notes", "Anything to explain", "需要说明的情况", False),
    ],
    "ds160": [
        ("location", "Interview location", "面谈地点", True),
        ("application_id", "DS-160 application ID", "DS-160 申请号", False),
        ("confirmation_number", "DS-160 confirmation (barcode) number", "DS-160 确认号", False),
        ("photo_ok", "Photo meets requirements", "照片符合要求", False),
    ],
}

SECTION_LABELS = {
    "personal": ("Personal", "个人信息"),
    "passport": ("Passport", "护照"),
    "contact": ("Contact", "联系方式"),
    "canada_status": ("Status in Canada", "在加身份"),
    "trip": ("Trip", "行程"),
    "us_contact": ("US contact", "在美联系人"),
    "family": ("Family", "家庭"),
    "work_education": ("Work & education", "工作与教育"),
    "us_history": ("US travel history", "赴美记录"),
    "security": ("Security questions", "安全问题"),
    "ds160": ("DS-160", "DS-160"),
}

COMMON_DOCS = [
    (
        "Passport valid at least 6 months beyond the stay (unless exempt)",
        "护照（停留期后仍有 6 个月以上有效期，豁免国家除外）",
    ),
    ("Appointment confirmation letter", "面谈预约确认信"),
    ("DS-160 confirmation page with barcode", "DS-160 确认页（带条形码）"),
    ("MRV fee receipt", "MRV 签证费收据"),
    ("Proof of status in Canada (PR card / permit)", "在加身份证明（PR 卡 / 学签 / 工签）"),
    ("One photo meeting the requirements, if the post asks", "符合要求的照片一张（领馆要求时）"),
    ("Previous US visas and passports", "旧护照与以往美签"),
]
CATEGORY_DOCS = {
    "B": [
        (
            "Trip purpose: itinerary, invitation or conference letter",
            "行程目的：行程单、邀请函或会议信",
        ),
        (
            "Ties to Canada: employment letter, lease / property, family",
            "与加拿大的联系：在职证明、租约 / 房产、家庭",
        ),
        (
            "Funds: bank statements, pay stubs, notices of assessment",
            "资金：银行流水、工资单、税单（NOA）",
        ),
    ],
    "F": [
        ("Form I-20 signed", "已签字的 I-20"),
        ("SEVIS I-901 fee receipt", "SEVIS I-901 缴费收据"),
        ("Admission letter, transcripts, test scores", "录取信、成绩单、考试成绩"),
        ("Funding proof matching the I-20", "与 I-20 一致的资金证明"),
    ],
    "J": [
        ("Form DS-2019", "DS-2019"),
        ("SEVIS I-901 fee receipt", "SEVIS I-901 缴费收据"),
        ("Program / sponsor letter and funding", "项目 / 担保方信件与资金证明"),
    ],
    "H": [
        ("Form I-797 approval notice", "I-797 批准通知"),
        ("Employer letter, petition copy, recent pay stubs", "雇主信、申请材料副本、近期工资单"),
        ("Resume and degree certificates", "简历与学位证"),
    ],
    "L": [
        ("Form I-797 (or I-129S for blanket L)", "I-797（blanket L 用 I-129S）"),
        (
            "Employer letters (US and Canada), proof of 1 year with the company",
            "中美两地雇主信、在公司满一年的证明",
        ),
    ],
    "O": [
        ("Form I-797 approval notice", "I-797 批准通知"),
        ("Petition copy and evidence of extraordinary ability", "申请材料副本与杰出能力证据"),
    ],
}


def missing(data: dict) -> list[dict]:
    out = []
    for section, fields in FIELDS.items():
        values = data.get(section) or {}
        for key, en, zh, required in fields:
            v = values.get(key)
            if required and (v is None or (isinstance(v, str) and not v.strip())):
                out.append({"field": f"{section}.{key}", "label": en, "label_zh": zh})
    return out


def merge(data: dict, updates: dict) -> dict:
    """Apply {"section.field": value} or {section: {field: value}} updates; unknown keys refused."""
    out = {s: dict(v) for s, v in data.items() if isinstance(v, dict)}
    flat: dict[str, object] = {}
    for k, v in updates.items():
        if isinstance(v, dict) and k in FIELDS:
            flat.update({f"{k}.{f}": x for f, x in v.items()})
        else:
            flat[k] = v
    for path, value in flat.items():
        section, _, key = path.partition(".")
        if section not in FIELDS or key not in {f[0] for f in FIELDS[section]}:
            raise ValueError(f"unknown profile field {path}")
        if value is None or value == "":
            out.get(section, {}).pop(key, None)
        else:
            out.setdefault(section, {})[key] = value
    return out


def checklist(category: str, zh: bool = False) -> list[str]:
    c = (category or "").strip().upper()
    key = c[:1] if c else "B"
    extra = CATEGORY_DOCS.get(key, [])
    return [x[1] if zh else x[0] for x in COMMON_DOCS + extra]


def form() -> list[dict]:
    """The form layout for the UI."""
    return [
        {
            "section": s,
            "label": SECTION_LABELS[s][0],
            "label_zh": SECTION_LABELS[s][1],
            "fields": [
                {"key": k, "label": en, "label_zh": zh, "required": req}
                for k, en, zh, req in fields
            ],
        }
        for s, fields in FIELDS.items()
    ]
