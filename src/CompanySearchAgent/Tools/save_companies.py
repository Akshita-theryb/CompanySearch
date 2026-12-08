"""save_companies tool: validates what the model found and writes it to the master Excel file.

The model never writes the file itself:
- Every phone number, email, person name and address the model sends must appear in a page
  or search result fetched in this session, otherwise it is dropped (no made-up data).
- The company's official website is scraped by Python, and EVERY phone number, email and
  address found there is added, even if the model left some out (nothing gets lost).
- Directory links (IndiaMART, JustDial, Facebook...) are never stored as the website.
"""

import re
from datetime import datetime
from typing import Callable

from src.CompanySearchAgent.excel_store import MasterExcel, MasterFileLocked
from src.CompanySearchAgent.normalize import (
    clean_email,
    clean_phone,
    is_directory_domain,
    is_mobile,
    phone_key,
    unique_phones,
)
from src.CompanySearchAgent.questionnaire import SearchRequest
from src.logger import get_logger

logger = get_logger(__name__)

CONTACT_TYPES = ["Registred Mobile No.", "Mobile", "Landline", "Email", "No direct contact"]

SAVE_COMPANIES_TOOL = {
    "type": "function",
    "function": {
        "name": "save_companies",
        "description": (
            "Save companies and their contact persons to the master Excel file. Call it in "
            "batches of 3-5 companies as soon as you have their details. The official website is "
            "re-checked automatically and every phone/email/address found on it is added. "
            "Duplicates are merged. Returns what was saved, what was rejected and why, and "
            "progress toward the target."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "companies": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "company_name": {"type": "string"},
                            "location": {"type": "string", "description": "'Area, City' for India (e.g. 'VKI Area, Jaipur'), 'Area, City, Country' elsewhere"},
                            "address": {"type": "string", "description": "Full postal address(es) with postal / PIN code, exactly as found"},
                            "website": {"type": "string", "description": "The company's OWN website (not a directory like IndiaMART/Europages/ThomasNet, not Facebook)"},
                            "remark": {"type": "string", "description": "What the company deals in, e.g. 'TMT bars and tubular poles'"},
                            "general_phone_numbers": {"type": "array", "items": {"type": "string"},
                                                      "description": "ALL company numbers not tied to a named person"},
                            "general_emails": {"type": "array", "items": {"type": "string"},
                                               "description": "ALL company emails not tied to a named person (info@, sales@, ...)"},
                            "contacts": {
                                "type": "array",
                                "description": "One entry per NAMED person (owner, director, partner, manager...). Include people even if they have no direct number.",
                                "items": {
                                    "type": "object",
                                    "properties": {
                                        "first_name": {"type": "string"},
                                        "last_name": {"type": "string"},
                                        "designation": {"type": "string"},
                                        "phone_numbers": {"type": "array", "items": {"type": "string"}},
                                        "emails": {"type": "array", "items": {"type": "string"}},
                                        "description": {"type": "string", "description": "Short note about this person"},
                                    },
                                },
                            },
                        },
                        "required": ["company_name"],
                    },
                }
            },
            "required": ["companies"],
        },
    },
}


class Evidence:
    """Everything the tools returned in this session, used to verify saved details."""

    def __init__(self):
        self._chunks: list[str] = []
        self._lower = ""
        self._digits = ""

    def add(self, text: str):
        self._chunks.append(text)
        self._lower = "\n".join(self._chunks).lower()
        # Digits only, with each chunk separated so numbers never join across chunks.
        self._digits = "|".join(re.sub(r"[^\d\n]", "", c).replace("\n", "|") for c in self._chunks)

    def has_phone(self, phone: str) -> bool:
        return phone_key(phone) in self._digits

    def has_text(self, text: str) -> bool:
        return text.lower() in self._lower

    def has_address(self, address: str) -> bool:
        """Addresses get reformatted (commas, dashes), so check that most of their words were seen."""
        words = [w for w in re.findall(r"[a-z0-9]+", address.lower()) if len(w) >= 3 or w.isdigit()]
        if not words:
            return False
        seen = sum(1 for w in words if w in self._lower)
        return seen / len(words) >= 0.7


