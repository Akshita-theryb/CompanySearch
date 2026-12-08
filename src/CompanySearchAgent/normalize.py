"""Helpers to clean and compare company names, websites, phones and emails."""

import re

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Indian numbers in the common written forms:
#   98290 73333 | +91-9829073333 | 0141-2330000 | (0141) 2330000 | +91 0141-2331308 | +91 141 2331308
PHONE_RE = re.compile(
    r"(?:\+?91[\s\-]?)?(?:\(?0\d{2,4}\)?[\s\-]?\d{6,8}|[6-9]\d{4}[\s\-]?\d{5})"
    r"|\+91[\s\-]?[1-9]\d{1,3}[\s\-]\d{6,8}"
)
PIN_RE = re.compile(r"\b[1-9]\d{2}\s?\d{3}\b")  # Indian PIN code, e.g. 302013 or 302 013

# Sites that list many companies. They are good sources, but never a company's own website.
DIRECTORY_DOMAINS = (
    "indiamart.com", "justdial.com", "tradeindia.com", "exportersindia.com", "facebook.com",
    "linkedin.com", "instagram.com", "twitter.com", "x.com", "youtube.com", "google.com",
    "zaubacorp.com", "tofler.in", "thecompanycheck.com", "falconebiz.com", "crunchbase.com",
    "wikipedia.org", "sulekha.com", "yellowpages", "dial4trade.com", "go4worldbusiness.com",
    "alibaba.com", "made-in-china.com", "kompass.com", "dnb.com", "zoominfo.com", "glassdoor",
    "ambitionbox.com", "naukri.com", "apollo.io", "rocketreach.co", "wa.me", "whatsapp.com",
    # International directories and registries
    "europages", "wlw.de", "thomasnet.com", "opencorporates.com", "company-information.service.gov.uk",
    "yelp.", "bbb.org", "manta.com", "globalsources.com", "tradekey.com", "ec21.com", "indiatradefair",
    "bizapedia.com", "northdata.", "firmenwissen.", "cylex", "hotfrog.", "infobel.", "yell.com",
)

_IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
_NAME_NOISE = re.compile(r"\b(pvt|private|ltd|limited|llp|co|company|inc|the|m/s|ms)\b")


def normalize_domain(website: str | None) -> str:
    """'https://www.Example.com/contact' -> 'example.com'. Returns '' if it is not a URL."""
    if not website:
        return ""
    w = website.strip().lower()
    if " " in w or "." not in w:
        return ""
    w = re.sub(r"^[a-z]+://", "", w).split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    return w.removeprefix("www.")


def is_directory_domain(website: str | None) -> bool:
    domain = normalize_domain(website)
    return any(domain == d or domain.endswith("." + d) or d in domain for d in DIRECTORY_DOMAINS)


def normalize_name(name: str | None) -> str:
    """'Mangla Ispat (Jaipur) Pvt. Ltd.' -> 'mangla ispat jaipur'."""
    if not name:
        return ""
    n = re.sub(r"[^a-z0-9 ]", " ", name.lower())
    n = _NAME_NOISE.sub(" ", n)
    return " ".join(n.split())


def phone_key(phone: str) -> str:
    """Last 10 digits, used to compare numbers written in different formats."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-10:]


def clean_phone(phone: str) -> str:
    """Digits only, without the +91 country code. Landlines keep their leading 0 (01412331308).
    Returns '' if it is too short to be a real number."""
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("91") and (len(digits) == 12 or (len(digits) == 13 and digits[2] == "0")):
        digits = digits[2:]  # +91 9829073333 / +91 0141 2331308
    if len(digits) == 10 and digits[0] in "12345":
        digits = "0" + digits  # +91 141 2331308 -> 01412331308
    return digits if 10 <= len(digits) <= 12 else ""


def is_mobile(phone: str) -> bool:
    return len(phone) == 10 and phone[0] in "6789"


def split_phones(cell: str | None) -> list[str]:
    """'8094013204/8094013216' or '9314521396, 9314519741' -> list of numbers."""
    return [p.strip() for p in re.split(r"[/,;|]", cell or "") if p.strip()]


def clean_email(email: str | None) -> str:
    e = (email or "").strip().lower().removeprefix("mailto:").strip(".,;")
    if not EMAIL_RE.fullmatch(e) or e.endswith(_IMAGE_EXT):
        return ""
    return e


def split_emails(cell: str | None) -> list[str]:
    """'a@x.com, b@x.com' -> ['a@x.com', 'b@x.com']."""
    return [e for e in (clean_email(x) for x in re.split(r"[,;/\s]+", cell or "")) if e]


def find_emails(text: str) -> list[str]:
    return list(dict.fromkeys(e for e in (clean_email(m) for m in EMAIL_RE.findall(text)) if e))


def find_phones(text: str) -> list[str]:
    seen, out = set(), []
    for m in PHONE_RE.findall(text):
        p = clean_phone(m)
        if p and phone_key(p) not in seen:
            seen.add(phone_key(p))
            out.append(p)
    return out


def unique_phones(phones) -> list[str]:
    """Remove duplicates that are the same number written differently."""
    seen, out = set(), []
    for p in phones:
        p = clean_phone(p)
        if p and phone_key(p) not in seen:
            seen.add(phone_key(p))
            out.append(p)
    return out
