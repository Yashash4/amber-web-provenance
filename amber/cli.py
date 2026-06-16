"""Command-line entry points: ``verify_packet`` and ``seal_packet``.

``verify_packet`` is the demo instrument — it re-verifies a sealed packet fully
offline and prints a GREEN "VERIFIED" / RED "CHAIN OF CUSTODY BROKEN" verdict,
exiting 0 / non-zero respectively. THE TAMPER PROOF runs this live: edit the
exported packet → RED → revert → GREEN.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from amber.packet import VerifyResult, load_trusted_signers, verify_packet

# ANSI colours, auto-disabled when stdout is not a TTY or NO_COLOR is set.
_RESET = "\033[0m"
_GREEN = "\033[1;32m"
_RED = "\033[1;31m"
_DIM = "\033[2m"


def _supports_color(stream) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("AMBER_FORCE_COLOR"):
        return True
    return hasattr(stream, "isatty") and stream.isatty()


def _c(text: str, color: str, stream) -> str:
    return f"{color}{text}{_RESET}" if _supports_color(stream) else text


def _print_report(result: VerifyResult, packet_dir: Path, stream) -> None:
    stream.write(f"verify_packet: {packet_dir}\n")
    for node, ok, detail in result.checks:
        mark = _c("OK  ", _GREEN, stream) if ok else _c("FAIL", _RED, stream)
        stream.write(f"  [{mark}] {node}: {detail}\n")
    stream.write("\n")
    if result.ok:
        stream.write(_c("  [OK] VERIFIED -- chain of custody intact\n", _GREEN, stream))
    else:
        stream.write(_c("  [X] CHAIN OF CUSTODY BROKEN\n", _RED, stream))
        broken = result.broken_node or "(unknown)"
        stream.write(
            _c(f"  broken at: {broken}\n", _RED, stream)
            + _c(f"  {result.detail}\n", _DIM, stream)
        )


def _hex_pubkey(value: str) -> str:
    """argparse type: validate a 64-char (32-byte) hex ed25519 public key."""
    v = value.strip().lower()
    try:
        raw = bytes.fromhex(v)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not valid hex: {value!r}") from exc
    if len(raw) != 32:
        raise argparse.ArgumentTypeError(
            f"ed25519 public key must be 32 bytes (64 hex chars), got {len(raw)}"
        )
    return v


def _resolve_trusted(cli_pubkeys: list[str] | None) -> tuple[set[str], str]:
    """Resolve the trusted signer set + a human label of where it came from.

    Precedence: explicit ``--pubkey`` (repeatable) > ``AMBER_TRUSTED_PUBKEY``
    (comma/space separated) > the committed ``amber/keys/trusted_signers.txt``
    allowlist. The committed allowlist is the default so a fresh clone verifies
    the golden packet GREEN against the pinned demo key with no extra flags.
    """
    if cli_pubkeys:
        return {k.lower() for k in cli_pubkeys}, "--pubkey (CLI)"
    env = os.environ.get("AMBER_TRUSTED_PUBKEY", "").strip()
    if env:
        keys = {tok.lower() for tok in env.replace(",", " ").split() if tok}
        return keys, "AMBER_TRUSTED_PUBKEY env"
    return load_trusted_signers(), "committed allowlist (amber/keys/trusted_signers.txt)"


def main(argv: list[str] | None = None) -> int:
    """``verify_packet <packet_dir>`` — offline re-verification. Exit 0=GREEN.

    The signature is pinned to a trusted signer public key supplied out-of-band
    (``--pubkey`` / ``AMBER_TRUSTED_PUBKEY`` / the committed allowlist), never
    solely the key inside the packet — this is what makes the tamper-proof real.
    """
    parser = argparse.ArgumentParser(
        prog="verify_packet",
        description="Offline re-verify an Amber evidence packet "
        "(recompute every hash + Merkle root + verify the ed25519 signature "
        "against a PINNED trusted signer key).",
    )
    parser.add_argument("packet_dir", help="path to the sealed amber_packet/ directory")
    parser.add_argument(
        "--pubkey",
        type=_hex_pubkey,
        action="append",
        metavar="HEX",
        help="trusted signer ed25519 public key (64 hex chars); repeatable. "
        "Overrides AMBER_TRUSTED_PUBKEY and the committed allowlist.",
    )
    parser.add_argument(
        "--require-anchor",
        action="store_true",
        help="fail RED unless the packet carries a VERIFIED RFC-3161 time anchor. "
        "Without this flag the anchor is reported but never changes the verdict.",
    )
    parser.add_argument(
        "--no-verify-anchor",
        action="store_true",
        help="skip time-anchor verification entirely.",
    )
    parser.add_argument(
        "--tsa-cert",
        action="append",
        metavar="PATH",
        help="trusted TSA certificate (PEM/DER) for anchor verification; repeatable. "
        "Overrides AMBER_TRUSTED_TSA and the committed pinned roots.",
    )
    parser.add_argument(
        "--verify-anchor-online",
        action="store_true",
        help="reserved for the OpenTimestamps backend (Bitcoin-confirmation check); "
        "no-op for RFC-3161, whose verification is always offline.",
    )
    args = parser.parse_args(argv)

    packet_dir = Path(args.packet_dir)
    if not packet_dir.is_dir():
        sys.stderr.write(
            _c(
                f"verify_packet: not a directory: {packet_dir}\n",
                _RED,
                sys.stderr,
            )
        )
        return 2

    trusted, source = _resolve_trusted(args.pubkey)
    sys.stdout.write(
        f"trusted signer source: {source} "
        f"({len(trusted)} key{'s' if len(trusted) != 1 else ''})\n"
    )
    result = verify_packet(packet_dir, expected_pubkeys=trusted)
    _print_report(result, packet_dir, sys.stdout)

    exit_code = 0 if result.ok else 1
    if not args.no_verify_anchor:
        anchor_failed = _print_anchor(packet_dir, args, sys.stdout)
        if anchor_failed and result.ok:
            # The core chain is intact but a REQUIRED anchor did not verify.
            sys.stdout.write(_c("  broken at: anchor.json\n", _RED, sys.stdout))
            exit_code = 1
    return exit_code


def _resolve_trusted_tsa(cli_paths: list[str] | None):
    """Resolve trusted TSA certificates for anchor verification.

    Precedence mirrors ``_resolve_trusted``: explicit ``--tsa-cert`` (repeatable)
    > ``AMBER_TRUSTED_TSA`` (path(s)) > the committed, SHA-256-pinned roots under
    ``amber/keys/trusted_tsa/``. Operator-supplied certs are loaded unpinned (an
    out-of-band trust decision, like ``--pubkey``).
    """
    from amber.anchor.trust import load_cert_file, load_trusted_tsa_certs

    if cli_paths:
        return [load_cert_file(p) for p in cli_paths]
    env = os.environ.get("AMBER_TRUSTED_TSA", "").strip()
    if env:
        return [load_cert_file(p) for p in env.replace(",", " ").split() if p]
    return list(load_trusted_tsa_certs())


def _print_anchor(packet_dir: Path, args, stream) -> bool:
    """Verify + report the RFC-3161 time anchor. Return True iff a REQUIRED anchor failed.

    Default mode is informational: the anchor line is shown but never changes the
    verdict (so an unconfigured trust root cannot turn an anchored packet RED). With
    ``--require-anchor``, anything other than a VERIFIED anchor is a failure.
    """
    from amber.anchor import AnchorStatus, verify_anchor

    require = args.require_anchor
    try:
        trusted = _resolve_trusted_tsa(args.tsa_cert)
        res = verify_anchor(packet_dir, trusted_tsa_certs=trusted, online=args.verify_anchor_online)
    except ImportError:
        # The optional 'anchor' extra is not installed: only a problem if required.
        mark = _c("OK  ", _GREEN, stream) if not require else _c("FAIL", _RED, stream)
        stream.write(
            f"  [{mark}] anchor.json: anchor present but the 'anchor' extra is not "
            f"installed (pip install amber-web-provenance[anchor])\n"
        )
        return require

    verified = res.status is AnchorStatus.VERIFIED
    ok = verified if require else True
    mark = _c("OK  ", _GREEN, stream) if ok else _c("FAIL", _RED, stream)

    if res.status is AnchorStatus.VERIFIED:
        detail = res.reason
    elif res.status is AnchorStatus.ABSENT:
        detail = "no time anchor present" + (" (--require-anchor)" if require else "")
    else:
        detail = f"{res.status.value}: {res.reason}"
        if not require:
            detail += " (informational; use --require-anchor with --tsa-cert/AMBER_TRUSTED_TSA to enforce)"
    stream.write(f"  [{mark}] anchor.json: {detail}\n")

    # Structured machine lines (not parsed as [OK]/[FAIL] checks) for the dashboard.
    if res.gen_time:
        stream.write(f"  anchor genTime: {res.gen_time}\n")
    if res.tsa_name:
        stream.write(f"  anchor tsa: {res.tsa_name}\n")
    stream.write(f"  anchor status: {res.status.value}\n")

    return require and not verified


def anchor_main(argv: list[str] | None = None) -> int:
    """``anchor_packet <packet_dir>`` -- attach an RFC-3161 time anchor (ONLINE).

    Sends a timestamp request over ``sha256(signature.json)`` to a TSA, writes the
    ``anchor/rfc3161.tsr`` token + ``anchor.json`` sidecars, and prints the offline
    re-verification of the freshly issued anchor. This is the only network-touching
    command. Exits 0 when a token was issued and is structurally sound.
    """
    from amber.anchor import AnchorStatus, anchor_packet

    parser = argparse.ArgumentParser(
        prog="anchor_packet",
        description="Attach an independent RFC-3161 time anchor to a sealed Amber packet.",
    )
    parser.add_argument("packet_dir", help="path to the sealed amber_packet/ directory")
    parser.add_argument("--backend", default="rfc3161", choices=["rfc3161"], help="anchor backend")
    parser.add_argument(
        "--tsa-url",
        default=None,
        metavar="URL",
        help="RFC-3161 TSA endpoint (default: AMBER_TSA_URL env, else FreeTSA).",
    )
    parser.add_argument("--timeout", type=int, default=30, help="TSA request timeout (seconds)")
    args = parser.parse_args(argv)

    packet_dir = Path(args.packet_dir)
    if not packet_dir.is_dir():
        sys.stderr.write(_c(f"anchor_packet: not a directory: {packet_dir}\n", _RED, sys.stderr))
        return 2

    try:
        res = anchor_packet(
            packet_dir, backend=args.backend, tsa_url=args.tsa_url, timeout=args.timeout
        )
    except Exception as exc:  # noqa: BLE001 - report the issuance failure cleanly
        sys.stderr.write(_c(f"anchor_packet: failed to anchor: {exc}\n", _RED, sys.stderr))
        return 1

    sys.stdout.write(f"anchor_packet: {packet_dir}\n")
    # Issuance succeeded; the offline re-verification is informational here (trust may
    # not be configured). A structurally broken token (INVALID/MISMATCH) is a failure.
    issued_ok = res.status in (AnchorStatus.VERIFIED, AnchorStatus.UNTRUSTED)
    mark = _c("OK  ", _GREEN, sys.stdout) if issued_ok else _c("FAIL", _RED, sys.stdout)
    sys.stdout.write(f"  [{mark}] anchor.json: {res.status.value}: {res.reason}\n")
    if res.gen_time:
        sys.stdout.write(f"  anchor genTime: {res.gen_time}\n")
    if res.tsa_name:
        sys.stdout.write(f"  anchor tsa: {res.tsa_name}\n")
    if res.status is AnchorStatus.UNTRUSTED:
        sys.stdout.write(
            "  note: token issued and written. To VERIFY it offline, pin/commit the "
            "TSA root or pass it via verify_packet --tsa-cert / AMBER_TRUSTED_TSA.\n"
        )
    return 0 if issued_ok else 1


def seal_main(argv: list[str] | None = None) -> int:
    """``seal_packet`` — build a packet from a captures dir + manifest inputs.

    Reads a ``--inputs`` JSON describing the captures (their metadata) and a
    ``--facts`` JSON, signs with ``--key`` (hex private key), writes to
    ``--out``. This is the operator-side tool; Component 2 (BD capture) calls
    the library directly. Kept here so the packet can be (re)sealed from the
    CLI for demos and tests.
    """
    import json

    from amber.packet import CaptureInput, seal_packet

    parser = argparse.ArgumentParser(
        prog="seal_packet",
        description="Seal an Amber evidence packet from captured bodies + facts.",
    )
    parser.add_argument("--captures-dir", required=True, help="dir of <capture_id>.body files")
    parser.add_argument(
        "--inputs",
        required=True,
        help="JSON file: a list of capture metadata objects "
        "(capture_id, url, country, exit_ip, requested_at, http_status, headers)",
    )
    parser.add_argument("--facts", required=True, help="facts.json (Layer-1 deterministic facts)")
    parser.add_argument("--key", required=True, help="hex ed25519 private key (32-byte seed)")
    parser.add_argument("--out", required=True, help="output packet directory")
    args = parser.parse_args(argv)

    inputs = json.loads(Path(args.inputs).read_bytes().decode("utf-8"))
    facts = json.loads(Path(args.facts).read_bytes().decode("utf-8"))
    captures_dir = Path(args.captures_dir)

    pairs = []
    for item in inputs:
        cap = CaptureInput(
            capture_id=item["capture_id"],
            url=item["url"],
            country=item["country"],
            exit_ip=item["exit_ip"],
            requested_at=item["requested_at"],
            http_status=int(item["http_status"]),
            headers=dict(item.get("headers", {})),
        )
        body = (captures_dir / f"{cap.capture_id}.body").read_bytes()
        pairs.append((cap, body))

    out = seal_packet(args.out, pairs, facts, args.key)
    sys.stdout.write(f"seal_packet: sealed {len(pairs)} capture(s) -> {out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
