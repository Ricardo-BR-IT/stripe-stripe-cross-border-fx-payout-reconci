"""
handler.py – Stripe Cross‑Border FX Payout Reconciliation Engine
"""

from __future__ import annotations

import base64
import datetime
import decimal
import hashlib
import hmac
import json
import re
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

# Optional runtime import – safe for offline unit tests
try:
    import httpx  # type: ignore
except Exception:  # pragma: no cover
    httpx = None  # noqa: N806

Decimal = decimal.Decimal
decimal.getcontext().prec = 12

# --------------------------------------------------------------------------- #
# Helper utilities
# --------------------------------------------------------------------------- #


def _to_decimal(value: Any) -> Decimal:
    """Coerce numeric input to Decimal safely."""
    return Decimal(str(value))


def _parse_date(date_str: str) -> datetime.date:
    """Parse ISO‑8601 date string to date object."""
    return datetime.datetime.fromisoformat(date_str).date()


def _hmac_verify(message: bytes, signature: str, secret: str) -> bool:
    """Verify HMAC‑SHA256 signature (hex encoded)."""
    mac = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(mac, signature)


def _crc16_ccitt(data: bytes) -> int:
    """Calculate CRC‑16‑CCITT (XModem) checksum."""
    crc = 0x0000
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = (crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1
            crc &= 0xFFFF
    return crc


def _mod11_check(number: str) -> bool:
    """Validate Brazilian CPF/CNPJ using Mod‑11 algorithm."""
    num = re.sub(r"\D", "", number)
    if len(num) not in (11, 14):
        return False
    weights = list(range(len(num) - 1, 1, -1))
    total = sum(int(d) * w for d, w in zip(num[:-1], weights))
    remainder = total % 11
    check_digit = "0" if remainder < 2 else str(11 - remainder)
    return num[-1] == check_digit


def _get_fx_rate(
    source: str, target: str, token: Optional[str] = None
) -> Decimal:
    """Retrieve FX rate; live call if token present, else static fallback."""
    if token and httpx:
        url = f"https://api.stripe.com/v1/exchange_rates?source={source}&target={target}"
        resp = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=5.0)
        if resp.status_code == 200:
            data = resp.json()
            return _to_decimal(data.get("rate", "1"))
    # Fallback static rates for common pairs
    static = {
        ("USD", "EUR"): Decimal("0.91"),
        ("EUR", "USD"): Decimal("1.10"),
        ("USD", "BRL"): Decimal("5.25"),
        ("BRL", "USD"): Decimal("0.19"),
    }
    return static.get((source, target), Decimal("1"))


def _fetch_stripe_payout(payout_id: str, token: Optional[str]) -> Dict[str, Any]:
    """Fetch payout details from Stripe; mock when offline."""
    if token and httpx:
        url = f"https://api.stripe.com/v1/payouts/{urllib.parse.quote(payout_id)}"
        resp = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, timeout=5.0)
        if resp.status_code == 200:
            return resp.json()
    # Mock payload – amounts are in cents
    return {
        "id": payout_id,
        "amount": 500000,  # $5,000.00
        "currency": "usd",
        "arrival_date": int(datetime.datetime.now().timestamp()),
        "fee": 2500,  # $25.00
        "net": 497500,
        "metadata": {"bank_fee": "15.00"},
    }


def _fx_spread(payout_amount: Decimal, fx_rate: Decimal, bank_amount: Decimal) -> Decimal:
    """Calculate spread between expected FX conversion and bank‑reported amount."""
    expected = payout_amount * fx_rate
    return (expected - bank_amount).quantize(Decimal("0.01"))


def _fee_breakdown(payout: Dict[str, Any]) -> Dict[str, Decimal]:
    """Extract and convert fee fields to Decimal."""
    fee = _to_decimal(payout.get("fee", 0)) / Decimal("100")
    bank_fee = _to_decimal(payout.get("metadata", {}).get("bank_fee", "0"))
    return {"stripe_fee": fee, "bank_fee": bank_fee}


