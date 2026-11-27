use crate::domain::{EngineConfig, ScenarioFixture, SUPPORTED_SCHEMA_VERSION};
use crate::error::{DexError, Result};
use crate::execution::ExecutionReceipt;
use crate::routing::oracle::OracleComparison;
use crate::routing::RouteQuote;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RuntimeMetadata {
    pub crate_name: String,
    pub crate_version: String,
    pub schema_version: String,
    pub target_os: String,
    pub target_arch: String,
    pub offline_mode: bool,
}

impl RuntimeMetadata {
    pub fn current() -> Self {
        Self {
            crate_name: env!("CARGO_PKG_NAME").to_string(),
            crate_version: env!("CARGO_PKG_VERSION").to_string(),
            schema_version: SUPPORTED_SCHEMA_VERSION.to_string(),
            target_os: std::env::consts::OS.to_string(),
            target_arch: std::env::consts::ARCH.to_string(),
            offline_mode: true,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SimulationReport {
    pub metadata: RuntimeMetadata,
    pub fixture_id: String,
    pub config: EngineConfig,
    pub quote: RouteQuote,
    pub execution: ExecutionReceipt,
    pub oracle_comparison: Option<OracleComparison>,
}

pub fn load_config(path: &Path) -> Result<EngineConfig> {
    let raw = fs::read_to_string(path).map_err(|e| {
        DexError::Io(format!(
            "failed to read config '{}': {e}",
            path.display()
        ))
    })?;
    let cfg: EngineConfig = serde_json::from_str(&raw).map_err(|e| {
        DexError::validation(
            "INVALID_CONFIG_JSON",
            format!("failed to parse config '{}': {e}", path.display()),
        )
    })?;
    cfg.validate()?;
    Ok(cfg)
}

pub fn load_fixture(path: &Path) -> Result<ScenarioFixture> {
    let raw = fs::read_to_string(path).map_err(|e| {
        DexError::Io(format!(
            "failed to read fixture '{}': {e}",
            path.display()
        ))
    })?;
    let fixture: ScenarioFixture = serde_json::from_str(&raw).map_err(|e| {
        DexError::validation(
            "INVALID_FIXTURE_JSON",
            format!("failed to parse fixture '{}': {e}", path.display()),
        )
    })?;
    crate::domain::validate_fixture(&fixture)?;
    Ok(fixture)
}

pub fn write_json_pretty<T: Serialize>(path: &Path, value: &T) -> Result<()> {
    if let Some(parent) = path.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent).map_err(|e| {
                DexError::Io(format!(
                    "failed to create directory '{}': {e}",
                    parent.display()
                ))
            })?;
        }
    }
    let json = serde_json::to_string_pretty(value)
        .map_err(|e| DexError::Io(format!("serialization failed: {e}")))?;
    fs::write(path, format!("{json}\n")).map_err(|e| {
        DexError::Io(format!(
            "failed to write output '{}': {e}",
            path.display()
        ))
    })
}
