# Security

This page is for you if you have found a security problem, or if you publish something here, such as
a log or a screenshot.

## Supported versions

Only the newest release gets security fixes. Until the first release, use
`main`. [Check and update your site](docs/guide/operations/update-the-site.md).

## Report a problem

Use the [private form](https://github.com/ThreeMonth03/depositarAI/security/advisories/new). Only you
and the maintainer can read it. Say what an attacker could do, and give the smallest example that
shows it, with invented data.

Please don't write about it in an Issue or a pull request, because everybody can read those.

## What not to publish

This holds for Issues, pull requests, commits, screenshots and the logs of CI.

| Never | Use this instead |
| --- | --- |
| Passwords, keys, tokens, cookies | Nothing. They belong only into a store for secrets. |
| Real searches of visitors, exports, logs, receipts | What they show, in your own words |
| Names of accounts and machines, internal addresses, paths of our machines | `example.org`, `example.test`, invented names |

Look at every picture and attachment before you upload it. Crop a copy, or cover what doesn't
belong there. When you sum up a private result, also say what you didn't check.

CI looks for secrets in every commit, and for private addresses and e-mail addresses in every pull
request. It can't read
pictures, and it doesn't know what is private for you.

**If a secret got out,** tell the maintainer in the private form at once. The secret must be replaced.
Deleting the text isn't enough, because somebody may have copied it.

[How we treat reports and code of others](docs/development/MAINTAINING.md#reports-and-code-of-others)
is on the page for maintainers.
