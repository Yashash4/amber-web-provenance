"""Opt-in live RFC-3161 smoke test against a real public TSA.

Gated exactly like the other live smokes (set ``AMBER_ANCHOR_LIVE=1``). It issues a
real timestamp token over a freshly sealed packet's ``signature.json`` and then
verifies it FULLY OFFLINE against the committed, pinned FreeTSA root, proving the
issue + offline-verify pipeline end-to-end. It asserts shape (VERIFIED + a Z-suffixed
genTime + a TSA name), never a specific time value.

Public TSAs to try if FreeTSA is unavailable (each needs its root committed + pinned
to verify offline): https://freetsa.org/tsr, http://timestamp.digicert.com,
http://timestamp.sectigo.com.
"""

from __future__ import annotations

import os

import pytest

from amber.anchor import AnchorStatus, anchor_packet, verify_anchor
from amber.anchor.trust import load_trusted_tsa_certs

LIVE = os.environ.get("AMBER_ANCHOR_LIVE") == "1"
pytestmark = pytest.mark.skipif(
    not LIVE, reason="live RFC-3161 TSA smoke test; set AMBER_ANCHOR_LIVE=1 to run"
)

FREETSA_URL = "https://freetsa.org/tsr"


def test_live_freetsa_issue_and_offline_verify(sealed_packet):
    # Issue a real token; anchor_packet offline-reverifies against committed roots.
    issued = anchor_packet(sealed_packet["dir"], tsa_url=FREETSA_URL, timeout=30)
    assert issued.status is AnchorStatus.VERIFIED, issued.reason

    # Independently re-verify offline against the committed, pinned FreeTSA root.
    roots = list(load_trusted_tsa_certs())
    assert roots, "the FreeTSA root must be committed + pinned for offline verification"
    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=roots)

    assert res.status is AnchorStatus.VERIFIED
    assert res.gen_time and res.gen_time.endswith("Z")
    assert res.tsa_name
    assert "RFC-3161" in res.reason
