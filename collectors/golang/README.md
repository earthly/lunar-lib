# Go Collector

Collects Go project information, CI/CD commands, test results, test coverage, dependencies, and linting results.

## Overview

This collector gathers metadata about Go projects including module information, dependency graphs, test results, test coverage metrics, and golangci-lint results. It runs on both code changes (for static analysis) and CI hooks (to capture runtime metrics like test results and coverage).

**Note:** The CI-hook collectors (`test-results`, `test-coverage`, `test-scope`, `cicd`) don't run tests—they observe and collect data from `go test` commands that your CI pipeline already runs.

## Collected Data

This collector writes to the following Component JSON paths:

| Path | Type | Description |
|------|------|-------------|
| `.lang.go` | object | Go project metadata (module, version, build systems) |
| `.lang.go.module` | string | Go module path (e.g., `github.com/acme/myproject`) |
| `.lang.go.cicd` | object | CI/CD command tracking with Go version |
| `.lang.go.tests` | object | Test scope, results and coverage information |
| `.lang.go.dependencies` | object | Direct and transitive dependencies |
| `.lang.go.lint` | object | Normalized lint warnings from golangci-lint |
| `.lang.go.golangci_lint` | object | Raw golangci-lint output and status |
| `.testing.results` | object | Normalized test totals: `total`, `passed`, `failed`, `skipped` |
| `.testing.all_passing` | boolean | `false` if a test or package failed, the output was cut short, or the command exited non-zero |
| `.testing.runs` | array | One entry per test command (CI run, attempt, job, step, command, exit code, suite, totals, `all_passing`) |
| `.testing.source` | object | Normalized testing indicator |

**Note:** This collector writes Go-native coverage data to `.lang.go.tests.coverage`. For normalized cross-language coverage at `.testing.coverage`, use a dedicated coverage tool collector (CodeCov, Coveralls, etc.).

## Collectors

This plugin provides the following collectors (use `include` to select a subset):

| Collector | Hook Type | Description |
|-----------|-----------|-------------|
| `project` | code | Collects Go project structure (go.mod, go.sum, vendor, goreleaser) |
| `dependencies` | code | Collects Go module dependency graph |
| `golangci-lint` | code | Runs golangci-lint and collects warnings |
| `golangci-lint-ci` | ci-after-command | Detects user-invoked `golangci-lint run` in CI and collects warnings |
| `cicd` | ci-before-command | Tracks Go commands run in CI with version info |
| `test-scope` | ci-before-command | Determines test scope (recursive vs package) |
| `test-coverage` | ci-after-command | Detects if go tests produced a coverage report and extracts results |
| `test-results` | ci-after-command | Totals passed/failed/skipped tests from `go test -json` output or a gotestsum JSON file |

### Test results

`test-results` runs when `go test` or `gotestsum` finishes and counts the tests in its JSON output. Lunar can't see what a command prints, so the output has to reach a file:

```yaml
# .github/workflows/ci.yml
- run: go test -json ./... > report.json

- run: |
    set -o pipefail  # keep the step red when go test fails
    go test -json ./... | tee report.json

- run: gotestsum --jsonfile report.json -- ./...  # readable log plus the JSON file
```

It records nothing if the output wasn't saved, or if no tests ran. It can't see tests that run inside a container, such as in a `docker build`.

- Each test counts once. Subtests count instead of the test around them, so the total is lower than the one gotestsum prints. Repeats from `-count` or `--rerun-fails` are one test, and benchmarks don't count.
- `package_errors` counts packages that failed without a failed test, usually because they didn't build. `incomplete: true` marks output that stops early, for example because `go test` ran out of memory and was killed. Neither counts as passing.
- `.testing.results` and `.testing.all_passing` hold the last command to finish at a commit. `.testing.runs` keeps every command, and `testing.passing` fails if the latest attempt of any of them failed, so a passing job can't hide a failing one.
- A script that runs `go test` again after a failure adds a second entry, and the first one still fails `testing.passing`. Retry with `gotestsum --rerun-fails` instead, which is one command.
- `suite` in `.testing.runs` is `integration` when the command's build tags, test filter or package paths match the `integration_pattern` input, and `unit` otherwise.

### Lint data sources: code-hook vs CI-hook

Two sub-collectors write to `.lang.go.lint`:

- `golangci-lint` (code hook) runs the linter itself in a container. Heavyweight, requires the `golang-main` image, and has known memory limitations on large codebases.
- `golangci-lint-ci` (ci-after-command hook) passively observes `golangci-lint run` invocations in the user's CI pipeline. Zero runtime cost; gets full warnings when the user emits JSON output.

Pick **one** based on whether you already run golangci-lint in CI:

- **You already run golangci-lint in CI** → use `golangci-lint-ci` (cheaper, mirrors CI behavior exactly). Recommended.
- **You don't run it in CI and want Lunar to lint for you** → use `golangci-lint` (code hook).

For full warning detail from the CI-hook variant, invoke golangci-lint with JSON output:

```yaml
# .github/workflows/ci.yml
- run: golangci-lint run --output.json.path=lint.json --output.text.path=stdout
```

Without JSON output, the CI-hook still records that linting ran (satisfies the `linter/ran` policy) but cannot populate per-warning detail.

## Installation

Add to your `lunar-config.yml`:

```yaml
collectors:
  - uses: github://earthly/lunar-lib/collectors/golang@v1.0.0
    on: ["domain:your-domain"]  # replace with your own domain or tags
    include:
      - cicd              # go commands in CI
      - test-scope        # Test scope in CI
      - test-coverage     # Coverage from go test
      - test-results      # Test totals from go test -json or gotestsum
      - project           # go.mod, go.sum and vendoring
      - golangci-lint     # Runs golangci-lint
      - golangci-lint-ci  # golangci-lint runs in CI
      - dependencies      # Module dependencies
    # with:
    #   lint_timeout: "10m"
    #   integration_pattern: "integration|e2e"  # which test commands are integration tests
```
