# Amber Architecture

Amber produces a **forensically-signed, geo-attributed observation of public web state**. The architecture enforces a hard separation between what a machine can determine deterministically (Layer 1, signed) and what an AI can only interpret (Layer 2, unsigned). That separation is load-bearing: it is why the evidence survives scrutiny and why the demo is not theatre.

---

## The two-layer model

```
                            ┌─────────────────────────────────┐
                            │  Layer 1 — DETERMINISTIC (signed)│
  Bright Data               │                                  │
  residential proxies  ──►  │  capture → extract → floor       │  ──►  signed packet
  (fetcher + geo-witness)   │  (no LLM, no ambiguity)          │       (Merkle + ed25519)
                            └─────────────────────────────────┘
                                         │
                                         ▼
                            ┌─────────────────────────────────┐
                            │  Layer 2 — ADVISORY (unsigned)   │
                            │                                  │
                            │  3-model AI jury                 │  ──►  labeled interpretation
                            │  (gemini / claude / gpt-4o-mini) │       (human confirms)
                            └─────────────────────────────────┘
```

**Layer 1 facts are signed and travel with the packet.** Editing any byte of any capture body, any field in `facts.json`, or any metadata in `manifest.json` breaks the Merkle root, which breaks the ed25519 signature, which prints RED. The evidence is tamper-proof, not just tamper-evident.

**Layer 2 labels are never written into the signed bundle.** An AI label sits outside the chain of custody so it cannot be forged into the evidence. The human-readable label is advisory; the signed fact is what a verifier checks.

---

## Component map

### 1. Capture (`amber/capture/`)

The capture layer fetches the same product URL from multiple countries' residential exits, with several distinct sticky sessions per country, in a same-second batch.

**Key modules:**

