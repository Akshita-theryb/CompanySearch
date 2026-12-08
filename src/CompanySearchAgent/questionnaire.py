"""Fixed set of questions asked before every search, each with examples."""

from dataclasses import dataclass, fields


@dataclass
class SearchRequest:
    industry_type: str
    products: str
    country: str
    state: str
    city: str
    areas: str
    target: int
    business_type: str
    contact_roles: str
    exclude: str


# (field, question, examples, required)
QUESTIONS = [
    ("industry_type", "What industry type should the companies be in?",
     ["Steel/TMT", "Aluminium", "Copper & Brass", "Stainless Steel Pipes", "Casting & Forging"], True),
    ("products", "Which products or services should they deal in?",
     ["TMT bars, tubular poles", "MS pipes and tubes", "aluminium extrusion profiles"], True),
    ("country", "Which country or countries? (leave empty to search WORLDWIDE)",
     ["India", "Germany", "United States", "UAE, Saudi Arabia"], False),
    ("state", "Which state / province / region? (leave empty to search the whole country)",
     ["Rajasthan", "Bavaria", "Texas"], False),
    ("city", "Which city? (leave empty to search the whole state / country)",
     ["Jaipur", "Ahmedabad", "Ludhiana"], False),
    ("areas", "Any specific areas / industrial zones in that city?",
     ["VKI Area, Sitapura", "Jebel Ali Free Zone", "Houston Ship Channel"], False),
    ("target", "How many NEW companies do you need (target)?",
     ["10", "20", "50"], True),
    ("business_type", "What type of business?",
     ["Manufacturer", "Trader / Dealer", "Distributor", "Any"], False),
    ("contact_roles", "Which contact persons do you prefer?",
     ["Owner, Director", "Purchase Manager", "Sales Head"], False),
    ("exclude", "Anything to exclude?",
     ["retail shops", "Kamdhenu, Jindal"], False),
]

MAX_TARGET = 200


def _ask(question: str, examples: list[str], required: bool) -> str:
    hint = "" if required else "  (optional - press Enter to skip)"
    print(f"\n{question}{hint}")
    print(f"   e.g. {'  |  '.join(examples)}")
    while True:
        answer = input("> ").strip()
        if answer or not required:
            return answer
        print("   This one is required, please enter a value.")


def _ask_target(question: str, examples: list[str]) -> int:
    while True:
        answer = _ask(question, examples, True)
        if answer.isdigit() and 1 <= int(answer) <= MAX_TARGET:
            return int(answer)
        print(f"   Please enter a number between 1 and {MAX_TARGET}.")


def show(req: SearchRequest):
    print("\n----- Search summary -----")
    for f in fields(req):
        print(f"  {f.name.replace('_', ' ').title():<15}: {getattr(req, f.name) or '-'}")
    print("--------------------------")


def ask_search_request() -> SearchRequest | None:
    """Ask every question; returns None if the user quits."""
    while True:
        print("\n=== New company search ===")
        answers = {}
        for name, question, examples, required in QUESTIONS:
            if name == "target":
                answers[name] = _ask_target(question, examples)
            else:
                answers[name] = _ask(question, examples, required)
        req = SearchRequest(**answers)
        show(req)

        choice = input("\nStart search? (y = yes, e = edit / start over, q = quit) > ").strip().lower()
        if choice in ("y", "yes", ""):
            return req
        if choice in ("q", "quit"):
            return None
