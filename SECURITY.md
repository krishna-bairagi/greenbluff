# Security Policy

## Threat Model & Safe Execution

- **Tier-1 Static AST Audit (`--no-mutate`)** is 100% offline, read-only, makes zero network calls, and never executes repository code. Always use `--no-mutate` when reviewing untrusted third-party pull requests outside an isolated CI runner.
- **Tier-2 Diff Mutation (`--mutate`, default)** executes the repository's own test runner (`pytest`, `vitest`, `node --test`, `go test`, `cargo test`) inside an isolated shadow copy under `.git/greenbluff-shadow-*`. Treat Tier-2 as trusted local execution equivalent to running `pytest` or `npm test` directly.
- **Hook Installer Safety:** `greenbluff install-hook` refuses to overwrite malformed JSON configs, preserves unrelated sibling hooks, and cleanly reverses all edits on `greenbluff uninstall-hook`.

## Reporting a Vulnerability

Please open a private GitHub Security Advisory on the repository or contact the maintainer directly. Do not publish exploit details in public issues prior to a patch release.
