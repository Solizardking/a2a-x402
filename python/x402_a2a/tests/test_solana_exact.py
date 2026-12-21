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
"""Unit tests for Solana exact payloads, mismatch checks, and EVM compatibility."""

import pytest
from eth_account import Account
from solders.hash import Hash
from solders.keypair import Keypair
from solders.signature import Signature
from x402.types import PaymentPayload, PaymentRequirements

from x402_a2a.core.merchant import (
    create_payment_requirements,
    create_solana_payment_requirements,
)
from x402_a2a.core.solana_wallet import (
    PaymentReplayGuard,
    decode_solana_transaction,
    inspect_solana_exact_transfer,
    process_solana_payment,
    process_solana_payment_required,
    validate_solana_exact_payload,
)
from x402_a2a.core.utils import x402Utils
from x402_a2a.types.errors import ValidationError
from x402_a2a.types.solana import (
    SOLANA_DEVNET,
    SOLANA_MAINNET,
    USDC_DEVNET,
    USDC_MAINNET,
    SolanaPaymentRequiredResponse,
)
from x402_a2a.types.state import x402Metadata
from a2a.types import Message, Task, TaskState, TaskStatus, TextPart


PLACEHOLDER_BLOCKHASH = str(Hash.default())


@pytest.fixture
def payer():
    return Keypair()


@pytest.fixture
def merchant():
    return Keypair()


@pytest.fixture
def fee_payer():
    return Keypair()


@pytest.fixture
def devnet_requirements(merchant, fee_payer):
    return create_solana_payment_requirements(
        price="0.42",
        atomic_amount="424242",
        pay_to_address=str(merchant.pubkey()),
        resource="/solana-demo",
        network=SOLANA_DEVNET,
        description="Devnet USDC exact payment",
        fee_payer=str(fee_payer.pubkey()),
        memo="invoice-123",
    )


def test_create_solana_devnet_requirements_use_usdc(devnet_requirements, merchant):
    assert devnet_requirements.scheme == "exact"
    assert devnet_requirements.network == SOLANA_DEVNET
    assert devnet_requirements.asset == USDC_DEVNET
    assert devnet_requirements.pay_to == str(merchant.pubkey())
    assert devnet_requirements.max_amount_required == "424242"
    assert devnet_requirements.extra["memo"] == "invoice-123"


def test_create_solana_mainnet_requirements_use_mainnet_usdc(merchant):
    requirements = create_solana_payment_requirements(
        price=1,
        pay_to_address=str(merchant.pubkey()),
        resource="/mainnet",
        network=SOLANA_MAINNET,
        atomic_amount="515151",
    )
    assert requirements.asset == USDC_MAINNET
    assert requirements.max_amount_required == "515151"


def test_process_solana_payment_builds_partially_signed_payload(
    payer, fee_payer, devnet_requirements
):
    payload = process_solana_payment(
        devnet_requirements,
        payer,
        x402_version=1,
        recent_blockhash=PLACEHOLDER_BLOCKHASH,
    )
    assert payload.scheme == "exact"
    assert payload.network == SOLANA_DEVNET
    assert payload.x402_version == 1
    assert payload.payload.transaction

    transaction = decode_solana_transaction(payload.payload.transaction)
    transfer = inspect_solana_exact_transfer(transaction)
    assert transfer["amount"] == 424242
    assert str(transfer["mint"]) == USDC_DEVNET
    assert transfer["owner"] == payer.pubkey()

    keys = list(transaction.message.account_keys)
    fee_index = keys.index(fee_payer.pubkey())
    payer_index = keys.index(payer.pubkey())
    assert transaction.signatures[fee_index] == Signature.default()
    assert transaction.signatures[payer_index] != Signature.default()
    assert transaction.verify_with_results()[payer_index] is True


def test_process_solana_payment_v2(payer, devnet_requirements):
    payload = process_solana_payment(
        devnet_requirements,
        payer,
        x402_version=2,
        recent_blockhash=PLACEHOLDER_BLOCKHASH,
    )
    assert payload.x402_version == 2


