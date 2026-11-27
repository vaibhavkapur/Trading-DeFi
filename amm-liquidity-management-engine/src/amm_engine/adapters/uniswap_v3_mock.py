"""Offline mock Uniswap v3 venue event normalizer (no RPC calls, no wallets)."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple

from ..errors import AMMUnsupportedError, AMMValidationError
from ..models import ChainFinality, SwapEvent


class UniswapV3MockAdapter:
    """Translates Uniswap v3-shaped Swap log records into canonical SwapEvents.

    Demonstrates strict protocol/venue boundary separation:
    - Expects exact integer string base units (`amount0`, `amount1` signed log convention:
      positive = paid into pool, negative = sent out of pool).
    - Preserves explicit chain finality state (`finalized`, `safe`, `confirmed`, `pending`).
    - Rejects live RPC execution or unsupported protocol versions explicitly.
    """

    SUPPORTED_PROTOCOL = "uniswap_v3"

    @classmethod
    def normalize_swap_logs(
        cls,
        logs: Iterable[Dict[str, Any]],
        *,
        protocol: str = "uniswap_v3",
    ) -> Tuple[SwapEvent, ...]:
        if protocol != cls.SUPPORTED_PROTOCOL:
            raise AMMUnsupportedError(
                f"UniswapV3MockAdapter does not support protocol '{protocol}'",
                code="UNSUPPORTED_PROTOCOL",
                details={"protocol": protocol, "supported": cls.SUPPORTED_PROTOCOL},
            )

        events: List[SwapEvent] = []
        for idx, log in enumerate(logs):
            try:
                tx_hash = str(log["transactionHash"])
                log_index = int(log["logIndex"])
                block_number = int(log["blockNumber"])
                timestamp_s = int(log["blockTimestamp"])
                amount0 = int(str(log["amount0"]))
                amount1 = int(str(log["amount1"]))
                finality = ChainFinality(str(log.get("finality", "finalized")))
            except (KeyError, ValueError) as exc:
                raise AMMValidationError(
                    f"Malformed Uniswap v3 swap log at index {idx}: {exc}",
                    code="MALFORMED_VENUE_LOG",
                ) from exc

            if amount0 > 0 and amount1 <= 0:
                zero_for_one = True
                amount_in = amount0
            elif amount1 > 0 and amount0 <= 0:
                zero_for_one = False
                amount_in = amount1
            else:
                raise AMMValidationError(
                    f"Ambiguous swap log signs at index {idx}: amount0={amount0}, amount1={amount1}",
                    code="AMBIGUOUS_SWAP_LOG",
                )

            events.append(
                SwapEvent(
                    event_id=f"{tx_hash}:{log_index}",
                    timestamp_s=timestamp_s,
                    block_number=block_number,
                    zero_for_one=zero_for_one,
                    amount_in=amount_in,
                    sqrt_price_limit_x96=int(str(log.get("sqrtPriceLimitX96", 0))),
                    finality=finality,
                    venue="uniswap_v3_mock",
                )
            )
        return tuple(events)
