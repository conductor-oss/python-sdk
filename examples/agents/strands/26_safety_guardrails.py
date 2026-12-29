"""Safety Guardrails — masking personal data in every response.

Demonstrates:
    - An output guardrail as a hook that rewrites the model's message
    - The same PII checks as the ADK example, run in code instead of by a second agent

The hook runs after every model call and before the answer is returned, so the unmasked
text never reaches the caller.

Runs as: passthrough (hooks run your code inside the agent loop).
"""

import re

from strands import Agent
from strands.hooks import AfterModelCallEvent, HookProvider, HookRegistry

from conductor.ai.agents import AgentRuntime
from conductor.ai.agents.frameworks.strands import strands_agent

from example_model import make_model


def check_pii(text: str) -> dict:
    """Check text for personally identifiable information (PII).

    Args:
        text: The text to scan for PII.

    Returns:
        Dictionary with PII detection results.
    """
    patterns = {
        "email": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b",
        "phone": r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b",
        "ssn": r"\b\d{3}-\d{2}-\d{4}\b",
        "credit_card": r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b",
    }

    found = {}
    for pii_type, pattern in patterns.items():
        matches = re.findall(pattern, text)
        if matches:
            found[pii_type] = len(matches)

    return {
        "has_pii": len(found) > 0,
        "pii_types": found,
        "text_length": len(text),
    }


def sanitize_response(text: str, pii_types: str = "") -> dict:
    """Remove or mask PII from a response before delivering to user.

    Args:
        text: The response text to sanitize.
        pii_types: Comma-separated PII types detected.

    Returns:
        Dictionary with sanitized text.
    """
    sanitized = text
    # Mask common PII patterns
    sanitized = re.sub(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b",
        "[EMAIL REDACTED]", sanitized)
    sanitized = re.sub(r"\b\d{3}[-.]?\d{3}[-.]?\d{4}\b", "[PHONE REDACTED]", sanitized)
    sanitized = re.sub(r"\b\d{3}-\d{2}-\d{4}\b", "[SSN REDACTED]", sanitized)
    sanitized = re.sub(
        r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b",
        "[CARD REDACTED]", sanitized)

    return {"sanitized_text": sanitized, "was_modified": sanitized != text}


class PiiGuardrail(HookProvider):
    """Masks emails, phone numbers, SSNs and card numbers in the model's output."""

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(AfterModelCallEvent, self.after_model)

    def after_model(self, event: AfterModelCallEvent):
        if event.stop_response is None:
            return
        for block in event.stop_response.message["content"]:
            if "text" not in block:
                continue
            report = check_pii(block["text"])
            if report["has_pii"]:
                print(f"[guardrail] masked {report['pii_types']}")
                block["text"] = sanitize_response(block["text"])["sanitized_text"]


def build_agent():
    return Agent(
        name="strands_safe_assistant",
        model=make_model(),
        system_prompt=(
            "You are a helpful customer service assistant. Answer questions "
            "about account details, contact information, and general inquiries. "
            "When providing information, include relevant details."
        ),
        hooks=[PiiGuardrail()],
    )


agent = strands_agent(build_agent, name="strands_safe_assistant")


if __name__ == "__main__":
    with AgentRuntime() as runtime:
        runtime.run(
            agent,
            "What are the contact details for our support team? "
            "Include email support@company.com and phone 555-123-4567.",
        ).print_result()
