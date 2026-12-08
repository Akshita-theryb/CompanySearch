"""Website scraper tool: opens a company site plus its contact/about/team pages and
collects every phone number, email, address and named contact link.

scrape_site() returns structured data (used by Python to make sure nothing is lost when
saving); scrape_website() returns the same data as text for the model.
"""

import json
import re
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests
import urllib3
from bs4 import BeautifulSoup

from src.CompanySearchAgent.normalize import (
    PIN_RE,
    clean_email,
    clean_phone,
    find_emails,
    find_phones,
    phone_key,
    unique_phones,
)
from src.CompanySearchAgent.Tools.web_search import tavily_extract
from src.logger import get_logger

logger = get_logger(__name__)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-IN,en;q=0.9",
}
# Links worth opening, best first. Contact pages hold most details, so they come first.
LINK_PRIORITY = (
    ("contact", "reach", "enquiry", "inquiry", "get-in-touch", "connect"),
    ("team", "management", "director", "leadership", "board", "people", "founder", "key-person"),
    ("about", "company", "profile", "who-we-are", "overview"),
    ("location", "branch", "office", "plant", "unit", "facilit"),
)
MAX_EXTRA_PAGES = 5
MAX_ADDRESSES = 6
MIN_TEXT = 300  # a page with less text than this was probably built with JavaScript
ADDRESS_WORDS = ("plot", "road", "area", "industrial", "sector", "nagar", "marg", "phase", "riico",
                 "street", "near", "opp", "colony", "estate", "zone", "village", "tehsil", "district",
                 "highway", "floor", "building", "complex", "shop", "khasra", "vki", "sitapura",
                 "block", "lane", "chowk", "bazar", "bazaar", "mandi", "park", "tower", "house")
TEXT_LIMIT = 3000  # characters of page text per page sent to the model

SCRAPE_WEBSITE_TOOL = {
    "type": "function",
    "function": {
        "name": "scrape_website",
        "description": (
            "Open a company's official website and its Contact / About / Team / Directors pages. "
            "Returns ALL phone numbers, emails, addresses, named contact links (e.g. 'Call Mukund' "
            "-> number) and page text where people's names and designations appear."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Website URL or domain, e.g. https://www.premierbarsltd.com"},
            },
            "required": ["url"],
        },
    },
}


# ---------------- fetching ----------------
def _fetch(url: str) -> tuple[str, str]:
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
    except requests.exceptions.SSLError:
        # Many small company sites have broken certificates; we only read public pages.
        resp = requests.get(url, headers=HEADERS, timeout=20, verify=False)
    resp.raise_for_status()
    if "html" not in resp.headers.get("Content-Type", "html"):
        raise ValueError(f"not an HTML page ({resp.headers.get('Content-Type')})")
    return resp.url, resp.text


# ---------------- parsing helpers ----------------
def _decode_cfemail(hex_str: str) -> str:
    """Cloudflare hides emails as hex; decode them back."""
    try:
        key = int(hex_str[:2], 16)
        return "".join(chr(int(hex_str[i:i + 2], 16) ^ key) for i in range(2, len(hex_str), 2))
    except ValueError:
        return ""


def _whatsapp_number(href: str) -> str:
    """wa.me/919468808888 or api.whatsapp.com/send?phone=919468808888 -> 9468808888."""
    parsed = urlparse(href)
    if "wa.me" in parsed.netloc:
        return clean_phone(parsed.path.strip("/"))
    if "whatsapp.com" in parsed.netloc:
        return clean_phone(parse_qs(parsed.query).get("phone", [""])[0])
    return ""


def _link_label(a) -> str:
    """Who/what a contact link belongs to, e.g. 'Call Mukund'.

    If the link text is only the number/email itself, use the small block around it
    (e.g. 'Mukund Agarwal, Director +91 94688 08888') so it can still be matched to a person.
    """
    label = " ".join(a.get_text(" ", strip=True).split()) or a.get("aria-label", "") or a.get("title", "")
    if re.search(r"[A-Za-z]{3,}", re.sub(r"\S+@\S+", "", label)):
        return label[:100]
    node = a
    for _ in range(3):
        node = node.parent
        if node is None:
            break
        context = " ".join(node.get_text(" ", strip=True).split())
        if len(context) > 200:  # reached a big block (menu/footer): no useful label
            break
        if len(context) > len(label) + 5:
            return context
    return label[:100]


