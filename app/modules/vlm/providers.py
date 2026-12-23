"""Module 5a: vision-model clients. Each returns a parsed JSON object for (images, prompt, schema)."""
from __future__ import annotations

import base64
import io
import json
import logging
import random
import re
import threading
import time

import httpx
from PIL import Image, ImageOps

from ...config import Settings

log = logging.getLogger(__name__)


class VLMError(RuntimeError):
    pass


class RateLimiter:
    def __init__(self, per_minute: float):
        self.interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self):
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.interval
        if delay:
            time.sleep(delay)


def encode_image(path: str, max_px: int, centre_crop: float | None = None) -> bytes:
    """JPEG copy for the model (the stored originals are never touched)."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if centre_crop:
            w, h = im.size
            dx, dy = int(w * (1 - centre_crop) / 2), int(h * (1 - centre_crop) / 2)
            im = im.crop((dx, dy, w - dx, h - dy))
        im = im.convert("RGB")
        im.thumbnail((max_px, max_px), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def parse_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise VLMError(f"model returned no JSON object: {text[:200]!r}")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as exc:
        raise VLMError(f"model returned invalid JSON: {exc}") from exc


class VLMClient:
    name = "base"
    model = ""

    def __init__(self, settings: Settings):
        self.s = settings
        self.limiter = RateLimiter(settings.vlm_requests_per_minute)

    def complete(self, images: list[tuple[str, bytes]], system: str, prompt: str, schema: dict) -> dict:
        self.limiter.wait()
        return self._complete(images, system, prompt, schema)

    def _complete(self, images, system, prompt, schema) -> dict:
        raise NotImplementedError

    def health(self) -> tuple[bool, str]:
        return True, "not checked"

    def classify_view(self, path: str) -> tuple[str, float] | None:
        schema = {"type": "object", "additionalProperties": False, "required": ["view", "confidence"],
                  "properties": {"view": {"type": "string", "enum": ["front", "close", "top", "unknown"]},
                                 "confidence": {"type": "number"}}}
        data = self.complete(
            [("photo", encode_image(path, 1024))], "You classify photos of electric distribution poles.",
            "front = the whole pole seen from the side. close = zoomed on the pole-top equipment. "
            "top = looking straight down. Answer unknown if unsure. Reply as JSON with view and confidence 0-1.",
            schema)
        view = data.get("view")
        return (view, float(data.get("confidence") or 0)) if view in ("front", "close", "top") else None

    def _post_with_retry(self, url: str, body: dict, headers: dict | None = None) -> dict:
        last = ""
        for attempt in range(self.s.vlm_max_retries + 1):
            try:
                r = httpx.post(url, json=body, headers=headers,
                               timeout=httpx.Timeout(self.s.vlm_timeout_s, connect=10.0))
                if r.status_code < 400:
                    return r.json()
                last = f"HTTP {r.status_code}: {r.text[:300]}"
                if r.status_code not in (408, 409, 429) and r.status_code < 500:
                    break
                retry_after = r.headers.get("retry-after", "")
                wait = float(retry_after) if retry_after.isdigit() else None
            except httpx.HTTPError as exc:
                last, wait = f"{type(exc).__name__}: {exc}", None
            if attempt < self.s.vlm_max_retries:
                time.sleep(wait if wait is not None else min(60, 2 ** attempt) + random.random())
        raise VLMError(f"request to {url} failed - {last}")


class OllamaClient(VLMClient):
    """Self-hosted Qwen-VL etc. via Ollama's /api/generate."""
    name = "ollama"

    def __init__(self, settings):
        super().__init__(settings)
        self.model = settings.ollama_model
        self.url = settings.ollama_url.rstrip("/")

    def health(self):
        try:
            tags = httpx.get(f"{self.url}/api/tags", timeout=8).json()
        except (httpx.HTTPError, ValueError) as exc:
            return False, f"Ollama not reachable at {self.url} ({type(exc).__name__}). Check network/VPN."
        names = [m["name"] for m in tags.get("models", [])]
        if self.model not in names:
            return False, f"Model {self.model} not on the server. Available: {', '.join(names) or 'none'}"
        return True, f"{self.url} serving {self.model}"

    def _complete(self, images, system, prompt, schema):
        labels = " ".join(f"Image {n} is the {label}." for n, (label, _) in enumerate(images, 1))
        body = {"model": self.model, "system": system, "prompt": f"{labels}\n\n{prompt}",
                "images": [base64.b64encode(data).decode() for _, data in images],
                "format": schema, "stream": False, "think": False,
                "options": {"temperature": 0, "num_ctx": self.s.ollama_num_ctx}}
        data = self._post_with_retry(f"{self.url}/api/generate", body)
        if data.get("done_reason") == "length":
            raise VLMError("answer truncated: increase OLLAMA_NUM_CTX or lower VLM_ATTRIBUTES_PER_CALL")
        return parse_json(data.get("response", ""))


