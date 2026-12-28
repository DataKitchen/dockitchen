# Notifications

A server can tell a Slack channel, or any webhook, when something needs an admin. Rules go in the instance's
configuration under `notify:`; the URLs go in the env file.

## What it alerts on

| Event | When | Example text |
| --- | --- | --- |
| `job_failed` | a job ends as failed | DocKitchen: the review of pricing-post (asked by Ana Ruiz) failed: (the first line of the error) |
| `job_waiting` | a job has waited in the queue for over an hour (once per job, even across restarts) | DocKitchen: the draft of pricing-post (asked by Ana Ruiz) has waited over 1 hour in the queue |
| `join_request` | someone asks to join | Bea Chen bea@example.org asked to join DocKitchen (team) |
| `join_requests_closed` | 20 requests are waiting, so joining is closed | DocKitchen (team): 20 requests to join are waiting; new requests are refused until an admin answers some |
| `subscription_expiring` | the model subscription token ends within 30 days (checked daily) | DocKitchen team: the model subscription (ana@example.com, Max) ends 2027-12-19, in 30 days. Renew it and update the token before model jobs start failing. |
| `subscription_expiring` | the provider refuses the server's model credential (one small call at start and each day; claude-cli and anthropic) | DocKitchen team: the AI model refused the server's key. An admin renews the Claude token (or API key) on the server. Model jobs (Write it, Rebuild, reviews) fail until it is renewed. The check said: Invalid API key · Please run /login |
| `ci` | a CI run pushed a branch, opened a pull request, or failed | the branch, the pull request's link, or the error |
| `unpublished` | a document was unpublished from a destination ([Publishing](publishing.md#unpublish)) | DocKitchen (team): Ana Ruiz unpublished pricing-post from Blog (https://www.example.com/blog/pricing-post/); the file is kept |
| `git_sync_failed` | the workspace clone could not push (the remote refused it), or could not rebase onto newer commits on the remote (a conflict); or a website publish could not sync or push the server's website clone ([Publishing](publishing.md)). Once per distinct failure, for each clone: a later push or pull that works clears it, and the next failure is told again | DocKitchen (team): git push failed for the workspace /srv/dockitchen/workspace: remote: GitLab: You cannot push commits for 'bot@example.org'. You can only push commits if the committer email is one of your own verified emails. |

A job message names the document, the kind of job, the person and the first line of the error; a join message names
the person and their email. A message never holds a secret, a token, a prompt or the webhook's URL.

## Configure it

Each rule lists events, a kind and the name of the variable that holds the URL:

```yaml
notify:
  - on: [job_failed, job_waiting, subscription_expiring, git_sync_failed]
    kind: slack
    secret: NOTIFY_OPS_SLACK
  - on: [join_request, join_requests_closed]
    kind: slack
    secret: NOTIFY_ADMINS_SLACK
  - on: [ci]
    kind: webhook
    secret: NOTIFY_CI_HOOK
```

```sh
# /etc/dockitchen/team.env
NOTIFY_OPS_SLACK=https://hooks.slack.com/services/...
NOTIFY_ADMINS_SLACK=https://hooks.slack.com/services/...
NOTIFY_CI_HOOK=https://ops.example.com/hooks/dockitchen
```

- `kind: slack` posts `{"text": "<the message>"}` to a Slack incoming webhook.
- `kind: webhook` posts JSON to any receiver: `{"event": "<event>", "text": "<the message>"}`.
- `secret` is the variable's name. A URL written there (or under `url:`) is refused: a Slack webhook keeps its token in
  the URL.
- Any other `kind` is a notifier plugin (0.7): an installed package that adds one, such as `kind: teams`. The server
  runs it only when its `plugins: allow:` names it (see [Which plugins the server runs](install.md#which-plugins-the-server-runs)).
  Here, a rule whose notifier is not installed or not allowed stops the start. In the workspace file's rules (below)
  it sends nothing and warns at each send; `dockitchen doctor` and `dockitchen plugins` name it.

Restart the service after a change. A rule the server cannot read stops the start, and the message names the
config file. Sending happens off the server's main work: a slow or failing receiver never holds
up a job, and a failed send is a warning in the server's log (naming the rule by its variable, never the URL).

## The workspace's own rules

The workspace file can have `notify:` rules too, for comments that ask someone to act, mentions and publishes (see
[`notify`](../reference/workspace-file.md#notify)). Those rules read their URL from the environment of the command that
sends. A server's job workers are not given the server's variables, but a comment, request or mention made in the web
app or over MCP is (0.7): the server passes that command the secrets the workspace's rules name, and nothing else. A
human review's request and answers are sent by the server itself, to the workspace's rules that hear `request` and to
the configuration's rules, tagging the person by their Slack member ID (see
[Ask for a human review](../how-to/ask-for-a-human-review.md)). For other alerts from a server, use the
configuration's `notify:` above.
