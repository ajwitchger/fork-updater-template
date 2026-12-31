<p align="center">
  <img src="assets/readme/hero.svg" alt="fork-updater: Keep your GitHub forks in view. Choose which ones to sync." width="100%">
</p>

A daily, read-only monitor tracks your GitHub forks. Guarded synchronization
updates only the forks you opt in, using fast-forward pushes.

[Get started](docs/SETUP.md) · [How it works](docs/HOW-IT-WORKS.md) · [Monitor runs](../../actions/workflows/monitor.yml) · [Sync runs](../../actions/workflows/sync.yml)

## Fork dashboard

The dashboard is generated automatically from scheduled monitor and guarded
synchronization reports. It reflects the **last published observations**, not a
live GitHub API query. Timestamps are UTC.

Until the Daily fork monitor first runs, the images show `No observations yet`.
See a [sample dashboard](docs/HOW-IT-WORKS.md#sample-dashboard) with every kind of
fork. The links on this page to workflow runs, the inventory, and the control
panel work in your own copy after setup.

<img src="assets/fork-overview.svg" alt="Fork Status: counts of discovered, public, private, synced, and blocked forks, and forks that need review" width="100%">

<img src="assets/fork-inventory.svg" alt="Fork Inventory: public and private forks grouped by latest status" width="100%">

[Inspect the persistent inventory](fork-inventory.json) (appears after the first Daily fork monitor run)

Change fork policies by ticking boxes in the pinned
[Fork control panel](../../issues?q=is%3Aissue+is%3Aopen+label%3Afork-control-panel)
issue. See [Use the control panel](docs/SETUP.md#9-use-the-control-panel) for
how it works.

Change colors, text sizes, columns, labels, and order in `dashboard.yml`. See
[Customize the dashboard](docs/HOW-IT-WORKS.md#customize-the-dashboard).

The root-level `fork-inventory.json` is **observational only**. It is never
consulted to authorize synchronization; `repositories.yml` remains the
sole source of explicit policy overrides and private-fork sync opt-ins.

## What it does

- **Daily monitor.** A read-only workflow checks every public fork you own (and private forks, if your copy is private) against its upstream. It never pushes to your forks. Archived forks and forks set to `ignore` are recorded but not compared.
- **Guarded sync, opt-in.** Forks you choose can be fast-forwarded to match upstream, behind several safety checks.
- **Control panel.** Tick boxes in one pinned issue to change fork policies. No file editing needed.
- **Dashboard.** Status images and an inventory refresh after each run.

Everything runs on a free GitHub account, within its included Actions minutes.

Schedules run in UTC unless the workflow sets a `timezone:` line; [step 6 of the setup guide](docs/SETUP.md#6-optional-set-your-time-zone) explains how to change it.

## Why it's safe

- A fresh template copy starts with every fork **monitor-only**. Check `repositories.yml` for your current defaults.
- Sync is **fast-forward only**, with an ordinary non-force push. Nothing is rebased, merged, or rewritten.
- Updates that change `.github/workflows/` are held as needs review by default (config key `workflow_changes`, values `review`, `allow`, `block`; default `review`). `allow` pushes them without checking Actions, `block` pushes them only when Actions are disabled on the fork, and GitHub may still reject a push. See [How it works](docs/HOW-IT-WORKS.md).
- Write tokens are **scoped to the exact forks** being synced; the monitor's token is read-only and cannot push. All tokens expire after the job.
- Private forks are never synced without an explicit opt-in.
- This repository is never a sync target.

## Set up your own copy

Use this repository as a template, then follow the [setup guide](docs/SETUP.md).

Let the daily monitor discover your forks, then use the control panel (under Issues) to opt selected forks into sync.

Additional tools are also available to run from the Actions tab as GitHub workflows.

### Update from template

The **Update from template** workflow pulls later template improvements into
your copy as a pull request that you review and merge. It keeps your
`repositories.yml`, `dashboard.yml`, inventory, and dashboard images. It needs the App to hold
Workflows and Pull requests permissions. App permissions apply to
every repository the App is installed on, so a leaked key could change workflow
files in any installed fork; the [setup guide](docs/SETUP.md) covers this risk
and a stricter separate-App option.

The template's workflow changes also run on the update branch, with this
repository's secrets, before you merge, so only update from a template you
trust. Merge the update pull request with **Create a merge commit**, not squash
or rebase.

Template releases follow [semantic versioning](https://semver.org/). `version.txt`
shows the template version your copy last picked up, and `CHANGELOG.md` lists
what changed. See [Releases](docs/HOW-IT-WORKS.md#releases).

## License

MIT. See [LICENSE](LICENSE).

## Learn more

- [Get started](docs/SETUP.md): guided setup, control panel, and troubleshooting.
- [How it works](docs/HOW-IT-WORKS.md): configuration, synchronization safety, reports, and local checks.
- [Monitor runs](../../actions/workflows/monitor.yml): detailed report of all your forks, updated daily.
- [Sync runs](../../actions/workflows/sync.yml): guarded fork sync for the daily runs.
- [Check setup](../../actions/workflows/check-setup.yml): validate your configuration.
- [Get updates](../../actions/workflows/update-from-template.yml): safely apply new updates from the template without affecting your configuration.
