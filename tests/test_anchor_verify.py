"""Offline verification of the RFC-3161 time anchor.

Every case here runs with NO network: tokens are minted in-process by the test TSA
(``tests/_tsa.py``) and verified by the real ``amber.anchor`` verifier. This is the
regression guard for the security-critical trust decision (the verifier must anchor
only on PINNED roots, never on a token's embedded certs).
"""

from __future__ import annotations

import datetime as dt
import hashlib

import pytest

import _tsa
from amber import cli
from amber.anchor import (
    AnchorStatus,
    load_anchor_doc,
    signature_digest,
    verify_anchor,
)
from amber.anchor import trust as anchor_trust
from amber.anchor.rfc3161 import write_rfc3161_anchor
from amber.packet import SIGNATURE_FILE, verify_packet

_DAY = dt.timedelta(days=1)


def _attach_anchor(packet_dir, authority: "_tsa.TSAAuthority", **mint_kwargs) -> None:
    """Mint a token over sha256(signature.json) and write the anchor sidecars."""
    digest = signature_digest(packet_dir)
    der = authority.mint(digest, **mint_kwargs)
    write_rfc3161_anchor(packet_dir, der)


# --------------------------------------------------------------------------- #
# Positive control: a valid token from a pinned TSA verifies.
# --------------------------------------------------------------------------- #
def test_valid_anchor_verifies(sealed_packet):
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])

    assert res.status is AnchorStatus.VERIFIED
    assert res.ok
    assert res.gen_time and res.gen_time.endswith("Z")
    assert res.tsa_name == "Amber Test TSA"
    assert "no later than" in res.reason and "RFC-3161" in res.reason


def test_anchor_doc_and_token_written(sealed_packet):
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)

    doc = load_anchor_doc(sealed_packet["dir"])
    assert doc["backend"] == "rfc3161"
    assert doc["anchored_object"] == SIGNATURE_FILE
    assert (sealed_packet["dir"] / doc["token"]["path"]).exists()
    # The recorded digest matches sha256(signature.json) at anchor time.
    assert doc["anchored_object_sha256"] == hashlib.sha256(
        (sealed_packet["dir"] / SIGNATURE_FILE).read_bytes()
    ).hexdigest()


# --------------------------------------------------------------------------- #
# MISMATCH: the anchor is for a different attestation (signature.json changed).
# --------------------------------------------------------------------------- #
def test_mismatch_when_signature_changes(sealed_packet):
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)

    sig = sealed_packet["dir"] / SIGNATURE_FILE
    sig.write_bytes(sig.read_bytes() + b" ")  # any change flips the recomputed digest

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])
    assert res.status is AnchorStatus.MISMATCH


# --------------------------------------------------------------------------- #
# UNTRUSTED: a structurally valid token that does not chain to a pinned root.
# --------------------------------------------------------------------------- #
def test_untrusted_root(sealed_packet):
    auth = _tsa.make_authority()
    other = _tsa.make_authority("Some Other Root")
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[other.ca_cert])
    assert res.status is AnchorStatus.UNTRUSTED


def test_embedded_root_cannot_self_trust(sealed_packet):
    """SECURITY: a token that EMBEDS its own self-signed root must NOT self-trust.

    rfc3161-client folds embedded certs into its trust pool; our verifier anchors
    only on the pinned roots, so embedding the CA must not turn an untrusted token
    into a trusted one.
    """
    auth = _tsa.make_authority()
    other = _tsa.make_authority("Some Other Root")
    # embed_ca=True puts the token's own self-signed root inside the token.
    _attach_anchor(sealed_packet["dir"], auth, embed_ca=True)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[other.ca_cert])
    assert res.status is AnchorStatus.UNTRUSTED, "embedded self-signed root must not be trusted"


def test_no_trusted_roots_is_untrusted(sealed_packet):
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[])
    assert res.status is AnchorStatus.UNTRUSTED
    assert "no trusted TSA root" in res.reason


# --------------------------------------------------------------------------- #
# INVALID negative controls (mirrors test_capture_tls_negative_control.py).
# --------------------------------------------------------------------------- #
def test_no_timestamping_eku_is_invalid(sealed_packet):
    auth = _tsa.make_authority(eku=False)
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])
    assert res.status is AnchorStatus.INVALID
    assert "ExtendedKeyUsage" in res.reason or "EKU" in res.reason or "timeStamping" in res.reason


