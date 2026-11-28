"""Coverage rules engine. Every check cites the exact policy clause it applies."""
import json
import os
from .utils import parse_date, months_between, inr

_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "policy_wording.json")
with open(_PATH, encoding="utf-8") as f:
    POLICY_WORDING = json.load(f)
CLAUSES = {c["id"]: c for c in POLICY_WORDING["clauses"]}

SPECIFIED_DISEASES = {
    "cataract": ["cataract", "phaco"],
    "hernia": ["hernia", "hernioplasty"],
    "hydrocele": ["hydrocele"],
    "gall bladder / urogenital calculus": ["cholelithiasis", "cholecyst", "gall stone", "gallstone", "calculus", "ursl", "kidney stone", "urolithiasis"],
    "benign prostatic hypertrophy": ["prostat", "bph", "turp"],
    "joint replacement": ["knee replacement", "tkr", "hip replacement", "arthroplasty"],
    "tonsillectomy": ["tonsil"],
    "sinusitis surgery": ["sinus", "fess"],
    "varicose veins": ["varicose"],
}
EXCLUSIONS = {
    "4.1": ["cosmetic", "aesthetic"],
    "4.2": ["bariatric", "obesity", "weight loss"],
    "4.3": ["alcohol", "de-addiction", "substance abuse"],
    "4.4": ["dental", "tooth extraction", "root canal"],
    "4.5": ["infertility", "ivf", "icsi"],
}
ACCIDENT_WORDS = ["accident", "rta", "road traffic", "fall from", "injury", "trauma due to", "assault"]
ASSOCIATED = {"professional", "ot", "nursing", "investigation", "other", "room", "icu"}


def clause(cid):
    c = CLAUSES[cid]
    return {"id": cid, "title": c["title"], "text": c["text"]}


def is_accident(fields, doc_types):
    text = " ".join(str(fields.get(k, {}).get("value", "")) for k in ("diagnosis", "history")).lower()
    negated = "no history of trauma" in text
    return ("mlc" in doc_types) or (any(w in text for w in ACCIDENT_WORDS) and not negated)


