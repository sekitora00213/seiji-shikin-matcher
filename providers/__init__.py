"""抽出プロバイダの登録表。

各モジュールは DEFAULT_MODEL / ENV_KEY / extract_chunk(api_key, model, pdf_bytes, prompt) を持つ。
新しいLLMやローカルOCRを足すときはモジュールを追加してここに登録する。
"""
from __future__ import annotations

from dataclasses import dataclass
from types import ModuleType

from . import claude, gemini, local_ocr, openai_provider


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    module: ModuleType
    key_optional: bool = False  # SDK が環境の資格情報を自動解決できるか
    is_local: bool = False  # APIキー不要・外部送信なし

    @property
    def default_model(self) -> str:
        return self.module.DEFAULT_MODEL

    @property
    def env_key(self) -> str:
        return self.module.ENV_KEY


PROVIDERS: dict[str, Provider] = {
    "gemini": Provider("gemini", "Google Gemini", gemini),
    "claude": Provider("claude", "Anthropic Claude", claude, key_optional=True),
    "openai": Provider("openai", "OpenAI", openai_provider, key_optional=True),
    "local": Provider("local", "ローカルOCR（オフライン）", local_ocr, key_optional=True, is_local=True),
}