def test_noncritical_eku_is_invalid(sealed_packet):
    auth = _tsa.make_authority(eku=True, eku_critical=False)
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])
    assert res.status is AnchorStatus.INVALID
    assert "critical" in res.reason.lower()


def test_expired_signer_is_invalid(sealed_packet):
    now = dt.datetime.now(dt.UTC)
    auth = _tsa.make_authority(leaf_not_before=now - 60 * _DAY, leaf_not_after=now - _DAY)
    _attach_anchor(sealed_packet["dir"], auth)  # genTime defaults to now, outside the window

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])
    assert res.status is AnchorStatus.INVALID
    assert "genTime" in res.reason


def test_missing_token_file_is_invalid(sealed_packet):
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)
    # Remove the DER token but leave anchor.json: a corrupt anchor, not absent.
    (sealed_packet["dir"] / load_anchor_doc(sealed_packet["dir"])["token"]["path"]).unlink()

    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[auth.ca_cert])
    assert res.status is AnchorStatus.INVALID


# --------------------------------------------------------------------------- #
# ABSENT: no anchor present is the back-compatible default, not an error.
# --------------------------------------------------------------------------- #
def test_absent_when_no_anchor(sealed_packet):
    res = verify_anchor(sealed_packet["dir"], trusted_tsa_certs=[])
    assert res.status is AnchorStatus.ABSENT
    assert not res.ok


def test_anchored_packet_still_verifies_green_on_core_path(sealed_packet):
    """The anchor is a pure sidecar: the forge-proof core path is unchanged."""
    auth = _tsa.make_authority()
    _attach_anchor(sealed_packet["dir"], auth)

    res = verify_packet(sealed_packet["dir"], expected_pubkeys={sealed_packet["public_key_hex"]})
    assert res.ok, "adding an anchor sidecar must not perturb the Merkle/signature core"


# --------------------------------------------------------------------------- #
# The committed-root SHA-256 pin fails closed (mirrors the Bright Data CA pin).
# --------------------------------------------------------------------------- #
def test_trust_pin_rejects_unpinned_cert(tmp_path):
    auth = _tsa.make_authority()
    d = tmp_path / "trusted_tsa"
    d.mkdir()
    (d / "rogue.crt").write_bytes(auth.root_pem)  # present but NOT pinned

    anchor_trust.load_trusted_tsa_certs.cache_clear()
    try:
        with pytest.raises(anchor_trust.TrustError) as ei:
            anchor_trust.load_trusted_tsa_certs(d)
        assert "unpinned" in str(ei.value).lower()
    finally:
        anchor_trust.load_trusted_tsa_certs.cache_clear()


def test_trust_pin_rejects_altered_cert(tmp_path, monkeypatch):
    auth = _tsa.make_authority()
    d = tmp_path / "trusted_tsa"
    d.mkdir()
    (d / "ok.crt").write_bytes(auth.root_pem)
    # Pin a DIFFERENT hash so the committed bytes fail the pin.
    monkeypatch.setitem(anchor_trust.TRUSTED_TSA_SHA256, "ok.crt", "00" * 32)

    anchor_trust.load_trusted_tsa_certs.cache_clear()
    try:
        with pytest.raises(anchor_trust.TrustError) as ei:
            anchor_trust.load_trusted_tsa_certs(d)
        assert "hash mismatch" in str(ei.value).lower()
    finally:
        anchor_trust.load_trusted_tsa_certs.cache_clear()


def test_trust_pin_accepts_correctly_pinned_cert(tmp_path, monkeypatch):
    auth = _tsa.make_authority()
    d = tmp_path / "trusted_tsa"
    d.mkdir()
    pem = auth.root_pem
    (d / "ok.crt").write_bytes(pem)
    monkeypatch.setitem(anchor_trust.TRUSTED_TSA_SHA256, "ok.crt", hashlib.sha256(pem).hexdigest())

    anchor_trust.load_trusted_tsa_certs.cache_clear()
    try:
        certs = anchor_trust.load_trusted_tsa_certs(d)
        assert len(certs) == 1
    finally:
        anchor_trust.load_trusted_tsa_certs.cache_clear()
