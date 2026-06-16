"""RFC-3161 time-anchor backend.

Issuing (ONLINE) sends a timestamp request over ``sha256(signature.json)`` to a
TSA and stores the response. Verification (OFFLINE) is the security-critical path
and is deliberately conservative:

The TRUST decision (does the signer cert chain to a root we pin?) is made HERE, in
``_chain_to_pinned_root``, using only the committed/pinned roots as anchors and
explicit signature checks. We do NOT delegate trust to ``rfc3161_client``'s
verifier, because it folds the token's OWN embedded certificates into its trust
pool, so a token that embeds a self-signed root would otherwise self-trust. The
library verifier is used only as the CMS-INTEGRITY gate, scoped to the single
pinned root we already established, after our own trust decision has passed.

``rfc3161_client`` (Apache-2.0) and ``requests`` (Apache-2.0) are imported lazily,
so the Phase-1 core never needs the optional ``anchor`` extra.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.x509.oid import NameOID

from amber.anchor import (
    ANCHOR_DIR,
    ANCHOR_FILE,
    ANCHORED_OBJECT,
    DIGEST_ALGORITHM,
    RFC3161_TOKEN_REL,
    SCHEMA,
    AnchorResult,
    AnchorStatus,
)
from amber.anchor.base import AnchorBackend
from amber.anchor.trust import load_trusted_tsa_certs
from amber.packet import SIGNATURE_FILE
from amber.signer import canonical_json

DEFAULT_TSA_URL = "https://freetsa.org/tsr"
_SHA256_OID = x509.ObjectIdentifier("2.16.840.1.101.3.4.2.1")
_MAX_CHAIN_DEPTH = 8


def _claim(gen_iso: str, tsa_name: str | None) -> str:
    return (
        f"signer attestation existed no later than {gen_iso}, "
        f"asserted by TSA {tsa_name or 'unknown'} (RFC-3161)"
    )


def _iso(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cn(cert: x509.Certificate) -> str:
    attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return attrs[0].value if attrs else cert.subject.rfc4514_string()


def _embedded_certs(resp) -> list[x509.Certificate]:
    return [x509.load_der_x509_certificate(c) for c in resp.signed_data.certificates]


def _leaf_cert(resp) -> x509.Certificate | None:
    """The signer leaf, identified by the SignerInfo's issuer + serial (signed)."""
    sis = list(resp.signed_data.signer_infos)
    if len(sis) != 1:
        return None
    si = sis[0]
    for cert in _embedded_certs(resp):
        if cert.issuer == si.issuer and cert.serial_number == si.serial_number:
            return cert
    return None


def _eku_problem(leaf: x509.Certificate) -> str | None:
    """Return a reason string if the leaf is not a valid RFC-3161 timestamping cert."""
    try:
        ext = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage)
    except x509.ExtensionNotFound:
        return "signer certificate lacks the ExtendedKeyUsage extension"
    if not ext.critical:
        return "signer certificate ExtendedKeyUsage is not marked critical (RFC 3161 2.3)"
    if x509.ExtendedKeyUsageOID.TIME_STAMPING not in ext.value:
        return "signer certificate lacks the id-kp-timeStamping EKU"
    return None


def _valid_at(cert: x509.Certificate, when: dt.datetime) -> bool:
    return cert.not_valid_before_utc <= when <= cert.not_valid_after_utc


def _signature_ok(cert: x509.Certificate, issuer: x509.Certificate) -> bool:
    """True if ``issuer``'s public key signed ``cert`` (RSA or ECDSA)."""
    pub = issuer.public_key()
    try:
        if isinstance(pub, rsa.RSAPublicKey):
            pub.verify(
                cert.signature,
                cert.tbs_certificate_bytes,
                padding.PKCS1v15(),
                cert.signature_hash_algorithm,
            )
        elif isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(cert.signature, cert.tbs_certificate_bytes, ec.ECDSA(cert.signature_hash_algorithm))
        else:
            return False
        return True
    except Exception:
        return False


