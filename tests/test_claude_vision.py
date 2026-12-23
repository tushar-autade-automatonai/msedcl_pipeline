"""The Claude client against a simulated API: request shape, answer parsing and token count. No network."""
import io
import json

import anthropic
import httpx2 as httpx  # the HTTP library the current Anthropic SDK is built on
from PIL import Image

from app.config import Settings
from app.modules.vlm.extractor import response_schema
from app.modules.vlm.providers import AnthropicClient


def sse(answer: str) -> bytes:
    events = [
        {"type": "message_start", "message": {"id": "msg_1", "type": "message", "role": "assistant",
         "model": "claude-opus-5-6", "content": [], "stop_reason": None, "stop_sequence": None,
         "usage": {"input_tokens": 1200, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": answer}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
         "usage": {"output_tokens": 80}},
        {"type": "message_stop"}]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def test_claude_request_and_answer():
    seen = []
    answer = {"same_pole": True, "attributes": []}

    def handle(request):
        seen.append((dict(request.headers), json.loads(request.content)))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse(json.dumps(answer)))

    client = AnthropicClient(Settings())
    client.client = anthropic.Anthropic(api_key="test-key",
                                        http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    jpeg = io.BytesIO()
    Image.new("RGB", (64, 64)).save(jpeg, "JPEG")
    out = client.complete([("Front view", jpeg.getvalue())], "system", "prompt", response_schema(["insulator_type"]))
    assert out == answer and client.usage == {"input": 1200, "output": 80}
    headers, body = seen[0]
    assert body["model"] == client.model and body["fallbacks"] == "default" and body["stream"]
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert [b["type"] for b in body["messages"][0]["content"]] == ["text", "image", "text"]
    assert "server-side-fallback-2026-07-01" in headers["anthropic-beta"]


def test_haiku_is_sent_without_fallbacks():
    seen = []

    def handle(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse('{"ok": true}'))

    settings = Settings()
    settings.anthropic_model = "claude-haiku-5-5"
    client = AnthropicClient(settings)
    client.client = anthropic.Anthropic(api_key="test-key",
                                        http_client=httpx.Client(transport=httpx.MockTransport(handle)))
    client.complete([], "system", "prompt", {"type": "object"})
    assert seen[0]["model"] == "claude-haiku-5-5" and "fallbacks" not in seen[0]