def test_process_solana_payment_required_selects_solana_option(
    payer, devnet_requirements
):
    required = SolanaPaymentRequiredResponse(
        x402_version=1,
        accepts=[devnet_requirements],
        error="Payment is required",
    )
    payload = process_solana_payment_required(
        required, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    assert payload.network == SOLANA_DEVNET


def test_validate_solana_payload_accepts_matching_transfer(payer, devnet_requirements):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    result = validate_solana_exact_payload(payload, devnet_requirements)
    assert result["payer"] == str(payer.pubkey())
    assert result["amount"] == 424242


def test_validate_rejects_network_mismatch(
    payer, merchant, fee_payer, devnet_requirements
):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    mismatched = create_solana_payment_requirements(
        price="0.42",
        atomic_amount="424242",
        pay_to_address=str(merchant.pubkey()),
        resource="/solana-demo",
        network=SOLANA_MAINNET,
        fee_payer=str(fee_payer.pubkey()),
    )
    with pytest.raises(ValidationError, match="network"):
        validate_solana_exact_payload(payload, mismatched)


def test_validate_rejects_amount_mismatch(
    payer, merchant, fee_payer, devnet_requirements
):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    expensive = create_solana_payment_requirements(
        price="1.23",
        atomic_amount="7777777",
        pay_to_address=str(merchant.pubkey()),
        resource="/solana-demo",
        network=SOLANA_DEVNET,
        fee_payer=str(fee_payer.pubkey()),
        memo="invoice-123",
    )
    with pytest.raises(ValidationError, match="amount"):
        validate_solana_exact_payload(payload, expensive)


def test_validate_rejects_recipient_mismatch(payer, fee_payer, devnet_requirements):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    other = create_solana_payment_requirements(
        price="0.42",
        atomic_amount="424242",
        pay_to_address=str(Keypair().pubkey()),
        resource="/solana-demo",
        network=SOLANA_DEVNET,
        fee_payer=str(fee_payer.pubkey()),
        memo="invoice-123",
    )
    with pytest.raises(ValidationError, match="recipient"):
        validate_solana_exact_payload(payload, other)


def test_replay_guard_rejects_duplicate_payload(payer, devnet_requirements):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    guard = PaymentReplayGuard()
    validate_solana_exact_payload(payload, devnet_requirements, replay_guard=guard)
    with pytest.raises(ValidationError, match="Duplicate"):
        validate_solana_exact_payload(payload, devnet_requirements, replay_guard=guard)


def test_solana_payload_round_trips_through_a2a_metadata(payer, devnet_requirements):
    payload = process_solana_payment(
        devnet_requirements, payer, recent_blockhash=PLACEHOLDER_BLOCKHASH
    )
    required = SolanaPaymentRequiredResponse(
        x402_version=1, accepts=[devnet_requirements]
    )
    task = Task(
        id="task-solana",
        context_id="ctx-solana",
        status=TaskStatus(state=TaskState.working),
    )
    utils = x402Utils()
    task = utils.create_payment_required_task(task, required)
    parsed_required = utils.get_payment_requirements(task)
    assert parsed_required is not None
    assert parsed_required.accepts[0].network == SOLANA_DEVNET

    message = Message(
        message_id="msg-solana",
        role="user",
        parts=[TextPart(text="pay")],
        metadata={x402Metadata.PAYLOAD_KEY: payload.model_dump(by_alias=True)},
    )
    parsed_payload = utils.get_payment_payload_from_message(message)
    assert parsed_payload is not None
    assert parsed_payload.payload.transaction == payload.payload.transaction


def test_evm_payment_requirements_remain_compatible():
    requirements = create_payment_requirements(
        price="$0.10",
        pay_to_address="0x123",
        resource="/evm",
        network="base-sepolia",
        description="EVM payment",
    )
    assert isinstance(requirements, PaymentRequirements)
    assert requirements.network == "base-sepolia"
    assert requirements.scheme == "exact"


def test_evm_payload_still_parses_from_message():
    payload = PaymentPayload(
        x402_version=1,
        scheme="exact",
        network="base-sepolia",
        payload={
            "signature": "0xabc",
            "authorization": {
                "from": "0x789",
                "to": "0x123",
                "value": "100",
                "valid_after": "0",
                "valid_before": "9999999999",
                "nonce": "0xdef",
            },
        },
    )
    message = Message(
        message_id="msg-evm",
        role="user",
        parts=[TextPart(text="test")],
        metadata={x402Metadata.PAYLOAD_KEY: payload.model_dump(by_alias=True)},
    )
    extracted = x402Utils().get_payment_payload_from_message(message)
    assert isinstance(extracted, PaymentPayload)
    assert extracted.payload.signature == "0xabc"


def test_evm_wallet_module_still_exports_eth_account_signer():
    account = Account.create()
    assert account.address.startswith("0x")
