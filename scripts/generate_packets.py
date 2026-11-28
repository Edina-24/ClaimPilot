"""Generate 16 synthetic cashless claim packets as raw text documents.

Each packet is a folder of messy, semi-structured documents (discharge summary,
itemised bill, policy e-card, pre-auth form, ID proof, investigation report,
prescription, MLC). Two label styles (A = formal, B = abbreviated / messy) are
used so the extractor has to cope with format variation.

Run:  python scripts/generate_packets.py
"""
import json
import os
import shutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "sample_packets")

HOSP = {
    "HSP-1001": "Sunrise Multispeciality Hospital",
    "HSP-1002": "Lotus Care Hospital",
    "HSP-1003": "GreenLeaf Eye Centre",
    "HSP-1004": "Metro Ortho & Trauma Centre",
    "HSP-1005": "Aster Valley Hospital",
    "HSP-1006": "City Heart Institute",
    "HSP-2001": "Shanti Nursing Home",
}

ALL_DOCS = ["preauth", "policy_card", "id_proof", "discharge", "bill", "investigation", "prescription"]

SCENARIOS = [
    dict(claim_id="CLM-1001", policy="DHS-24-100101", name="Rahul Mehta", age=34, sex="M", si=500000, start="01/04/2023",
         hosp="HSP-1001", doa="10/11/2026", dod="12/11/2026", bill_no="SUN/26/88231",
         dx="Acute appendicitis", proc="Laparoscopic appendectomy", doctor="Dr. S. Kulkarni (General Surgeon)",
         history="Pain in right iliac fossa for 2 days with fever and vomiting. RIF tenderness, McBurney point positive.",
         inv="USG abdomen: inflamed non-compressible appendix 9 mm. TLC 14,800/cumm (leukocytosis).",
         course="Underwent laparoscopic appendectomy under GA on 10/11/2026. Post-op uneventful.",
         items=[("Room Charges - Single AC", 2, 4500), ("Surgeon Fees", None, 35000), ("Anaesthetist Fees", None, 10000),
                ("OT Charges", None, 18000), ("Pharmacy & Medicines", None, 12500), ("Investigations (Lab & Radiology)", None, 6800),
                ("Surgical Consumables", None, 4200), ("Nursing Charges", 2, 1500)],
         hours_ago=1.5, fmt="A", note="Clean claim - expected approve"),
    dict(claim_id="CLM-1002", policy="DHS-21-100102", name="Priya Nair", age=58, sex="F", si=300000, start="15/06/2021",
         hosp="HSP-1003", doa="18/11/2026", dod="18/11/2026", bill_no="GLE-2611-0457",
         dx="Senile mature cataract, right eye", proc="Phacoemulsification with foldable IOL, right eye (day care)",
         doctor="Dr. R. Subramanian (Ophthalmologist)",
         history="Progressive painless diminution of vision right eye for 8 months.",
         inv="Visual acuity RE 6/60, LE 6/9. Biometry (A-scan) done: IOL power +21.5D. Dense nuclear lens opacity RE.",
         course="Uneventful phacoemulsification with IOL implantation under topical anaesthesia. Discharged same day.",
         items=[("Cataract Surgery Package (incl. standard IOL)", None, 62000), ("Premium IOL Upgrade - Multifocal Lens", None, 13000)],
         hours_ago=4.0, fmt="A", note="Cataract sub-limit 40,000 applies"),
    dict(claim_id="CLM-1003", policy="DHS-26-100103", name="Arjun Singh", age=41, sex="M", si=500000, start="20/01/2026",
         hosp="HSP-1001", doa="05/11/2026", dod="07/11/2026", bill_no="SUN/26/87410",
         dx="Symptomatic cholelithiasis with chronic cholecystitis", proc="Laparoscopic cholecystectomy",
         doctor="Dr. S. Kulkarni (General Surgeon)",
         history="Recurrent right upper quadrant pain after fatty meals for 6 months. Murphy sign positive.",
         inv="USG abdomen: multiple calculi in gall bladder, largest 12 mm, wall thickening 4 mm.",
         course="Laparoscopic cholecystectomy done on 05/11/2026. Recovery uneventful.",
         items=[("Room Charges - Twin Sharing", 2, 3500), ("Surgeon Fees", None, 40000), ("Anaesthetist Fees", None, 12000),
                ("OT Charges", None, 20000), ("Pharmacy & Medicines", None, 14000), ("Investigations", None, 7500),
                ("Surgical Consumables", None, 5000)],
         hours_ago=20.0, fmt="A", note="24-month specified-disease waiting period - expected reject"),
    dict(claim_id="CLM-1004", policy="DHS-22-100104", name="Kavya Reddy", age=27, sex="F", si=300000, start="01/08/2022",
         hosp="HSP-1002", doa="01/11/2026", dod="10/11/2026", bill_no="LCH-B-55102",
         dx="Dengue fever (NS1 positive) without warning signs", proc="Medical management - IV fluids, antipyretics, platelet monitoring",
         doctor="Dr. Meera Rao (Physician)",
         history="High grade fever with myalgia and headache for 3 days.",
         inv="NS1 antigen positive. Platelet count on admission 92,000/cumm; day 4: 1,45,000/cumm; day 9: 2,10,000/cumm. Haematocrit stable.",
         course="Treated conservatively. Afebrile from day 4. Platelets recovered from day 4 onwards. Discharged on day 9.",
         items=[("Room rent (General Ward)", 9, 2800), ("Consultation charges", 9, 1200), ("Pharmacy", None, 18500),
                ("Laboratory investigations", None, 14200), ("Nursing", 9, 900), ("IV consumables", None, 3800)],
         hours_ago=26.0, fmt="B", note="LOS 9 days vs guideline max 6 - query"),
    dict(claim_id="CLM-1005", policy="DHS-24-100101", name="Rahul Mehta", age=34, sex="M", si=500000, start="01/04/2023",
         hosp="HSP-1001", doa="10/11/2026", dod="12/11/2026", bill_no="SUN/26/88231",
         dx="Acute appendicitis", proc="Laparoscopic appendectomy", doctor="Dr. S. Kulkarni (General Surgeon)",
         history="Pain in right iliac fossa for 2 days with fever and vomiting. RIF tenderness.",
         inv="USG abdomen: inflamed appendix 9 mm. TLC 14,800/cumm.",
         course="Underwent laparoscopic appendectomy under GA. Post-op uneventful.",
         items=[("Room Charges - Single AC", 2, 4500), ("Surgeon Fees", None, 35000), ("Anaesthetist Fees", None, 10000),
                ("OT Charges", None, 18000), ("Pharmacy & Medicines", None, 12500), ("Investigations (Lab & Radiology)", None, 6800),
                ("Surgical Consumables", None, 4200), ("Nursing Charges", 2, 1500)],
         hours_ago=0.8, fmt="A", note="Duplicate of CLM-1001 (same bill number) - fraud flag"),
    dict(claim_id="CLM-1006", policy="DHS-23-100106", name="Mohammed Iqbal", age=49, sex="M", si=400000, start="10/02/2023",
         hosp="HSP-1005", doa="20/11/2026", dod="24/11/2026", bill_no="AVH/IP/30981",
         dx="Enteric fever", proc="IV antibiotics (Ceftriaxone), supportive care", doctor="Dr. Thomas Varghese (Physician)",
         history="Persistent fever for 7 days, unable to tolerate orals.",
         inv="Widal positive (TO 1:320). Blood culture: Salmonella typhi.",
         course="IV ceftriaxone for 4 days, afebrile on day 3.",
         items=[("Room Charges - Semi Private", 4, 3200), ("Consultation", 4, 1000), ("Pharmacy", None, 16800),
                ("Lab Investigations", None, 8900), ("Nursing Charges", 4, 800)],
         docs=["preauth", "policy_card", "id_proof", "bill", "prescription"],
         hours_ago=6.0, fmt="A", note="Discharge summary and investigation report missing"),
    dict(claim_id="CLM-1007", policy="DHS-20-100107", name="Sneha Kulkarni", age=36, sex="F", si=200000, start="01/05/2020",
         hosp="HSP-1001", doa="14/11/2026", dod="17/11/2026", bill_no="SUN/26/88019",
         dx="Right inguinal hernia (direct)", proc="Laparoscopic TEP hernioplasty with mesh",
         doctor="Dr. A. Deshpande (Laparoscopic Surgeon)",
         history="Reducible swelling right groin for 1 year, cough impulse positive.",
         inv="USG inguinal region: right direct inguinal hernia with 2.1 cm defect.",
         course="Laparoscopic TEP repair with 15x15 cm polypropylene mesh on 14/11/2026.",
         items=[("Room Charges - Deluxe Room", 3, 6500), ("Surgeon Fees", None, 30000), ("Anaesthetist Fees", None, 9000),
                ("OT Charges", None, 16000), ("Mesh Implant", None, 14000), ("Pharmacy & Medicines", None, 9500),
                ("Investigations", None, 5200), ("Nursing Charges", 3, 1200)],
         hours_ago=3.0, fmt="A", note="Room rent above 1% of SI - proportionate deduction"),
    dict(claim_id="CLM-1008", policy="DHS-23-100108", name="Neha Arora", age=29, sex="F", si=500000, start="01/09/2023",
         hosp="HSP-1002", doa="21/11/2026", dod="22/11/2026", bill_no="LCH-B-55388",
         dx="Dorsal nasal hump - cosmetic concern", proc="Cosmetic rhinoplasty (open approach)",
         doctor="Dr. N. Bhat (Plastic Surgeon)",
         history="Patient desires aesthetic correction of nasal hump. No breathing difficulty. No history of trauma.",
         inv="Pre-anaesthetic work-up within normal limits.",
         course="Open rhinoplasty with hump reduction done electively at patient request.",
         items=[("Room Charges - Single AC", 1, 4800), ("Surgeon Fees", None, 85000), ("Anaesthetist Fees", None, 15000),
                ("OT Charges", None, 22000), ("Pharmacy", None, 6500)],
         hours_ago=9.0, fmt="A", note="Cosmetic exclusion - expected reject"),
    dict(claim_id="CLM-1009", policy="DHS-22-100109", name="Ramesh Patil", age=52, sex="M", si=300000, start="15/03/2022",
         hosp="HSP-2001", doa="23/11/2026", dod="25/11/2026", bill_no="SNH-2026-1187",
         dx="Acute gastroenteritis with moderate dehydration", proc="IV fluids, antiemetics, antibiotics",
         doctor="Dr. P. Jadhav (MD Medicine)",
         history="Loose stools 12 episodes and vomiting since 1 day. Moderate dehydration, BP 96/60.",
         inv="Serum sodium 131 mEq/L, potassium 3.2 mEq/L (electrolyte imbalance). Stool routine: pus cells.",
         course="IV fluids and electrolyte correction. Tolerating orally by day 2.",
         items=[("Room Charges - General", 2, 1800), ("Doctor visit charges", 2, 800), ("Medicines", None, 7400),
                ("Laboratory", None, 3100), ("Nursing", 2, 500)],
         hours_ago=12.0, fmt="B", note="Non-network hospital - cashless not admissible"),
    dict(claim_id="CLM-1010", policy="DHS-19-100110", name="Suresh Iyer", age=63, sex="M", si=1000000, start="01/07/2019",
         hosp="HSP-1004", doa="09/11/2026", dod="14/11/2026", bill_no="MOT/26/7731",
         dx="Primary osteoarthritis right knee, Kellgren-Lawrence grade IV", proc="Right total knee replacement (cemented)",
         doctor="Dr. V. Shetty (Orthopaedic Surgeon)",
         history="Bilateral knee pain for 5 years, right worse. Failed conservative management with physiotherapy and analgesics.",
         inv="X-ray knee: grade IV OA right knee with loss of joint space and osteophytes.",
         course="Right TKR done on 10/11/2026. Mobilised with walker on POD 1.",
         items=[("Room Charges - Single AC", 5, 9500), ("Surgeon Fees", None, 75000), ("Anaesthetist Fees", None, 20000),
                ("OT Charges", None, 35000), ("Knee Implant (Premium Cemented Prosthesis)", None, 245000),
                ("Pharmacy & Medicines", None, 32000), ("Surgical Consumables", None, 28000), ("Physiotherapy", 5, 1500),
                ("Investigations", None, 9800), ("Gloves & Masks", None, 3500), ("Admission Kit", None, 1800),
                ("Registration Charges", None, 1000), ("Documentation Charges", None, 750), ("Physiotherapy", 5, 1500)],
         hours_ago=30.0, fmt="A", note="Inflated implant, padding, duplicate line, senior co-pay"),
    dict(claim_id="CLM-1011", policy="DHS-21-100111", name="Lakshmi Menon", age=67, sex="F", si=500000, start="05/01/2021",
         hosp="HSP-1005", doa="15/11/2026", dod="20/11/2026", bill_no="AVH/IP/30655",
         dx="Community acquired pneumonia, right lower lobe", proc="IV antibiotics, oxygen therapy, nebulisation",
         doctor="Dr. Thomas Varghese (Physician)",
         history="Fever, productive cough and breathlessness for 4 days. SpO2 89% on room air. CURB-65 score 2.",
         inv="Chest X-ray: right lower lobe consolidation. TLC 16,200. CRP 96 mg/L.",
         course="IV piperacillin-tazobactam, oxygen weaned by day 3. Discharged stable on day 5.",
         items=[("Room Charges - Single AC", 5, 4800), ("Consultation", 5, 1200), ("Pharmacy & Medicines", None, 28500),
                ("Investigations (Lab & Radiology)", None, 12400), ("Oxygen Charges", None, 4500), ("Nursing Charges", 5, 1000)],
         hours_ago=2.0, fmt="A", note="Senior citizen co-pay 10% - approve"),
    dict(claim_id="CLM-1012", policy="DHS-24-100112", name="Vikram Joshi", age=31, sex="M", si=300000, start="01/02/2024",
         hosp="HSP-1002", doa="24/11/2026", dod="26/11/2026", bill_no="LCH-B-55470",
         dx="Acute gastroenteritis", proc="Oral rehydration, antiemetics, observation",
         doctor="Dr. Meera Rao (Physician)",
         history="Three episodes of loose stools since morning. Vitals stable, well hydrated, tolerating orally.",
         inv="CBC within normal limits.",
         course="Observed. Oral rehydration solution and tablets. Symptoms settled.",
         items=[("Room rent (Single AC)", 2, 3000), ("Consultation charges", 2, 1200), ("Pharmacy", None, 3200),
                ("Laboratory investigations", None, 2600), ("Nursing", 2, 900)],
         hours_ago=5.0, fmt="B", note="Medical necessity not documented - query"),
    dict(claim_id="CLM-1013", policy="DHS-18-100113", name="Ananya Das", age=45, sex="F", si=500000, start="01/11/2018",
         hosp="HSP-1001", doa="19/11/2026", dod="21/11/2026", bill_no="SUN/26/88160",
         dx="Left ureteric calculus 9 mm with hydronephrosis", proc="Left URSL with laser lithotripsy and DJ stenting",
         doctor="Dr. K. Banerjee (Urologist)",
         history="Severe left renal colic for 2 days, vomiting.",
         inv="CT KUB: 9 mm left lower ureteric calculus with moderate hydronephrosis.",
         course="Left URSL with holmium laser lithotripsy and DJ stent placement on 19/11/2026.",
         items=[("Room Charges - Single AC", 2, 4500), ("Surgeon Fees", None, 30000), ("Anaesthetist Fees", None, 9000),
                ("OT Charges", None, 15000), ("DJ Stent Implant", None, 6500), ("Pharmacy & Medicines", None, 10200),
                ("Investigations", None, 4600)],
         total_override=94300, hours_ago=8.0, fmt="A", note="Bill total does not match line items"),
    dict(claim_id="CLM-1014", policy="DHS-22-100114", name="Deepak Verma", age=38, sex="M", si=300000, start="01/12/2022",
         hosp="HSP-1005", doa="16/11/2026", dod="20/11/2026", bill_no="AVH/IP/30702",
         dx="Enteric fever", proc="IV antibiotics and supportive management", doctor="Dr. Thomas Varghese (Physician)",
         history="Persistent fever for 6 days with abdominal pain, not responding to oral antibiotics.",
         inv="Typhidot IgM positive. Blood culture: Salmonella typhi sensitive to ceftriaxone.",
         course="IV ceftriaxone for 4 days. Afebrile from day 3.",
         items=[("Room Charges - Semi Private", 4, 2800), ("Consultation", 4, 1000), ("Pharmacy", None, 14500),
                ("Lab Investigations", None, 7800), ("Nursing Charges", 4, 800)],
         bill_name="Dipak Sharma", bill_doa="15/11/2026", hours_ago=14.0, fmt="B", note="Name & date mismatch on bill"),
    dict(claim_id="CLM-1015", policy="DHS-26-100115", name="Farhan Sheikh", age=26, sex="M", si=500000, start="01/11/2026",
         hosp="HSP-1004", doa="15/11/2026", dod="20/11/2026", bill_no="MOT/26/7802",
         dx="Closed displaced fracture shaft of left femur following road traffic accident",
         proc="Closed reduction and intramedullary interlocking nailing, left femur",
         doctor="Dr. V. Shetty (Orthopaedic Surgeon)",
         history="Road traffic accident (two-wheeler skid) on 15/11/2026. Pain and deformity left thigh.",
         inv="X-ray left femur: displaced mid-shaft transverse fracture.",
         course="IM nailing under spinal anaesthesia on 16/11/2026. Mobilised non-weight bearing.",
         items=[("Room Charges - Twin Sharing", 5, 4000), ("Surgeon Fees", None, 45000), ("Anaesthetist Fees", None, 12000),
                ("OT Charges", None, 25000), ("Interlocking Nail Implant", None, 38000), ("Pharmacy & Medicines", None, 18000),
                ("Investigations (Lab & Radiology)", None, 9500), ("Nursing Charges", 5, 1000)],
         docs=ALL_DOCS + ["mlc"], accident=True, hours_ago=2.5, fmt="A", note="Accident within 30 days - waiting period exempt"),
    dict(claim_id="CLM-1016", policy="DHS-20-100116", name="Gopal Krishnan", age=55, sex="M", si=300000, start="01/09/2020",
         hosp="HSP-1006", doa="22/11/2026", dod="26/11/2026", bill_no="CHI-IP-44120",
         dx="Acute inferior wall STEMI", proc="Primary PTCA with drug eluting stent to RCA",
         doctor="Dr. Anil Rao (Interventional Cardiologist)",
         history="Sudden onset retrosternal chest pain for 2 hours with sweating.",
         inv="ECG: ST elevation II, III, aVF. Troponin I 12.4 ng/mL. Coronary angiography: 99% RCA occlusion.",
         course="Primary PTCA with 1 DES to RCA. ICCU monitoring 48 hours. Discharged stable.",
         items=[("ICCU Charges", 2, 9000), ("Room Charges - Single AC", 2, 3000), ("Cardiologist Fees", None, 60000),
                ("Cath Lab Charges", None, 55000), ("Drug Eluting Stent", None, 38000), ("Pharmacy & Medicines", None, 42000),
                ("Investigations", None, 18500), ("Consumables (Cath Lab)", None, 48000), ("Nursing Charges", 4, 1500)],
         hours_ago=1.0, fmt="B", note="Claim exceeds available sum insured"),
]


