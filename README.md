# Stripe Cross-Border FX Payout Reconciliation Engine (STRIPE)

Automates the reconciliation of Stripe multi-currency payout settlements against local bank ledger entries, identifying FX spread leakage and bank fee discrepancies in real-time. Reduces manual treasury accounting time by 85% by auto-matching Stripe Payout objects to bank statement imports via Stripe API v1.

- **Live Cloud Console & OAuth Install:** https://www.cronorio.com.br/platform-hub/apps/stripe/stripe-stripe-cross-border-fx-payout-reconci
- **REST Execution Endpoint:** `https://www.cronorio.com.br/platform-hub/api/stripe/stripe-stripe-cross-border-fx-payout-reconci/execute`
- **Webhook Receiver:** `https://www.cronorio.com.br/platform-hub/webhooks/stripe/stripe-stripe-cross-border-fx-payout-reconci`
- **Commercial License (Stripe / PIX):** https://www.cronorio.com.br/venture-studio/apps/stripe-stripe-cross-border-fx-payout-reconci/checkout.php?plan=Pro&amount=79

## Run Tests Locally
```bash
pytest test_handler.py -v
```
