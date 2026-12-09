from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal, Optional, TypeVar

from dotenv import load_dotenv

from obs_r1.prompts import SYSTEM_PROMPT, build_user_prompt
from obs_r1.schemas import PhieuExtractionRaw, R1PageResult
from obs_r1.validator import validate_and_triage

load_dotenv()
logger = logging.getLogger(__name__)

ProviderName = Literal["gemini", "openai"]
T = TypeVar("T")

_PERMANENT_HTTP_CODES = (400, 401, 403, 404)


def _detect_mime_type(file_path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(file_path))
    if mime:
        return mime
    suffix = file_path.suffix.lower()
    mapping = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".pdf": "application/pdf",
    }
    if suffix in mapping:
        return mapping[suffix]
    raise ValueError(f"Unsupported file type: {file_path.suffix}")


def _is_permanent_error(exc: Exception) -> bool:
    if isinstance(exc, (ValueError, FileNotFoundError, RuntimeError)):
        # Note: RuntimeError is used for missing API key / empty response; don't retry missing key
        if "not set" in str(exc):
            return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status_code, int) and status_code in _PERMANENT_HTTP_CODES:
        return True
    msg = str(exc)
    for code in _PERMANENT_HTTP_CODES:
        if f"{code} " in msg or f"'code': {code}" in msg:
            return True
    return False


class PhieuVLMExtractor:
    """Provider-agnostic Vision LLM extractor for FreshMart+ Phiếu Nhập Kho."""

    def __init__(
        self,
        provider: ProviderName | None = None,
        model: str | None = None,
        extraction_confidence_threshold: float | None = None,
        seal_confidence_threshold: float | None = None,
        timeout_seconds: float | None = None,
        max_retries: int | None = None,
        retry_base_delay: float = 1.5,
    ) -> None:
        self.provider: ProviderName = provider or os.getenv("VLM_PROVIDER", "gemini").lower()  # type: ignore[assignment]
        if self.provider not in ("gemini", "openai"):
            raise ValueError(f"Unsupported VLM_PROVIDER: {self.provider!r}. Use 'gemini' or 'openai'.")

        if model:
            self.model = model
        elif self.provider == "gemini":
            self.model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        else:
            self.model = os.getenv("OPENAI_MODEL", "gpt-4o")

        self.extraction_confidence_threshold = (
            extraction_confidence_threshold
            if extraction_confidence_threshold is not None
            else float(os.getenv("EXTRACTION_CONFIDENCE_THRESHOLD", "0.80"))
        )
        self.seal_confidence_threshold = (
            seal_confidence_threshold
            if seal_confidence_threshold is not None
            else float(os.getenv("SEAL_CONFIDENCE_THRESHOLD", "0.80"))
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("VLM_TIMEOUT_SECONDS", "45.0"))
        )
        self.max_retries = (
            max_retries
            if max_retries is not None
            else int(os.getenv("VLM_MAX_RETRIES", "3"))
        )
        self.retry_base_delay = retry_base_delay

    def _call_with_retry(self, fn: Callable[[], T]) -> T:
        attempts = max(1, self.max_retries)
        last_exc: Optional[Exception] = None
        for attempt in range(attempts):
            try:
                return fn()
            except Exception as exc:
                last_exc = exc
                if _is_permanent_error(exc) or attempt >= attempts - 1:
                    raise
                delay = self.retry_base_delay * (2**attempt)
                logger.warning(
                    "VLM call failed (%s: %s); retrying in %.1fs (attempt %d/%d)",
                    type(exc).__name__,
                    exc,
                    delay,
                    attempt + 1,
                    attempts,
                )
                time.sleep(delay)
        assert last_exc is not None
        raise last_exc

    def extract_raw_with_payload(
        self,
        file_path: str | Path,
        zalo_caption: str | None = None,
    ) -> tuple[PhieuExtractionRaw, dict[str, Any]]:
        path = Path(file_path)
        if not path.exists():
            raise FileNotFoundError(f"Input file not found: {path}")

        mime_type = _detect_mime_type(path)
        file_bytes = path.read_bytes()

        if self.provider == "gemini":
            return self._call_with_retry(lambda: self._call_gemini(file_bytes, mime_type, zalo_caption))
        return self._call_with_retry(lambda: self._call_openai(file_bytes, mime_type, zalo_caption))

    def extract_raw(self, file_path: str | Path, zalo_caption: str | None = None) -> PhieuExtractionRaw:
        parsed, _ = self.extract_raw_with_payload(file_path, zalo_caption=zalo_caption)
        return parsed

    def process(
        self,
        file_path: str | Path,
        zalo_caption: str | None = None,
        zalo_message_id: str | None = None,
        received_at: datetime | None = None,
    ) -> R1PageResult:
        """Run VLM extraction (with retry/timeout) followed by deterministic validation."""
        raw, raw_payload = self.extract_raw_with_payload(file_path, zalo_caption=zalo_caption)
        return validate_and_triage(
            raw=raw,
            source_file=str(file_path),
            provider=self.provider,
            model=self.model,
            zalo_caption=zalo_caption,
            zalo_message_id=zalo_message_id,
            received_at=received_at,
            raw_model_response=raw_payload,
            extraction_confidence_threshold=self.extraction_confidence_threshold,
            seal_confidence_threshold=self.seal_confidence_threshold,
        )

    def _call_gemini(
        self,
        file_bytes: bytes,
        mime_type: str,
        zalo_caption: str | None,
    ) -> tuple[PhieuExtractionRaw, dict[str, Any]]:
        from google import genai
        from google.genai import types

        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set in environment.")

        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=int(self.timeout_seconds * 1000)),
        )
        response = client.models.generate_content(
            model=self.model,
            contents=[
                types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                build_user_prompt(zalo_caption),
            ],
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_schema=PhieuExtractionRaw,
                temperature=0.0,
            ),
        )

        if response.parsed is not None and isinstance(response.parsed, PhieuExtractionRaw):
            parsed = response.parsed
        else:
            parsed = PhieuExtractionRaw.model_validate_json(response.text)

        raw_payload: dict[str, Any]
        try:
            raw_payload = json.loads(response.text) if response.text else parsed.model_dump(mode="json")
        except Exception:
            raw_payload = parsed.model_dump(mode="json")

        return parsed, raw_payload

    def _call_openai(
        self,
        file_bytes: bytes,
        mime_type: str,
        zalo_caption: str | None,
    ) -> tuple[PhieuExtractionRaw, dict[str, Any]]:
        from openai import OpenAI

        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set in environment.")

        if mime_type == "application/pdf":
            raise ValueError(
                "OpenAI Vision input expects an image (PNG/JPG/WEBP). "
                "Convert PDF pages to PNG first or use VLM_PROVIDER=gemini for native PDF support."
            )

        b64 = base64.b64encode(file_bytes).decode("ascii")
        client = OpenAI(api_key=api_key, timeout=self.timeout_seconds)
        completion = client.beta.chat.completions.parse(
            model=self.model,
            temperature=0.0,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": build_user_prompt(zalo_caption)},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime_type};base64,{b64}", "detail": "high"},
                        },
                    ],
                },
            ],
            response_format=PhieuExtractionRaw,
        )
        msg = completion.choices[0].message
        parsed = msg.parsed
        if parsed is None:
            raise RuntimeError("OpenAI returned an empty parsed response.")

        raw_payload: dict[str, Any]
        try:
            raw_payload = json.loads(msg.content) if msg.content else parsed.model_dump(mode="json")
        except Exception:
            raw_payload = parsed.model_dump(mode="json")

        return parsed, raw_payload
