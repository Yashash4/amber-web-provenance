"""OpenTimestamps backend placeholder (not implemented in this scope).

OpenTimestamps would give a trustless, Bitcoin-anchored timestamp as a second
backend behind the same :class:`amber.anchor.base.AnchorBackend` interface and the
same ``amber/anchor@1`` schema (additive: ``backend:"ots"``, status ``PENDING``
until the Bitcoin attestation is confirmed, online-only verification).

It is deliberately NOT implemented here for two reasons:

* License: the maintained ``opentimestamps`` Python library is LGPL, which this
  project's MIT/Apache/BSD-only rule forbids importing. A real implementation must
  therefore be submission-only over the OTS calendar HTTP API using ``requests``
  (already a dependency), never importing the LGPL library.
* Scope: the RFC-3161 backend already delivers an offline-verifiable time anchor.

Keeping the class here makes the backend registry honest: selecting ``ots`` fails
loudly with this explanation rather than a confusing ImportError.
"""

from __future__ import annotations

from pathlib import Path

from amber.anchor.base import AnchorBackend


class OtsBackend(AnchorBackend):
    name = "ots"

    def verify(self, packet_dir: str | Path, doc: dict, *, trusted_tsa_certs=None, online: bool = False):
        raise NotImplementedError(
            "the OpenTimestamps backend is not implemented; use backend 'rfc3161'. "
            "OTS must be a submission-only client over the calendar HTTP API (the "
            "opentimestamps library is LGPL and may not be imported)."
        )

    def anchor(self, packet_dir: str | Path, *, tsa_url: str | None = None, timeout: int = 30):
        raise NotImplementedError(
            "the OpenTimestamps backend is not implemented; use backend 'rfc3161'."
        )
