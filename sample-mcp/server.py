"""Self-contained FastMCP HTTP server for demonstrating LiteLLM MCP Gateway + scoped toolsets.

Exposes 4 deterministic retail demo tools over Streamable HTTP (`/mcp`) in stateless mode
plus a health probe endpoint (`/health`) for Azure Container Apps:
  - Read-only tools (engineering + marketing):
      1. lookup_order
      2. get_product_catalog
      3. calculate_discount
  - Restricted write tool (engineering only):
      4. issue_refund
"""

from __future__ import annotations

import copy
import math
import os
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

SERVICE_NAME = "sample-mcp"
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))

DISCOUNT_RATES: dict[str, float] = {
    "standard": 0.00,
    "silver": 0.05,
    "gold": 0.10,
    "enterprise": 0.15,
}

_INITIAL_CATALOG: list[dict[str, Any]] = [
    {
        "sku": "GPU-ND-H100",
        "name": "Azure ND H100 v5 Node Reservation (Monthly)",
        "category": "hardware",
        "unit_price_usd": 2450.00,
        "in_stock": True,
        "description": "Dedicated GPU compute reservation for AI inference and fine-tuning workloads.",
    },
    {
        "sku": "EDGE-AI-BOX-02",
        "name": "Contoso Edge AI Inference Appliance Gen2",
        "category": "hardware",
        "unit_price_usd": 1299.00,
        "in_stock": True,
        "description": "Compact fanless edge inference box with NPU acceleration for retail branches.",
    },
    {
        "sku": "LIC-GW-ENT",
        "name": "Enterprise AI Gateway Annual License (100 Seats)",
        "category": "licenses",
        "unit_price_usd": 1800.00,
        "in_stock": True,
        "description": "Multi-tenant AI gateway license with RBAC, audit logging, and guardrail policies.",
    },
    {
        "sku": "LIC-OBS-PRO",
        "name": "OpenTelemetry AI Observability Pack",
        "category": "licenses",
        "unit_price_usd": 450.00,
        "in_stock": True,
        "description": "Prompt/token analytics, latency dashboards, and spend attribution add-on.",
    },
    {
        "sku": "SVC-FOUNDRY-PTU",
        "name": "Microsoft Foundry Provisioned Throughput Block",
        "category": "cloud",
        "unit_price_usd": 3200.00,
        "in_stock": True,
        "description": "Guaranteed low-latency token throughput capacity for production LLM deployments.",
    },
    {
        "sku": "NET-PLINK-KIT",
        "name": "Private Link Express Onboarding Kit",
        "category": "cloud",
        "unit_price_usd": 650.00,
        "in_stock": False,
        "description": "Managed private endpoint configuration bundle for regulated enterprise workloads.",
    },
]

_INITIAL_ORDERS: dict[str, dict[str, Any]] = {
    "ORD-1001": {
        "order_id": "ORD-1001",
        "status": "shipped",
        "customer_tier": "gold",
        "items": [
            {"sku": "EDGE-AI-BOX-02", "name": "Contoso Edge AI Inference Appliance Gen2", "quantity": 1, "unit_price_usd": 1299.00},
            {"sku": "LIC-OBS-PRO", "name": "OpenTelemetry AI Observability Pack", "quantity": 1, "unit_price_usd": 450.00},
        ],
        "total_usd": 1749.00,
        "shipping_eta": "2026-12-06",
    },
    "ORD-1002": {
        "order_id": "ORD-1002",
        "status": "processing",
        "customer_tier": "enterprise",
        "items": [
            {"sku": "GPU-ND-H100", "name": "Azure ND H100 v5 Node Reservation (Monthly)", "quantity": 2, "unit_price_usd": 2450.00},
            {"sku": "LIC-GW-ENT", "name": "Enterprise AI Gateway Annual License (100 Seats)", "quantity": 1, "unit_price_usd": 1800.00},
        ],
        "total_usd": 6700.00,
        "shipping_eta": "2026-12-09",
    },
    "ORD-1003": {
        "order_id": "ORD-1003",
        "status": "delivered",
        "customer_tier": "silver",
        "items": [
            {"sku": "LIC-OBS-PRO", "name": "OpenTelemetry AI Observability Pack", "quantity": 2, "unit_price_usd": 450.00},
        ],
        "total_usd": 900.00,
        "shipping_eta": "2026-11-28",
    },
    "ORD-1004": {
        "order_id": "ORD-1004",
        "status": "refunded",
        "customer_tier": "standard",
        "items": [
            {"sku": "NET-PLINK-KIT", "name": "Private Link Express Onboarding Kit", "quantity": 1, "unit_price_usd": 650.00},
        ],
        "total_usd": 650.00,
        "shipping_eta": None,
        "refund_id": "REF-ORD-1004",
        "refund_reason": "Duplicate purchase cancelled by customer",
    },
}

_orders: dict[str, dict[str, Any]] = copy.deepcopy(_INITIAL_ORDERS)


def reset_demo_state() -> None:
    """Restore the in-memory order store to its initial deterministic seed state."""
    _orders.clear()
    _orders.update(copy.deepcopy(_INITIAL_ORDERS))


