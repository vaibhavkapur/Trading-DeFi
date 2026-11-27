"""Discrete-event simulation engine, scheduler backends, and analytics."""

from cex_dex_sim.engine.analytics import compare_simulation_runs, summarize_run_metrics
from cex_dex_sim.engine.scheduler import EventScheduler, create_scheduler, is_simpy_available
from cex_dex_sim.engine.simulator import ExecutionSimulator, SimulationResult

__all__ = [
    "EventScheduler",
    "create_scheduler",
    "is_simpy_available",
    "ExecutionSimulator",
    "SimulationResult",
    "summarize_run_metrics",
    "compare_simulation_runs",
]
