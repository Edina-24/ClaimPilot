"""Document classification and field extraction for messy claim documents.

Rule/regex based so the demo runs fully offline. Each extracted field carries
its source document and a confidence score. If an LLM is configured
(see engine/llm.py) it can be used to fill fields the rules could not find.
"""
import re
from .utils import parse_date, parse_money, similarity

DOC_TYPE_LABELS = {
    "discharge_summary": "Discharge Summary",
    "bill": "Final Itemised Bill",
    "policy_card": "Policy E-Card",
    "preauth_form": "Pre-Authorisation Form",
    "id_proof": "Photo ID Proof",
    "investigation_report": "Investigation Report",
    "prescription": "Prescription",
    "mlc": "Medico-Legal Certificate / FIR",
    "other": "Other / Unclassified",
}

DOC_RULES = [
    ("discharge_summary", [r"discharge\s+summary", r"discharge\s+card"]),
    ("preauth_form", [r"pre[\-\s]?auth", r"request\s+for\s+cashless"]),
    ("mlc", [r"medico[\-\s]?legal", r"\bmlc\b", r"first\s+information\s+report"]),
    ("bill", [r"final\s+bill", r"hospital\s+bill", r"\binvoice\b", r"itemi[sz]ed\s+bill", r"bill\s+no"]),
    ("policy_card", [r"e[\-\s]?card", r"health\s+card", r"policy\s+schedule"]),
    ("id_proof", [r"identity\s+proof", r"\bid\s+proof", r"photo\s+id"]),
    ("investigation_report", [r"investigation\s+report", r"laboratory", r"radiology", r"lab\s+report", r"pathology"]),
    ("prescription", [r"prescription", r"\brx\b"]),
]

LABEL = r"\s*[:\-#]?\s*"
DATE_CAP = r"([0-9]{1,4}[/\-.][0-9]{1,2}[/\-.][0-9]{2,4}|[0-9]{1,2}[\s\-][A-Za-z]{3,9}[\s\-,]+[0-9]{4})"

FIELD_PATTERNS = {
    "patient_name": [r"(?:patient(?:'s)?\s*name|name\s+of\s+(?:the\s+)?patient|insured\s*(?:person)?\s*name|member\s+name)" + LABEL + r"([A-Za-z][A-Za-z .']+)",
                     r"pt\.?\s*name" + LABEL + r"([A-Za-z][A-Za-z .']+)",
                     r"^\s*name" + LABEL + r"([A-Za-z][A-Za-z .']+)"],
    "policy_no": [r"policy\s*(?:no|number)\.?" + LABEL + r"([A-Z]{2,5}[\-/]?\d{2}[\-/]?\d{4,8})",
                  r"policy\s*#" + LABEL + r"([A-Z]{2,5}[\-/]?\d{2}[\-/]?\d{4,8})"],
    "age": [r"\bage\s*(?:/\s*(?:sex|gender))?\s*[:\-]?\s*(\d{1,3})"],
    "gender": [r"\b(?:sex|gender)\s*[:\-]\s*(male|female|m|f)\b", r"age\s*/\s*sex\s*[:\-]?\s*\d{1,3}\s*/\s*(m|f|male|female)\b"],
    "hospital_name": [r"^\s*(?:hospital\s*name|hospital|provider\s*name)\s*[:\-]\s*([A-Za-z][A-Za-z &.,'\-]+)"],
    "hospital_id": [r"(?:hospital\s*id|provider\s*id|rohini\s*id)" + LABEL + r"([A-Z]{2,4}-?\d{3,6})"],
    "admission_date": [r"(?:date\s+of\s+admission|admission\s+date|admitted\s+on)" + LABEL + DATE_CAP, r"\bDOA\b" + LABEL + DATE_CAP],
    "discharge_date": [r"(?:date\s+of\s+discharge|discharge\s+date|discharged\s+on)" + LABEL + DATE_CAP, r"\bDOD\b" + LABEL + DATE_CAP],
    "diagnosis": [r"(?:final\s+diagnosis|provisional\s+diagnosis|diagnosis)\s*[:\-]\s*(.+)", r"^\s*dx\s*[:\-]\s*(.+)"],
    "procedure": [r"(?:procedure\s+performed|surgery\s+performed|proposed\s+line\s+of\s+treatment|procedure)\s*[:\-]\s*(.+)",
                  r"(?:treatment\s+given|line\s+of\s+treatment|operation)\s*[:\-]\s*(.+)"],
    "doctor": [r"(?:treating\s+doctor|attending\s+physician)\s*[:\-]\s*(.+)", r"^\s*(?:consultant|doctor)\s*[:\-]\s*(.+)"],
    "history": [r"(?:chief\s+complaints?|presenting\s+complaints?|history)\s*[:\-]\s*(.+)", r"nature\s+of\s+injury\s*[:\-]\s*(.+)"],
    "course": [r"(?:course\s+in\s+hospital|hospital\s+course)\s*[:\-]\s*(.+)"],
    "bill_no": [r"(?:bill|invoice)\s*(?:no|number)\.?" + LABEL + r"([A-Z0-9][A-Z0-9/\-]{3,})", r"(?:bill|invoice)\s*#\s*([A-Z0-9][A-Z0-9/\-]{3,})"],
    "total_amount": [r"^\s*(?:grand\s+total|total\s+bill\s+amount|net\s+payable|total\s+amount)\s*(?:\(.*?\))?" + LABEL + r"(?:rs\.?|inr|₹)?\s*([\d,]+(?:\.\d{1,2})?)",
                     r"^\s*total" + LABEL + r"(?:rs\.?|inr|₹)?\s*([\d,]+(?:\.\d{1,2})?)"],
    "sum_insured": [r"sum\s+insured" + LABEL + r"(?:rs\.?|inr|₹)?\s*([\d,]+)"],
    "policy_start": [r"(?:valid\s+from|policy\s+start(?:\s+date)?|inception\s+date|risk\s+start)" + LABEL + DATE_CAP],
    "estimated_cost": [r"estimated\s+cost" + LABEL + r"(?:rs\.?|inr|₹)?\s*([\d,]+)"],
    "mlc_no": [r"mlc\s*no\.?" + LABEL + r"([A-Z0-9/\-]+)"],
}

