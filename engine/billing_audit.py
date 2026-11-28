"""Billing audit: inflated charges, duplicates, padding and document mismatches."""
from collections import Counter
from .utils import inr

REQUIRED_DOCS = ["preauth_form", "policy_card", "id_proof", "discharge_summary", "bill", "investigation_report"]


def missing_documents(doc_types, accident):
    req = list(REQUIRED_DOCS) + (["mlc"] if accident else [])
    return [d for d in req if d not in doc_types]


def audit(extracted, clinical, other_claims, hospital_id, payable=None):
    f = extracted["fields"]
    items = f.get("line_items", {}).get("value", [])
    total = f.get("total_amount", {}).get("value")
    findings = []

    def add(kind, severity, detail, clause=None, amount=0):
        findings.append({"type": kind, "severity": severity, "detail": detail, "clause": clause, "amount": amount})

    if not items:
        add("no_itemisation", "medium", "No itemised line items found on the bill - itemised break-up required.", "7.1")
    item_sum = sum(i["amount"] for i in items)
    if items and total is not None and abs(item_sum - total) > 1:
        add("total_mismatch", "high", f"Bill grand total {inr(total)} does not match sum of line items {inr(item_sum)} (difference {inr(total - item_sum)}).", "7.2", total - item_sum)
    # duplicate line items
    dup = [k for k, c in Counter((i["description"].lower(), i["amount"]) for i in items).items() if c > 1]
    for desc, amt in dup:
        add("duplicate_line_item", "medium", f"Line item '{desc.title()}' ({inr(amt)}) billed more than once.", "7.2", amt)
    # qty x rate arithmetic
    for i in items:
        if i["qty"] > 1 and abs(i["qty"] * i["rate"] - i["amount"]) > 1:
            add("arithmetic_error", "medium", f"'{i['description']}': {i['qty']} x {inr(i['rate'])} != {inr(i['amount'])}.", "7.2")
    # room days vs LOS
    los = clinical.get("los")
    room_days = sum(i["qty"] for i in items if i["category"] in ("room", "icu"))
    if los is not None and room_days > max(los, 1) + 1:
        add("room_days_exceed_los", "medium", f"{room_days} room/ICU days billed but length of stay is {los} day(s).", "7.2")
    # padding with non-payables
    np_items = [i for i in items if i["category"] == "non_payable"]
    if np_items:
        add("non_payable_padding", "low", f"{len(np_items)} non-payable item(s) billed: " + ", ".join(i["description"] for i in np_items) + ".", "8.1",
            sum(i["amount"] for i in np_items))
    # Reasonable & customary
    g = clinical.get("guideline")
    if g and total:
        contained = payable is not None and payable.get("payable", total) <= g["cost_max"]
        if total > g["cost_max"] * 1.2 and contained:
            add("inflated_total", "low", f"Total {inr(total)} is {total / g['cost_max']:.1f}x the reasonable range upper bound {inr(g['cost_max'])}; "
                f"excess already contained by policy limits (admissible {inr(payable['payable'])}).", "5.5", total - g["cost_max"])
        elif total > g["cost_max"] * 1.2:
            add("inflated_total", "high", f"Total {inr(total)} is {total / g['cost_max']:.1f}x the reasonable range upper bound {inr(g['cost_max'])} for {g['name']}.", "5.5", total - g["cost_max"])
        elif total > g["cost_max"]:
            add("above_range", "low", f"Total {inr(total)} slightly above reasonable range ({inr(g['cost_min'])}-{inr(g['cost_max'])}).", "5.5", total - g["cost_max"])
        if g.get("implant_cap"):
            for i in items:
                if i["category"] == "implant" and i["amount"] > g["implant_cap"] * 1.5:
                    add("inflated_implant", "high", f"{i['description']} billed {inr(i['amount'])} vs reference {inr(g['implant_cap'])} ({i['amount'] / g['implant_cap']:.1f}x).", "8.2", i["amount"] - g["implant_cap"])
    # duplicate claims
    bill_no = f.get("bill_no", {}).get("value")
    policy_no = f.get("policy_no", {}).get("value")
    doa = f.get("admission_date", {}).get("value")
    for oc in other_claims:
        if bill_no and oc.get("bill_no") and oc["bill_no"].upper() == str(bill_no).upper():
            add("duplicate_claim", "critical", f"Bill number {bill_no} already submitted under {oc['claim_id']}.", "7.3")
        elif policy_no and oc.get("policy_no") == policy_no and doa and oc.get("admission_date") == doa and oc.get("hospital_id") == hospital_id:
            add("duplicate_claim", "critical", f"Same policy, hospital and admission date as {oc['claim_id']} - possible duplicate hospitalisation claim.", "7.3")
    # cross-document consistency
    for c in extracted.get("consistency", []):
        sev = "high" if c["type"] in ("name_mismatch", "policy_no_mismatch") else "medium"
        add(c["type"], sev, c["detail"], "7.2")
    return findings
