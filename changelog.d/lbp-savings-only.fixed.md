- **La Banque Postale syncs again for savings-only customers (#840).** A customer without a
  current account no longer gets "the La Banque Postale site format changed": the bank's
  "no current account" page is recognised, and a product the connector does not import, such
  as a life-insurance contract, is listed as unsupported instead of blocking the sync. A page
  that still does not parse now logs which page and which markup it lacked, without any
  account data.