def _s(value) -> str:
    return str(value).strip() if value is not None else ""


def _as_list(value) -> list[str]:
    """Model may send a list, a single string, or 'a / b, c'."""
    if value is None:
        return []
    if isinstance(value, str):
        return [v for v in re.split(r"[/,;|]", value) if v.strip()]
    if isinstance(value, list):
        return [_s(v) for v in value if _s(v)]
    return [_s(value)]


def _verified_phones(values, evidence: Evidence, name: str, notes: list) -> list[str]:
    out = []
    for p in _as_list(values):
        cp = clean_phone(p)
        if not cp:
            continue
        if evidence.has_phone(cp):
            out.append(cp)
        else:
            notes.append(f"{name}: dropped phone {p} (not found on any fetched page)")
    return unique_phones(out)


def _verified_emails(values, evidence: Evidence, name: str, notes: list) -> list[str]:
    out = []
    for e in _as_list(values):
        ce = clean_email(e)
        if not ce:
            continue
        if evidence.has_text(ce):
            out.append(ce)
        else:
            notes.append(f"{name}: dropped email {ce} (not found on any fetched page)")
    return list(dict.fromkeys(out))


def _phone_type(phones: list[str]) -> str:
    return "Registred Mobile No." if any(is_mobile(p) for p in phones) else "Landline"