EXPECTED_FIELDS = {
    "discharge_summary": ["patient_name", "admission_date", "discharge_date", "diagnosis", "procedure", "doctor"],
    "bill": ["patient_name", "bill_no", "total_amount", "admission_date", "discharge_date"],
    "policy_card": ["patient_name", "policy_no", "sum_insured", "policy_start"],
    "preauth_form": ["patient_name", "policy_no", "diagnosis", "estimated_cost", "hospital_id"],
    "investigation_report": ["patient_name"],
    "prescription": ["patient_name"],
    "id_proof": ["patient_name"],
    "mlc": ["patient_name", "mlc_no"],
}

# Which document is the most authoritative source for each merged field
FIELD_PRIORITY = {
    "patient_name": ["policy_card", "discharge_summary", "preauth_form", "bill", "id_proof"],
    "policy_no": ["policy_card", "preauth_form", "discharge_summary", "bill"],
    "age": ["discharge_summary", "policy_card", "preauth_form"],
    "gender": ["discharge_summary", "policy_card"],
    "hospital_name": ["bill", "preauth_form", "discharge_summary"],
    "hospital_id": ["preauth_form", "bill", "discharge_summary"],
    "admission_date": ["discharge_summary", "bill", "preauth_form"],
    "discharge_date": ["discharge_summary", "bill"],
    "diagnosis": ["discharge_summary", "preauth_form"],
    "procedure": ["discharge_summary", "preauth_form"],
    "doctor": ["discharge_summary", "preauth_form", "prescription"],
    "history": ["discharge_summary", "mlc"],
    "course": ["discharge_summary"],
    "bill_no": ["bill"],
    "total_amount": ["bill"],
    "sum_insured": ["policy_card"],
    "policy_start": ["policy_card"],
    "estimated_cost": ["preauth_form"],
    "mlc_no": ["mlc"],
}

ITEM_CATEGORIES = [
    ("non_payable", ["glove", "mask", "admission kit", "registration", "admission charge", "toiletr", "attendant", "documentation", "file charge"]),
    ("package", ["package"]),
    ("icu", ["icu", "iccu", "intensive care"]),
    ("room", ["room", "bed charge", "ward"]),
    ("nursing", ["nursing"]),
    ("implant", ["implant", "stent", "iol", "lens", "prosthesis", "nail", "mesh", "plate"]),
    ("consumables", ["consumable"]),
    ("pharmacy", ["pharmacy", "medicine", "drug"]),
    ("ot", ["ot charge", "operation theatre", "theatre", "cath lab"]),
    ("investigation", ["investigation", "lab", "radiology", "x-ray", "pathology", "scan"]),
    ("professional", ["surgeon", "anaesth", "anesth", "consult", "doctor", "visit", "cardiologist", "physician", "fees"]),
]


def classify(text, filename=""):
    head = "\n".join(text.strip().splitlines()[:4]).lower()
    for doc_type, pats in DOC_RULES:
        if any(re.search(p, head) for p in pats):
            return doc_type, 0.95
    fn = filename.lower()
    hints = {"discharge": "discharge_summary", "bill": "bill", "invoice": "bill", "ecard": "policy_card", "policy": "policy_card",
             "preauth": "preauth_form", "id": "id_proof", "investigation": "investigation_report", "lab": "investigation_report",
             "prescription": "prescription", "rx": "prescription", "mlc": "mlc", "fir": "mlc"}
    for k, v in hints.items():
        if k in fn:
            return v, 0.75
    body = text.lower()
    for doc_type, pats in DOC_RULES:
        if any(re.search(p, body) for p in pats):
            return doc_type, 0.6
    return "other", 0.3


def _clean(val):
    val = re.split(r"\s{3,}|\t|\s\|\s", val.strip())[0]
    return val.strip(" .,:;-")


