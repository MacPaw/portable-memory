# Copilot instructions

Guidance for GitHub Copilot code review and chat in this repository. The conventions people
follow are in [`CONTRIBUTING.md`](../CONTRIBUTING.md), [`GOVERNANCE.md`](../GOVERNANCE.md) and
[`RELEASING.md`](../RELEASING.md); this file restates what a review needs and records what an
automated reviewer has got wrong here before.

## What this repository is

The Python reference SDK and `mem` command line for Portable Memory, an open `.mem` bundle
format for personal AI memory. The format is defined by `Spec/portable-memory-spec.md` and the
JSON Schemas in `Schemas/`. A second reference SDK in Swift
([MacPaw/portable-memory-swift](https://github.com/MacPaw/portable-memory-swift)) must write
byte-identical bundles, so `Spec/`, `Schemas/` and `Conformance/` are kept in step across the
two repositories.

## What to check

- A wire-format change touches the spec, `Schemas/`, the DTOs in `portable_memory/records.py`,
  the sample fixture under `Conformance/fixtures/` (with its `CHECKSUMS`) and `CHANGELOG.md`
  together, and lands in both SDKs before the manifest `format` version is bumped.
- Serialization and hashing go through `portable_memory/_codec.py`; a new `json.dumps` or
  digest that bypasses it is a finding.
- The core stays pure standard library and synchronous. `cryptography` is the only optional
  dependency, behind the `[signing]` extra and imported lazily.
- A behaviour change comes with a test. CI runs Python 3.10 through 3.14 on Linux and macOS.
- Every commit carries a DCO `Signed-off-by:` line.

## Do not report

- **Markdown tables with leading pipes.** Tables are GitHub-flavored Markdown with a leading and
  a trailing pipe on every row and a `|---|---|` delimiter row. That is standard syntax, renders
  correctly on GitHub, and is not a double pipe or an empty first column. Report a table only
  when a row literally contains `||` or its pipe count differs from the header row's.
- **Text that mirrors the Swift repository.** `Spec/`, `Schemas/`, `Conformance/` and the shared
  docs (`MAINTAINERS.md`, `ADOPTERS.md`, `IMPLEMENTATIONS.md`) are kept the same in both
  repositories on purpose. A wording suggestion is welcome; "this duplicates the other
  repository" is not a finding.
