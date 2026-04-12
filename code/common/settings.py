from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_PROVIDER_CONFIG_RELATIVE_PATH = Path("code") / "GPT" / "config" / "providers.toml"


class ProviderSettings(BaseModel):
    project_root: Path
    code_root: Path
    profile_name: str = Field(default="default")
    config_path: Path | None = Field(default=None)
    model: str = Field(default="gpt-5")
    base_url: str = Field(default="http://127.0.0.1:8317/v1")
    api_key: str
    request_timeout_seconds: float = Field(default=90.0)
    fixed_attempt_timeout_seconds: float | None = Field(default=None)
    reasoning_effort: str = Field(default="high")
    max_output_tokens: int = Field(default=1800)
    disable_response_storage: bool = Field(default=True)
    user_agent: str = Field(default="pdf-conversition/0.1")
    api_key_header: str = Field(default="Authorization")
    api_key_prefix: str = Field(default="Bearer")
    send_legacy_api_key_headers: bool = Field(default=False)

    @property
    def responses_url(self) -> str:
        return f"{self.base_url.rstrip('/')}/responses"


def load_settings(profile_name: str | None = None) -> ProviderSettings:
    code_root = Path(__file__).resolve().parents[1]
    project_root = Path(__file__).resolve().parents[2]
    config_path = _resolve_config_path(project_root)
    config_doc = _load_provider_config(config_path)
    active_profile = (
        (profile_name or "").strip()
        or os.getenv("PDFC_PROVIDER_PROFILE", "").strip()
        or str(config_doc.get("active_profile", "")).strip()
        or "default"
    )
    profile_data = _resolve_profile(config_doc, active_profile)

    api_key = _resolve_api_key(profile_data)
    if not api_key:
        raise RuntimeError(
            f"Missing API key for provider profile '{active_profile}'. "
            f"Configure {config_path} or set PDFC_API_KEY / OPENAI_API_KEY."
        )

    return ProviderSettings(
        project_root=project_root,
        code_root=code_root,
        profile_name=active_profile,
        config_path=config_path if config_path.exists() else None,
        model=_resolve_value(os.getenv("PDFC_MODEL"), profile_data.get("model"), "gpt-5"),
        base_url=_resolve_value(os.getenv("PDFC_BASE_URL"), profile_data.get("base_url"), "http://127.0.0.1:8317/v1"),
        api_key=api_key,
        request_timeout_seconds=_coerce_float(
            _resolve_value(os.getenv("PDFC_TIMEOUT_SECONDS"), profile_data.get("request_timeout_seconds"), 90.0)
        ),
        reasoning_effort=_resolve_value(os.getenv("PDFC_REASONING_EFFORT"), profile_data.get("reasoning_effort"), "high"),
        max_output_tokens=_coerce_int(
            _resolve_value(os.getenv("PDFC_MAX_OUTPUT_TOKENS"), profile_data.get("max_output_tokens"), 1800)
        ),
        disable_response_storage=_coerce_bool(
            _resolve_value(os.getenv("PDFC_DISABLE_RESPONSE_STORAGE"), profile_data.get("disable_response_storage"), True)
        ),
        user_agent=_resolve_value(os.getenv("PDFC_USER_AGENT"), profile_data.get("user_agent"), "pdf-conversition/0.1"),
        api_key_header=_resolve_value(os.getenv("PDFC_API_KEY_HEADER"), profile_data.get("api_key_header"), "Authorization"),
        api_key_prefix=_resolve_value(os.getenv("PDFC_API_KEY_PREFIX"), profile_data.get("api_key_prefix"), "Bearer"),
        send_legacy_api_key_headers=_coerce_bool(
            _resolve_value(
                os.getenv("PDFC_SEND_LEGACY_API_KEY_HEADERS"),
                profile_data.get("send_legacy_api_key_headers"),
                False,
            )
        ),
    )


def _resolve_config_path(project_root: Path) -> Path:
    env_path = os.getenv("PDFC_PROVIDER_CONFIG", "").strip()
    if env_path:
        return Path(env_path).expanduser()
    return project_root / DEFAULT_PROVIDER_CONFIG_RELATIVE_PATH


def _load_provider_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        return {}
    with config_path.open("rb") as handle:
        loaded = tomllib.load(handle)
    return dict(loaded)


def _resolve_profile(config_doc: dict[str, Any], profile_name: str) -> dict[str, Any]:
    profiles = config_doc.get("profiles", {})
    if not profiles:
        return {}
    if profile_name not in profiles:
        raise RuntimeError(f"Provider profile '{profile_name}' was not found in provider config.")
    profile = profiles[profile_name]
    if not isinstance(profile, dict):
        raise RuntimeError(f"Provider profile '{profile_name}' is malformed.")
    return dict(profile)


def _resolve_api_key(profile_data: dict[str, Any]) -> str:
    explicit_key = os.getenv("PDFC_API_KEY", "").strip()
    if explicit_key:
        return explicit_key

    direct_key = str(profile_data.get("api_key", "")).strip()
    if direct_key:
        return direct_key

    api_key_env = str(profile_data.get("api_key_env", "")).strip()
    if api_key_env:
        env_value = os.getenv(api_key_env, "").strip()
        if env_value:
            return env_value

    return os.getenv("OPENAI_API_KEY", "").strip()


def _resolve_value(env_value: str | None, profile_value: Any, default: Any) -> Any:
    if env_value not in (None, ""):
        return env_value
    if profile_value is not None:
        return profile_value
    return default


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _coerce_float(value: Any) -> float:
    return float(value)


def _coerce_int(value: Any) -> int:
    return int(value)
