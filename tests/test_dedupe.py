"""Duplicate detection: website first; without a website, shared phone/email, then same name in the same city.

Run from the project root:  python -m pytest -q
"""

import pytest

from src.CompanySearchAgent import agent
from src.CompanySearchAgent.excel_store import MasterExcel
from src.CompanySearchAgent.normalize import normalize_name, same_place, site_key
from src.CompanySearchAgent.questionnaire import SearchRequest
from src.CompanySearchAgent.Tools.save_companies import Evidence, save_companies


@pytest.fixture
def store(tmp_path):
    return MasterExcel(tmp_path / "master.xlsx")


def add(store, name, website="", location="", phone="", email=""):
    company = store.add_company({"CompanyName": name, "Website": website, "Location": location})
    if phone or email:
        store.add_contact(company, {"ContactNo": phone, "Email": email, "ContactType": "Landline"})
    return company


# ------------------------------------------------------------------ rule 1: website decides when both have one
@pytest.mark.parametrize("website", [
    "https://www.skrm.in", "http://skrm.in/contact-us", "https://shop.skrm.in", "SKRM.IN",
])
def test_same_website_is_same_company_whatever_the_name(store, website):
    skrm = add(store, "Shree Krishna Rolling Mills Pvt. Ltd.", "https://www.skrm.in", "Jhotwara, Jaipur")
    company, reason = store.match_company("Totally Different Name", website, "Delhi")
    assert company is skrm and reason == "same website"


def test_country_domains_and_website_builders(store):
    abc = add(store, "ABC Steel", "https://www.abc.co.in")
    assert store.find_company("X", "https://export.abc.co.in") is abc
    assert store.find_company("X", "https://abc.com") is None  # .com is a different site from .co.in
    one = add(store, "One Traders", "https://one.business.site")
    assert store.find_company("Y", "https://two.business.site") is None  # each customer has their own subdomain
    assert store.find_company("Y", "one.business.site/contact") is one


def test_different_websites_are_different_companies_even_with_same_name(store):
    add(store, "Hind Metals", "https://hindmetals.com", "RIICO Industrial Area, Jaipur", phone="01412330001")
    # Same name, same city, even the same phone: both have websites and they differ -> different companies.
    assert store.find_company("Hind Metals", "https://hindmetals-delhi.com", "Jaipur", ["01412330001"]) is None


# ------------------------------------------------------------------ rule 2: no website -> shared phone or email
def test_shared_phone_in_another_format_is_same_company(store):
    jewel = add(store, "Rani Jewels", "", "Johari Bazar, Jaipur", phone="9829012345")
    company, reason = store.match_company("Rani Imitation Jewellery House", "", "Jaipur", ["+91 98290-12345"])
    assert company is jewel and reason == "same phone number"


def test_shared_email_is_same_company(store):
    jewel = add(store, "Rani Jewels", "", "Jaipur", email="ranijewels@gmail.com")
    company, reason = store.match_company("R. Jewels", "", "", [], ["RaniJewels@Gmail.com"])
    assert company is jewel and reason == "same email"


def test_phone_match_also_when_only_one_side_has_a_website(store):
    old = add(store, "Rani Jewels", "", "Jaipur", phone="9829012345")
    assert store.find_company("Rani Jewels LLP", "https://ranijewels.in", "Jaipur", ["9829012345"]) is old


def test_directory_email_is_not_evidence(store):
    add(store, "Alpha Traders", "", "Jaipur", email="buyleads@indiamart.com")
    assert store.find_company("Beta Traders", "", "Jaipur", [], ["buyleads@indiamart.com"]) is None


# ------------------------------------------------------------------ rule 3: no website -> same name in same city
@pytest.mark.parametrize("variant", [
    "SHREE KRISHNA ROLLING MILLS (P) LTD",
    "Shri Krishna Rolling Mills",
    "Sri Krishna Rolling Mill",
    "M/s Shree Krishna Rolling Mills Private Limited",
])
def test_name_spellings_in_same_city_are_same_company(store, variant):
    skrm = add(store, "Shree Krishna Rolling Mills Pvt. Ltd.", "", "Jhotwara, Jaipur")
    company, reason = store.match_company(variant, "", "VKI Area, Jaipur")
    assert company is skrm and reason == "same name and city"


@pytest.mark.parametrize("variant", ["Arpit Metal Inds.", "Arpit Metals & Industries", "Arpit Metal Industry"])
def test_abbreviations_and_ampersand(store, variant):
    arpit = add(store, "Arpit Metal Industries", "", "Jaipur")
    assert store.find_company(variant, "", "Jaipur") is arpit


