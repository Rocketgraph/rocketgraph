"""The one question Claude is asked: is this template one of these seen ones?"""
import time

import anthropic

import config

PROMPT = """You are an SRE checking whether an incoming log line is a known event.
Service: {service}, level: {level}. Variable values were masked (<NUM>, <ID>,
<IP>, <HEX>, ...), but masking is imperfect, so some ids, names and numbers may
still be visible.

Known event templates (the closest ones already seen for this service):
{known}

Incoming line: {line}

Is the incoming line the same event type as one of the known templates (the
same log statement, differing only in variable values), or a NEW event type
that is not in the list? Answer with exactly one word on the last line:
KNOWN or NEW."""

_client = None


def client():
    global _client
    if _client is None:
        _client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY or None, max_retries=4)
    return _client


def ask(service, level, known, line):
    """Returns the call as it happened: answer KNOWN / NEW / None, timing, tokens."""
    listing = "\n".join(f"  - {k}" for k in known) or "  (none)"
    prompt = PROMPT.format(service=service, level=level, known=listing, line=line)
    began = time.perf_counter()
    try:
        msg = client().messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=2048,
            output_config={"effort": config.CLAUDE_EFFORT},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.APIError as e:
        return {"model": config.CLAUDE_MODEL, "answer": None, "error": type(e).__name__,
                "ms": int((time.perf_counter() - began) * 1000), "candidates": len(known), "prompt": prompt}
    text = "".join(b.text for b in msg.content if b.type == "text").strip()
    last = text.splitlines()[-1].upper() if text else ""
    answer = "NEW" if "NEW" in last else "KNOWN" if "KNOWN" in last else None
    pin, pout = config.PRICES.get(config.CLAUDE_MODEL, (0, 0))
    return {"model": config.CLAUDE_MODEL, "answer": answer, "stop": msg.stop_reason,
            "ms": int((time.perf_counter() - began) * 1000),
            "tokens_in": msg.usage.input_tokens, "tokens_out": msg.usage.output_tokens,
            "cost_usd": round(msg.usage.input_tokens / 1e6 * pin + msg.usage.output_tokens / 1e6 * pout, 6),
            "candidates": len(known), "prompt": prompt, "reply": text[-600:]}
