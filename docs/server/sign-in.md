# Sign-in

A team server has two ways to sign in: Google, for the people in your Google Workspace domain, and a password, for
everyone else. Either one also signs people in to the MCP from Claude Code (OAuth opens the same sign-in page).

## Google sign-in

People whose Google account is managed by your Workspace domain sign in with Google. The first time they do, the
server makes their account: an active `user`, or an `admin` when their email is in `admins:`. No approval step.

### Make the OAuth client

In the Google Cloud console, in a project your Workspace owns:

1. **APIs & Services > OAuth consent screen**: user type **Internal**, so only your domain's accounts can use it.
   The scopes it needs are the defaults: `openid`, `email` and `profile`.
2. **APIs & Services > Credentials > Create credentials > OAuth client ID**: application type **Web application**.
3. Under **Authorized redirect URIs** add `<public_url>/signin/google/callback`, for example
   `https://dockitchen.example.com/signin/google/callback`. A second instance on another host name needs its own
   redirect URI here (or a client of its own).
4. Create it and copy the client ID and the client secret.

### Give the server the client

The client ID and secret go in the instance's env file, never in the configuration (under `signin:` they are refused
at start):

```sh
# /etc/dockitchen/team.env
DOCKITCHEN_GOOGLE_CLIENT_ID=123456789012-abc.apps.googleusercontent.com
DOCKITCHEN_GOOGLE_CLIENT_SECRET=<the client secret>
```

and the domain goes in the configuration:

```yaml
signin:
  google_domain: example.com
```

Restart the service. The sign-in page now has a Google button. With `google_domain` set and either variable missing,
the server refuses to start and says which two variables it needs. Without `google_domain`, Google sign-in is off and
its routes answer 404.

The server accepts a Google sign-in only when Google says the account belongs to that Workspace domain (the token's
`hd` claim) and the email is verified and in that domain. A Workspace that holds several domains lets in only the
one you name. Google sign-in never asks for an authenticator code: Google's own sign-in rules apply.

An account made on the host (`dockitchen serve admin add`) with an email in the domain can sign in either way: with
Google, or with its password.

## Password sign-in

Everyone outside the Google domain signs in with an email (or username) and a password. A password account comes from
one of three places:

- the first admin, made on the host with `dockitchen serve admin add` (see [Install](install.md#make-the-first-admin));
- an admin's **Add a password account** on the Admin page (see [People and roles](people.md#add-a-password-account));
- a request to join that an admin approves (below).

A password must be at least 8 characters, and the server refuses the 10,000 most common passwords. Failed sign-ins
slow down, per address and per account, up to 5 minutes between tries; an account is never locked out. The answer is
the same for an unknown email, a wrong password and an account that is not approved yet.

### Authenticator codes (TOTP)

An admin who signs in with a password must use an authenticator app (any TOTP app). One without an app yet is shown a
QR code at the next password sign-in and must enrol before the sign-in finishes. Anyone else with a password account
may turn it on under **Settings > Authenticator app**; once on, every password sign-in asks for a code. Each code works
once. An admin can clear a lost app (see [People and roles](people.md#reset-a-password-or-an-authenticator)).

## Requests to join

With `signin.join: true` (the default), the sign-in page lets someone ask to join: their name, email, a username, a
password and a reason. The request is a `pending` account; it cannot sign in until an admin approves it on the Admin
page (or with the `admin_approve_request` MCP tool). The page answers the same way whether or not the email is already
taken.

Limits:

- A company email (in `signin.google_domain`) is refused: those people sign in with Google.
- At most 20 requests can wait at once; then joining is closed until an admin answers some.
- At most 5 requests an hour from one address.
- A request nobody answers is deleted after 30 days.

Each new request, and joining closing at 20, can alert a channel: see [Notifications](notifications.md). To turn
joining off, set:

```yaml
signin:
  join: false
```
