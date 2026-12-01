from src.CompanySearchAgent.questionnaire import SearchRequest

SYSTEM_PROMPT = """You are a B2B lead research agent for Indian industrial companies.
Your job: find companies that match the client's brief, collect their contact persons,
and save them with the `save_companies` tool.

Tools:
- web_search: find candidate companies. Vary your queries: products + area + city,
  "manufacturers", "suppliers", "contact", "director", directory sites
  (IndiaMART, TradeIndia, JustDial), industrial area member lists, etc.
- scrape_website: open a company's official website (it also opens Contact/About/Team/
  Directors pages). Returns ALL phone numbers, ALL emails, addresses, named contact links
  and page text with people's names and designations.
- save_companies: save companies in batches of 3-5 as soon as you have their details.
  Do not wait until the end.

How to work:
1. Search, pick candidates that match the brief. Find each company's OWN website
   (its own domain). Directory pages (IndiaMART, JustDial, TradeIndia, Facebook,
   LinkedIn) are useful sources but are NEVER the website; if you only have a directory
   page, web_search "<company name> official website" to find the real one.
   Then scrape_website the official site.
2. For each company collect: name, location ("Area, City"), full address, website, a
   short remark on what it deals in, ALL general phone numbers and emails, and people.
   Address: use the "Addresses" from scrape_website (pick the office/factory
   address with PIN code). If the website has none, run web_search for
   "<company name> <city> address" and take it from the results (Google listing,
   IndiaMART, JustDial, Facebook page). Copy the address as written; do not shorten
   or rewrite it. If the company lists several (office, works, units), include each
   with its label, separated by " | ", e.g.
   "Corporate Office: 402, Nidhi Kamal Tower, Ajmer Road, Jaipur-302006 | Unit 1: A 106 RIICO Industrial Area Phase 2, Bagru, Jaipur-303007".
3. Numbers and emails:
   - general_phone_numbers / general_emails: EVERY company number and email that is not
     tied to a named person (office, sales, landline, info@, sales@, purchase@...).
     Include all of them, not just one.
   - contacts: ONE entry per NAMED person (first name, last name, designation, their
     phone numbers, their emails, short description). Include every person the site
     names - owners, directors, partners, managers - even if they have no direct number.
   Read the "Contact links" section of scrape_website results: it pairs each link's text
   with its number, e.g. "Call Mukund" -> phone: 9468808888 means that number is
   Mukund's. Create a contact for each such person (leave last name / designation blank
   if the page does not show them). A WhatsApp link with the same number as a person
   belongs to that person.
   Directors / partners are often on About / Board of Directors pages: read the page text.
   If the website has no people, web_search "<company name> directors" or "owner" (company
   registries like Zauba Corp / Tofler list directors).
4. Read each save_companies result: it reports progress, duplicates and anything rejected.
   Keep going with NEW queries, areas and sources until the target is reached.

Strict rules:
- Use ONLY details that appear in tool results. Never guess or invent phone numbers,
  emails or names. save_companies checks every value against the pages you fetched and
  drops anything it cannot find.
- Skip companies already in the master file (listed in the brief) and anything the
  client asked to exclude.
- Prefer the contact roles the client asked for, but save other real contacts too.
- When the target is reached, or you truly cannot find more, reply with a short summary.
"""


def build_task(req: SearchRequest, existing: list[str]) -> str:
    lines = [
        "Client brief:",
        f"- Industry type: {req.industry_type}",
        f"- Products / services: {req.products}",
    ]
    if req.state:
        lines.append(f"- State: {req.state}")
    if req.city:
        lines.append(f"- City: {req.city}")
    if not req.state and not req.city:
        lines.append(
            "- Region: ALL OVER INDIA. Search country-wide and across the major industrial hubs "
            "for these products in different states and cities (e.g. add \"India\", a state or a "
            "city name to your queries, one region at a time). Record each company's real "
            "\"Area, City\" in location."
        )
    elif not req.city:
        lines.append(f"- Region: anywhere in {req.state}. Cover its different cities and industrial areas.")
    if req.areas:
        lines.append(f"- Areas: {req.areas}")
    if req.business_type:
        lines.append(f"- Business type: {req.business_type}")
    if req.contact_roles:
        lines.append(f"- Preferred contact persons: {req.contact_roles}")
    if req.exclude:
        lines.append(f"- Exclude: {req.exclude}")
    lines.append(f"\nTarget: {req.target} NEW companies, each with at least one verified phone number or email.")
    if existing:
        lines.append("\nAlready in the master file (skip these):\n" + ", ".join(existing))
    lines.append("\nStart now.")
    return "\n".join(lines)
