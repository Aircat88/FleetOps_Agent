"""Provider-neutral settings and safe WebUI model profile metadata."""

from dataclasses import dataclass
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic import ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from fleetops.llm.types import DEFAULT_CONTEXT_WINDOW_TOKENS


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLEETOPS_LLM_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    adapter: Literal["openai_compatible"] = "openai_compatible"
    provider: str = "openai_compatible"
    model: str
    api_key: SecretStr
    base_url: str
    timeout_seconds: float = Field(default=60.0, gt=0)
    tool_calling: bool
    provider_structured_output: bool = False
    context_window_tokens: int = Field(
        default=DEFAULT_CONTEXT_WINDOW_TOKENS, gt=0
    )
    max_output_tokens: int | None = Field(default=None, gt=0)
    attachments: bool = False
    input_text: bool = False
    input_image: bool = False
    input_pdf: bool = False
    input_audio: bool = False
    provider_file_api: bool = False
    accepted_mime_types: tuple[str, ...] = ()
    attachment_transports: tuple[Literal["media_part", "provider_file", "text_extract"], ...] = ()

    @field_validator("model")
    @classmethod
    def validate_model(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("model must not be empty")
        return value

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("api_key must not be empty")
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("base_url must not be empty")
        return value


@dataclass(frozen=True, slots=True)
class LLMProfile:
    """Browser-safe identity for one server-owned LLM configuration."""

    profile_id: str
    model_id: str
    provider_id: str
    provider_label: str
    label: str
    is_default: bool = False


def load_webui_llm_profiles() -> tuple[tuple[LLMProfile, LLMSettings], ...]:
    """Load the primary profile and the optional configured secondary profile.

    The secondary prefix remains backward compatible with the existing real-model
    evaluation environment while becoming an explicit production profile only for
    the WebUI assembly. Credentials never enter ``LLMProfile``.
    """

    primary = LLMSettings()
    values: list[tuple[LLMProfile, LLMSettings]] = [
        (_profile(primary, is_default=True), primary)
    ]
    try:
        secondary = LLMSettings(_env_prefix="FLEETOPS_SECONDARY_LLM_")
    except ValidationError:
        try:
            secondary = LLMSettings(_env_prefix="FLEETOPS_EVAL_SECONDARY_LLM_")
        except ValidationError:
            secondary = None
    if secondary is not None:
        values.append((_profile(secondary, is_default=False), secondary))
    ids = [item.profile_id for item, _ in values]
    if len(ids) != len(set(ids)):
        raise ValueError("WebUI model profile IDs must be unique")
    return tuple(values)


def _profile(settings: LLMSettings, *, is_default: bool) -> LLMProfile:
    provider = settings.provider.strip() or settings.adapter
    return LLMProfile(
        profile_id=settings.model,
        model_id=settings.model,
        provider_id=provider,
        provider_label=provider.replace("_", " ").strip().title(),
        label=settings.model.split("/")[-1],
        is_default=is_default,
    )
