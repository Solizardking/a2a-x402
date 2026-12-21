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
"""Solana exact-scheme types that sit alongside the EVM x402 models.

The installed x402 package currently constrains ``network`` to EVM literals and
``payload`` to EIP-3009 authorizations. These models keep the same JSON field
names so A2A metadata stays wire-compatible while accepting Solana CAIP-2
networks and ``{ "transaction": "<base64>" }`` payloads.
"""

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


SOLANA_MAINNET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
SOLANA_DEVNET = "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
USDC_MAINNET = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDC_DEVNET = "4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU"
USDC_DECIMALS = 6

SOLANA_NETWORKS = (SOLANA_MAINNET, SOLANA_DEVNET)
USDC_MINTS = {
    SOLANA_MAINNET: USDC_MAINNET,
    SOLANA_DEVNET: USDC_DEVNET,
}


def is_solana_network(network: str) -> bool:
    """Return True when ``network`` is a supported Solana CAIP-2 id."""
    return network in SOLANA_NETWORKS


def usdc_mint_for_network(network: str) -> str:
    """Return the USDC mint for a supported Solana network."""
    try:
        return USDC_MINTS[network]
    except KeyError as exc:
        raise ValueError(f"Unsupported Solana network: {network}") from exc


class SolanaExactPayload(BaseModel):
    """Inner exact-scheme payload for Solana: a serialized transaction."""

    model_config = ConfigDict(populate_by_name=True)

    transaction: str


class SolanaPaymentPayload(BaseModel):
    """Signed Solana exact payment authorization."""

    model_config = ConfigDict(populate_by_name=True)

    x402_version: int = Field(alias="x402Version")
    scheme: str
    network: str
    payload: SolanaExactPayload


class SolanaPaymentRequirements(BaseModel):
    """Payment requirements for Solana exact USDC settlement."""

    model_config = ConfigDict(populate_by_name=True)

    scheme: str = "exact"
    network: str
    max_amount_required: str = Field(alias="maxAmountRequired")
    resource: str
    description: str
    mime_type: str = Field(alias="mimeType")
    pay_to: str = Field(alias="payTo")
    max_timeout_seconds: int = Field(alias="maxTimeoutSeconds")
    asset: str
    output_schema: Optional[Any] = Field(default=None, alias="outputSchema")
    extra: Optional[dict[str, Any]] = None


class SolanaPaymentRequiredResponse(BaseModel):
    """x402PaymentRequiredResponse that accepts Solana requirement entries."""

    model_config = ConfigDict(populate_by_name=True)

    x402_version: int = Field(alias="x402Version")
    accepts: list[SolanaPaymentRequirements]
    error: str = "Payment is required"
