"""Pure-domain concentrated-liquidity AMM pool state machine (zero I/O).

Handles:
- Position minting, burning, and fee collection with exact integer base units.
- Multi-tick swap replay with Uniswap v3 tick-crossing fee-growth-outside flipping.
- Exact inventory valuation, impermanent loss, and HODL benchmark calculation.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from .errors import AMMStateError, AMMValidationError
from .math_clmm import (
    MAX_SQRT_RATIO,
    MAX_TICK,
    MIN_SQRT_RATIO,
    MIN_TICK,
    Q128,
    add_uint256,
    compute_fee_growth_inside,
    compute_fees_owed,
    compute_swap_step,
    get_amounts_for_liquidity,
    mul_div,
    sqrt_price_x96_to_price,
    sqrt_price_x96_to_tick,
    sub_uint256,
    tick_to_sqrt_price_x96,
)
from .models import (
    PoolConfig,
    PositionState,
    SwapEvent,
    SwapExecutionResult,
    TickInfo,
    TickRange,
)
from .validation import validate_pool_config, validate_swap_event, validate_tick_range


class ConcentratedLiquidityPool:
    """Deterministic single-pool concentrated-liquidity state machine."""

    def __init__(self, config: PoolConfig) -> None:
        validate_pool_config(config)
        self.config = config
        self.sqrt_price_x96: int = config.initial_sqrt_price_x96
        self.tick: int = sqrt_price_x96_to_tick(self.sqrt_price_x96)
        self.active_liquidity: int = config.background_liquidity
        self.fee_growth_global_0_x128: int = 0
        self.fee_growth_global_1_x128: int = 0
        self.ticks: Dict[int, TickInfo] = {}
        self.positions: Dict[str, PositionState] = {}
        self._last_timestamp_s: Optional[int] = None
        self._last_block_number: Optional[int] = None

    @property
    def human_price(self) -> Decimal:
        """Current pool price in human units of token1 per 1 token0."""
        return sqrt_price_x96_to_price(
            self.sqrt_price_x96,
            self.config.token0.decimals,
            self.config.token1.decimals,
        )

    def value_in_token1(self, amount0: int, amount1: int, price: Optional[Decimal] = None) -> Decimal:
        """Mark exact integer base-unit balances (amount0, amount1) in human token1 units."""
        p = self.human_price if price is None else price
        return self.config.token0.to_human(amount0) * p + self.config.token1.to_human(amount1)

    def _update_tick(self, tick: int, liquidity_delta: int, *, upper: bool) -> None:
        info = self.ticks.get(tick)
        if info is None:
            info = TickInfo()
            self.ticks[tick] = info

        liquidity_gross_before = info.liquidity_gross
        liquidity_gross_after = liquidity_gross_before + liquidity_delta
        if liquidity_gross_after < 0:
            raise AMMStateError(
                f"Tick {tick} liquidity_gross underflow",
                code="TICK_LIQUIDITY_UNDERFLOW",
                details={"tick": tick, "before": liquidity_gross_before, "delta": liquidity_delta},
            )

        if liquidity_gross_before == 0 and liquidity_gross_after > 0:
            # Uniswap v3 initialization convention
            if tick <= self.tick:
                info.fee_growth_outside_0_x128 = self.fee_growth_global_0_x128
                info.fee_growth_outside_1_x128 = self.fee_growth_global_1_x128
            else:
                info.fee_growth_outside_0_x128 = 0
                info.fee_growth_outside_1_x128 = 0
            info.initialized = True

        info.liquidity_gross = liquidity_gross_after
        if upper:
            info.liquidity_net -= liquidity_delta
        else:
            info.liquidity_net += liquidity_delta

        if info.liquidity_gross == 0:
            del self.ticks[tick]

    def _get_fee_growth_inside(self, tick_range: TickRange) -> Tuple[int, int]:
        lower_info = self.ticks.get(tick_range.tick_lower, TickInfo())
        upper_info = self.ticks.get(tick_range.tick_upper, TickInfo())
        fg0 = compute_fee_growth_inside(
            self.tick,
            tick_range.tick_lower,
            tick_range.tick_upper,
            self.fee_growth_global_0_x128,
            lower_info.fee_growth_outside_0_x128,
            upper_info.fee_growth_outside_0_x128,
        )
        fg1 = compute_fee_growth_inside(
            self.tick,
            tick_range.tick_lower,
            tick_range.tick_upper,
            self.fee_growth_global_1_x128,
            lower_info.fee_growth_outside_1_x128,
            upper_info.fee_growth_outside_1_x128,
        )
        return fg0, fg1

    def _refresh_position_fees(self, position: PositionState) -> None:
        if not position.active or position.liquidity == 0:
            return
        fg0, fg1 = self._get_fee_growth_inside(position.tick_range)
        owed0 = compute_fees_owed(fg0, position.fee_growth_inside_0_last_x128, position.liquidity)
        owed1 = compute_fees_owed(fg1, position.fee_growth_inside_1_last_x128, position.liquidity)
        position.tokens_owed_0 += owed0
        position.tokens_owed_1 += owed1
        position.fee_growth_inside_0_last_x128 = fg0
        position.fee_growth_inside_1_last_x128 = fg1

    def mint_position(
        self,
        position_id: str,
        tick_range: TickRange,
        liquidity: int,
    ) -> Tuple[PositionState, int, int]:
        """Mint a new concentrated-liquidity position.

        Returns:
            (position_state, amount0_deposited, amount1_deposited) with protocol-favorable round-up.
        """
        if position_id in self.positions:
            raise AMMStateError(
                f"Position '{position_id}' already exists",
                code="DUPLICATE_POSITION",
                details={"position_id": position_id},
            )
        if not isinstance(liquidity, int) or isinstance(liquidity, bool) or liquidity <= 0:
            raise AMMValidationError(
                "Mint liquidity must be a strictly positive integer",
                code="INVALID_LIQUIDITY",
                details={"liquidity": repr(liquidity)},
            )
        validate_tick_range(tick_range, self.config.tick_spacing)

        self._update_tick(tick_range.tick_lower, liquidity, upper=False)
        self._update_tick(tick_range.tick_upper, liquidity, upper=True)

        fg0, fg1 = self._get_fee_growth_inside(tick_range)

        if tick_range.contains_tick(self.tick):
            self.active_liquidity += liquidity

        sqrt_lower = tick_to_sqrt_price_x96(tick_range.tick_lower)
        sqrt_upper = tick_to_sqrt_price_x96(tick_range.tick_upper)
        amount0, amount1 = get_amounts_for_liquidity(
            self.sqrt_price_x96, sqrt_lower, sqrt_upper, liquidity, round_up=True
        )

        pos = PositionState(
            position_id=position_id,
            tick_range=tick_range,
            liquidity=liquidity,
            fee_growth_inside_0_last_x128=fg0,
            fee_growth_inside_1_last_x128=fg1,
            deposited_0=amount0,
            deposited_1=amount1,
            active=True,
        )
        self.positions[position_id] = pos
        return pos, amount0, amount1

    def get_position_amounts(self, position_id: str) -> Tuple[int, int]:
        """Return current withdrawable principal (amount0, amount1) for a position (round-down)."""
        pos = self._get_position(position_id)
        if pos.liquidity == 0:
            return 0, 0
        sqrt_lower = tick_to_sqrt_price_x96(pos.tick_range.tick_lower)
        sqrt_upper = tick_to_sqrt_price_x96(pos.tick_range.tick_upper)
        return get_amounts_for_liquidity(
            self.sqrt_price_x96, sqrt_lower, sqrt_upper, pos.liquidity, round_up=False
        )

    def get_position_uncollected_fees(self, position_id: str) -> Tuple[int, int]:
        """Peek exact uncollected fees (fee0, fee1) without mutating pool state."""
        pos = self._get_position(position_id)
        if not pos.active or pos.liquidity == 0:
            return pos.tokens_owed_0, pos.tokens_owed_1
        fg0, fg1 = self._get_fee_growth_inside(pos.tick_range)
        pending0 = compute_fees_owed(fg0, pos.fee_growth_inside_0_last_x128, pos.liquidity)
        pending1 = compute_fees_owed(fg1, pos.fee_growth_inside_1_last_x128, pos.liquidity)
        return pos.tokens_owed_0 + pending0, pos.tokens_owed_1 + pending1

    def collect_fees(self, position_id: str) -> Tuple[int, int]:
        """Accrue and collect all currently owed fees for a position."""
        pos = self._get_position(position_id)
        self._refresh_position_fees(pos)
        fee0 = pos.tokens_owed_0
        fee1 = pos.tokens_owed_1
        pos.tokens_owed_0 = 0
        pos.tokens_owed_1 = 0
        pos.collected_fees_0 += fee0
        pos.collected_fees_1 += fee1
        return fee0, fee1

    def burn_position(
        self,
        position_id: str,
        liquidity_to_burn: Optional[int] = None,
    ) -> Tuple[int, int]:
        """Burn liquidity from a position and return principal (amount0, amount1) (round-down)."""
        pos = self._get_position(position_id)
        burn_liq = pos.liquidity if liquidity_to_burn is None else liquidity_to_burn
        if burn_liq <= 0 or burn_liq > pos.liquidity:
            raise AMMValidationError(
                "Invalid liquidity_to_burn",
                code="INVALID_BURN_LIQUIDITY",
                details={"position_id": position_id, "requested": burn_liq, "available": pos.liquidity},
            )

        self._refresh_position_fees(pos)

        sqrt_lower = tick_to_sqrt_price_x96(pos.tick_range.tick_lower)
        sqrt_upper = tick_to_sqrt_price_x96(pos.tick_range.tick_upper)
        amount0, amount1 = get_amounts_for_liquidity(
            self.sqrt_price_x96, sqrt_lower, sqrt_upper, burn_liq, round_up=False
        )

        if pos.tick_range.contains_tick(self.tick):
            self.active_liquidity -= burn_liq
            if self.active_liquidity < 0:
                raise AMMStateError("Active liquidity underflow during burn", code="ACTIVE_LIQUIDITY_UNDERFLOW")

        self._update_tick(pos.tick_range.tick_lower, -burn_liq, upper=False)
        self._update_tick(pos.tick_range.tick_upper, -burn_liq, upper=True)

        pos.liquidity -= burn_liq
        if pos.liquidity == 0:
            pos.active = False

        return amount0, amount1

    def _next_initialized_tick(self, zero_for_one: bool) -> Tuple[int, bool]:
        if zero_for_one:
            candidates = [t for t in self.ticks.keys() if t <= self.tick]
            if candidates:
                return max(candidates), True
            return MIN_TICK, False
        else:
            candidates = [t for t in self.ticks.keys() if t > self.tick]
            if candidates:
                return min(candidates), True
            return MAX_TICK, False

    def _cross_tick(self, tick: int, zero_for_one: bool) -> None:
        info = self.ticks[tick]
        info.fee_growth_outside_0_x128 = sub_uint256(
            self.fee_growth_global_0_x128, info.fee_growth_outside_0_x128
        )
        info.fee_growth_outside_1_x128 = sub_uint256(
            self.fee_growth_global_1_x128, info.fee_growth_outside_1_x128
        )
        liquidity_net = -info.liquidity_net if zero_for_one else info.liquidity_net
        self.active_liquidity += liquidity_net
        if self.active_liquidity < 0:
            raise AMMStateError(
                f"Active liquidity became negative when crossing tick {tick}",
                code="ACTIVE_LIQUIDITY_UNDERFLOW",
                details={"tick": tick, "active_liquidity": self.active_liquidity},
            )

    def apply_swap(self, event: SwapEvent) -> SwapExecutionResult:
        """Replay a single canonical SwapEvent through the pool with multi-tick crossing."""
        validate_swap_event(
            event,
            require_finalized=self.config.require_finalized,
            prev_timestamp_s=self._last_timestamp_s,
            prev_block_number=self._last_block_number,
        )

        zero_for_one = event.zero_for_one
        sqrt_price_limit = event.sqrt_price_limit_x96
        if sqrt_price_limit == 0:
            sqrt_price_limit = MIN_SQRT_RATIO + 1 if zero_for_one else MAX_SQRT_RATIO - 1
        else:
            if zero_for_one and not (MIN_SQRT_RATIO <= sqrt_price_limit < self.sqrt_price_x96):
                raise AMMValidationError(
                    "Invalid sqrt_price_limit_x96 for zero_for_one swap",
                    code="INVALID_PRICE_LIMIT",
                    details={
                        "event_id": event.event_id,
                        "limit": str(sqrt_price_limit),
                        "current": str(self.sqrt_price_x96),
                    },
                )
            if not zero_for_one and not (self.sqrt_price_x96 < sqrt_price_limit < MAX_SQRT_RATIO):
                raise AMMValidationError(
                    "Invalid sqrt_price_limit_x96 for one_for_zero swap",
                    code="INVALID_PRICE_LIMIT",
                    details={
                        "event_id": event.event_id,
                        "limit": str(sqrt_price_limit),
                        "current": str(self.sqrt_price_x96),
                    },
                )

        sqrt_price_before = self.sqrt_price_x96
        tick_before = self.tick
        amount_remaining = event.amount_in
        total_amount_in_consumed = 0
        total_amount_out = 0
        total_fee_amount = 0
        ticks_crossed: List[int] = []
        steps_executed = 0

        # Safety bound prevents pathological loops on malformed states
        max_steps = max(len(self.ticks) * 4 + 32, 64)

        while amount_remaining > 0 and self.sqrt_price_x96 != sqrt_price_limit:
            steps_executed += 1
            if steps_executed > max_steps:
                raise AMMStateError(
                    f"Swap {event.event_id} exceeded maximum tick-step guard ({max_steps})",
                    code="SWAP_STEP_LIMIT_EXCEEDED",
                )

            tick_next, is_initialized = self._next_initialized_tick(zero_for_one)
            sqrt_price_next_tick = tick_to_sqrt_price_x96(tick_next)

            if zero_for_one:
                step_target = max(sqrt_price_limit, sqrt_price_next_tick)
            else:
                step_target = min(sqrt_price_limit, sqrt_price_next_tick)

            # If active_liquidity is 0 and there is no initialized tick left in direction, stop cleanly
            if self.active_liquidity == 0 and not is_initialized:
                break

            sqrt_next, step_in, step_out, step_fee = compute_swap_step(
                self.sqrt_price_x96,
                step_target,
                self.active_liquidity,
                amount_remaining,
                self.config.fee_pips,
            )

            self.sqrt_price_x96 = sqrt_next
            consumed_step = step_in + step_fee
            if consumed_step > amount_remaining:
                # Defensive guard for 1-wei ceiling on fee when hitting exact boundary
                step_fee = max(0, amount_remaining - step_in)
                consumed_step = step_in + step_fee
            amount_remaining -= consumed_step
            total_amount_in_consumed += consumed_step
            total_amount_out += step_out
            total_fee_amount += step_fee

            if self.active_liquidity > 0 and step_fee > 0:
                delta_fee_growth = mul_div(step_fee, Q128, self.active_liquidity)
                if zero_for_one:
                    self.fee_growth_global_0_x128 = add_uint256(
                        self.fee_growth_global_0_x128, delta_fee_growth
                    )
                else:
                    self.fee_growth_global_1_x128 = add_uint256(
                        self.fee_growth_global_1_x128, delta_fee_growth
                    )

            if self.sqrt_price_x96 == sqrt_price_next_tick:
                if is_initialized:
                    self._cross_tick(tick_next, zero_for_one)
                    ticks_crossed.append(tick_next)
                self.tick = tick_next - 1 if zero_for_one else tick_next
                if not is_initialized:
                    # Hit MIN_TICK or MAX_TICK boundary
                    break
            else:
                self.tick = sqrt_price_x96_to_tick(self.sqrt_price_x96)
                # Swap did not reach step_target (either hit limit or exhausted input)
                if consumed_step == 0:
                    break

        self._last_timestamp_s = event.timestamp_s
        self._last_block_number = event.block_number

        return SwapExecutionResult(
            event_id=event.event_id,
            zero_for_one=zero_for_one,
            amount_in_consumed=total_amount_in_consumed,
            amount_out=total_amount_out,
            fee_amount=total_fee_amount,
            sqrt_price_before_x96=sqrt_price_before,
            sqrt_price_after_x96=self.sqrt_price_x96,
            tick_before=tick_before,
            tick_after=self.tick,
            ticks_crossed=tuple(ticks_crossed),
            steps_executed=steps_executed,
        )

    def _get_position(self, position_id: str) -> PositionState:
        pos = self.positions.get(position_id)
        if pos is None:
            raise AMMStateError(
                f"Unknown position_id '{position_id}'",
                code="UNKNOWN_POSITION",
                details={"position_id": position_id},
            )
        return pos