def save_companies(companies, store: MasterExcel, request: SearchRequest, evidence: Evidence,
                   get_site: Callable[[str], dict | None], report: dict | None = None) -> tuple[str, int]:
    """Returns (message for the model, number of NEW companies added).
    get_site(url) returns the scraped website data (cached per domain) or None.
    report: if given, filled with the same details as structured data (for run tracking)."""
    if not isinstance(companies, list):
        return "Error: 'companies' must be a list of company objects.", 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    added_companies, n_added, n_updated, notes = [], 0, 0, []

    for raw in companies:
        if not isinstance(raw, dict):
            continue
        name = _s(raw.get("company_name"))
        if not name:
            notes.append("skipped an entry with no company_name")
            continue

        # ---- official website: never a directory page; scrape it to get everything ----
        website = _s(raw.get("website"))
        site = None
        if website and is_directory_domain(website):
            notes.append(f"{name}: '{website}' is a directory/social page, not the company's own "
                         "website - search for the official site and save again if found")
            website = ""
        if website:
            site = get_site(website)
            if site and site["ok"]:
                website = site["url"]

        # ---- named people (verified against fetched pages) ----
        persons = []
        for rc in raw.get("contacts") or []:
            if not isinstance(rc, dict):
                continue
            first, last = _s(rc.get("first_name")), _s(rc.get("last_name"))
            phones = _verified_phones(rc.get("phone_numbers"), evidence, name, notes)
            emails = _verified_emails(rc.get("emails") or rc.get("email"), evidence, name, notes)
            if first and not evidence.has_text(first):
                notes.append(f"{name}: dropped person '{first} {last}' (name not found on any fetched page)")
                first = last = ""
            if not first:
                # No usable name -> these details belong to the company's general row.
                raw.setdefault("general_phone_numbers", [])
                raw["general_phone_numbers"] = _as_list(raw["general_phone_numbers"]) + phones
                raw["general_emails"] = _as_list(raw.get("general_emails")) + emails
                continue
            if any(is_mobile(p) for p in phones):
                ctype = "Mobile"
            elif phones:
                ctype = "Landline"
            elif emails:
                ctype = "Email"
            else:
                ctype = "No direct contact"  # named person (e.g. director) without a published number
            persons.append({
                "FirstName": first, "LastName": last, "Designation": _s(rc.get("designation")),
                "ContactType": ctype, "ContactNo": "/".join(phones), "Email": ", ".join(emails),
                "ContactRemark": _s(rc.get("description")), "FetchedAt": now,
            })

        # ---- company general numbers/emails: model's + EVERYTHING found on the website ----
        gen_phones = _verified_phones(raw.get("general_phone_numbers"), evidence, name, notes)
        gen_emails = _verified_emails(raw.get("general_emails"), evidence, name, notes)
        if site and site["ok"]:
            gen_phones = unique_phones(gen_phones + site["phones"])
            gen_emails = list(dict.fromkeys(gen_emails + site["emails"]))
        person_phone_keys = {phone_key(p) for c in persons for p in c["ContactNo"].split("/") if p}
        person_emails = {e for c in persons for e in c["Email"].split(", ") if e}
        gen_phones = [p for p in gen_phones if phone_key(p) not in person_phone_keys]
        gen_emails = [e for e in gen_emails if e not in person_emails]

        has_contact = gen_phones or gen_emails or any(c["ContactNo"] or c["Email"] for c in persons)
        if not has_contact:
            notes.append(f"{name}: not saved - no verified phone number or email")
            continue

        contacts = []
        if gen_phones or gen_emails:
            contacts.append({
                "FirstName": "", "LastName": "", "Designation": "",
                "ContactType": _phone_type(gen_phones) if gen_phones else "Email",
                "ContactNo": "/".join(gen_phones), "Email": ", ".join(gen_emails),
                "ContactRemark": "Company contact", "FetchedAt": now,
            })
        contacts += persons

        # ---- address: model's (verified), else the ones found on the website ----
        address = _s(raw.get("address"))
        if address and not evidence.has_address(address):
            notes.append(f"{name}: dropped address '{address}' (not found on any fetched page)")
            address = ""
        if not address and site and site["ok"] and site["addresses"]:
            address = " | ".join(site["addresses"][:3])

        # ---- add or merge into the master file ----
        # Same company = same website; without a website: same phone/email, or same name in the same city.
        location = _s(raw.get("location")) or request.city or request.state or request.country
        all_phones = [p for c in contacts for p in c["ContactNo"].split("/") if p]
        all_emails = [e for c in contacts for e in c["Email"].split(", ") if e]
        company, reason = store.match_company(name, website, location, all_phones, all_emails)
        is_new = company is None
        if is_new:
            company = store.add_company({
                "CompanyName": name,
                "Location": location,
                "Address": address,
                "Website": website,
                "IndustryType": request.industry_type,
                "Remark": _s(raw.get("remark")),
            })
        else:
            for col, value in (("Address", address), ("Website", website), ("Remark", _s(raw.get("remark")))):
                if value and not company.get(col):
                    company[col] = value
                    store.unsaved = True
                    notes.append(f"{name}: filled missing {col}")

        results = [store.add_contact(company, c) for c in contacts]
        added, updated = results.count("added"), results.count("updated")
        n_added += added
        n_updated += updated
        if is_new:
            added_companies.append(f"{name} ({len(company['contacts'])} contact rows)")
        else:
            same = f"'{company['CompanyName']}', {reason}" if company["CompanyName"] != name else reason
            if added or updated:
                notes.append(f"{name}: already in master file ({same}) - {added} contact(s) added, {updated} updated")
            else:
                notes.append(f"{name}: already in master file ({same}) with the same details - skipped")

    saved_msg = ""
    if store.unsaved:
        try:
            store.save()
            saved_msg = "Written to the master Excel file."
        except MasterFileLocked as e:
            logger.error("%s", e)
            saved_msg = "Kept in memory; the Excel file is open in another program and will be written later."

    logger.info("save_companies: %d new companies, %d contacts added, %d updated",
                len(added_companies), n_added, n_updated)
    for n in notes:
        logger.info("  %s", n)

    if report is not None:
        report.update(companies_added=list(added_companies), contacts_added=n_added, contacts_updated=n_updated,
                      notes=list(notes), file_written=saved_msg.startswith("Written"),
                      file_locked=store.unsaved)

    msg = [f"Saved {len(added_companies)} new companies; {n_added} contact rows added, {n_updated} updated. {saved_msg}"]
    if added_companies:
        msg.append("New: " + ", ".join(added_companies))
    if notes:
        msg.append("Notes:\n- " + "\n- ".join(notes))
    return "\n".join(msg), len(added_companies)
