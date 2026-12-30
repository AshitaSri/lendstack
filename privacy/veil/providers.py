"""Which LLM veil and the AI layer use: Claude (API key), a local Ollama model, or a stand-in.

  LLM_PROVIDER=claude   the Claude API (needs ANTHROPIC_API_KEY)
  LLM_PROVIDER=ollama   a local model through Ollama (free; nothing leaves the laptop)
  unset                 Claude if a key is set, else Ollama if it is running, else offline stand-ins

Ollama: OLLAMA_URL (default http://127.0.0.1:11434), OLLAMA_MODEL (default qwen2.5:3b).
"""

import json
import os
import re

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b")
TIMEOUT_SECONDS = 180


def ollama_running() -> bool:
    import httpx

    try:
        return httpx.get(f"{OLLAMA_URL}/api/version", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def provider() -> str:
    chosen = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if chosen:
        return chosen
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "claude"
    return "ollama" if ollama_running() else "stand-in"


def ollama_chat(messages: list[dict], system: str = "", schema: dict | None = None) -> str:
    """One chat turn on the local model. With `schema`, the reply is JSON shaped by it."""
    import httpx

    body = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "options": {"temperature": 0},  # repeatable answers for evaluation
        "messages": ([{"role": "system", "content": system}] if system else []) + messages,
    }
    if schema:
        body["format"] = schema
    response = httpx.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=TIMEOUT_SECONDS)
    response.raise_for_status()
    return response.json()["message"]["content"]


class OllamaLLM:
    """Gateway LLM on the local model."""

    def __init__(self):
        self.name = f"ollama/{OLLAMA_MODEL}"

    def complete(self, system: str, messages: list[dict]) -> str:
        return ollama_chat(messages, system)


class OllamaSQLWriter:
    """Writes SQL for "code, not data" on the local model."""

    def __init__(self):
        self.name = f"ollama/{OLLAMA_MODEL}"

    def write(self, question: str, context: str, feedback: str | None) -> str:
        from privacy.veil.code_not_data import SQL_RULES

        prompt = f"{context}\n\nQuestion: {question}"
        if feedback:
            prompt += f"\n\nYour previous query was refused: {feedback}. Write a new one."
        text = ollama_chat([{"role": "user", "content": prompt}], SQL_RULES)
        match = re.search(r"```(?:sql)?\s*(.+?)```", text, re.DOTALL)
        return (match.group(1) if match else text).strip()


def gateway_llm():
    from privacy.veil.gateway import ClaudeLLM, LocalLLM

    return {"claude": ClaudeLLM, "ollama": OllamaLLM}.get(provider(), LocalLLM)()


def sql_writer():
    """None when no LLM is available (stand-in mode cannot write new SQL)."""
    from privacy.veil.code_not_data import ClaudeSQLWriter

    return {"claude": ClaudeSQLWriter, "ollama": OllamaSQLWriter}.get(provider(), lambda: None)()


def parse_json(text: str) -> dict | None:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
