# Independent time anchor (RFC-3161)

A sealed Amber packet's `signature.json` proves WHO sealed it and that nothing has
changed since (the Merkle root + ed25519 signature). It does not prove WHEN: a
holder of the signing key could seal a packet today and present it as last month's
observation. The time anchor closes that gap with an independent, externally
anchored time assertion.

## What it does

After a packet is sealed, `anchor_packet` requests an RFC-3161 timestamp token from
an external Time Stamp Authority (TSA) over `sha256(signature.json)` and writes two
sidecar files into the packet directory:

```
amber_packet/
  ...                       (unchanged sealed core)
  anchor.json               auditable index: the claim + metadata
  anchor/rfc3161.tsr        the raw DER TimeStampResp returned by the TSA
```

`verify_packet` then re-checks the token FULLY OFFLINE against a committed,
SHA-256-pinned TSA root and reports:

> signer attestation existed no later than `<genTime>`, asserted by TSA `<name>` (RFC-3161)

That claim is bounded by exactly what RFC-3161 proves. There is deliberately no
"court-admissible", no "certified", and no legal characterisation anywhere; a human
draws any further conclusion.

## Additive and fail-safe

The anchor is a pure SIDECAR created AFTER signing. It is never a Merkle leaf and is
never read by `verify_packet`'s core path (`amber/packet.py` builds and reads leaves
only from `captures/`, `manifest.json`, `facts.json`). So:

- A packet with no anchor verifies GREEN exactly as before (full back-compat).
- Adding an anchor cannot change the forge-proof core verdict.

## Trust model (security-critical)

Trust is anchored ONLY on roots the operator pins, never on a token's own embedded
certificates. This matters: the underlying `rfc3161-client` verifier folds a token's
embedded certs into its trust pool, so a token that embeds its own self-signed root
would self-trust if trust were delegated to it. Instead, `amber/anchor/rfc3161.py`:

1. recomputes `sha256(signature.json)` and checks it against the token's
   messageImprint (mismatch is its own status, not a silent pass),
2. checks the signer leaf has a critical `id-kp-timeStamping` EKU and is valid at
   genTime,
3. makes the trust decision itself in `_chain_to_pinned_root`, walking from the leaf
   to one of the PINNED roots by explicit signature checks (self-signed embedded
   certs are never trust anchors), and only then
4. uses the library verifier, scoped to the matched pinned root, as the final
   CMS-integrity gate.

A regression test (`tests/test_anchor_verify.py::test_embedded_root_cannot_self_trust`)
asserts a token embedding its own self-signed root is reported UNTRUSTED, not
VERIFIED.

Committed roots are SHA-256-pinned in `amber/anchor/trust.py` (mirroring the Bright
Data CA pin in `amber/capture/brightdata.py`): an unpinned or altered committed cert
fails closed. The bundled root is FreeTSA's community root (`amber/keys/trusted_tsa/`),
which is fine for the demo and default offline-verify story; a production deployment
pins its own TSA root.

## Statuses

`VERIFIED` (chains to a pinned root, EKU + validity + imprint all good) · `UNTRUSTED`
(structurally valid token, no chain to a pinned root) · `MISMATCH` (token is for a
different `signature.json`) · `INVALID` (malformed, bad signature, missing/uncritical
EKU, expired) · `ABSENT` (no anchor; benign) · `SKIPPED` (`--no-verify-anchor`).

## CLI

```bash
# Attach an anchor to a sealed packet (ONLINE; the only network-touching command).
anchor_packet amber_packet/ --tsa-url https://freetsa.org/tsr

# Verify offline. The anchor is reported but never changes the verdict by default,
# so an unconfigured trust root cannot turn an anchored packet RED.
verify_packet amber_packet/

# Enforce it: anything other than a VERIFIED anchor fails RED.
verify_packet amber_packet/ --require-anchor

# Supply trust out-of-band (precedence: --tsa-cert > AMBER_TRUSTED_TSA > committed roots).
verify_packet amber_packet/ --require-anchor --tsa-cert path/to/tsa-root.crt
```

## Dependencies + license

`rfc3161-client` (Apache-2.0, the sigstore project) builds + verifies tokens on top
of pyca `cryptography` (already a core dep). It is an OPTIONAL extra (`pip install
amber-web-provenance[anchor]`) and is imported lazily inside `amber/anchor/` only, so
the Phase-1 core and the unit suite run without it. No GPL/LGPL/AGPL enters the
imported set: OpenTimestamps (a possible future second backend) is LGPL and is
therefore never imported, only cited.

## Testing

- Offline (no network): `pytest tests/test_anchor_verify.py tests/test_anchor_cli.py`.
  Tokens, including the adversarial negative controls a real TSA would refuse to mint
  (no-EKU, expired, untrusted), are minted in-process by `tests/_tsa.py`.
- Live (opt-in): `AMBER_ANCHOR_LIVE=1 pytest tests/test_anchor_live_smoke.py` issues a
  real token from FreeTSA and verifies it offline against the committed root.
