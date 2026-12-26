# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The SDK package version is
independent of the on-disk **format** version (`format` in the manifest).

## [Unreleased]

### Added

- **`Conformance/minimal/`** — a valid bundle from 50 lines of standard-library Python
  (`minimal_bundle.py`, no SDK), with a README on what a writer has to get right, native kinds
  versus a kind of your own, tombstones, and the mistakes found in other projects' exporters.
  Its output is the new fixture `Conformance/fixtures/minimal-1.2.mem` (one episode, one
  vendor-kind record, one tombstone): the suite runs the script with site-packages disabled,
  compares it to the fixture byte for byte, and validates, imports and re-exports it; the Swift
  suite does the same with the fixture. Linked from `IMPLEMENTATIONS.md` and `CONTRIBUTING.md`.
- **A bundle packed as a ZIP archive is read wherever a bundle folder is.** Spec §1 lets a
  bundle be "packaged as a single archive" without naming the format, and the SDK read folders
  only: `mem validate bundle.zip` answered `manifest.json missing`. A path that names a file is
  now read as a ZIP archive by `BundleValidator.validate`, `BundleImporter.import_bundle`,
  `OMPAdapter.to_omp` and `Mem0Writer.write_bundle`, and so by `mem validate`, `inspect`,
  `render`, `push` and `export`. The bundle may sit at the archive's top level or in its single
  top-level folder (what macOS adds beside it is ignored). The archive is unpacked into a
  private temporary folder for the length of the call and read from there by the unchanged
  readers. It is refused — a `MemArchiveError` (a `ValueError`) from the importer, a single
  issue from the validator, each saying why — when it has more than
  `MemLimits.max_archive_entries` entries (10,000), an entry above `MemLimits.max_file_bytes`,
  more than `MemLimits.max_archive_bytes` in total (1 GiB), a path that could leave the folder
  (`..`, absolute, backslash, drive letter), a symbolic link, the same path twice, an encrypted
  entry, or a compression method other than stored or deflate; an entry that unpacks to more
  than it declares is stopped there. The Swift SDK reads the same archives and refuses them in
  the same words. Reading only: exporters still write folders. The specification is unchanged —
  naming an archive format in it is a matter for an RFC.

### Changed

