# Trusted TSA roots (RFC-3161 time anchor)

This directory holds the **public** root certificate(s) of the Time Stamp
Authorities that `verify_packet` will trust when checking a packet's RFC-3161 time
anchor (`anchor.json` + `anchor/rfc3161.tsr`). Verification is fully offline: the
token chains to one of these committed roots, so no network is needed to confirm a
packet's seal time.

| File | Committed? | What it is |
|---|---|---|
| `<tsa>.crt` | **yes** (public) | a TSA root certificate, SHA-256-pinned in `amber/anchor/trust.py` |

## Why these are pinned

These certs are loaded into the verification trust set, so a substituted cert file
would silently widen what the verifier trusts. Each committed `*.crt` is therefore
**SHA-256-pinned** in `TRUSTED_TSA_SHA256` (in `amber/anchor/trust.py`). A cert
file that is unpinned, or whose bytes do not match its pin, is **refused**
(fail-closed), never trusted. This mirrors the Bright Data CA pin in
`amber/capture/brightdata.py`.

To add a TSA root: download it, verify its provenance, then add one line to
`TRUSTED_TSA_SHA256` mapping the filename to `sha256(file bytes)`, and commit the
`.crt` here. The `.gitattributes` rule `amber/keys/trusted_tsa/** -text` keeps the
bytes exact (no EOL conversion).

## Override (out-of-band trust at runtime)

Verification trust precedence, highest first:

1. `--tsa-cert <path>` (repeatable) on `verify_packet`
2. `AMBER_TRUSTED_TSA` (path(s))
3. the committed, pinned roots in this directory

Operator-supplied certs (1 and 2) are loaded unpinned, exactly like `--pubkey`:
they are an explicit out-of-band trust decision made at run time.
