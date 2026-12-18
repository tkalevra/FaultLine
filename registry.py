import yaml
import logging
from pathlib import Path
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field
from enum import Enum

from ..capability.types import ModelCapability, ModelCapabilityRecord

logger = logging.getLogger(__name__)


class ModelStatus(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


@dataclass
class ModelConfig:
    id: str
    endpoint: str
    capability: ModelCapability
    context_window: int
    max_output_tokens: int
    temperature_range: List[float]
    thinking: Dict[str, Any] = field(default_factory=dict)
    capability_class: str = ""
    probe_result: Dict[str, Any] = field(default_factory=dict)
    serving_layer: str = ""
    notes: str = ""
    api_key_env: Optional[str] = None
    status: ModelStatus = ModelStatus.UNKNOWN
    last_probe: Optional[str] = None
    probe_latency_ms: Optional[float] = None


@dataclass
class ProxyConfig:
    enabled: bool = True
    port: int = 8081
    host: str = "0.0.0.0"
    request_timeout: float = 120.0
    max_retries: int = 3
    retry_backoff: float = 1.0


@dataclass
class CapabilityDetectionConfig:
    probe_on_startup: bool = True
    probe_interval: int = 3600
    min_confidence_native: float = 0.8
    min_confidence_text_fallback: float = 0.6


class ModelRegistry:
    def __init__(self, config_path: Optional[str] = None):
        import os
        default_path = os.path.join(os.path.dirname(__file__), "..", "config", "models.yaml")
        self.config_path = config_path or os.path.abspath(default_path)
        self.models: Dict[str, ModelConfig] = {}
        self.proxy_config = ProxyConfig()
        self.capability_config = CapabilityDetectionConfig()
        self._default_model: Optional[str] = None
        self._fallback_model: Optional[str] = None
        self._load_config()

    def _load_config(self):
        try:
            with open(self.config_path, 'r') as f:
                config = yaml.safe_load(f)

            for model_data in config.get("models", []):
                model = ModelConfig(
                    id=model_data["id"],
                    endpoint=model_data["endpoint"],
                    capability=ModelCapability(model_data["capability"]),
                    capability_class=model_data.get("capability_class", ""),
                    probe_result=model_data.get("probe_result", {}),
                    serving_layer=model_data.get("serving_layer", ""),
                    context_window=model_data["context_window"],
                    max_output_tokens=model_data["max_output_tokens"],
                    temperature_range=model_data["temperature_range"],
                    thinking=model_data.get("thinking", {}),
                    notes=model_data.get("notes", ""),
                    api_key_env=model_data.get("api_key_env")
                )
                self.models[model.id] = model

            defaults = config.get("defaults", {})
            self._default_model = defaults.get("default_model")
            self._fallback_model = defaults.get("fallback_model")

            proxy_config = config.get("proxy", {})
            self.proxy_config = ProxyConfig(
                enabled=proxy_config.get("enabled", True),
                port=proxy_config.get("port", 8081),
                host=proxy_config.get("host", "0.0.0.0"),
                request_timeout=proxy_config.get("request_timeout", 120.0),
                max_retries=proxy_config.get("max_retries", 3),
                retry_backoff=proxy_config.get("retry_backoff", 1.0)
            )

            cap_config = config.get("capability_detection", {})
            self.capability_config = CapabilityDetectionConfig(
                probe_on_startup=cap_config.get("probe_on_startup", True),
                probe_interval=cap_config.get("probe_interval", 3600),
                min_confidence_native=cap_config.get("min_confidence_native", 0.8),
                min_confidence_text_fallback=cap_config.get("min_confidence_text_fallback", 0.6)
            )

            logger.info(f"Loaded {len(self.models)} models from {self.config_path}")

        except Exception as e:
            logger.error(f"Failed to load model config: {e}")
            raise

    def get_model(self, model_id: str) -> Optional[ModelConfig]:
        return self.models.get(model_id)

    def get_default_model(self) -> Optional[ModelConfig]:
        if self._default_model:
            return self.models.get(self._default_model)
        return next(iter(self.models.values())) if self.models else None

    def get_fallback_model(self) -> Optional[ModelConfig]:
        if self._fallback_model:
            return self.models.get(self._fallback_model)
        return None

    def get_models_by_capability(self, capability: ModelCapability) -> List[ModelConfig]:
        return [m for m in self.models.values() if m.capability == capability]

    def get_native_models(self) -> List[ModelConfig]:
        return self.get_models_by_capability(ModelCapability.NATIVE)

    def get_text_fallback_models(self) -> List[ModelConfig]:
        return self.get_models_by_capability(ModelCapability.TEXT_FALLBACK)

    def update_model_status(self, model_id: str, status: ModelStatus, latency_ms: Optional[float] = None):
        if model_id in self.models:
            self.models[model_id].status = status
            if latency_ms is not None:
                self.models[model_id].probe_latency_ms = latency_ms
            from datetime import datetime
            self.models[model_id].last_probe = datetime.now().isoformat()

    def get_model_for_task(self, require_native: bool = False) -> Optional[ModelConfig]:
        if require_native:
            native_models = self.get_native_models()
            healthy = [m for m in native_models if m.status in (ModelStatus.HEALTHY, ModelStatus.UNKNOWN)]
            if healthy:
                return min(healthy, key=lambda m: m.probe_latency_ms or float('inf'))
            return self.get_default_model()

        all_models = list(self.models.values())
        healthy = [m for m in all_models if m.status in (ModelStatus.HEALTHY, ModelStatus.UNKNOWN)]
        if healthy:
            return min(healthy, key=lambda m: m.probe_latency_ms or float('inf'))
        return self.get_default_model()

    def list_models(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": m.id,
                "endpoint": m.endpoint,
                "capability": m.capability.value,
                "capability_class": m.capability_class,
                "serving_layer": m.serving_layer,
                "context_window": m.context_window,
                "max_output_tokens": m.max_output_tokens,
                "status": m.status.value,
                "last_probe": m.last_probe,
                "probe_latency_ms": m.probe_latency_ms
            }
            for m in self.models.values()
        ]


_registry_instance: Optional[ModelRegistry] = None


def get_registry(config_path: Optional[str] = None) -> ModelRegistry:
    global _registry_instance
    if _registry_instance is None:
        _registry_instance = ModelRegistry(config_path)
    return _registry_instance