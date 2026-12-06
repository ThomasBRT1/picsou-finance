-- EVM token discovery cache (SQLite counterpart: V13__evm_token_contract.sql).
--
-- One row per ERC-20 contract an explorer reported in a wallet: whether CoinGecko lists it
-- (ticker set to its registry ticker) or not (null, re-checked after a while). A listed contract
-- stays listed, so a CoinGecko outage never drops a discovered token from a wallet.
CREATE TABLE evm_token_contract (
    network      VARCHAR(32)  NOT NULL,
    contract     VARCHAR(42)  NOT NULL,
    ticker       VARCHAR(64),
    checked_at   TIMESTAMPTZ  NOT NULL,
    PRIMARY KEY (network, contract)
);
