"""Real Ontario quote channels and the share of the auto market each one reaches.

Channels are assisted: the user opens the official quote flow, answers with the saved
profile, and imports the resulting quote with evidence. Nothing here submits forms.

``companies`` lists FSRA company names (see ``ontario_auto_market.json``) that the
channel can quote for auto. ``basis`` says how that mapping is known:
- ``official_site``: the insurer's own site sells online in Ontario (checked on
  ``verified_on``) and FSRA lists that site for the company.
- ``inferred``: ownership/brand mapping not printed by FSRA; treat as an estimate.
- ``named_partner``: the channel's public page names these insurers; the list is partial.
- ``upper_bound``: the most this channel type could reach; an individual broker
  represents only some of these companies.
"""

import json
from functools import cache
from pathlib import Path

VERIFIED_ON = "2026-12-17"

PROVIDERS = [
    {
        "id": "td",
        "quote_url": "https://www.tdinsurance.com/products-services/auto-car-insurance",
        "hosts": ["tdinsurance.com", "td.com"],
        "name": "TD Insurance",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.tdinsurance.com/products-services/auto-car-insurance",
        "companies": [
            "Security National Insurance Company",
            "TD General Insurance Company",
            "Primmum Insurance Company",
        ],
        "basis": "official_site",
    },
    {
        "id": "belairdirect",
        "quote_url": "https://www.belairdirect.com/on/en/vehicle/car-insurance/online-quote.html",
        "hosts": ["belairdirect.com"],
        "name": "belairdirect",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.belairdirect.com/on/en/vehicle/car-insurance.html",
        "companies": ["Belair Insurance Company Inc."],
        "basis": "official_site",
    },
    {
        "id": "desjardins",
        "quote_url": "https://clients.desjardinsgeneralinsurance.com/vehicle-quote/init/welcome?cs=au&mca=d&prv=on",
        "hosts": ["desjardinsgeneralinsurance.com", "desjardins.com"],
        "name": "Desjardins Insurance",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.desjardins.com/en/insurance/auto/ontario.html",
        "companies": [
            "Certas Home and Auto Insurance Company",
            "Certas Direct Insurance Company",
        ],
        "basis": "official_site",
        "note": "Online quotes are estimates; some purchases finish by phone.",
        "note_zh": "网上报价是估算，部分需电话完成购买。",
    },
    {
        "id": "cooperators",
        "quote_url": "https://insurance.cooperators.ca/quote/IRAuto_CG?lang=en",
        "hosts": ["cooperators.ca"],
        "name": "Co-operators",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.cooperators.ca/en/insurance/auto.aspx",
        "companies": ["Co-operators General Insurance Company"],
        "basis": "official_site",
    },
    {
        "id": "caa",
        "quote_url": "https://car-insurance.caasco.com/auto/intro",
        "hosts": ["caasco.com"],
        "name": "CAA Insurance",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.caasco.com/insurance/auto",
        "companies": ["CAA Insurance Company"],
        "basis": "official_site",
        "note": "CAA membership may be required for some discounts.",
        "note_zh": "部分折扣可能需要 CAA 会员。",
    },
    {
        "id": "allstate",
        "quote_url": "https://apps.allstate.ca/quickquote/common/landing.aspx",
        "hosts": ["allstate.ca"],
        "name": "Allstate",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.allstate.ca/car-insurance/ontario",
        "companies": ["Allstate Insurance Company of Canada"],
        "basis": "official_site",
    },
    {
        "id": "sonnet",
        "quote_url": "https://secure.sonnet.ca/#/quoting/auto/province",
        "hosts": ["sonnet.ca"],
        "name": "Sonnet",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.sonnet.ca/auto-insurance",
        "companies": ["Sonnet Insurance Company"],
        "basis": "official_site",
    },
    {
        "id": "aviva-direct",
        "quote_url": "https://myaviva.avivainsurance.ca/avivaquoter/bol/auto?lang=en",
        "hosts": ["avivainsurance.ca", "aviva.ca"],
        "name": "Aviva Direct",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://insurance.aviva.ca/car-insurance-ontario",
        "companies": ["S&Y Insurance Company"],
        "basis": "inferred",
        "note": "Online quote up to 2 vehicles / 2 drivers, model year 2007+; purchase "
        "finishes with an advisor. Underwriter named differently across Aviva pages.",
        "note_zh": "网上报价最多 2 辆车 / 2 名驾驶员，车型 2007 年及以后；需顾问完成购买。Aviva 各页面写的承保公司不一致。",
    },
    {
        "id": "rbc",
        "quote_url": "https://www1.myrbcsso.rbcinsurance.com/ada/quoter?productType=auto&lang=EN",
        "hosts": ["rbcinsurance.com"],
        "name": "RBC Insurance",
        "kind": "direct_online",
        "lines": ["auto", "home"],
        "url": "https://www.rbcinsurance.com/en-ca/auto-car-insurance/",
        "companies": ["Aviva General Insurance Company"],
        "basis": "inferred",
        "note": "RBC home and auto is owned by Aviva; underwriter mapping not confirmed.",
        "note_zh": "RBC 车房险业务归 Aviva 所有，承保公司对应关系未确认。",
    },
    {
        "id": "ratehub",
        "quote_url": "https://www.ratehub.ca/insurance/car/ontario",
        "hosts": ["ratehub.ca"],
        "name": "Ratehub",
        "kind": "comparison",
        "lines": ["auto", "home"],
        "url": "https://www.ratehub.ca/insurance/car/ontario",
        "companies": [
            "CAA Insurance Company",
            "Definity Insurance Company",
            "Gore Mutual Insurance Company",
        ],
        "basis": "named_partner",
        "note": "Page names Economical, CAA and Gore Mutual 'including' others; may pass "
        "you to a partner broker.",
        "note_zh": "页面点名 Economical、CAA、Gore Mutual 等合作公司（列表不完整），可能转给合作经纪人。",
    },
    {
        "id": "rates-ca",
        "quote_url": "https://rates.ca/insurance-quotes/auto/ontario",
        "hosts": ["rates.ca"],
        "name": "RATESDOTCA",
        "kind": "comparison",
        "lines": ["auto", "home"],
        "url": "https://rates.ca/insurance-quotes/auto/ontario",
        "companies": [],
        "basis": "named_partner",
        "note": "Claims 50+ partners; the partner list could not be read (automated access "
        "refused), so no coverage is counted.",
        "note_zh": "自称 50 多家合作公司，但合作名单无法读取（拒绝自动访问），不计入覆盖率。",
    },
    {
        "id": "broker",
        "name": "Independent broker (RIBO-licensed)",
        "kind": "broker",
        "lines": ["auto", "home"],
        "url": "https://www.ribo.com/consumer-information/licensee-directory-status/",
        "companies": [
            "Intact Insurance Company",
            "Jevco Insurance Company",
            "Aviva Insurance Company of Canada",
            "Traders General Insurance Company",
            "Definity Insurance Company",
            "Pembridge Insurance Company",
            "Pafco Insurance Company",
            "Dominion of Canada General Insurance Company (The)",
            "Wawanesa Mutual Insurance Company (The)",
            "Gore Mutual Insurance Company",
            "Echelon Insurance",
            "Zenith Insurance Company",
            "Unica Insurance Inc.",
            "Commonwell Mutual Insurance Group (The)",
            "SGI CANADA Insurance Services Ltd.",
            "Coachman Insurance Company",
            "Portage la Prairie Mutual Insurance Company (The)",
            "Optimum Insurance Company Inc.",
            "Zurich Insurance Company",
            "Chubb Insurance Company of Canada",
            "Farm Mutual Reinsurance Plan Inc. (on behalf of Ontario Mutuals)",
            "Heartland Farm Mutual Inc.",
            "Northbridge General Insurance Corporation",
            "Federated Insurance Company of Canada",
            "Facility Association",
        ],
        "basis": "upper_bound",
        "note": "Each brokerage represents only some of these insurers; ask which ones. "
        "FSRA reports independent brokers write about 54% of Ontario auto premium.",
        "note_zh": "每家经纪公司只代理其中部分保险公司，需问清代理哪些。FSRA 称独立经纪人约占安省车险保费的 54%。",
    },
]
for _p in PROVIDERS:
    _p.setdefault("quote_url", "")
    _p.setdefault("hosts", [])
    _p.setdefault("note", "")
    _p.setdefault("note_zh", _p["note"])
    _p["region"] = "CA-ON"
    _p["mode"] = "assisted_browser"
    _p["automation"] = "approval_gated_autofill" if _p["quote_url"] else "manual"
    _p["verified_on"] = VERIFIED_ON

