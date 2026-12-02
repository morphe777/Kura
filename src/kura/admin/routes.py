"""Routes /admin (complétées à l'étape 6)."""

from __future__ import annotations

from fastapi import FastAPI

from kura.services import Services


def mount_admin(app: FastAPI, svc: Services) -> None:
    return None