def money(n):
    return f"{n:,.0f}"


def render_items(items, fmt):
    lines, total = [], 0
    for desc, qty, rate in items:
        amt = (qty or 1) * rate
        total += amt
        if qty:
            mid = f"{qty} x {money(rate)}" if fmt == "A" else f"{qty} days @ {rate}"
        else:
            mid = "-"
        lines.append(f"{desc} | {mid} | {money(amt) if fmt == 'A' else amt}")
    return lines, total


def doc_texts(s):
    fmt = s["fmt"]
    hosp_name = HOSP[s["hosp"]]
    name = s["name"]
    out = {}
    if fmt == "A":
        out["discharge"] = f"""{hosp_name.upper()}
DISCHARGE SUMMARY
Hospital: {hosp_name}
Hospital ID: {s['hosp']}
Patient Name: {name}
Age / Sex: {s['age']} / {s['sex']}
Policy No: {s['policy']}
Date of Admission: {s['doa']}
Date of Discharge: {s['dod']}
Treating Doctor: {s['doctor']}
Chief Complaints: {s['history']}
Final Diagnosis: {s['dx']}
Procedure Performed: {s['proc']}
Investigations: {s['inv']}
Course in Hospital: {s['course']}
Condition at Discharge: Stable
Advice: Follow up after 7 days. Medicines as per prescription.
"""
    else:
        out["discharge"] = f"""{hosp_name}
--- Discharge Summary ---
Pt. Name: {name}    Age/Sex: {s['age']}/{s['sex']}
Policy #: {s['policy']}
DOA: {s['doa']}   DOD: {s['dod']}
Consultant: {s['doctor']}
Presenting complaints: {s['history']}
Dx: {s['dx']}
Treatment given: {s['proc']}
Investigations: {s['inv']}
Hospital course: {s['course']}
Discharged in stable condition.
"""
    lines, total = render_items(s["items"], fmt)
    total = s.get("total_override", total)
    bname = s.get("bill_name", name)
    bdoa = s.get("bill_doa", s["doa"])
    items_block = "\n".join(lines)
    if fmt == "A":
        out["bill"] = f"""{hosp_name.upper()}
FINAL BILL (IN-PATIENT) - ITEMISED
Hospital: {hosp_name}
Hospital ID: {s['hosp']}
Bill No: {s['bill_no']}
Patient Name: {bname}
Policy No: {s['policy']}
Date of Admission: {bdoa}
Date of Discharge: {s['dod']}
-----------------------------------------------
Particulars | Qty x Rate | Amount (INR)
{items_block}
-----------------------------------------------
Grand Total: Rs. {money(total)}
Authorised signatory, Billing Department
"""
    else:
        out["bill"] = f"""{hosp_name}
Hospital Bill / Invoice
Invoice # {s['bill_no']}
Pt. Name: {bname}
Policy #: {s['policy']}
DOA: {bdoa}   DOD: {s['dod']}
Description | Qty | Amt
{items_block}
Net Payable: INR {total}
"""
    out["policy_card"] = f"""DEMO GENERAL INSURANCE CO.
HEALTH E-CARD
Insured Name: {name}
Policy No: {s['policy']}
Plan: Demo Health Shield
Sum Insured: Rs. {money(s['si'])}
Valid From: {s['start']}
Age: {s['age']}  Gender: {s['sex']}
Cashless helpline: 1800-000-0000 (demo)
"""
    est = sum((q or 1) * r for _, q, r in s["items"])
    out["preauth"] = f"""REQUEST FOR CASHLESS HOSPITALISATION - PRE-AUTHORISATION FORM
Hospital Name: {hosp_name}
Hospital ID: {s['hosp']}
Patient Name: {name}
Policy No: {s['policy']}
Age: {s['age']}
Date of Admission: {s['doa']}
Provisional Diagnosis: {s['dx']}
Proposed Line of Treatment: {s['proc']}
Estimated Cost: Rs. {money(round(est * 0.9, -3))}
Treating Doctor: {s['doctor']}
"""
    out["id_proof"] = f"""IDENTITY PROOF (Photo ID - masked)
Name: {name}
ID Type: Aadhaar (masked)  XXXX XXXX {s['policy'][-4:]}
"""
    out["investigation"] = f"""{hosp_name}
LABORATORY & RADIOLOGY - INVESTIGATION REPORT
Patient Name: {name}
Report: {s['inv']}
Verified by: Consultant Pathologist / Radiologist
"""
    out["prescription"] = f"""{hosp_name}
PRESCRIPTION (Rx) - Discharge medication
Patient Name: {name}
Rx:
1. Tab. Paracetamol 650 mg - SOS
2. Tab. Pantoprazole 40 mg - OD x 5 days
Doctor: {s['doctor']}
"""
    if s.get("accident"):
        out["mlc"] = f"""MEDICO-LEGAL CERTIFICATE (MLC)
Hospital: {hosp_name}
MLC No: MLC/26/{s['claim_id'][-4:]}
Patient Name: {name}
Nature of injury: {s['history']}
Police station intimated: Yes
"""
    return out


FILENAMES = {
    "discharge": "discharge_summary.txt", "bill": "final_bill.txt", "policy_card": "policy_ecard.txt",
    "preauth": "preauth_form.txt", "id_proof": "id_proof.txt", "investigation": "investigation_report.txt",
    "prescription": "prescription.txt", "mlc": "mlc_certificate.txt",
}


def main():
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    manifest = []
    for s in SCENARIOS:
        folder = os.path.join(OUT, s["claim_id"])
        os.makedirs(folder)
        texts = doc_texts(s)
        for key in s.get("docs", ALL_DOCS):
            with open(os.path.join(folder, FILENAMES[key]), "w", encoding="utf-8") as f:
                f.write(texts[key])
        manifest.append({"claim_id": s["claim_id"], "policy_no": s["policy"], "hospital_id": s["hosp"],
                         "hours_ago": s["hours_ago"], "scenario": s["note"]})
    with open(os.path.join(OUT, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)
    print(f"Generated {len(manifest)} claim packets in {OUT}")


if __name__ == "__main__":
    main()
