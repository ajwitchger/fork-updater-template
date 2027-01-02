# How it works

Technical reference for fork-updater. For first-time setup, start with [SETUP.md](SETUP.md).

## Configuration

Edit `repositories.yml`. A fresh copy defaults to `monitor`: every fork is discovered and reported, and none is synced. To sync all public forks automatically, including new ones, set the default to `auto-sync`. Public exceptions can use `monitor` or `ignore`. Private forks are also discovered automatically by the daily read-only monitor, but only when your copy is private. They **always default to `monitor`** regardless of the public default. Private synchronization requires an explicit `private: true` entry with `policy: auto-sync`.

The [control panel](SETUP.md#9-use-the-control-panel) edits this file for you. You can also edit it by hand:

~~~yaml
defaults:
  policy: monitor
  workflow_changes: review

repositories:
  your-username/public-fork-to-sync:
    policy: auto-sync

  your-username/public-fork-to-ignore:
    policy: ignore

  your-username/private-fork:
    policy: auto-sync
    private: true

  your-username/fork-with-workflow-updates:
    policy: auto-sync
    workflow_changes: allow
~~~

`workflow_changes` controls what happens when the pending upstream range touches `.github/workflows/`. It can be set under `defaults` and overridden per fork. `review` (the default) holds the whole fork: nothing is pushed, the status is `needs-review`, and the run exits 0. `allow` pushes the update without an Actions check, and needs the App to have **Workflows: write**. `block` checks the fork's Actions enablement: it pushes workflow changes only to forks with Actions disabled, and reports `blocked` when Actions are enabled or unverifiable. Both `allow` and `block` need the App to have **Workflows: write** for the push to succeed.

Valid policies are `monitor`, `auto-sync`, and `ignore`. The default public-fork policy can be `auto-sync` or `monitor`; automatically discovered private forks use `monitor` unless explicitly overridden with a `private: true` entry. Only `private: true` plus `policy: auto-sync` authorizes private sync. Archived forks are skipped. This repository itself is never a sync target, even when it is a fork. Invalid configuration fails validation. Sync permission is independently restricted by the App installation and short-lived token.

## Local checks

Python 3.11+ is supported; `.python-version` selects Python 3.15 for local development and CI. Install [uv](https://docs.astral.sh/uv/) first.

~~~sh
uv python install
uv sync --locked
uv run --locked python -m fork_updater --check-config --owner <your-username>
uv run --locked python -m unittest discover -s tests -v
uv run --locked python -m fork_updater --output reports/latest.json --owner <your-username>
~~~

The last command makes GitHub API requests. Without an App installation token in `GH_APP_TOKEN`, local runs inspect public forks but cannot discover private forks; the JSON report identifies whether private discovery was enabled. Without a token, public GitHub API rate limits apply. Dependencies are resolved from the committed `uv.lock`; update it explicitly with `uv lock --upgrade` when reviewing dependency upgrades.

## Schedules

The daily monitor runs at 02:23 UTC. The **Guarded fork sync** workflow runs at 03:23 UTC and can also be dispatched by hand in `preview` (default) or `apply` mode. To use local time, see step 6 of [SETUP.md](SETUP.md#6-optional-set-your-time-zone). Manual dispatch has a third mode, `preview-fetch`. It fetches and classifies the pending range but never pushes, and it uses a read-only token for private targets. In `block` mode it can predict `dry-run` for a fork where a real run would be blocked, because it does not check Actions enablement. Neither workflow changes fork Actions settings.

## Synchronization safety (scheduled and manual)

`--apply-sync` requires `--only-auto-sync`. This mode discovers **all public forks** owned by your account and selects those with effective `auto-sync` policy, plus explicitly configured private forks with `private: true` and `auto-sync`. Public `monitor` and `ignore` overrides never receive sync credentials. Scheduled runs use the same guarded apply path as manually dispatched `apply` runs. Manual dispatch defaults to `preview`, which never receives an App token.

Before minting an App token, the workflow discovers this target set and passes the **exact repository names** to the token action. It never omits the repository scope parameter to request an unrestricted installation token. GitHub limits named installation-token scopes to 500 repositories; exceeding that limit fails closed until batching is implemented. If discovery or token creation fails, the apply step does not run.

The synchronization implementation:

1. Fetch the parent and fork refs into a temporary bare Git repository; do not check out or execute untrusted upstream code.
2. Require the current fork HEAD to be an ancestor of the upstream HEAD.
3. If the pending range changes `.github/workflows/`, apply the fork's `workflow_changes` mode. `review` holds the whole fork with status `needs-review` and pushes nothing. `allow` continues to the push. `block` inspects the fork's Actions enablement and blocks the update when Actions are enabled or unverifiable. Ordinary code updates are never held by this step.
4. Push the upstream commit with an ordinary non-force Git push. A competing branch update is rejected. Never force-push, rebase, merge, or rewrite commits.
5. Preserve per-fork failures. On an API rate-limit response, stop processing immediately without retrying. The next daily run rechecks live repository state.

The sync token is minted in two steps. The first requests Contents: write, Administration: read, and Workflows: write; if that fails (for example the App lacks Workflows), a fallback step mints the same token without Workflows: write. The code, not the token, enforces `review` and `block`; the token determines whether any workflow-file push succeeds, under `allow` and under `block` on forks with Actions disabled. A refused push is reported as "App lacks Workflows: write". `python -m fork_updater --print-sync-allow` reports whether any target uses `allow`; only Check setup uses it, to decide whether to probe the Workflows permission.

App-authenticated pushes may trigger workflows you have deliberately enabled on destination forks. The guard covers workflow-file changes, not all third-party automations or code consumed by existing workflows. The setup guide asks for **Workflows: write**, and that permission applies to every repository the App is installed on, so choose the installation scope with that in mind. See [step 5 of the setup guide](SETUP.md#5-install-the-app).

## Dashboard and inventory

The root-level `fork-inventory.json` is **observational only**. It is never consulted to authorize synchronization; `repositories.yml` remains the sole source of explicit policy overrides and private-fork sync opt-ins. The publishing jobs have narrowly scoped write permission to this repository to refresh the JSON and SVGs; the monitor and sync jobs retain their separate credential boundaries. A failed or blocked sync can still publish its report. An incomplete discovery does not erase the last complete inventory.

### Sample dashboard

These images use made-up forks, two for each inventory section, and the default settings. Your own dashboard appears at the top of your copy's README after the first Daily fork monitor run.

<img src="../assets/readme/sample-overview.svg" alt="Sample Fork Status: twenty made-up forks counted as discovered, public, private, synced, blocked, and needing review" width="100%">

<img src="../assets/readme/sample-inventory.svg" alt="Sample Fork Inventory: made-up forks grouped by status, such as behind upstream, diverged, and up to date" width="100%">

### Read the inventory cards

The section heading gives the status, so each card adds only what the heading does not: the sync policy, how many commits the fork is ahead or behind, and a short note when something needs your attention. Forks are public unless the card or its section says private. A star marks forks that allow workflow changes. The full text behind each note is in `fork-inventory.json` and the run reports.

### Customize the dashboard

Edit `dashboard.yml` in the root of your copy. Every setting is optional, the file lists them all with their defaults, and **Update from template** never overwrites it. If your copy has no `dashboard.yml`, create one with only the settings you want. Otherwise, remove the `#` in front of a setting to change it:

~~~yaml
colors:
  background: "#ffffff"
  card: "#f6f8fa"
  border: "#d1d9e0"
  text: "#1f2328"
  muted: "#59636e"

inventory:
  columns: 1
  sections: [review_required, diverged, behind, up_to_date]
  labels:
    behind: "Updates available"
~~~

| Group | Settings |
| --- | --- |
| `colors` | One color per role, as `"#rgb"` or `"#rrggbb"`. Quotes are required, because YAML treats an unquoted `#` as a comment. |
| `text_sizes` | `title`, `section`, `body`, and `value`, in pixels. Boxes and spacing adjust to fit. |
| `status` | `columns` (1 to 4), `title`, `subtitle`, `note`, `cards` (which cards, in order), and `labels` (card names). |
| `inventory` | `columns` (1 to 3), `title`, `sections` (which sections, in order), and `labels` (section names). |

Leaving a name out of `cards` or `sections` hides it. The inventory heading then says how many forks are not shown, since a hidden section could hold forks that need attention. These settings only change the images, never policies or the inventory data.

Preview a change without waiting for a run, then open `dashboard-preview/index.html`:

~~~bash
uv run --locked python -m fork_updater.dashboard_preview            # your last inventory
uv run --locked python -m fork_updater.dashboard_preview --sample   # sample forks in every section
~~~

The preview folder is ignored by git, because it can show private fork names. When you push `dashboard.yml` to `main`, the Daily fork monitor runs and redraws the images. A misspelled setting or invalid value fails the publishing job with a message that names it. The last published images and inventory stay in place until you fix it, and monitoring and sync still run.

To go beyond these settings, edit the code: `inventory.py` holds the data, `dashboard_settings.py` the settings and defaults, and `dashboard_svg.py` the drawing. Code edits can conflict with template updates.

## Reports

| Status | What it means |
| --- | --- |
| `identical` | The fork matches upstream. |
| `behind` | Upstream has new commits and the fork has none of its own, so it can be fast-forwarded. |
| `ahead` | The fork has its own commits and is missing none from upstream. |
| `diverged` | The fork and upstream each have commits the other lacks. |
| `unrelated` | The branches have no common ancestor. |
| `unavailable` | The comparison returned 404: the upstream or a branch is missing or can't be accessed. |
| `synced` | Guarded sync fast-forwarded the fork. |
| `current` | The fork already matched upstream when guarded sync fetched it. |
| `needs-review` | Sync held the fork because upstream changed workflow files. Nothing was pushed. |
| `blocked` | A safety check or missing access stopped the fork from being processed. |
| `ignored` | The fork is archived or its policy is `ignore`. |
| `error` | Something else failed, including any 404 outside the comparison. |

`unrelated` and `unavailable` are **not** proof that a fork is safe to update. In guarded preview/apply, both cases are `blocked` for auto-sync targets, and the job fails closed.

**Daily read-only monitor exit policy:** A completed inventory can succeed with individual `error`, `blocked`, `unavailable`, or `unrelated` records. These stay visible in the job summary and JSON artifact, with a `review_needed` count and a GitHub Actions warning annotation. They are not silently dropped or retried. Global discovery failures and rate limits still stop the run and return a failing exit code. `needs-review` is non-failing in every run: it is reported, but the exit code stays 0. Guarded preview/apply still fails if any target is `blocked` or errors. The JSON report and run summary distinguish processed, unsuccessful, and not-yet-processed forks.

Private repository names and statuses appear in the monitor artifact, so keep access to your reports restricted. Missing App access causes incomplete private discovery or an explicit per-repository warning, never an automatic private sync. The workflow makes no in-run retries.

Notifications, a persistent retry queue, and automatic conflict resolution are out of scope. The scheduled and manual sync paths make no in-run retries or implicit history changes.

## Releases

The template publishes its own releases with [Release Please](https://github.com/googleapis/release-please). Copies inherit the workflow but skip it, so your copy never publishes a release.

After each merge to `main`, the workflow works out the next version. If there is one, it opens a release pull request, merges it, and publishes the `vX.Y.Z` tag and GitHub release, with no second review.

Pull requests are squash-merged with only the title as the commit message, so the title decides the next version:

| Title starts with | Release |
| --- | --- |
| `fix:`, `perf:`, `revert:` | Patch, such as 1.0.0 to 1.0.1 |
| `feat:` | Minor, such as 1.0.0 to 1.1.0 |
| Any type with `!`, such as `feat!:` | Major, such as 1.0.0 to 2.0.0 |
| `docs:`, `style:`, `refactor:`, `test:`, `build:`, `ci:`, `chore:` | None |

A title that doesn't follow this format, such as `Add a setting`, still merges, but is left out of releases and the changelog.

Keep the description out of the squash message when you merge. Release Please reads the whole commit message, so wording such as `BREAKING CHANGE:` in a description could change the version.

To release a specific version, open **Actions > Release Please > Run workflow** on `main` and enter a version higher than the current one, such as `2.0.0`. The run adds an empty commit to `main` that requests the version, then publishes it the same way. Only the repository owner can do this. The job skips for anyone else.

If another pull request merges while a release is being prepared, the next run releases both. If a release run fails, re-run it. It picks up where it stopped.

The template needs two repository settings:

- **Settings > General > Pull Requests > Allow squash merging:** set the default commit message to **Pull request title**.
- **Settings > Actions > General:** turn on **Allow GitHub Actions to create and approve pull requests**.

Release Please updates `version.txt` and `CHANGELOG.md`, so don't edit them by hand. The version in `pyproject.toml` is separate and isn't updated.