def _chain_to_pinned_root(
    leaf: x509.Certificate,
    embedded: list[x509.Certificate],
    roots: list[x509.Certificate],
    when: dt.datetime,
) -> x509.Certificate | None:
    """Return the pinned root the leaf chains to, or None.

    Trust anchors are ONLY the pinned ``roots``. Embedded certs may serve as
    intermediates but never as anchors, and self-signed embedded certs are ignored
    as intermediates, so a token cannot self-trust by embedding its own root. Each
    link's signature is verified and each cert must be valid at ``when`` (genTime).
    """
    intermediates = [c for c in embedded if c.subject != c.issuer]
    current = leaf
    seen: set[bytes] = set()
    for _ in range(_MAX_CHAIN_DEPTH):
        for root in roots:
            if (
                root.subject == current.issuer
                and _valid_at(root, when)
                and _signature_ok(current, root)
            ):
                return root
        nxt = None
        for inter in intermediates:
            if (
                inter.subject == current.issuer
                and _valid_at(inter, when)
                and _signature_ok(current, inter)
            ):
                nxt = inter
                break
        if nxt is None:
            return None
        fp = nxt.fingerprint(hashes.SHA256())
        if fp in seen:
            return None
        seen.add(fp)
        current = nxt
    return None


def write_rfc3161_anchor(packet_dir: str | Path, response_der: bytes, *, tsa_url: str | None = None) -> dict:
    """Write the anchor sidecars (``anchor/rfc3161.tsr`` + ``anchor.json``).

    Shared by the issuing path and the offline tests so the on-disk schema has a
    single source of truth. ``anchor.json`` is an auditable index; verification
    recomputes everything from the raw token + ``signature.json`` and never trusts
    these recorded fields.
    """
    from rfc3161_client import decode_timestamp_response

    pkt = Path(packet_dir)
    resp = decode_timestamp_response(response_der)
    gen_iso = _iso(resp.tst_info.gen_time)
    leaf = _leaf_cert(resp)
    tsa_name = _cn(leaf) if leaf is not None else None
    digest_hex = hashlib.sha256((pkt / SIGNATURE_FILE).read_bytes()).hexdigest()

    (pkt / ANCHOR_DIR).mkdir(parents=True, exist_ok=True)
    (pkt / RFC3161_TOKEN_REL).write_bytes(response_der)

    doc = {
        "schema": SCHEMA,
        "backend": "rfc3161",
        "anchored_object": ANCHORED_OBJECT,
        "anchored_object_sha256": digest_hex,
        "digest_algorithm": DIGEST_ALGORITHM,
        "token": {"format": "rfc3161-timestampresp-der", "path": RFC3161_TOKEN_REL},
        "tsa": {"name": tsa_name, "url": tsa_url},
        "gen_time": gen_iso,
        "created_at": _now_iso(),
        "claim": _claim(gen_iso, tsa_name),
    }
    (pkt / ANCHOR_FILE).write_bytes(canonical_json(doc))
    return doc


