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
    MAX_TOOL_ROUNDS = 10

    TAVILY_API_KEY = os.getenv("TAVILY_API_KEY")

    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
