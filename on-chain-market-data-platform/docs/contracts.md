# Data Contracts — On-Chain Market Data Platform

**Schema Version:** `1.0.0`

## 1. Input Contracts

### 1.1 Token Metadata (`TokenMetadata`)
| Field | Type | Constraints / Units |
|---|---|---|
| `chain_id` | `uint64` | Required, `> 0` (e.g., `1` for Ethereum synthetic) |
| `address` | `string` | Required, 20-byte `0x`-prefixed hex (normalized lowercase) |
| `symbol` | `string` | Required, non-empty ASCII ticker |
| `name` | `string` | Descriptive token name |
| `decimals` | `uint8` | Required, `0 <= decimals <= 36` (`> 36` returns `ErrUnsupportedDecimals`) |
| `metadata_version` | `string` | SemVer string (defaults to `"1.0.0"`) |

### 1.2 Pool Metadata (`PoolMetadata`)
| Field | Type | Constraints |
|---|---|---|
| `chain_id` | `uint64` | Required, must match engine `chain_id` |
| `address` | `string` | Required, 20-byte `0x`-prefixed hex |
| `protocol` | `string` | `"uniswap_v2"` or `"uniswap_v3"` |
| `abi_version` | `string` | `"uniswap-v2-pair@1.0.0"` or `"uniswap-v3-pool@1.0.0"` |
| `token0_address` | `string` | Registered token address, `!= token1_address` |
| `token1_address` | `string` | Registered token address |
| `fee_tier_bps` | `uint32` | Non-negative fee tier in basis points |

### 1.3 Raw Block & Receipt Logs (`RawBlock`, `RawLog`)
- `hash` and `parent_hash`: 32-byte `0x`-prefixed hex; `hash != parent_hash`.
- `timestamp`: Unix epoch seconds (`uint64`, `> 0`, UTC block header timestamp semantics).
- `logs[]`: Each log must satisfy `log.chain_id == block.chain_id`, `log.block_number == block.number`, `log.block_hash == block.hash`, valid 20-byte `address`, valid 32-byte `transaction_hash`, non-empty `topics[]` (each 32-byte hex), and even-length `0x`-prefixed `data`.
- Optional `abi_version` on `RawLog`: if provided, must match the registered pool's `abi_version` or decoding fails with `ErrABIMismatch`.

### 1.4 Supported ABI Versions & Topic0 Registry
| ABI Version | Event | Canonical Solidity Signature | Keccak-256 `topic0` |
|---|---|---|---|
| `uniswap-v2-pair@1.0.0` | `Swap` | `Swap(address,uint256,uint256,uint256,uint256,address)` | `0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822` |
| `uniswap-v2-pair@1.0.0` | `Mint` | `Mint(address,uint256,uint256)` | `0x4c209b5fc8ad50758f13e2e1088ba56a560dff690a1c6fef26394f4c03821c4f` |
| `uniswap-v2-pair@1.0.0` | `Burn` | `Burn(address,uint256,uint256,address)` | `0xdccd412f0b1252819cb1fd330b93224ca42612892bb3f4f789976e6d81936496` |
| `uniswap-v3-pool@1.0.0` | `Swap` | `Swap(address,address,int256,int256,uint160,uint128,int24)` | `0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67` |
| `uniswap-v3-pool@1.0.0` | `Mint` | `Mint(address,address,int24,int24,uint128,uint256,uint256)` | `0x7a53080ba414158be7ec69b987b5fb7d07dee101fe85488f0853ae16239d0bde` |
| `uniswap-v3-pool@1.0.0` | `Burn` | `Burn(address,int24,int24,uint128,uint256,uint256)` | `0x0c396cd989a39f4459b5fa1aed6a9a8dcdbc45908acfd67e028cd568da98982c` |

## 2. Output Contracts

### 2.1 Deterministic Identifiers
- **Event ID:** `{chain_id}:{block_hash}:{tx_hash}:{log_index}:{schema_version}`
- **Reorg ID:** `reorg:{chain_id}:{common_ancestor_number}:{old_head_hash[:10]}->{new_head_hash[:10]}`

