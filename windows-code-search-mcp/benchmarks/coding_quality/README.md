# Coding-quality benchmark

20 controlled tasks on pinned real Python source from MCP commit e891f61:
12 single-file repairs/regressions, two cross-file repairs, two features, two
refactors and two navigation tasks. Each code task must pass its held-out
acceptance check plus four pinned regression suites (39 tests). Navigation is
scored against exact source locations. This is an initial benchmark, not
proof of quality on arbitrary repositories.

## Run

Use Python 3.12+ from the MCP environment. From windows-code-search-mcp:

    $py = (Resolve-Path '..\Windows-MCP\.venv\Scripts\python.exe').Path
    $bench = Join-Path $env:LOCALAPPDATA 'MCP-Bench'
    & $py -B benchmarks/coding_quality/main.py list
    & $py -B benchmarks/coding_quality/main.py selftest
    & $py -B benchmarks/coding_quality/main.py prepare --variant traditional --run-dir (Join-Path $bench 'traditional-01')
    & $py -B benchmarks/coding_quality/main.py prepare --variant collector --run-dir (Join-Path $bench 'collector-01')

Use a fresh run directory outside the production repository for each trial.
Prefer a filesystem that records ownership (such as the user-profile volume).
On ownership-less volumes, the harness uses an exact per-command Git trust
exception for its own newly created repositories, not global safe.directory.
Agents may still need their own exact per-command exception there.
Add repeated --task IDs to prepare or selftest to select a subset.
Each task gets an independent Git workspace with its own starting commit.
The prompt is in the task directory's prompt.txt; source is in workspace/.
No original Git history, ignored configuration, evaluator, or held-out
acceptance checks are copied into the candidate workspace. The four public
regression modules are available for normal development; the grader runs
independent pinned copies and rejects changes to the public tests.

For each run/task, point the coding agent at that exact workspace. If using
MCP search, temporarily call add_indexed_repository with repo_root equal to
the absolute workspace path, watch=false, auto_index_on_start=false and
index_now=true. Scope all searches/reads/edits to that path (not the common
workspace basename). Remove only that exact repository with
remove_indexed_repository after the trial; do not remove production indexes.
Index setup is outside the timed agent run. Do not index the parent run
directory, evaluator or original repository as a substitute.

Use the same premium model, settings, task prompt, budgets, environment
and base tool permissions for both trials. The intended difference is
retrieval policy; the adapter must disable or prevent collector tools in
the traditional trial, or audit the tool trace for compliance.
The delegated variant is for future local-model delegation. Run independent
sessions; repeat trials for variance. Keep the evaluator/reference controls
out of the agent's context.

Run an explicitly configured agent adapter (optional):

    & $py -B benchmarks/coding_quality/main.py run-agent --run-dir (Join-Path $bench 'traditional-01') --task search-limit-type -- C:\path\to\agent-adapter.exe

The adapter receives BENCHMARK_WORKSPACE, BENCHMARK_PROMPT_PATH,
BENCHMARK_USAGE_PATH, BENCHMARK_TASK_ID and BENCHMARK_VARIANT; its working
directory is the task workspace. It must enforce the selected policy and
report real usage. The harness does not provide a model, API key, tool
restriction sandbox or automatic MCP registration. It records wall time,
exit status and agent stdout/stderr separately. Only run trusted adapters
and trusted candidate code; process timeouts and filesystem scope checks
are not OS security isolation. Treat logs as potentially sensitive.

Grade after the agent finishes (manual or adapter-driven):

    & $py -B benchmarks/coding_quality/main.py grade --run-dir (Join-Path $bench 'traditional-01') --task search-limit-type
    & $py -B benchmarks/coding_quality/main.py compare --left (Join-Path $bench 'traditional-01') --right (Join-Path $bench 'collector-01')

Grade reconstructs the pinned starting tree independently, checks permitted
files, deletions and the 700-line limit, then executes trusted checks against
a disposable copy. It writes grade.json beside the task workspace. Return
code 1 means unsolved; 2 means harness/usage/configuration failure. Compare
reports paired success, regressions, improvements, ungraded tasks and
measured-pair reductions separately from both-solved reductions. Missing
usage is null, not zero. A lower solve rate is not a quality-preserving saving.
The evaluator is held out by convention, not adversarially tamper-proof.

## Usage schema

Write usage.json beside prompt.txt or pass --usage PATH to grade. Set
complete=true only if every model request (including retries and delegation)
is accounted for. Tool calls and wall seconds must be actual measurements.
Each request uses total input tokens (including any cached input), output
tokens (including billed reasoning tokens when reported), and distinct
request_id. Supply the actual USD per million token rates if available;
unknown prices remain null. Example below is illustrative, not a measurement:

    {
      "complete": true,
      "model_config": "provider/model/version + settings",
      "tool_calls": 6,
      "wall_seconds": 15.4,
      "requests": [
        {
          "request_id": "provider-request-1",
          "model": "premium-model-id",
          "tier": "premium",
          "input_tokens": 1000,
          "output_tokens": 200,
          "cached_input_tokens": 0,
          "input_usd_per_million": "2",
          "output_usd_per_million": "8"
        },
        {
          "request_id": "local-request-1",
          "model": "local-model-id",
          "tier": "local",
          "input_tokens": 2000,
          "output_tokens": 400
        }
      ]
    }

Include cached_input_usd_per_million for nonzero cached input. The benchmark
tracks local and premium tokens separately; premium cost excludes local
hardware/power and any provider fees not represented by the supplied rates.
Usage is supplied by the adapter/provider, not independently verified.
Patch size is a review signal, not an assertion of correctness.

## Validation

    & $py -B benchmarks/coding_quality/test_harness.py

selftest rejects each broken/unfinished starting state and accepts a known
reference solution, then runs regression suites against the reference.
Those controls are not model-generated results. The dataset is narrow and
contains synthetic regressions plus feature/refactor/navigation tasks;
extend it with independent historical issues, other languages and larger
cross-repository tasks before making a general coding-quality claim.
