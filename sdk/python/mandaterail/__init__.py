"""MandateRail Python SDK — fail-closed spend guardrails for agents."""

from .client import MandateClient, MandateDenied, MandateTimeout
from .guard import Guard, guard
from .mcp import wrap_mcp_tool
from .openai_wrap import wrap_openai

__all__ = [
    "MandateClient",
    "MandateDenied",
    "MandateTimeout",
    "Guard",
    "guard",
    "wrap_openai",
    "wrap_mcp_tool",
]

__version__ = "0.1.0"
