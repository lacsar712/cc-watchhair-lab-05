# -*- coding: utf-8 -*-
"""Shared test harness: isolated sqlite data dir + fresh backend module tree."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"

if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _purge_backend_modules() -> None:
    for name in list(sys.modules):
        if name in {"db", "auth", "seed", "session_util", "http_core"} or name.startswith("services"):
            sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def fresh_watchhair(tmp_path, monkeypatch):
    """Every test gets its own WATCHHAIR_DATA and freshly imported backend modules."""
    monkeypatch.setenv("WATCHHAIR_DATA", str(tmp_path))
    monkeypatch.setenv("LAB_FRONTEND", str(ROOT / "frontend"))
    _purge_backend_modules()
    from seed import seed_data

    seed_data()
    yield
    _purge_backend_modules()


class Services:
    """Namespace exposing the backend service modules under their API names."""

    def __getattr__(self, name: str):
        from importlib import import_module

        return import_module(f"services.{name}_svc")


@pytest.fixture
def svc():
    return Services()
