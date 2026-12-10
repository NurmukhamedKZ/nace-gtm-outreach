"""OpenRouter calls and the shared cost/latency meter."""
import json
import os
import time

import httpx

HAIKU = "anthropic/claude-haiku-5.5"
SONNET = "anthropic/claude-sonnet-5.5"
meter = {"cost": 0.0, "ms": 0}  # every model call adds here; run.py reads the difference per lead


class Fatal(Exception):
    """Bad or missing key, no credits: no point in trying the next lead."""


def post(url, key, body):
    started = time.monotonic()
    try:
        for attempt in range(4):
            try:
                response = httpx.post(url, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=90)
            except httpx.TransportError:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
                continue
            if response.status_code in (401, 402):  # 403 may be moderation of one lead's text
                raise Fatal(f"{url} -> {response.status_code}: {response.text[:300]}")
            if (response.status_code == 429 or response.status_code >= 500) and attempt < 3:
                wait_ms = response.headers.get("retry-after-ms")
                wait = int(wait_ms) / 1000 if wait_ms else float(response.headers.get("retry-after", 2 ** attempt))
                time.sleep(min(wait, 60))  # a daily limit may say "in an hour": better to fail this lead now
                continue
            if response.is_error:
                raise RuntimeError(f"{url} -> {response.status_code}: {response.text[:300]}")
            return response.json()
    finally:
        meter["ms"] += int((time.monotonic() - started) * 1000)


def chat(model, prompt):
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise Fatal("OPENROUTER_API_KEY is not set")
    data = post("https://openrouter.ai/api/v1/chat/completions", key, {
        # reasoning tokens count against the cap: at 2000 Haiku sometimes returned an empty answer
        "model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 8000,
        "usage": {"include": True}})
    meter["cost"] += (data.get("usage") or {}).get("cost") or 0
    return data["choices"][0]["message"]["content"] or ""


def parse_json(text):
    """The first {...} block of a model answer (it may come wrapped in a code fence)."""
    return json.loads(text[text.find("{"):text.rfind("}") + 1])
