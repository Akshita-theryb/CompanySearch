"""The single master Excel file.

Layout: one row per contact person. When a company has several contacts, its
company columns (CompanyName ... Remark) are merged vertically across those rows.
"""

import copy
import io
import os
import threading
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.CompanySearchAgent.normalize import (
    is_directory_domain,
    normalize_name,
    phone_key,
    same_place,
    site_key,
    split_emails,
    split_phones,
)
from src.logger import get_logger

logger = get_logger(__name__)

SHEET_NAME = "CompanyImportFormat"
COMPANY_COLS = ["CompanyName", "Location", "Address", "Website", "IndustryType", "Remark"]
CONTACT_COLS = ["FirstName", "LastName", "Designation", "ContactType", "ContactNo", "Email", "ContactRemark", "FetchedAt"]
SERIAL_COL = "SrNo"  # 1, 2, 3... per company; written by build_workbook, never stored
GROUP_COLS = [SERIAL_COL] + COMPANY_COLS  # merged across a company's contact rows
COLUMNS = GROUP_COLS + CONTACT_COLS
WIDTHS = {
    "SrNo": 7, "CompanyName": 32, "Location": 22, "Address": 45, "Website": 32, "IndustryType": 16, "Remark": 36,
    "FirstName": 14, "LastName": 14, "Designation": 20, "ContactType": 20,
    "ContactNo": 26, "Email": 30, "ContactRemark": 36, "FetchedAt": 20,
}


class MasterFileLocked(Exception):
    """The Excel file is open in another program (e.g. Excel) and cannot be overwritten."""


