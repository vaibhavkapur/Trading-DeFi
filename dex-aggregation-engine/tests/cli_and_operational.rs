use std::process::Command;

fn bin_path() -> &'static str {
    env!("CARGO_BIN_EXE_dex-agg")
}

#[test]
fn cli_rejects_missing_config_and_invalid_fixture_with_non_zero_exit() {
    let missing_cfg = Command::new(bin_path())
        .args([
            "quote",
            "--fixture",
            "data/fixtures/hand_calculated.json",
            "--config",
            "config/nonexistent.json",
        ])
        .output()
        .expect("spawn dex-agg");
    assert!(!missing_cfg.status.success());
    let stderr = String::from_utf8_lossy(&missing_cfg.stderr);
    assert!(stderr.contains("failed to read config"), "stderr={stderr}");

    let invalid_fix = Command::new(bin_path())
        .args(["quote", "--fixture", "data/fixtures/invalid_zero_amount.json"])
        .output()
        .expect("spawn dex-agg");
    assert!(!invalid_fix.status.success());
    let stderr2 = String::from_utf8_lossy(&invalid_fix.stderr);
    assert!(stderr2.contains("ZERO_AMOUNT_IN"), "stderr={stderr2}");
}

#[test]
fn cli_simulate_and_replay_roundtrip_is_deterministic() {
    let tmp_report = std::env::temp_dir().join("dex_agg_test_replay_report.json");
    let _ = std::fs::remove_file(&tmp_report);

    let sim_out = Command::new(bin_path())
        .args([
            "simulate",
            "--fixture",
            "data/fixtures/small_graph_oracle.json",
            "--config",
            "config/oracle_check.json",
            "--oracle",
            "--tolerance-bps",
            "1",
            "--out",
            tmp_report.to_str().unwrap(),
        ])
        .output()
        .expect("spawn simulate");
    assert!(
        sim_out.status.success(),
        "simulate failed: {}",
        String::from_utf8_lossy(&sim_out.stderr)
    );

    let replay_out = Command::new(bin_path())
        .args([
            "replay",
            "--report",
            tmp_report.to_str().unwrap(),
            "--fixture",
            "data/fixtures/small_graph_oracle.json",
        ])
        .output()
        .expect("spawn replay");
    assert!(
        replay_out.status.success(),
        "replay failed: {}",
        String::from_utf8_lossy(&replay_out.stderr)
    );
    let stdout = String::from_utf8_lossy(&replay_out.stdout);
    assert!(stdout.contains("REPLAY_OK"), "stdout={stdout}");

    let _ = std::fs::remove_file(&tmp_report);
}
