"""One place to build the google-genai client.

google-genai 3.x defaults the Gemini API to `v1`, but the Live API WebSocket
(BidiGenerateContent) and preview models (Live, TTS) are served on `v1beta`.
On `v1` every Live connection is rejected with HTTP 404, so we pin the version.
"""
from __future__ import annotations

import os
import re

from google import genai
from google.genai import types


def vertex_configuration():
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    location = os.getenv("GOOGLE_CLOUD_LOCATION", "")
    version = os.getenv("VERTEX_API_VERSION", "v1beta1")
    if not re.fullmatch(r"[a-z][a-z0-9-]{4,62}[a-z0-9]", project):
        raise ValueError("Explicit GOOGLE_CLOUD_PROJECT is required")
    if not re.fullmatch(r"(global|[a-z]+(?:-[a-z0-9]+)+)", location):
        raise ValueError("Explicit GOOGLE_CLOUD_LOCATION is required")
    if version not in {"v1", "v1beta1"}:
        raise ValueError("Unsupported Vertex API version")
    if os.getenv("REQUIRE_REGIONAL_ENDPOINT", "false").lower() == "true" and location == "global":
        raise ValueError("Global endpoint prohibited by configured regional endpoint policy")
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        if os.getenv(name):
            raise ValueError("Remove API keys from Vertex ADC deployment")
    return project, location, version


def make_client(api_key: str | None = None, use_vertex: bool = False) -> genai.Client:
    if use_vertex:
        if api_key:
            raise ValueError("Vertex mode uses ADC, not API keys")
        project, location, version = vertex_configuration()
        import google.auth
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        # Explicit credentials and routing; no Developer API fallback.
        return genai.Client(vertexai=True, project=project, location=location, credentials=credentials,
                            http_options=types.HttpOptions(api_version=version))
    version = os.getenv("GEMINI_API_VERSION", "v1beta")
    return genai.Client(vertexai=False, api_key=api_key, http_options=types.HttpOptions(api_version=version))


def live_models(client: genai.Client) -> list[str]:
    """Models this key can use with the Live API (supports bidiGenerateContent)."""
    out = []
    for m in client.models.list():
        actions = [a.lower() for a in (m.supported_actions or [])]
        if "bidigeneratecontent" in actions:
            out.append((m.name or "").split("/")[-1])
    return out
