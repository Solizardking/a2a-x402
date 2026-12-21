# Copyright 2025 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Facilitator client for https://x402.wtf.

Discovers advertised schemes and networks, then verifies and settles payments.
Unsupported combinations fail closed before any verify or settle request.
Optional prepaid-voucher helpers read policy and voucher verification endpoints
and can attach that metadata to A2A payment messages.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx
from x402.types import SettleResponse, VerifyResponse

from ..types.errors import PaymentError, ValidationError
from ..types.state import x402Metadata

DEFAULT_FACILITATOR_URL = "https://x402.wtf"


def facilitator_base_url(url: Optional[str] = None) -> str:
    """Resolve the facilitator base URL from the argument or environment."""
    resolved = url or os.getenv("X402_FACILITATOR_URL") or DEFAULT_FACILITATOR_URL
    if not resolved.startswith(("http://", "https://")):
        raise ValueError(f"Invalid facilitator URL {resolved}")
    return resolved.rstrip("/")


def _dump_model(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(by_alias=True, exclude_none=True)
    if isinstance(value, dict):
        return value
    raise ValidationError("Payment objects must be models or dictionaries")


def _field(value: Any, *names: str) -> Any:
    for name in names:
        if hasattr(value, name):
            attr = getattr(value, name)
            if attr is not None:
                return attr
        if isinstance(value, dict) and name in value and value[name] is not None:
            return value[name]
    return None


class X402WtfFacilitatorClient:
    """HTTP client for the x402.wtf facilitator hub."""

    def __init__(
        self,
        url: Optional[str] = None,
        http_client: Optional[httpx.AsyncClient] = None,
        timeout: float = 30.0,
    ):
        self.url = facilitator_base_url(url)
        self._http_client = http_client
        self._timeout = timeout
        self._discovery: Optional[dict[str, Any]] = None
        self._supported: Optional[dict[str, Any]] = None

    async def _client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        return httpx.AsyncClient(timeout=self._timeout)

    async def _request(
        self,
        method: str,
        path: str,
        json: Optional[dict[str, Any]] = None,
    ) -> httpx.Response:
        client = await self._client()
        owns_client = self._http_client is None
        try:
            response = await client.request(
                method,
                f"{self.url}{path}",
                json=json,
                headers={"Content-Type": "application/json"},
                follow_redirects=True,
            )
            return response
        finally:
            if owns_client:
                await client.aclose()

    async def discover(self, refresh: bool = False) -> dict[str, Any]:
        """Fetch ``GET /.well-known/x402-facilitator``."""
        if self._discovery is not None and not refresh:
            return self._discovery
        response = await self._request("GET", "/.well-known/x402-facilitator")
        if response.status_code != 200:
            raise PaymentError(
                f"Facilitator discovery failed with HTTP {response.status_code}"
            )
        self._discovery = response.json()
        return self._discovery

    async def supported(self, refresh: bool = False) -> dict[str, Any]:
        """Fetch ``GET /supported``."""
        if self._supported is not None and not refresh:
            return self._supported
        response = await self._request("GET", "/supported")
        if response.status_code != 200:
            raise PaymentError(
                f"Facilitator /supported failed with HTTP {response.status_code}"
            )
        self._supported = response.json()
        return self._supported

    async def ensure_supported(
        self,
        scheme: str,
        network: str,
        x402_version: Optional[int] = None,
    ) -> dict[str, Any]:
        """Fail closed unless discovery and /supported advertise this kind."""
        discovery = await self.discover()
        supported = await self.supported()

        advertised_schemes = set(discovery.get("schemes") or [])
        advertised_networks = set(discovery.get("networks") or [])
        if scheme not in advertised_schemes:
            raise ValidationError(f"Facilitator does not advertise scheme {scheme}")
        if network not in advertised_networks:
            raise ValidationError(f"Facilitator does not advertise network {network}")

        kinds = supported.get("kinds") or []
        for kind in kinds:
            if kind.get("scheme") != scheme or kind.get("network") != network:
                continue
            if x402_version is None or int(kind.get("x402Version", 0)) == int(
                x402_version
            ):
                return kind
        raise ValidationError(
            f"Facilitator /supported does not include {scheme} on {network}"
            + (f" for x402Version {x402_version}" if x402_version is not None else "")
        )

    def _verify_response(self, data: dict[str, Any]) -> VerifyResponse:
        return VerifyResponse(
            isValid=bool(data.get("isValid", False)),
            invalidReason=data.get("invalidReason") or data.get("invalid_reason"),
            payer=data.get("payer") or "",
        )

    def _settle_response(
        self, data: dict[str, Any], network: Optional[str]
    ) -> SettleResponse:
        return SettleResponse(
            success=bool(data.get("success", False)),
            transaction=data.get("transaction"),
            network=data.get("network") or network,
            payer=data.get("payer"),
            error_reason=data.get("errorReason") or data.get("error_reason"),
        )

    async def verify(
        self,
        payment_payload: Any,
        payment_requirements: Any,
    ) -> VerifyResponse:
        """Verify a payment via ``POST /verify`` after capability checks."""
        scheme = str(_field(payment_requirements, "scheme") or "")
        network = str(_field(payment_requirements, "network") or "")
        payload_scheme = str(_field(payment_payload, "scheme") or "")
        payload_network = str(_field(payment_payload, "network") or "")
        if payload_scheme and payload_scheme != scheme:
            return VerifyResponse(
                isValid=False,
                invalidReason="scheme_mismatch",
                payer="",
            )
        if payload_network and payload_network != network:
            return VerifyResponse(
                isValid=False,
                invalidReason="network_mismatch",
                payer="",
            )

        x402_version = _field(payment_payload, "x402_version", "x402Version") or 1
        try:
            await self.ensure_supported(scheme, network, int(x402_version))
        except (ValidationError, PaymentError) as exc:
            return VerifyResponse(
                isValid=False,
                invalidReason=str(exc),
                payer="",
            )

        response = await self._request(
            "POST",
            "/verify",
            json={
                "x402Version": int(x402_version),
                "paymentPayload": _dump_model(payment_payload),
                "paymentRequirements": _dump_model(payment_requirements),
            },
        )
        if response.status_code != 200:
            return VerifyResponse(
                isValid=False,
                invalidReason=f"facilitator_http_{response.status_code}",
                payer="",
            )
        return self._verify_response(response.json())

    async def settle(
        self,
        payment_payload: Any,
        payment_requirements: Any,
    ) -> SettleResponse:
        """Settle a payment via ``POST /settle`` after capability checks."""
        scheme = str(_field(payment_requirements, "scheme") or "")
        network = str(_field(payment_requirements, "network") or "")
        x402_version = _field(payment_payload, "x402_version", "x402Version") or 1
        try:
            await self.ensure_supported(scheme, network, int(x402_version))
        except (ValidationError, PaymentError) as exc:
            return SettleResponse(
                success=False,
                network=network,
                error_reason=str(exc),
            )

        response = await self._request(
            "POST",
            "/settle",
            json={
                "x402Version": int(x402_version),
                "paymentPayload": _dump_model(payment_payload),
                "paymentRequirements": _dump_model(payment_requirements),
            },
        )
        if response.status_code != 200:
            return SettleResponse(
                success=False,
                network=network,
                error_reason=f"facilitator_http_{response.status_code}",
            )
        return self._settle_response(response.json(), network)

    async def prepaid_voucher_policy(self) -> dict[str, Any]:
        """Fetch ``GET /api/z402/policy`` for prepaid-voucher terms."""
        response = await self._request("GET", "/api/z402/policy")
        if response.status_code != 200:
            raise PaymentError(
                f"Prepaid voucher policy failed with HTTP {response.status_code}"
            )
        policy = response.json()
        if policy.get("scheme") != "prepaid-voucher":
            raise ValidationError("Facilitator policy is not prepaid-voucher")
        return policy

    async def verify_prepaid_voucher(self, voucher: dict[str, Any]) -> dict[str, Any]:
        """Verify a prepaid voucher via ``POST /api/z402/vouchers/verify``."""
        response = await self._request(
            "POST",
            "/api/z402/vouchers/verify",
            json={"voucher": voucher},
        )
        if response.status_code not in (200, 402):
            raise PaymentError(
                f"Prepaid voucher verify failed with HTTP {response.status_code}"
            )
        return response.json()

    async def prepaid_voucher_metadata(
        self, voucher: Optional[dict[str, Any]] = None
    ) -> dict[str, Any]:
        """Build A2A metadata describing optional prepaid-voucher support."""
        discovery = await self.discover()
        metadata: dict[str, Any] = {
            x402Metadata.PREPAID_POLICY_KEY: None,
        }
        schemes = discovery.get("schemes") or []
        if "prepaid-voucher" not in schemes:
            return metadata
        policy = await self.prepaid_voucher_policy()
        metadata[x402Metadata.PREPAID_POLICY_KEY] = policy
        if voucher is not None:
            metadata[x402Metadata.PREPAID_VOUCHER_KEY] = voucher
        return metadata


def attach_prepaid_voucher_metadata(
    metadata: dict[str, Any],
    policy: Optional[dict[str, Any]] = None,
    voucher: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Attach prepaid-voucher policy and voucher objects to A2A metadata."""
    if policy is not None:
        metadata[x402Metadata.PREPAID_POLICY_KEY] = policy
    if voucher is not None:
        metadata[x402Metadata.PREPAID_VOUCHER_KEY] = voucher
    return metadata
