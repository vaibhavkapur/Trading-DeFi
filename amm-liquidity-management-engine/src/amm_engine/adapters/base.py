"""Abstract adapter contract for loading offline pool configs and swap streams."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from ..models import PoolConfig, RebalanceCostModel, SwapEvent, TickRange


@dataclass(frozen=True)
class ScenarioBundle:
    """Self-contained canonical simulation input loaded through an adapter."""

    scenario_id: str
    description: str
    pool_config: PoolConfig
    initial_range: TickRange
    initial_liquidity: Optional[int]
    initial_amount0: Optional[int]
    initial_amount1: Optional[int]
    swaps: Tuple[SwapEvent, ...]
    cost_model: RebalanceCostModel
    metadata: Dict[str, Any]


class MarketDataAdapter(ABC):
    """Boundary interface separating I/O and venue formats from core AMM math."""

    @abstractmethod
    def load_scenario(self, source: str) -> ScenarioBundle:
        """Load and normalize a scenario into canonical exact-integer models."""