- **A path that names a file is no longer reported as `manifest.json missing`.** It is read as a
  ZIP archive (above). For a file that is not one, the validator's issue is `not a bundle: the
  path is a file, and it is not a ZIP archive`, and `BundleImporter` raises `MemArchiveError`
  where it raised `MemImportError`. A path that does not exist is reported as before.
- **The Open Memory Protocol adapter follows editors' draft v0.6.1** (was v0.6). `to_omp`
  writes the bundle form: `manifest.json` lists its record files in `files` (path, kind, count,
  `sha256` checksum), tombstones go to their own `tombstones.jsonl` as tombstone records
  (identifier, `forgotten_at`, `reason`, `provenance`, nothing about the content), and the
  `CHECKSUMS` file and `portablememory.checksums_digest` are gone. Every memory has a lowercase
  UUID `identifier` (version 5 of `<kind>:<id>` in the Portable Memory namespace, the name kept
  in `portablememory.id`) and a `rev` (the first 16 hex digits of its checksum); evidence
  travels as `supported_by` links carrying `portablememory.relation`, and a link to a record
  outside the export says `dangling: true`. Without `origin=`, the origin is now
  `store:<uuid>` derived from the generator, with a warning in the report (and on stderr from
  `mem export --to omp`), since the draft forbids a product name as an origin. `from_omp` reads
  the bundle form (checking each file's count and checksum and refusing a path outside the
  export), the inline form (one JSON file, or a directory's `manifest.json`), and the v0.6
  layout. A tombstone from another system goes back out under its own identifier, origin and
  `rev`; one that names a `rev` covers only that revision. `OMPExportReport.checksums_digest`
  is replaced by `warnings`; `OMPImportReport` gains `form` and `protocol_version`;
  `memory_objects` returns memories, tombstones and counts; `from_omp`'s first parameter is now
  `omp_path`. New: `omp_identifier`,
  `derived_origin`, `UUID_NAMESPACE`. `Conformance/fixtures/omp/sample-1.2/` is regenerated
  (now `manifest.json` and `memories.jsonl`).

- **`BundleValidator` names what is wrong with a manifest.** A manifest that does not parse used
  to yield the single issue `manifest.json does not parse`. It now lists every problem the
  validator can name — missing required fields, fields of the wrong JSON type, and a `format`,
  `conformanceLevel`, `exportMode` or timestamp outside what spec §3 allows — each still starting
  with `manifest.json does not parse`, so code that matches on that text keeps working. The Swift
  SDK reports the same issues in the same words, pinned by the new shared vectors
  `Conformance/vectors/manifest-diagnostics.json`. `mem validate` and `mem inspect` add a pointer
  to spec §3.

### Fixed

- **Importing a bundle whose manifest lacks required fields raised a bare `TypeError`**, which
  `mem render` and `mem push` printed as a traceback. `BundleImporter` now raises a `ValueError`
  that carries the same diagnosis, and the command exits 2 with the message.
- **`mem ingest --from claude` lost files that share a name.** The episode id was only the
  frontmatter `name` or the file name, so the `MEMORY.md` of two project directories became one
  episode in the bundle. `ClaudeAdapter` now uses the file path as the id of files that would
  share one (`app/memory/MEMORY`); every other id is unchanged.

### Specification

- **RFC-0004** *Digest-addressed tombstones* (#46) opened for comment in
  [`Spec/rfcs/`](Spec/rfcs/0004-digest-addressed-tombstones.md): a tombstone may name its target
  by a salted or keyed digest of the record's identity or text, carried inside the existing
  `targetID`, so that an erasure record need not publish what it erased. Target format 1.3, no
  schema change; comment period to 2027-01-18. Spec §5 points at it as proposed, not yet
  normative. A test recomputes the draft's vectors and pins its compatibility claim: this SDK,
  a 1.2 reader, stores and forwards such a tombstone byte for byte, signed or not.

## [0.5.0] - 2026-12-08

Two adapters and the first outside contribution. The Open Memory Protocol adapter makes a
`.mem` bundle an OMP editors'-draft-v0.6 interchange export and back, byte for byte, and the
mem0 writer (`mem push --to mem0`) closes the loop MemShift asked for, contributed from outside
MacPaw. The on-disk format stays **1.2.0**: every 1.0, 1.1 and 1.2 bundle remains valid.
RFC-0001 (scopes & visibility) stays Draft, targeted at format 1.3.

### Added

- **mem0 writer & `mem push --to mem0`** (`portable_memory.adapters.Mem0Writer`): writes
  episodes (and optionally `PortableFact` records via `include_facts=True`) from a `.mem`
  bundle or `PortableMemoryStore` into an OSS `mem0.Memory` or platform `mem0.MemoryClient`
  with `infer=False`, per-record `portable_id` deduplication, format 1.2 provenance metadata
  (`claimClass`, `assertedBy`), and optional lazy `[mem0]` extra requiring `mem0ai` 2.x
  (`mem0ai>=2,<3`); `--platform` or `MEM0_API_KEY` selects the hosted `MemoryClient`. (#30)
- **Open Memory Protocol adapter** (`portable_memory.adapters.omp`, `mem export --to omp`,
  `mem ingest --from omp`) — a `.mem` bundle as an OMP editors'-draft-v0.6 interchange export
  and back, without loss: every record is one OMP memory whose body is the record's canonical
  line (`application/json` + `body_schema`), with identity, timestamps, provenance, evidence,
  links and tombstones derived from the record; foreign OMP memories become episodes that keep
  the whole object under `ext.omp` and re-export under their original `origin` + `identifier`.
  `Conformance/fixtures/omp/sample-1.2/` is `sample-1.2.mem` as an OMP export, byte for byte.

### Changed

- **`RELEASING.md`** — the same-day Homebrew route (`brew bump-formula-pr` cannot see a PyPI upload
  younger than a day; finish the bump it leaves in the tap checkout by hand), `gh release create` as the
  command-line path, and release notes with absolute links.
- **Governance** — Oleksii Nezhyborets ([@nezhyborets](https://github.com/nezhyborets)) joins as the second
  maintainer; see [`MAINTAINERS.md`](MAINTAINERS.md).

## [0.4.0] - 2026-12-02

Format **1.2.0**: foreign fields ride along on every record kind, and every claim can say how
it came to be and who stands behind it — RFC-0002 and RFC-0003, accepted on 2026-12-02 — in
both reference SDKs, with a shared `sample-1.2.mem` fixture. Every 1.0 and 1.1 bundle remains
valid. RFC-0001 (scopes & visibility) stays Draft, targeted at format 1.3.

### Specification

- **RFC-0002** *`ext` for all kinds* (#13) and **RFC-0003** *Provenance typing* (#14) are
  **accepted** for format 1.2.0 (2026-12-02, lazy consensus after the comment period closed on
  2026-10-05). Resolutions recorded in each RFC: canonical-line sidecar keys for id-less kinds,
  no per-record size cap, an `ext:all-kinds` manifest capability; five claim classes, singular
  `assertedBy` (no `approvedBy`), `claimClass` on episodes alongside `sourceType`,
  `model:<name>@<version>` as a SHOULD; a claim's age is read from the existing bi-temporal
  fields, and adapters MUST carry the source's evidence time. RFC-0001's recommended principal
  types gain `model` and `system`. RFC-0002 and RFC-0003 ship in this release (format 1.2.0,
  see *Added*).
- Spec §2 and §10 pointers updated from "proposed" to "accepted" for RFC-0003 and RFC-0002.
- Specification **v1.2**: §3.2 *Format 1.2 additions*, §8 (L1 wording), §9 *format history*, §10
  `ext` for every kind; RFC-0002 status → Implemented. §2 *Typed provenance*, §6 Evidence Pack
  SHOULD, §10 adapter provenance row; RFC-0003 status → Implemented.

### Added

- **Format 1.2.0 — `ext` on every record kind** ([RFC-0002](Spec/rfcs/0002-ext-for-all-kinds.md),
  #13). The importer hands the foreign remainder of every native record to the host through the
  new seam pair `PortableMemoryStore.export_ext(kind)` / `import_ext(kind, key, ext)` — episodes
  keep `import_episode(e, ext)`, and the defaults delegate to the 1.0 episode pair — and the
  exporter merges it back without overriding native keys, ordering rows by their native line.
  Id-less kinds (`factLink`, `episodeLink`, `preference`, `category`) are keyed by the SHA-256 of
  their canonical native line (`portable_memory.ext_key`). Manifests declare `ext:all-kinds`;
  `format` is now `1.2.0`; every 1.0/1.1 bundle remains valid. `InMemoryStore` keeps the sidecar
  for every kind. New helpers: `extract_ext`, `merge_ext`, `ext_key`, `native_keys`.
- **Typed provenance — `claimClass`, `assertedBy`, `mergedFrom`** ([RFC-0003](Spec/rfcs/0003-provenance-typing.md),
  #14) as optional native fields on `episode`, `fact`, `edge` and `entity` (`PortableEpisode`,
  `PortableEntity`, `PortableEdge`, `PortableFact`; documented values in `ClaimClass`), with
  `$defs/claimClass`, `$defs/principal` and `$defs/mergedFrom` (unique ids) in the four schemas. Adapters set
  the RFC-0003 §4 pair: transfer text `imported` / `agent:<source>`, ChatGPT turns `observed` /
  `user:owner` or `agent:chatgpt`, ChatGPT saved memories and Claude memory files `asserted` /
  `agent:chatgpt` or `agent:claude`, mem0 `inferred` / `agent:mem0`. **Parity bytes changed:**
  `Conformance/fixtures/transfer/expected-episode.jsonl` and the manifest-test digest now
  include the pair; `sample-1.1.mem` is unchanged (its generator strips the pair).
- **`Conformance/fixtures/sample-1.2.mem`** — the format-1.2 cross-SDK fixture: the 1.1 content
  plus an episode, a context, two entities, an edge, two facts, a fact link, an episode link, two
  preferences and a category, most carrying foreign fields (nested objects, floats, strings),
  plus typed provenance on the graph (an `asserted` entity, `inferred` edge and fact, a `merged`
  fact with `mergedFrom`). Both SDKs validate, import, and re-export it byte-identically.
- **Governance** — `MAINTAINERS.md`, a maintainer-addition process in `GOVERNANCE.md`, and a
  DCO check on every pull request; `ADOPTERS.md` and `IMPLEMENTATIONS.md` list users,
  published evaluations and implementations with public references.
- **Homebrew** — `brew install macpaw/taps/portable-memory` installs the `mem` command from
  [MacPaw's Homebrew tap](https://github.com/MacPaw/homebrew-taps); the formula tracks PyPI
  releases (bump step in `RELEASING.md`).
- **Python 3.14** in the CI matrix and the package classifiers (the Homebrew formula builds on
  `python@3.14`).
- **`RELEASING.md`** — the release runbook: version bump, changelog, tag = version, GitHub
  release → PyPI Trusted Publishing, verification, Homebrew bump, Swift SDK mirror.

## [0.3.0] - 2026-09-14

Format **1.1.0**: the manifest now says what the archive covers, in which scopes, and
carries a single archive digest — and `mem inspect` shows it. Every 1.0 bundle remains
valid.

### Specification

- Specification **v1.1**: §3.1 *Format 1.1 additions* and §9 *format history*; §2 and §10
  now state plainly which layers are not yet normative.
- **RFC-0001** *Scopes & visibility* (#11), **RFC-0002** *`ext` for all kinds* (#13) and
  **RFC-0003** *Provenance typing* (#14) opened for comment in `Spec/rfcs/` — target format
  1.2, comment period to 2026-10-05.

### Added

- **Format 1.1.0** — the manifest gains four optional fields (spec §3.1): `specURL`,
  `coverage` (`{from, to}` — earliest/latest episode `eventTime`), `scopes` (sorted
  context ids the records reference) and `bundleDigest` (sha256 of the exact `CHECKSUMS`
  bytes — one hash for the whole archive). The exporter emits them; the validator
  recomputes `bundleDigest` when present. 1.0 bundles remain valid — the shipped 1.0
  fixtures double as backward-compatibility tests. `MemCoverage` is exported from the
  package.
- **`mem inspect`** prints the 1.1 summaries — spec URL, coverage, scopes, archive digest.
- **`Conformance/fixtures/sample-1.1.mem`** — a format-1.1 cross-SDK fixture (Python-written;
  both SDKs validate it, recompute its `bundleDigest`, import it, and re-export
  byte-identical streams). Tests: evidence-pack digest, incremental `scopes`, forward
  compatibility with unknown manifest keys, seeded coverage/scopes property tests.

## [0.2.0] - 2026-09-14

`pip install portable-memory` now installs the **`mem` command line** — paste an
assistant's memory export, get a verifiable `.mem` bundle, render it back for import
anywhere. (0.1.2 shipped the SDK only.)

### Added

- **README "Try it in 60 seconds"** with a demo GIF of the paste → validate → render flow.
- **`TransferTextAdapter`** (`portable_memory/adapters/transfer.py`) — parses the pasted
  memory-transfer text that ChatGPT, Claude, and Gemini exchange today (the standard
  export prompt's `[date saved, if available] - memory content` entries in a code block;
  tolerant of `-`/`–`/`—`/`:` separators, bullets and numbering, section headers, bare ISO
  dates, month-name dates, indented continuation lines, and plain prose summaries) into
  **deterministic, deduplicated** episodes with the date, section, and line preserved
  verbatim in `transfer_*` metadata — and renders any episodes back into paste-ready text
  (`render_text`). The shared fixture `Conformance/fixtures/transfer/` pins byte-identical
  output across both reference SDKs.
- **`mem` command line** (`[project.scripts]`, also `portable-memory`): `mem paste
  export.txt --out my.mem`, `mem ingest --from openai|claude|mem0|transfer`, `mem render
  my.mem [--fence] [--group]`, `mem validate my.mem`, `mem inspect my.mem`. Standard
  library only.
- **`InMemoryStore`** (`portable_memory/inmemory.py`) — a minimal public store for
  prototyping and the CLI; the shape an adopter's own store takes.

### Fixed

- `portable_memory.__version__` had drifted to `0.1.0` (the 0.1.2 wheel reports it); it
  now tracks `pyproject.toml` and a test enforces it.

## [0.1.2] - 2026-09-13

First release published to PyPI: `pip install portable-memory`.

### Added

- **Paper citation** — README callout and *Citation* section (BibTeX), `CITATION.cff` for
  GitHub's "Cite this repository", and a paper link in the spec header (the spec stays
  byte-identical with the Swift repository). Paper:
  <https://research.macpaw.com/publications/portable-memory>.
- **PyPI packaging** — project URLs (paper, changelog, issues), richer keywords and
  classifiers, and a Trusted-Publishing release workflow
  (`.github/workflows/publish.yml`) that builds, checks, and publishes the package when
  a GitHub release is published — no long-lived API token.

### Fixed

- **Package version alignment** — `pyproject.toml` still declared `0.1.0` while the
  repository was tagged `0.1.1`. The package version now tracks the git tag, and the
  release workflow refuses to publish when they disagree.

## [0.1.1] - 2026-07-03

First public release of the Python reference SDK, reaching parity with the Portable Memory
format (`format` **1.0.0**) and byte-for-byte interoperability with the
[Swift reference SDK](https://github.com/MacPaw/portable-memory-swift). Versioned `0.1.1`
to match the Swift SDK's release of the same day.

### Added

- **Python SDK** — `BundleExporter` / `BundleImporter` / `BundleValidator`, the
  `PortableMemoryStore` seam an adopter subclasses, and dataclass DTOs for all record
  kinds. Fully **synchronous** — local file I/O is done inline, no `async`/`await`.
- **Canonical JSON** — the serialization/hashing helpers in `portable_memory/_codec.py`
  produce output byte-for-byte identical to the Swift SDK's `MemCodec` (spec §1.1), so
  checksums and signatures match across implementations. Whole-valued floats serialize
  as integers, timestamps are whole-second UTC `Z`, NaN/Infinity are rejected, and
  scalar fields are type-checked on decode.
- **Pure-stdlib core** — the core depends only on the standard library (`json`, `hashlib`,
  `dataclasses`, `datetime`). Signing is an optional `[signing]` extra (`cryptography`),
  imported lazily so bundles can be produced and read without it.
- **Deletion propagation (L2)** — portable tombstones with proof-of-reach, applied before
  additions; no-resurrection enforced for **every** kind (not just episodes).
- **Ed25519 signing (L3)** — detached bundle signatures (`manifest.sig`) and tombstone
  signatures, verified against caller-supplied trusted keys.
- **Cross-vendor losslessness** — foreign episode fields via `ext` and foreign kinds via
  verbatim passthrough; a mem0 adapter (`portable_memory/adapters/mem0.py`, verified
  against mem0's documented export shapes), an OpenAI adapter for the ChatGPT data
  export (`adapters/openai.py` — `conversations.json` + a saved-memories fallback), and
  a Claude adapter for Claude memory files (`adapters/claude.py` — `MEMORY.md` + topic
  files with frontmatter).
- **JSON Schemas** for every record kind, the manifest, tombstones, and the audit log,
  validated against samples in the test suite.
- **Conformance kit** — a sample `.mem` fixture and a signed fixture shared with the
  Swift SDK, plus golden canonical-JSON vectors
  (`Conformance/vectors/canonical-json.json`) that every implementation must reproduce.
- **Untrusted-input hardening** — path-traversal + symlink-escape rejection, unlisted-file
  rejection, and a per-file size bound (`MemLimits`).

[Unreleased]: https://github.com/MacPaw/portable-memory/compare/0.5.0...HEAD
[0.5.0]: https://github.com/MacPaw/portable-memory/compare/0.4.0...0.5.0
[0.4.0]: https://github.com/MacPaw/portable-memory/compare/0.3.0...0.4.0
[0.3.0]: https://github.com/MacPaw/portable-memory/compare/0.2.0...0.3.0
[0.2.0]: https://github.com/MacPaw/portable-memory/compare/0.1.2...0.2.0
[0.1.2]: https://github.com/MacPaw/portable-memory/compare/0.1.1...0.1.2
[0.1.1]: https://github.com/MacPaw/portable-memory/releases/tag/0.1.1
