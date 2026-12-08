"""Settings screen backend: show, validate and save the API settings kept in .env.

API keys are never sent back to the browser: only whether they are set and their last 4 characters.
Saving rewrites only the changed lines of .env (comments and other lines are kept), updates the
environment and reloads Config, so the next search uses the new values without a restart.
"""

import os
import re
import threading
from pathlib import Path

import requests

from src.config import ENV_FILE, Config
from src.logger import get_logger

logger = get_logger(__name__)

# (env key, label, type, help, extra). Types: text, secret, int, select.
GROUPS = [
    ("Ollama (the model)", [
        ("OLLAMA_URL", "Ollama URL", "text", "Address of the Ollama server.", {"default": "http://localhost:11434"}),
        ("OLLAMA_MODEL", "Model", "text", "Model name as Ollama lists it. Use Test connection to pick one.", {}),
        ("OLLAMA_NUM_CTX", "Context size (tokens)", "int",
         "How much conversation the model can hold. Bigger needs more GPU memory.", {"min": 2048, "max": 1_000_000, "default": "128000"}),
        ("OLLAMA_NUM_PREDICT", "Max reply length (tokens)", "int",
         "Upper limit for one model reply, thinking included.",
         {"min": 256, "max": 1_000_000, "default": "64000"}),
    ]),
    ("Web search", [
        ("SEARCH_PROVIDER", "Search provider", "select",
         "Serper = Google results and Google Maps listings. Tavily = Tavily search.",
         {"options": ["serper", "tavily"], "default": "tavily"}),
        ("SERPER_API_KEY", "Serper API key", "secret", "From serper.dev. Needed when the provider is Serper.", {}),
        ("SERPER_COUNTRY", "Default country code", "text",
         "Two-letter code (in, de, us...) used when the agent doesn't pick one. Empty = worldwide.", {}),
        ("TAVILY_API_KEY", "Tavily API key", "secret",
         "From tavily.com. Needed when the provider is Tavily; also used to read websites that block scraping.", {}),
        ("TAVILY_URL", "Tavily URL", "text", "Leave empty for the default.",
         {"default": "https://api.tavily.com/search"}),
    ]),
    ("Agent limits", [
        ("MAX_TOOL_ROUNDS", "Rounds per cycle", "int",
         "Model calls allowed in one cycle. Each call can ask for several tools.",
         {"min": 1, "max": 1000, "default": "100"}),
        ("MAX_CYCLES", "Cycles per search", "int",
         "Fresh restarts allowed when a cycle ends below target. 1 = no restart.",
         {"min": 1, "max": 20, "default": "3"}),
    ]),
]
FIELDS = {key: (label, type_, extra) for _, fields in GROUPS for key, label, type_, _, extra in fields}

_lock = threading.Lock()


def _mask(value: str) -> str:
    return "••••" + value[-4:] if len(value) > 8 else "••••"


def get_settings() -> dict:
    groups = []
    for title, fields in GROUPS:
        out = []
        for key, label, type_, help_, extra in fields:
            value = os.getenv(key, "")
            item = {"key": key, "label": label, "type": type_, "help": help_, **extra}
            if type_ == "secret":
                item.update(is_set=bool(value), hint=_mask(value) if value else "")
            else:
                item["value"] = value
            out.append(item)
        groups.append({"title": title, "fields": out})
    return {"groups": groups, "env_file": ENV_FILE.name}


