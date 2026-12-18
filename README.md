# fork-updater

Keep your GitHub forks in view, and sync them safely when you choose to.

## What it does

- **Daily monitor.** A read-only workflow checks every public fork you own (and private forks, if your copy is private) against its upstream. It never pushes to your forks. Archived forks and forks set to `ignore` are recorded but not compared.
- **Guarded sync, opt-in.** Forks you choose can be fast-forwarded to match upstream, behind several safety checks.
- **Control panel.** Tick boxes in one pinned issue to change fork policies. No file editing needed.
- **Dashboard.** Status images and an inventory refresh after each run.

Times default to 02:23 UTC for the monitor and 03:23 UTC for the sync. To use local time, see step 6 of [docs/SETUP.md](docs/SETUP.md).

## Why it's safe

- Every fork is **monitor-only** until you opt it in.
- Sync is **fast-forward only**, with an ordinary non-force push. Nothing is rebased, merged, or rewritten.
- Updates that change `.github/workflows/` are blocked for your review unless GitHub Actions are disabled on that fork, and even then GitHub may reject the push. See [How it works](docs/HOW-IT-WORKS.md).
- Write tokens are **scoped to the exact forks** being synced; the monitor's token is read-only and cannot push. All tokens expire after the job.
- Private forks are never synced without an explicit opt-in.
- This repository is never a sync target.

## Set up your own copy

Use this repository as a template, then follow the guided steps in [docs/SETUP.md](docs/SETUP.md).

### Update from template

The **Update from template** workflow pulls later template improvements into
your copy as a pull request that you review and merge. It keeps your
`repositories.yml`, inventory, and dashboard images. It needs the App to hold
Workflows and Pull requests permissions. App permissions apply to
every repository the App is installed on, so a leaked key could change workflow
files in any installed fork; the [setup guide](docs/SETUP.md) covers this risk
and a stricter separate-App option.

The template's workflow changes also run on the update branch, with this
repository's secrets, before you merge, so only update from a template you
trust. Merge the update pull request with **Create a merge commit**, not squash
or rebase.

## Fork dashboard

The dashboard is generated automatically from scheduled monitor and guarded
synchronization reports. It reflects the **last published observations**, not a
live GitHub API query. Timestamps are UTC. The dashboard refuses to merge into
an inventory owned by a different account (`inventory owner mismatch`).

The images show `No observations yet` until the Daily fork monitor first runs.

<img src="assets/fork-overview.svg" alt="Fork updater status overview" width="100%">

<details>
<summary>View discovered fork inventory</summary>

<img src="assets/fork-inventory.svg" alt="Public and private fork inventory with latest status" width="100%">

</details>

[Inspect the persistent inventory](fork-inventory.json) (appears after the first Daily fork monitor run) ·
[Daily monitor runs](../../actions/workflows/monitor.yml) ·
[Guarded sync runs](../../actions/workflows/sync.yml)

Change fork policies by ticking boxes in the pinned
[Fork control panel](../../issues?q=is%3Aissue+is%3Aopen+label%3Afork-control-panel)
issue. See [docs/SETUP.md](docs/SETUP.md) for how it works.

The root-level `fork-inventory.json` is **observational only**. It is never
consulted to authorize synchronization; `repositories.yml` remains the
sole source of explicit policy overrides and private-fork sync opt-ins.

## License

MIT. See [LICENSE](LICENSE).

## Learn more

- [docs/SETUP.md](docs/SETUP.md): guided setup, control panel, and troubleshooting.
- [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md): configuration, synchronization safety, reports, and local checks.
