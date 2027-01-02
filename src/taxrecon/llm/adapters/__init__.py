"""Concrete LLM provider adapters (plan 05 P2-03, P2-04)."""

from taxrecon.llm.adapters.groq import GroqAdapter
from taxrecon.llm.adapters.ollama import OllamaAdapter, OllamaModelInfo
from taxrecon.llm.adapters.openai_compat import OpenAICompatAdapter

__all__ = ["GroqAdapter", "OllamaAdapter", "OllamaModelInfo", "OpenAICompatAdapter"]
