# Solana x402.wtf A2A Demo

This example walks through a Solana **devnet** A2A payment using the x402 `exact` scheme and the `https://x402.wtf` facilitator.

The flow is:

1. The merchant publishes `payment-required` metadata with Solana USDC requirements.
2. The client signs a Solana `exact` payload (`payload.transaction`).
3. The client returns `payment-submitted` metadata.
4. The merchant calls x402.wtf `POST /verify` and `POST /settle`.

By default the demo uses a local mock of the facilitator so it can run without a funded wallet. Pass `--live` to call the real `https://x402.wtf` endpoints. Live settlement still needs a funded payer, merchant USDC accounts, and a facilitator fee payer.

## Setup

From the repository root:

```bash
uv sync --directory=python/examples/solana-x402wtf-demo
```

Optional environment:

```bash
export X402_FACILITATOR_URL="https://x402.wtf"
export SOLANA_RPC_URL="https://api.devnet.solana.com"
```

`X402_FACILITATOR_URL` overrides the facilitator base URL. Discovery uses `GET /.well-known/x402-facilitator` and `GET /supported`. The client fails closed if `exact` on `solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` is not advertised.

## Run

Mocked facilitator (default):

```bash
uv --directory=python/examples/solana-x402wtf-demo run python demo.py
```

Live facilitator discovery and verify/settle calls:

```bash
uv --directory=python/examples/solana-x402wtf-demo run python demo.py --live
```

The demo prints each A2A status transition and the facilitator responses. Prepaid-voucher policy from `GET /api/z402/policy` is attached to payment metadata when the facilitator advertises that scheme.

## Networks and asset

| Network | CAIP-2 id | USDC mint |
| --- | --- | --- |
| Devnet | `solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1` | `4zMMC9srt5Ri5X14GAgXhaHii3GnPAEERYPJgZJDncDU` |
| Mainnet | `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp` | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` |

This example uses devnet. Existing EVM `eth_account` signing in `x402_a2a.core.wallet` is unchanged.
