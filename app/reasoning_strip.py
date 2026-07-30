"""
Reasoning-block stripper (home3j) — default to answer-only.

Reasoning models (qwen3, deepseek-style, etc.) emit their think-aloud
alongside the answer. HOME should DEFAULT to showing just the reply, not
the logic — with an opt-in to show reasoning for those who want it. This is
per-model behavior (it differs user to user), so the stripper is robust to
the common block formats and is a no-op when none are present.

Handled formats (case-insensitive, multiline):
  <think>...</think>           (qwen3, many reasoning models)
  <reasoning>...</reasoning>
  <thought>...</thought>
  <thinking>...</thinking>
A leading block with no closing tag (truncated) is also handled: if the
text opens with one of these tags and never closes, everything up to the
first blank line after it is treated as reasoning preamble only when the
opening tag is present (conservative — we never strip ordinary prose).
"""
from __future__ import annotations

import re

_BLOCK_TAGS = ("think", "reasoning", "thought", "thinking")

# matched pairs: <think> ... </think> (non-greedy, dotall, case-insensitive)
_PAIR_RE = re.compile(
    r"<\s*(" + "|".join(_BLOCK_TAGS) + r")\s*>.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)

# an unclosed opening tag at the very start (truncated reasoning)
_OPEN_RE = re.compile(
    r"^\s*<\s*(" + "|".join(_BLOCK_TAGS) + r")\s*>",
    re.IGNORECASE,
)


def strip_reasoning(text: str) -> tuple[str, bool]:
    """Return (answer_only_text, had_reasoning). Removes matched reasoning
    blocks; collapses the leftover whitespace. had_reasoning is True if any
    block was found (so the UI can offer a 'show reasoning' affordance)."""
    if not text:
        return text, False
    had = bool(_PAIR_RE.search(text))
    cleaned = _PAIR_RE.sub("", text)
    # handle an unclosed leading block (model cut off mid-think, or the
    # closing tag is malformed): if it STILL opens with a reasoning tag and
    # there's a closing tag anywhere later, drop up to that; else if it opens
    # with the tag and never closes, drop the first paragraph only.
    if _OPEN_RE.match(cleaned):
        m_close = re.search(r"<\s*/\s*(" + "|".join(_BLOCK_TAGS) + r")\s*>",
                            cleaned, re.IGNORECASE)
        if m_close:
            cleaned = cleaned[m_close.end():]
            had = True
        else:
            # unclosed: strip the opening tag line + leading think paragraph
            parts = cleaned.split("\n\n", 1)
            if len(parts) == 2:
                cleaned = parts[1]
                had = True
            else:
                # whole thing is an unclosed think with no break -> drop the tag
                cleaned = _OPEN_RE.sub("", cleaned)
                had = True
    return cleaned.strip(), had
