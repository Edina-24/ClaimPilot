"""Plain-language patient / hospital updates generated from the structured analysis."""
from .extractor import DOC_TYPE_LABELS
from .utils import inr

FRIENDLY_DEDUCTION = {
    "8.1": "Items your policy does not pay for (like gloves, masks, admission kits or registration fees)",
    "5.1": "Your room cost more per day than your policy's room limit",
    "5.3": "Because of the higher room category, other hospital charges are paid proportionately",
    "5.2": "Your policy pays up to ₹40,000 for cataract surgery per eye",
    "5.4": "Your policy has a 10% co-payment for insured persons aged 61 and above",
    "2.3": "The bill is more than the balance left in your policy's sum insured",
    "8.2": "The implant cost is above the reasonable cost your policy allows",
    "7.2": "Part of the bill total is not supported by the itemised bill",
}


def build(claim, analysis):
    status = claim["status"]
    pay = (analysis.get("coverage") or {}).get("payable") or {}
    rec = analysis.get("recommendation", {})
    missing = analysis.get("missing_docs", [])
    name = claim["patient_name"].split()[0] if claim["patient_name"] else "there"
    msg = {"greeting": f"Hello {name},", "headline": "", "covered": [], "missing": [], "owe": [], "next": ""}

    if status == "Awaiting Documents":
        msg["headline"] = "Your cashless claim is on hold because some documents have not reached us yet."
        msg["next"] = "Please ask the hospital insurance (TPA) desk to upload the documents listed below. We will review within 3 hours of receiving them."
    elif status == "Pending Review":
        msg["headline"] = "Your claim has all the main documents and is now with our claims reviewer."
        msg["next"] = "No action is needed from you right now. You will get an update as soon as the reviewer decides."
    elif status == "Query Raised":
        msg["headline"] = "Our reviewer has asked the hospital for some more information."
        msg["next"] = "The hospital insurance desk is handling this. You can remind them to reply so your discharge is not delayed."
    elif status == "Approved":
        msg["headline"] = f"Good news - your claim is approved. We will pay {inr(pay.get('approved_amount', pay.get('payable')))} directly to the hospital."
        msg["next"] = "Please settle the remaining amount (if any) at the hospital billing counter before discharge."
    elif status == "Rejected":
        msg["headline"] = "We are sorry - your cashless claim could not be approved."
        reason = next((r for r in rec.get("reasons", []) if r["kind"] == "negative"), None)
        if reason:
            msg["headline"] += f" Reason: {reason['text']} ({reason['cite']})."
        msg["next"] = "You may pay the hospital directly. If you disagree, you can ask for a review or contact the grievance cell with your claim ID."
    elif status == "Settled":
        msg["headline"] = "Your claim has been settled and payment has been released to the hospital."
        msg["next"] = "No further action needed."

    if missing:
        msg["missing"] = [DOC_TYPE_LABELS[m] for m in missing]
    if pay and status != "Rejected":
        msg["covered"].append(f"Total hospital bill: {inr(pay.get('claimed'))}")
        msg["covered"].append(f"Amount your policy is expected to cover: {inr(pay.get('approved_amount', pay.get('payable')))}")
        for d in pay.get("deductions", []):
            msg["owe"].append({"text": FRIENDLY_DEDUCTION.get(d["clause"], d["label"]), "amount": inr(d["amount"]), "clause": d["clause"]})
        share = pay.get("patient_share", 0)
        msg["owe_total"] = inr(share) if share else inr(0)
    return msg
