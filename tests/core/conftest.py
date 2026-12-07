"""Shared fixtures for core tests. Values are generic examples, never client data."""

from __future__ import annotations

import copy
from typing import Any

import pytest

VALID_STORE: dict[str, Any] = {
    "store": {"name": "Example Store", "domain": "shop.example.com", "timezone": "Asia/Jerusalem"},
    "istores": {
        "base_url": "https://api.example.com",
        "company_id": 1,
        "user_agent": "autolist/test",
        "rate_limit_per_second": 2,
        "languages": None,
        "required_name_languages": None,
        "stock_statuses": None,
        "catalog_page_size": None,
    },
    "gcp": {
        "project_id": "example-project",
        "region": None,
        "reference_bucket": None,
        "tasks_queue": None,
        "invoker_service_account": "invoke@example.iam.gserviceaccount.com",
        "health_callers": ["deploy@example.iam.gserviceaccount.com"],
        "caller_check": "log",
        "ops_record_days": 90,
    },
    "secrets": {
        "istores_token": "istores-token",
        "anthropic_api_key": "anthropic-api-key",
        "gemini_api_key": "gemini-api-key",
        "gmail_oauth_client": "gmail-oauth-client",
        "gmail_refresh_token": "gmail-refresh-token",
    },
    "channels": {
        "email": {
            "agent_mailbox": "agent@example.com",
            "owner_address": "owner@example.com",
            "allowed_senders": ["owner@example.com"],
            "require": {"dkim": "pass", "dmarc": "pass"},
            "pubsub_topic": "agent-push",
            "pubsub_subscription": "agent-pull",
            "stale_claim_minutes": 10,
            "text_direction": "rtl",
            "language": "he",
        }
    },
    "costs": {
        "currency": "USD",
        "monthly_cap": 60,
        "per_job_cap": 2,
        "alert_thresholds": [30, 40, 50],
        "phase0_budget": {"anthropic": 5, "gemini": 3},
    },
    "llm": {
        "provider": "anthropic",
        "models": {"extract": None, "write": None, "classify": None},
        "bakeoff_candidates": None,
        "prices": None,
    },
    "images": {
        "provider": "gemini",
        "model": None,
        "generate_size": "2K",
        "bakeoff_candidates": ["image-model-a"],
        "est_input_tokens_per_reference": 1000,
        "prices": {
            "image-model-a": {
                "input_usd_per_mtok": "1.00",
                "per_image_usd": {"2K": "0.05"},
                "text_output_usd_per_mtok": "10.00",
            }
        },
        "output_px": 1200,
        "variations_per_role": 2,
    },
    "publishing": {
        "image_url_ttl_s": 900,
        "unhide_enabled": False,
        "enabled_by": None,
        "enabled_at": None,
    },
    "agent": {
        "max_revision_rounds": 3,
        "reminder_after_days": 3,
        "expire_after_days": 14,
        "approval_token_ttl_hours": 72,
        "job_id_prefix": "T-",
        "max_products_per_email": 10,
        "max_agent_emails_per_thread": 30,
        "first_job_number": 1,
        "job_step_timeout_s": 600,
        "developer_contact": "dev@example.com",
    },
    "intake": {
        "image_types": ["image/jpeg", "image/png", "image/webp"],
        "max_attachments": 10,
        "max_attachment_bytes": 20000000,
        "max_image_pixels": 50000000,
        "llm_image_max_edge_px": 1568,
        "invoice": {
            "columns": {
                "model": ["Item No."],
                "description": ["Description"],
                "quantity": ["Qty"],
                "unit": None,
                "carton_size": None,
            },
            "cost_columns": ["FOB Port"],
            "header_search_rows": 30,
            "max_rows": 30,
            "convert_timeout_s": 60,
        },
    },
    "deploy": {"stage": "dev"},
}


# keys whose children are free-form map entries (model ids, size labels), not required keys
MAP_KEYS = ("images.prices",)


def key_paths(node: Any, prefix: str = "") -> list[str]:
    """Every required key path in the fixture (list elements and map entries are not keys)."""
    paths: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            paths.append(path)
            if path not in MAP_KEYS:
                paths.extend(key_paths(value, path))
    return paths


def without(data: dict[str, Any], path: str) -> dict[str, Any]:
    copied = copy.deepcopy(data)
    node = copied
    *parents, last = path.split(".")
    for part in parents:
        node = node[part]
    del node[last]
    return copied


def with_value(data: dict[str, Any], path: str, value: Any) -> dict[str, Any]:
    copied = copy.deepcopy(data)
    node = copied
    *parents, last = path.split(".")
    for part in parents:
        node = node[part]
    node[last] = value
    return copied


@pytest.fixture
def store_data() -> dict[str, Any]:
    return copy.deepcopy(VALID_STORE)