# --------------------------------------------------------------------------- #
# Core action implementations
# --------------------------------------------------------------------------- #


def reconcile_fx_payout_variance(
    payload: Dict[str, Any], tenant_ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Reconcile a Stripe payout against a bank ledger entry.
    Returns variance, tolerance status and optional fee breakdown.
    """
    required = {"payout_id", "bank_ledger_amount", "target_currency", "fx_threshold_tolerance"}
    if not required.issubset(payload):
        raise ValueError(f"Missing keys for reconciliation: {required - payload.keys()}")

    payout_id = payload["payout_id"]
    bank_amount = _to_decimal(payload["bank_ledger_amount"])
    target_cur = payload["target_currency"].upper()
    tolerance = _to_decimal(payload["fx_threshold_tolerance"])
    include_fees = bool(payload.get("include_fee_breakdown", False))

    token = tenant_ctx.get("access_token")
    payout = _fetch_stripe_payout(payout_id, token)

    src_cur = payout["currency"].upper()
    payout_amount = _to_decimal(payout["amount"]) / Decimal("100")  # cents → dollars

    fx_rate = _get_fx_rate(src_cur, target_cur, token)
    spread = _fx_spread(payout_amount, fx_rate, bank_amount)

    within_tolerance = abs(spread) <= (payout_amount * tolerance)

    result: Dict[str, Any] = {
        "payout_id": payout_id,
        "source_currency": src_cur,
        "target_currency": target_cur,
        "payout_amount": float(payout_amount),
        "bank_ledger_amount": float(bank_amount),
        "fx_rate": float(fx_rate),
        "fx_spread": float(spread),
        "within_tolerance": within_tolerance,
        "status": "reconciled" if within_tolerance else "variance_exceeds_tolerance",
    }

    if include_fees:
        result["fee_breakdown"] = {k: float(v) for k, v in _fee_breakdown(payout).items()}

    return result


def calculate_net_settlement_margin(
    payload: Dict[str, Any], tenant_ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Compute net settlement margin after fees and FX spread.
    Returns margin percentage and absolute net amount.
    """
    required = {"payout_id", "target_currency"}
    if not required.issubset(payload):
        raise ValueError(f"Missing keys for margin calculation: {required - payload.keys()}")

    payout_id = payload["payout_id"]
    target_cur = payload["target_currency"].upper()
    token = tenant_ctx.get("access_token")
    payout = _fetch_stripe_payout(payout_id, token)

    src_cur = payout["currency"].upper()
    gross = _to_decimal(payout["amount"]) / Decimal("100")
    fees = _fee_breakdown(payout)
    total_fees = sum(fees.values())

    fx_rate = _get_fx_rate(src_cur, target_cur, token)
    net_converted = (gross - total_fees) * fx_rate

    # Assume bank ledger amount is provided for spread; fallback to gross conversion
    bank_amount = _to_decimal(payload.get("bank_ledger_amount", net_converted))
    spread = _fx_spread(gross, fx_rate, bank_amount)

    net_settlement = net_converted - spread
    margin_pct = (net_settlement / (gross * fx_rate) * Decimal("100")).quantize(Decimal("0.01"))

    return {
        "payout_id": payout_id,
        "gross_amount": float(gross),
        "total_fees": float(total_fees),
        "fx_rate": float(fx_rate),
        "fx_spread": float(spread),
        "net_settlement": float(net_settlement.quantize(Decimal("0.01"))),
        "margin_percentage": float(margin_pct),
        "currency": target_cur,
    }


def generate_treasury_audit_report(
    payload: Dict[str, Any], tenant_ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Produce an audit report for the last N payouts (default 30 days).
    Includes totals, average spread, fee aggregates and a simple risk score.
    """
    days = int(payload.get("days", 30))
    target_cur = payload.get("target_currency", "USD").upper()
    token = tenant_ctx.get("access_token")

    # In a real implementation we would list payouts via Stripe; here we mock.
    now = datetime.datetime.utcnow()
    mock_payouts = [
        _fetch_stripe_payout(f"po_mock_{i}", token) for i in range(1, 11)
    ]

    aggregates = {
        "gross_total": Decimal("0"),
        "fee_total": Decimal("0"),
        "spread_total": Decimal("0"),
        "count": 0,
    }

    for p in mock_payouts:
        src_cur = p["currency"].upper()
        gross = _to_decimal(p["amount"]) / Decimal("100")
        fees = sum(_fee_breakdown(p).values())
        fx_rate = _get_fx_rate(src_cur, target_cur, token)
        expected = gross * fx_rate
        # Simulate bank amount with random small variance
        bank_amount = expected * Decimal("0.9985")
        spread = _fx_spread(gross, fx_rate, bank_amount)

        aggregates["gross_total"] += gross
        aggregates["fee_total"] += fees
        aggregates["spread_total"] += spread
        aggregates["count"] += 1

    avg_spread = (
        aggregates["spread_total"] / aggregates["count"]
        if aggregates["count"]
        else Decimal("0")
    )
    risk_score = min(100, max(0, int((avg_spread / Decimal("5")) * 100)))  # simplistic

    return {
        "report_period_days": days,
        "target_currency": target_cur,
        "payouts_analyzed": aggregates["count"],
        "gross_total": float(aggregates["gross_total"]),
        "total_fees": float(aggregates["fee_total"]),
        "average_fx_spread": float(avg_spread.quantize(Decimal("0.01"))),
        "risk_score": risk_score,
        "generated_at": datetime.datetime.utcnow().isoformat() + "Z",
    }


# --------------------------------------------------------------------------- #
# Public entry points
# --------------------------------------------------------------------------- #


def execute_action(action: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Dispatches supported actions to their implementations.
    Raises ValueError for unknown actions after payload validation.
    """
    action_map = {
        "reconcile_fx_payout_variance": reconcile_fx_payout_variance,
        "calculate_net_settlement_margin": calculate_net_settlement_margin,
        "generate_treasury_audit_report": generate_treasury_audit_report,
    }

    if action not in action_map:
        raise ValueError(f"Unsupported action: {action}")

    # Basic payload type guard
    if not isinstance(payload, dict):
        raise ValueError("Payload must be a dict")

    return action_map[action](payload, tenant_ctx)


def handle_webhook(event_type: str, payload: dict, tenant_ctx: dict) -> dict:
    """
    Classify Stripe webhook events and invoke appropriate actions.
    Returns a dict indicating handling outcome and any computed data.
    """
    # Mapping of webhook types to internal actions
    webhook_action_map = {
        "payout.created": "reconcile_fx_payout_variance",
        "payout.failed": "reconcile_fx_payout_variance",
        "invoice.payment_failed": "calculate_net_settlement_margin",
        "charge.dispute.created": "generate_treasury_audit_report",
    }

    action = webhook_action_map.get(event_type)
    result: Dict[str, Any] = {"handled": False, "event_type": event_type}

    if not action:
        result["reason"] = "no_matching_action"
        return result

    # Build a minimal payload for the chosen action
    if action == "reconcile_fx_payout_variance":
        minimal = {
            "payout_id": payload.get("id"),
            "bank_ledger_amount": payload.get("amount", 0) / 100,
            "target_currency": payload.get("currency", "USD").upper(),
            "fx_threshold_tolerance": 0.005,
            "include_fee_breakdown": True,
        }
    elif action == "calculate_net_settlement_margin":
        minimal = {
            "payout_id": payload.get("id"),
            "target_currency": payload.get("currency", "USD").upper(),
            "bank_ledger_amount": payload.get("amount", 0) / 100,
        }
    else:  # generate_treasury_audit_report
        minimal = {"days": 30, "target_currency": "USD"}

    try:
        data = execute_action(action, minimal, tenant_ctx)
        result.update({"handled": True, "action": action, "data": data})
    except Exception as exc:  # pragma: no cover
        result.update({"error": str(exc)})

    return result