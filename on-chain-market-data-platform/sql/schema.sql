-- PostgreSQL reference schema for On-Chain Market Data Platform
-- Offline educational/research prototype; live PostgreSQL deployment is optional
-- and out of scope for sandbox verification.

CREATE TABLE IF NOT EXISTS tokens (
    chain_id        BIGINT       NOT NULL,
    address         TEXT         NOT NULL,
    symbol          TEXT         NOT NULL,
    name            TEXT         NOT NULL,
    decimals        SMALLINT     NOT NULL CHECK (decimals >= 0 AND decimals <= 36),
    metadata_ver    TEXT         NOT NULL,
    PRIMARY KEY (chain_id, address)
);

CREATE TABLE IF NOT EXISTS pools (
    chain_id        BIGINT       NOT NULL,
    address         TEXT         NOT NULL,
    protocol        TEXT         NOT NULL,
    abi_version     TEXT         NOT NULL,
    token0_address  TEXT         NOT NULL,
    token1_address  TEXT         NOT NULL,
    fee_tier_bps    INTEGER      NOT NULL CHECK (fee_tier_bps >= 0),
    PRIMARY KEY (chain_id, address),
    FOREIGN KEY (chain_id, token0_address) REFERENCES tokens(chain_id, address),
    FOREIGN KEY (chain_id, token1_address) REFERENCES tokens(chain_id, address)
);

CREATE TABLE IF NOT EXISTS blocks (
    chain_id         BIGINT      NOT NULL,
    block_hash       TEXT        NOT NULL,
    block_number     BIGINT      NOT NULL CHECK (block_number >= 0),
    parent_hash      TEXT        NOT NULL,
    block_timestamp  BIGINT      NOT NULL CHECK (block_timestamp >= 0),
    is_canonical     BOOLEAN     NOT NULL DEFAULT TRUE,
    finality_status  TEXT        NOT NULL CHECK (finality_status IN ('PROVISIONAL', 'SAFE', 'FINALIZED', 'ORPHANED')),
    ingested_seq     BIGINT      NOT NULL,
    PRIMARY KEY (chain_id, block_hash)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_blocks_canonical_height
    ON blocks (chain_id, block_number)
    WHERE is_canonical = TRUE;

CREATE TABLE IF NOT EXISTS normalized_swaps (
    event_id          TEXT        PRIMARY KEY,
    chain_id          BIGINT      NOT NULL,
    block_number      BIGINT      NOT NULL,
    block_hash        TEXT        NOT NULL,
    block_timestamp   BIGINT      NOT NULL,
    tx_hash           TEXT        NOT NULL,
    tx_index          INTEGER     NOT NULL,
    log_index         INTEGER     NOT NULL,
    pool_address      TEXT        NOT NULL,
    protocol          TEXT        NOT NULL,
    abi_version       TEXT        NOT NULL,
    sender            TEXT        NOT NULL,
    recipient         TEXT        NOT NULL,
    token_in_address  TEXT        NOT NULL,
    token_in_symbol   TEXT        NOT NULL,
    token_in_decimals SMALLINT    NOT NULL,
    amount_in_raw     NUMERIC(78, 0) NOT NULL,
    amount_in_decimal TEXT        NOT NULL,
    token_out_address TEXT        NOT NULL,
    token_out_symbol  TEXT        NOT NULL,
    token_out_decimals SMALLINT   NOT NULL,
    amount_out_raw    NUMERIC(78, 0) NOT NULL,
    amount_out_decimal TEXT       NOT NULL,
    sqrt_price_x96    NUMERIC(78, 0),
    liquidity_after   NUMERIC(78, 0),
    tick              INTEGER,
    is_canonical      BOOLEAN     NOT NULL DEFAULT TRUE,
    finality_status   TEXT        NOT NULL CHECK (finality_status IN ('PROVISIONAL', 'SAFE', 'FINALIZED', 'ORPHANED')),
    source_id         TEXT        NOT NULL,
    schema_version    TEXT        NOT NULL,
    ingested_seq      BIGINT      NOT NULL,
    UNIQUE (chain_id, block_hash, tx_hash, log_index)
);

CREATE INDEX IF NOT EXISTS idx_swaps_query
    ON normalized_swaps (chain_id, is_canonical, block_number, tx_index, log_index);

CREATE TABLE IF NOT EXISTS normalized_liquidity_events (
    event_id          TEXT        PRIMARY KEY,
    chain_id          BIGINT      NOT NULL,
    block_number      BIGINT      NOT NULL,
    block_hash        TEXT        NOT NULL,
    block_timestamp   BIGINT      NOT NULL,
    tx_hash           TEXT        NOT NULL,
    tx_index          INTEGER     NOT NULL,
    log_index         INTEGER     NOT NULL,
    pool_address      TEXT        NOT NULL,
    protocol          TEXT        NOT NULL,
    abi_version       TEXT        NOT NULL,
    action            TEXT        NOT NULL CHECK (action IN ('MINT', 'BURN')),
    owner             TEXT        NOT NULL,
    tick_lower        INTEGER,
    tick_upper        INTEGER,
    liquidity_delta   NUMERIC(78, 0),
    token0_address    TEXT        NOT NULL,
    token0_symbol     TEXT        NOT NULL,
    token0_decimals   SMALLINT    NOT NULL,
    amount0_raw       NUMERIC(78, 0) NOT NULL,
    amount0_decimal   TEXT        NOT NULL,
    token1_address    TEXT        NOT NULL,
    token1_symbol     TEXT        NOT NULL,
    token1_decimals   SMALLINT    NOT NULL,
    amount1_raw       NUMERIC(78, 0) NOT NULL,
    amount1_decimal   TEXT        NOT NULL,
    is_canonical      BOOLEAN     NOT NULL DEFAULT TRUE,
    finality_status   TEXT        NOT NULL CHECK (finality_status IN ('PROVISIONAL', 'SAFE', 'FINALIZED', 'ORPHANED')),
    source_id         TEXT        NOT NULL,
    schema_version    TEXT        NOT NULL,
    ingested_seq      BIGINT      NOT NULL,
    UNIQUE (chain_id, block_hash, tx_hash, log_index)
);

CREATE INDEX IF NOT EXISTS idx_liquidity_query
    ON normalized_liquidity_events (chain_id, is_canonical, block_number, tx_index, log_index);

CREATE TABLE IF NOT EXISTS checkpoints (
    chain_id            BIGINT    PRIMARY KEY,
    last_block_number   BIGINT    NOT NULL,
    last_block_hash     TEXT      NOT NULL,
    finalized_block     BIGINT    NOT NULL,
    safe_block          BIGINT    NOT NULL,
    next_ingested_seq   BIGINT    NOT NULL,
    updated_at_unix     BIGINT    NOT NULL
);

CREATE TABLE IF NOT EXISTS reorg_events (
    reorg_id            TEXT      PRIMARY KEY,
    chain_id            BIGINT    NOT NULL,
    common_ancestor_num BIGINT    NOT NULL,
    common_ancestor_hash TEXT     NOT NULL,
    old_head_number     BIGINT    NOT NULL,
    old_head_hash       TEXT      NOT NULL,
    new_head_number     BIGINT    NOT NULL,
    new_head_hash       TEXT      NOT NULL,
    rolled_back_blocks  INTEGER   NOT NULL,
    rolled_back_events  INTEGER   NOT NULL,
    recorded_seq        BIGINT    NOT NULL
);
