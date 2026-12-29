# Guardrail Specifications

This directory contains detailed specifications for 500+ Lunar guardrails organized by category.

## Purpose

These specs are **rough guidelines only** — they provide ideas for what guardrails to build and a starting point for implementation. They are not maintained over time and will fall out of date. Do not treat them as the source of truth for Component JSON paths, policy logic, or collector behavior. When a spec conflicts with an existing implementation, the implementation wins.

Each entry includes:
- Summary and detailed description
- Collector requirements (what data to collect)
- Component JSON paths (where data lives)
- Policy logic (what to check)
- Configuration parameters (tunable thresholds)

## Files

| File | Coverage |
|------|----------|
| `deployment-and-infrastructure.md` | K8s, IaC (Terraform), containers, CD pipelines, database schemas |
| `security-and-compliance.md` | Vulnerability scanning, secrets, compliance regimes, access control |
| `testing-and-quality.md` | Unit/integration tests, coverage, performance, test quality |
| `devex-build-and-ci.md` | Golden paths, dependencies, images, artifacts, build standards |
| `repository-and-ownership.md` | README, CODEOWNERS, catalog, branch protection, standard files |
| `operational-readiness.md` | On-call, runbooks, observability, alerting, DR, capacity |

## Usage

**Important**: Do not read all specs at once! Read only select files, and only in small chunks, as needed. Avoid reading all of them as that is too much information to process at once.

If you need to find a specific spec, you can grep these files for the guardrail identifier.

How to implement a guardrail:

1. **Pick a guardrail** from any spec file (or grep for one based on the guardrail identifier)
2. **Read the ai-context docs** that apply:
   - [about-lunar.md](../about-lunar.md) — what Lunar is and how it works; read when new to Lunar
   - [core-concepts.md](../core-concepts.md) — core concepts; read when new to Lunar
   - [collector-reference.md](../collector-reference.md) — read when writing the collector
   - [policy-reference.md](../policy-reference.md) — read when writing the policy
   - [strategies.md](../strategies.md) — implementation strategies; read when designing the collector/policy pair
   - [component-json/conventions.md](../component-json/conventions.md) — schema design; read when deciding what to write to the Component JSON
   - [component-json/structure.md](../component-json/structure.md) — schema reference; read when looking up or adding a path
3. **Implement** the collector(s) and policy following the spec