class AnthropicClient(VLMClient):
    name = "anthropic"

    def __init__(self, settings):
        super().__init__(settings)
        import anthropic
        self.model = settings.anthropic_model
        # The SDK itself retries 429/5xx with backoff and honours retry-after.
        self.client = anthropic.Anthropic(max_retries=settings.vlm_max_retries, timeout=settings.vlm_timeout_s)
        self.usage = {"input": 0, "output": 0}
        self._usage_lock = threading.Lock()

    def health(self):
        try:
            self.client.models.retrieve(self.model)
        except TypeError:  # what the SDK raises when it finds no credentials
            return False, ("No Claude credentials. Add ANTHROPIC_API_KEY=... to the .env file, "
                           "or sign in with `ant auth login`.")
        except Exception as exc:
            return False, f"Anthropic API not usable: {type(exc).__name__}: {exc}"
        return True, f"Anthropic API, model {self.model}"

    def _complete(self, images, system, prompt, schema):
        import anthropic
        content: list[dict] = []
        for label, data in images:
            content.append({"type": "text", "text": f"{label}:"})
            content.append({"type": "image", "source": {
                "type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(data).decode()}})
        content.append({"type": "text", "text": prompt})
        # Haiku has no server-side refusal fallback; a refusal there is reported like any unusable answer.
        fallback = {} if "haiku" in self.model else {"betas": ["server-side-fallback-2026-07-01"],
                                                      "fallbacks": "default"}
        try:
            with self.client.beta.messages.stream(
                    model=self.model, max_tokens=32000, system=system,
                    messages=[{"role": "user", "content": content}],
                    output_config={"effort": self.s.anthropic_effort,
                                   "format": {"type": "json_schema", "schema": schema}},
                    **fallback) as stream:
                response = stream.get_final_message()
        except (anthropic.APIError, ValueError) as exc:
            raise VLMError(f"Anthropic request failed: {exc}") from exc
        with self._usage_lock:  # billed even when the answer turns out unusable
            u = getattr(response, "usage", None)
            if u:
                self.usage["input"] += (u.input_tokens + (u.cache_creation_input_tokens or 0)
                                    + (u.cache_read_input_tokens or 0))
                self.usage["output"] += u.output_tokens
        if response.stop_reason not in ("end_turn", "stop_sequence"):
            raise VLMError(f"Anthropic response not usable (stop_reason={response.stop_reason})")
        return parse_json("".join(b.text for b in response.content if b.type == "text"))


class OpenAICompatibleClient(VLMClient):
    """OpenAI, Gemini's OpenAI endpoint, vLLM, etc."""
    name = "openai"

    def __init__(self, settings):
        super().__init__(settings)
        self.model = settings.openai_model
        self.url = settings.openai_base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {settings.openai_api_key}"} if settings.openai_api_key else {}

    def health(self):
        if "api.openai.com" in self.url and not self.headers:
            return False, "OPENAI_API_KEY is not set"
        return True, f"{self.url}, model {self.model} (not pinged)"

    def _complete(self, images, system, prompt, schema):
        content: list[dict] = []
        for label, data in images:
            content.append({"type": "text", "text": f"{label}:"})
            content.append({"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(data).decode()}})
        content.append({"type": "text", "text": prompt})
        body = {"model": self.model, "messages": [{"role": "system", "content": system},
                                                  {"role": "user", "content": content}],
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": "answer", "strict": True, "schema": schema}}}
        data = self._post_with_retry(f"{self.url}/chat/completions", body, self.headers)
        choice = data["choices"][0]
        if choice.get("finish_reason") not in (None, "stop"):
            raise VLMError(f"response not usable (finish_reason={choice.get('finish_reason')})")
        return parse_json(choice["message"].get("content") or "")


def make_client(settings: Settings) -> VLMClient | None:
    classes = {"ollama": OllamaClient, "anthropic": AnthropicClient, "openai": OpenAICompatibleClient}
    if settings.vlm_provider == "none":
        return None
    if settings.vlm_provider not in classes:
        raise ValueError(f"Unknown VLM_PROVIDER '{settings.vlm_provider}'")
    return classes[settings.vlm_provider](settings)
