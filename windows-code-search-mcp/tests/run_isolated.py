"""Run each test module in a fresh interpreter (legacy tests install global stubs)."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent


def main():
    pattern = sys.argv[1] if len(sys.argv) > 1 else "test_*.py"
    files = sorted((ROOT / "tests").glob(pattern))
    if not files:
        print(f"No test files matching {pattern!r}", file=sys.stderr)
        return 2
    failures = []
    for file in files:
        print(f"\n=== {file.name} ===", flush=True)
        result = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover",
                                 "-s", "tests", "-p", file.name], cwd=ROOT)
        if result.returncode:
            failures.append(file.name)
    print(f"\nPassed {len(files)-len(failures)}/{len(files)} test modules.")
    if failures:
        print("Failed:", ", ".join(failures), file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
