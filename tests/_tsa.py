"""In-process RFC-3161 Time Stamp Authority for offline anchor tests.

``rfc3161-client`` (the runtime dep) issues timestamp REQUESTS and verifies
RESPONSES, but it does not mint responses, that is a TSA's job. To exercise the
verifier fully offline, including the adversarial negative controls a real public
TSA would refuse to produce (a signer cert with no ``timeStamping`` EKU, an
expired signer cert, a token from an untrusted CA), we mint tokens here with
``cryptography`` (cert factory) + ``asn1crypto`` (the CMS/TSTInfo structure).

This mirrors ``tests/test_capture_tls_negative_control.py``, which mints leaf
certs in-process to drive the TLS negative controls. Nothing here touches the
network and no private key is ever committed.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass

from asn1crypto import algos, cms, core, tsp, x509 as a_x509
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

_DAY = dt.timedelta(days=1)


def new_rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_ca(key: rsa.RSAPrivateKey, name: str) -> x509.Certificate:
    """A self-signed CA certificate (the trust root we pin in tests)."""
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _DAY)
        .not_valid_after(now + 3650 * _DAY)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )


def make_tsa_leaf(
    *,
    ca_cert: x509.Certificate,
    ca_key: rsa.RSAPrivateKey,
    leaf_key: rsa.RSAPrivateKey,
    cn: str = "Amber Test TSA",
    eku: bool = True,
    eku_critical: bool = True,
    not_before: dt.datetime | None = None,
    not_after: dt.datetime | None = None,
) -> x509.Certificate:
    """A TSA signing leaf issued by ``ca_cert``.

    A real RFC-3161 signer carries the ``id-kp-timeStamping`` EKU marked critical;
    the ``eku``/``eku_critical`` knobs let tests mint the negative controls.
    ``not_before``/``not_after`` let tests mint an already-expired signer.
    """
    now = dt.datetime.now(dt.UTC)
    nb = not_before if not_before is not None else now - _DAY
    na = not_after if not_after is not None else now + 365 * _DAY
    builder = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(nb)
        .not_valid_after(na)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    )
    if eku:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.TIME_STAMPING]),
            critical=eku_critical,
        )
    return builder.sign(ca_key, hashes.SHA256())


def mint_timestamp_response(
    digest: bytes,
    *,
    leaf_cert: x509.Certificate,
    leaf_key: rsa.RSAPrivateKey,
    ca_cert: x509.Certificate,
    gen_time: dt.datetime | None = None,
    embed_ca: bool = False,
    serial_number: int = 1,
    status: str = "granted",
) -> bytes:
    """Mint a DER ``TimeStampResp`` over ``digest`` (a sha256), signed by the leaf.

    ``embed_ca=False`` mirrors real TSAs (the token carries the leaf, the verifier
    supplies the root out-of-band), so the UNTRUSTED path is genuinely exercised.
    ``gen_time`` defaults to now; a value outside the leaf's validity window drives
    the expired-cert control.
    """
    gen_time = gen_time if gen_time is not None else dt.datetime.now(dt.UTC)
    leaf_a = a_x509.Certificate.load(leaf_cert.public_bytes(serialization.Encoding.DER))
    ca_a = a_x509.Certificate.load(ca_cert.public_bytes(serialization.Encoding.DER))

    tst_info = tsp.TSTInfo(
        {
            "version": "v1",
            "policy": "1.3.6.1.4.1.99999.1",  # arbitrary test policy OID
            "message_imprint": tsp.MessageImprint(
                {
                    "hash_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
                    "hashed_message": digest,
                }
            ),
            "serial_number": serial_number,
            "gen_time": gen_time,
        }
    )
    eci = cms.EncapsulatedContentInfo(
        {"content_type": "tst_info", "content": core.ParsableOctetString(tst_info.dump())}
    )
    signed_attrs = cms.CMSAttributes(
        [
            cms.CMSAttribute({"type": "content_type", "values": ["tst_info"]}),
            cms.CMSAttribute(
                {"type": "message_digest", "values": [hashlib.sha256(tst_info.dump()).digest()]}
            ),
        ]
    )
    signature = leaf_key.sign(signed_attrs.dump(), padding.PKCS1v15(), hashes.SHA256())
    signer_info = cms.SignerInfo(
        {
            "version": "v1",
            "sid": cms.SignerIdentifier(
                {
                    "issuer_and_serial_number": cms.IssuerAndSerialNumber(
                        {"issuer": leaf_a.issuer, "serial_number": leaf_a.serial_number}
                    )
                }
            ),
            "digest_algorithm": algos.DigestAlgorithm({"algorithm": "sha256"}),
            "signed_attrs": signed_attrs,
            "signature_algorithm": algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa"}),
            "signature": signature,
        }
    )
    certs = [cms.CertificateChoices({"certificate": leaf_a})]
    if embed_ca:
        certs.append(cms.CertificateChoices({"certificate": ca_a}))
    signed_data = cms.SignedData(
        {
            "version": "v3",  # eContentType != id-data => CMS SignedData is v3
            "digest_algorithms": [algos.DigestAlgorithm({"algorithm": "sha256"})],
            "encap_content_info": eci,
            "certificates": cms.CertificateSet(certs),
            "signer_infos": [signer_info],
        }
    )
    token = cms.ContentInfo({"content_type": "signed_data", "content": signed_data})
    resp = tsp.TimeStampResp(
        {"status": tsp.PKIStatusInfo({"status": status}), "time_stamp_token": token}
    )
    return resp.dump()


@dataclass
class TSAAuthority:
    """A minted CA + TSA signing leaf, with a convenience token minter."""

    ca_cert: x509.Certificate
    ca_key: rsa.RSAPrivateKey
    leaf_cert: x509.Certificate
    leaf_key: rsa.RSAPrivateKey

    def mint(self, digest: bytes, **kwargs) -> bytes:
        kwargs.setdefault("leaf_cert", self.leaf_cert)
        kwargs.setdefault("leaf_key", self.leaf_key)
        kwargs.setdefault("ca_cert", self.ca_cert)
        return mint_timestamp_response(digest, **kwargs)

    @property
    def root_pem(self) -> bytes:
        return self.ca_cert.public_bytes(serialization.Encoding.PEM)


def make_authority(
    name: str = "Amber Test TSA Root",
    *,
    eku: bool = True,
    eku_critical: bool = True,
    leaf_not_before: dt.datetime | None = None,
    leaf_not_after: dt.datetime | None = None,
) -> TSAAuthority:
    """Build a complete test authority (CA + signing leaf + keys)."""
    ca_key = new_rsa_key()
    ca_cert = make_ca(ca_key, name)
    leaf_key = new_rsa_key()
    leaf_cert = make_tsa_leaf(
        ca_cert=ca_cert,
        ca_key=ca_key,
        leaf_key=leaf_key,
        eku=eku,
        eku_critical=eku_critical,
        not_before=leaf_not_before,
        not_after=leaf_not_after,
    )
    return TSAAuthority(ca_cert=ca_cert, ca_key=ca_key, leaf_cert=leaf_cert, leaf_key=leaf_key)
