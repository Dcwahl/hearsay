#!/usr/bin/env python3
"""Thin, stateless stdio MCP bridge to the resident pronunciation server.

Every tool is one HTTP call to http://127.0.0.1:8787/api/... - no model is loaded here,
so an LLM client (Claude Code / Claude Desktop / agy) attaches instantly and shares the
browser's live session and the already-warm model.

    claude mcp add pronunciation-loop -- /path/to/.venv/bin/python /path/to/mcp_server.py
"""

from __future__ import annotations

import logging
import os

import httpx
from mcp.server.mcpserver import MCPServer  # mcp >= 2 (FastMCP was renamed)

BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
logging.getLogger("httpx").setLevel(logging.WARNING)  # keep the client's stderr quiet
mcp = MCPServer("pronunciation-loop", instructions="Live pronunciation coach tools for a learner practising Mandarin (cmn) and Brazilian Portuguese (pt-br) in a local browser app. Read recent attempts / weaknesses, then push one targeted drill at a time.")


def _call(method: str, path: str, **kw) -> dict:
    try:
        r = httpx.request(method, BASE + path, timeout=30, **kw)
    except httpx.ConnectError:
        return {"error": f"pronunciation server is not running at {BASE}. Start it with ./run.sh"}
    if r.status_code >= 400:
        return {"error": f"HTTP {r.status_code}: {r.text[:300]}"}
    return r.json()


@mcp.tool()
def get_recent_attempts(limit: int = 5) -> dict:
    """The learner's most recent takes (newest last), compact: text, overall score, phone
    error rate, flagged phonemes (expected phone -> best competing phone, GOP, hint key;
    GOP <= -1 is a warning, <= -2.5 an error) and Mandarin tone misses (expected vs.
    detected tone, P(expected)). Minimal-pair takes report verdict (pass / ambiguous /
    confused) and margin. Use this to see what to coach next."""
    return _call("GET", "/api/session/latest", params={"limit": limit})


@mcp.tool()
def get_phoneme_weaknesses() -> dict:
    """Rolling error rates over the session's recent takes: per expected phoneme (error
    rate, mean GOP, most common substitutions), per Mandarin tone in context (e.g.
    "T2 after T4": miss rate and what it was heard as), and per minimal pair (pass /
    confused rates). Sorted worst first."""
    return _call("GET", "/api/session/weaknesses")


@mcp.tool()
def push_shadowing_drill(lang: str, text: str, gloss: str = "", coaching_note: str = "") -> dict:
    """Show a custom shadowing sentence in the learner's open browser right now, with a
    coaching banner, and pre-warm its reference audio. lang: "cmn" (write hanzi) or
    "pt-br". Keep it short (2-10 words) and aimed at one weakness."""
    return _call("POST", "/api/session/push-drill", json={
        "lang": lang, "mode": "shadow", "prompt": {"text": text, "gloss": gloss, "coaching_note": coaching_note}})


@mcp.tool()
def push_minimal_pair(lang: str, word_a: str, gloss_a: str, word_b: str, gloss_b: str,
                      target: str = "random", coaching_note: str = "") -> dict:
    """Push a blind minimal-pair challenge to the browser: the learner must say one word so
    the acoustic scorer, with no context, hears it and not the other. target: "a", "b" or
    "random". lang: "cmn" (single hanzi or 2-character words) or "pt-br"."""
    return _call("POST", "/api/session/push-drill", json={
        "lang": lang, "mode": "pair",
        "prompt": {"a": {"text": word_a, "gloss": gloss_a}, "b": {"text": word_b, "gloss": gloss_b},
                   "target": target, "coaching_note": coaching_note}})


if __name__ == "__main__":
    mcp.run()
