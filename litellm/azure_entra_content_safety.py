"""Entra ID (Managed Identity) subclasses for LiteLLM's Azure Content Safety guardrails.

Enterprise Azure subscriptions commonly enforce `disableLocalAuth: true` on all
Cognitive Services resources, which rejects `Ocp-Apim-Subscription-Key` headers.
These thin subclasses inherit 100% of LiteLLM's built-in Prompt Shield and Text
Moderation logic (chunking, severity thresholds, cost tracking, OTel spans) and
override only `_post_to_content_safety` to authenticate with Microsoft Entra ID
via `DefaultAzureCredential` (`AZURE_CLIENT_ID` -> ACA User-Assigned Managed Identity).
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from azure.identity import DefaultAzureCredential
from litellm._logging import verbose_proxy_logger
from litellm.proxy.guardrails.guardrail_hooks.azure.base import (
    _DECODED_JSON,
    resolve_content_safety_api_version,
)
from litellm.proxy.guardrails.guardrail_hooks.azure.prompt_shield import (
    AzureContentSafetyPromptShieldGuardrail,
)
from litellm.proxy.guardrails.guardrail_hooks.azure.text_moderation import (
    AzureContentSafetyTextModerationGuardrail,
)
from litellm.secret_managers.main import get_secret_str

COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"


def _resolve_env_value(value: str | None) -> str:
    if not value:
        return ""
    if value.startswith("os.environ/"):
        resolved = get_secret_str(value) or os.environ.get(value.split("/", 1)[1], "")
        return str(resolved).strip()
    return value.strip()


class _EntraContentSafetyMixin:
    """Authenticates Azure Content Safety HTTP calls using Microsoft Entra ID."""

    _entra_credential: DefaultAzureCredential | None = None

    def _get_credential(self) -> DefaultAzureCredential:
        if self._entra_credential is None:
            self._entra_credential = DefaultAzureCredential()
        return self._entra_credential

    async def _post_to_content_safety(
        self,
        endpoint_path: str,
        request_body: dict[str, object],
    ) -> object:
        api_version = resolve_content_safety_api_version(getattr(self, "api_version", None))
        api_base = _resolve_env_value(getattr(self, "api_base", "")).rstrip("/")
        url = f"{api_base}/contentsafety/{endpoint_path}?api-version={api_version}"

        token = await asyncio.to_thread(
            self._get_credential().get_token, COGNITIVE_SERVICES_SCOPE
        )
        headers = {
            "Authorization": f"Bearer {token.token}",
            "Content-Type": "application/json",
        }

        verbose_proxy_logger.debug(
            "Entra Azure Content Safety request [%s] -> %s", endpoint_path, url
        )
        response = await self.async_handler.post(  # type: ignore[attr-defined]
            url=url,
            headers=headers,
            json=request_body,
            timeout=getattr(self, "timeout", None),
        )
        return _DECODED_JSON.validate_python(response.json())


class EntraAzurePromptShieldGuardrail(
    _EntraContentSafetyMixin, AzureContentSafetyPromptShieldGuardrail
):
    """Azure Content Safety Prompt Shield guardrail using Entra ID auth."""

    def __init__(
        self,
        guardrail_name: str,
        api_base: str | None = None,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> None:
        resolved_base = _resolve_env_value(api_base or os.environ.get("AZURE_CONTENT_SAFETY_BASE"))
        super().__init__(
            guardrail_name=guardrail_name,
            api_key=api_key or "entra-id",
            api_base=resolved_base.rstrip("/"),
            **kwargs,
        )


class EntraAzureTextModerationGuardrail(
    _EntraContentSafetyMixin, AzureContentSafetyTextModerationGuardrail
):
    """Azure Content Safety Text Moderation guardrail using Entra ID auth."""

    def __init__(
        self,
        guardrail_name: str,
        api_base: str | None = None,
        api_key: str | None = None,
        **kwargs: Any,
    ) -> None:
        resolved_base = _resolve_env_value(api_base or os.environ.get("AZURE_CONTENT_SAFETY_BASE"))
        super().__init__(
            guardrail_name=guardrail_name,
            api_key=api_key or "entra-id",
            api_base=resolved_base.rstrip("/"),
            **kwargs,
        )
