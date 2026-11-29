import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { buildRipgrepCoverageArgs, type RipgrepSearchCoverage } from "./ripgrep-utils.js";
import { getWindowsReservedDeviceExcludeGlobs } from "./windows-path-utils.js";

const exec = promisify(execFile);

export async function collectLiveReferences(root: string, name: string, perFileLimit: number, coverage?: RipgrepSearchCoverage) {
  const args = ["--json", "--fixed-strings", "--case-sensitive", "--hidden", "--glob", "!.git",
    ...buildRipgrepCoverageArgs(coverage),
    ...getWindowsReservedDeviceExcludeGlobs().flatMap(glob => ["--glob", glob]),
    "--max-count", String(perFileLimit), "--", name, "."];
  let stdout: string;
  try {
    ({ stdout } = await exec("rg", args, { cwd: root, maxBuffer: 16 * 1024 * 1024, timeout: 45_000, windowsHide: true }));
  } catch (error: any) {
    if (error.code !== 1) throw new Error(String(error.stderr || error.message));
    stdout = error.stdout || "";
  }
  const events = stdout.split(/\r?\n/).filter(Boolean).map(line => JSON.parse(line));
  const hits: { file: string; line: number; text: string }[] = [];
  const counts = new Map<string, number>();
  let unsupported = 0;
  for (const event of events) {
    if (event.type !== "match") continue;
    const file = event.data?.path?.text, line = event.data?.line_number, text = event.data?.lines?.text;
    if (typeof file !== "string" || !Number.isInteger(line) || typeof text !== "string") {
      unsupported++;
      continue;
    }
    hits.push({ file, line, text });
    counts.set(file, (counts.get(file) || 0) + 1);
  }
  return { events, hits, cappedFiles: [...counts].filter(([, count]) => count >= perFileLimit).map(([file]) => file),
    unsupported, perFileLimit, backend: "ripgrep" };
}
