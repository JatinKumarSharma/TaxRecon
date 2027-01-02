"""LLM provider layer (plan 05 A10, Phase P2)."""

from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.crypto import (
    CryptoError,
    decrypt_secret,
    encrypt_secret,
    encrypt_with_hint,
    generate_secret_key,
    key_hint,
)
from taxrecon.llm.redact import (
    SecretRedactor,
    redact,
    redact_error,
    redact_headers,
    redact_text,
    register_secret,
)

__all__ = [
    "ChatMessage",
    "CryptoError",
    "LLMError",
    "LLMProvider",
    "LLMRequest",
    "LLMResponse",
    "ProviderHealth",
    "SecretRedactor",
    "decrypt_secret",
    "encrypt_secret",
    "encrypt_with_hint",
    "generate_secret_key",
    "key_hint",
    "redact",
    "redact_error",
    "redact_headers",
    "redact_text",
    "register_secret",
]
