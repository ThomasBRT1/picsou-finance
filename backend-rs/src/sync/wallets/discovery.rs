//! EVM token discovery: the ERC-20 tokens a public Blockscout explorer reports at an address,
//! kept only when CoinGecko lists their contract (airdropped spam and clones never are).
//!
//! An explorer failure fails the sync, as a native-balance failure does: a discovered token
//! silently missing would be pruned from the wallet and understate its value. Each contract's
//! verdict is remembered in evm_token_contract: a listed one for good, so a CoinGecko outage never
//! drops it; an unlisted one for a week; an undecided one (CoinGecko unreachable or rate-limited)
//! not at all, so it is asked again on the next sync.

use std::collections::HashMap;

use chrono::{DateTime, Utc};
use rust_decimal::Decimal;
use serde_json::Value;

use super::prices::TokenListing;
use super::rpc::{self, WalletBalance, WalletError, as_text};
use crate::AppState;

/// A heavily airdropped address can list hundreds of tokens in one answer.
const MAX_EXPLORER_BYTES: usize = 4 * 1024 * 1024;
/// New contracts asked of CoinGecko per network and sync; the rest wait for the next sync.
const MAX_LOOKUPS_PER_SYNC: usize = 8;
/// How long an unlisted contract stays unlisted before CoinGecko is asked again.
const UNLISTED_RECHECK: chrono::Duration = chrono::Duration::days(7);
const MAX_RETRIES: u32 = 2;
/// Blockscout builds the whole list per request: slower than an RPC call.
const EXPLORER_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(30);
const RETRY_BACKOFF: std::time::Duration = std::time::Duration::from_millis(200);
/// Decimal keeps 28 significant digits; a larger raw balance loses its last digits.
const MAX_DIGITS: usize = 28;

/// A network's discovery source.
pub struct Discovery {
    /// The config.sync_url name of its Blockscout explorer.
    pub explorer_key: &'static str,
    /// CoinGecko's asset-platform id for the network.
    pub platform: &'static str,
}

/// One ERC-20 the explorer reported with a positive balance.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Reported {
    contract: String,
    amount: Decimal,
    /// The explorer knows a market rate for it: asked of CoinGecko before the others.
    has_rate: bool,
}

/// The listed tokens held at `address` on one network, skipping the curated `known` contracts
/// (already read over RPC). `network` keys the verdict cache.
pub async fn discover(
    state: &AppState,
    network: &str,
    display_name: &str,
    discovery: &Discovery,
    known: &[&str],
    address: &str,
) -> Result<Vec<WalletBalance>, WalletError> {
    let mut reported = fetch_reported(state, display_name, discovery, address).await?;
    reported.retain(|t| !known.iter().any(|k| k.eq_ignore_ascii_case(&t.contract)));
    if reported.is_empty() {
        return Ok(Vec::new());
    }
    let mut verdicts = cached_verdicts(state, network).await?;
    let now = state.clock.now();

    // Contracts with a market rate first: real coins get a lookup slot before airdropped dust.
    reported.sort_by_key(|t| !t.has_rate);
    let mut lookups = 0;
    let mut balances = Vec::new();
    for token in reported {
        let ticker = match verdicts.remove(&token.contract) {
            Some((Some(ticker), _)) => Some(ticker),
            Some((None, checked_at)) if now < checked_at + UNLISTED_RECHECK => None,
            _ if lookups >= MAX_LOOKUPS_PER_SYNC => None,
            _ => {
                lookups += 1;
                let listing = state
                    .sync
                    .wallets
                    .prices()
                    .identify_token(discovery.platform, &token.contract)
                    .await;
                let ticker = match listing {
                    TokenListing::Listed(ticker) => Some(ticker),
                    TokenListing::Unlisted => None,
                    TokenListing::Undecided => continue,
                };
                remember(state, network, &token.contract, ticker.as_deref(), now).await?;
                ticker
            }
        };
        if let Some(ticker) = ticker {
            balances.push(WalletBalance {
                symbol: ticker,
                amount: token.amount,
            });
        }
    }
    Ok(balances)
}

