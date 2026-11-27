"""Deterministic seeded stochastic scenario generator for stress and reproducibility testing."""

from __future__ import annotations

import math
import random
from decimal import Decimal
from typing import List, Tuple

from .domain.engine import DomainEvent
from .domain.models import (
    CollateralTransfer,
    ContractSpec,
    FinalityState,
    FundingRateEvent,
    PriceTick,
    Side,
    TradeFill,
    TransferDirection,
)
from .domain.precision import TokenAmount, quantize


def generate_stochastic_jump_scenario(
    *,
    seed: int = 42,
    steps: int = 24,
    initial_price: Decimal = Decimal("50000.00"),
    volatility_per_step: float = 0.015,
    jump_probability: float = 0.12,
    jump_mean: float = -0.09,
    jump_std: float = 0.025,
) -> Tuple[List[ContractSpec], List[DomainEvent]]:
    """Generate a reproducible jump-diffusion price-gap + funding stress scenario."""
    rng = random.Random(seed)
    funding_interval_ms = 28_800_000  # 8 hours
    step_ms = 3_600_000  # 1 hour
    base_ts = 1_700_000_000_000 - (1_700_000_000_000 % funding_interval_ms)

    spec = ContractSpec(
        symbol="BTC-USD-PERP",
        base_asset="BTC",
        quote_asset="USD",
        settlement_asset="USDC",
        settlement_decimals=6,
        contract_multiplier=Decimal("1"),
        tick_size=Decimal("0.01"),
        lot_size=Decimal("0.001"),
        initial_margin_rate=Decimal("0.10"),
        maintenance_margin_rate=Decimal("0.05"),
        maker_fee_rate=Decimal("0.0002"),
        taker_fee_rate=Decimal("0.0005"),
        liquidation_fee_rate=Decimal("0.005"),
        funding_interval_ms=funding_interval_ms,
        max_funding_rate=Decimal("0.0075"),
    )

    events: List[DomainEvent] = [
        CollateralTransfer(
            event_id=f"dep-long-seed{seed}",
            timestamp_ms=base_ts + 1000,
            account_id="acct_long_levered",
            direction=TransferDirection.DEPOSIT,
            token_amount=TokenAmount(asset="USDC", raw_units=7_500_000_000, decimals=6),
            finality=FinalityState.FINALIZED,
            chain_id="sim-chain-1",
            block_number=100,
            tx_hash=f"0xseed{seed}long",
        ),
        CollateralTransfer(
            event_id=f"dep-short-seed{seed}",
            timestamp_ms=base_ts + 1000,
            account_id="acct_short_hedged",
            direction=TransferDirection.DEPOSIT,
            token_amount=TokenAmount(asset="USDC", raw_units=20_000_000_000, decimals=6),
            finality=FinalityState.FINALIZED,
            chain_id="sim-chain-1",
            block_number=100,
            tx_hash=f"0xseed{seed}short",
        ),
        PriceTick(
            event_id=f"tick-0-seed{seed}",
            timestamp_ms=base_ts + 2000,
            symbol="BTC-USD-PERP",
            mark_price=initial_price,
            index_price=initial_price,
        ),
        TradeFill(
            event_id=f"fill-long-seed{seed}",
            timestamp_ms=base_ts + 3000,
            account_id="acct_long_levered",
            symbol="BTC-USD-PERP",
            side=Side.BUY,
            quantity=Decimal("1.000"),
            price=initial_price,
            is_maker=False,
        ),
        TradeFill(
            event_id=f"fill-short-seed{seed}",
            timestamp_ms=base_ts + 3000,
            account_id="acct_short_hedged",
            symbol="BTC-USD-PERP",
            side=Side.SELL,
            quantity=Decimal("1.000"),
            price=initial_price,
            is_maker=True,
        ),
    ]

    price_f = float(initial_price)
    for step in range(1, steps + 1):
        ts = base_ts + step * step_ms
        z = rng.gauss(0.0, 1.0)
        log_ret = -0.5 * (volatility_per_step ** 2) + volatility_per_step * z
        if rng.random() < jump_probability:
            log_ret += rng.gauss(jump_mean, jump_std)
        price_f = max(1000.0, price_f * math.exp(log_ret))
        basis_spread = rng.gauss(0.0, 0.0005)
        mark_dec = quantize(Decimal(f"{price_f:.2f}"), 2)
        index_dec = quantize(Decimal(f"{max(1000.0, price_f * (1.0 - basis_spread)):.2f}"), 2)

        events.append(
            PriceTick(
                event_id=f"tick-{step}-seed{seed}",
                timestamp_ms=ts,
                symbol="BTC-USD-PERP",
                mark_price=mark_dec,
                index_price=index_dec,
            )
        )

        if ts % funding_interval_ms == 0:
            raw_rate = max(-0.005, min(0.005, rng.gauss(0.0001, 0.0003)))
            rate_dec = quantize(Decimal(f"{raw_rate:.8f}"), 8)
            events.append(
                FundingRateEvent(
                    event_id=f"fund-{step}-seed{seed}",
                    timestamp_ms=ts,
                    symbol="BTC-USD-PERP",
                    funding_rate=rate_dec,
                    mark_price=mark_dec,
                    index_price=index_dec,
                )
            )

    return [spec], events