def validate(changes: dict) -> tuple[dict[str, str], dict[str, str]]:
    """Returns (clean changes, {key: error}). An empty secret means "keep the current key"."""
    clean, errors = {}, {}
    for key, raw in changes.items():
        if key not in FIELDS:
            errors[key] = "Unknown setting."
            continue
        _label, type_, extra = FIELDS[key]
        value = "" if raw is None else str(raw).strip()
        if "\n" in value or "\r" in value:
            errors[key] = "Must be a single line."
            continue
        if type_ == "secret" and not value:
            continue  # keep
        if not value and "default" in extra:
            clean[key] = ""  # empty = the default (shown as the field's placeholder)
            continue
        if type_ == "int":
            if not re.fullmatch(r"\d+", value) or not extra["min"] <= int(value) <= extra["max"]:
                errors[key] = f"Enter a whole number from {extra['min']:,} to {extra['max']:,}."
                continue
        elif type_ == "select" and value not in extra["options"]:
            errors[key] = f"Choose one of: {', '.join(extra['options'])}."
            continue
        clean[key] = value

    merged = {key: clean.get(key, os.getenv(key, "")) for key in FIELDS}
    if merged["OLLAMA_URL"] and not re.match(r"https?://\S+$", merged["OLLAMA_URL"]):
        errors.setdefault("OLLAMA_URL", "Enter a URL starting with http:// or https://")
    if not merged["OLLAMA_MODEL"]:
        errors.setdefault("OLLAMA_MODEL", "Choose the model to use.")
    if merged["SERPER_COUNTRY"] and not re.fullmatch(r"[A-Za-z]{2}", merged["SERPER_COUNTRY"]):
        errors.setdefault("SERPER_COUNTRY", "Two letters, e.g. in, or leave empty.")
    if merged["TAVILY_URL"] and not re.match(r"https?://\S+$", merged["TAVILY_URL"]):
        errors.setdefault("TAVILY_URL", "Enter a URL starting with http:// or https://, or leave empty.")
    provider = merged["SEARCH_PROVIDER"] or "tavily"
    key_needed = "SERPER_API_KEY" if provider == "serper" else "TAVILY_API_KEY"
    if not merged[key_needed]:
        errors.setdefault(key_needed, f"Required when the search provider is {provider.title()}.")
    if "SERPER_COUNTRY" in clean:
        clean["SERPER_COUNTRY"] = clean["SERPER_COUNTRY"].lower()
    return clean, errors


def _env_value(value: str) -> str:
    """Write plain values as they are; quote anything python-dotenv could misread."""
    if re.fullmatch(r"[^\s#\"'\\]*", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def write_env(path: Path, changes: dict[str, str]):
    """Replace KEY=... lines in place (comments and order kept); append keys that are missing."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    todo = dict(changes)
    for i, line in enumerate(lines):
        m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
        if m and m.group(1) in todo:
            lines[i] = f"{m.group(1)}={_env_value(todo.pop(m.group(1)))}"
    if todo:
        lines += ([""] if lines and lines[-1].strip() else []) + [f"{k}={_env_value(v)}" for k, v in todo.items()]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)  # never leave a half-written .env


def save_settings(changes: dict, env_file: Path | None = None) -> dict[str, str]:
    """Validate, write .env, apply. Returns {key: error}; empty when saved.
    Only API settings change here; MASTER_FILE and LOG_LEVEL still need a restart."""
    with _lock:
        clean, errors = validate(changes)
        if errors:
            return errors
        changed = {k: v for k, v in clean.items() if os.getenv(k, "") != v}
        if changed:
            write_env(env_file or ENV_FILE, changed)
            os.environ.update(changed)
            Config.load()
            logger.info("Settings saved: %s", ", ".join(sorted(changed)))  # names only, never values
        return {}


def ollama_models(url: str | None = None) -> dict:
    """Check an Ollama server and list its models (url: the one typed on the screen, else the saved one)."""
    url = (url or Config.OLLAMA_URL).strip().rstrip("/")
    if not re.match(r"https?://\S+$", url):
        return {"ok": False, "error": "Enter a URL starting with http:// or https://"}
    try:
        r = requests.get(f"{url}/api/tags", timeout=8)
        r.raise_for_status()
        models = sorted(m.get("name", "") for m in r.json().get("models", []) if m.get("name"))
    except (requests.RequestException, ValueError) as e:
        return {"ok": False, "error": f"Could not reach Ollama at {url}: {type(e).__name__}"}
    return {"ok": True, "models": models}
