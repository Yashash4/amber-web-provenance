"""CLI integration for the time anchor: verify_packet flags + exit-code rule.

The anchor is reported but never changes the verdict by default (so an unconfigured
trust root cannot turn an anchored packet RED); ``--require-anchor`` enforces it.
The anchor report line must also match the regex the dashboard parser uses, so the
UI contract cannot silently break.
"""

from __future__ import annotations

import re

import _tsa
from amber import cli
from amber.anchor import signature_digest
from amber.anchor.rfc3161 import write_rfc3161_anchor

# The exact pattern web/lib/verify.ts::parseChecks uses for [OK]/[FAIL] check lines.
DASH_RE = re.compile(r"^\s*\[(OK\s*|FAIL)\]\s+([^:]+):\s*(.*)$")


def _attach(packet_dir, authority, **mint_kwargs):
    write_rfc3161_anchor(packet_dir, authority.mint(signature_digest(packet_dir), **mint_kwargs))


def _cert_file(tmp_path, authority):
    p = tmp_path / "tsa.crt"
    p.write_bytes(authority.root_pem)
    return p


def _anchor_check_line(out: str):
    for line in out.splitlines():
        m = DASH_RE.match(line)
        if m and m.group(2).strip() == "anchor.json":
            return m
    return None


def test_cli_verified_anchor_default(sealed_packet, tmp_path, capsys):
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)
    cert = _cert_file(tmp_path, auth)

    rc = cli.main(
        [str(sealed_packet["dir"]), "--pubkey", sealed_packet["public_key_hex"], "--tsa-cert", str(cert)]
    )
    out = capsys.readouterr().out

    assert rc == 0
    m = _anchor_check_line(out)
    assert m is not None and m.group(1).strip() == "OK"
    assert "anchor genTime:" in out
    assert "anchor tsa:" in out
    assert "RFC-3161" in out


def test_cli_default_untrusted_is_green_and_informational(sealed_packet, capsys):
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)

    rc = cli.main([str(sealed_packet["dir"]), "--pubkey", sealed_packet["public_key_hex"]])
    out = capsys.readouterr().out

    assert rc == 0  # informational in default mode: core GREEN, anchor not enforced
    assert "UNTRUSTED" in out
    assert "informational" in out


def test_cli_require_anchor_absent_fails(sealed_packet, capsys):
    rc = cli.main(
        [str(sealed_packet["dir"]), "--pubkey", sealed_packet["public_key_hex"], "--require-anchor"]
    )
    out = capsys.readouterr().out

    assert rc == 1
    assert "broken at: anchor.json" in out


def test_cli_require_anchor_verified_passes(sealed_packet, tmp_path, capsys):
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)
    cert = _cert_file(tmp_path, auth)

    rc = cli.main(
        [
            str(sealed_packet["dir"]),
            "--pubkey",
            sealed_packet["public_key_hex"],
            "--require-anchor",
            "--tsa-cert",
            str(cert),
        ]
    )
    assert rc == 0


def test_cli_require_anchor_untrusted_fails(sealed_packet, capsys):
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)

    rc = cli.main(
        [str(sealed_packet["dir"]), "--pubkey", sealed_packet["public_key_hex"], "--require-anchor"]
    )
    out = capsys.readouterr().out

    assert rc == 1
    assert "broken at: anchor.json" in out


def test_cli_no_verify_anchor_skips(sealed_packet, capsys):
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)

    rc = cli.main(
        [
            str(sealed_packet["dir"]),
            "--pubkey",
            sealed_packet["public_key_hex"],
            "--require-anchor",
            "--no-verify-anchor",
        ]
    )
    out = capsys.readouterr().out

    assert rc == 0  # --no-verify-anchor wins: the anchor is never evaluated
    assert _anchor_check_line(out) is None


def test_cli_anchored_packet_default_stays_green(sealed_packet, capsys):
    """Back-compat: an anchored packet with no anchor flags still verifies GREEN."""
    auth = _tsa.make_authority()
    _attach(sealed_packet["dir"], auth)

    rc = cli.main([str(sealed_packet["dir"]), "--pubkey", sealed_packet["public_key_hex"]])
    assert rc == 0