async fn fetch_reported(
    state: &AppState,
    display_name: &str,
    discovery: &Discovery,
    address: &str,
) -> Result<Vec<Reported>, WalletError> {
    let context = format!("{display_name} token discovery");
    let url = format!(
        "{}/api/v2/addresses/{address}/token-balances",
        state
            .config
            .sync_url(discovery.explorer_key)
            .trim_end_matches('/')
    );
    // Transport failures are retried as the RPC calls are; an answer is never retried.
    let mut attempt = 0;
    let body = loop {
        match get_token_list(state, &url).await {
            Ok(Some(body)) => break body,
            // Blockscout answers 404 for an address it has never seen on its network.
            Ok(None) => return Ok(Vec::new()),
            Err(e) if attempt >= MAX_RETRIES => {
                return Err(WalletError::rpc(format!("{context}: {}", e.0)));
            }
            Err(_) => {
                tokio::time::sleep(RETRY_BACKOFF * 2u32.pow(attempt)).await;
                attempt += 1;
            }
        }
    };
    let Some(items) = body.as_array() else {
        return Err(WalletError::rpc(format!(
            "{context}: answer is not a token list"
        )));
    };
    Ok(items.iter().filter_map(reported_token).collect())
}

/// One explorer GET: None for a 404 (nothing held there), the parsed body otherwise.
async fn get_token_list(state: &AppState, url: &str) -> Result<Option<Value>, rpc::CallError> {
    let response = state
        .http
        .get(url)
        .header("Accept", "application/json")
        .timeout(EXPLORER_TIMEOUT)
        .send()
        .await
        .map_err(|e| rpc::CallError(rpc::describe(&e)))?;
    if response.status() == reqwest::StatusCode::NOT_FOUND {
        return Ok(None);
    }
    let response = response
        .error_for_status()
        .map_err(|e| rpc::CallError(rpc::describe(&e)))?;
    match rpc::read_json(response, MAX_EXPLORER_BYTES).await? {
        Some(body) => Ok(Some(body)),
        None => Err(rpc::CallError("empty answer".to_owned())),
    }
}

/// The contracts of `network` known to be listed, with their ticker: what an explorer outage
/// still reads over RPC, so a held token is neither dropped nor pruned.
pub async fn listed_contracts(
    state: &AppState,
    network: &str,
) -> Result<Vec<(String, String)>, WalletError> {
    Ok(cached_verdicts(state, network)
        .await?
        .into_iter()
        .filter_map(|(contract, (ticker, _))| ticker.map(|t| (contract, t)))
        .collect())
}

/// An ERC-20 entry with a usable contract, decimals and positive value; anything else (NFTs,
/// malformed or empty entries) is not a fungible balance and is left out.
fn reported_token(item: &Value) -> Option<Reported> {
    let token = item.get("token")?;
    if let Some(kind) = token.get("type").and_then(Value::as_str)
        && kind != "ERC-20"
    {
        return None;
    }
    let contract = ["address_hash", "address"]
        .iter()
        .find_map(|key| token.get(*key).and_then(Value::as_str))?
        .to_ascii_lowercase();
    if !is_contract(&contract) {
        return None;
    }
    let decimals: u32 = as_text(token.get("decimals")?).trim().parse().ok()?;
    let amount = token_amount(&as_text(item.get("value")?), decimals)?;
    if amount <= Decimal::ZERO {
        return None;
    }
    let has_rate = token
        .get("exchange_rate")
        .is_some_and(|rate| !rate.is_null());
    Some(Reported {
        contract,
        amount,
        has_rate,
    })
}

fn is_contract(contract: &str) -> bool {
    contract.len() == 42
        && contract.starts_with("0x")
        && contract[2..].bytes().all(|b| b.is_ascii_hexdigit())
}

/// raw / 10^decimals from the explorer's decimal string. A raw value beyond Decimal's 28 digits
/// (memecoin balances, 18 decimals) drops its least significant digits; one whose whole part
/// alone exceeds them is unreadable.
fn token_amount(raw: &str, decimals: u32) -> Option<Decimal> {
    let raw = raw.trim();
    if raw.is_empty() || !raw.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let digits = raw.trim_start_matches('0');
    if digits.is_empty() {
        return Some(Decimal::ZERO);
    }
    let decimals = usize::try_from(decimals).ok()?;
    let dropped = digits
        .len()
        .saturating_sub(MAX_DIGITS)
        .max(decimals.saturating_sub(MAX_DIGITS));
    if dropped > decimals || dropped >= digits.len() {
        return None;
    }
    let kept: i128 = digits[..digits.len() - dropped].parse().ok()?;
    let scale = u32::try_from(decimals - dropped).ok()?;
    Decimal::try_from_i128_with_scale(kept, scale)
        .ok()
        .map(|d| d.normalize())
}

