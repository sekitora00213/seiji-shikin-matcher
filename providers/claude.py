"""Claude（Anthropic SDK）による1チャンク抽出。

- PDF は base64 の document ブロックで送信
- 構造化出力は messages.parse(output_format=Pydanticモデル)
- Claude Opus 5.5 は temperature を受け付けないため指定しない（effort で深さを制御）
- 安全分類器による拒否に備え、サーバー側フォールバック（fallbacks="default"）を有効化
"""
from __future__ import annotations

import base64

from models import ExtractionResult

DEFAULT_MODEL = "claude-opus-5-5"
ENV_KEY = "ANTHROPIC_API_KEY"
# 費用の目安（既定モデル・1ページあたり円）。実報告書10頁の試行と料金表（入力$4/出力$20 per 1M tokens）からの概算
PRICE_PER_PAGE_JPY = (5, 15)


class ProviderRefusal(RuntimeError):
    pass


def extract_chunk(*, api_key: str, model: str, pdf_bytes: bytes, prompt: str,
                  options: dict | None = None) -> ExtractionResult:
    import anthropic

    # api_key が空なら環境変数 / `ant auth login` の資格情報を SDK が自動解決する
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    data = base64.standard_b64encode(pdf_bytes).decode("ascii")
    resp = client.beta.messages.parse(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "medium"},
        output_format=ExtractionResult,
        messages=[{
            "role": "user",
            "content": [
                {"type": "document",
                 "source": {"type": "base64", "media_type": "application/pdf", "data": data}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    if resp.stop_reason == "refusal":
        cat = getattr(resp.stop_details, "category", None) if resp.stop_details else None
        raise ProviderRefusal(f"Claude が応答を拒否しました（category={cat}）")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("出力が max_tokens で途中終了しました。チャンクのページ数を減らしてください。")
    if resp.parsed_output is None:
        raise RuntimeError("Claude の応答を構造化データとして解析できませんでした。")
    return resp.parsed_output
