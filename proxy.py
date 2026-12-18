import asyncio
import json
import logging
import os
import signal
import sys
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .capability import CapabilityProbe, get_probe
from .models.registry import get_registry, ModelRegistry, ModelStatus
from .repair.parser import parse_and_repair, TextFallbackParser, ArgumentRepair
from .tools.definitions import get_tool_definitions, to_openai_format

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ChatMessage(BaseModel):
    role: str
    content: Optional[str] = None
    tool_calls: Optional[List[Dict]] = None
    tool_call_id: Optional[str] = None
    name: Optional[str] = None


class ChatCompletionRequest(BaseModel):
    model: str
    messages: List[ChatMessage]
    tools: Optional[List[Dict]] = None
    tool_choice: Optional[Any] = None
    temperature: Optional[float] = 0.7
    max_tokens: Optional[int] = 16384
    stream: Optional[bool] = False


class ChatCompletionResponse(BaseModel):
    id: str
    object: str = "chat.completion"
    created: int
    model: str
    choices: List[Dict]
    usage: Dict[str, int]


class ToolCallGuard:
    """Abort on invalid/unbound tool calls or identical retries. Terminal for the turn."""
    def __init__(self, tool_schemas: Dict[str, Dict], max_invalid: int = 2, max_identical: int = 3):
        self.tool_schemas = tool_schemas
        self.max_invalid = max_invalid
        self.max_identical = max_identical
        self.invalid_count = 0
        self.identical_count = 0
        self.last_call_sig: Optional[str] = None

    def _sig(self, name: str, args: Dict[str, Any]) -> str:
        return json.dumps({"name": name, "args": args}, sort_keys=True, default=str)

    def check(self, name: str, args: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """Return (ok, error_message). If not ok, caller must NOT re-prompt as new task."""
        # Unbound tool
        if name not in self.tool_schemas:
            self.invalid_count += 1
            msg = (f"Tool '{name}' is not available. Available tools: {sorted(self.tool_schemas.keys())}. "
                   f"Respond in plain text without tool calls.")
            if self.invalid_count >= self.max_invalid:
                return False, f"ABORT: {msg} (invalid_calls={self.invalid_count})"
            return False, msg

        # Schema validation: required params
        schema = self.tool_schemas.get(name, {})
        required = schema.get("required", [])
        missing = [p for p in required if p not in args]
        if missing:
            self.invalid_count += 1
            msg = (f"Tool '{name}' call missing required param(s): {missing}. "
                   f"Respond in plain text without tool calls.")
            if self.invalid_count >= self.max_invalid:
                return False, f"ABORT: {msg} (invalid_calls={self.invalid_count})"
            return False, msg

        # Identical call
        sig = self._sig(name, args)
        if sig == self.last_call_sig:
            self.identical_count += 1
            msg = (f"You just called {name} with the same args; same result. Don't retry.")
            if self.identical_count >= self.max_identical:
                return False, f"ABORT: {msg} (identical_calls={self.identical_count})"
            return False, msg

        # Accepted
        self.last_call_sig = sig
        self.invalid_count = 0
        self.identical_count = 0
        return True, None


class ProxyServer:
    def __init__(self, registry: ModelRegistry):
        self.registry = registry
        self.client = httpx.AsyncClient(timeout=120.0)
        self.probe = CapabilityProbe(self.client)
        self.parser = TextFallbackParser()
        self.repairer = ArgumentRepair()
        self.tool_schemas = {t.name: self._tool_to_schema(t) for t in get_tool_definitions()}
        self.guard = ToolCallGuard(self.tool_schemas)

    def _tool_to_schema(self, tool) -> Dict:
        return {
            "type": "object",
            "properties": {p.name: {"type": p.type, "description": p.description} for p in tool.parameters},
            "required": [p.name for p in tool.parameters if p.required]
        }

    async def startup(self):
        if self.registry.capability_config.probe_on_startup:
            await self.probe_all_models()

    async def shutdown(self):
        await self.client.aclose()

    async def probe_all_models(self):
        for model_id, model in self.registry.models.items():
            try:
                api_key = os.environ.get(model.api_key_env) if model.api_key_env else None
                result = await self.probe.probe_model(model.id, model.endpoint, api_key)
                self.registry.update_model_status(
                    model_id,
                    ModelStatus.HEALTHY if result.success else ModelStatus.UNAVAILABLE,
                    result.latency_ms if result.success else None
                )
                logger.info(f"Probed {model_id}: {result.capability.value} ({result.latency_ms:.0f}ms)")
            except Exception as e:
                logger.error(f"Probe failed for {model_id}: {e}")
                self.registry.update_model_status(model_id, ModelStatus.UNAVAILABLE)

    async def handle_chat_completion(self, request: ChatCompletionRequest) -> ChatCompletionResponse:
        model_config = self.registry.get_model(request.model)
        if not model_config:
            model_config = self.registry.get_default_model()
            if not model_config:
                raise HTTPException(404, "No models available")

        api_key = os.environ.get(model_config.api_key_env) if model_config.api_key_env else None

        if request.tools:
            tool_choice = request.tool_choice or "auto"
            if tool_choice == "required" or tool_choice == "any":
                request.messages = self._inject_tool_prompt(request.messages, request.tools)

        payload = {
            "model": request.model,
            "messages": [m.model_dump(exclude_none=True) for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }

        if model_config.thinking.get("enabled") or model_config.thinking.get("type"):
            payload["thinking"] = {
                "type": model_config.thinking.get("type", "enabled")
            }

        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = request.tool_choice or "auto"

        for attempt in range(self.registry.proxy_config.max_retries):
            try:
                response = await self.client.post(
                    f"{model_config.endpoint}/v1/chat/completions",
                    json=payload,
                    headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                    timeout=self.registry.proxy_config.request_timeout
                )

                if response.status_code == 200:
                    data = response.json()
                    return self._process_response(data, model_config, request.tools)
                else:
                    logger.warning(f"Model {request.model} returned {response.status_code}: {response.text}")

            except Exception as e:
                logger.error(f"Attempt {attempt + 1} failed for {request.model}: {e}")
                if attempt < self.registry.proxy_config.max_retries - 1:
                    await asyncio.sleep(self.registry.proxy_config.retry_backoff * (attempt + 1))

        fallback = self.registry.get_fallback_model()
        if fallback and fallback.id != request.model:
            logger.info(f"Falling back to {fallback.id}")
            return await self.handle_chat_completion(request.model_copy(update={"model": fallback.id}))

        raise HTTPException(503, "All models unavailable")

    def _inject_tool_prompt(self, messages: List[ChatMessage], tools: List[Dict]) -> List[ChatMessage]:
        tool_desc = "\n".join([
            f"- {t['function']['name']}: {t['function']['description']}"
            for t in tools
        ])
        system_msg = ChatMessage(
            role="system",
            content=f"You have access to these tools:\n{tool_desc}\n\nWhen you need to use a tool, respond with a JSON object: {{\"name\": \"tool_name\", \"arguments\": {{...}}}}"
        )
        return [system_msg] + messages

    def _process_response(
        self,
        data: Dict,
        model_config,
        tools: Optional[List[Dict]] = None
    ) -> ChatCompletionResponse:
        choice = data.get("choices", [{}])[0]
        message = choice.get("message", {})
        content = message.get("content", "")
        tool_calls = message.get("tool_calls", [])

        if not tool_calls:
            extract_source = content if content else message.get("reasoning_content", "")
            if extract_source and tools:
                parsed_calls = parse_and_repair(extract_source, self.tool_schemas)
                if parsed_calls:
                    accepted = []
                    for i, (name, args, conf) in enumerate(parsed_calls):
                        if conf < self.registry.capability_config.min_confidence_text_fallback:
                            continue
                        ok, err = self.guard.check(name, args)
                        if not ok:
                            # Terminal for the turn: do NOT re-prompt as a new task.
                            # Inject guard message as assistant-visible content and stop.
                            logger.warning(f"Tool-call guard blocked: {err}")
                            return ChatCompletionResponse(
                                id=data.get("id", "chatcmpl-proxy"),
                                created=int(data.get("created", 0)),
                                model=data.get("model", model_config.id),
                                choices=[{
                                    "index": 0,
                                    "message": {
                                        "role": "assistant",
                                        "content": err,
                                        "tool_calls": None
                                    },
                                    "finish_reason": "stop"
                                }],
                                usage=data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
                            )
                        accepted.append({
                            "id": f"call_{i}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)}
                        })
                    tool_calls = accepted
                    if tool_calls:
                        logger.info(f"Recovered {len(tool_calls)} tool calls from text fallback (reasoning={bool(message.get('reasoning_content'))})")
                else:
                    # Forward unchanged - no tool calls parsed, pass original content through
                    logger.debug("No tool calls parsed from text fallback, forwarding original response")

        return ChatCompletionResponse(
            id=data.get("id", "chatcmpl-proxy"),
            created=int(data.get("created", 0)),
            model=data.get("model", model_config.id),
            choices=[{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content if not tool_calls else None,
                    "tool_calls": tool_calls if tool_calls else None
                },
                "finish_choice": "tool_calls" if tool_calls else "stop"
            }],
            usage=data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
        )

    async def handle_streaming(self, request: ChatCompletionRequest) -> AsyncGenerator[str, None]:
        model_config = self.registry.get_model(request.model) or self.registry.get_default_model()
        if not model_config:
            yield f"data: {json.dumps({'error': 'No models available'})}\n\n"
            return

        api_key = os.environ.get(model_config.api_key_env) if model_config.api_key_env else None

        payload = {
            "model": request.model,
            "messages": [m.model_dump(exclude_none=True) for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": True
        }

        if model_config.thinking.get("enabled") or model_config.thinking.get("type"):
            payload["thinking"] = {
                "type": model_config.thinking.get("type", "enabled")
            }

        if request.tools:
            payload["tools"] = request.tools
            payload["tool_choice"] = request.tool_choice or "auto"

        try:
            async with self.client.stream(
                "POST",
                f"{model_config.endpoint}/v1/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                timeout=self.registry.proxy_config.request_timeout
            ) as response:
                async for line in response.aiter_lines():
                    if line.startswith("data: "):
                        yield line + "\n"
        except Exception as e:
            logger.error(f"Streaming error: {e}")
            yield f"data: {json.dumps({'error': str(e)})}\n\n"


@asynccontextmanager
async def lifespan(app: FastAPI):
    registry = get_registry()
    proxy = ProxyServer(registry)
    await proxy.startup()
    app.state.proxy = proxy
    yield
    await proxy.shutdown()


app = FastAPI(title="FaultLine Model Proxy", lifespan=lifespan)


@app.get("/health")
async def health():
    registry = get_registry()
    return {
        "status": "healthy",
        "models": registry.list_models(),
        "proxy": {"enabled": registry.proxy_config.enabled}
    }


@app.get("/models")
async def list_models():
    registry = get_registry()
    return {"models": registry.list_models()}


@app.post("/v1/chat/completions")
async def chat_completions(request: ChatCompletionRequest, raw_request: Request):
    proxy: ProxyServer = raw_request.app.state.proxy

    if request.stream:
        return StreamingResponse(
            proxy.handle_streaming(request),
            media_type="text/event-stream"
        )

    return await proxy.handle_chat_completion(request)


@app.post("/v1/capability/probe")
async def probe_model(model_id: str, raw_request: Request):
    proxy: ProxyServer = raw_request.app.state.proxy
    registry = get_registry()

    model = registry.get_model(model_id)
    if not model:
        raise HTTPException(404, f"Model {model_id} not found")

    api_key = os.environ.get(model.api_key_env) if model.api_key_env else None
    result = await proxy.probe.probe_model(model_id, model.endpoint, api_key)

    registry.update_model_status(model_id, ModelStatus.HEALTHY if result.success else ModelStatus.UNAVAILABLE, result.latency_ms)

    # Store probe result in model config for auditing
    if model_id in registry.models:
        registry.models[model_id].capability_class = result.capability.value
        registry.models[model_id].probe_result = result.details
        # Infer serving layer from endpoint if not set
        if not registry.models[model_id].serving_layer:
            if "nvidia" in model.endpoint:
                registry.models[model_id].serving_layer = "NIM"
            elif "kairos" in model.endpoint:
                registry.models[model_id].serving_layer = "llama.cpp"
            elif "moonshot" in model.endpoint:
                registry.models[model_id].serving_layer = "Moonshot"
            elif "openai" in model.endpoint:
                registry.models[model_id].serving_layer = "OpenAI"
            elif "anthropic" in model.endpoint:
                registry.models[model_id].serving_layer = "Anthropic"
            elif "generativelanguage" in model.endpoint:
                registry.models[model_id].serving_layer = "Google"

    return {
        "model_id": model_id,
        "capability": result.capability.value,
        "details": result.details,
        "latency_ms": result.latency_ms
    }


def main():
    registry = get_registry()
    config = registry.proxy_config

    uvicorn.run(
        "faultline_proxy.proxy:app",
        host=config.host,
        port=config.port,
        reload=False,
        log_level="info"
    )


if __name__ == "__main__":
    main()