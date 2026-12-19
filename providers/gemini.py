"""Gemini（google-genai）による1チャンク抽出。"""
from __future__ import annotations

from models import ExtractionResult

DEFAULT_MODEL = "gemini-3.5-flash-lite"
ENV_KEY = "GEMINI_API_KEY"


def extract_chunk(*, api_key: str, model: str, pdf_bytes: bytes, prompt: str,
                  options: dict | None = None) -> ExtractionResult:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model=model,
        contents=[types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"), prompt],
        config=types.GenerateContentConfig(
            temperature=0.0,
            response_mime_type="application/json",
            response_schema=ExtractionResult,
        ),
    )
    if resp.parsed is not None:
        return resp.parsed
    return ExtractionResult.model_validate_json(resp.text or "")