async fn cached_verdicts(
    state: &AppState,
    network: &str,
) -> Result<HashMap<String, (Option<String>, DateTime<Utc>)>, WalletError> {
    let rows: Vec<(String, Option<String>, DateTime<Utc>)> = crate::db::query_as(
        "SELECT contract, ticker, checked_at FROM evm_token_contract WHERE network = $1",
    )
    .bind(network)
    .fetch_all(&state.db)
    .await
    .map_err(|e| WalletError::unexpected(format!("token discovery cache: {e}")))?;
    Ok(rows
        .into_iter()
        .map(|(contract, ticker, at)| (contract, (ticker, at)))
        .collect())
}

async fn remember(
    state: &AppState,
    network: &str,
    contract: &str,
    ticker: Option<&str>,
    now: DateTime<Utc>,
) -> Result<(), WalletError> {
    crate::db::query(
        "INSERT INTO evm_token_contract (network, contract, ticker, checked_at) \
         VALUES ($1, $2, $3, $4) \
         ON CONFLICT (network, contract) DO UPDATE SET ticker = $3, checked_at = $4",
    )
    .bind(network)
    .bind(contract)
    .bind(ticker)
    .bind(now)
    .execute(&state.db)
    .await
    .map(|_| ())
    .map_err(|e| WalletError::unexpected(format!("token discovery cache: {e}")))
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn amount(raw: &str, decimals: u32) -> Option<String> {
        token_amount(raw, decimals).map(|d| d.to_string())
    }

    #[test]
    fn scales_the_raw_value_by_its_decimals() {
        assert_eq!(amount("1500000", 6).as_deref(), Some("1.5"));
        assert_eq!(amount("0", 18).as_deref(), Some("0"));
        assert_eq!(amount("42", 0).as_deref(), Some("42"));
        assert_eq!(amount("12a", 6), None);
        assert_eq!(amount("", 6), None);
        assert_eq!(amount("-5", 6), None);
    }

    #[test]
    fn keeps_memecoin_sized_balances_by_dropping_their_last_digits() {
        // 3,000,000,000,000 tokens at 18 decimals: 31 digits.
        let raw = format!("3{}", "0".repeat(30));
        assert_eq!(amount(&raw, 18).as_deref(), Some("3000000000000"));
        let raw = format!("1234567890123456789012345678901{}", "");
        assert_eq!(
            amount(&raw, 18).as_deref(),
            Some("1234567890123.456789012345678")
        );
        // A whole part alone beyond 28 digits is unreadable, not truncated.
        assert_eq!(amount(&"9".repeat(40), 2), None);
        // More decimals than Decimal holds.
        assert_eq!(amount("5", 30).as_deref(), None);
        assert_eq!(
            amount(&format!("5{}", "0".repeat(29)), 30).as_deref(),
            Some("0.5")
        );
    }

    #[test]
    fn reads_erc20_entries_and_leaves_out_the_rest() {
        let erc20 = json!({
            "token": {"address_hash": "0xABCDEF0123456789ABCDEF0123456789ABCDEF01", "decimals": "6",
                      "type": "ERC-20", "exchange_rate": "1.01"},
            "value": "2500000"
        });
        assert_eq!(
            reported_token(&erc20),
            Some(Reported {
                contract: "0xabcdef0123456789abcdef0123456789abcdef01".to_owned(),
                amount: "2.5".parse().unwrap(),
                has_rate: true,
            })
        );
        let older = json!({
            "token": {"address": "0xabcdef0123456789abcdef0123456789abcdef01", "decimals": 18,
                      "exchange_rate": null},
            "value": "1000000000000000000"
        });
        assert!(reported_token(&older).is_some_and(|t| !t.has_rate));
        let nft = json!({"token": {"address_hash": "0xabcdef0123456789abcdef0123456789abcdef01",
                                   "decimals": null, "type": "ERC-721"}, "value": "1"});
        assert_eq!(reported_token(&nft), None);
        let empty = json!({"token": {"address_hash": "0xabcdef0123456789abcdef0123456789abcdef01",
                                     "decimals": "6", "type": "ERC-20"}, "value": "0"});
        assert_eq!(reported_token(&empty), None);
        let bad = json!({"token": {"address_hash": "0xnope", "decimals": "6"}, "value": "1"});
        assert_eq!(reported_token(&bad), None);
    }
}
