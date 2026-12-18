# How it works

Technical reference for fork-updater. For first-time setup, start with [SETUP.md](SETUP.md).

## Configuration

Edit `repositories.yml`. A fresh copy defaults to `monitor`: every fork is discovered and reported, and none is synced. `auto-sync` is the opt-in default. Set it when you want public forks synced automatically. Public exceptions can use `monitor` or `ignore`. Private forks are also discovered automatically by the daily read-only monitor, but only when your copy is private. They **always default to `monitor`** regardless of the public default. Private synchronization requires an explicit `private: true` entry with `policy: auto-sync`.

The [control panel](SETUP.md) edits this file for you. You can also edit it by hand:

~~~yaml
defaults:
  policy: monitor

repositories:
  your-username/public-fork-to-sync:
    policy: auto-sync

  your-username/public-fork-to-ignore:
    policy: ignore

  your-username/private-fork:
    policy: auto-sync
    private: true
~~~

Valid policies are `monitor`, `auto-sync`, and `ignore`. The default public-fork policy can be `auto-sync` or `monitor`; automatically discovered private forks use `monitor` unless explicitly overridden with a `private: true` entry. Only `private: true` plus `policy: auto-sync` authorizes private sync. Archived forks are skipped. This repository itself is never a sync target, even when it is a fork. Invalid configuration fails validation. Sync permission is independently restricted by the App installation and short-lived token.

## Local checks

Python 3.11+ is supported; `.python-version` selects Python 3.15 for local development and CI. Install [uv](https://docs.astral.sh/uv/) first. `uvx` is available for standalone CLI tools but none are required by this repository.

~~~sh
uv python install
uv sync --locked
uv run --locked python -m fork_updater --check-config --owner <your-username>
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m fork_updater --output reports/latest.json --owner <your-username>
~~~

The last command makes GitHub API requests. Without an App installation token in `GH_APP_TOKEN`, local runs inspect public forks but cannot discover private forks; the JSON report identifies whether private discovery was enabled. Without a token, public GitHub API rate limits apply. Dependencies are resolved from the committed `uv.lock`; update it explicitly with `uv lock --upgrade` when reviewing dependency upgrades.

## Schedules

The daily monitor runs at 02:23 UTC. The **Guarded fork sync** workflow runs at 03:23 UTC and can also be dispatched by hand in `preview` (default) or `apply` mode. To use local time, see step 6 of [SETUP.md](SETUP.md#6-optional-set-your-time-zone). Neither workflow changes fork Actions settings.

## Synchronization safety (scheduled and manual)

`--apply-sync` requires `--only-auto-sync`. This mode discovers **all public forks** owned by your account and selects those with effective `auto-sync` policy, plus explicitly configured private forks with `private: true` and `auto-sync`. Public `monitor` and `ignore` overrides never receive sync credentials. Scheduled runs use the same guarded apply path as manually dispatched `apply` runs. Manual dispatch defaults to `preview`, which never receives an App token.

Before minting an App token, the workflow discovers this target set and passes the **exact repository names** to the token action. It never omits the repository scope parameter to request an unrestricted installation token. GitHub limits named installation-token scopes to 500 repositories; exceeding that limit fails closed until batching is implemented. If discovery or token creation fails, the apply step does not run.

The synchronization implementation:

1. Fetch the parent and fork refs into a temporary bare Git repository; do not check out or execute untrusted upstream code.
2. Require the current fork HEAD to be an ancestor of the upstream HEAD.
3. If upstream changes `.github/workflows/`, inspect the fork's Actions enablement. If Actions are enabled, or their status is unverifiable, block the update for review. Enabling Actions alone does not block ordinary code updates. Even with Actions disabled, the push may be rejected: the sync token requests Contents: write and Administration: read, not Workflows: write, and GitHub requires Workflows: write for any push that changes workflow files.
4. Push the upstream commit with an ordinary non-force Git push. A competing branch update is rejected. Never force-push, rebase, merge, or rewrite commits.
5. Preserve per-fork failures. On an API rate-limit response, stop processing immediately without retrying. The next daily run rechecks live repository state.

App-authenticated pushes may trigger workflows you have deliberately enabled on destination forks. The guard covers workflow-file changes, not all third-party automations or code consumed by existing workflows. Review the App's **Workflows** permission boundary separately rather than silently expanding it.

## Dashboard and inventory

The root-level `fork-inventory.json` is **observational only**. It is never consulted to authorize synchronization; `repositories.yml` remains the sole source of explicit policy overrides and private-fork sync opt-ins. The publishing jobs have narrowly scoped write permission to this repository to refresh the JSON and SVGs; the monitor and sync jobs retain their separate credential boundaries. A failed or blocked sync can still publish its report. An incomplete discovery does not erase the last complete inventory.

## Reports

Status values include identical, behind, ahead, diverged, unrelated, unavailable, synced, ignored, blocked, and error. A Compare API 404 explicitly stating that branches have no common ancestor is `unrelated` in the read-only inventory; other comparison 404s (missing or inaccessible upstream/branch) are `unavailable`. These are **not** proof that a fork is safe to update. In guarded preview/apply, both cases are `blocked` for auto-sync targets, and the job fails closed. Non-comparison 404s remain errors.

**Daily read-only monitor exit policy:** A completed inventory can succeed with individual `error`, `blocked`, `unavailable`, or `unrelated` records. These stay visible in the job summary and JSON artifact, with a `review_needed` count and a GitHub Actions warning annotation. They are not silently dropped or retried. Global discovery failures and rate limits still stop the run and return a failing exit code. Guarded preview/apply continues to fail if any target is blocked or errors. The JSON report and run summary distinguish processed, unsuccessful, and not-yet-processed forks.

Private repository names and statuses appear in the monitor artifact, so keep access to your reports restricted. Missing App access causes incomplete private discovery or an explicit per-repository warning, never an automatic private sync. The workflow makes no in-run retries.

Notifications, a persistent retry queue, and automatic conflict resolution are out of scope. The scheduled and manual sync paths make no in-run retries or implicit history changes.
