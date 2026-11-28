import re
from datetime import datetime, date
from difflib import SequenceMatcher

DATE_FORMATS = ["%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%b %d, %Y", "%d/%m/%y"]


def parse_date(value):
    if not value:
        return None
    if isinstance(value, date):
        return value
    v = str(value).strip().rstrip(".,")
    m = re.search(r"\d{1,4}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{1,2}[\s\-][A-Za-z]{3,9}[\s\-,]+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},\s*\d{4}", v)
    if m:
        v = m.group(0)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(v, fmt).date()
        except ValueError:
            continue
    return None


def parse_money(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    v = re.sub(r"(?i)rs\.?|inr|₹|/-", "", str(value)).replace(",", "").strip()
    m = re.search(r"\d+(?:\.\d+)?", v)
    return float(m.group(0)) if m else None


def norm_name(name):
    if not name:
        return ""
    n = re.sub(r"(?i)\b(mr|mrs|ms|miss|dr|shri|smt)\.?\s+", "", name)
    return re.sub(r"[^a-z ]", "", n.lower()).strip()


def similarity(a, b):
    return SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()


def inr(n):
    if n is None:
        return "-"
    n = float(n)
    neg = n < 0
    n = abs(round(n))
    s = str(int(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return ("-" if neg else "") + "₹" + s


def months_between(d1, d2):
    """Whole months of coverage from d1 to d2."""
    m = (d2.year - d1.year) * 12 + (d2.month - d1.month)
    if d2.day < d1.day:
        m -= 1
    return m
