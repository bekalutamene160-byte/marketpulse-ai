"""Shared catalogue fixture configuration (Phase 3 exit gate).

The SAME category definitions and records are used by the unit fixture tests and
the live integration test: adding the third category (monitors) requires only
these dicts — no service or connector code (ADR-006 configuration boundary).
"""

from __future__ import annotations

LAPTOP_CONFIG = {
    "slug": "laptops",
    "display_name": "Laptops",
    "required": ["ram_gb", "storage_gb"],
    "attributes_schema": {
        "ram_gb": {"type": "integer", "minimum": 1, "label": "RAM"},
        "storage_gb": {"type": "integer", "minimum": 1, "label": "Storage"},
        "screen_inches": {"type": "number", "minimum": 5, "maximum": 21},
        "processor_family": {"type": "string", "enum": ["intel", "amd", "arm"]},
    },
}
SMARTPHONE_CONFIG = {
    "slug": "smartphones",
    "display_name": "Smartphones",
    "required": ["ram_gb", "storage_gb"],
    "attributes_schema": {
        "ram_gb": {"type": "integer", "minimum": 1},
        "storage_gb": {"type": "integer", "minimum": 1},
        "screen_inches": {"type": "number", "minimum": 3, "maximum": 8},
        "refresh_rate_hz": {"type": "integer", "enum": [60, 90, 120, 144]},
    },
}
MONITOR_CONFIG = {
    "slug": "monitors",
    "display_name": "Monitors",
    "required": ["panel_type"],
    "attributes_schema": {
        "panel_type": {"type": "string", "enum": ["ips", "va", "tn", "oled"]},
        "diagonal_inches": {"type": "number", "minimum": 10, "maximum": 60},
        "refresh_rate_hz": {"type": "integer", "minimum": 30},
        "hdr": {"type": "boolean"},
    },
}

LAPTOP_RECORDS = [
    {
        "display_name": "NexaBook Pro 15",
        "brand": "NexaTech",
        "canonical_model": "NexaBook Pro 15",
        "external_id": "NB-PRO-15",
        "price": "1299.99",
        "currency": "USD",
        "availability": "in_stock",
        "source_url": "https://example.com/nexabook-pro-15",
        "attributes": {
            "ram_gb": 16,
            "storage_gb": 512,
            "screen_inches": 15.6,
            "processor_family": "intel",
        },
    },
    {
        "display_name": "Aero Slim 14",
        "brand": "Aero",
        "external_id": "AERO-14",
        "price": "899,50",
        "currency": "EUR",
        "attributes": {
            "ram_gb": 8,
            "storage_gb": 256,
            "screen_inches": 14,
            "processor_family": "amd",
        },
    },
]
SMARTPHONE_RECORDS = [
    {
        "display_name": "Pulse X",
        "brand": "Pulse",
        "external_id": "PULSE-X",
        "price": 649,
        "currency": "USD",
        "availability": "preorder",
        "attributes": {
            "ram_gb": 12,
            "storage_gb": 256,
            "screen_inches": 6.7,
            "refresh_rate_hz": 120,
        },
    },
]
MONITOR_RECORDS = [
    {
        "display_name": "ViewMax 27 4K",
        "brand": "ViewMax",
        "external_id": "VM-27-4K",
        "price": "379.00",
        "currency": "USD",
        "attributes": {
            "panel_type": "ips",
            "diagonal_inches": 27,
            "refresh_rate_hz": 60,
            "hdr": True,
        },
    },
]