### 2.2 Normalized Swap (`NormalizedSwap`)
- Exact integer base units: `amount_in_raw`, `amount_out_raw`, optional `sqrt_price_x96`, `liquidity_after` (base-10 integer strings).
- Exact fixed-point decimal strings: `amount_in_decimal`, `amount_out_decimal` (formatted with exact `token.decimals` fractional digits, or integer string when `decimals == 0`).
- Optional `tick` (`int32`, Uniswap V3 only).
- Embedded `provenance`: `chain_id`, `block_number`, `block_hash`, `block_timestamp` (UTC Unix seconds), `tx_hash`, `tx_index`, `log_index`, `contract_address`, `protocol`, `abi_version`, `finality_status`, `is_canonical`, `source_id`, `schema_version`, `ingested_seq`.

### 2.3 Normalized Liquidity Event (`NormalizedLiquidityEvent`)
- `action`: `"MINT"` or `"BURN"`.
- `owner`: 20-byte lowercase hex address.
- `amount0_raw`, `amount0_decimal`, `amount1_raw`, `amount1_decimal` (exact units).
- Optional V3 fields: `tick_lower`, `tick_upper`, `liquidity_delta`.
- Embedded `provenance` identical to `NormalizedSwap`.

### 2.4 Freshness & Completeness Metrics (`FreshnessMetrics`)
- `block_lag`: `max(0, source_latest_block - canonical_head_number)`
- `time_lag_seconds`: `reference_now_unix - canonical_head.timestamp`
- `completeness_ratio`: `indexed_canonical_count / (canonical_head_number - first_block_number + 1)`
- `blocks_per_second`, `events_per_second`: observed processing throughput.

## 3. Validation & Domain Errors

| Sentinel Error | Code Example | Trigger Condition |
|---|---|---|
| `ErrInvalidInput` | `CHAIN_ID_MISMATCH`, `AMBIGUOUS_SWAP` | Invalid chain ID, mismatched block/log metadata, or dual-sided zero swap |
| `ErrInvalidHex` / `ErrInvalidAddress` / `ErrInvalidHash` | `INVALID_HEX` | Missing `0x`, odd length, non-hex chars, wrong byte width |
| `ErrUnsupportedDecimals` | `UNSUPPORTED_DECIMALS` | Token decimals `> 36` |
| `ErrABIMismatch` | `ABI_VERSION_MISMATCH`, `PAYLOAD_LENGTH_MISMATCH` | Log ABI version mismatch, V2/V3 topic mismatch, truncated data, or integer overflow |
| `ErrUnknownTopic` / `ErrUnknownPool` / `ErrUnknownToken` | `UNKNOWN_TOPIC` | Unregistered event topic0, contract address, or token |
| `ErrMissingBlock` | `MISSING_BLOCK_GAP` | Incoming `block.number > head + 1` |
| `ErrParentHashMismatch` | `PARENT_HASH_MISMATCH` | Block parent hash does not match any canonical ancestor |
| `ErrReorgDepthExceeded` | `REORG_DEPTH_EXCEEDED` | Rollback depth `> max_reorg_depth` |
| `ErrFinalizedReorg` | `FINALIZED_REORG_REJECTED` | Reorg attempts to roll back a `FINALIZED` block |
| `ErrCheckpointCorrupt` | `CHECKPOINT_CHECKSUM_MISMATCH` | Tampered SHA-256 checksum, bad JSON, or inconsistent head |
| `ErrConfigMissing` | `CONFIG_READ_ERROR`, `UNSUPPORTED_IN_OFFLINE_MODE` | Missing config file, invalid settings, or disabled live DB/broker flags |

## 4. Fixture Inventory (`data/fixtures/`)

| File | Category | Coverage |
|---|---|---|
| `reference_chain.json` | Valid reference | 5 canonical blocks, V2/V3 Swaps, Mints, Burns, USDC (6), WBTC (8), WETH (18) |
| `expected_reference.json` | Hand-calculated oracle | Exact expected event IDs, decimals, finality labels, and pool aggregates |
| `reorg_scenario.json` | Reorg + duplicate boundary | 2-block reorg (`201A/202A -> 201B/202B/203B`) + intra-block duplicate log |
| `abi_mismatch_and_decimals.json` | Boundary & negative | 0-decimal (`ZDEC`), 24-decimal (`HI24`), ABI version mismatch, truncated payload |
| `invalid_inputs.json` | Invalid contract inputs | 37-decimal token, short hash, mismatched `chain_id`, unknown `topic0` |
