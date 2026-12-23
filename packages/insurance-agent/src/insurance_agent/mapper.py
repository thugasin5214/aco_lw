"""Propose values for provider form fields from the saved profile.

Proposals are suggestions shown to the user before anything is typed. A field with no
matching fact is left for the user; consent-like fields are never proposed.
"""

import re
from datetime import date

from .models import CaseInput

CONSENT = re.compile(
    r"consent|agree|terms|privacy|authori[sz]|accept|acknowledge|credit (check|score|report)|"
    r"marketing|newsletter|consens|j'accepte|autoris",
    re.IGNORECASE,
)
# Buttons the runner refuses to press even with approval.
FORBIDDEN_BUTTON = re.compile(
    r"\b(buy|purchase|pay|payment|checkout|bind|sign (now|policy)|e-?sign|complete (my )?purchase|"
    r"acheter|payer|souscrire)\b",
    re.IGNORECASE,
)
ADVANCE_BUTTON = re.compile(
    r"\b(next|continue|get (my |a |your )?(quote|price|rate)s?|see (my )?(quote|price)|"
    r"calculate|submit|start|let's go|get started|suivant|continuer|commencer|obtenir)\b",
    re.IGNORECASE,
)

# (fact key, label pattern). First match wins, so specific patterns come first.
RULES = [
    ("email", r"e-?mail|courriel"),
    ("phone", r"phone|t[ée]l[ée]phone|mobile|cell"),
    ("postal_code", r"postal|zip|code postal"),
    ("province", r"province|territory|territoire"),
    ("effective_date", r"take effect|start date|effective|policy (to )?start|coverage start|begin"),
    ("first_name", r"first name|given name|pr[ée]nom"),
    ("last_name", r"last name|surname|family name|nom de famille"),
    ("full_name", r"^(full )?name$|your name|nom complet"),
    ("vehicle_year", r"(vehicle|car|model) year|year of (the |your )?(vehicle|car)"),
    ("vehicle_make", r"\bmake\b|manufacturer|marque"),
    ("vehicle_model", r"\bmodel\b|mod[èe]le"),
    (
        "annual_km",
        r"(annual|per year|yearly|each year).*(km|kilomet)|(km|kilomet).*(annual|per year|year)",
    ),
    ("commute_km", r"commute|one[- ]way|to (work|school)"),
    ("winter_tires", r"winter tire|pneus d.hiver"),
    ("commercial_use", r"commercial|business use|delivery|rideshare|uber"),
    ("vehicle_ownership", r"(own|lease|finance).*(vehicle|car)|ownership"),
    ("licence_class", r"licen[cs]e (class|type)|type of licen|class of licen"),
    ("driver_age", r"\bage\b|how old"),
    ("home_year_built", r"year built|built in|construction year|ann[ée]e de construction"),
    ("home_area", r"square (feet|footage)|sq\.? ?ft|living area|superficie"),
    ("home_storeys", r"storeys|stories|floors|[ée]tages"),
    ("home_type", r"type of (home|dwelling|property)|dwelling type|occupancy"),
    ("address", r"address|adresse|street"),
    ("current_insurer", r"current (insurer|insurance company|provider)|insured with"),
]
RULES = [(k, re.compile(p, re.IGNORECASE)) for k, p in RULES]
AUTOCOMPLETE = {
    "given-name": "first_name",
    "family-name": "last_name",
    "name": "full_name",
    "email": "email",
    "tel": "phone",
    "postal-code": "postal_code",
    "street-address": "address",
    "address-line1": "address",
}


def _yes_no(value):
    if value in (True, "true", "yes"):
        return "Yes"
    if value in (False, "false", "no"):
        return "No"
    return None


