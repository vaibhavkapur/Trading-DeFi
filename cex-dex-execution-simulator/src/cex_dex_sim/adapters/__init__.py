"""Protocol interfaces and offline file/stochastic adapters isolated from core domain math."""

from cex_dex_sim.adapters.file_adapter import (
    load_config,
    load_scenario_fixture,
    run_fixture_file,
    write_json_report,
)
from cex_dex_sim.adapters.mock_stochastic import run_stochastic_sensitivity
from cex_dex_sim.adapters.protocols import (
    CexFeedAdapter,
    DexPoolAdapter,
    GasOracleAdapter,
    ReportExporter,
)

__all__ = [
    "CexFeedAdapter",
    "DexPoolAdapter",
    "GasOracleAdapter",
    "ReportExporter",
    "load_config",
    "load_scenario_fixture",
    "run_fixture_file",
    "write_json_report",
    "run_stochastic_sensitivity",
]
