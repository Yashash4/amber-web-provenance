"""Committed, SHA-256-pinned TSA trust anchors for offline RFC-3161 verification.

The anchor verifier checks an RFC-3161 token against a set of trusted TSA root
certificates. Those roots are loaded into the verification trust, so a substituted
cert file would silently widen what this forensic instrument trusts. We mirror the
Bright Data CA-pin pattern (:func:`amber.capture.brightdata._brightdata_ca_data`):
each committed cert under ``amber/keys/trusted_tsa/`` is SHA-256-pinned, and a file
whose bytes do not match its pin, or that is not pinned at all, fails CLOSED
(raises) rather than being trusted.

Operator-supplied certs (CLI ``--tsa-cert`` / ``AMBER_TRUSTED_TSA`` / the live
smoke test) are loaded via :func:`load_cert_file` with no pin: like ``--pubkey``,
they are an explicit out-of-band trust decision the operator is making at runtime.
"""

from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from cryptography import x509

TRUSTED_TSA_DIR = Path(__file__).resolve().parent.parent / "keys" / "trusted_tsa"

# filename -> SHA-256 hex of the committed cert's exact bytes. A committed *.crt that
# is absent from this map, or whose bytes do not match, is REFUSED (fail-closed):
# the trust store is never silently widened by an unpinned or swapped cert. Add a
# new TSA root deliberately (download it, verify its provenance, then pin it here).
TRUSTED_TSA_SHA256: dict[str, str] = {
    # FreeTSA community root CA (CN=www.freetsa.org, O=Free TSA, valid 2016-2041),
    # downloaded from https://freetsa.org/files/cacert.pem. It signs the leaf that
    # signs tokens from https://freetsa.org/tsr. Community TSA: fine for the demo /
    # default offline-verify story; a production deployment pins its own TSA root.
    "freetsa.crt": "2151b61137ffa86bf664691ba67e7da0b19f98c758e3d228d5d8ebf27e044438",
}


class TrustError(Exception):
    """Raised when a committed TSA cert is unpinned or fails its SHA-256 pin."""


def _parse_cert(raw: bytes) -> x509.Certificate:
    """Load a certificate from PEM or DER bytes."""
    try:
        return x509.load_pem_x509_certificate(raw)
    except ValueError:
        return x509.load_der_x509_certificate(raw)


def load_cert_file(path: str | Path) -> x509.Certificate:
    """Load a single TSA certificate from an arbitrary path (PEM or DER), unpinned.

    For operator-supplied trust anchors (``--tsa-cert`` / ``AMBER_TRUSTED_TSA`` /
    the live smoke test). Pinning applies only to the committed roots.
    """
    return _parse_cert(Path(path).read_bytes())


@lru_cache(maxsize=1)
def load_trusted_tsa_certs(directory: str | Path | None = None) -> tuple[x509.Certificate, ...]:
    """Load every committed, SHA-256-pinned TSA root cert as a tuple.

    Returns an empty tuple if the directory is absent or holds no ``*.crt`` (no
    committed roots yet; the CLI/live path then supplies trust out-of-band). Raises
    :class:`TrustError` for any ``*.crt`` that is not pinned in
    :data:`TRUSTED_TSA_SHA256` or whose bytes do not match its pin.
    """
    d = Path(directory) if directory is not None else TRUSTED_TSA_DIR
    if not d.is_dir():
        return ()
    certs: list[x509.Certificate] = []
    for cert_path in sorted(d.glob("*.crt")):
        raw = cert_path.read_bytes()
        actual = hashlib.sha256(raw).hexdigest()
        expected = TRUSTED_TSA_SHA256.get(cert_path.name)
        if expected is None:
            raise TrustError(
                f"unpinned TSA certificate {cert_path.name!r} in {d}: refusing to trust a "
                f"cert that is not pinned in TRUSTED_TSA_SHA256. Add its SHA-256 deliberately "
                f"after verifying provenance (got {actual})."
            )
        if actual != expected:
            raise TrustError(
                f"TSA certificate {cert_path.name!r} hash mismatch: refusing to trust a cert "
                f"whose bytes do not match the pinned SHA-256. expected {expected}, got {actual} "
                f"(file {cert_path}). Re-pin deliberately if the TSA rotated its root."
            )
        certs.append(_parse_cert(raw))
    return tuple(certs)
