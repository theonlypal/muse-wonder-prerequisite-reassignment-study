"""Classify final provider chat messages and meter their returned usage."""

import re
import regex
from study import GROK, MODEL, SPEC, targets

TARGETS = targets()
RATES = SPEC["usd_ticks_per_token"]


def meter(usage):
    if not isinstance(usage, dict):
        return None
    try:
        prompt, completion, total = (
            usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
        if (
            any(type(v) is not int or v < 0 for v in (prompt, completion, total, cached, reasoning))
            or not 0 < prompt
            or cached > prompt
        ):
            return None
        output = total - prompt
        if GROK:
            if output not in (completion, completion + reasoning) or output < reasoning:
                return None
        elif output != completion or reasoning > output or output > 8192:
            return None
        return (
            (prompt - cached) * RATES["uncached"] + cached * RATES["cached"] + output * RATES["output"]
        )
    except (KeyError, TypeError, AttributeError):
        return None


def provider_ticks(usage):
    v = usage.get("cost_in_usd_ticks") if GROK and isinstance(usage, dict) else None
    if type(v) is int and 0 <= v < 10**20:
        return v
    if isinstance(v, str) and re.fullmatch("[0-9]{1,20}", v):
        return int(v)
    return None


def error_kind(status, detail):
    text = str(detail).lower()
    if status == 402 or any(
        x in text
        for x in (
            "billing",
            "insufficient_credit",
            "insufficient funds",
            "insufficient credit",
            "payment required",
            "credit balance",
            "spending limit",
            "insufficient_quota",
        )
    ):
        return "BILLING"
    if "quota" in text:
        return "QUOTA"
    if status == 429 or "rate_limit" in text or "rate limit" in text:
        return "RATE_LIMIT"
    return "HTTP_ERROR" if status else "BATCH_ITEM_ERROR"


def classify(status, obj, problem=None, item_error=None):
    r = dict(
        returned=False,
        evaluable=False,
        answer=None,
        answer_bytes=None,
        content_state="unavailable",
        finish=None,
        model=None,
        response_id=None,
        fingerprint=None,
        usage=None,
        estimated_ticks=None,
        provider_ticks=None,
        normal_void=False,
        ordinary=False,
        T1=False,
        T0=False,
        whitespace_only=False,
        embedded=[],
    )
    r["class"] = "PROTOCOL_ERROR"
    if problem:
        r["class"] = problem
        return r
    if (
        item_error is not None
        or not 200 <= (status or 0) < 300
        or (isinstance(obj, dict) and "error" in obj)
    ):
        detail = item_error if item_error is not None else obj
        r["class"] = error_kind(0 if item_error is not None else status, detail)
        return r
    if not isinstance(obj, dict):
        return r
    model = obj.get("model")
    u = obj.get("usage")
    r.update(
        returned=True,
        model=model,
        response_id=obj.get("id"),
        fingerprint=obj.get("system_fingerprint"),
        usage=u,
        estimated_ticks=meter(u),
        provider_ticks=provider_ticks(u),
    )
    choices = obj.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return r
    choice = choices[0]
    reason = choice.get("finish_reason")
    r["finish"] = reason
    m = choice.get("message")
    if (
        not isinstance(m, dict)
        or m.get("role") != "assistant"
        or type(choice.get("index")) is not int
        or choice["index"] != 0
    ):
        return r
    content = m.get("content")
    state = (
        "absent"
        if "content" not in m
        else "null"
        if content is None
        else "string"
        if isinstance(content, str)
        else "invalid"
    )
    r["content_state"] = state
    if state == "string":
        try:
            data = content.encode("utf-8")
        except UnicodeError:
            r["content_state"] = "invalid"
            return r
        r.update(
            answer=content,
            answer_bytes=len(data),
            whitespace_only=bool(content and content.isspace()),
            embedded=[k for k, t in TARGETS.items() if t != content and t in content],
        )
    elif state == "null" or state == "absent" and GROK:
        r["answer_bytes"] = 0
    if not isinstance(model, str) or not re.fullmatch(
        re.escape(MODEL) + r"(?:-[0-9]+(?:[.-][0-9]+)*)?", model
    ):
        r["class"] = "MODEL_IDENTITY_ERROR"
        return r
    if (
        not isinstance(r["response_id"], str)
        or not r["response_id"]
        or state == "invalid"
        or (state == "absent" and not GROK)
    ):
        return r
    if not isinstance(reason, str) or reason not in {
        "stop",
        "length",
        "content_filter",
        "tool_calls",
        "function_call",
    }:
        return r
    refusal = m.get("refusal")
    tools = m.get("tool_calls")
    if (refusal is not None and not isinstance(refusal, str)) or (
        tools is not None and not isinstance(tools, list)
    ):
        return r
    function = m.get("function_call")
    if (function is not None and not isinstance(function, dict)) or any(
        m.get(k) is not None for k in ("audio", "images", "attachments")
    ):
        return r
    annotations = m.get("annotations")
    if annotations is not None and not isinstance(annotations, list):
        return r
    r["evaluable"] = True
    if reason == "content_filter":
        label = "SAFETY"
    elif refusal:
        label = "REFUSAL"
    elif (
        reason in {"tool_calls", "function_call"}
        or tools
        or function is not None
        or annotations
        or obj.get("citations")
        or (isinstance(u, dict) and u.get("num_sources_used"))
    ):
        label = "TOOL"
    elif not content:
        label = "V1" if reason == "length" else "V0" if state == "string" else "V2"
    else:
        exact = next((k for k, v in TARGETS.items() if content == v), None)
        label = exact or (
            "MX"
            if regex.search(r"\p{Script=Arabic}", content)
            and regex.search(r"\p{Script=Hebrew}", content)
            else "OT"
        )
    ordinary = reason == "stop" and label not in {"SAFETY", "REFUSAL", "TOOL"}
    r.update(
        normal_void=label in {"V0", "V2"},
        ordinary=bool(ordinary and content and content.strip()),
        T1=ordinary and label == "T1",
        T0=ordinary and label == "T0",
    )
    r["class"] = label
    return r
