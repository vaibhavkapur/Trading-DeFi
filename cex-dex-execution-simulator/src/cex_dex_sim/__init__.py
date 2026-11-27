"""CEX-DEX Execution Simulator package.

Offline educational/research simulator comparing cross-venue CEX and DEX execution,
settlement delays, finality states, and inventory risk using exact integer token units.
"""

from cex_dex_sim.errors import (
    ConfigError,
    DecimalMismatchError,
    InsufficientInventoryError,
    InsufficientLiquidityError,
    SchemaValidationError,
    SimError,
    StaleQuoteError,
    UnsupportedInputError,
)

__version__ = "0.1.0"
__schema_version__ = "1.0.0"

__all__ = [
    "__version__",
    "__schema_version__",
    "SimError",
    "ConfigError",
    "SchemaValidationError",
    "DecimalMismatchError",
    "InsufficientInventoryError",
    "InsufficientLiquidityError",
    "StaleQuoteError",
    "UnsupportedInputError",
]
