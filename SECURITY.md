# Security

## What a plugin can do

A DocKitchen plugin (a backend, a step or a destination) runs with your full privileges, like any package you
`pip install`. It can read and write your files, use your network and read your environment. DocKitchen does not claim
a sandbox, and you should install and enable a plugin only if you trust its author, the way you would a Python package
or a shell script.

What DocKitchen does to limit the damage from a mistake, not from an attacker:

- A step plugin runs as a subprocess in its own process group, in its run folder, and is killed after its `timeout`
  (default 600 seconds).
- A step gets a minimal environment (`PATH`, `HOME`, `LANG`, `TMPDIR`) and only the secrets its manifest declares. A
  step file can narrow that list, never widen it. Backend keys are not passed to steps.
- Keys are read from the environment, then the OS keychain. They are not written to a workspace, a template or a
  document, and a keychain key is never written into the environment: the `litellm` backend passes it with the one
  call, so no child process inherits it. A step manifest that declares a backend key in `secrets:` is refused.
- The `command` destination runs a program without a shell, with a minimal environment and a time limit.
- A workspace file or an org pack can name plugins. Read a workspace or pack before you use it, as you would a
  repository whose code you are about to run.

## Report a vulnerability

Use GitHub's private vulnerability reporting: on the repository `DataKitchen/dockitchen`, open the Security tab and
choose "Report a vulnerability". Please do not open a public issue for a vulnerability. Include the version
(`dockitchen --version`), what you did and what happened.

DocKitchen has no stability promise before 1.0, and only the latest release is supported.
