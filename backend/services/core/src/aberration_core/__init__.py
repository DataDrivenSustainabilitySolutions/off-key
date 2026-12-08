"""Unified Aberration core runtime (API, control, ingest, and migration roles)."""

from .roles import Role, build_role_app, parse_roles

__all__ = ["Role", "build_role_app", "parse_roles"]
