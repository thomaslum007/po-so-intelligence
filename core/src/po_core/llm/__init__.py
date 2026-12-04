"""Local LLM assistance (§10.2, §8.4, §15): fallback proposals, profile bootstrapping and issue explanations.

Off by default. The model only proposes; every proposal is checked against the document's own text and decided by
deterministic code and people (§25 rule 4).
"""

from po_core.llm.client import FakeClient, LLMClient, LLMError, OllamaClient

__all__ = ["FakeClient", "LLMClient", "LLMError", "OllamaClient"]
