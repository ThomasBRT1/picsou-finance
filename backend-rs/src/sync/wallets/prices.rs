//! The price seam: PriceService.refreshPrices, owned by track T4 (market).

use std::collections::{BTreeSet, HashMap};

use async_trait::async_trait;
use chrono::NaiveDate;
use rust_decimal::Decimal;

#[async_trait]
pub trait WalletPrices: Send + Sync {
    /// PriceService.refreshPrices: live EUR prices by upper-cased ticker (cache, then providers),
    /// recording today's price_snapshot for what it fetched. A ticker nothing prices is absent.
    async fn refresh_prices(
        &self,
        tickers: &BTreeSet<String>,
        today: NaiveDate,
    ) -> HashMap<String, Decimal>;

    /// The ticker of the coin listed at an ERC-20 contract on a CoinGecko asset platform
    /// (`ethereum`, `polygon-pos`...), registering it for pricing. Without a listing source
    /// nothing is decided.
    async fn identify_token(&self, _platform: &str, _contract: &str) -> TokenListing {
        TokenListing::Undecided
    }
}

/// Whether a discovered token contract is a coin worth tracking.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TokenListing {
    /// A listed coin, priced under this upper-cased ticker.
    Listed(String),
    /// Not listed (spam, airdropped dust, a clone): never tracked.
    Unlisted,
    /// The listing source could not be asked: decided on a later sync.
    Undecided,
}

/// refreshPrices with every provider unreachable and an empty cache: only EUR has a price.
#[derive(Debug, Clone, Copy, Default)]
pub struct NoLivePrices;

#[async_trait]
impl WalletPrices for NoLivePrices {
    async fn refresh_prices(
        &self,
        tickers: &BTreeSet<String>,
        _today: NaiveDate,
    ) -> HashMap<String, Decimal> {
        tickers
            .iter()
            .map(|t| t.to_uppercase())
            .filter(|t| t == "EUR")
            .map(|t| (t, Decimal::ONE))
            .collect()
    }
}