def extract_fields(text, doc_type):
    fields = {}
    for field, patterns in FIELD_PATTERNS.items():
        for idx, pat in enumerate(patterns):
            m = re.search(pat, text, re.I | re.M)
            if m:
                raw = _clean(m.group(1))
                if not raw:
                    continue
                conf = 0.95 if idx == 0 else 0.82
                value = raw
                if field.endswith("_date") or field == "policy_start":
                    d = parse_date(raw)
                    if not d:
                        continue
                    value = d.isoformat()
                elif field in ("total_amount", "sum_insured", "estimated_cost"):
                    value = parse_money(raw)
                elif field == "age":
                    value = int(raw)
                elif field == "gender":
                    value = raw[0].upper()
                fields[field] = {"value": value, "confidence": conf, "raw": m.group(0).strip()[:120]}
                break
    if "hospital_name" not in fields:
        for line in text.strip().splitlines()[:3]:
            if re.search(r"hospital|nursing home|centre|center|institute|clinic", line, re.I):
                fields["hospital_name"] = {"value": line.strip().title(), "confidence": 0.65, "raw": line.strip()}
                break
    if doc_type == "bill":
        items = extract_line_items(text)
        fields["line_items"] = {"value": items, "confidence": 0.9 if items else 0.0, "raw": f"{len(items)} lines parsed"}
    return fields


def categorize_item(desc):
    d = desc.lower()
    for cat, kws in ITEM_CATEGORIES:
        if any(k in d for k in kws):
            return cat
    return "other"


def extract_line_items(text):
    items = []
    for line in text.splitlines():
        if line.count("|") < 1:
            continue
        parts = [p.strip() for p in line.split("|")]
        desc, amt_s = parts[0], parts[-1]
        if not desc or re.search(r"(?i)^(particulars|description|item|total|sub\s*total)", desc):
            continue
        amt = parse_money(amt_s)
        if amt is None:
            continue
        qty, rate = 1, amt
        if len(parts) >= 3:
            m = re.search(r"(\d+)\s*(?:days?|nos?|units?)?\s*[x@×]\s*(?:rs\.?)?\s*([\d,]+(?:\.\d+)?)", parts[1], re.I)
            if m:
                qty, rate = int(m.group(1)), parse_money(m.group(2))
        items.append({"description": desc, "qty": qty, "rate": rate, "amount": amt, "category": categorize_item(desc)})
    return items


def doc_confidence(doc_type, fields):
    expected = EXPECTED_FIELDS.get(doc_type, ["patient_name"])
    found = [fields[f]["confidence"] for f in expected if f in fields]
    if not expected:
        return 0.5
    return round(sum(found) / len(expected), 2)


def merge(docs):
    """docs: list of dicts with doc_type, fields (dict). Returns merged record + consistency findings."""
    by_type = {}
    for d in docs:
        by_type.setdefault(d["doc_type"], []).append(d)
    merged = {}
    for field, priority in FIELD_PRIORITY.items():
        for dt in priority + [t for t in by_type if t not in priority]:
            hit = next((d for d in by_type.get(dt, []) if field in d["fields"]), None)
            if hit:
                f = hit["fields"][field]
                merged[field] = {"value": f["value"], "confidence": f["confidence"], "source": dt, "raw": f.get("raw", "")}
                break
    bills = by_type.get("bill", [])
    merged["line_items"] = {"value": bills[0]["fields"].get("line_items", {}).get("value", []) if bills else [],
                            "confidence": 0.9 if bills else 0.0, "source": "bill"}
    # cross-document consistency
    findings = []
    names = [(d["doc_type"], d["fields"]["patient_name"]["value"]) for d in docs if "patient_name" in d["fields"]]
    ref = merged.get("patient_name", {}).get("value")
    for dt, n in names:
        if ref and similarity(ref, n) < 0.8:
            findings.append({"type": "name_mismatch", "detail": f"Patient name on {DOC_TYPE_LABELS.get(dt, dt)} is '{n}' but '{ref}' elsewhere."})
    for field, label in (("admission_date", "Admission date"), ("discharge_date", "Discharge date"), ("policy_no", "Policy number")):
        vals = {(d["doc_type"], d["fields"][field]["value"]) for d in docs if field in d["fields"]}
        distinct = {v for _, v in vals}
        if len(distinct) > 1:
            pretty = "; ".join(f"{DOC_TYPE_LABELS.get(dt, dt)}: {v}" for dt, v in sorted(vals))
            findings.append({"type": f"{field}_mismatch", "detail": f"{label} differs across documents ({pretty})."})
    confs = [v["confidence"] for k, v in merged.items() if k != "line_items"]
    overall = round(sum(confs) / len(confs), 2) if confs else 0.0
    full_text = "\n".join(d.get("raw_text", "") for d in docs)
    return {"fields": merged, "consistency": findings, "extraction_confidence": overall,
            "doc_types": sorted(by_type.keys()), "full_text": full_text}
