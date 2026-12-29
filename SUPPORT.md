# Getting help with DocKitchen

## 1. Read the docs

Start with the docs at https://datakitchen.github.io/dockitchen/. The
[Get help](https://datakitchen.github.io/dockitchen/how-to/get-help/) page walks through the steps below.

Run `dockitchen doctor` in the folder where the problem happens. It checks your install, your workspace and your AI
model setup, and says what is wrong. If you use the app on your computer, the terminal where you ran
`dockitchen start` shows DocKitchen's messages and errors.

## 2. Ask a question in Discussions

Questions, setup help and "how do I" go to
[GitHub Discussions](https://github.com/DataKitchen/dockitchen/discussions), in the **Q&A** category. Include the
output of `dockitchen --version` and `dockitchen doctor`, and say which AI model you use.

The maintainers answer questions as time allows, with no promised response time. Security reports are different:
we reply to each within 14 days (see [SECURITY.md](SECURITY.md)).

## 3. Report a bug in Issues

If DocKitchen does not work as the docs say, open an
[issue](https://github.com/DataKitchen/dockitchen/issues/new/choose) with the **Bug** form. Include:

- what you did, what you expected, and what happened, with the command and its output;
- the smallest set of steps that shows the problem;
- the output of `dockitchen --version` and `dockitchen doctor`;
- your operating system, how you installed DocKitchen, and your AI model provider;
- for the app on your computer, the terminal output of `dockitchen start`.

Leave out your AI key, tokens and private document text.

## 4. Report a vulnerability privately

Never report a security problem in a public issue or discussion. Use GitHub's private vulnerability reporting, as
[SECURITY.md](SECURITY.md) says.

## Other contact

For anything that does not fit above, email dockitchen@datakitchen.io.

## Contribute

Fixes and improvements are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md). Everyone in the project's spaces follows
the [Code of Conduct](CODE_OF_CONDUCT.md).
