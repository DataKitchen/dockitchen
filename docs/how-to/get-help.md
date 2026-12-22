# Get help

This page says where to look when DocKitchen does not do what you expect, and where to ask.

## 1. Check the docs

Most answers are in these docs. Start with [Install DocKitchen on your laptop](install-on-your-laptop.md) or
[Start, review and publish in the web app](use-the-app.md), and use the search box at the top of the page.

## 2. Run `dockitchen doctor`

In a terminal, in the folder where the problem happens, run:

```sh
dockitchen --version
dockitchen doctor
```

`dockitchen doctor` checks your install, your workspace and your AI model setup. It prints one line per check and
says what is wrong. When a check fails, it also prints where to ask for help.

If you use the app on your own computer, look at the terminal where you ran `dockitchen start`. That is where
DocKitchen prints its messages and errors.

## 3. Ask a question

Ask in [GitHub Discussions](https://github.com/DataKitchen/dockitchen/discussions), in the **Q&A** category. Include:

- what you did, what you expected, and what happened;
- the output of `dockitchen --version` and `dockitchen doctor`;
- which AI model you use (an Anthropic, OpenAI or Gemini key, or Claude Code).

The maintainers answer as time allows. There is no promised response time. Other users can answer too, and you can
help them back.

Leave out your AI key, tokens and any private document text. Paste the error, not your whole document.

## 4. Report a bug

If DocKitchen does not work as these docs say, open an
[issue](https://github.com/DataKitchen/dockitchen/issues/new/choose) with the **Bug** form. It asks for your version,
your operating system, how you installed DocKitchen, your AI model, and the output of `dockitchen doctor`. The
smallest set of steps that shows the problem helps most.

Have an idea instead? Use the **Idea** form on the same page.

## 5. Report a security problem privately

Never put a security problem in a public issue or discussion. Use GitHub's private vulnerability reporting, as
[SECURITY.md](https://github.com/DataKitchen/dockitchen/blob/main/SECURITY.md#report-a-vulnerability) says.

## Change DocKitchen yourself

Fixes and improvements are welcome. [CONTRIBUTING.md](https://github.com/DataKitchen/dockitchen/blob/main/CONTRIBUTING.md)
says how to set up, run the tests and send a pull request.
