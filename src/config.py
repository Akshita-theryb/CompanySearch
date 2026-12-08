"""Loads .env once. Everything else imports settings from here."""

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")


class Config:
    OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    OLLAMA_MODEL = os.getenv("OLLAMA_MODEL")
    NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "128000"))
    NUM_PREDICT = int(os.getenv("OLLAMA_NUM_PREDICT", "64000"))
    # One "round" = one model reply. Finding 20 companies can take 50+ tool calls.
    MAX_TOOL_ROUNDS = int(os.getenv("MAX_TOOL_ROUNDS", "100"))

    TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")
    TAVILY_URL = os.getenv("TAVILY_URL", "")
    if not TAVILY_URL.startswith("http"):
        TAVILY_URL = "https://api.tavily.com/search"

    # Which service web_search uses: "serper" (Google results) or "tavily".
    # Tavily is still used by the scraper as a fallback (Tavily Extract) either way.
    SEARCH_PROVIDER = os.getenv("SEARCH_PROVIDER", "tavily").strip().lower()
    SERPER_API_KEY = os.getenv("SERPER_API_KEY")
    # Default Google country code (e.g. "in") when the model doesn't pick one. Empty = worldwide.
    SERPER_COUNTRY = os.getenv("SERPER_COUNTRY", "").strip().lower()

    # Single master Excel file that every search appends to
    MASTER_FILE = ROOT_DIR / os.getenv("MASTER_FILE", "output/companies_master.xlsx")
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