def lookup_order(order_id: str) -> dict[str, Any]:
    """Look up a retail order by ID and return its status, customer tier, items, total USD, and shipping ETA.

    Args:
        order_id: Order identifier (for example, "ORD-1001"). Lookup is case-insensitive.

    Returns:
        A dictionary containing order details, or an error dictionary if the order does not exist.
    """
    normalized_id = order_id.strip().upper()
    if not normalized_id or normalized_id not in _orders:
        return {
            "error": f"Order '{order_id}' not found.",
            "order_id": order_id,
            "known_order_ids": sorted(_orders.keys()),
        }
    return copy.deepcopy(_orders[normalized_id])


def get_product_catalog(category: str | None = None) -> list[dict[str, Any]]:
    """List demo cloud and AI hardware/license SKUs, optionally filtered by category.

    Args:
        category: Optional case-insensitive category filter (e.g. "hardware", "licenses", "cloud").
            When omitted or blank, returns the full catalog.

    Returns:
        A list of matching product dictionaries.
    """
    if category is None or not category.strip():
        return copy.deepcopy(_INITIAL_CATALOG)

    target = category.strip().lower()
    return copy.deepcopy([item for item in _INITIAL_CATALOG if item["category"].lower() == target])


def calculate_discount(order_total: float, customer_tier: str = "standard") -> dict[str, Any]:
    """Calculate the deterministic tiered discount for an order total.

    Supported tiers:
      - standard: 0%
      - silver: 5%
      - gold: 10%
      - enterprise: 15%

    Args:
        order_total: Pre-discount order subtotal in USD (must be a finite number >= 0).
        customer_tier: Customer loyalty tier name (case-insensitive, defaults to "standard").

    Returns:
        A dictionary containing discount rate, discount amount, and final total USD,
        or an error dictionary if inputs are invalid.
    """
    if isinstance(order_total, bool) or not math.isfinite(order_total) or order_total < 0:
        return {
            "error": "order_total must be a finite, non-negative number.",
            "order_total": order_total,
        }

    normalized_tier = customer_tier.strip().lower()
    if normalized_tier not in DISCOUNT_RATES:
        return {
            "error": f"Unknown customer_tier '{customer_tier}'.",
            "customer_tier": customer_tier,
            "valid_tiers": list(DISCOUNT_RATES.keys()),
        }

    rate = DISCOUNT_RATES[normalized_tier]
    rounded_total = round(float(order_total), 2)
    discount_amount = round(rounded_total * rate, 2)
    final_total = round(rounded_total - discount_amount, 2)

    return {
        "order_total_usd": rounded_total,
        "customer_tier": normalized_tier,
        "discount_rate": rate,
        "discount_percent": int(round(rate * 100)),
        "discount_amount_usd": discount_amount,
        "final_total_usd": final_total,
    }


def issue_refund(order_id: str, reason: str) -> dict[str, Any]:
    """Issue a refund for an existing order and return a deterministic refund reference ID.

    Restricted write tool intended for the `engineering` toolset only. Refuses unknown
    orders, empty reasons, and duplicate refund attempts cleanly without raising.

    Args:
        order_id: Order identifier to refund (for example, "ORD-1001").
        reason: Human-readable reason for issuing the refund.

    Returns:
        A dictionary containing the refund reference and updated status, or an error dictionary.
    """
    normalized_id = order_id.strip().upper()
    cleaned_reason = reason.strip()

    if not cleaned_reason:
        return {
            "error": "Refund reason must not be empty.",
            "order_id": order_id,
        }

    if not normalized_id or normalized_id not in _orders:
        return {
            "error": f"Order '{order_id}' not found.",
            "order_id": order_id,
        }

    order = _orders[normalized_id]
    if order["status"] == "refunded":
        return {
            "error": f"Order '{normalized_id}' has already been refunded.",
            "order_id": normalized_id,
            "status": "refunded",
            "refund_id": order.get("refund_id"),
        }

    refund_id = f"REF-{normalized_id}"
    order["status"] = "refunded"
    order["shipping_eta"] = None
    order["refund_id"] = refund_id
    order["refund_reason"] = cleaned_reason

    return {
        "refund_id": refund_id,
        "order_id": normalized_id,
        "status": "refunded",
        "refunded_amount_usd": order["total_usd"],
        "reason": cleaned_reason,
    }


def create_mcp() -> FastMCP:
    """Create and configure a stateless FastMCP instance with all demo tools and `/health`."""
    server = FastMCP(
        name=SERVICE_NAME,
        instructions=(
            "Retail & AI catalog demo MCP server exposing read-only order/catalog/discount tools "
            "and a restricted issue_refund write tool."
        ),
        host=HOST,
        port=PORT,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
    )

    read_only = ToolAnnotations(
        readOnlyHint=True,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )
    write_restricted = ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    )

    server.add_tool(lookup_order, annotations=read_only)
    server.add_tool(get_product_catalog, annotations=read_only)
    server.add_tool(calculate_discount, annotations=read_only)
    server.add_tool(issue_refund, annotations=write_restricted)

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "service": SERVICE_NAME})

    return server


def create_app() -> Starlette:
    """Build a fresh Starlette ASGI app (used in tests to isolate session manager lifespans)."""
    return create_mcp().streamable_http_app()


mcp = create_mcp()
app = mcp.streamable_http_app()


if __name__ == "__main__":
    uvicorn.run(app, host=HOST, port=PORT)
