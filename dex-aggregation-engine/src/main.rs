use dex_aggregation_engine::io::{
    load_config, load_fixture, write_json_pretty, RuntimeMetadata, SimulationReport,
};
use dex_aggregation_engine::{
    compare_router_to_oracle, AtomicExecutionSimulator, EngineConfig, MarketState, Router,
};
use serde::Serialize;
use std::env;
use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Instant;

fn print_usage() {
    eprintln!(
        "dex-agg — Offline DEX Aggregation Engine & Atomic Execution Simulator

USAGE:
  dex-agg quote        --fixture <path> [--config <path>] [--out <path>]
  dex-agg simulate     --fixture <path> [--config <path>] [--oracle] [--tolerance-bps <n>] [--out <path>]
  dex-agg oracle-check --fixture <path> [--config <path>] [--tolerance-bps <n>] [--out <path>]
  dex-agg benchmark    --fixture <path> [--config <path>] [--iterations <n>] [--out <path>]
  dex-agg replay       --report  <path> --fixture <path>

FLAGS:
  --fixture <path>        Path to JSON scenario fixture
  --config <path>         Path to EngineConfig JSON (optional; defaults to built-in v1.0.0 defaults)
  --out <path>            Write machine-readable JSON output to file (always prints summary to stdout)
  --oracle                Also run exhaustive small-graph oracle comparison during simulate
  --tolerance-bps <n>     Max allowed shortfall vs oracle in bps (default: 1)
  --iterations <n>        Number of deterministic quote iterations for benchmark (default: 25)
  --report <path>         Previously saved SimulationReport JSON to verify deterministic replay
"
    );
}

#[derive(Debug, Serialize)]
struct BenchmarkReport {
    metadata: RuntimeMetadata,
    fixture_id: String,
    config: EngineConfig,
    iterations: usize,
    quote_id: String,
    gross_amount_out: u128,
    gas_cost_out_units: u128,
    net_amount_out: u128,
    min_amount_out: u128,
    total_gas_units: u64,
    legs_count: usize,
    mean_latency_us: u64,
    min_latency_us: u64,
    max_latency_us: u64,
    deterministic_across_runs: bool,
}

fn parse_flag(args: &[String], name: &str) -> Option<String> {
    args.windows(2).find(|w| w[0] == name).map(|w| w[1].clone())
}

fn has_flag(args: &[String], name: &str) -> bool {
    args.iter().any(|a| a == name)
}

