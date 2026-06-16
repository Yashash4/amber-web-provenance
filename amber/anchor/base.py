"""Pluggable anchor-backend registry + dispatch.

The public functions in :mod:`amber.anchor` (`verify_anchor`, `anchor_packet`)
delegate here. Backends are resolved lazily by name so that importing
:mod:`amber.anchor` never imports the optional ``rfc3161_client`` runtime dep, and
so a future OpenTimestamps backend can slot in without touching the core.
"""

from __future__ import annotations

import abc
from pathlib import Path

from amber.anchor import AnchorResult, AnchorStatus, load_anchor_doc


class AnchorBackend(abc.ABC):
    """One time-anchor mechanism (RFC-3161 now; OpenTimestamps later)."""

    name: str

    @abc.abstractmethod
    def verify(
        self,
        packet_dir: str | Path,
        doc: dict,
        *,
        trusted_tsa_certs=None,
        online: bool = False,
    ) -> AnchorResult:
        """Verify the anchor described by ``doc`` (parsed ``anchor.json``)."""

    @abc.abstractmethod
    def anchor(
        self,
        packet_dir: str | Path,
        *,
        tsa_url: str | None = None,
        timeout: int = 30,
    ) -> AnchorResult:
        """Create the anchor (ONLINE) and return the offline re-verification."""


def _get_backend(name: str | None) -> AnchorBackend | None:
    """Resolve a backend by name, importing it lazily."""
    if name == "rfc3161":
        from amber.anchor.rfc3161 import Rfc3161Backend

        return Rfc3161Backend()
    if name == "ots":
        from amber.anchor.ots import OtsBackend

        return OtsBackend()
    return None


def dispatch_verify(packet_dir, *, trusted_tsa_certs=None, online: bool = False) -> AnchorResult:
    try:
        doc = load_anchor_doc(packet_dir)
    except ValueError as exc:
        return AnchorResult(AnchorStatus.INVALID, f"anchor.json is not valid JSON: {exc}")
    if doc is None:
        return AnchorResult(AnchorStatus.ABSENT, "no time anchor present")
    name = doc.get("backend")
    backend = _get_backend(name)
    if backend is None:
        return AnchorResult(AnchorStatus.INVALID, f"unknown anchor backend {name!r}", backend=name)
    return backend.verify(packet_dir, doc, trusted_tsa_certs=trusted_tsa_certs, online=online)


def dispatch_anchor(packet_dir, *, backend: str = "rfc3161", tsa_url=None, timeout: int = 30) -> AnchorResult:
    b = _get_backend(backend)
    if b is None:
        raise ValueError(f"unknown anchor backend {backend!r}")
    return b.anchor(packet_dir, tsa_url=tsa_url, timeout=timeout)