def evaluate(extracted, policy, hospital, clinical):
    f = extracted["fields"]
    doc_types = extracted["doc_types"]
    checks = []
    doa = parse_date(f.get("admission_date", {}).get("value"))
    start = parse_date(policy["start_date"]) if policy else None
    end = parse_date(policy["end_date"]) if policy else None
    clin_text = " ".join(str(f.get(k, {}).get("value", "")) for k in ("diagnosis", "procedure")).lower()
    accident = is_accident(f, doc_types)

    def add(rule, status, cid, detail, severity="info", impact=0):
        checks.append({"rule": rule, "status": status, "clause": clause(cid), "detail": detail, "severity": severity, "impact": impact})

    if not policy:
        add("Policy found", "fail", "2.1", "Policy number could not be matched to an active policy record.", "hard")
        return {"checks": checks, "accident": accident, "payable": None}

    # 2.1 policy period
    if doa and start and end and start <= doa <= end:
        add("Policy in force on admission date", "pass", "2.1", f"Admission {doa:%d %b %Y} falls within policy period {start:%d %b %Y} - {end:%d %b %Y}.")
    elif doa:
        add("Policy in force on admission date", "fail", "2.1", f"Admission {doa:%d %b %Y} is outside policy period.", "hard")
    # 3.1 initial waiting
    if doa and start:
        days = (doa - start).days
        if days < 30 and not accident:
            add("Initial 30-day waiting period", "fail", "3.1", f"Admission is {days} days after policy inception and not accident-related.", "hard")
        elif days < 30 and accident:
            add("Initial 30-day waiting period", "pass", "3.1", f"Admission {days} days after inception, but claim arises from an Accident - waiting period does not apply.")
        else:
            add("Initial 30-day waiting period", "pass", "3.1", f"Policy completed {days} days before admission.")
        # 3.2 specified diseases
        months = months_between(start, doa)
        hit = next((name for name, kws in SPECIFIED_DISEASES.items() if any(k in clin_text for k in kws)), None)
        if hit and not (hit == "joint replacement" and accident):
            if months < 24:
                add("Specified disease waiting period (24 months)", "fail", "3.2",
                    f"Treatment for '{hit}' after only {months} months of continuous cover (24 required).", "hard")
            else:
                add("Specified disease waiting period (24 months)", "pass", "3.2", f"'{hit}' is a specified disease; {months} months of cover completed.")
        # 3.3 PED
        peds = [p.strip() for p in (policy.get("pre_existing") or "").split(",") if p.strip()]
        ped_hit = next((p for p in peds if p.lower() in clin_text), None)
        if ped_hit and months < 36:
            add("Pre-existing disease waiting (36 months)", "fail", "3.3", f"Diagnosis relates to declared PED '{ped_hit}'; only {months} months of cover.", "hard")
        elif peds:
            add("Pre-existing disease waiting (36 months)", "pass", "3.3",
                f"Declared PED ({', '.join(peds)}) " + ("- cover >= 36 months." if ped_hit else "not related to this admission."))
    # 4.x exclusions
    excl_hit = False
    for cid, kws in EXCLUSIONS.items():
        k = next((k for k in kws if k in clin_text), None)
        if k:
            excl_hit = True
            add(f"Permanent exclusion - {CLAUSES[cid]['title']}", "fail", cid, f"Diagnosis/procedure mentions '{k}'. Treatment falls under exclusion {cid}.", "hard")
    if not excl_hit:
        add("Permanent exclusions", "pass", "4.1", "No excluded treatment (cosmetic, bariatric, substance abuse, dental, infertility) detected.")
    # 6.1 network
    if hospital and hospital["network"]:
        add("Network hospital (cashless eligibility)", "pass", "6.1", f"{hospital['name']} ({hospital['hospital_id']}) is a Network Provider.")
    elif hospital:
        add("Network hospital (cashless eligibility)", "fail", "6.1",
            f"{hospital['name']} is NOT a Network Provider - cashless not admissible; insured may file for reimbursement.", "soft")
    else:
        add("Network hospital (cashless eligibility)", "warn", "6.1", "Hospital could not be matched to the provider master.", "soft")

    payable = compute_payable(f, policy, clinical, accident, add)
    return {"checks": checks, "accident": accident, "payable": payable}


