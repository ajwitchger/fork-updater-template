# Set up your own copy

This guide takes about 15 minutes. You need a GitHub account. You don't need
to have made a GitHub App before. Each step is short.

The repository watches the forks on your account and can keep them in sync.
To do that it needs a small **GitHub App** that you own. The App is a
credential you create once. Nobody else gets access to it.

## 1. Use this template

1. On the template page, choose **Use this template > Create a new repository**.
2. Set the owner to your personal account. The control panel only accepts edits
   from the account that owns the repository, so it doesn't work in a copy owned
   by an organization.
3. Choose **Private**.

Private matters: the dashboard lists your fork names, and a private fork's
existence can be sensitive. A public copy still works, but it never discovers,
reads, or syncs your private forks, and everyone can read its dashboard and
control panel. A private fork you list by hand in `repositories.yml` is shown
there as blocked, name included.

Don't switch a private copy to public later. Its git history already holds your
private fork names (in `repositories.yml` and `fork-inventory.json`), and the
control panel issue's edit history and comments hold them too. Making the
repository public publishes all of it. The only remedy is to create a
fresh repository from the template.

## 2. Create the GitHub App

Open this link while signed in to GitHub:

[Create the fork-updater App](https://github.com/settings/apps/new?name=fork-updater-CHANGE-ME&description=Monitors%20and%20fast-forwards%20my%20forks&url=https%3A%2F%2Fgithub.com&public=false&webhook_active=false&contents=write&administration=read&workflows=write&pull_requests=write)

The link fills in the form for you:

- **Name**: starts as `fork-updater-CHANGE-ME`. App names are unique across
  all of GitHub, so replace `CHANGE-ME` with something of your own, such as
  your username.
- **Homepage URL**: the link fills in `https://github.com`. You may change it
  to your copy's repository URL. It doesn't affect anything.
- **Webhook**: off. This App never receives events.
- **Permissions**: Contents: read and write, Administration: read, Workflows:
  read and write, and Pull requests: read and write. Nothing else. Workflows and
  Pull requests let **Update from template** (step 11) open a pull request that
  can include workflow changes.
- **Where can this App be installed?**: **Only on this account**.

Scroll down and choose **Create GitHub App**.

**Why Workflows permission is safe enough.** The update token is limited to
this repository, runs only on `main`, and only opens a pull request that you
merge. But App permissions apply to every repository the App is installed on.
If the private key leaked, someone could change workflow files in any
installed fork. The App already holds Contents: write, so this widens a risk
you already accept. Keep the key only in the repository secret.

Reviewing the pull request is not the whole safety gate. The template's
workflow changes also run on the `template-update` branch, with this
repository's secrets, before you merge. So you are trusting the template's
owner. Use a template you trust.

### Stricter setup: a separate update App

If you'd rather keep Workflows and Pull requests off the main App, create a
second App just for updates. This is optional.

1. Open this link and create the App. Replace `CHANGE-ME` in the name, as
   before:

   [Create the update App](https://github.com/settings/apps/new?name=fork-updater-update-CHANGE-ME&description=Opens%20template%20update%20pull%20requests&url=https%3A%2F%2Fgithub.com&public=false&webhook_active=false&contents=write&workflows=write&pull_requests=write)

2. Install it **only on this repository**.
3. Generate its private key. Store the client ID as the repository variable
   `UPDATE_APP_CLIENT_ID` and the key as the repository secret
   `UPDATE_APP_PRIVATE_KEY`, the same way as steps 3 and 4.
4. In the main App's settings, remove Workflows and Pull requests. GitHub
   asks you to accept a change on the installation page only when permissions
   are added, so there is nothing to accept here.

The update workflow uses the update App only when both values are set. Check
setup's **Update permissions** line then checks the update App.

## 3. Generate the private key

1. On the App's settings page, find **Private keys** and choose **Generate a
   private key**. Your browser downloads a `.pem` file.
2. In your new repository, open **Settings > Secrets and variables > Actions >
   Secrets > New repository secret**.
3. Name it `FORK_SYNC_APP_PRIVATE_KEY`.
4. Paste the entire contents of the `.pem` file, including the `BEGIN` and
   `END` lines.

Keep the `.pem` file private. Delete it from your computer once the secret is
saved.

## 4. Copy the client ID

1. On the App's settings page, copy the **Client ID**. It starts with `Iv`.
2. In your repository, open **Settings > Secrets and variables > Actions >
   Variables > New repository variable**.
3. Name it `FORK_SYNC_APP_CLIENT_ID` and paste the client ID.

## 5. Install the App

1. On the App's settings page, choose **Install App**, then **Install** next
   to your account.
2. Pick the repositories the App can reach:
   - **All repositories** is the easiest. New forks are covered without further
     steps. It also gives the App standing access to every repository you own,
     including private ones and non-forks. Each sync run's write token is still
     limited to the forks being synced.
   - **Only select repositories** is tighter. Select this repository, every fork
     you want synced, and any private fork you want watched. Public forks are
     watched either way. Add later forks by hand if they need access.
3. Choose **Install**.

## 6. Optional: set your time zone

Schedules run in UTC by default. The Daily fork monitor
(`.github/workflows/monitor.yml`) runs at 02:23 UTC and the guarded sync
(`.github/workflows/sync.yml`) at 03:23 UTC.

To use your local time instead, add a `timezone:` line under the `- cron:` line
in both files, as the comment above it shows. Use your own
[IANA time zone](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)
name, for example `timezone: America/Chicago`. The `cron` times are then read in
that zone. If a `timezone:` line is already there, change it to your zone.

```yaml
    - cron: "23 2 * * *"
      timezone: America/Chicago
```

The `timezone:` line lines up with `cron`, not with the dash.

## 7. Run Check setup

1. Open the **Actions** tab, choose **Check setup**, then **Run workflow** on
   the `main` branch.
2. Open the finished run and read its summary.
3. Fix each ❌ using the table below, then run it again. ⚠️ lines are advice
   and don't block you.

Check setup only reads. It never changes any repository.

## 8. Run the monitor

1. Choose **Daily fork monitor**, then **Run workflow**.
2. If the dashboard step stops with `inventory owner mismatch`, your copy
   contains another account's inventory. This can happen if you copied someone's
   working repository instead of the template. See
   [Troubleshooting](#troubleshooting).
3. When it finishes, open the repository's front page. The dashboard shows
   every fork it found and its status.

## 9. Use the control panel

The first monitor run opens an issue titled **Fork control panel** and tries to
pin it to the top of the Issues tab. Pinning is best-effort. If you don't see
it pinned, open the **Issues** tab and filter by the `fork-control-panel`
label. Each Check setup summary also links to it.

Each fork has two boxes:

- **Auto-sync**: the sync workflow fast-forwards this fork.
- **Ignore**: the fork is left out entirely.
- Neither ticked: the fork is monitored only. Ticking both is rejected.

A ticked default line changes the policy for forks not yet listed, such as new
forks. Forks already listed keep their current policy.

How edits work:

- Only edits made by the repository owner apply. When the owner edits the
  panel, every tick currently shown applies, so an earlier tick by a
  collaborator rides along and is listed in the confirmation comment.
- After each change, a comment says what was applied. An invalid edit gets an
  error comment instead.
- If you hand-edit `repositories.yml`, the panel re-renders after the next
  monitor run. Hand edits stay valid, and the panel keeps the comment lines at
  the top of the file and entries it didn't change.
- If you tick while the panel is still saving an earlier change, you may get
  an "out of date" comment instead; tick again on the refreshed panel. A tick
  made in the few seconds while the panel is being refreshed can be lost
  without a comment, because GitHub can't make that update atomic. Check the
  refreshed panel and tick again if it is missing.

Private forks need care. On a private copy, ticking **Auto-sync** on a private
fork lets the sync workflow write to it. A public copy never discovers private
forks and never shows them in the panel. A private fork you list by hand in
`repositories.yml` is reported as blocked, in the run report and dashboard, with
`instance repo is public` as the reason.

## 10. Preview before you sync

The scheduled **Guarded fork sync** run applies fast-forward updates on its
own. Before you let it, run it once by hand:

1. Choose **Guarded fork sync**, then **Run workflow**.
2. Leave **mode** on `preview` and run it. Preview reports what would change
   and changes nothing.
3. Read the report. Only forks that your `repositories.yml` allows are ever
   updated. This repository itself is never synced, even if it is a fork; use
   **Update from template** (step 11) for it instead.

### When upstream changes workflow files

Set `workflow_changes` in `repositories.yml`, under `defaults` or on one
repository, to choose what sync does when upstream changed
`.github/workflows/`:

- `review` (the default): sync pushes nothing and reports the fork as
  `needs-review`. Sync it yourself, or set `allow` for that fork.
- `allow`: sync pushes the change. Upstream workflow code may then run on that
  fork if it has Actions enabled, with that fork's secrets. Use `allow` only
  for upstreams you trust.
- `block`: sync pushes the change only when Actions are disabled on the fork.
  Otherwise the fork is reported as blocked.

The sync token asks for Workflows: write first and falls back to a token
without it when the App lacks that permission. The code, not the token,
enforces `review` and `block`. A workflow-file push needs the App to have
Workflows: write: always under `allow`, and under `block` on forks with Actions
disabled. An App set up from this guide already has it. A stricter setup (an
App without Workflows) keeps working in `review` and `block` for forks whose
upstream does not touch workflows. A refused push is reported as "App lacks
Workflows: write". Administration: read stays because `block` needs it to see
whether Actions are enabled.

A **preview-fetch** run fetches upstream and never pushes. In `block` mode it
can predict a dry run where a real run would be blocked, because it skips the
Actions check.

## 11. Update from the template

When the template improves, pull the changes into your copy. Each run takes the
latest commit on the template's `main`, which can be newer than its last release.

1. Open **Actions**, choose **Update from template**, then **Run workflow** on
   `main`. Leave **template** empty. The template must be a public
   repository; the workflow fetches it without credentials.
2. It opens or updates a pull request from the `template-update` branch, showing
   the template version and a link to its changelog once the template has a
   release. Review it and merge it yourself with **Create a merge commit**, not squash or
   rebase. The merge commit is how the next update knows where this one left
   off. Nothing merges automatically. Workflow changes from the template run
   on the `template-update` branch before you merge, so you are trusting the
   template's owner.
3. It keeps your own `repositories.yml`, `dashboard.yml`,
   `fork-inventory.json`, `assets/fork-overview.svg`, and `assets/fork-inventory.svg`, even when the
   template changed them.
4. "Already up to date" means there is nothing to do.
5. Editing the README in your copy can conflict with an update that changes
   the same lines. Keep your changes to the README small, or resolve them in
   the pull request.
6. Running it again replaces the `template-update` branch, so don't commit your
   own fixes to it. A run that ends "already up to date" or with conflicts
   leaves any earlier `template-update` pull request open; close it yourself
   if you don't want it.
7. If it stops with conflicts, follow [the recipe below](#update-from-the-template-by-hand).
8. The run summary prints the **merge base** it used and how it found it
   (`history`, `copied-from`, `input`, or none). You only need the
   **merge_base** input when the summary says the starting point wasn't found,
   or after a squash or rebase merge (see Troubleshooting).

If you set up the App before this step existed, accept the new Workflows and
Pull requests permissions on the App's installation page first. Check setup
tells you if they are missing. The risk is described in step 2: App permissions
apply to every repository the App is installed on.

### Update from the template by hand

Use this when the workflow stops with conflicts. Replace
`<template-owner>/<template-name>` with the template you used in step 1:

```bash
git remote add template https://github.com/<template-owner>/<template-name>.git
git fetch template
git switch -c template-update
# Skip the next three lines if `git merge-base HEAD template/main` prints a commit.
root=$(git rev-list --max-parents=0 HEAD)
start=$(git log --no-show-signature --format='%H %T' template/main | awk -v t="$(git rev-parse "$root^{tree}")" '$2==t{print $1; exit}')
git replace --graft "$root" "$start"
git merge --no-commit template/main
for f in repositories.yml dashboard.yml fork-inventory.json assets/fork-overview.svg assets/fork-inventory.svg; do
  if git cat-file -e "HEAD:$f" 2>/dev/null; then
    git checkout HEAD -- "$f"
  else
    git rm -q -f --cached --ignore-unmatch -- "$f"; rm -f -- "$f"
  fi
done
git replace -d "$root"   # skip this line too if you skipped the graft
```

A copy made with **Use this template** has no history in common with the
template. The two `git log` and `git replace --graft` lines give git a shared
starting point: `start` is the template commit whose files match your copy's
first commit, so git can tell what only you changed from what only the template
changed. If `start` comes out empty, set it by hand to the merge base the
workflow summary printed, or to the `merge_base` value you used. If your copy
already has an earlier update merged in, `git merge-base HEAD template/main`
succeeds, no graft is needed, and you skip the graft lines, including the
`git replace -d` line.

The `--no-commit` option stops the merge before it commits, so the loop can put
your five files back first. Git may report conflicts in those five files; the
loop settles them. For each one, the loop restores your version, or
removes the file if you had deleted it. Run `git replace -d` before you commit
or push: a replace ref is only a temporary helper and must never be pushed. If
`template/main` isn't the template's default branch, use that branch's name
instead. Then fix each conflicted file, run `git add` on it, run `git commit`,
run `git push -u origin template-update`, and open a pull request into `main`.
Merge that pull request with **Create a merge commit**.

## Scheduled runs and inactivity

GitHub pauses scheduled workflows in public repositories after 60 days without
activity. The daily dashboard commits normally keep your copy active. If runs
stop, open the **Actions** tab and re-enable the workflows.

## Troubleshooting

The first table covers every line of the Check setup summary, plus problems with
the control panel, template updates, and the dashboard. The second covers sync
results that need attention.

| Check | What it means | Fix |
|---|---|---|
| App client ID variable | `FORK_SYNC_APP_CLIENT_ID` isn't set. | Do step 4. Use a variable, not a secret. |
| App private key secret | `FORK_SYNC_APP_PRIVATE_KEY` isn't set. | Do step 3. Paste the whole `.pem` file as a secret. |
| App token (read) | The App couldn't create a token. | Do step 5 so the App is installed on your account, and confirm the client ID and key come from the same App. |
| App permissions | The App can't get the permissions this repository needs. | In the App's settings, set Contents: read and write and Administration: read. Make sure this repository is in the installation, then accept the updated permissions on the installation page. |
| Repository visibility | ⚠️ This repository is public, so private forks are not monitored. | To watch private forks, make it private under **Settings > General > Danger Zone > Change visibility**. |
| Issues enabled | ⚠️ Issues are off. | Turn on **Issues** under **Settings > General > Features**. The control panel needs them (step 9). |
| Forks discovered | Listing your forks failed. | Wait a few minutes and run Check setup again. If it keeps failing, confirm the App installation is active (step 5). |
| Panel says it was out of date | The panel was changed after the tick, for example by a hand edit to `repositories.yml` or an earlier panel change saved while you were still ticking. Nothing was applied. | The panel refreshed itself. Tick the box again on the new panel. |
| Panel change not applied | The edit wasn't made by the repository owner, the run hadn't finished yet, or an error comment says why. | Read the comment on the panel issue. Tick again on the refreshed panel, after any run in progress finishes. |
| Panel not pinned | GitHub pinning is best-effort and can fail. | Nothing is wrong. Use the `fork-control-panel` label filter in Issues, or pin the issue by hand. |
| Update permissions | The App (or the separate update App) can't get Workflows and Pull requests permissions on this repository. If only one of `UPDATE_APP_CLIENT_ID` and `UPDATE_APP_PRIVATE_KEY` is set, that is reported too. | In the App's settings under Permissions, set Workflows: read and write and Pull requests: read and write. If you set the App up before these were added, open the App's installation page and accept the new permissions; until you do, the old ones stay in effect. For a partly set update App, set both the variable and the secret, or remove both. |
| Workflow sync permission | `workflow_changes` is `allow` for a fork, but the App can't get Workflows: write. | In the App's settings under Permissions, set Workflows: read and write, then accept the new permissions on the installation page. Or set `workflow_changes` to `review`. |
| Update from template stopped: conflicts | The template and your copy changed the same lines. Nothing was pushed. | Follow [Update from the template by hand](#update-from-the-template-by-hand). |
| Update from template reports conflicts in files you never changed | You squash- or rebase-merged an earlier update pull request. The template commit it merged is no longer in your history, so the next run can't tell where it left off. | Run the workflow again with the **merge_base** input set to the template commit you last merged. The earlier pull request's description shows it as "Template commit", and the run summary prints the merge base it used. Merge future update pull requests with **Create a merge commit**. |
| Update from template: not created from a template | This repository wasn't created from a template, so GitHub has no template to read. | Run the workflow again and set the **template** input to `owner/name` of the template. |
| `Configuration invalid: dashboard.yml: ...` | `dashboard.yml` has a misspelled setting or a value that isn't allowed. The dashboard keeps its last images until you fix it; monitoring and sync still run. | The message names the setting and what it accepts. See [Customize the dashboard](HOW-IT-WORKS.md#customize-the-dashboard). |
| Dashboard step: `inventory owner mismatch` | The committed `fork-inventory.json` came from another account. The dashboard never merges your forks into someone else's inventory. | Delete `fork-inventory.json`, `assets/fork-overview.svg`, and `assets/fork-inventory.svg` on `main`, then run **Daily fork monitor** again. It writes a new inventory for your account. |

If "App token (read)" and "App permissions" show "skipped: missing
credentials", fix "App client ID variable" and "App private key secret" first.
The rest follow.

### Sync results

| Result | What it means | Fix |
|---|---|---|
| `needs-review` | Upstream changed `.github/workflows/` and `workflow_changes` is `review`, so nothing was pushed. | Sync the fork yourself, or set `workflow_changes` to `allow` for it (see step 10). |
| `upstream comparison unavailable` (404) | GitHub cannot resolve a repository or branch with the current token. The monitor reports `unavailable`. Guarded sync reports `blocked`, skips the fork and fails the run. | Verify both default branches and upstream access. A token scoped to your fork may lack access to a private parent in another account. Keep auto-sync enabled to retry daily, or sync manually with authorized access. |
| `workflow update refused` | The push was refused without the Workflows permission. App lacks Workflows: write. | Give the App Workflows: write (also needed for `block` on forks with Actions disabled), or set `workflow_changes` to `review`. |
| `protected branch refused the push` (GH006) | Branch protection on the fork rejected the push. | Let the App bypass branch protection on the fork, or sync it manually. |
| `fork branch moved during sync` (fetch first, non-fast-forward) | The fork changed while sync ran. | Re-run later. Sync never force-pushes. |
| `authentication failed` | Git couldn't sign in to the fork. | Check the App is installed on this fork with Contents: write. |
| `repository not found` | The fork or upstream isn't visible to the App. | Check the repository exists and the App is installed on it. |
| `git push failed (exit N)` with no reason | An error sync doesn't recognize. | Re-run later. If it persists, sync the fork manually. |