def facts(case: CaseInput) -> dict:
    p = case.profile
    a, home = p.applicant or {}, p.home or {}
    d = p.drivers[0] if p.drivers else {}
    v = p.vehicles[0] if p.vehicles else {}
    name = str(a.get("name") or "").split()
    postal = p.postal_code
    out = {
        "postal_code": f"{postal[:3]} {postal[3:]}" if len(postal) == 6 else postal,
        "province": "Ontario",
        "effective_date": p.effective_date,
        "first_name": name[0] if len(name) > 1 else None,
        "last_name": " ".join(name[1:]) if len(name) > 1 else None,
        "full_name": a.get("name"),
        "email": a.get("email"),
        "phone": a.get("phone"),
        "address": home.get("address"),
        "vehicle_year": v.get("year"),
        "vehicle_make": v.get("make"),
        "vehicle_model": v.get("model"),
        "annual_km": v.get("annual_km"),
        "commute_km": v.get("commute_km"),
        "winter_tires": _yes_no(v.get("winter_tires")),
        "commercial_use": _yes_no(v.get("commercial_use")),
        "vehicle_ownership": v.get("ownership"),
        "licence_class": d.get("licence_class"),
        "driver_age": d.get("age"),
        "home_year_built": home.get("year_built"),
        "home_area": home.get("area_sq_ft"),
        "home_storeys": home.get("storeys"),
        "home_type": home.get("type"),
        "current_insurer": a.get("current_auto_insurer"),
    }
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def normalize_label(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (text or "").lower()).strip()[:160]


def _format_date(value: date, field: dict) -> str:
    hint = (field.get("placeholder") or "").lower()
    if field["kind"] == "date" or not hint:
        return value.isoformat()
    if "dd/mm" in hint or "jj/mm" in hint:
        return value.strftime("%d/%m/%Y")
    if "mm/dd" in hint:
        return value.strftime("%m/%d/%Y")
    return value.isoformat()


def _match_option(value, options):
    text = str(value).strip().lower()
    labels = [(o, (o.get("label") or "").strip().lower()) for o in options]
    for o, label in labels:
        if label == text:
            return o
    for o, label in labels:
        if text and (label.startswith(text) or text in label.split()):
            return o
    return None


def propose(snapshot: dict, case: CaseInput, answers: dict) -> list[dict]:
    """One proposal per field: value, source and whether the user must decide."""
    known = facts(case)
    proposals = []
    for f in snapshot["fields"]:
        label = " ".join(x for x in (f.get("question"), f.get("label")) if x)
        item = {"field": f["id"], "label": label or f.get("name") or f["kind"], "kind": f["kind"]}
        item["options"] = f.get("options", [])
        if f.get("value") not in (None, "", False) and f["kind"] not in ("listbox",):
            item.update(value=None, source="already_filled", current=f.get("value"))
            proposals.append(item)
            continue
        if CONSENT.search(label) and f["kind"] in ("checkbox", "switch", "radio"):
            item.update(value=None, source="consent")
            proposals.append(item)
            continue
        if f["kind"] == "listbox":
            item.update(value=None, source="choose")
            proposals.append(item)
            continue
        key = AUTOCOMPLETE.get(f.get("autocomplete", ""))
        if key is None:
            key = next((k for k, rx in RULES if rx.search(label or f.get("name", ""))), None)
        value, source = None, "ask"
        remembered = answers.get(normalize_label(label))
        if remembered is not None:
            value, source = remembered, "remembered"
        elif key and key in known:
            value, source = known[key], "profile"
            item["fact"] = key
        if value is not None and isinstance(value, date):
            value = _format_date(value, f)
        if value is not None and f["kind"] == "dropdown" and isinstance(value, bool):
            value = "Yes" if value else "No"
        if value is not None and f["kind"] in ("select", "radio"):
            option = _match_option(value, item["options"])
            if option is None:
                item["unmatched"] = str(value)
                value, source = None, "ask"
            else:
                value = option.get("label")
        if value is not None and f["kind"] in ("checkbox", "switch"):
            value = {"Yes": True, "No": False}.get(value, value)
            if not isinstance(value, bool):
                value, source = None, "ask"
        item.update(value=value if value is None or isinstance(value, bool) else str(value))
        item["source"] = source
        proposals.append(item)
    return proposals


def advance_button(snapshot: dict):
    for b in snapshot["buttons"]:
        if (
            b["kind"] == "button"
            and ADVANCE_BUTTON.search(b["text"])
            and not FORBIDDEN_BUTTON.search(b["text"])
        ):
            return b["id"]
    return None