fn run() -> Result<(), String> {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 || has_flag(&args[1..], "--help") || has_flag(&args[1..], "-h") {
        print_usage();
        return Ok(());
    }

    let cmd = args[1].as_str();
    let rest = &args[2..];

    let config = match parse_flag(rest, "--config") {
        Some(path) => load_config(&PathBuf::from(path)).map_err(|e| e.to_string())?,
        None => EngineConfig::default(),
    };
    let out_path = parse_flag(rest, "--out").map(PathBuf::from);

    match cmd {
        "quote" => {
            let fixture_path = parse_flag(rest, "--fixture")
                .ok_or_else(|| "missing required --fixture <path>".to_string())?;
            let fixture = load_fixture(&PathBuf::from(fixture_path)).map_err(|e| e.to_string())?;
            let market = MarketState::from_fixture(&fixture).map_err(|e| e.to_string())?;
            let quote = Router::new()
                .quote(&market, &fixture.request, &config)
                .map_err(|e| e.to_string())?;
            if let Some(p) = &out_path {
                write_json_pretty(p, &quote).map_err(|e| e.to_string())?;
            }
            println!(
                "{}",
                serde_json::to_string_pretty(&quote).map_err(|e| e.to_string())?
            );
            Ok(())
        }
        "simulate" => {
            let fixture_path = parse_flag(rest, "--fixture")
                .ok_or_else(|| "missing required --fixture <path>".to_string())?;
            let with_oracle = has_flag(rest, "--oracle");
            let tol_bps: u32 = parse_flag(rest, "--tolerance-bps")
                .map(|s| s.parse().map_err(|e| format!("invalid --tolerance-bps: {e}")))
                .transpose()?
                .unwrap_or(1);

            let fixture = load_fixture(&PathBuf::from(fixture_path)).map_err(|e| e.to_string())?;
            let mut market = MarketState::from_fixture(&fixture).map_err(|e| e.to_string())?;
            let router = Router::new();
            let quote = router
                .quote(&market, &fixture.request, &config)
                .map_err(|e| e.to_string())?;

            let oracle_comparison = if with_oracle {
                Some(
                    compare_router_to_oracle(&market, &fixture.request, &config, tol_bps)
                        .map_err(|e| e.to_string())?,
                )
            } else {
                None
            };

            let exec_chain = market.chain_state.clone();
            let sim = AtomicExecutionSimulator::new();
            let execution = sim
                .execute(
                    &mut market,
                    &quote,
                    &exec_chain,
                    &fixture.request.gas_quote,
                    &config,
                )
                .map_err(|e| e.to_string())?;

            let report = SimulationReport {
                metadata: RuntimeMetadata::current(),
                fixture_id: fixture.fixture_id,
                config,
                quote,
                execution,
                oracle_comparison,
            };
            if let Some(p) = &out_path {
                write_json_pretty(p, &report).map_err(|e| e.to_string())?;
            }
            println!(
                "{}",
                serde_json::to_string_pretty(&report).map_err(|e| e.to_string())?
            );
            Ok(())
        }
        "oracle-check" => {
            let fixture_path = parse_flag(rest, "--fixture")
                .ok_or_else(|| "missing required --fixture <path>".to_string())?;
            let tol_bps: u32 = parse_flag(rest, "--tolerance-bps")
                .map(|s| s.parse().map_err(|e| format!("invalid --tolerance-bps: {e}")))
                .transpose()?
                .unwrap_or(1);
            let fixture = load_fixture(&PathBuf::from(fixture_path)).map_err(|e| e.to_string())?;
            let market = MarketState::from_fixture(&fixture).map_err(|e| e.to_string())?;
            let cmp = compare_router_to_oracle(&market, &fixture.request, &config, tol_bps)
                .map_err(|e| e.to_string())?;
            if let Some(p) = &out_path {
                write_json_pretty(p, &cmp).map_err(|e| e.to_string())?;
            }
            println!(
                "{}",
                serde_json::to_string_pretty(&cmp).map_err(|e| e.to_string())?
            );
            if !cmp.within_tolerance {
                return Err(format!(
                    "oracle check failed: shortfall {} bps > tolerance {} bps",
                    cmp.net_out_shortfall_bps, cmp.tolerance_bps
                ));
            }
            Ok(())
        }
        "benchmark" => {
            let fixture_path = parse_flag(rest, "--fixture")
                .ok_or_else(|| "missing required --fixture <path>".to_string())?;
            let iterations: usize = parse_flag(rest, "--iterations")
                .map(|s| s.parse().map_err(|e| format!("invalid --iterations: {e}")))
                .transpose()?
                .unwrap_or(25);
            if iterations == 0 {
                return Err("--iterations must be >= 1".to_string());
            }
            let fixture = load_fixture(&PathBuf::from(fixture_path)).map_err(|e| e.to_string())?;
            let market = MarketState::from_fixture(&fixture).map_err(|e| e.to_string())?;
            let router = Router::new();

            let mut latencies = Vec::with_capacity(iterations);
            let mut baseline_quote = None;
            let mut deterministic = true;

            for _ in 0..iterations {
                let start = Instant::now();
                let q = router
                    .quote(&market, &fixture.request, &config)
                    .map_err(|e| e.to_string())?;
                latencies.push(start.elapsed().as_micros() as u64);
                match &baseline_quote {
                    None => baseline_quote = Some(q),
                    Some(prev) => {
                        if prev != &q {
                            deterministic = false;
                        }
                    }
                }
            }

            let q = baseline_quote.expect("iterations >= 1");
            let min_us = *latencies.iter().min().unwrap_or(&0);
            let max_us = *latencies.iter().max().unwrap_or(&0);
            let mean_us = latencies.iter().sum::<u64>() / (iterations as u64);

            let bench = BenchmarkReport {
                metadata: RuntimeMetadata::current(),
                fixture_id: fixture.fixture_id,
                config,
                iterations,
                quote_id: q.quote_id,
                gross_amount_out: q.gross_amount_out,
                gas_cost_out_units: q.gas_cost_out_units,
                net_amount_out: q.net_amount_out,
                min_amount_out: q.min_amount_out,
                total_gas_units: q.gas_summary.total_gas_units,
                legs_count: q.legs.len(),
                mean_latency_us: mean_us,
                min_latency_us: min_us,
                max_latency_us: max_us,
                deterministic_across_runs: deterministic,
            };
            if let Some(p) = &out_path {
                write_json_pretty(p, &bench).map_err(|e| e.to_string())?;
            }
            println!(
                "{}",
                serde_json::to_string_pretty(&bench).map_err(|e| e.to_string())?
            );
            if !deterministic {
                return Err("benchmark detected non-deterministic outputs across runs".into());
            }
            Ok(())
        }
        "replay" => {
            let report_path = parse_flag(rest, "--report")
                .ok_or_else(|| "missing required --report <path>".to_string())?;
            let fixture_path = parse_flag(rest, "--fixture")
                .ok_or_else(|| "missing required --fixture <path>".to_string())?;
            let raw_report = std::fs::read_to_string(&report_path)
                .map_err(|e| format!("failed to read report '{report_path}': {e}"))?;
            let prior: SimulationReport = serde_json::from_str(&raw_report)
                .map_err(|e| format!("failed to parse report '{report_path}': {e}"))?;
            let fixture = load_fixture(&PathBuf::from(fixture_path)).map_err(|e| e.to_string())?;
            let mut market = MarketState::from_fixture(&fixture).map_err(|e| e.to_string())?;

            let replayed_quote = Router::new()
                .quote(&market, &fixture.request, &prior.config)
                .map_err(|e| e.to_string())?;
            let exec_chain = market.chain_state.clone();
            let replayed_exec = AtomicExecutionSimulator::new()
                .execute(
                    &mut market,
                    &replayed_quote,
                    &exec_chain,
                    &fixture.request.gas_quote,
                    &prior.config,
                )
                .map_err(|e| e.to_string())?;

            if replayed_quote != prior.quote || replayed_exec != prior.execution {
                return Err(format!(
                    "replay mismatch: prior quote_id={} exec_id={} vs replayed quote_id={} exec_id={}",
                    prior.quote.quote_id,
                    prior.execution.execution_id,
                    replayed_quote.quote_id,
                    replayed_exec.execution_id
                ));
            }
            println!(
                "REPLAY_OK quote_id={} execution_id={} net_amount_out={}",
                replayed_quote.quote_id,
                replayed_exec.execution_id,
                replayed_exec.realized_net_out
            );
            Ok(())
        }
        other => {
            print_usage();
            Err(format!("unknown subcommand '{other}'"))
        }
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(msg) => {
            eprintln!("error: {msg}");
            ExitCode::FAILURE
        }
    }
}
