# Running a server

A DocKitchen server is where a team works: people sign in to its web app, and Claude Code reaches its MCP. These pages
are for the admin who installs and runs one on a Linux or macOS host.

1. [Install a server](install.md): `dockitchen serve setup`, or by hand the package, the instance's files and configuration, the service unit, nginx with
   TLS, and two instances on one host.
2. [Sign-in](sign-in.md): Google sign-in, passwords with authenticator codes, and requests to join.
3. [People and roles](people.md): approving people, admins, disabling and deleting, resets, personal access tokens,
   the audit log.
4. [Models and budgets](models.md): the model credential, budgets, limits and prices.
5. [Publishing and CI](publishing.md): command destinations, their approval and secrets, the publish queue, and CI
   runs on the server.
6. [Notifications](notifications.md): what the server alerts on and where it sends it.
7. [Back up and restore](backup.md): nightly backups to S3, and putting one back.
8. [Upgrade a server](upgrade.md): drain, back up, install, restart, check, and roll back.

Coming from a laptop install? [Set it up for a team](../how-to/set-it-up-for-a-team.md) is the short path to this
server.

## Limits to know

- A request body is at most 1 MB, except an image upload in the web app (up to 10 MB of image, about 14 MB as sent). Through the MCP, `add_image`
  with base64 `data` therefore takes an image of about 750 KB at most. For a bigger one, an agent that can run a
  command uses `image_upload` (one file up to 10 MB, sent with curl), and one that can't passes an https `url`.
- A personal access token lasts at most 90 days.
- At most 20 requests to join wait at once.

## Logs and a stuck server

Every line of the server's log starts with the date and time, uvicorn's and Python's lines included. On Linux the log
is the unit's journal (`sudo journalctl -u dockitchen-team.service`); on macOS it is `<state_dir>/serve.log`.

If the server stops answering, or uses a whole CPU with no job running, have it write where each thread is before you
restart it:

```sh
kill -USR1 <serve pid>       # the pid: systemctl show -p MainPID dockitchen-team.service
```

Each thread's stack goes to the log, and the server keeps running. Attach that part of the log when you
[report the problem](../how-to/get-help.md).

For people using a server, see [Use the web app](../how-to/use-the-app.md) and
[Use it from Claude Code](../how-to/use-it-from-ai-tools.md).
