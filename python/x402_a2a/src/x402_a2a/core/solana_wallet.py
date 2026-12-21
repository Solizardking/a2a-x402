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
"""Solana exact payment signer and payload builder.

Builds a version-0 SPL ``TransferChecked`` transaction for USDC, signs it with
the payer keypair, and returns an x402 ``exact`` payload. When
``extra.feePayer`` is set, the fee-payer signature slot is left empty so the
facilitator can co-sign and broadcast.
"""

from __future__ import annotations

import base64
import os
import secrets
from typing import Any, Optional, Union

import httpx
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.message import MessageV0, to_bytes_versioned
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from ..types.errors import ValidationError
from ..types.solana import (
    SOLANA_DEVNET,
    SOLANA_MAINNET,
    USDC_DECIMALS,
    SolanaExactPayload,
    SolanaPaymentPayload,
    SolanaPaymentRequirements,
    is_solana_network,
    usdc_mint_for_network as _usdc_mint_for_network,
)

TOKEN_PROGRAM_ID = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
ASSOCIATED_TOKEN_PROGRAM_ID = Pubkey.from_string(
    "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
)
COMPUTE_BUDGET_PROGRAM_ID = Pubkey.from_string(
    "ComputeBudget111111111111111111111111111111"
)
MEMO_PROGRAM_ID = Pubkey.from_string("MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr")

DEFAULT_COMPUTE_UNIT_LIMIT = 200_000
DEFAULT_COMPUTE_UNIT_PRICE = 1  # microlamports per CU
TRANSFER_CHECKED_DISCRIMINATOR = 12

SolanaRequirementsLike = Union[SolanaPaymentRequirements, Any]


def usdc_mint_for_network(network: str) -> str:
    """Return the USDC mint for a supported Solana network."""
    try:
        return _usdc_mint_for_network(network)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


def default_rpc_url(network: str) -> str:
    """Return the public RPC URL for a Solana network, overridable via env."""
    override = os.getenv("SOLANA_RPC_URL")
    if override:
        return override
    if network == SOLANA_MAINNET:
        return "https://api.mainnet-beta.solana.com"
    if network == SOLANA_DEVNET:
        return "https://api.devnet.solana.com"
    raise ValidationError(f"Unsupported Solana network: {network}")


def associated_token_address(owner: Pubkey, mint: Pubkey) -> Pubkey:
    """Derive the associated token account for ``owner`` and ``mint``."""
    ata, _bump = Pubkey.find_program_address(
        [bytes(owner), bytes(TOKEN_PROGRAM_ID), bytes(mint)],
        ASSOCIATED_TOKEN_PROGRAM_ID,
    )
    return ata


def _requirement_field(requirements: SolanaRequirementsLike, *names: str) -> Any:
    for name in names:
        if hasattr(requirements, name):
            value = getattr(requirements, name)
            if value is not None:
                return value
        if isinstance(requirements, dict):
            for key in names:
                if key in requirements and requirements[key] is not None:
                    return requirements[key]
    raise ValidationError(f"Payment requirements missing field: {names[0]}")


def _extra(requirements: SolanaRequirementsLike) -> dict[str, Any]:
    extra = None
    if hasattr(requirements, "extra"):
        extra = requirements.extra
    elif isinstance(requirements, dict):
        extra = requirements.get("extra")
    return extra or {}


def fetch_recent_blockhash(rpc_url: str) -> str:
    """Fetch a confirmed recent blockhash from a Solana JSON-RPC endpoint."""
    response = httpx.post(
        rpc_url,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getLatestBlockhash",
            "params": [{"commitment": "confirmed"}],
        },
        timeout=20.0,
    )
    response.raise_for_status()
    body = response.json()
    try:
        return body["result"]["value"]["blockhash"]
    except (KeyError, TypeError) as exc:
        raise ValidationError("Solana RPC did not return a recent blockhash") from exc


def _compute_limit_ix(units: int) -> Instruction:
    return Instruction(
        COMPUTE_BUDGET_PROGRAM_ID,
        bytes([2]) + int(units).to_bytes(4, "little"),
        [],
    )


def _compute_price_ix(micro_lamports: int) -> Instruction:
    return Instruction(
        COMPUTE_BUDGET_PROGRAM_ID,
        bytes([3]) + int(micro_lamports).to_bytes(8, "little"),
        [],
    )


def _transfer_checked_ix(
    source: Pubkey,
    mint: Pubkey,
    destination: Pubkey,
    owner: Pubkey,
    amount: int,
    decimals: int,
) -> Instruction:
    data = (
        bytes([TRANSFER_CHECKED_DISCRIMINATOR])
        + int(amount).to_bytes(8, "little")
        + bytes([decimals])
    )
    return Instruction(
        TOKEN_PROGRAM_ID,
        data,
        [
            AccountMeta(source, False, True),
            AccountMeta(mint, False, False),
            AccountMeta(destination, False, True),
            AccountMeta(owner, True, False),
        ],
    )


def _memo_ix(memo: str) -> Instruction:
    encoded = memo.encode("utf-8")
    if len(encoded) > 256:
        raise ValidationError("Solana exact memo exceeds 256 bytes")
    return Instruction(MEMO_PROGRAM_ID, encoded, [])


