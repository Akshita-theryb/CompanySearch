"""Debug API to see exactly what the tools return, without running the whole agent.

Run from the project root:   python api.py
Then open http://localhost:8000/docs to try the requests in the browser.
"""

from fastapi import FastAPI
from pydantic import BaseModel, Field

from src.CompanySearchAgent.Tools.scrape_website import format_site, scrape_site
from src.CompanySearchAgent.Tools.web_search import tavily_extract, web_search

app = FastAPI(title="Company Search - tool debug API")


class ScrapeRequest(BaseModel):
    url: str = Field(..., examples=["https://www.arpitmetalindustries.com"])
    include_page_text: bool = Field(True, description="Include the full text of each page that was opened")


class SearchRequest(BaseModel):
    query: str = Field(..., examples=["metal casting manufacturer Jhotwara Industrial Area Jaipur"])
    max_results: int = Field(10, ge=1, le=50, description="serper: 10 results per page, 1 credit per page")
    topic: str = Field("general", description="serper: general | places | news   tavily: general | news | finance")
    country: str = Field("", description="Two-letter country code, e.g. in, de, us. Empty = worldwide (serper only)")


class ExtractRequest(BaseModel):
    urls: list[str] = Field(..., examples=[["https://www.thehindmetals.com"]])


@app.post("/scrape")
def scrape(req: ScrapeRequest):
    """Scrape a website the same way the agent does.

    - data: everything collected (phones, emails, addresses, contact links, each page)
    - model_text: the exact text the Ollama model receives from scrape_website
    """
    site = scrape_site(req.url)
    model_text = format_site(site)
    pages = []
    for p in site["pages"]:
        page = {k: v for k, v in p.items() if k not in ("links", "lines")}
        page["links_found"] = [link for _, link in sorted(p["links"])]
        if not req.include_page_text:
            page["text"] = page["text"][:300]
        pages.append(page)
    site["pages"] = pages
    site["contact_links"] = [{"label": l, "kind": k, "value": v} for l, k, v in site.get("contact_links", [])]
    return {"data": site, "model_text": model_text}


@app.post("/search")
def search(req: SearchRequest):
    """Run a search with the provider set in .env (SEARCH_PROVIDER); returns the exact text the model receives."""
    return {"model_text": web_search(req.query, req.max_results, req.topic, req.country)}


@app.post("/extract")
def extract(req: ExtractRequest):
    """Fetch pages through Tavily Extract (the scraper's fallback for blocked/JavaScript sites)."""
    return {"pages": [{"url": u, "text": t} for u, t in tavily_extract(req.urls)]}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8000)