| Module | Role |
|---|---|
| `brightdata.py` | Residential proxy client (fetcher + geo-witness). Manages TLS trust (BD CA + system roots), sticky-session auth, concurrent dispatch, and retry policy. NEVER fabricates a body. |
| `retry.py` | Pure classified-retry + jittered-backoff policy (ported from BD MCP PR #155). Classifies transport failures; applied only to THROWN errors, never to returned target statuses. |
| `credentials.py` | BrightDataCredentials loader (proxy mode or API mode). Fails CLOSED with `CredentialsMissing` if absent. |
| `record.py` | `CaptureRecord` dataclass: the unit of work through the capture layer (URL, country, session, exit IP, status, headers, body). |
| `discover.py` | Multi-country concurrent dispatch: fans out `N_SESSIONS_PER_COUNTRY` sticky sessions per country, captures in parallel, collects results. |
| `harness.py` | Top-level orchestrator for a full capture run: calls discover, then hands records to the floor. |

**The geo-witness guarantee:** Each capture session routes a tiny IP-echo request through the same sticky session before the product fetch to record the real residential exit IP. The `proxy_reported_country` (from Bright Data's username routing) plus the RIR-attributed exit IP are two independent sources that must agree before a geo claim is asserted.

### 2. Floor (`amber/capture/floor.py`)

The floor is the deterministic measurement-validity gate. Given the same-second batch of `CaptureRecord`s, it computes Layer-1 facts:

- **Per-capture:** price extraction, currency, GTIN, soft-block verdict, factual state, two-source geo-attribution, net-of-tax price.
- **Within-country control:** groups captures by country and checks that all distinct residential exits within the same country agree on price. If they do not agree, the spread is recorded; a zero spread is the within-country control signal that the price is real, not an exit-IP artifact.
- **Cross-country delta:** the net-of-tax price difference between the two countries, the SKU-identity confidence (GTIN match), and the dollarized business impact.

**Hard rules enforced here:**
- A soft-block forces `INCONCLUSIVE` regardless of any geo-reason text. A challenge page cannot contribute a `GEO_BLOCKED` signal.
- `GEO_BLOCKED` requires >=2 CAUSALLY-INDEPENDENT signals (two signals from the same causal origin count as one).
- `INCONCLUSIVE` never auto-promotes.

### 3. Packet (`amber/packet.py`)

The packet sealer assembles the signed evidence bundle:

```
amber_packet/
  captures/<capture_id>.body   raw bytes of each fetched response
  manifest.json                per-capture metadata + sha256(body)
  facts.json                   Layer-1 DETERMINISTIC facts (no LLM)
  merkle.json                  ordered leaf hashes + the Merkle root
  signature.json               ed25519 signature over the Merkle root + pubkey
```

**Merkle construction (RFC 6962):**

Leaves, in a fixed deterministic order:
1. `sha256-leaf(body)` for each capture, ordered by `capture_id`
2. `sha256-leaf(canonical_bytes(manifest.json))`
3. `sha256-leaf(canonical_bytes(facts.json))`

Because `facts.json` is itself a leaf, editing any signed number changes its leaf hash, which changes the Merkle root, which invalidates the ed25519 signature. This is THE TAMPER PROOF.

### 4. Verifier (`amber/verifier.py`, `amber/signer.py`)

- **`signer.py`:** Signs a Merkle root with a locally-held ed25519 private key. The private key is never committed; only the public key enters the trusted signer allowlist.
- **`verifier.py`:** Re-derives every leaf hash from the committed bytes, rebuilds the Merkle tree, and checks the ed25519 signature against the allowlisted public key. Exits GREEN or RED.
- **`verify_packet` CLI:** The offline verifiable receipt. Can be run on a clean clone with no Amber account or network by pinning the signer public key via `--pubkey`.

### 5. Supporting modules

| Module | Role |
|---|---|
| `amber/capture/extract.py` | Deterministic extraction of price, currency, GTIN, availability from raw HTML/JSON. Priority: JSON-LD schema.org, then OG meta tags, then plain JSON API body. |
| `amber/capture/geoattr.py` | Two-source geo-attribution: RIR-attributed exit IP + response geo-signals (Content-Language, currency, geo-redirect). Records `CONFIRMED` / `EXIT_ONLY` / `CONFLICT`. |
| `amber/capture/softblock.py` | Anti-bot / soft-block detection. Uses signal-based detection (HTTP status, Cloudflare/Akamai/PerimeterX markers) rather than vibe-based. |
| `amber/capture/state.py` | Per-geo factual-state classification with the `GEO_BLOCKED` >=2-signal floor. |
| `amber/capture/vat.py` | Jurisdiction-correct VAT table + net-of-tax computation. Rates carry a statutory citation and effectivity date. |
| `amber/capture/identity.py` | SKU-identity confidence (GTIN match across captures). |
| `amber/merkle.py` | RFC 6962 SHA-256 Merkle tree (ported from Reef's Go implementation, MIT-licensed port to avoid GPL `pymerkle`). |
| `amber/business/dollarize.py` | Dollarized margin-leak estimate: net-of-tax delta x labeled volume assumption. Volume is never signed; only the per-unit delta is. |
| `amber/jury/` | Layer-2 AI jury (3 models, gold-set evaluation, consensus scoring). Output is UNSIGNED advisory. |
| `amber/memory/` | Temporal-persistence layer: multi-capture sequence for trend tracking (Phase 2). |
| `amber/workflow/` | TriggerWare.ai event-driven automated workflow integration (Phase 2). |

---

## Data flow (a single capture run)

```
user invokes capture_cli
       │
       ▼
credentials.load()          ← BrightDataCredentials from .env
       │
       ▼
discover.dispatch()         ← N_COUNTRIES × N_SESSIONS concurrent proxy fetches
  ├─ brightdata._fetch_via_proxy() × N  (same second, distinct sessions)
  ├─ retry._with_retry() on transport errors only
  └─ → list[CaptureRecord]
       │
       ▼
floor.analyse_floor()       ← deterministic, no LLM
  ├─ extract.extract() per record
  ├─ softblock.detect() per record
  ├─ state.classify() per record
  ├─ geoattr.attribute() per record
  ├─ vat.lookup_rate() + net_of_tax() per record
  ├─ within-country control (intra-country spread)
  ├─ cross-country delta (net-of-tax)
  └─ → facts dict (amber/facts@2 schema)
       │
       ▼
packet.seal_packet()
  ├─ write capture bodies to captures/
  ├─ write manifest.json
  ├─ write facts.json
  ├─ compute Merkle leaves (RFC 6962)
  ├─ merkle_root() → root
  ├─ signer.sign_root(root) → ed25519 signature
  └─ write merkle.json + signature.json
       │
       ▼
verify_packet (offline)     ← re-derives, checks signature → GREEN or RED
```

---

## Security properties

| Property | How it's enforced |
|---|---|
| Tamper-proof facts | Every fact is a Merkle leaf; editing any byte changes the root; ed25519 fails |
| No forged re-sign | Signer private key is never committed; verifier uses an independently-supplied pubkey |
| No fabricated data | `brightdata.py` fails CLOSED (`CredentialsMissing`) if no credentials; never returns synthetic bodies |
| No LLM in the evidence chain | Layer-2 jury output is excluded from the signed bundle by design |
| Key-substitution resistance | `verify_packet` pins the signer pubkey via `--pubkey` (out-of-band); the repo's `trusted_signers.txt` is a secondary convenience, not the ground truth |
| TLS integrity | Bright Data CA pinned and hash-verified; `check_hostname` and `CERT_REQUIRED` kept ON; negative-control test asserts that a wrong CA still fails |
| Soft-block honesty | Anti-bot gate on a challenge page cannot produce a `GEO_BLOCKED` verdict; it forces `INCONCLUSIVE` |

---

## License

MIT. All dependencies are MIT/Apache/BSD. `pymerkle` (GPL) and `browsertrix-crawler` (AGPL) are cited but never imported.
