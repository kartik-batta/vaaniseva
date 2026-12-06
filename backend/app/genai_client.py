"""One place to build the google-genai client.

google-genai 3.x defaults the Gemini API to `v1`, but the Live API WebSocket
(BidiGenerateContent) and preview models (Live, TTS) are served on `v1beta`.
On `v1` every Live connection is rejected with HTTP 404, so we pin the version.
"""
from __future__ import annotations

import os

from google import genai
from google.genai import types


def make_client(api_key: str | None = None, use_vertex: bool = False) -> genai.Client:
    if use_vertex:
        return genai.Client(vertexai=True)
    version = os.getenv("GEMINI_API_VERSION", "v1beta")
    return genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version=version))


def live_models(client: genai.Client) -> list[str]:
    """Models this key can use with the Live API (supports bidiGenerateContent)."""
    out = []
    for m in client.models.list():
        actions = [a.lower() for a in (m.supported_actions or [])]
        if "bidigeneratecontent" in actions:
            out.append((m.name or "").split("/")[-1])
    return out