CONFIRMED = {"official_site", "named_partner"}


@cache
def market():
    return json.loads(Path(__file__).with_name("ontario_auto_market.json").read_text())


def coverage(channel_ids=None):
    """Share of Ontario auto premium (FSRA, by company) reachable through channels.

    ``confirmed_pct`` counts only official-site and publicly named partner mappings;
    ``possible_pct`` also counts inferred mappings and the broker upper bound.
    """
    data = market()
    chosen = [p for p in PROVIDERS if channel_ids is None or p["id"] in set(channel_ids)]
    unknown = set(channel_ids or ()) - {p["id"] for p in chosen}
    if unknown:
        raise ValueError(f"Unknown channel: {min(unknown)}")
    reach = {}
    for p in chosen:
        for name in p["companies"]:
            reach.setdefault(name, []).append({"id": p["id"], "basis": p["basis"]})
    groups, confirmed, possible = {}, 0.0, 0.0
    for c in data["companies"]:
        via = reach.get(c["company"], [])
        is_confirmed = any(v["basis"] in CONFIRMED for v in via)
        confirmed += c["share_pct"] if is_confirmed else 0
        possible += c["share_pct"] if via else 0
        g = groups.setdefault(c["group"], {"group": c["group"], "share_pct": 0.0, "companies": []})
        g["share_pct"] += c["share_pct"]
        g["companies"].append({**c, "channels": [v["id"] for v in via], "confirmed": is_confirmed})
    rows = sorted(groups.values(), key=lambda g: -g["share_pct"])
    for g in rows:
        g["share_pct"] = round(g["share_pct"], 4)
        g["reached_pct"] = round(sum(c["share_pct"] for c in g["companies"] if c["channels"]), 4)
    return {
        "line": "auto",
        "year": data["year"],
        "source": data["source"],
        "fetched_on": data["fetched_on"],
        "market_total_pct": round(sum(c["share_pct"] for c in data["companies"]), 2),
        "channels": [p["id"] for p in chosen],
        "confirmed_pct": round(confirmed, 2),
        "possible_pct": round(possible, 2),
        "groups": rows,
        "home_note": "No public per-insurer Ontario home insurance share was found; "
        "home coverage is listed per channel only.",
    }


def plan(case):
    p = case.profile
    missing = []
    for field, value in [
        ("postal_code", p.postal_code),
        ("applicant", p.applicant),
        ("drivers", p.drivers),
        ("vehicles", p.vehicles),
        ("home", p.home),
    ]:
        if not value:
            missing.append(field)
    return {
        "profile_revision": p.revision(),
        "missing_sections": missing,
        "state": "missing_information" if missing else "ready_for_browser_handoff",
        "providers": PROVIDERS,
        "coverage": {k: v for k, v in coverage().items() if k != "groups"},
        "note": "Provider forms may require additional facts. No data has been sent.",
    }