def _sign_partial(
    message: MessageV0, payer: Keypair, fee_payer: Pubkey
) -> VersionedTransaction:
    """Sign the payer slot and leave the facilitator fee-payer slot empty."""
    signed_bytes = to_bytes_versioned(message)
    payer_sig = payer.sign_message(signed_bytes)
    account_keys = list(message.account_keys)
    signatures = [Signature.default()] * message.header.num_required_signatures
    try:
        payer_index = account_keys.index(payer.pubkey())
    except ValueError as exc:
        raise ValidationError(
            "Payer public key is missing from the transaction"
        ) from exc
    signatures[payer_index] = payer_sig
    if fee_payer != payer.pubkey():
        try:
            fee_index = account_keys.index(fee_payer)
        except ValueError as exc:
            raise ValidationError(
                "Fee payer public key is missing from the transaction"
            ) from exc
        signatures[fee_index] = Signature.default()
    return VersionedTransaction.populate(message, signatures)


def process_solana_payment(
    requirements: SolanaRequirementsLike,
    payer: Keypair,
    *,
    x402_version: int = 1,
    recent_blockhash: Optional[str] = None,
    max_amount: Optional[int] = None,
    compute_unit_limit: int = DEFAULT_COMPUTE_UNIT_LIMIT,
    compute_unit_price: int = DEFAULT_COMPUTE_UNIT_PRICE,
    rpc_url: Optional[str] = None,
) -> SolanaPaymentPayload:
    """Create a signed Solana ``exact`` payment payload.

    Args:
        requirements: Solana payment requirements (object or mapping).
        payer: Payer keypair that owns the source USDC account.
        x402_version: Protocol version to stamp on the payload (1 or 2).
        recent_blockhash: Optional blockhash; fetched from RPC when omitted.
        max_amount: Optional client-side cap in atomic USDC units.
        compute_unit_limit: Compute budget limit instruction value.
        compute_unit_price: Compute budget price in microlamports per CU.
        rpc_url: Optional RPC URL used when fetching a blockhash.
    """
    if x402_version not in (1, 2):
        raise ValidationError("Solana exact supports x402 versions 1 and 2")

    scheme = _requirement_field(requirements, "scheme")
    network = _requirement_field(requirements, "network")
    if scheme != "exact":
        raise ValidationError(f"Unsupported Solana scheme: {scheme}")
    if not is_solana_network(network):
        raise ValidationError(f"Unsupported Solana network: {network}")

    amount = int(
        _requirement_field(requirements, "max_amount_required", "maxAmountRequired")
    )
    if amount <= 0:
        raise ValidationError("Payment amount must be positive")
    if max_amount is not None and amount > max_amount:
        raise ValidationError("Payment amount exceeds client max_amount")

    asset = str(_requirement_field(requirements, "asset"))
    expected_mint = usdc_mint_for_network(network)
    if asset != expected_mint:
        raise ValidationError("Payment asset is not the USDC mint for this network")

    pay_to = Pubkey.from_string(
        str(_requirement_field(requirements, "pay_to", "payTo"))
    )
    mint = Pubkey.from_string(asset)
    extra = _extra(requirements)
    fee_payer_str = extra.get("feePayer")
    fee_payer = Pubkey.from_string(fee_payer_str) if fee_payer_str else payer.pubkey()

    blockhash_str = recent_blockhash or extra.get("recentBlockhash")
    if not blockhash_str:
        blockhash_str = fetch_recent_blockhash(rpc_url or default_rpc_url(network))
    blockhash = Hash.from_string(blockhash_str)

    source = associated_token_address(payer.pubkey(), mint)
    destination = associated_token_address(pay_to, mint)
    memo = extra.get("memo") or secrets.token_hex(16)

    instructions = [
        _compute_limit_ix(compute_unit_limit),
        _compute_price_ix(compute_unit_price),
        _transfer_checked_ix(
            source, mint, destination, payer.pubkey(), amount, USDC_DECIMALS
        ),
        _memo_ix(str(memo)),
    ]
    message = MessageV0.try_compile(fee_payer, instructions, [], blockhash)
    transaction = _sign_partial(message, payer, fee_payer)
    encoded = base64.b64encode(bytes(transaction)).decode("ascii")

    return SolanaPaymentPayload(
        x402Version=x402_version,
        scheme="exact",
        network=network,
        payload=SolanaExactPayload(transaction=encoded),
    )


