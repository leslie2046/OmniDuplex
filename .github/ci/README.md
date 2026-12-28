# CI event and scope policy

Existing workflows run on matching pull requests (the merge candidate), and on matching pushes to main (the merged state). Ordinary development branch pushes do not independently replay PR jobs. Explicit workflow_dispatch remains available where previously supported. New workflows, including separately developed SDK CI, should use this same trigger policy. Preserve existing required job names and failure propagation; verify actual repository rules before changing a workflow's PR path triggers.

Console design runs the existing Linux and Windows frontend suites independently. The original `verify` check remains an always-evaluated strict aggregate: both suites must succeed; cancellation, failure, or skip is a failure. `access` continues testing the real backend and database separately. No test is removed, and visual-baseline OS coverage stays unchanged.

The Node Agent workflow keeps its original PR path filter and `agent` job. Only a diff consisting entirely of the explicitly enumerated isolated Realtime test/benchmark Python scripts can bypass its container/unit suite. Missing base history, unrecognized paths, CI changes, mixed diffs and empty diffs run the original suite. The appropriate Realtime workflows still handle isolated scripts. No branch-protection settings are changed.

The two pinned-source workflows cache only immutable Git object packs by exact SHA and runner OS. On each use, a fresh repository verifies the commit tree and all object contents via Git fsck, then materializes only the previously required allowlisted files. No config, hooks, working tree, credentials, patched source or provider traffic is cached. A missing cache fetches the exact pin from the official vllm-project/vllm-omni repository; corrupt or malformed caches fail closed. Cache transfer speed is environment-dependent.

Run `python .github/ci/test_ci_policy.py` (PyYAML installed) to verify existing route cases, strict gate failure propagation, scope fail-full behavior and cache integrity. This does not substitute for actual Actions runs and branch-protection checks.

Broader Console workflow path-filter changes and frontend/backend test sharding require reviewing the repository's actual required checks and proving equivalent cross-package coverage, fixtures and screenshot result aggregation. Retain the independent Native checks (including patch idempotence) and standalone dispatch for now; do not skip correctness checks to claim faster CI.
