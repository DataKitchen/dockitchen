# Set it up for a team

You have already tried DocKitchen on your laptop (see [Install DocKitchen on your laptop](install-on-your-laptop.md)),
and now you want your team to use it. This page is the path from there to a shared server.

## What changes

| | On your laptop | For a team |
| --- | --- | --- |
| Where it runs | Your computer, for you alone | One server that everyone signs in to |
| Who signs in | Nobody: you are the owner | Each person, with Google or a password |
| Where the documents live | `~/DocKitchen/workspace` | A shared Git repo, which the server keeps a clone of |
| Voice and reviewers | Yours | The team's, shared by everyone |
| Models | The key or Claude Code on your computer | The server's own credential, with budgets per person |

Nothing you made on the laptop is wasted: the workspace is a normal Git repo, so you can move it to the team.

## Steps

An admin does these once. They need a Linux or macOS host, and the details are in
[Install a server](../server/install.md).

1. **Pick a machine.** A small Linux host or a Mac that stays on. It needs `git`, and a host name with a TLS
   certificate if people will open it from outside the office network.
2. **Install DocKitchen on it.** As the account the server will run as:

   ```sh
   uv tool install "dockitchen[anthropic,litellm]"
   ```

3. **Make the shared repo.** Make an empty repo on GitHub or GitLab. Either move your laptop workspace into it
   (in `~/DocKitchen/workspace`, run `git remote add origin <url>` and `git push -u origin main`; see
   [Connect a GitHub or GitLab repo](connect-a-repo.md)), or start fresh with `dockitchen init`
   (see [Set up and share a workspace](workspaces.md)).
4. **Write the server's configuration.** There is no command for it: you write `config.yaml` by hand, with the
   workspace, the public address and the first admin. [Install a server](../server/install.md) has an example and
   every key.
5. **Sign in as the first admin.** Open the server's address and sign in with the address listed under `admins:`.
6. **Invite people.** People ask to join, or you approve them, and you decide who is an admin. See
   [People and roles](../server/people.md).
7. **Set models and budgets.** The server holds the model credential, so nobody needs their own. See
   [Models and budgets](../server/models.md).
8. **Set up publishing.** Where finished documents go, and who approves code. See
   [Publishing and CI](../server/publishing.md).
9. **Set up backups.** See [Back up and restore](../server/backup.md).

Then send people the server's address. They use the web app, or add the server to Claude Code
(see [Use it from Claude Code](use-it-from-ai-tools.md)).

## What the laptop install keeps doing

It still works on its own, with its own workspace. People often keep it for trying a template or a voice before
they put it in the team's repo. It never talks to the team server unless you connect the same Git repo.
