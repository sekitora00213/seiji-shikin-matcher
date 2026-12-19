"""OpenAI（Responses API）による1チャンク抽出。"""
from __future__ import annotations

import base64

from models import ExtractionResult

DEFAULT_MODEL = "gpt-5-mini"
ENV_KEY = "OPENAI_API_KEY"


def extract_chunk(*, api_key: str, model: str, pdf_bytes: bytes, prompt: str,
                  options: dict | None = None) -> ExtractionResult:
    import openai

    client = openai.OpenAI(api_key=api_key) if api_key else openai.OpenAI()
    data = base64.standard_b64encode(pdf_bytes).decode("ascii")
    resp = client.responses.parse(
        model=model,
        input=[{
            "role": "user",
            "content": [
                {"type": "input_file", "filename": "chunk.pdf",
                 "file_data": f"data:application/pdf;base64,{data}"},
                {"type": "input_text", "text": prompt},
            ],
        }],
        text_format=ExtractionResult,
    )
    if resp.output_parsed is None:
        raise RuntimeError("OpenAI の応答を構造化データとして解析できませんでした（拒否または出力切れの可能性）。")
    return resp.output_parsed
