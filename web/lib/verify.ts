import { spawn } from "node:child_process";

import { DEMO_SIGNER_PUBKEY, pythonInterpreter, REPO_ROOT } from "./paths";
import type { VerifyResult } from "./verify-types";

// Re-export the Node-free result type so existing `import { VerifyResult } from
// "@/lib/verify"` call sites keep working. The shape lives in `verify-types` so
// client components can import it without pulling this Node-only spawner into
// the browser bundle.
export type { VerifyResult } from "./verify-types";

/**
 * Parse the verifier's plain-text report into structured checks.
 *
 * The report lines look like (ANSI stripped):
 *   "  [OK  ] de-01: body sha256 ok (..)"
 *   "  [FAIL] facts.json: content of 'facts.json' changed since sealing: .."
 * The trailing verdict is "[OK] VERIFIED ..." or "[X] CHAIN OF CUSTODY BROKEN".
 */
function parseChecks(stdout: string): {
  checks: VerifyResult["checks"];
  brokenNode: string | null;
  anchor: VerifyResult["anchor"];
} {
  const checks: VerifyResult["checks"] = [];
  let brokenNode: string | null = null;
  // Structured anchor lines emitted by verify_packet (not [OK]/[FAIL] checks).
  let anchorStatus: string | null = null;
  let anchorGenTime: string | null = null;
  let anchorTsa: string | null = null;
  let anchorDetail = "";
  for (const line of stdout.split(/\r?\n/)) {
    const m = line.match(/^\s*\[(OK\s*|FAIL)\]\s+([^:]+):\s*(.*)$/);
    if (m) {
      const ok = m[1].trim() === "OK";
      const node = m[2].trim();
      checks.push({ node, ok, detail: m[3].trim() });
      if (node === "anchor.json") anchorDetail = m[3].trim();
    }
    const broken = line.match(/^\s*broken at:\s*(.+)$/);
    if (broken) brokenNode = broken[1].trim();
    const gt = line.match(/^\s*anchor genTime:\s*(.+)$/);
    if (gt) anchorGenTime = gt[1].trim();
    const tsa = line.match(/^\s*anchor tsa:\s*(.+)$/);
    if (tsa) anchorTsa = tsa[1].trim();
    const st = line.match(/^\s*anchor status:\s*(.+)$/);
    if (st) anchorStatus = st[1].trim();
  }
  const anchor = anchorStatus
    ? { status: anchorStatus, genTime: anchorGenTime, tsaName: anchorTsa, detail: anchorDetail }
    : null;
  return { checks, brokenNode, anchor };
}

/**
 * Run the REAL python `verify_packet` over `packetDir` and return its verdict.
 *
 * Invocation: `<python> -m amber.cli <packetDir> --pubkey <trusted>` from the
 * repo root (so `amber` is importable), with `NO_COLOR=1` so stdout is clean
 * text we can parse. `AMBER_FORCE_COLOR` is intentionally not set.
 *
 * The verdict is derived solely from the process exit code:
 *   exit 0       -> "VERIFIED"  (GREEN)
 *   exit non-0   -> "BROKEN"    (RED)
 * There is no fallback that fabricates a verdict; a spawn failure rejects.
 */
export function runVerifier(packetDir: string): Promise<VerifyResult> {
  const python = pythonInterpreter();
  const trusted = (process.env.AMBER_TRUSTED_PUBKEY?.trim() || DEMO_SIGNER_PUBKEY)
    .split(/[\s,]+/)
    .filter(Boolean);

  const args = ["-m", "amber.cli", packetDir];
  for (const key of trusted) {
    args.push("--pubkey", key);
  }

  const command = `${python} ${args.join(" ")}`;

  return new Promise<VerifyResult>((resolvePromise, reject) => {
    const child = spawn(python, args, {
      cwd: REPO_ROOT,
      env: { ...process.env, NO_COLOR: "1" },
      windowsHide: true,
    });

    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (d) => (stdout += d.toString()));
    child.stderr.on("data", (d) => (stderr += d.toString()));

    child.on("error", (err) => {
      reject(
        new Error(
          `failed to launch the verifier (${command}): ${err.message}. ` +
            `Set AMBER_PYTHON to a Python interpreter that has the 'amber' package installed.`,
        ),
      );
    });

    child.on("close", (code) => {
      const exitCode = code ?? -1;
      const rawOutput = stdout + (stderr ? `\n[stderr]\n${stderr}` : "");
      const { checks, brokenNode, anchor } = parseChecks(stdout);
      resolvePromise({
        // VERDICT = pure function of the real exit code. Never hardcoded.
        verdict: exitCode === 0 ? "VERIFIED" : "BROKEN",
        exitCode,
        checks,
        brokenNode,
        rawOutput,
        command,
        trustedPubkeys: trusted,
        anchor,
      });
    });
  });
}