def build_workbook(companies: list[dict]) -> openpyxl.Workbook:
    """The master file layout. Used for the file on disk and for downloads, so both are identical."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = SHEET_NAME

    header_fill = PatternFill("solid", fgColor="1F4E78")
    for c, col in enumerate(COLUMNS, 1):
        cell = ws.cell(1, c, col)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.column_dimensions[get_column_letter(c)].width = WIDTHS.get(col, 18)

    wrap = Alignment(vertical="center", wrap_text=True)
    group_end = Border(bottom=Side(style="thin", color="999999"))
    row = 2
    for serial, company in enumerate(companies, 1):
        contacts = company["contacts"] or [{}]
        start = row
        for contact in contacts:
            values = {**company, **contact, SERIAL_COL: serial}
            for c, col in enumerate(COLUMNS, 1):
                cell = ws.cell(row, c, values.get(col) or None)
                cell.alignment = wrap
            row += 1
        end = row - 1
        if end > start:
            for c in range(1, len(GROUP_COLS) + 1):
                ws.merge_cells(start_row=start, start_column=c, end_row=end, end_column=c)
        for c in range(1, len(COLUMNS) + 1):
            ws.cell(end, c).border = group_end

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(row - 1, 1)}"
    return wb


def workbook_bytes(companies: list[dict]) -> bytes:
    buf = io.BytesIO()
    build_workbook(companies).save(buf)
    return buf.getvalue()


class MasterExcel:
    """All companies in memory + the file on disk.

    Thread safety: hold `lock` while changing companies (the agent holds it for a whole
    save_companies call). Readers use snapshot()/rows(), which copy under the lock.
    `version` goes up on every change so viewers know when to refresh.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        # Each company: {CompanyName, Location, Website, IndustryType, Remark, "contacts": [ {FirstName, ...} ]}
        self.companies: list[dict] = []
        self.lock = threading.RLock()
        self.version = 0
        self._unsaved = False
        self._mtime: float | None = None
        self._load()

    @property
    def unsaved(self) -> bool:
        return self._unsaved

    @unsaved.setter
    def unsaved(self, value: bool):
        if value:
            self.version += 1  # anything that marks the data dirty is a change viewers should see
        self._unsaved = value

    # ---------- reading ----------
    def snapshot(self) -> list[dict]:
        """Deep copy of all companies, safe to use while a search is writing."""
        with self.lock:
            return copy.deepcopy(self.companies)

    def rows(self) -> tuple[int, list[dict]]:
        """(version, one dict per Excel row) - the same rows the file has; _company groups a company's rows."""
        with self.lock:
            out = []
            for i, company in enumerate(self.companies):
                for contact in company["contacts"] or [{}]:
                    row = {SERIAL_COL: str(i + 1)}
                    row.update({col: company.get(col, "") or "" for col in COMPANY_COLS})
                    row.update({col: contact.get(col, "") or "" for col in CONTACT_COLS})
                    row["_company"] = i
                    out.append(row)
            return self.version, out

    def reload_if_changed(self) -> bool:
        """Re-read the file if someone else changed it on disk and we have nothing unsaved."""
        with self.lock:
            if self._unsaved or not self.path.exists():
                return False
            mtime = self.path.stat().st_mtime
            if self._mtime is not None and mtime == self._mtime:
                return False
            self.companies = []
            self._load()
            self.version += 1
            return True

    def _load(self):
        if not self.path.exists():
            logger.info("Master file does not exist yet, will create: %s", self.path)
            return

        self._mtime = self.path.stat().st_mtime
        wb = openpyxl.load_workbook(self.path)
        ws = wb[SHEET_NAME] if SHEET_NAME in wb.sheetnames else wb.active

        # Merged cells only store the value in their top-left cell; spread it to every cell.
        merged = {}
        for rng in ws.merged_cells.ranges:
            value = ws.cell(rng.min_row, rng.min_col).value
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    merged[(r, c)] = value

        header = {str(ws.cell(1, c).value).strip(): c for c in range(1, ws.max_column + 1) if ws.cell(1, c).value}

        def get(r, col):
            c = header.get(col)
            if not c:
                return ""
            v = merged.get((r, c), ws.cell(r, c).value)
            return "" if v is None else str(v).strip()

        # Rows of one company share its SrNo (merged cell). Group by that, not by matching names, so two
        # different companies with the same name stay apart. Rows without SrNo (typed in by hand)
        # join the company with exactly the same name and website.
        groups: dict[tuple, dict] = {}
        for r in range(2, ws.max_row + 1):
            row = {col: get(r, col) for col in COLUMNS}
            if not any(row.values()):
                continue
            key = (("sr", row[SERIAL_COL]) if row[SERIAL_COL]
                   else ("name", row["CompanyName"].lower(), site_key(row["Website"])))
            company = groups.get(key)
            if company is None:
                company = {col: row[col] for col in COMPANY_COLS}
                company["contacts"] = []
                self.companies.append(company)
                groups[key] = company
            contact = {col: row[col] for col in CONTACT_COLS}
            if any(contact[c] for c in CONTACT_COLS if c != "FetchedAt"):
                company["contacts"].append(contact)

        logger.info("Loaded master file: %d companies, %d contacts", len(self.companies), self.contact_count())

    # ---------- lookups ----------
    def contact_count(self) -> int:
        return sum(len(c["contacts"]) for c in self.companies)

    def find_company(self, name: str, website: str = "", location: str = "",
                     phones=(), emails=()) -> dict | None:
        return self.match_company(name, website, location, phones, emails)[0]

    def match_company(self, name: str, website: str = "", location: str = "",
                      phones=(), emails=()) -> tuple[dict | None, str]:
        """The company already in the file that this one is, and why: (company, reason) or (None, "").

        1. Both have a website: same site = same company (whatever the names); different sites =
           different companies (even with the same name).
        2. Otherwise (one or both without a website): a shared phone number or email = same company.
        3. Otherwise: same name (ignoring Pvt/Ltd, Shri/Shree, plurals...) in the same city = same company.
           Same name in a different city = a different company.
        """
        site = site_key(website)
        if site:
            for c in self.companies:
                if site_key(c["Website"]) == site:
                    return c, "same website"
        # Companies that both have a website but different ones are never the same.
        others = [c for c in self.companies if not (site and site_key(c["Website"]))]

        phone_keys = {k for k in (phone_key(p) for p in phones) if len(k) == 10}
        # A directory's address (e.g. ...@indiamart.com) can appear on many listings: not evidence.
        email_set = {e for e in (x.strip().lower() for x in emails) if e and not is_directory_domain(e.split("@")[-1])}
        if phone_keys or email_set:
            for c in others:
                c_phones = {phone_key(p) for ct in c["contacts"] for p in split_phones(ct.get("ContactNo"))}
                if phone_keys & c_phones:
                    return c, "same phone number"
                c_emails = {e for ct in c["contacts"] for e in split_emails(ct.get("Email"))}
                if email_set & c_emails:
                    return c, "same email"

        key = normalize_name(name)
        if key:
            for c in others:
                if key == normalize_name(c["CompanyName"]) and same_place(location, c["Location"]):
                    return c, "same name and city"
        return None, ""

    @staticmethod
    def _full_name(contact: dict) -> str:
        return " ".join(f'{contact.get("FirstName", "")} {contact.get("LastName", "")}'.lower().split())

    def existing_names(self, industry_type: str = "", limit: int = 150) -> list[str]:
        """Company names already in the file (same industry first), so the agent can skip them."""
        same = [c["CompanyName"] for c in self.companies if c["IndustryType"].lower() == industry_type.lower()]
        return same[:limit]

    # ---------- writing ----------
    def add_company(self, company: dict) -> dict:
        company = {col: company.get(col, "") for col in COMPANY_COLS} | {"contacts": []}
        self.companies.append(company)
        self.unsaved = True
        return company

    def add_contact(self, company: dict, contact: dict) -> str:
        """Add a contact row, or merge it into the matching existing row.

        - A named person matches the existing row with the same name.
        - A row without a name is the company's general contact; there is only one per company.
          Numbers/emails that already belong to a named person are not repeated in it.
        Returns 'added', 'updated' or 'duplicate'.
        """
        contact = {col: contact.get(col, "") for col in CONTACT_COLS}
        name = self._full_name(contact)
        phones = split_phones(contact["ContactNo"])
        emails = split_emails(contact["Email"])

        if not name:
            person_phones = {phone_key(p) for c in company["contacts"] if self._full_name(c)
                             for p in split_phones(c.get("ContactNo"))}
            person_emails = {e for c in company["contacts"] if self._full_name(c) for e in split_emails(c.get("Email"))}
            phones = [p for p in phones if phone_key(p) not in person_phones]
            emails = [e for e in emails if e not in person_emails]
            if not phones and not emails:
                return "duplicate"

        target = next((c for c in company["contacts"] if self._full_name(c) == name), None)
        if target is None:
            contact["ContactNo"], contact["Email"] = "/".join(phones), ", ".join(emails)
            company["contacts"].append(contact)
            self.unsaved = True
            return "added"

        old_phones = split_phones(target.get("ContactNo"))
        old_emails = split_emails(target.get("Email"))
        new_phones = [p for p in phones if phone_key(p) not in {phone_key(o) for o in old_phones}]
        new_emails = [e for e in emails if e not in old_emails]
        filled = [col for col in ("Designation", "ContactType", "ContactRemark") if not target.get(col) and contact.get(col)]
        if not new_phones and not new_emails and not filled:
            return "duplicate"

        target["ContactNo"] = "/".join(old_phones + new_phones)
        target["Email"] = ", ".join(old_emails + new_emails)
        for col in filled:
            target[col] = contact[col]
        target["FetchedAt"] = contact["FetchedAt"] or target.get("FetchedAt", "")
        self.unsaved = True
        return "updated"

    def save(self):
        """Rewrite the whole file. Written to a temp file first so a crash never corrupts the master.
        Raises MasterFileLocked if the file is open in another program (nothing is lost: it stays in memory)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            version = self.version
            wb = build_workbook(self.companies)
            n_companies, n_contacts = len(self.companies), self.contact_count()

            tmp = self.path.with_name(f"~tmp_{self.path.name}")
            wb.save(tmp)
            try:
                os.replace(tmp, self.path)
            except PermissionError as e:
                tmp.unlink(missing_ok=True)
                raise MasterFileLocked(f"{self.path} is open in another program (close it in Excel)") from e
            self._mtime = self.path.stat().st_mtime
            if self.version == version:
                self._unsaved = False
        logger.info("Saved master file: %d companies, %d contacts -> %s", n_companies, n_contacts, self.path)