def _jsonld(soup) -> tuple[list[str], list[str], list[str]]:
    """Addresses, phones and emails from schema.org data that sites add for Google."""
    addresses, phones, emails = [], [], []

    def walk(node):
        if isinstance(node, list):
            for n in node:
                walk(n)
        elif isinstance(node, dict):
            addr = node.get("address")
            if isinstance(addr, str):
                addresses.append(addr)
            elif isinstance(addr, dict):
                parts = [addr.get(k, "") for k in ("streetAddress", "addressLocality", "addressRegion", "postalCode")]
                addresses.append(", ".join(str(p) for p in parts if p))
            for key in ("telephone", "phone"):
                if isinstance(node.get(key), str):
                    phones.append(node[key])
            if isinstance(node.get("email"), str):
                emails.append(node["email"])
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(tag.string or ""))
        except (json.JSONDecodeError, TypeError):
            continue
    return addresses, phones, emails


def _looks_like_address(text: str) -> bool:
    return 15 <= len(text) <= 300 and bool(PIN_RE.search(text)) and any(w in text.lower() for w in ADDRESS_WORDS)


def _dedupe_addresses(found: list[str]) -> list[str]:
    def words(a: str) -> frozenset:
        return frozenset(re.findall(r"[a-z0-9]+", a.lower()))

    cleaned, seen = [], set()
    for a in found:
        a = " ".join((a or "").split()).strip(" ,")
        if a and words(a) not in seen:  # 'Jaipur - 302039' and 'Jaipur-302039' are the same
            seen.add(words(a))
            cleaned.append(a)
    # Nested tags repeat an address inside a longer block (keep the shorter one), and short
    # fragments like 'VKI Area, Jaipur 302013' repeat part of a full address (keep the full one).
    out = []
    for a in cleaned:
        wa = words(a)
        if any(b != a and b in a for b in cleaned):
            continue
        if any(b != a and wa < words(b) and b not in a for b in cleaned):
            continue
        out.append(a)
    return out


def _link_rank(url: str, text: str) -> int | None:
    s = (url + " " + text).lower()
    for rank, words in enumerate(LINK_PRIORITY):
        if any(w in s for w in words):
            return rank
    return None


