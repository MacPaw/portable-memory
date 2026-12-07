# AGENTS.md

Guidance for AI coding agents and the SkyNet PR reviewer working in **MacPaw/portable-memory**.

## What this repository is

Portable Memory is an open, vendor-neutral format for carrying personal AI memory between
apps, devices and vendors. A `.mem` bundle is a plain folder of JSONL streams
(`items/<kind>.jsonl`), a `manifest.json` and a `CHECKSUMS` file, canonical to the byte,
with portable deletion tombstones and optional Ed25519 signatures. This repository holds
the specification, the JSON Schemas, the conformance kit and the **Python reference SDK**
with the `mem` command line (PyPI `portable-memory`, Homebrew `macpaw/taps/portable-memory`).

Its sibling, [MacPaw/portable-memory-swift](https://github.com/MacPaw/portable-memory-swift),
implements the same format and writes byte-identical bundles. `Spec/`, `Schemas/`,
`Conformance/` and the shared docs (`MAINTAINERS.md`, `ADOPTERS.md`, `IMPLEMENTATIONS.md`)
are kept identical in both repositories on purpose.

Current state: spec v1.2, on-disk format `1.2.0`, SDK 0.4.0. Format changes arrive as RFCs
under `Spec/rfcs/`: RFC-0002 (`ext` for every kind) and RFC-0003 (provenance typing)
shipped in 1.2; RFC-0001 (scopes & visibility) is still a draft.

## Layout

```
Spec/portable-memory-spec.md      the normative specification (v1.2)
Spec/rfcs/                        format-change proposals and their resolutions
Schemas/*.schema.json             one JSON Schema per record kind, plus manifest, log, tombstone
Conformance/README.md             the L0–L3 checklist and the deletion-propagation probe
Conformance/vectors/              canonical-JSON vectors, a signed bundle, the published test signing key
Conformance/fixtures/             sample.mem (1.0), sample-1.1.mem, sample-1.2.mem and their generators;
                                  transfer/ is the paste-text parity fixture
portable_memory/
  format.py                       MemFormat (version, spec URL), MemKind, IMPORT_ORDER, MemLimits, path safety
  records.py                      the record DTOs, one dataclass per kind (wire names in field metadata)
  _codec.py                       canonical JSON and the dataclass <-> wire codec; every byte goes through here
  hashing.py                      SHA-256 content hashing and CHECKSUMS (stdlib hashlib)
  store.py                        PortableMemoryStore, the seam a host implements over its own persistence
  inmemory.py                     InMemoryStore, the reference store for tests and the CLI
  exporter.py                     BundleExporter: full / incremental bundles and the Evidence Pack
  importer.py                     BundleImporter: validate, then idempotent import with bi-temporal merge
  validator.py                    BundleValidator: the L0 check (layout, checksums, digest, decodability, signatures)
  tombstone.py                    tombstones and proof of deletion (spec §5)
  signing.py                      Ed25519 signing; `cryptography` is optional and imported lazily
  interop.py                      ext capture/merge for every kind (RFC-0002) and passthrough of unknown kinds
  cli.py                          the `mem` command line
  adapters/                       ingest adapters: transfer text, OpenAI/ChatGPT export, Claude memory files, mem0
tests/                            pytest: fixture round-trips, canonical parity, CLI, adapters
ai-rules/pr-review.md             review priorities for the SkyNet reviewer
.github/copilot-instructions.md   pointer for GitHub Copilot, which reads this file as well
```

## How it works

- **Export.** `BundleExporter` pulls records from a `PortableMemoryStore`, serializes each
  kind through the canonical codec, merges any foreign `ext` fields back onto the native
  JSON without overriding a native key, writes `items/<kind>.jsonl`, the audit and
  tombstone streams, `CHECKSUMS` and a manifest with coverage, scopes and a `bundleDigest`,
  and optionally signs the manifest.
- **Import.** `BundleImporter` validates first, then imports kinds in `IMPORT_ORDER`
  (parents before children). Bi-temporal kinds (`edge`, `fact`) are superseded, never
  overwritten; tombstones delete; ids are stable, so importing the same bundle twice
  changes nothing. Unknown kinds and foreign fields go to the store's `ext` and
  passthrough seams so a re-export is byte-identical.
- **Validation.** `BundleValidator` is the L0 conformance check any adopter can run on an
  untrusted bundle: file layout and path safety, size limits, checksums, manifest digest,
  record decodability, signatures when present.
- **Adapters** map a vendor's export onto the model and keep everything else in namespaced
  `metadata` or `ext`; ids are content-derived, so the same input imports idempotently.

## Conventions

- Default branch `main`; every change by pull request, with signed commits (org ruleset)
  and a DCO sign-off on each commit (`git commit -s`; CI checks every commit).
- Canonical JSON (spec §1.1) is normative: serialize and hash only through `_codec.py` and
  `hashing.py`. Never hand-edit fixtures or vectors; regenerate them with the scripts next
  to them. CI verifies the fixture `CHECKSUMS`.
- The core is pure standard library and synchronous; `cryptography` is the only optional
  dependency. No new runtime dependency without a reason in the PR.
- The spec, `Schemas/`, the DTOs and the fixture change together; a format-affecting change
  lands in both SDKs before `MemFormat.VERSION` moves. A format change starts as a *Spec
  change* issue (an RFC), decided per `GOVERNANCE.md`.
- `CHANGELOG.md` under *Unreleased* for every notable change; releases follow
  `RELEASING.md`: same version, same day, in both repositories.
- Verify with `pip install -e .[dev]` and `pytest -q`. CI runs Python 3.10 to 3.14 on
  Ubuntu and macOS on GitHub-hosted runners. The repository is public: nothing in it is a
  secret, and the signing key under `Conformance/vectors/` is a published test vector.

## Notes for automated reviewers

- Markdown tables here use a leading and a trailing pipe on every row and a `|---|---|`
  delimiter row. That is standard GitHub-flavored Markdown, not a double pipe or an empty
  first column; report a table only when a row literally contains `||` or its pipe count
  differs from the header row's.
- Files mirrored from the Swift repository are identical on purpose. A wording suggestion
  is welcome; "this duplicates the other repository" is not a finding.

## AI PR review

`.github/workflows/ai-pr-review.yaml` runs MacPaw's SkyNet reviewer. It reads this file for
context and `ai-rules/pr-review.md` for priorities, both from the default branch. Trigger it
with the `✨ AI Review ✨` label on a pull request from a branch of this repository, or with
a `/skynet review` comment from a maintainer, which also works for pull requests from
forks. Remove and re-add the label to review again.
