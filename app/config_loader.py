"""Loader for declarative JSON configuration files under config/."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def resolve_config_dir() -> Path:
    env_dir = os.environ.get("CONTRACT_CHECKER_CONFIG_DIR")
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent.parent / "config"


@dataclass
class AppConfig:
    products: list[dict[str, Any]]
    products_by_id: dict[str, dict[str, Any]]
    service_types: list[dict[str, Any]]
    service_types_by_id: dict[str, dict[str, Any]]
    delivery_modes: list[dict[str, Any]]
    delivery_modes_by_id: dict[str, dict[str, Any]]
    policy: dict[str, Any]


def load_config(config_dir: Path | None = None) -> AppConfig:
    root = config_dir or resolve_config_dir()
    products_raw = json.loads((root / "products.json").read_text(encoding="utf-8"))
    services_raw = json.loads((root / "service_types.json").read_text(encoding="utf-8"))
    policy = json.loads((root / "policy.json").read_text(encoding="utf-8"))

    products = products_raw.get("products", [])
    service_types = services_raw.get("service_types", [])
    delivery_modes = services_raw.get("delivery_modes", [])

    return AppConfig(
        products=products,
        products_by_id={p["id"]: p for p in products},
        service_types=service_types,
        service_types_by_id={s["id"]: s for s in service_types},
        delivery_modes=delivery_modes,
        delivery_modes_by_id={d["id"]: d for d in delivery_modes},
        policy=policy,
    )
