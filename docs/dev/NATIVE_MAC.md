<!-- translated-from: docs/zh-CN/dev/NATIVE_MAC.md sha256:cd7661612ecf -->

# Verify Peach Native on macOS and continue the migration

**English** · [简体中文](../zh-CN/dev/NATIVE_MAC.md)

When asked to follow this guide, build, test and operate the original Peach interface in isolation. Prove that Rust executes the migrated operations. Report the results briefly and continue moving the production backend to Rust using the [migration matrix](NATIVE_MIGRATION.md). Resume from the latest branch state each time. Production cutover, signing with release credentials and publication require separate approval.

## Check the branch and worktree

1. Write only to `agent/codex/native-mac-test` in [VictorQi/peach](https://github.com/VictorQi/peach). Use a fresh development clone or a verified existing one. Never switch branches in a production checkout. Check remotes, worktrees, branches, commits and untracked files first. Preserve existing changes.
2. Read [AGENTS.md](../../AGENTS.md), the [worktree instructions](../../.claude/skills/peach-worktree/SKILL.md) and the [cross-platform rules](../../.claude/skills/peach-cross-platform/SKILL.md). Use the relevant repository skills. Check the project, branch and coverage of existing code indexes. Confirm calls across language boundaries in the current source and at runtime.
3. Fetch the remote state in the development clone. `scripts/agent_worktree.py create` starts at the main checkout's `HEAD`. Verify the starting point before creating an isolated worktree with an unused task name. Run these checks in the new worktree. Confirm the migration baseline is an ancestor and both printed commits match. If local work already exists, inspect the differences and preserve both sides. Never force an overwrite.

```sh
git fetch origin
git merge-base --is-ancestor 6b739845921e3af3dae42af10f51a160be4d771d HEAD
git rev-parse HEAD
git rev-parse origin/agent/codex/native-mac-test
```

Recover progress from the [assessment](RUST_BACKEND_ASSESSMENT.md), [page calls](REACT_PYTHON_ROUTES.md), [route ownership](NATIVE_ROUTES.tsv) and [ADRs 0198–0204](../adr/README.md). If local Beads records are missing, use the matrix, commits and regression evidence without overwriting any task database. Keep the verification branch as the baseline even when `master` exists locally.

## Isolate production

Before any command that might load Peach, inspect existing instances, listeners, launch methods and path ownership in read-only mode. Never read, write or copy production ledgers, access personal media, reuse credentials, take over processes or modify installed applications, login items, LaunchAgents, Keychain, networking or mounts.

- Create a temporary root with `mktemp -d` and resolve its real path. In the test process tree only, clear inherited `PEACH_SHARED_DATA_ROOT`, `PEACH_MEDIA_MOUNTS`, `PEACH_SHARED_SMB_*`, proxy and credential overrides. Set a fresh `PEACH_DATA_ROOT`. Isolate configuration, databases, caches, media, logs, temporary files and browser profiles. Check default directories and symlinks before startup.
- Use synthetic media, subtitles, NFO files, images and a temporary ledger. Create a test user through first-run setup and simulate external sources on loopback. Disable sharing, outbound reporting, synchronization, updates and telemetry. Keep authentication enabled.
- Check scripts and applications for single-instance behavior, default ports and side effects. Bind only to `127.0.0.1`. Set `TEST_PORT` to a verified free port and check `/healthz` only on the process you started. If isolation is uncertain, suspend that entry point, use a controlled test host and record the gap.

```sh
.venv/bin/peach serve --host 127.0.0.1 --port "$TEST_PORT" --no-ledger-sync --no-mdns
```

## Build and test

Check the Mac architecture, Xcode Command Line Tools, Rust, Python, uv, Node.js, FFmpeg, FFprobe and browser. Use the [dependency policy](DEPENDENCY_POLICY.md) and lockfiles to install dependencies locally in the worktree. Prefer the native architecture. Follow the [testing guide](TESTING.md) and [runner rules](TEST_RUNNER.md). Run the service command above after building.

```sh
uv sync --locked --all-extras
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend run build
export PYO3_PYTHON="$PWD/.venv/bin/python"
export PYO3_BUILD_EXTENSION_MODULE=1
cargo fmt --all --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
cargo build --release --locked --target-dir target -p peach-media -p peach-python
./scripts/test.sh auto --gate --base origin/master
./scripts/test.sh full
```

These commands cover the transitional Python host. Update them as modules retire. Never reintroduce production Python to satisfy an obsolete check. Fix build, link, load and runtime problems. Preserve the initial failure cause and rerun affected checks. Report passes, failures, skips and unverified items separately.

## Prove the original interface calls Rust

Inspect `native_media.executable()` and `native_stream.extension().__file__` in the running test service. Record the resolved paths, architectures, dependencies and hashes. Rule out other worktrees, stale packages and debug builds. Correlate the UI operation, server process, Rust call, response and changes to the ledger or files using a redacted request or task ID.

| Operation | Required evidence |
| --- | --- |
| Scan and generate a contact sheet | `target/release/peach-media` executes `probe` and `sheet` with results matching the synthetic input |
| Play and seek | The Rust `Reader` in `target/release/lib_peach_native.dylib` reads the requested range and returns the correct bytes |
| Query, write and collect metadata | Exercise one migrated path per operation and record the Rust function and corresponding UI, ledger or file result |

In a separate test process, make legacy Python business fallbacks fail on migrated paths. Keep the required host and bridge and verify that the same actions still succeed. Use another copy without the Rust artifacts to prove the checks detect missing artifacts or fallback. Library loading, an FFmpeg process or an HTTP success code alone cannot establish execution. Turn off temporary diagnostics and retest the same release build.

## Exercise the original interface and standalone app

Use an isolated browser profile, `frontend/e2e/native-media.ts` and existing loopback tests. Inspect Windows DLL, process and path assumptions in `tests/support/native_stream.py`. Add Mac equivalents for portable scenarios while retaining Windows coverage. Map synthetic directories through `peach.platform`, `[media.locations]` and `[media.mounts]`. Preserve Windows path semantics in the ledger. Never write `asset.path` from macOS. Use a prepared synthetic ledger when records are needed.

- [ ] Start with three test directories and add a fourth in the original settings page. Verify saving, initial scanning, pause, resume and restart recovery. Check directory identity, task uniqueness, progress, duration, aspect ratio, audio tracks, contact sheets, indexing, search and playback. Report platform-restricted writes separately.
- [ ] Browse, filter and toggle the task panel during scanning. Confirm scroll position, zoom and filters persist. Check NFO files, posters, source order, samples, portraits, aliases and protection of manual edits.
- [ ] Play a sample with audio. Check GET, HEAD, 206, 416, seeking, fullscreen, subtitles, resume, HLS and cancellation. Distinguish track presence, decoding and audible playback. Verify that handles, connections, FFmpeg and Rust child processes are released on close.
- [ ] Inspect `scripts/build_macos_standalone.py`, `scripts/peach_macos.spec` and `scripts/smoke_macos.py` separately. Confirm that the temporary bundle contains the required licenses and Rust artifacts and executes them from inside the bundle. Fix omissions and incorrect loading. Never install or activate a production copy.
- [ ] Clean up only the processes and temporary resources created for this run. Recheck existing instances and ports. Report the commit, commands, redacted evidence, Rust execution, remaining Python responsibilities, fallbacks and gaps. Keep raw logs and screenshots local.

## Continue replacing the Python backend

Fix migration defects exposed on the Mac first. Follow dependencies in the matrix. If `avatarpick` has passed original-page verification and `review` has yet to start, pick up `native-review`. If the branch has advanced, resume at the first outstanding item.

1. Complete `review`, `jav`, `follow`, `feeds`, `download`, `browser`, `ai` and `diag` in phase five.
2. Complete `backup`, `auth`, `pages`, `service`, `scheduler`, `cli` and `desktop` in phase six. Host the original interface and business logic entirely in Rust.
3. In phase seven, follow `retire`, `setup` and `accept` across all entry points. Remove production Python, PyO3, fallbacks and packaging dependencies. Inspect artifacts, dynamic dependencies and child processes. Test fresh startup, upgrades, data retention, exit, recovery and rollback in an isolated environment without Python. Development tools may remain separate. Verify the Windows tray and signed installer on their target platform.

Keep the original React, TypeScript, BoardUI, player, configuration, SQLite schema, media identities and permission boundaries. Assign one writer per state. Reuse suitable Rust code. Avoid introducing Vue, `next_*` tables, another domain model or a second resident service.

Deliver one complete user path per batch. Capture existing behavior with Given/When/Then and follow Red → Green → Refactor. Compare HTTP, JSON, databases, files, task state and resource release on two isolated copies of identical inputs. Cover permissions, duplicates, concurrency, cancellation, restarts and manual edits. Use explicit state, bounded concurrency and backpressure. Add property tests, fuzzing and native checks based on risk. Never delete assertions, relax criteria or hide failures.

## Commit and continue

Run focused regressions, exercise the original UI and pass the local Gate for each batch. Run the full suite as warranted. Update the migration matrix and task records. Review files individually, commit and run `preflight --target origin/master` under the worktree rules. Fetch again, confirm the remote commits are included and push only a fast-forward update.

```sh
git fetch origin
git merge-base --is-ancestor origin/agent/codex/native-mac-test HEAD &&
  git push origin HEAD:refs/heads/agent/codex/native-mac-test
git rev-parse HEAD
git ls-remote --heads origin refs/heads/agent/codex/native-mac-test
```

Check each exit status and verify that the remote commit matches the local one. Push only to the specified development branch. Skip waiting for or retrying GitHub CI. Never automatically open a PR, merge, force-push, tag or publish. Briefly report user-facing capabilities, evidence, remaining Python, rollback and the next item after each batch, then continue. Record conditions for revisiting external blockers and proceed with independent work. Obtain separate explicit authorization for real data writes, production cutover, release signing and publication.
