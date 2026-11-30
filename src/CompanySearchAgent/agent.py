"""Chat agent that runs an Ollama model with the web_search tool."""

import json
import sys
import requests

from src.config import Config
from src.CompanySearchAgent.agent_prompt import SYSTEM_PROMPT
from src.CompanySearchAgent.Tools.web_search import TOOLS, WEB_SEARCH_TOOL
from src.logger import get_logger

logger = get_logger(__name__)


def chat(messages: list) -> dict:
    logger.debug("Calling Ollama with %d messages", len(messages))
    resp = requests.post(
        f"{Config.OLLAMA_URL}/api/chat",
        json={
            "model": Config.OLLAMA_MODEL,
            "messages": messages,
            "tools": [WEB_SEARCH_TOOL],
            "stream": False,
            "options": {"num_ctx": Config.NUM_CTX, "num_predict": Config.NUM_PREDICT},
        },
        timeout=900,
    )
    resp.raise_for_status()
    return resp.json()["message"]


def run(messages: list) -> str:
    """Call the model, run any tools it asks for, and repeat until it answers."""
    for round_no in range(1, Config.MAX_TOOL_ROUNDS + 1):
        msg = chat(messages)
        messages.append(msg)

        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            logger.info("Final answer after %d round(s)", round_no)
            return msg.get("content", "")

        for call in tool_calls:
            name = call["function"]["name"]
            args = call["function"].get("arguments") or {}
            if isinstance(args, str):
                args = json.loads(args or "{}")
            logger.info("Tool call: %s(%s)", name, args)

            func = TOOLS.get(name)
            if not func:
                logger.warning("Model asked for unknown tool %r", name)
            result = func(**args) if func else f"Error: unknown tool '{name}'"
            messages.append({"role": "tool", "tool_name": name, "content": result})

    logger.warning("Hit MAX_TOOL_ROUNDS (%d) without a final answer", Config.MAX_TOOL_ROUNDS)
    return "Stopped: too many tool calls without a final answer."


def main():
    if not Config.OLLAMA_MODEL:
        logger.critical("OLLAMA_MODEL is not set in .env")
        sys.exit("OLLAMA_MODEL is not set in .env")

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    logger.info("Agent started: model=%s url=%s", Config.OLLAMA_MODEL, Config.OLLAMA_URL)
    print(f"Model: {Config.OLLAMA_MODEL} @ {Config.OLLAMA_URL}\nType 'exit' to quit.\n")
    while True:
        try:
            question = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in ("exit", "quit"):
            break
        if not question:
            continue
        messages.append({"role": "user", "content": question})
        logger.info("User question: %s", question)
        try:
            print(f"\nAgent: {run(messages)}\n")
        except requests.RequestException as e:
            logger.exception("Error talking to Ollama")
            print(f"\nError talking to Ollama: {e}\n")


if __name__ == "__main__":
    main()
