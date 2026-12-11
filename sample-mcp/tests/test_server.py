"""Focused unit and HTTP integration tests for the sample-mcp FastMCP server."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from server import (
    SERVICE_NAME,
    calculate_discount,
    create_app,
    get_product_catalog,
    issue_refund,
    lookup_order,
    reset_demo_state,
)

MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


@pytest.fixture(autouse=True)
def _clean_demo_state() -> None:
    reset_demo_state()


# ---------------------------------------------------------------------------
# Tool unit tests
# ---------------------------------------------------------------------------


def test_lookup_order_happy_path_and_case_insensitivity() -> None:
    order = lookup_order("ord-1001")
    assert order["order_id"] == "ORD-1001"
    assert order["status"] == "shipped"
    assert order["customer_tier"] == "gold"
    assert order["total_usd"] == 1749.00
    assert order["shipping_eta"] == "2026-12-06"
    assert len(order["items"]) == 2

    # Mutating returned dict must not mutate server state
    order["status"] = "tampered"
    assert lookup_order("ORD-1001")["status"] == "shipped"


def test_lookup_order_unknown_id_returns_error_dict() -> None:
    result = lookup_order("ORD-9999")
    assert "error" in result
    assert result["order_id"] == "ORD-9999"
    assert "ORD-1001" in result["known_order_ids"]


def test_get_product_catalog_all_and_filtered() -> None:
    all_products = get_product_catalog()
    assert len(all_products) >= 5

    hardware = get_product_catalog("HARDWARE")
    assert len(hardware) >= 2
    assert all(item["category"] == "hardware" for item in hardware)

    licenses = get_product_catalog("  licenses ")
    assert len(licenses) >= 2
    assert all(item["category"] == "licenses" for item in licenses)

    assert get_product_catalog("nonexistent-category") == []
    assert len(get_product_catalog("   ")) == len(all_products)


@pytest.mark.parametrize(
    ("tier", "expected_percent", "expected_discount", "expected_final"),
    [
        ("standard", 0, 0.0, 200.0),
        ("silver", 5, 10.0, 190.0),
        ("GOLD", 10, 20.0, 180.0),
        ("enterprise", 15, 30.0, 170.0),
    ],
)
def test_calculate_discount_tiers(
    tier: str,
    expected_percent: int,
    expected_discount: float,
    expected_final: float,
) -> None:
    result = calculate_discount(200.0, tier)
    assert "error" not in result
    assert result["customer_tier"] == tier.lower()
    assert result["discount_percent"] == expected_percent
    assert result["discount_amount_usd"] == expected_discount
    assert result["final_total_usd"] == expected_final


def test_calculate_discount_edge_cases() -> None:
    zero = calculate_discount(0.0, "gold")
    assert zero["discount_amount_usd"] == 0.0
    assert zero["final_total_usd"] == 0.0

    neg = calculate_discount(-10.0, "gold")
    assert "error" in neg

    nan_result = calculate_discount(float("nan"), "gold")
    assert "error" in nan_result

    bad_tier = calculate_discount(100.0, "platinum")
    assert "error" in bad_tier
    assert "valid_tiers" in bad_tier


def test_issue_refund_happy_path_and_double_refund_prevention() -> None:
    first = issue_refund("ORD-1002", "Customer requested cancellation")
    assert "error" not in first
    assert first["order_id"] == "ORD-1002"
    assert first["status"] == "refunded"
    assert first["refund_id"] == "REF-ORD-1002"
    assert first["refunded_amount_usd"] == 6700.00
    assert first["reason"] == "Customer requested cancellation"

    updated = lookup_order("ORD-1002")
    assert updated["status"] == "refunded"
    assert updated["shipping_eta"] is None

    # Second refund attempt must be rejected cleanly
    second = issue_refund("ORD-1002", "Duplicate retry")
    assert "error" in second
    assert second["status"] == "refunded"
    assert second["refund_id"] == "REF-ORD-1002"


def test_issue_refund_unknown_order_already_refunded_and_empty_reason() -> None:
    unknown = issue_refund("ORD-0000", "Missing order")
    assert "error" in unknown

    already_refunded = issue_refund("ORD-1004", "Retry")
    assert "error" in already_refunded
    assert already_refunded["refund_id"] == "REF-ORD-1004"

    empty_reason = issue_refund("ORD-1001", "   ")
    assert "error" in empty_reason
    # Order state must remain unchanged after rejected call
    assert lookup_order("ORD-1001")["status"] == "shipped"


# ---------------------------------------------------------------------------
# HTTP /health and MCP Streamable HTTP endpoint tests
# ---------------------------------------------------------------------------


def test_health_endpoint_returns_ok_json() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": SERVICE_NAME}


def test_mcp_initialize_tools_list_and_tool_call() -> None:
    with TestClient(create_app()) as client:
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest-client", "version": "1.0.0"},
            },
        }
        init_resp = client.post("/mcp", headers=MCP_HEADERS, json=init_payload)
        assert init_resp.status_code == 200
        init_body = init_resp.json()
        assert init_body["jsonrpc"] == "2.0"
        assert init_body["id"] == 1
        assert init_body["result"]["serverInfo"]["name"] == SERVICE_NAME
        assert "tools" in init_body["result"]["capabilities"]

        # Stateless mode: tools/list works without a session ID header
        list_payload = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        }
        list_resp = client.post("/mcp", headers=MCP_HEADERS, json=list_payload)
        assert list_resp.status_code == 200
        list_body = list_resp.json()
        tools = list_body["result"]["tools"]
        tool_names = {tool["name"] for tool in tools}
        assert tool_names == {
            "lookup_order",
            "get_product_catalog",
            "calculate_discount",
            "issue_refund",
        }

        # Verify read-only vs destructive annotations are published
        annotations_by_name = {tool["name"]: tool.get("annotations", {}) for tool in tools}
        assert annotations_by_name["lookup_order"].get("readOnlyHint") is True
        assert annotations_by_name["get_product_catalog"].get("readOnlyHint") is True
        assert annotations_by_name["calculate_discount"].get("readOnlyHint") is True
        assert annotations_by_name["issue_refund"].get("readOnlyHint") is False

        # End-to-end tools/call over /mcp
        call_payload = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "calculate_discount",
                "arguments": {"order_total": 1000.0, "customer_tier": "enterprise"},
            },
        }
        call_resp = client.post("/mcp", headers=MCP_HEADERS, json=call_payload)
        assert call_resp.status_code == 200
        call_body = call_resp.json()
        assert call_body["result"]["isError"] is False
        text_payload = json.loads(call_body["result"]["content"][0]["text"])
        assert text_payload["discount_percent"] == 15
        assert text_payload["final_total_usd"] == 850.0
