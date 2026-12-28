## What it does

A **notifier** shapes the message a workspace's `notify:` rule sends: a rule with `kind: {{name}}` uses it.
`body(event, payload)` returns the JSON object to send; DocKitchen reads the URL from the rule's `secret`, POSTs the
body there and keeps the URL out of every message, so the notifier never sees it. This starter sends
`{"title": ..., "text": ...}`. Change `body()` to the shape your chat or incident tool expects. It must be a pure
function: no sending, no files.

```yaml
notify:
  - on: [request, mention]
    kind: {{name}}
    secret: {{notify_secret}}   # the NAME of the key that holds the webhook URL
```
