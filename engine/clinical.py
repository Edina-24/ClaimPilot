"""Medical-necessity and length-of-stay validation against the guideline table."""
import json
import os
from .utils import parse_date

_GUIDE_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "guidelines.json")
with open(_GUIDE_PATH, encoding="utf-8") as f:
    GUIDELINES = json.load(f)


def match_guideline(fields):
    text = " ".join(str(fields.get(k, {}).get("value", "")) for k in ("diagnosis", "procedure")).lower()
    best, best_hits = None, 0
    for g in GUIDELINES["procedures"]:
        hits = sum(1 for k in g["keywords"] if k in text)
        if hits > best_hits:
            best, best_hits = g, hits
    return best, (min(0.95, 0.6 + 0.15 * best_hits) if best else 0.0)


def length_of_stay(fields):
    a = parse_date(fields.get("admission_date", {}).get("value"))
    d = parse_date(fields.get("discharge_date", {}).get("value"))
    if a and d:
        return (d - a).days
    return None


def validate(extracted):
    fields = extracted["fields"]
    full_text = extracted.get("full_text", "").lower()
    g, match_conf = match_guideline(fields)
    los = length_of_stay(fields)
    checks = []
    result = {"guideline": g, "match_confidence": round(match_conf, 2), "los": los, "checks": checks}
    if not g:
        checks.append({"name": "Guideline match", "status": "warn",
                       "detail": "No matching entry in the guideline table for the stated diagnosis/procedure; manual clinical review needed.",
                       "ref": GUIDELINES["name"]})
        return result
    checks.append({"name": "Guideline match", "status": "pass",
                   "detail": f"Matched '{g['name']}' ({g['code']}) with {int(match_conf * 100)}% confidence.", "ref": g["guideline_ref"]})
    # Length of stay
    if los is None:
        checks.append({"name": "Length of stay", "status": "warn", "detail": "Admission/discharge dates not available; LOS cannot be validated.", "ref": g["code"]})
    elif los > g["los_max"]:
        excess = los - g["los_max"]
        checks.append({"name": "Length of stay", "status": "fail",
                       "detail": f"LOS {los} day(s) exceeds guideline range {g['los_min']}-{g['los_max']} days by {excess} day(s). Clinical justification for extended stay required.",
                       "ref": f"{g['code']} · {g['guideline_ref']}", "excess_days": excess})
    elif los < g["los_min"]:
        checks.append({"name": "Length of stay", "status": "warn",
                       "detail": f"LOS {los} day(s) is shorter than guideline minimum {g['los_min']} days - check if admission was required (possible OPD/day-care case).",
                       "ref": g["code"]})
    else:
        checks.append({"name": "Length of stay", "status": "pass",
                       "detail": f"LOS {los} day(s) within guideline range {g['los_min']}-{g['los_max']} days.", "ref": g["code"]})
    # Medical necessity indicators
    found = [k for k in g["necessity_indicators"] if k in full_text]
    negations = ["well hydrated", "vitals stable", "no breathing difficulty", "patient request", "desires aesthetic"]
    negs = [n for n in negations if n in full_text]
    if "discharge_summary" not in extracted.get("doc_types", []):
        checks.append({"name": "Medical necessity", "status": "warn",
                       "detail": "Discharge summary not yet received - necessity assessed on pre-auth notes only; re-assess on receipt.", "ref": g["guideline_ref"]})
    elif found and not negs:
        checks.append({"name": "Medical necessity", "status": "pass",
                       "detail": f"Supporting clinical evidence documented: {', '.join(found)}.", "ref": g["guideline_ref"]})
    elif found and negs:
        checks.append({"name": "Medical necessity", "status": "warn",
                       "detail": f"Evidence found ({', '.join(found)}) but notes also state: {', '.join(negs)}. Reviewer to confirm.", "ref": g["guideline_ref"]})
    else:
        detail = "No documented admission criteria (" + ", ".join(g["necessity_indicators"][:4]) + ")."
        if negs:
            detail += f" Notes state: {', '.join(negs)} - suggests inpatient care may not have been necessary."
        checks.append({"name": "Medical necessity", "status": "fail", "detail": detail, "ref": g["guideline_ref"]})
    # ICU usage
    items = fields.get("line_items", {}).get("value", [])
    icu_days = sum(i["qty"] for i in items if i["category"] == "icu")
    if icu_days and not g["icu_expected"]:
        checks.append({"name": "ICU utilisation", "status": "warn",
                       "detail": f"{icu_days} ICU day(s) billed; ICU not routinely expected for this condition.", "ref": g["code"]})
    elif icu_days:
        checks.append({"name": "ICU utilisation", "status": "pass", "detail": f"{icu_days} ICU day(s) billed - consistent with guideline.", "ref": g["code"]})
    return result
