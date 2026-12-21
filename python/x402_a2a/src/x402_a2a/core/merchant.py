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
"""Payment requirements creation functions."""

from typing import Optional, Any, Union, cast
from x402.common import process_price_to_atomic_amount
from x402.types import Price
from ..types import PaymentRequirements, SupportedNetworks
from ..types.errors import ValidationError
from ..types.solana import (
    SOLANA_DEVNET,
    USDC_DECIMALS,
    SolanaPaymentRequirements,
    is_solana_network,
    usdc_mint_for_network,
)


def create_payment_requirements(
    price: Price,
    pay_to_address: str,
    resource: str,
    network: str = "base",
    description: str = "",
    mime_type: str = "application/json",
    scheme: str = "exact",
    max_timeout_seconds: int = 600,
    output_schema: Optional[Any] = None,
    **kwargs,
) -> PaymentRequirements:
    """Creates PaymentRequirements for A2A payment requests.

    Args:
        price: Payment price. Can be:
            - Money: USD amount as string/int (e.g., "$3.10", 0.10, "0.001") - defaults to USDC
            - TokenAmount: Custom token amount with asset information
        pay_to_address: Ethereum address to receive the payment
        resource: Resource identifier (e.g., "/generate-image")
        network: Blockchain network (default: "base")
        description: Human-readable description
        mime_type: Expected response content type
        scheme: Payment scheme (default: "exact")
        max_timeout_seconds: Payment validity timeout
        output_schema: Response schema
        **kwargs: Additional fields passed to PaymentRequirements

    Returns:
        PaymentRequirements object ready for x402PaymentRequiredResponse
    """

    max_amount_required, asset_address, eip712_domain = process_price_to_atomic_amount(
        price, network
    )

    return PaymentRequirements(
        scheme=scheme,
        network=cast(SupportedNetworks, network),
        asset=asset_address,
        pay_to=pay_to_address,
        max_amount_required=max_amount_required,
        resource=resource,
        description=description,
        mime_type=mime_type,
        max_timeout_seconds=max_timeout_seconds,
        output_schema=output_schema,
        extra=eip712_domain,
        **kwargs,
    )


def _usdc_atomic_amount(price: Union[str, int, float]) -> str:
    """Convert a USD-style price into USDC atomic units (6 decimals)."""
    if isinstance(price, str):
        cleaned = price.strip().replace("$", "").replace(",", "")
        value = float(cleaned)
    else:
        value = float(price)
    if value <= 0:
        raise ValidationError("Payment price must be positive")
    atomic = int(round(value * (10**USDC_DECIMALS)))
    if atomic <= 0:
        raise ValidationError("Payment price rounds to zero atomic units")
    return str(atomic)


def create_solana_payment_requirements(
    price: Union[str, int, float],
    pay_to_address: str,
    resource: str,
    network: str = SOLANA_DEVNET,
    description: str = "",
    mime_type: str = "application/json",
    scheme: str = "exact",
    max_timeout_seconds: int = 60,
    output_schema: Optional[Any] = None,
    fee_payer: Optional[str] = None,
    memo: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    atomic_amount: Optional[Union[str, int]] = None,
) -> SolanaPaymentRequirements:
    """Create Solana ``exact`` payment requirements priced in USDC.

    ``price`` is a USD amount (``"$0.01"``, ``0.01``) converted at 6 decimals.
    Pass ``atomic_amount`` to skip conversion and use token base units directly.
    """
    if scheme != "exact":
        raise ValidationError(f"Unsupported Solana scheme: {scheme}")
    if not is_solana_network(network):
        raise ValidationError(f"Unsupported Solana network: {network}")

    amount = (
        str(atomic_amount) if atomic_amount is not None else _usdc_atomic_amount(price)
    )
    requirement_extra: dict[str, Any] = dict(extra or {})
    if fee_payer:
        requirement_extra["feePayer"] = fee_payer
    if memo:
        requirement_extra["memo"] = memo

    return SolanaPaymentRequirements(
        scheme=scheme,
        network=network,
        asset=usdc_mint_for_network(network),
        payTo=pay_to_address,
        maxAmountRequired=amount,
        resource=resource,
        description=description,
        mimeType=mime_type,
        maxTimeoutSeconds=max_timeout_seconds,
        outputSchema=output_schema,
        extra=requirement_extra or None,
    )