def test_same_name_in_different_city_is_different_company(store):
    add(store, "Hind Metals", "", "RIICO Industrial Area, Jaipur")
    assert store.find_company("Hind Metals", "", "RIICO Industrial Area, Bhiwadi") is None
    assert store.find_company("Hind Metals", "", "Okhla, Delhi") is None


def test_same_name_when_a_city_is_unknown_is_same_company(store):
    hind = add(store, "Hind Metals", "", "")
    assert store.find_company("Hind Metals", "", "Okhla, Delhi") is hind


def test_name_match_when_new_one_has_website_and_old_one_has_none(store):
    hind = add(store, "Hind Metals", "", "Jaipur")
    assert store.find_company("Hind Metals Pvt Ltd", "https://hindmetals.com", "Sitapura, Jaipur") is hind


def test_different_names_without_shared_details_are_different(store):
    add(store, "Shree Krishna Rolling Mills", "", "Jaipur", phone="01412330001")
    assert store.find_company("Shree Krishna", "", "Jaipur", ["01412339999"]) is None


# ------------------------------------------------------------------ helpers
def test_helpers():
    assert normalize_name("M/s Shree Krishna Rolling Mills (P) Ltd.") == "shri krishna rolling mill"
    assert site_key("https://www.Shop.ABC.co.uk/x?y=1") == "abc.co.uk"
    assert same_place("Jaipur-302013, Rajasthan", "Sitapura, Jaipur")
    assert not same_place("Jaipur, Rajasthan", "Jodhpur, Rajasthan")  # the state alone doesn't make it the same city
    assert same_place("Jebel Ali, Dubai, UAE", "Al Quoz, Dubai")


# ------------------------------------------------------------------ the file keeps same-name companies apart
def test_same_name_companies_stay_apart_after_reload(store):
    a = add(store, "Hind Metals", "https://hindmetals.com", "Jaipur", phone="01412330001")
    add(store, "Hind Metals", "https://hindmetals-delhi.com", "Delhi", phone="01123450002")
    store.add_contact(a, {"FirstName": "Ravi", "LastName": "Sharma", "ContactNo": "9829012345"})
    store.save()

    again = MasterExcel(store.path)
    assert [(c["CompanyName"], c["Website"], len(c["contacts"])) for c in again.companies] == [
        ("Hind Metals", "https://hindmetals.com", 2),
        ("Hind Metals", "https://hindmetals-delhi.com", 1),
    ]


# ------------------------------------------------------------------ save_companies uses the rule end to end
REQUEST = SearchRequest("Steel", "TMT bars", "India", "", "Jaipur", "", 5, "", "", "")
PAGES = "Hind Metals 0141 2330001 | Hind Metals Delhi 011 23450002 | Shri Krishna Rolling Mills 0141 2440002"


def save(store, *companies):
    evidence = Evidence()
    evidence.add(PAGES)
    report = {}
    _msg, added = save_companies(list(companies), store, REQUEST, evidence, lambda url: None, report=report)
    return added, report["notes"]


def test_save_counts_same_name_other_website_as_new(store):
    added, _ = save(store, {"company_name": "Hind Metals", "website": "https://hindmetals.com",
                            "location": "Jaipur", "general_phone_numbers": ["0141 2330001"]})
    assert added == 1
    added, _ = save(store, {"company_name": "Hind Metals", "website": "https://hindmetals-delhi.com",
                            "location": "Delhi", "general_phone_numbers": ["011 23450002"]})
    assert added == 1 and len(store.companies) == 2


def test_save_does_not_count_a_respelled_duplicate_and_says_why(store):
    save(store, {"company_name": "Shree Krishna Rolling Mills Pvt Ltd", "location": "Jaipur",
                 "general_phone_numbers": ["0141 2440002"]})
    added, notes = save(store, {"company_name": "Shri Krishna Rolling Mill", "location": "Jhotwara, Jaipur",
                                "general_phone_numbers": ["0141 2440002"]})
    assert added == 0 and len(store.companies) == 1
    assert any("already in master file ('Shree Krishna Rolling Mills Pvt Ltd', same phone number)" in n
               for n in notes)


# ------------------------------------------------------------------ the agent doesn't re-scrape known sites
def test_agent_skips_subdomain_of_a_known_site(store):
    add(store, "Shree Krishna Rolling Mills", "https://www.skrm.in", "Jaipur")
    session = agent.SearchSession(REQUEST, store)
    assert session._scrape_website("https://shop.skrm.in/products").startswith("Skipped")
