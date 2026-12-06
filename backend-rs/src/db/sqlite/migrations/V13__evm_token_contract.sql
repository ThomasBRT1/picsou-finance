-- PostgreSQL V166__evm_token_contract: the EVM token discovery cache, one row per ERC-20
-- contract an explorer reported, listed on CoinGecko or not.
CREATE TABLE evm_token_contract (
    network TEXT NOT NULL,
    contract TEXT NOT NULL,
    ticker TEXT,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (network, contract)
);
