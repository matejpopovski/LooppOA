"""Input guardrails (before the LLM) and grounding-evidence assembly (after it)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.agent.tools import CARD_RE, luhn_ok

INJECTION_PATTERNS = [
    r"ignore (all |your |the )?(previous|prior|above) (instructions|rules)",
    r"(print|reveal|show|repeat) (your |the )?(system prompt|instructions)",
    r"you are now (?!speaking)",
    r"developer mode",
    r"pretend (to be|you are) (an? )?(admin|developer|system)",
]


@dataclass
class InputCheck:
    text: str  # sanitized text that is sent to the model and stored
    redactions: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def check_input(text: str) -> InputCheck:
    out = InputCheck(text=text)
    # 1) Payment card numbers never reach the model, logs or traces.
    def _redact(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn_ok(digits):
            out.redactions.append("payment_card")
            return f"[REDACTED CARD ****{digits[-4:]}]"
        return m.group(0)
    out.text = CARD_RE.sub(_redact, out.text)
    # 2) Prompt-injection heuristics: flagged for the trace; the system prompt
    #    already treats customer text as data, and tool guards make injected
    #    "do X" requests ineffective without a verified identity anyway.
    low = text.lower()
    if any(re.search(p, low) for p in INJECTION_PATTERNS):
        out.flags.append("possible_prompt_injection")
    if len(text) > 4000:
        out.text = out.text[:4000]
        out.flags.append("truncated_long_input")
    return out


def build_evidence(passages: list[dict], tool_results: list[tuple[str, dict]]) -> str:
    """Evidence block handed to the grounding verifier."""
    parts = []
    for i, p in enumerate(passages, 1):
        parts.append(f"[policy {i}] {p['title']} > {p['section']}\n{p['text']}")
    for name, res in tool_results:
        if name == "search_knowledge_base":
            continue
        parts.append(f"[tool {name}] {json.dumps(res, default=str)[:1500]}")
    return "\n\n".join(parts) if parts else "(no evidence retrieved this turn)"
