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
"""Unit tests for the x402.wtf facilitator client using mocked HTTP."""

import json

import httpx
import pytest
from solders.hash import Hash
from solders.keypair import Keypair

from x402_a2a.core.merchant import create_solana_payment_requirements
from x402_a2a.core.protocol import settle_payment, verify_payment
from x402_a2a.core.solana_wallet import process_solana_payment
from x402_a2a.core.x402_wtf import (
    X402WtfFacilitatorClient,
    attach_prepaid_voucher_metadata,
)
from x402_a2a.types.errors import ValidationError
from x402_a2a.types.solana import SOLANA_DEVNET
from x402_a2a.types.state import x402Metadata


DISCOVERY = {
    "id": "x402wtf",
    "schemes": ["exact", "prepaid-voucher"],
    "networks": [SOLANA_DEVNET, "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"],
}

SUPPORTED = {
    "kinds": [
        {"x402Version": 1, "scheme": "exact", "network": SOLANA_DEVNET},
        {"x402Version": 2, "scheme": "exact", "network": SOLANA_DEVNET},
    ]
}

POLICY = {
    "scheme": "prepaid-voucher",
    "network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
    "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
}


def _handler_factory(overrides=None):
    overrides = overrides or {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path in overrides:
            status, body = overrides[path]
            return httpx.Response(status, json=body)
        if path == "/.well-known/x402-facilitator":
            return httpx.Response(200, json=DISCOVERY)
        if path == "/supported":
            return httpx.Response(200, json=SUPPORTED)
        if path == "/verify":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["paymentPayload"]["scheme"] == "exact"
            return httpx.Response(200, json={"isValid": True, "payer": "payer111"})
        if path == "/settle":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "transaction": "5sig",
                    "network": SOLANA_DEVNET,
                    "payer": "payer111",
                },
            )
        if path == "/api/z402/policy":
            return httpx.Response(200, json=POLICY)
        if path == "/api/z402/vouchers/verify":
            body = json.loads(request.content.decode("utf-8"))
            if not body.get("voucher"):
                return httpx.Response(
                    200, json={"isValid": False, "error": {"type": "invalid_voucher"}}
                )
            return httpx.Response(200, json={"isValid": True, "valid": True})
        return httpx.Response(404, json={"error": "not found"})

    return handler


@pytest.fixture
def mock_client():
    transport = httpx.MockTransport(_handler_factory())
    http_client = httpx.AsyncClient(transport=transport, base_url="https://x402.wtf")
    return X402WtfFacilitatorClient(url="https://x402.wtf", http_client=http_client)


@pytest.fixture
def signed_payment():
    payer = Keypair()
    merchant = Keypair()
    fee_payer = Keypair()
    requirements = create_solana_payment_requirements(
        price="0.42",
        atomic_amount="424242",
        pay_to_address=str(merchant.pubkey()),
        resource="/demo",
        network=SOLANA_DEVNET,
        fee_payer=str(fee_payer.pubkey()),
    )
    payload = process_solana_payment(
        requirements, payer, recent_blockhash=str(Hash.default())
    )
    return payload, requirements


@pytest.mark.asyncio
async def test_discover_and_supported(mock_client):
    discovery = await mock_client.discover()
    supported = await mock_client.supported()
    assert discovery["id"] == "x402wtf"
    assert any(kind["network"] == SOLANA_DEVNET for kind in supported["kinds"])
    kind = await mock_client.ensure_supported("exact", SOLANA_DEVNET, 1)
    assert kind["scheme"] == "exact"


@pytest.mark.asyncio
async def test_ensure_supported_fails_closed_for_unknown_network(mock_client):
    with pytest.raises(ValidationError, match="does not advertise network"):
        await mock_client.ensure_supported("exact", "solana:unknown", 1)


@pytest.mark.asyncio
async def test_verify_and_settle_success(mock_client, signed_payment):
    payload, requirements = signed_payment
    verify = await mock_client.verify(payload, requirements)
    settle = await mock_client.settle(payload, requirements)
    assert verify.is_valid is True
    assert settle.success is True
    assert settle.transaction == "5sig"


@pytest.mark.asyncio
async def test_verify_rejects_scheme_mismatch(mock_client, signed_payment):
    payload, requirements = signed_payment
    requirements = requirements.model_copy(update={"scheme": "upto"})
    verify = await mock_client.verify(payload, requirements)
    assert verify.is_valid is False
    assert verify.invalid_reason == "scheme_mismatch"


@pytest.mark.asyncio
async def test_verify_fails_closed_when_supported_omits_kind(signed_payment):
    transport = httpx.MockTransport(
        _handler_factory(
            {
                "/supported": (
                    200,
                    {
                        "kinds": [
                            {
                                "x402Version": 1,
                                "scheme": "exact",
                                "network": "eip155:8453",
                            }
                        ]
                    },
                )
            }
        )
    )
    client = X402WtfFacilitatorClient(
        url="https://x402.wtf",
        http_client=httpx.AsyncClient(transport=transport),
    )
    payload, requirements = signed_payment
    verify = await client.verify(payload, requirements)
    assert verify.is_valid is False
    assert "supported" in (verify.invalid_reason or "")


@pytest.mark.asyncio
async def test_protocol_helpers_use_wtf_client(mock_client, signed_payment):
    payload, requirements = signed_payment
    verify = await verify_payment(payload, requirements, mock_client)
    settle = await settle_payment(payload, requirements, mock_client)
    assert verify.is_valid is True
    assert settle.success is True
    assert settle.network == SOLANA_DEVNET


@pytest.mark.asyncio
async def test_prepaid_voucher_policy_and_verify(mock_client):
    policy = await mock_client.prepaid_voucher_policy()
    assert policy["scheme"] == "prepaid-voucher"
    rejected = await mock_client.verify_prepaid_voucher({})
    assert rejected["isValid"] is False
    accepted = await mock_client.verify_prepaid_voucher({"sig": "ok"})
    assert accepted["isValid"] is True
    metadata = await mock_client.prepaid_voucher_metadata(voucher={"sig": "ok"})
    assert metadata[x402Metadata.PREPAID_POLICY_KEY]["scheme"] == "prepaid-voucher"
    assert metadata[x402Metadata.PREPAID_VOUCHER_KEY]["sig"] == "ok"


def test_attach_prepaid_voucher_metadata():
    metadata = attach_prepaid_voucher_metadata(
        {}, policy=POLICY, voucher={"seq": 1, "cumulative": "424242"}
    )
    assert metadata[x402Metadata.PREPAID_POLICY_KEY]["scheme"] == "prepaid-voucher"
    assert metadata[x402Metadata.PREPAID_VOUCHER_KEY]["seq"] == 1


@pytest.mark.asyncio
async def test_facilitator_url_override(monkeypatch):
    monkeypatch.setenv("X402_FACILITATOR_URL", "https://facilitator.example")
    client = X402WtfFacilitatorClient()
    assert client.url == "https://facilitator.example"
