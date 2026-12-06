# ADR: Discover EVM tokens through keyless Blockscout, kept only when CoinGecko lists them

> Date: 2026-12-06
> Status: ✅ Active

## Context

An EVM wallet only tracked the native coins and a curated list of stablecoins per network
([EVM multichain wallets](./2026-07-17-evm-multichain-wallets.md)). Anything else a user holds
(a DeFi token, a memecoin, a liquid-staking token) was invisible, so the wallet understated
net worth and the only fix was a code change per token. That ADR deferred discovery because the
explorer it evaluated (Etherscan V2) needs an API key, which breaks the keyless convention of
the wallet adapters. Discovery also has a second problem: every address receives airdropped spam
tokens, often named after real coins, which must never be valued.

## Decision

On the networks that have a public, keyless Blockscout instance (Ethereum, Polygon, Arbitrum,
Optimism, Base), the EVM adapter asks `GET /api/v2/addresses/{address}/token-balances` for every
ERC-20 the address holds. A reported contract becomes a holding only when CoinGecko lists that
exact contract (`GET /coins/{platform}/contract/{contract}`); its CoinGecko symbol is learned into
`crypto_asset` (source `AUTO`) and prices it like any other coin. Each contract's verdict is kept
in a new `evm_token_contract` table: a listed contract forever, an unlisted one for seven days, an
undecided one (CoinGecko rate-limited or unreachable) not at all. At most eight new contracts per
network are asked per sync, the ones the explorer knows a market rate for first. An explorer
failure falls back to reading the already-listed contracts over RPC; a 404 (address unknown to
the explorer) means no token. BNB Chain and Avalanche keep the curated
list only, having no keyless Blockscout.

## Alternatives considered

### Etherscan V2 (one key, every chain)

- **Pros**: one API covers all networks including BNB Chain and Avalanche.
- **Cons**: needs a user-provided API key; the free tier limits the token-list endpoint.

### Index Transfer logs over the RPC (`eth_getLogs`)

- **Pros**: no new host, keyless.
- **Cons**: public RPCs cap the block range, so a full history scan is thousands of calls per
  network per sync; slow and fragile.

### Accept every token the explorer reports, filtered by its market rate

- **Pros**: no CoinGecko call per contract.
- **Cons**: spam clones often carry a symbol of a real coin; pricing by symbol would value them at
  that coin's price. Only the contract identifies a coin.

## Reasoning

Blockscout is keyless and answers the whole token list in one call per network, so the wallet
stays configuration-free. Matching by contract on CoinGecko is the only spam filter that cannot
be fooled by a symbol, and it gives the CoinGecko id the price service already uses. The verdict
cache keeps CoinGecko calls to new contracts only, and remembering listed contracts for good means
a CoinGecko outage never prunes a discovered holding.

## Trade-offs accepted

- A new token is valued on the first sync only if CoinGecko answers; otherwise on a later one.
- A token whose CoinGecko symbol is already taken in `crypto_asset` by another coin (bridged
  coins) is tracked as `SYMBOL.<network>`, a separate holding; a symbol Yahoo quotes as a security
  is never learned, so such a token is not tracked.
- During a Blockscout outage, only contracts already known to be listed are read (over RPC); a
  token first bought during the outage appears once the explorer is back.
- Balances beyond 28 significant digits lose their least significant digits.
- BNB Chain and Avalanche still need a curated entry per token.

## Consequences

- Five `EVM_*_EXPLORER_URL` sync URLs (overridable for tests).
- `evm_token_contract` table: PostgreSQL `V166`, SQLite `V13`.
- `WalletPrices::identify_token` seam, implemented by `PriceService::identify_contract`.

## Supersedes

Refines the "No automatic token discovery" consequence of
[EVM multichain wallets](./2026-07-17-evm-multichain-wallets.md).
