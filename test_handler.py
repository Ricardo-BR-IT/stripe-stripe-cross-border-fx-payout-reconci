import pytest
from handler import execute_action, handle_webhook

def test_reconcile_fx_payout_variance_invariants():
    payload = {
        "payout_id": "po_1Nq8x2Lkd92kLp09",
        "bank_ledger_amount": 4850.25,
        "target_currency": "EUR",
        "fx_threshold_tolerance": 0.005,
        "include_fee_breakdown": True,
        "reconciliation_date": "2023-10-27"
    }
    ctx = {"access_token": None}
    result = execute_action("reconcile_fx_payout_variance", payload, ctx)
    
    assert result["payout_id"] == "po_1Nq8x2Lkd92kLp09"
    assert result["source_currency"] == "USD"
    assert result["target_currency"] == "EUR"
    assert isinstance(result["payout_amount"], float)
    assert "fee_breakdown" in result
    assert result["fee_breakdown"]["stripe_fee"] == 25.0
    assert result["fee_breakdown"]["bank_fee"] == 15.0
    assert isinstance(result["within_tolerance"], bool)

def test_secondary_actions_edge_cases():
    ctx = {"access_token": None}
    
    # Margin calculation with high bank fee
    margin_payload = {
        "payout_id": "po_test_001",
        "target_currency": "BRL",
        "bank_ledger_amount": 2000.00
    }
    margin = execute_action("calculate_net_settlement_margin", margin_payload, ctx)
    assert margin["margin_percentage"] < 100.0
    assert margin["currency"] == "BRL"
    
    # Audit report with custom days
    audit_payload = {"days": 7, "target_currency": "USD"}
    audit = execute_action("generate_treasury_audit_report", audit_payload, ctx)
    assert audit["report_period_days"] == 7
    assert audit["payouts_analyzed"] == 10
    assert 0 <= audit["risk_score"] <= 100

def test_handle_webhook_integration():
    webhook_payload = {
        "id": "po_webhook_123",
        "amount": 500000,
        "currency": "usd"
    }
    result = handle_webhook("payout.created", webhook_payload, {})
    
    assert result["handled"] is True
    assert result["action"] == "reconcile_fx_payout_variance"
    assert result["data"]["payout_id"] == "po_webhook_123"
    
    # Test unhandled event
    unhandled = handle_webhook("customer.deleted", {}, {})
    assert unhandled["handled"] is False
    assert unhandled["reason"] == "no_matching_action"

def test_boundary_and_invalid_resilience():
    # Missing required keys
    with pytest.raises(ValueError, match="Missing keys"):
        execute_action("reconcile_fx_payout_variance", {}, {})
        
    # Invalid action
    with pytest.raises(ValueError, match="Unsupported action"):
        execute_action("invalid_action", {}, {})
        
    # Non-dict payload
    with pytest.raises(ValueError, match="Payload must be a dict"):
        execute_action("reconcile_fx_payout_variance", "not_a_dict", {})
        
    # Zero/Negative values
    payload = {
        "payout_id": "po_zero",
        "bank_ledger_amount": 0,
        "target_currency": "USD",
        "fx_threshold_tolerance": 0.0
    }
    res = execute_action("reconcile_fx_payout_variance", payload, {})
    assert res["payout_amount"] == 5000.0
    assert res["within_tolerance"] is False # Spread will be large vs 0 tolerance