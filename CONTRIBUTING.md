# Contributing

This page says how you ask a question, report a problem and send a change. English and Chinese
are both fine, also in every Issue. 中文和英文都可以。

## Ask or report

- **A question, or something that doesn't work:** use
  [this form](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml).
  Only the first of its four fields is required. For a search, share the words of your own
  search or invent an example that shows the same problem.
- **A security problem:** use the [private form](SECURITY.md) and not an Issue, because
  everybody can read Issues.

## Propose a change

Use the [same form](https://github.com/ThreeMonth03/depositarAI/issues/new?template=bug.yml),
and say in a few sentences what is missing and for whom. For a small repair, you can start
right after that. For anything bigger, wait for an answer, so that you don't work on something
that we can't take. We keep no list of tasks for newcomers. If an open
[Issue](https://github.com/ThreeMonth03/depositarAI/issues) interests you, ask in it first.

Your change comes in under [the licence of the project](README.md#data-source-and-licence): code
under AGPL-3.0-or-later, and texts under CC BY-SA 4.0. If a part isn't your own work, say who made
it and under which licence.

## Send a pull request

[Make your first change](docs/guide/development.md) shows each step with an example. In
short:

1. Change the code, and the page in `docs/guide/` that describes it.
2. Run the tests that fit your change, for example `make test TESTS=tests/website_backend`.
3. Let the tools correct the format, as in [Send it in](docs/guide/development.md#send-it-in).
4. Open the pull request, and name the Issue in it.

These three points save you a second round:

- Write only what belongs to the Issue. Other repairs get a pull request of their own.
- Use invented data and addresses such as `example.org`. Everybody can read a pull request,
  also what you took out again later.
- Say what you didn't test.

[STYLE.md](STYLE.md) says how we write code. You don't have to learn it by heart, because
the tools and the checks take care of most of it.

## What happens next

1. The maintainer reads your change personally, so the first answer can take some days.
2. After a first look, the maintainer allows the checks on GitHub to start. Until then,
   GitHub shows that they wait.
3. You get questions or suggestions in the pull request. Add new commits for them. You
   don't have to rewrite the old ones.
4. After the merge, your change is part of the next release of the site.

How the maintainers plan, review and merge is in
[MAINTAINING.md](docs/development/MAINTAINING.md), with examples of an
[Issue](docs/development/MAINTAINING.md#issues) and a
[pull request](docs/development/MAINTAINING.md#review-and-merge).
[AGENTS.md](AGENTS.md) has the rules for the maintainer's coding agents. You need neither for a
pull request. If you work with a coding agent, let it follow this page, and check its work
yourself before you send it.