class Rfc3161Backend(AnchorBackend):
    name = "rfc3161"

    def verify(self, packet_dir, doc, *, trusted_tsa_certs=None, online=False) -> AnchorResult:
        pkt = Path(packet_dir)
        token_rel = (doc.get("token") or {}).get("path") or RFC3161_TOKEN_REL
        token_path = pkt / token_rel
        if not token_path.exists():
            return AnchorResult(AnchorStatus.INVALID, f"token file missing: {token_rel}", backend="rfc3161")

        # Recompute the anchored digest from signature.json (never trust anchor.json).
        digest = hashlib.sha256((pkt / SIGNATURE_FILE).read_bytes()).digest()

        from rfc3161_client import PKIStatus, VerifierBuilder, decode_timestamp_response
        from rfc3161_client.errors import VerificationError

        try:
            resp = decode_timestamp_response(token_path.read_bytes())
        except Exception as exc:  # noqa: BLE001 - any parse failure is a malformed token
            return AnchorResult(AnchorStatus.INVALID, f"could not parse RFC-3161 token: {exc}", backend="rfc3161")

        if PKIStatus(resp.status) != PKIStatus.GRANTED:
            return AnchorResult(AnchorStatus.INVALID, "TSA did not grant the timestamp (PKIStatus != granted)", backend="rfc3161")

        imprint = resp.tst_info.message_imprint
        if imprint.hash_algorithm != _SHA256_OID:
            return AnchorResult(AnchorStatus.INVALID, f"unexpected messageImprint hash algorithm {imprint.hash_algorithm.dotted_string}", backend="rfc3161")
        if imprint.message != digest:
            return AnchorResult(
                AnchorStatus.MISMATCH,
                "anchor is for a different attestation: token messageImprint does not match sha256(signature.json)",
                backend="rfc3161",
            )

        leaf = _leaf_cert(resp)
        if leaf is None:
            return AnchorResult(AnchorStatus.INVALID, "no signer leaf certificate found for the SignerInfo", backend="rfc3161")

        eku = _eku_problem(leaf)
        if eku is not None:
            return AnchorResult(AnchorStatus.INVALID, eku, backend="rfc3161")

        gen_time = resp.tst_info.gen_time
        if not _valid_at(leaf, gen_time):
            return AnchorResult(
                AnchorStatus.INVALID,
                f"signer certificate not valid at genTime {_iso(gen_time)} (expired or not yet valid)",
                backend="rfc3161",
            )

        roots = list(trusted_tsa_certs) if trusted_tsa_certs is not None else list(load_trusted_tsa_certs())
        if not roots:
            return AnchorResult(
                AnchorStatus.UNTRUSTED,
                "no trusted TSA root available to anchor verification (supply --tsa-cert / AMBER_TRUSTED_TSA or commit a pinned root)",
                backend="rfc3161",
                gen_time=_iso(gen_time),
                tsa_name=_cn(leaf),
                digest_alg=DIGEST_ALGORITHM,
            )

        root = _chain_to_pinned_root(leaf, _embedded_certs(resp), roots, gen_time)
        if root is None:
            return AnchorResult(
                AnchorStatus.UNTRUSTED,
                "signer certificate does not chain to a trusted TSA root",
                backend="rfc3161",
                gen_time=_iso(gen_time),
                tsa_name=_cn(leaf),
                digest_alg=DIGEST_ALGORITHM,
            )

        # CMS-integrity gate: confirm the leaf actually signed THIS TSTInfo, scoped
        # to the single pinned root we just established (so an embedded rogue root
        # cannot influence the result). Trust was already decided above.
        try:
            VerifierBuilder(roots=[root]).build().verify(resp, digest)
        except VerificationError as exc:
            return AnchorResult(AnchorStatus.INVALID, f"token failed cryptographic verification: {exc}", backend="rfc3161")

        gen_iso = _iso(gen_time)
        tsa_name = _cn(leaf)
        return AnchorResult(
            AnchorStatus.VERIFIED,
            _claim(gen_iso, tsa_name),
            backend="rfc3161",
            gen_time=gen_iso,
            tsa_name=tsa_name,
            digest_alg=DIGEST_ALGORITHM,
        )

    def anchor(self, packet_dir, *, tsa_url=None, timeout=30) -> AnchorResult:
        import requests
        from rfc3161_client import HashAlgorithm, TimestampRequestBuilder

        pkt = Path(packet_dir)
        sig_path = pkt / SIGNATURE_FILE
        if not sig_path.exists():
            raise FileNotFoundError(f"{SIGNATURE_FILE} not found in {pkt}: seal the packet before anchoring")

        url = tsa_url or os.environ.get("AMBER_TSA_URL") or DEFAULT_TSA_URL
        request = (
            TimestampRequestBuilder()
            .data(sig_path.read_bytes())
            .hash_algorithm(HashAlgorithm.SHA256)
            .cert_request(cert_request=True)
            .build()
        )
        resp = requests.post(
            url,
            data=request.as_bytes(),
            headers={
                "Content-Type": "application/timestamp-query",
                "Accept": "application/timestamp-reply",
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        write_rfc3161_anchor(pkt, resp.content, tsa_url=url)

        # Return the OFFLINE re-verification so the operator sees the verdict now.
        from amber.anchor import load_anchor_doc

        return self.verify(pkt, load_anchor_doc(pkt), trusted_tsa_certs=None, online=False)