def _mapping_get(value: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if hasattr(value, name):
            attr = getattr(value, name)
            if attr is not None:
                return attr
        if isinstance(value, dict) and name in value and value[name] is not None:
            return value[name]
    return default


def process_solana_payment_required(
    payment_required: Any,
    payer: Keypair,
    **kwargs: Any,
) -> SolanaPaymentPayload:
    """Select the first Solana exact requirement and sign it."""
    accepts = _mapping_get(payment_required, "accepts", default=[])
    for requirement in accepts:
        network = _mapping_get(requirement, "network")
        scheme = _mapping_get(requirement, "scheme")
        if scheme == "exact" and is_solana_network(str(network)):
            version = _mapping_get(
                payment_required, "x402_version", "x402Version", default=1
            )
            kwargs.setdefault("x402_version", int(version))
            return process_solana_payment(requirement, payer, **kwargs)
    raise ValidationError("No supported Solana exact payment requirement found")


def decode_solana_transaction(transaction_b64: str) -> VersionedTransaction:
    """Decode a base64 serialized Solana transaction."""
    try:
        raw = base64.b64decode(transaction_b64, validate=True)
        return VersionedTransaction.from_bytes(raw)
    except Exception as exc:
        raise ValidationError(
            "Payment payload transaction is not valid base64"
        ) from exc


def inspect_solana_exact_transfer(
    transaction: VersionedTransaction,
) -> dict[str, Any]:
    """Extract the TransferChecked mint, destination, amount, and owner."""
    message = transaction.message
    account_keys = list(message.account_keys)
    matches: list[dict[str, Any]] = []
    for compiled in message.instructions:
        program = account_keys[compiled.program_id_index]
        if program != TOKEN_PROGRAM_ID:
            continue
        data = bytes(compiled.data)
        if not data or data[0] != TRANSFER_CHECKED_DISCRIMINATOR or len(data) < 10:
            continue
        accounts = list(compiled.accounts)
        if len(accounts) < 4:
            raise ValidationError("TransferChecked instruction is missing accounts")
        matches.append(
            {
                "source": account_keys[accounts[0]],
                "mint": account_keys[accounts[1]],
                "destination": account_keys[accounts[2]],
                "owner": account_keys[accounts[3]],
                "amount": int.from_bytes(data[1:9], "little"),
                "decimals": data[9],
            }
        )
    if len(matches) != 1:
        raise ValidationError("Solana exact payload must contain one TransferChecked")
    return matches[0]


def payment_replay_key(payment_payload: Any) -> str:
    """Return a stable replay key for a Solana exact payload."""
    payload = _mapping_get(payment_payload, "payload", default={})
    transaction_b64 = _mapping_get(payload, "transaction")
    if not transaction_b64:
        raise ValidationError("Solana payment payload is missing transaction")
    transaction = decode_solana_transaction(transaction_b64)
    for signature in transaction.signatures:
        if signature != Signature.default():
            return str(signature)
    return transaction_b64


class PaymentReplayGuard:
    """In-memory replay cache for submitted Solana exact payments."""

    def __init__(self) -> None:
        self._seen: set[str] = set()

    def check_and_record(self, replay_key: str) -> None:
        """Reject a previously seen payment key and record new ones."""
        if replay_key in self._seen:
            raise ValidationError("Duplicate payment payload rejected")
        self._seen.add(replay_key)


def validate_solana_exact_payload(
    payment_payload: Any,
    requirements: SolanaRequirementsLike,
    replay_guard: Optional[PaymentReplayGuard] = None,
) -> dict[str, Any]:
    """Reject network, scheme, amount, mint, recipient, and replay mismatches."""
    payload_network = _mapping_get(payment_payload, "network")
    payload_scheme = _mapping_get(payment_payload, "scheme")
    req_network = _requirement_field(requirements, "network")
    req_scheme = _requirement_field(requirements, "scheme")
    if payload_scheme != req_scheme:
        raise ValidationError("Payment scheme does not match requirements")
    if payload_network != req_network:
        raise ValidationError("Payment network does not match requirements")
    if not is_solana_network(str(payload_network)):
        raise ValidationError(f"Unsupported Solana network: {payload_network}")

    inner = _mapping_get(payment_payload, "payload", default={})
    transaction_b64 = _mapping_get(inner, "transaction")
    if not transaction_b64:
        raise ValidationError("Solana exact payload requires payload.transaction")

    transaction = decode_solana_transaction(transaction_b64)
    transfer = inspect_solana_exact_transfer(transaction)

    expected_amount = int(
        _requirement_field(requirements, "max_amount_required", "maxAmountRequired")
    )
    expected_mint = Pubkey.from_string(str(_requirement_field(requirements, "asset")))
    pay_to = Pubkey.from_string(
        str(_requirement_field(requirements, "pay_to", "payTo"))
    )
    expected_destination = associated_token_address(pay_to, expected_mint)

    if transfer["mint"] != expected_mint:
        raise ValidationError("Payment mint does not match requirements")
    if transfer["destination"] != expected_destination:
        raise ValidationError("Payment recipient does not match requirements")
    if transfer["amount"] < expected_amount:
        raise ValidationError("Payment amount is below maxAmountRequired")
    if transfer["decimals"] != USDC_DECIMALS:
        raise ValidationError("Payment token decimals do not match USDC")

    payer_index = list(transaction.message.account_keys).index(transfer["owner"])
    if transaction.signatures[payer_index] == Signature.default():
        raise ValidationError("Payment transaction is missing the payer signature")

    replay_key = payment_replay_key(payment_payload)
    if replay_guard is not None:
        replay_guard.check_and_record(replay_key)

    return {
        "payer": str(transfer["owner"]),
        "amount": transfer["amount"],
        "replay_key": replay_key,
    }
