# People and roles

Accounts live in the server's database, one list for the whole instance. An admin manages them in three places:

- the web app's **Admin** page (only admins see it in the header);
- the admin MCP tools, from Claude Code or another MCP client signed in as an admin;
- on the host, `dockitchen serve admin add`, which makes an admin account without the web app.

## Roles

There are two roles. A `user` writes, reviews, comments and publishes. An `admin` can also manage accounts, read the
audit log, change the server's writer and judge models on the Settings page, and use the four admin MCP tools.

Ways to become an admin:

- `admins:` in the configuration lists emails. At every start, an existing account with one of those emails gets the
  admin role, and a Google sign-in with one of them makes an admin account. Taking an email off the list does not
  remove the role: do that on the Admin page.
- **Make admin** on the Admin page. A password account must have an authenticator app first.
- `dockitchen serve admin add` on the host (below).

**Make user** takes the role away. The last active admin cannot be made a user, disabled or deleted, and an admin
cannot disable or delete their own account: another admin must. A role change signs the person out of the web app;
their tokens keep working and read the new role on their next call.

## The welcome

The first time someone signs in, the web app opens a short **Welcome to DocKitchen** over the page: what DocKitchen is
for, how a document goes from template to publish, and a **Start my first document** button. It comes back at each
sign-in or visit until they tick **Don't show this again** and close it. That setting belongs to the account, so it
holds on every browser, and **Show the welcome again** under Instructions opens it again. The page sets it with
`POST /api/me/welcome` (`{"dismissed": true}` or `false`), for the signed-in account only. Upgrading from 0.4.0 shows
it once to everyone who already has an account. MCP clients never see it.

## Requests to join

When someone asks to join (see [Sign-in](sign-in.md#requests-to-join)), the request shows at the top of the Admin
page under **Requests to join**, with their name, email, username and reason.

- **Approve** makes it an active `user`. The admin MCP tool `admin_approve_request` does the same and takes
  `user_id` to rename the account first.
- **Decline** deletes the request. They can ask again.

A request nobody answers is deleted after 30 days. A channel can hear about each new request: see
[Notifications](notifications.md).

## Add a password account

**Add account** on the Admin page makes an active `user` that signs in with a password: give the email, name and a
first password, and tell the person the password yourself. An email in `signin.google_domain` is refused (those people
sign in with Google). To make an admin on the host instead, with no web app needed:

```sh
dockitchen serve --config /opt/dockitchen/team/config.yaml admin add bea@example.com --name "Bea Chen"
```

It asks for the password twice and prints `admin <user id> <email> created`. It works while the server runs. Run it as
the service account with the env file loaded, as [Install](install.md#make-the-first-admin) shows.

## Disable, enable and delete

- **Disable**: the person can no longer sign in, and their sessions, personal access tokens and OAuth tokens (the MCP
  sign-ins) end at once. The account stays, with its history. **Enable** lets them in again; they sign in again and
  make new tokens.
- **Delete** asks again, then removes the account with its sessions and tokens. The audit log and the jobs it ran keep
  its user id, so its commits and comments keep its name. The MCP tool `admin_delete_account` asks the person to
  confirm before it deletes.
- **Revoke tokens** ends every personal access token and OAuth token of the account, and leaves its web sessions.

The MCP tools `admin_list_accounts` and `admin_disable_account` do the same as the page.

## Slack member IDs

When someone asks a person for a [human review](../how-to/ask-for-a-human-review.md), the Slack message tags them by
their Slack member ID. Each person sets their own in **Settings**. An admin can set or clear it for anyone with
**Set Slack ID** on the account's row (the button shows the ID once one is set). An admin's change is an
`account_slack_set` row in the audit log.

## Reset a password or an authenticator

- **Reset password** (password accounts only) shows a temporary password once. It is never stored or logged: copy it
  and give it to the person. Their sessions end, and the temporary password only lets them choose a new one: the next
  sign-in asks for it before anything else.
- **Reset authenticator** clears a lost authenticator app. Their sessions and tokens end. An admin, or anyone who must
  have an app, sets up a new one at the next password sign-in. An admin replaces their own app under **Settings >
  Authenticator app**, with a code from the current one.

## Personal access tokens

A personal access token lets a client that cannot open a browser (a script, CI) call the MCP. Each person makes their
own under **Settings > Tokens** (`/settings/tokens`): a name and a lifetime, 30 days by default and at most 90. The
token (`dkp_<instance>_...`) is shown once; the server keeps only its hash. The client sends it as
`Authorization: Bearer <token>`. A token works only on the instance that made it, only for the MCP, and acts as its
owner with the owner's current role. The owner can revoke it on the same page; an admin can revoke all of someone's
tokens with **Revoke tokens**. Disabling or deleting the account ends them too. The server logs a warning 7 days before
a token expires.

## The audit log

The Admin page's **Audit log** lists what happened, newest first, 200 rows at a time (**Older** for more). Filter by
action or by user id. Each row has when, the action, who did it and details; it never holds a password, a token or a
secret. Rows are kept for 365 days.

The actions:

| Action | When |
| --- | --- |
| `signin`, `signin_failed`, `signout` | a web sign-in, a failed one, a sign-out |
| `join_requested`, `account_approved`, `account_declined` | a request to join and its answer |
| `account_created`, `account_disabled`, `account_enabled`, `account_deleted` | an admin's account changes |
| `admin_granted`, `admin_revoked` | a role change |
| `password_reset`, `password_changed`, `totp_enrolled`, `totp_reset` | password and authenticator changes |
| `token_created`, `token_revoked`, `tokens_revoked`, `token_used` | personal access tokens and OAuth tokens |
| `oauth_consent`, `oauth_token_refreshed`, `oauth_token_revoked` | MCP clients signing in |
| `oauth_code_reuse`, `oauth_refresh_reuse`, `oauth_refresh_replayed` | a replayed OAuth code or token (look into it) |
| `denied` | a request refused for its role or its account's state |
| `publish` | a document published |
| `unpublish` | a document taken off a destination |
| `publish_live_by_agent`, `unpublish_live_by_agent` | an agent (MCP, a job no person started) published live or took a live post down, with `agent` and `for` (see [Publishing](publishing.md#agents-can-publish-live)) |
| `publish_refused`, `unpublish_refused` | a publish or takedown refused before any job: `agents_live: false`, a draft over a live post, or a live publish a human review holds (with `waits_for`) |
| `review_requested`, `review_accepted`, `review_changes_asked`, `review_cancelled`, `review_moved` | a [human review](../how-to/ask-for-a-human-review.md) request and what happened to it |
| `review_refused` | an answer to a review refused (the asker's own, or not allowed) |
| `account_slack_set` | an admin set or cleared someone's Slack member ID |
| `settings_changed` | an admin changed the models on the Settings page |
| `pack_requested` | an agent asked for a pack to be added, updated or removed (`request_pack`); names the agent |
| `pack_added`, `pack_updated`, `pack_removed`, `pack_declined` | a person's change on the Packs page, or their answer to an agent's request (with `requested_by`) |
| `pack_fetched` | the server fetched a `packs.lock` entry's commit for the first time (a fresh clone of the workspace), with its source, tag, commit and `approved_by` |
| `plugin_blocked` | at each start, an installed plugin the config's `plugins: allow:` left out (with `plugin`, `package`, `version` and `reason`); it was never imported. A plugin whose entry point is allowed but whose module declares another `NAME` the list leaves out gets a row too; it was imported, then refused |
| `job_spend` | what a finished job spent |
