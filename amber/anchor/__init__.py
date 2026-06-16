"""Independent time anchor for an Amber evidence packet (RFC-3161).

A sealed packet's ``signature.json`` proves WHO sealed it and that nothing has
changed since. It does not prove WHEN: a holder of the signing key could seal a
packet today and present it as last month's observation. This package adds an
independent, externally-anchored time assertion.

After a packet is sealed, :func:`anchor_packet` obtains an RFC-3161 timestamp
token from an external Time Stamp Authority (TSA) over the exact on-disk bytes of
``signature.json``, and writes two sidecar files into the packet directory:

    anchor.json            human-readable, auditable index (the claim + metadata)
    anchor/rfc3161.tsr     the raw DER TimeStampResp returned by the TSA

:func:`verify_anchor` re-checks the token FULLY OFFLINE against a committed,
SHA-256-pinned TSA certificate (see :mod:`amber.anchor.trust`), recomputing the
anchored digest from ``signature.json`` rather than trusting ``anchor.json``'s
recorded fields (the same defence-in-depth as ``verify_packet`` recomputing the
Merkle root instead of trusting ``merkle.json``).

Design invariants (why this is safe):

* The anchor is created AFTER signing and is a pure SIDECAR. It is never a Merkle
  leaf and is never read by :func:`amber.packet.verify_packet`, so a packet with
  an anchor verifies GREEN on the unchanged core path exactly as one without.
* The honest claim is bounded by what RFC-3161 actually proves: "the signer
  attestation existed no later than <genTime>, asserted by TSA <name> (RFC-3161)."
  No "court-admissible", no "certified", no legal characterisation anywhere.
* Only MIT/Apache/BSD code is imported: ``rfc3161_client`` (Apache-2.0) is imported
  LAZILY inside the backend, never at module import time, so the Phase-1 core and
  the unit suite never need the optional ``anchor`` extra.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from amber.packet import SIGNATURE_FILE

# Versioned schema + on-disk layout (the anchor sidecars live next to signature.json).
SCHEMA = "amber/anchor@1"
ANCHOR_FILE = "anchor.json"
ANCHOR_DIR = "anchor"
# The raw DER TimeStampResp (status + TimeStampToken) as returned by the TSA. We
# store the whole response because rfc3161_client.decode_timestamp_response parses a
# response, and the response carries the PKIStatus we must check fail-closed.
RFC3161_TOKEN_REL = f"{ANCHOR_DIR}/rfc3161.tsr"

# The object the timestamp covers. We anchor the signer ATTESTATION (signature.json)
# rather than the bare Merkle root, so the anchor binds time to a specific signer's
# claim, not merely to public content anyone could have timestamped.
ANCHORED_OBJECT = SIGNATURE_FILE
DIGEST_ALGORITHM = "sha256"


class AnchorStatus(str, Enum):
    """Outcome of verifying a packet's time anchor.

    Only ``VERIFIED`` is a positive result. ``ABSENT``/``SKIPPED`` are neutral
    (no anchor present / verification not requested) and do not, by themselves,
    fail a packet; the CLI only turns them RED under ``--require-anchor``.
    """

    VERIFIED = "VERIFIED"      # token chains to a PINNED TSA root, EKU + validity + imprint all OK
    UNTRUSTED = "UNTRUSTED"    # structurally valid token, but does not chain to a trusted TSA root
    MISMATCH = "MISMATCH"      # token's messageImprint != sha256(signature.json): a different attestation
    INVALID = "INVALID"        # malformed token, bad signature, missing/uncritical timeStamping EKU, expired
    ABSENT = "ABSENT"          # no anchor.json present (back-compat default; not an error by itself)
    SKIPPED = "SKIPPED"        # anchor verification explicitly skipped (--no-verify-anchor)
    PENDING = "PENDING"        # reserved for the future OpenTimestamps backend (awaiting Bitcoin confirmation)


@dataclass(frozen=True)
class AnchorResult:
    """The result of :func:`verify_anchor`.

    ``reason`` is a single human-readable line that drives the CLI/dashboard detail
    text. ``gen_time`` is the ISO-8601 UTC instant asserted by the TSA (the upper
    bound on when the attestation existed); ``tsa_name`` is the TSA signing-cert
    subject common name (a human label only, never a trust input).
    """

    status: AnchorStatus
    reason: str
    backend: str | None = None
    gen_time: str | None = None
    tsa_name: str | None = None
    digest_alg: str | None = None

    @property
    def ok(self) -> bool:
        """True only for a fully verified anchor against a pinned TSA root."""
        return self.status is AnchorStatus.VERIFIED


def signature_digest(packet_dir: str | Path) -> bytes:
    """Return ``sha256`` of the exact on-disk bytes of the packet's signature.json.

    This is the message the RFC-3161 token's messageImprint must commit to. It is
    computed from the file bytes (which are already canonical JSON, see
    :func:`amber.signer.canonical_json`) so the digest is reproducible by anyone.
    """
    sig_path = Path(packet_dir) / SIGNATURE_FILE
    return hashlib.sha256(sig_path.read_bytes()).digest()


def load_anchor_doc(packet_dir: str | Path) -> dict | None:
    """Parse ``anchor.json`` from a packet directory, or ``None`` if absent.

    Returns ``None`` when no anchor has been attached (the common, back-compatible
    case). A present-but-unparseable ``anchor.json`` raises ``ValueError`` so the
    caller can report a corrupt anchor rather than silently treating it as absent.
    """
    p = Path(packet_dir) / ANCHOR_FILE
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def verify_anchor(
    packet_dir: str | Path,
    *,
    trusted_tsa_certs: list[bytes] | None = None,
    online: bool = False,
) -> AnchorResult:
    """Verify a packet's time anchor, fully offline by default.

    Dispatches to the backend named in ``anchor.json``. Returns
    :class:`AnchorResult` (status ``ABSENT`` when no anchor is present); never
    raises on a malformed/tampered anchor, it reports the failure instead.

    ``online`` is reserved for the future OpenTimestamps backend (the Bitcoin
    attestation upgrade check); the RFC-3161 backend ignores it (issuing needs the
    network, verifying never does).
    """
    from amber.anchor.base import dispatch_verify

    return dispatch_verify(packet_dir, trusted_tsa_certs=trusted_tsa_certs, online=online)


def anchor_packet(
    packet_dir: str | Path,
    *,
    backend: str = "rfc3161",
    tsa_url: str | None = None,
    timeout: int = 30,
) -> AnchorResult:
    """Anchor an already-sealed packet (ONLINE) and offline-reverify the result.

    Requests a timestamp over ``sha256(signature.json)`` from the chosen backend,
    writes ``anchor/rfc3161.tsr`` + ``anchor.json``, then returns the OFFLINE
    verification result so the operator sees the verdict at creation time.
    """
    from amber.anchor.base import dispatch_anchor

    return dispatch_anchor(packet_dir, backend=backend, tsa_url=tsa_url, timeout=timeout)


__all__ = [
    "SCHEMA",
    "ANCHOR_FILE",
    "ANCHOR_DIR",
    "RFC3161_TOKEN_REL",
    "ANCHORED_OBJECT",
    "DIGEST_ALGORITHM",
    "AnchorStatus",
    "AnchorResult",
    "signature_digest",
    "load_anchor_doc",
    "verify_anchor",
    "anchor_packet",
]
