"""OpenAI-compatible client pointed at vLLM (via HAProxy), replacing the old
`ollama_client` global in app.py that talked to a local Ollama server."""
import openai

import config

_client = None


def get_llm_client():
    global _client
    if _client is None:
        _client = openai.OpenAI(base_url=config.LLM_BASE_URL, api_key="unused")
    return _client


LLM_MODEL = config.LLM_MODEL
