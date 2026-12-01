"""The single master Excel file.

Layout: one row per contact person. When a company has several contacts, its
company columns (CompanyName ... Remark) are merged vertically across those rows.
"""

import os
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.CompanySearchAgent.normalize import (
    normalize_domain,
    normalize_name,
    phone_key,
    split_emails,
    split_phones,
)
from src.logger import get_logger

logger = get_logger(__name__)

SHEET_NAME = "CompanyImportFormat"
COMPANY_COLS = ["CompanyName", "Location", "Address", "Website", "IndustryType", "Remark"]
CONTACT_COLS = ["FirstName", "LastName", "Designation", "ContactType", "ContactNo", "Email", "ContactRemark", "FetchedAt"]
COLUMNS = COMPANY_COLS + CONTACT_COLS
WIDTHS = {
    "CompanyName": 32, "Location": 22, "Address": 45, "Website": 32, "IndustryType": 16, "Remark": 36,
    "FirstName": 14, "LastName": 14, "Designation": 20, "ContactType": 20,
    "ContactNo": 26, "Email": 30, "ContactRemark": 36, "FetchedAt": 20,
}


class MasterFileLocked(Exception):
    """The Excel file is open in another program (e.g. Excel) and cannot be overwritten."""


class MasterExcel:
    def __init__(self, path: Path):
        self.path = Path(path)
        # Each company: {CompanyName, Location, Website, IndustryType, Remark, "contacts": [ {FirstName, ...} ]}
        self.companies: list[dict] = []
        self.unsaved = False
        self._load()

    # ---------- reading ----------
    def _load(self):
        if not self.path.exists():
            logger.info("Master file does not exist yet, will create: %s", self.path)
            return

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

        for r in range(2, ws.max_row + 1):
            row = {col: get(r, col) for col in COLUMNS}
            if not any(row.values()):
                continue
            company = self.find_company(row["CompanyName"], row["Website"])
            if company is None:
                company = {col: row[col] for col in COMPANY_COLS}
                company["contacts"] = []
                self.companies.append(company)
            contact = {col: row[col] for col in CONTACT_COLS}
            if any(contact[c] for c in CONTACT_COLS if c != "FetchedAt"):
                company["contacts"].append(contact)

        logger.info("Loaded master file: %d companies, %d contacts", len(self.companies), self.contact_count())

    # ---------- lookups ----------
    def contact_count(self) -> int:
        return sum(len(c["contacts"]) for c in self.companies)

    def find_company(self, name: str, website: str) -> dict | None:
        """Same website domain, or same company name (ignoring Pvt/Ltd/punctuation), means same company."""
        domain, key = normalize_domain(website), normalize_name(name)
        for c in self.companies:
            if domain and domain == normalize_domain(c["Website"]):
                return c
            if key and key == normalize_name(c["CompanyName"]):
                return c
        return None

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
        """Rewrite the whole file. Written to a temp file first so a crash never corrupts the master."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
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
        for company in self.companies:
            contacts = company["contacts"] or [{}]
            start = row
            for contact in contacts:
                values = {**company, **contact}
                for c, col in enumerate(COLUMNS, 1):
                    cell = ws.cell(row, c, values.get(col) or None)
                    cell.alignment = wrap
                row += 1
            end = row - 1
            if end > start:
                for c in range(1, len(COMPANY_COLS) + 1):
                    ws.merge_cells(start_row=start, start_column=c, end_row=end, end_column=c)
            for c in range(1, len(COLUMNS) + 1):
                ws.cell(end, c).border = group_end

        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(row - 1, 1)}"

        tmp = self.path.with_name(f"~tmp_{self.path.name}")
        wb.save(tmp)
        try:
            os.replace(tmp, self.path)
        except PermissionError as e:
            tmp.unlink(missing_ok=True)
            raise MasterFileLocked(f"{self.path} is open in another program (close it in Excel)") from e
        self.unsaved = False
        logger.info("Saved master file: %d companies, %d contacts -> %s",
                    len(self.companies), self.contact_count(), self.path)
