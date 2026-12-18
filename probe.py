import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from datetime import datetime
import httpx

from .types import ModelCapability, ModelCapabilityRecord

logger = logging.getLogger(__name__)


@dataclass
class ProbeResult:
    model_id: str
    endpoint: str
    capability: ModelCapability
    details: Dict[str, Any]
    latency_ms: float
    success: bool


class CapabilityProbe:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self._cache: Dict[str, ModelCapabilityRecord] = {}
        self._cache_ttl = 3600

    async def probe_model(
        self,
        model_id: str,
        endpoint: str,
        api_key: Optional[str] = None,
        timeout: float = 30.0
    ) -> ProbeResult:
        start_time = time.time()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        probe_payload = {
            "model": model_id,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a test assistant. When asked to call a function, you MUST respond with a valid JSON function call in the format: {\"name\": \"function_name\", \"arguments\": {\"arg1\": \"value1\"}}"
                },
                {
                    "role": "user",
                    "content": "Call the function test_function with argument test_arg set to 'hello world'"
                }
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "test_function",
                        "description": "Test function for capability probing",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "test_arg": {"type": "string"}
                            },
                            "required": ["test_arg"]
                        }
                    }
                }
            ],
            "tool_choice": "required",
            "max_tokens": 100,
            "temperature": 0.0
        }

        try:
            response = await asyncio.wait_for(
                self.client.post(
                    f"{endpoint}/v1/chat/completions",
                    json=probe_payload,
                    headers=headers,
                    timeout=timeout
                ),
                timeout=timeout
            )
            latency_ms = (time.time() - start_time) * 1000

            if response.status_code != 200:
                return ProbeResult(
                    model_id=model_id,
                    endpoint=endpoint,
                    capability=ModelCapability.UNSUPPORTED,
                    details={"error": f"HTTP {response.status_code}", "body": response.text},
                    latency_ms=latency_ms,
                    success=False
                )

            data = response.json()
            message = data.get("choices", [{}])[0].get("message", {})
            content = message.get("content", "")
            tool_calls = message.get("tool_calls", [])
            reasoning_content = message.get("reasoning_content", "")

            capability, details = self._analyze_response(content, tool_calls, reasoning_content)

            return ProbeResult(
                model_id=model_id,
                endpoint=endpoint,
                capability=capability,
                details=details,
                latency_ms=latency_ms,
                success=True
            )

        except asyncio.TimeoutError:
            return ProbeResult(
                model_id=model_id,
                endpoint=endpoint,
                capability=ModelCapability.UNSUPPORTED,
                details={"error": "timeout"},
                latency_ms=(time.time() - start_time) * 1000,
                success=False
            )
        except Exception as e:
            logger.error(f"Probe failed for {model_id} at {endpoint}: {e}")
            return ProbeResult(
                model_id=model_id,
                endpoint=endpoint,
                capability=ModelCapability.UNSUPPORTED,
                details={"error": str(e)},
                latency_ms=(time.time() - start_time) * 1000,
                success=False
            )

    def _analyze_response(
        self,
        content: str,
        tool_calls: List[Dict],
        reasoning_content: str = ""
    ) -> tuple[ModelCapability, Dict[str, Any]]:
        details = {
            "raw_content": content[:500],
            "tool_calls_count": len(tool_calls),
            "tool_calls": tool_calls,
            "reasoning_content": reasoning_content[:500] if reasoning_content else None
        }

        if tool_calls:
            valid_calls = 0
            for tc in tool_calls:
                if self._is_valid_tool_call(tc):
                    valid_calls += 1
            details["valid_tool_calls"] = valid_calls
            if valid_calls > 0:
                return ModelCapability.NATIVE, details

        extract_source = content if content else reasoning_content
        if extract_source:
            parsed = self._try_parse_text_tool_call(extract_source)
            if parsed:
                details["parsed_text_call"] = parsed
                details["parsed_from_reasoning"] = bool(reasoning_content) and not content
                return ModelCapability.TEXT_FALLBACK, details

            return ModelCapability.TEXT_ONLY, details

        return ModelCapability.UNSUPPORTED, details

    def _is_valid_tool_call(self, tool_call: Dict) -> bool:
        try:
            if not isinstance(tool_call, dict):
                return False
            if "function" not in tool_call:
                return False
            func = tool_call["function"]
            if not isinstance(func, dict):
                return False
            if "name" not in func:
                return False
            if "arguments" not in func:
                return False
            args = func["arguments"]
            if isinstance(args, str):
                json.loads(args)
            elif not isinstance(args, dict):
                return False
            return True
        except Exception:
            return False

    def _try_parse_text_tool_call(self, content: str) -> Optional[Dict]:
        import re

        patterns = [
            r'\{[^}]*"name"\s*:\s*"([^"]+)"[^}]*"arguments"\s*:\s*(\{[^}]+\})[^}]*\}',
            r'(\w+)\s*\(([^)]*)\)',
            r'```(?:json)?\s*(\{.*?\})\s*```',
        ]

        for pattern in patterns:
            matches = re.findall(pattern, content, re.DOTALL)
            for match in matches:
                try:
                    if isinstance(match, tuple):
                        if len(match) == 2:
                            name, args_str = match
                            args = json.loads(args_str)
                            return {"name": name, "arguments": args}
                    else:
                        data = json.loads(match)
                        if "name" in data and "arguments" in data:
                            return data
                except Exception:
                    continue

        return None

    async def get_or_probe(
        self,
        model_id: str,
        endpoint: str,
        api_key: Optional[str] = None,
        force_refresh: bool = False
    ) -> ModelCapabilityRecord:
        cache_key = f"{model_id}@{endpoint}"
        now = datetime.now()

        if not force_refresh and cache_key in self._cache:
            record = self._cache[cache_key]
            if (now - record.last_verified).total_seconds() < self._cache_ttl:
                return record

        result = await self.probe_model(model_id, endpoint, api_key)

        record = ModelCapabilityRecord(
            model_id=model_id,
            endpoint=endpoint,
            capability=result.capability,
            probe_timestamp=now,
            probe_details=result.details,
            last_verified=now
        )
        self._cache[cache_key] = record
        return record


_probe_instance = None

def get_probe() -> CapabilityProbe:
    global _probe_instance
    if _probe_instance is None:
        import httpx
        _probe_instance = CapabilityProbe(httpx.AsyncClient())
    return _probe_instance