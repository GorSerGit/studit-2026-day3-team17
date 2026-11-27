"""Pre-configured OpenAI client helper and connection parameters for Day 3 (Ornith-1.5-9B)."""

from __future__ import annotations

from openai import OpenAI

OPENAI_API_TYPE = "openai"
OPENAI_BASE_URL = "http://94.29.36.30:8066/v1"
MODEL_ID = "Ornith-1.5-9B"
CONTEXT_WINDOW = 131072
MAX_OUTPUT_TOKENS = 4096
TEAM_OUTPUT_TOKEN_QUOTA = 500_000
TEAM_TOTAL_TOKEN_QUOTA = 20_000_000
NPP_API_BASE_URL = "http://94.29.36.30:8067"


def ask_ornith(
    prompt: str,
    api_key: str,
    base_url: str = OPENAI_BASE_URL,
    max_tokens: int = MAX_OUTPUT_TOKENS,
) -> str:
    """Query the official Stud-IT 2026 Day 3 LLM assistant (Ornith-1.5-9B) via LiteLLM."""
    client = OpenAI(api_key=api_key, base_url=base_url)
    response = client.chat.completions.create(
        model=MODEL_ID,
        messages=[
            {
                "role": "system",
                "content": "You are an expert PyQt5 and nuclear power plant ML systems engineer.",
            },
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
        max_tokens=max_tokens,
    )
    msg = response.choices[0].message
    return msg.content or getattr(msg, "reasoning_content", "") or ""
