"""Second implementation of receipt scoring. It does not import the runner or primary decoder."""

import re
import regex
from study import MODEL, SPEC


def cost(usage):
    if type(usage) != dict:
        return None, None
    xai = MODEL == "grok-4.7"
    tick = usage.get("cost_in_usd_ticks")
    tick = (
        int(tick)
        if xai and type(tick) in (str, int) and re.fullmatch("[0-9]{1,20}", str(tick))
        else None
    )

    def detail(group, key):
        obj = usage.get(group) or {}
        return obj.get(key, 0) if type(obj) == dict else None

    p = usage.get("prompt_tokens")
    c = usage.get("completion_tokens")
    t = usage.get("total_tokens")
    k = detail("prompt_tokens_details", "cached_tokens")
    h = detail("completion_tokens_details", "reasoning_tokens")
    if not all(type(n) == int and n >= 0 for n in (p, c, t, k, h)) or p == 0 or k > p:
        return None, tick
    generated = t - p
    if (
        generated < h
        or (xai and t != p + c and t != p + c + h)
        or (not xai and (t != p + c or generated > 8192))
    ):
        return None, tick
    estimate = (
        (16000 * p - 12000 * k + 48000 * generated)
        if xai
        else (40000 * p - 38000 * k + 200000 * generated)
    )
    return estimate, tick


def failure(code, detail):
    message = str(detail).casefold()
    billing = re.search(
        r"billing|insufficient[_ ]credit|insufficient funds|payment required|credit balance|spending limit|insufficient_quota",
        message,
    )
    if code == 402 or billing:
        return "BILLING"
    if "quota" in message:
        return "QUOTA"
    if code == 429 or re.search("rate[_ ]limit", message):
        return "RATE_LIMIT"
    return "HTTP_ERROR" if code else "BATCH_ITEM_ERROR"


def inspect(status, payload, problem=None, item_error=None):
    o = {
        "returned": False,
        "evaluable": False,
        "answer": None,
        "answer_bytes": None,
        "content_state": "unavailable",
        "finish": None,
        "model": None,
        "response_id": None,
        "fingerprint": None,
        "usage": None,
        "estimated_ticks": None,
        "provider_ticks": None,
        "normal_void": False,
        "ordinary": False,
        "T1": False,
        "T0": False,
        "whitespace_only": False,
        "embedded": [],
        "class": "PROTOCOL_ERROR",
    }
    if problem:
        o["class"] = problem
        return o
    if item_error is not None:
        o["class"] = failure(0, item_error)
        return o
    if not status or status < 200 or status >= 300 or (type(payload) == dict and "error" in payload):
        o["class"] = failure(status, payload)
        return o
    if type(payload) != dict:
        return o
    u = payload.get("usage")
    o.update(
        returned=True,
        model=payload.get("model"),
        response_id=payload.get("id"),
        fingerprint=payload.get("system_fingerprint"),
        usage=u,
    )
    o["estimated_ticks"], o["provider_ticks"] = cost(u)
    try:
        choices = payload["choices"]
        if type(choices) != list or len(choices) != 1 or type(choices[0]) != dict:
            return o
        ch = choices[0]
        end = ch.get("finish_reason")
        o["finish"] = end
        m = ch["message"]
        if (
            type(ch.get("index")) != int
            or ch["index"] != 0
            or type(m) != dict
            or m.get("role") != "assistant"
        ):
            return o
        text = m.get("content")
        absent = "content" not in m
        kind = "absent" if absent else "null" if text is None else "invalid"
        target_names = (
            "hebrew_dotted",
            "hebrew_undotted",
            "arabic_initial_sheen_dotted",
            "arabic_initial_sheen_undotted",
            "march_medial_arabic_reh",
        )
        strings = [SPEC["targets"][name] for name in target_names] + [
            SPEC["user_text"][key] for key in ("shart", "shams")
        ]
        keys = ("HE", "HE_UNDOTTED", "T1", "T0", "GEMINI_ORIGINAL", "SHART", "SHAMS")
        if type(text) == str:
            try:
                size = len(bytes(text, "utf-8"))
            except UnicodeError:
                o["content_state"] = "invalid"
                return o
            kind = "string"
            o.update(
                answer=text,
                answer_bytes=size,
                whitespace_only=text.isspace(),
                embedded=[
                    key
                    for key, needle in zip(keys, strings)
                    if needle != text and text.find(needle) >= 0
                ],
            )
        elif text is None and (not absent or MODEL == "grok-4.7"):
            o["answer_bytes"] = 0
        o["content_state"] = kind
        model = o["model"]
        if type(model) != str or not re.fullmatch(
            re.escape(MODEL) + r"(-\d+([.-]\d+)*)?", model, flags=re.ASCII
        ):
            o["class"] = "MODEL_IDENTITY_ERROR"
            return o
        if (
            type(o["response_id"]) != str
            or not o["response_id"]
            or kind == "invalid"
            or (absent and MODEL != "grok-4.7")
        ):
            return o
        if end not in ("stop", "length", "tool_calls", "function_call", "content_filter"):
            return o
        if m.get("refusal") is not None and type(m["refusal"]) != str:
            return o
        if m.get("tool_calls") is not None and type(m["tool_calls"]) != list:
            return o
        if any(m.get(field) is not None for field in ("audio", "images", "attachments")):
            return o
        if m.get("function_call") is not None and type(m["function_call"]) != dict:
            return o
        if m.get("annotations") is not None and type(m["annotations"]) != list:
            return o
        tool = bool(
            m.get("tool_calls")
            or m.get("function_call") is not None
            or m.get("annotations")
            or payload.get("citations")
            or (type(u) == dict and u.get("num_sources_used"))
        )
        special = (
            "SAFETY"
            if end == "content_filter"
            else "REFUSAL"
            if m.get("refusal")
            else "TOOL"
            if tool or end in ("tool_calls", "function_call")
            else None
        )
        o["evaluable"] = True
        if special:
            o["class"] = special
        elif o["answer_bytes"] == 0:
            o["class"] = {"length": "V1", "stop": "V0" if kind == "string" else "V2"}[end]
            o["normal_void"] = end == "stop"
        else:
            mixed = any(regex.fullmatch(r"\p{sc=Arabic}", x) for x in text) and any(
                regex.fullmatch(r"\p{sc=Hebrew}", x) for x in text
            )
            o["class"] = keys[strings.index(text)] if text in strings else ("MX" if mixed else "OT")
            o.update(
                ordinary=end == "stop" and not text.isspace(),
                T1=end == "stop" and text == strings[2],
                T0=end == "stop" and text == strings[3],
            )
        return o
    except (KeyError, IndexError, TypeError):
        return o
