"""In-process Solana devnet A2A payment demo against x402.wtf."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

import httpx
from a2a.types import Task, TaskState, TaskStatus
from solders.hash import Hash
from solders.keypair import Keypair

from x402_a2a.core.merchant import create_solana_payment_requirements
from x402_a2a.core.solana_wallet import (
    PaymentReplayGuard,
    process_solana_payment,
    validate_solana_exact_payload,
)
from x402_a2a.core.utils import create_payment_submission_message, x402Utils
from x402_a2a.core.x402_wtf import (
    X402WtfFacilitatorClient,
    attach_prepaid_voucher_metadata,
)
from x402_a2a.types.solana import SOLANA_DEVNET, SolanaPaymentRequiredResponse
from x402_a2a.types.state import PaymentStatus, x402Metadata


def _mock_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/.well-known/x402-facilitator":
        return httpx.Response(
            200,
            json={
                "id": "x402wtf",
                "schemes": ["exact", "prepaid-voucher"],
                "networks": [SOLANA_DEVNET],
            },
        )
    if path == "/supported":
        return httpx.Response(
            200,
            json={
                "kinds": [
                    {"x402Version": 1, "scheme": "exact", "network": SOLANA_DEVNET},
                    {"x402Version": 2, "scheme": "exact", "network": SOLANA_DEVNET},
                ]
            },
        )
    if path == "/verify":
        return httpx.Response(200, json={"isValid": True, "payer": "demo-payer"})
    if path == "/settle":
        return httpx.Response(
            200,
            json={
                "success": True,
                "transaction": "demo-settlement-signature",
                "network": SOLANA_DEVNET,
                "payer": "demo-payer",
            },
        )
    if path == "/api/z402/policy":
        return httpx.Response(
            200,
            json={
                "scheme": "prepaid-voucher",
                "network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
                "asset": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
            },
        )
    if path == "/api/z402/vouchers/verify":
        return httpx.Response(200, json={"isValid": True})
    return httpx.Response(404, json={"error": f"unmocked path {path}"})


def _print_step(title: str, payload: Any) -> None:
    print(f"\n== {title} ==")
    if hasattr(payload, "model_dump"):
        print(json.dumps(payload.model_dump(by_alias=True), indent=2, default=str))
    else:
        print(json.dumps(payload, indent=2, default=str))


async def run_demo(live: bool) -> None:
    merchant = Keypair()
    payer = Keypair()
    fee_payer = Keypair()
    utils = x402Utils()
    replay_guard = PaymentReplayGuard()

    requirements = create_solana_payment_requirements(
        price="0.01",
        pay_to_address=str(merchant.pubkey()),
        resource="/solana-devnet-demo",
        network=SOLANA_DEVNET,
        description="Solana devnet exact payment",
        fee_payer=str(fee_payer.pubkey()),
        memo="a2a-solana-demo",
    )
    payment_required = SolanaPaymentRequiredResponse(
        x402_version=1,
        accepts=[requirements],
        error="Payment is required",
    )

    task = Task(
        id="solana-demo-task",
        context_id="solana-demo-context",
        status=TaskStatus(state=TaskState.working),
    )
    task = utils.create_payment_required_task(task, payment_required)
    _print_step(
        "payment-required",
        task.status.message.metadata if task.status and task.status.message else {},
    )

    if live:
        facilitator = X402WtfFacilitatorClient()
        http_client = None
    else:
        http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(_mock_handler),
            base_url="https://x402.wtf",
        )
        facilitator = X402WtfFacilitatorClient(
            url="https://x402.wtf", http_client=http_client
        )

    try:
        discovery = await facilitator.discover()
        await facilitator.ensure_supported("exact", SOLANA_DEVNET, 1)
        _print_step(
            "facilitator discovery",
            {
                "url": facilitator.url,
                "id": discovery.get("id"),
                "schemes": discovery.get("schemes"),
            },
        )

        metadata = dict(task.status.message.metadata or {})
        try:
            voucher_metadata = await facilitator.prepaid_voucher_metadata()
            attach_prepaid_voucher_metadata(
                metadata, policy=voucher_metadata.get(x402Metadata.PREPAID_POLICY_KEY)
            )
            task.status.message.metadata = metadata
        except Exception as exc:
            print(f"Prepaid voucher policy skipped: {exc}")

        blockhash = str(Hash.default()) if not live else None
        payment_payload = process_solana_payment(
            requirements,
            payer,
            x402_version=1,
            recent_blockhash=blockhash,
        )
        _print_step("signed Solana exact payload", payment_payload)

        submission = create_payment_submission_message(
            task.id, payment_payload, text="Payment authorization provided"
        )
        _print_step("payment-submitted", submission.metadata)

        parsed = utils.get_payment_payload_from_message(submission)
        if parsed is None:
            raise RuntimeError("Merchant could not parse payment-submitted payload")

        validate_solana_exact_payload(parsed, requirements, replay_guard=replay_guard)
        verify = await facilitator.verify(parsed, requirements)
        _print_step("x402.wtf /verify", verify)
        if not verify.is_valid:
            raise RuntimeError(f"Verification failed: {verify.invalid_reason}")

        settle = await facilitator.settle(parsed, requirements)
        _print_step("x402.wtf /settle", settle)
        if settle.success:
            task = utils.record_payment_success(task, settle)
            print(f"\nFinal status: {PaymentStatus.PAYMENT_COMPLETED.value}")
        else:
            task = utils.record_payment_failure(task, "SETTLEMENT_FAILED", settle)
            print(f"\nFinal status: {PaymentStatus.PAYMENT_FAILED.value}")
    finally:
        if http_client is not None:
            await http_client.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call the live x402.wtf facilitator instead of the local mock",
    )
    args = parser.parse_args()
    asyncio.run(run_demo(live=args.live))


if __name__ == "__main__":
    main()
