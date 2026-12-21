# Connect a GitHub or GitLab repo

Every DocKitchen workspace is a Git repository, so connecting it to GitHub or GitLab adds a place to push it to.
Nothing is converted: the history you already have is a standard Git repository.

## Why

- A backup that is not on your laptop.
- Sharing: a teammate can clone it.
- Moving to a team server later (see [Set it up for a team](set-it-up-for-a-team.md)).

## Steps

1. **Make an empty repo** on GitHub or GitLab. Leave it empty: no README, no license file.
2. **Add it as the remote and push.** In `~/DocKitchen/workspace`, the folder DocKitchen made for you:

   ```sh
   cd ~/DocKitchen/workspace
   git remote add origin https://github.com/your-name/your-repo.git
   git push -u origin main
   ```

   `dockitchen connect git --here` in that folder then checks the remote and prints `fetch ok` and `push ok`.
3. **Sign in to push.** Git needs a way to prove who you are:
   - GitHub: install the GitHub CLI and run `gh auth login`.
   - GitLab: install the GitLab CLI and run `glab auth login`.
   - Or use an SSH key added to your GitHub or GitLab account, and a `git@...` address for the repo.
   - On Windows, the Git that DocKitchen installed has no credential helper, so use `gh auth login` or an SSH key.
     A password typed at a prompt will not be remembered.

## What happens after

With `git: {sync: auto}` in `dockitchen.workspace.yaml`, DocKitchen pulls before it makes a change and pushes after
it, once the remote exists. With `manual`, which is the default, it commits and you push yourself. See
[Git sync](../reference/commands.md#git-sync) for the details.

There is nothing to convert, because the history is already a standard Git repository. If you later move to a team
server, it clones the same repo.
