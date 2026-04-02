"""百度 OCR 客户端与凭据解析。"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
ACCURATE_BASIC_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/accurate_basic"
TOKEN_CACHE_PATH = Path("/tmp/ebook_spider_baidu_ocr_token.json")
MAX_BASE64_ACCURATE_IMAGE_BYTES = 10 * 1024 * 1024
TOKEN_EXPIRY_SAFETY_SECONDS = 300


@dataclass(frozen=True)
class BaiduOCRCredentials:
    """百度 OCR 应用凭据。"""

    api_key: str
    secret_key: str
    app_id: str = ""


def load_credentials_from_markdown(md_path: str | Path) -> BaiduOCRCredentials:
    """从 Markdown 文档中提取百度 OCR 凭据。"""
    path = Path(md_path)
    text = path.read_text(encoding="utf-8")

    app_id = _extract_value(text, "AppID")
    api_key = _extract_value(text, "API key")
    secret_key = _extract_value(text, "Secret Key")

    if not api_key or not secret_key:
        raise ValueError(f"无法从凭据文档中解析 API Key / Secret Key: {path}")

    return BaiduOCRCredentials(
        api_key=api_key,
        secret_key=secret_key,
        app_id=app_id,
    )


def _extract_value(text: str, field_name: str) -> str:
    prefixes = [
        f"{field_name}：",
        f"{field_name}:",
    ]
    for line in text.splitlines():
        stripped = line.strip()
        for prefix in prefixes:
            if stripped.startswith(prefix):
                return stripped[len(prefix):].strip()
    return ""


class BaiduOCRClient:
    """基于 AK/SK 的百度 OCR 客户端。"""

    def __init__(
        self,
        credentials: BaiduOCRCredentials,
        session: requests.Session | None = None,
        cache_path: str | Path = TOKEN_CACHE_PATH,
    ) -> None:
        self.credentials = credentials
        self.session = session or requests.Session()
        self.cache_path = Path(cache_path)

    def get_access_token(self, force_refresh: bool = False) -> str:
        """获取 access_token，优先复用缓存。"""
        if not force_refresh:
            cached_token = self._load_cached_token()
            if cached_token:
                return cached_token

        resp = self.session.get(
            TOKEN_URL,
            params={
                "grant_type": "client_credentials",
                "client_id": self.credentials.api_key,
                "client_secret": self.credentials.secret_key,
            },
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()

        if "access_token" not in data:
            raise RuntimeError(f"百度 OCR 获取 access_token 失败: {data}")

        expires_in = int(data.get("expires_in", 0))
        expires_at = int(time.time()) + expires_in
        token = data["access_token"]

        self._save_cached_token(token, expires_at)
        return token

    def ocr_image_accurate(
        self,
        image_bytes: bytes,
        *,
        language_type: str = "CHN_ENG",
        paragraph: bool = True,
        probability: bool = False,
        detect_direction: bool = False,
    ) -> dict[str, Any]:
        """对单张图片执行通用文字识别（高精度版）。"""
        return self._ocr_image_with_endpoint(
            image_bytes=image_bytes,
            endpoint_url=ACCURATE_BASIC_URL,
            max_base64_bytes=MAX_BASE64_ACCURATE_IMAGE_BYTES,
            language_type=language_type,
            paragraph=paragraph,
            probability=probability,
            detect_direction=detect_direction,
        )

    def _ocr_image_with_endpoint(
        self,
        *,
        image_bytes: bytes,
        endpoint_url: str,
        max_base64_bytes: int,
        language_type: str,
        paragraph: bool,
        probability: bool,
        detect_direction: bool,
    ) -> dict[str, Any]:
        image_b64 = self._validate_and_encode_image(
            image_bytes,
            max_base64_bytes,
            "百度 OCR 通用文字识别",
        )

        payload = {
            "image": image_b64,
            "language_type": language_type,
            "paragraph": "true" if paragraph else "false",
            "probability": "true" if probability else "false",
            "detect_direction": "true" if detect_direction else "false",
        }

        return self._do_ocr_request(
            payload,
            endpoint_url=endpoint_url,
            retry_on_auth_error=True,
        )

    def _validate_and_encode_image(
        self,
        image_bytes: bytes,
        max_base64_bytes: int,
        context_label: str,
    ) -> str:
        image_b64 = base64.b64encode(image_bytes).decode("ascii")
        if len(image_b64.encode("ascii")) > max_base64_bytes:
            size_mb = len(image_b64.encode("ascii")) / 1024 / 1024
            limit_mb = max_base64_bytes / 1024 / 1024
            raise ValueError(
                f"{context_label}图片 Base64 编码后大小为 {size_mb:.2f}MB，"
                f"超过 {limit_mb:.0f}MB 限制"
            )
        return image_b64

    def paragraphs_from_result(self, result: dict[str, Any]) -> list[str]:
        """从 OCR 返回结果中恢复段落文本。"""
        words_result = result.get("words_result", []) or []
        if not words_result:
            return []

        normalized_lines = [self._normalize_line(item.get("words", "")) for item in words_result]
        paragraphs_result = result.get("paragraphs_result", []) or []
        if not paragraphs_result:
            return [line for line in normalized_lines if line]

        paragraphs = []
        for item in paragraphs_result:
            idxs = item.get("words_result_idx", []) or []
            parts = [
                normalized_lines[idx]
                for idx in idxs
                if 0 <= idx < len(normalized_lines) and normalized_lines[idx]
            ]
            paragraph_text = "".join(parts).strip()
            if paragraph_text:
                paragraphs.append(paragraph_text)
        return paragraphs

    def lines_from_result(self, result: dict[str, Any]) -> list[dict[str, Any]]:
        """提取 OCR 返回的逐行结果。"""
        lines = []
        for item in result.get("words_result", []) or []:
            text = self._normalize_line(item.get("words", ""))
            if not text:
                continue
            probability = item.get("probability", {}) or {}
            lines.append(
                {
                    "text": text,
                    "probability": float(probability.get("average", 0.0) or 0.0),
                    "location": item.get("location"),
                }
            )
        return lines

    def text_blocks_from_result(self, result: dict[str, Any]) -> list[str]:
        """优先按段落提取文本，没有段落信息时退化为按行提取。"""
        paragraphs = self.paragraphs_from_result(result)
        if paragraphs:
            return paragraphs
        return [item["text"] for item in self.lines_from_result(result)]

    def average_confidence(self, result: dict[str, Any]) -> float:
        """返回 OCR 逐行置信度平均值。"""
        scores = [
            item["probability"]
            for item in self.lines_from_result(result)
            if item["probability"] > 0
        ]
        if not scores:
            return 0.0
        return sum(scores) / len(scores)

    def _do_ocr_request(
        self,
        payload: dict[str, str],
        *,
        endpoint_url: str,
        retry_on_auth_error: bool,
    ) -> dict[str, Any]:
        token = self.get_access_token(force_refresh=False)
        response = self.session.post(
            f"{endpoint_url}?access_token={token}",
            data=payload,
            timeout=60,
        )
        response.raise_for_status()
        data = response.json()

        error_code = data.get("error_code")
        if error_code in {110, 111} and retry_on_auth_error:
            token = self.get_access_token(force_refresh=True)
            response = self.session.post(
                f"{endpoint_url}?access_token={token}",
                data=payload,
                timeout=60,
            )
            response.raise_for_status()
            data = response.json()
            error_code = data.get("error_code")

        if error_code:
            raise RuntimeError(
                f"百度 OCR 请求失败: error_code={error_code}, "
                f"error_msg={data.get('error_msg', '')}"
            )

        return data

    def _load_cached_token(self) -> str:
        if not self.cache_path.exists():
            return ""

        try:
            cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ""

        expires_at = int(cache.get("expires_at", 0))
        if expires_at - TOKEN_EXPIRY_SAFETY_SECONDS <= int(time.time()):
            return ""

        if cache.get("api_key") != self.credentials.api_key:
            return ""

        return str(cache.get("access_token", ""))

    def _save_cached_token(self, token: str, expires_at: int) -> None:
        payload = {
            "api_key": self.credentials.api_key,
            "access_token": token,
            "expires_at": expires_at,
        }
        self.cache_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _normalize_line(text: str) -> str:
        return "".join(text.strip().split())