def _parse_html(html: str, page_url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    addresses, phones, emails = _jsonld(soup)  # must run before <script> tags are removed

    links = []          # (rank, url) of pages worth opening
    contact_links = []  # (label, kind, value) - keeps "Call Mukund" next to Mukund's number
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        low = href.lower()
        if low.startswith("tel:"):
            value, kind = clean_phone(unquote(href[4:])), "phone"
        elif low.startswith("mailto:"):
            value, kind = clean_email(unquote(href[7:].split("?")[0])), "email"
        elif "/cdn-cgi/l/email-protection#" in low:
            value, kind = clean_email(_decode_cfemail(href.split("#", 1)[1])), "email"
        elif "wa.me" in low or "whatsapp.com" in low:
            value, kind = _whatsapp_number(href), "whatsapp"
        else:
            rank = _link_rank(low, a.get_text(" ", strip=True))
            if rank is not None and not low.startswith(("javascript:", "#")):
                links.append((rank, urljoin(page_url, href).split("#")[0]))
            continue
        if not value:
            continue
        (emails if kind == "email" else phones).append(value)
        contact_links.append((_link_label(a), kind, value))
    for tag in soup.select("[data-cfemail]"):
        emails.append(_decode_cfemail(tag["data-cfemail"]))

    for tag in soup.find_all("address"):
        addresses.append(tag.get_text(" ", strip=True))
    for tag in soup.find_all(["p", "li", "span", "div", "td", "address"]):
        text = " ".join(tag.get_text(" ", strip=True).split())
        if _looks_like_address(text):
            addresses.append(text)

    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()
    text = " ".join(soup.get_text(" ", strip=True).split())

    return {
        "url": page_url, "title": title, "text": text, "source": "website",
        "lines": _text_lines(soup.get_text("\n")),
        "phones": unique_phones(phones + find_phones(text)),
        "emails": list(dict.fromkeys(e for e in (clean_email(x) for x in emails + find_emails(text)) if e)),
        "addresses": _dedupe_addresses(addresses),
        "contact_links": list(dict.fromkeys(contact_links)),
        "links": links,
    }


def _parse_text(text: str, page_url: str) -> dict:
    """Same result shape as _parse_html, for plain text from Tavily extract."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    addresses = [line for line in lines if _looks_like_address(line)]
    flat = " ".join(" ".join(lines).split())
    return {
        "url": page_url, "title": "", "text": flat, "source": "tavily-extract",
        "lines": _text_lines(text),
        "phones": find_phones(flat), "emails": find_emails(flat),
        "addresses": _dedupe_addresses(addresses), "contact_links": [], "links": [],
    }


def _text_lines(text: str) -> list[str]:
    """Non-empty lines of a page, whitespace squeezed, repeats within the page removed."""
    return list(dict.fromkeys(" ".join(line.split()) for line in text.splitlines() if line.strip()))


# ---------------- main entry points ----------------
def scrape_site(url: str) -> dict:
    """Scrape a company website. Returns:
    {ok, error, url (site root), domain, pages, phones, emails, addresses, contact_links}"""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    domain = urlparse(url).netloc.lower().removeprefix("www.")
    site = {"ok": False, "error": "", "url": f"https://{urlparse(url).netloc}", "domain": domain, "pages": []}

    logger.info("Scraping %s", url)
    try:
        final_url, html = _fetch(url)
        home = _parse_html(html, final_url)
        site["pages"].append(home)
        final = urlparse(final_url)
        site["url"] = f"{final.scheme}://{final.netloc}"
        site["domain"] = domain = final.netloc.lower().removeprefix("www.")

        def page_key(u: str) -> str:  # same page with different ?query or trailing / counts once
            p = urlparse(u)
            return p.netloc.lower().removeprefix("www.") + p.path.rstrip("/").lower()

        extra, seen_pages = [], {page_key(final_url)}
        for _, link in sorted(home["links"]):
            if urlparse(link).netloc.lower().removeprefix("www.") == domain and page_key(link) not in seen_pages:
                seen_pages.add(page_key(link))
                extra.append(link)
        for link in extra[:MAX_EXTRA_PAGES]:
            try:
                page_url, page_html = _fetch(link)
                site["pages"].append(_parse_html(page_html, page_url))
            except Exception as e:  # noqa: BLE001
                logger.debug("Skipping %s: %s", link, e)
    except Exception as e:  # noqa: BLE001 - blocked/down sites fall back to Tavily below
        site["error"] = str(e)
        logger.warning("Could not open %s: %s", url, e)

    # Fallback: site blocked us, or content is loaded by JavaScript, or no contact details found.
    found_any = any(p["phones"] or p["emails"] for p in site["pages"])
    thin = not site["pages"] or len(site["pages"][0]["text"]) < MIN_TEXT
    if not found_any or thin:
        targets = [p["url"] for p in site["pages"]] or [site["url"], site["url"] + "/contact-us", site["url"] + "/contact"]
        site["tavily_fallback"] = True
        for page_url, text in tavily_extract(targets):
            site["pages"].append(_parse_text(text, page_url))

    site["ok"] = bool(site["pages"])
    pages = site["pages"]
    site["phones"] = unique_phones(p for page in pages for p in page["phones"])
    site["emails"] = list(dict.fromkeys(e for page in pages for e in page["emails"]))
    site["addresses"] = _dedupe_addresses([a for page in pages for a in page["addresses"]])[:MAX_ADDRESSES]
    site["contact_links"] = list(dict.fromkeys(cl for page in pages for cl in page["contact_links"]))
    logger.info("Scraped %s: %d page(s), %d phones, %d emails, %d addresses", domain, len(pages),
                len(site["phones"]), len(site["emails"]), len(site["addresses"]))
    return site


def format_site(site: dict, full: bool = False) -> str:
    """Text version of scrape_site(): totals first, then each page's text.

    For the model (full=False) each page shows only lines not already shown on an earlier
    page of the same site (menus, headers and footers repeat on every page), up to
    TEXT_LIMIT characters. full=True keeps every page's whole text; it is used as evidence
    to verify saved details, never sent to the model."""
    if not site["ok"]:
        return f"Error: could not open {site['url']}: {site['error']}"

    # Show which link text goes with which number, once per number/label.
    seen, link_lines = set(), []
    for label, kind, value in site["contact_links"]:
        key = (label, phone_key(value) if kind != "email" else value)
        if key not in seen:
            seen.add(key)
            link_lines.append(f'  - "{label}" -> {kind}: {value}')

    out = [
        f"WEBSITE: {site['url']}  (official domain: {site['domain']})",
        f"ALL phone numbers on the site ({len(site['phones'])}): {', '.join(site['phones']) or 'none'}",
        f"ALL emails on the site ({len(site['emails'])}): {', '.join(site['emails']) or 'none'}",
        "Addresses:\n" + ("\n".join(f"  - {a}" for a in site["addresses"]) or "  - none found"),
        "Contact links (link text -> number/email; a name in the text is that person's contact):\n"
        + ("\n".join(link_lines) or "  - none"),
        "",
    ]
    shown: set[str] = set()
    for p in site["pages"]:
        if full:
            text = p["text"]
        else:
            new = [line for line in (p.get("lines") or [p["text"]]) if line not in shown]
            shown.update(new)
            text = "\n".join(new)[:TEXT_LIMIT] or "(nothing new - same text as the pages above)"
        out.append(f"=== PAGE: {p['url']} ({p['title'] or p['source']})\nText:\n{text}\n")
    return "\n".join(out)


def scrape_website(url: str) -> str:
    if not (url or "").strip():
        return "Error: no url given"
    return format_site(scrape_site(url))