def compute_payable(f, policy, clinical, accident, add):
    items = f.get("line_items", {}).get("value", [])
    claimed = f.get("total_amount", {}).get("value") or sum(i["amount"] for i in items)
    si = policy["sum_insured"]
    available = si - (policy.get("used_amount") or 0)
    deductions = []
    item_sum = sum(i["amount"] for i in items)
    if items and claimed and claimed - item_sum > 1:
        deductions.append({"label": "Bill total exceeds itemised break-up (unsupported amount)", "amount": claimed - item_sum, "clause": "7.2"})
        add("Itemised support for billed amount", "fail", "7.2",
            f"Grand total {inr(claimed)} vs itemised sum {inr(item_sum)} - {inr(claimed - item_sum)} unsupported.", "soft", claimed - item_sum)
    room_limit, icu_limit = 0.01 * si, 0.02 * si
    # Non-payables (8.1)
    nonpay = [i for i in items if i["category"] == "non_payable"]
    nonpay_total = sum(i["amount"] for i in nonpay)
    if nonpay:
        deductions.append({"label": "Non-payable items (" + ", ".join(i["description"] for i in nonpay) + ")", "amount": nonpay_total, "clause": "8.1"})
        add("Non-payable items", "warn", "8.1", f"{len(nonpay)} non-payable item(s) worth {inr(nonpay_total)} deducted.", "info", nonpay_total)
    # Room rent (5.1 / 5.3)
    ratio = 1.0
    rooms = [i for i in items if i["category"] == "room"]
    icus = [i for i in items if i["category"] == "icu"]
    for r in rooms:
        if r["rate"] > room_limit:
            ratio = min(ratio, room_limit / r["rate"])
            excess = (r["rate"] - room_limit) * r["qty"]
            deductions.append({"label": f"Room rent above eligible {inr(room_limit)}/day ({r['description']} @ {inr(r['rate'])})", "amount": excess, "clause": "5.1"})
            add("Room rent limit (1% of SI/day)", "warn", "5.1", f"Billed {inr(r['rate'])}/day vs eligible {inr(room_limit)}/day.", "info", excess)
    if rooms and ratio == 1.0:
        add("Room rent limit (1% of SI/day)", "pass", "5.1", f"Room rent within eligible {inr(room_limit)}/day.")
    for r in icus:
        if r["rate"] > icu_limit:
            excess = (r["rate"] - icu_limit) * r["qty"]
            deductions.append({"label": f"ICU above eligible {inr(icu_limit)}/day", "amount": excess, "clause": "5.1"})
            add("ICU limit (2% of SI/day)", "warn", "5.1", f"Billed {inr(r['rate'])}/day vs eligible {inr(icu_limit)}/day.", "info", excess)
    if ratio < 1.0:
        assoc = sum(i["amount"] for i in items if i["category"] in ASSOCIATED - {"room", "icu"})
        prop = assoc * (1 - ratio)
        deductions.append({"label": f"Proportionate deduction on associated expenses ({(1 - ratio) * 100:.1f}% of {inr(assoc)})", "amount": prop, "clause": "5.3"})
        add("Proportionate deduction", "warn", "5.3", f"Associated medical expenses paid at {ratio * 100:.1f}% (eligible/actual room rent).", "info", prop)
    # Implant cap (8.2)
    g = clinical.get("guideline")
    if g and g.get("implant_cap"):
        for i in items:
            if i["category"] == "implant" and i["amount"] > g["implant_cap"]:
                excess = i["amount"] - g["implant_cap"]
                deductions.append({"label": f"Implant above reasonable cost reference ({i['description']})", "amount": excess, "clause": "8.2"})
                add("Implant reasonable cost", "warn", "8.2", f"{i['description']} billed {inr(i['amount'])} vs reference {inr(g['implant_cap'])}.", "info", excess)
    subtotal = claimed - sum(d["amount"] for d in deductions)
    # Cataract sub-limit (5.2)
    if g and g["code"] == "STG-CAT-01" and subtotal > 40000:
        deductions.append({"label": "Cataract sub-limit INR 40,000 per eye", "amount": subtotal - 40000, "clause": "5.2"})
        add("Cataract sub-limit", "warn", "5.2", f"Admissible amount capped at ₹40,000 (claimed {inr(claimed)}).", "info", subtotal - 40000)
        subtotal = 40000
    # Co-pay (5.4)
    age = f.get("age", {}).get("value") or policy.get("age")
    if age and int(age) >= 61:
        cp = subtotal * 0.10
        deductions.append({"label": f"Senior citizen co-payment 10% (age {age})", "amount": cp, "clause": "5.4"})
        add("Co-payment (age 61+)", "warn", "5.4", f"Insured aged {age}: 10% co-pay of {inr(cp)} applies.", "info", cp)
        subtotal -= cp
    # Sum insured (2.3)
    if subtotal > available:
        deductions.append({"label": f"Exceeds available sum insured ({inr(available)} of {inr(si)})", "amount": subtotal - available, "clause": "2.3"})
        add("Available sum insured", "warn", "2.3", f"Admissible {inr(subtotal)} exceeds available balance {inr(available)}; capped.", "info", subtotal - available)
        subtotal = available
    else:
        add("Available sum insured", "pass", "2.3", f"Available balance {inr(available)} sufficient.")
    subtotal = max(0, round(subtotal))
    return {"claimed": claimed, "deductions": deductions, "total_deductions": round(claimed - subtotal),
            "payable": subtotal, "patient_share": round(claimed - subtotal), "available_si": available,
            "room_limit": room_limit}
