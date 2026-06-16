# Amber CLI Reference

Amber ships four entry-point commands. All require the package installed: `pip install -e ".[dev]"`.

---

## `verify_packet`

Offline verifier. Re-derives every leaf hash from the committed capture bytes, rebuilds the Merkle tree, and checks the ed25519 signature against a pinned public key. Prints **GREEN** (exit 0) or **RED** (exit 1).

**Usage:**

```
verify_packet <packet_dir> [--pubkey <hex>] [--verbose]
```

**Arguments:**

| Argument | Description |
|---|---|
| `packet_dir` | Path to the amber packet directory (must contain `manifest.json`, `facts.json`, `merkle.json`, `signature.json`, and a `captures/` subdirectory). |
| `--pubkey <hex>` | Pin the signer's ed25519 public key (64-char hex). When supplied, the verifier checks ONLY this key, not the repo's `trusted_signers.txt` — this is the out-of-band trust model that makes the receipt independently verifiable on a clean clone. |
| `--verbose` | Print per-leaf hash details and the reconstructed Merkle tree. |

**Exit codes:**

| Code | Meaning |
|---|---|
| `0` | GREEN: all leaves verify, Merkle root matches, signature valid, signer is trusted. |
| `1` | RED: any check failed (body hash mismatch, root mismatch, signature invalid, untrusted signer, missing file). |

**Example:**

```console
# Verify the committed golden packet against the published signer key
verify_packet samples/live_packet \
  --pubkey f2de2b5f14785372ced46288f3009448db17495312fe0492377fd14b036a5dc8

# Expected output on a clean repo:
# VERIFIED GREEN — chain of custody intact
# root: c5a6fc38…
# signer: f2de2b5f… (trusted)
```

**Tamper demonstration:**

```console
# Edit one byte of facts.json, then re-verify
echo "tampered" >> samples/live_packet/facts.json
verify_packet samples/live_packet --pubkey f2de2b5f…
# → RED, CHAIN OF CUSTODY BROKEN: facts.json leaf hash mismatch

# Revert and verify again
git checkout samples/live_packet/facts.json
verify_packet samples/live_packet --pubkey f2de2b5f…
# → VERIFIED GREEN
```

---

## `capture_cli` / `python -m amber.capture_cli`

Live capture: runs a same-second multi-country residential fetch, applies the measurement floor, seals a signed packet, and prints the facts summary.

**Usage:**

```
capture_cli [--url <url>] [--countries <cc,...>] [--sessions <n>] [--out <dir>]
```

**Arguments:**

| Argument | Default | Description |
|---|---|---|
| `--url` | the hardcoded demo SKU | The product URL to capture. Must be a public product page. |
| `--countries` | `DE,BE` | Comma-separated ISO-3166-1 alpha-2 country codes. At least 2 required for a cross-country comparison. |
| `--sessions` | `3` | Number of distinct residential sessions (= distinct exit IPs) per country. Minimum 2 to establish the within-country control. |
| `--out` | `./amber_packet_<ts>` | Output directory for the sealed packet. Created if absent. |
| `--category` | `standard` | VAT product category (`standard`, `books`, `food`). Controls the net-of-tax rate applied. |

**Environment / credentials:**

The capture layer reads credentials from the environment (or a `.env` file). Two modes are auto-detected:

| Mode | Variables required |
|---|---|
| Proxy (residential super-proxy) | `BRD_CUSTOMER`, `BRD_ZONE`, `BRD_PASSWORD` |
| API (Web Unlocker / request API) | `BRD_API_TOKEN` |

If no credentials are found, `capture_cli` prints `CredentialsMissing` and exits 1 without making any network call.

**What is captured:**

For each country x session, a `CaptureRecord` is produced containing:
- The raw response body (committed as `captures/<id>.body`)
- Response headers
- HTTP status
- The residential exit IP (derived by routing an IP-echo through the same sticky session)
- The Bright Data proxy-reported country (Source-1 geo-attribution input)

**Output:**

```
amber_packet/
  captures/<capture_id>.body   raw response bytes (binary, never decoded)
  manifest.json                per-capture metadata + sha256(body)
  facts.json                   Layer-1 signed facts (amber/facts@2 schema)
  merkle.json                  ordered leaf hashes + the Merkle root
  signature.json               ed25519 signature over the Merkle root + pubkey
```

**Example:**

```console
# Live capture (requires BD credentials in .env)
python -m amber.capture_cli --url https://example.com/product/sku-1 \
  --countries DE,BE,FR --sessions 3 --out ./my_packet

# Verify the result immediately
verify_packet ./my_packet --pubkey <your-signer-pubkey>
```

---

## `amber-jury`

Runs the Layer-2 AI jury over a sealed packet's facts. The jury output is **unsigned advisory**: it is intentionally excluded from the signed packet and never interpreted as a legal conclusion.

**Usage:**

```
amber-jury <packet_dir> [--models <list>] [--goldset]
```

**Arguments:**

| Argument | Default | Description |
|---|---|---|
| `packet_dir` | required | Path to a sealed amber packet. The jury reads `facts.json` from this directory. |
| `--models` | `gemini,claude,gpt4o-mini` | Comma-separated list of AI models to query. Each produces an independent label. |
| `--goldset` | off | Run the jury over the committed gold-set evaluation fixtures and print per-model accuracy. |

**Output:**

The jury prints per-model verdicts (e.g. `GEO_BLOCKED: 0.95 confidence`) and a consensus score. The output is printed to stdout only; nothing is written into the packet directory. Layer-2 labels are NEVER committed to the signed bundle.

**Gold-set evaluation:**

```console
amber-jury goldset
# Prints per-model accuracy on the hand-labeled gold set:
# gemini-2.0-flash:   1.000 (perfect)
# claude-sonnet-4-5:  0.875
# gpt-4o-mini:        0.750
# 3-model consensus:  0.875
```

---

## `amber-memory`

Temporal-persistence layer (Phase 2): stores a signed packet into the Cognee knowledge graph and queries the historical sequence of price observations for a SKU.

**Usage:**

```
amber-memory persist <packet_dir>
amber-memory query <gtin> [--countries <cc,...>] [--since <date>]
```

**Subcommands:**

| Subcommand | Description |
|---|---|
| `persist <packet_dir>` | Ingest the signed packet into the Cognee store. The packet's GTIN, countries, net-of-tax prices, and signed root are stored as a timestamped observation. |
| `query <gtin>` | Retrieve the historical sequence of signed observations for a GTIN, optionally filtered by country and date range. |

---

## Notes on the layer boundary

The CLI commands enforce the Layer 1 / Layer 2 boundary:

- `capture_cli` and `verify_packet` operate entirely on Layer 1 (deterministic, signed facts).
- `amber-jury` operates on Layer 2 (AI advisory, unsigned).
- The two layers are never mixed: the jury reads `facts.json` but its output is never written back into the packet.

This separation is enforced structurally, not by convention: `seal_packet` does not accept jury output as an argument, and `verify_packet` does not look for jury labels in the packet directory.
