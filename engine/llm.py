"""Optional LLM layer (Gemini, Azure OpenAI or OpenAI).

The copilot is fully functional without an LLM: extraction, rules, risk and
recommendations are deterministic and explainable. When credentials are set,
the LLM is used only to write grounded narratives (reviewer brief, patient
message) from the structured analysis - it never makes the decision.

Environment variables (any one provider):
  GEMINI_API_KEY, [GEMINI_MODEL]
  AZURE_OPENAI_ENDPOINT, AZURE_OPENAI_API_KEY, AZURE_OPENAI_DEPLOYMENT, [AZURE_OPENAI_API_VERSION]
  OPENAI_API_KEY, [OPENAI_MODEL]
"""
import json
import os
import urllib.request
import urllib.error


def _gemini_chat(system, user, max_tokens, images=None):
    key = os.getenv("GEMINI_API_KEY")
    configured = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
    models = [configured]
    for fallback in ("gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"):
        if fallback not in models:
            models.append(fallback)
    parts = [{"text": system + "\n\n" + user}]
    if images:
        for data, mime in images:
            import base64
            parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode("ascii")}})
    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
    }
    last_error = None
    auth_error = None
    body = None
    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                body = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            detail = f"Gemini {model} failed ({e.code}): {e.read().decode('utf-8', 'replace')[:300]}"
            last_error = detail
            if e.code in (400, 401, 403):
                auth_error = detail
        except Exception as e:
            last_error = f"Gemini {model} failed: {e}"
    if body is None:
        return None, auth_error or last_error or "Gemini request failed"
    candidates = body.get("candidates") or []
    if not candidates:
        return None, "Gemini returned no response"
    text_parts = candidates[0].get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in text_parts).strip()
    return (text, None) if text else (None, "Gemini returned an empty response")


def provider():
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if all(os.getenv(k) for k in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_DEPLOYMENT")):
        return "azure"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    return None


def chat(system, user, max_tokens=600):
    p = provider()
    if not p:
        return None, "No LLM configured (set GEMINI_API_KEY, AZURE_OPENAI_* or OPENAI_API_KEY)."
    try:
        if p == "gemini":
            return _gemini_chat(system, user, max_tokens)
        if p == "azure":
            from openai import AzureOpenAI
            client = AzureOpenAI(azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"], api_key=os.environ["AZURE_OPENAI_API_KEY"],
                                 api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-06-01"))
            model = os.environ["AZURE_OPENAI_DEPLOYMENT"]
        else:
            from openai import OpenAI
            client = OpenAI()
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        r = client.chat.completions.create(model=model, temperature=0.2, max_tokens=max_tokens,
                                           messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        return r.choices[0].message.content, None
    except Exception as e:  # keep demo resilient
        return None, f"LLM call failed: {e}"


def chat_json(system, user, max_tokens=1200):
    text, err = chat(system, user, max_tokens)
    if not text:
        return None, err
    try:
        cleaned = text.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`")
            if cleaned.lower().startswith("json"):
                cleaned = cleaned[4:].strip()
        return json.loads(cleaned), None
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1]), None
            except json.JSONDecodeError:
                pass
        return None, "AI returned data that could not be validated as JSON"


def extract_document_json(raw_text, doc_type, filename):
    system = (
        "You extract structured insurance claim data. Return ONLY valid JSON. "
        "Never infer missing facts or invent values. AI values are unverified. "
        "Use null for unknown values. Include each found field with evidence."
    )
    user = (
        f"Document filename: {filename}\nDocument type: {doc_type}\n\n"
        "Return JSON with this shape: "
        '{"fields":[{"field":"patient_name|policy_no|hospital_name|doctor|diagnosis|procedure|'
        'admission_date|discharge_date|bill_amount|prescriptions|investigation_findings|'
        'preauth_details|other","value":"string or number or null","page":1,'
        '"evidence":"short exact supporting snippet","confidence":0.0}]}.\n\n'
        "Document text:\n" + raw_text[:24000]
    )
    return chat_json(system, user, 1400)


REVIEWER_SYSTEM = (
    "You are a health-insurance claims assistant writing a brief for a human claims reviewer. "
    "Use ONLY the facts in the JSON provided. Cite policy clauses as [Clause X.Y] and guidelines by their code exactly as given. "
    "Never invent clauses, amounts or medical facts. Structure: 1) Summary (2 lines) 2) Key risks 3) Recommended action with rationale "
    "4) What to verify. Max 180 words."
)
PATIENT_SYSTEM = (
    "You write short, kind, plain-language claim updates for hospital patients in India. Use ONLY the JSON facts. "
    "No jargon; explain what is covered, what is missing, what the patient may need to pay and the next step. Max 120 words. "
    "Write in the requested language."
)


def reviewer_brief(context):
    return chat(REVIEWER_SYSTEM, json.dumps(context, default=str))


def patient_message(context, language="English"):
    return chat(PATIENT_SYSTEM, f"Language: {language}\n" + json.dumps(context, default=str), max_tokens=400)


def transcribe_image(data, filename):
    """Vision agent: transcribe a scanned bill / handwritten prescription to text (needs a vision-capable model)."""
    import base64
    p = provider()
    if not p:
        return None, "Image uploaded but no vision LLM is configured - set GEMINI_API_KEY, AZURE_OPENAI_* or OPENAI_API_KEY, or upload a PDF/TXT."
    mime = "image/png" if filename.endswith(".png") else "image/webp" if filename.endswith(".webp") else "image/jpeg"
    b64 = base64.b64encode(data).decode()
    try:
        if p == "gemini":
            mime = "image/png" if filename.lower().endswith(".png") else "image/webp" if filename.lower().endswith(".webp") else "image/jpeg"
            prompt = ("Transcribe this medical/insurance document exactly as plain text. Keep the document title on the first line. "
                      "Write fields as 'Label: value' lines (Patient Name, Policy No, Date of Admission, Date of Discharge, Diagnosis, "
                      "Bill No, Grand Total). Write bill line items as 'Description | qty x rate | amount'. Mark illegible text as [illegible].")
            text, err = _gemini_chat("You transcribe medical and insurance documents without interpreting or inferring illegible text.", prompt, 1500,
                                     images=[(data, mime)])
            return text, err
        if p == "azure":
            from openai import AzureOpenAI
            client = AzureOpenAI(azure_endpoint=os.environ["AZURE_OPENAI_ENDPOINT"], api_key=os.environ["AZURE_OPENAI_API_KEY"],
                                 api_version=os.getenv("AZURE_OPENAI_API_VERSION", "2024-06-01"))
            model = os.environ["AZURE_OPENAI_DEPLOYMENT"]
        else:
            from openai import OpenAI
            client = OpenAI()
            model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        prompt = ("Transcribe this medical/insurance document exactly as plain text. Keep the document title on the first line. "
                  "Write fields as 'Label: value' lines (Patient Name, Policy No, Date of Admission, Date of Discharge, Diagnosis, "
                  "Bill No, Grand Total). Write bill line items as 'Description | qty x rate | amount'. Mark illegible text as [illegible].")
        r = client.chat.completions.create(model=model, temperature=0, max_tokens=1500, messages=[{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}])
        return r.choices[0].message.content, None
    except Exception as e:
        return None, f"Vision transcription failed: {e}"
