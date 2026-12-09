"""Loads .env once. Everything else imports settings from here.

Settings are read from the environment by Config.load(). The Settings screen (src/settings.py)
writes .env, updates the environment and calls Config.load() again, so changes apply without a restart.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT_DIR / ".env"
load_dotenv(ENV_FILE)


def _env(key: str, default: str = "") -> str:
    """The setting's value; an empty value (KEY= in .env) means the default."""
    return os.getenv(key) or default


class Config:
    OLLAMA_URL: str
    OLLAMA_MODEL: str | None
    NUM_CTX: int
    NUM_PREDICT: int
    MAX_TOOL_ROUNDS: int
    MAX_CYCLES: int
    TAVILY_API_KEY: str | None
    TAVILY_URL: str
    SEARCH_PROVIDER: str
    SERPER_API_KEY: str | None
    SERPER_COUNTRY: str
    MASTER_FILE: Path
    LOG_LEVEL: str
    HOST: str
    PORT: int

    @classmethod
    def load(cls):
        cls.OLLAMA_URL = _env("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        cls.OLLAMA_MODEL = _env("OLLAMA_MODEL") or None
        cls.NUM_CTX = int(_env("OLLAMA_NUM_CTX", "128000"))
        cls.NUM_PREDICT = int(_env("OLLAMA_NUM_PREDICT", "64000"))
        # One "round" = one model reply. Finding 20 companies can take 50+ tool calls.
        cls.MAX_TOOL_ROUNDS = int(_env("MAX_TOOL_ROUNDS", "100"))
        # When a cycle uses all its rounds (or the model gives up) below target, a new cycle starts with a
        # fresh conversation that knows what was already searched and saved. Total cycles per search:
        cls.MAX_CYCLES = max(1, int(_env("MAX_CYCLES", "3")))

        cls.TAVILY_API_KEY = _env("TAVILY_API_KEY") or None
        tavily_url = _env("TAVILY_URL", "")
        cls.TAVILY_URL = tavily_url if tavily_url.startswith("http") else "https://api.tavily.com/search"

        # Which service web_search uses: "serper" (Google results) or "tavily".
        # Tavily is still used by the scraper as a fallback (Tavily Extract) either way.
        cls.SEARCH_PROVIDER = _env("SEARCH_PROVIDER", "tavily").strip().lower()
        cls.SERPER_API_KEY = _env("SERPER_API_KEY") or None
        # Default Google country code (e.g. "in") when the model doesn't pick one. Empty = worldwide.
        cls.SERPER_COUNTRY = _env("SERPER_COUNTRY", "").strip().lower()

        # Single master Excel file that every search appends to
        cls.MASTER_FILE = ROOT_DIR / _env("MASTER_FILE", "output/companies_master.xlsx")
        cls.LOG_LEVEL = _env("LOG_LEVEL", "INFO").upper()

        # Web app address. 127.0.0.1 = only this computer; 0.0.0.0 = other computers on the network too.
        # Read once at start: changing them needs a restart.
        cls.HOST = _env("HOST", "127.0.0.1").strip()
        cls.PORT = int(_env("PORT", "8000"))


Config.load()
