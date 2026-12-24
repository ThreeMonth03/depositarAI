# Public access: quotas and visitors

Everybody may search, without an account. So that a few visitors or a program can't use up
the site, each search counts against three limits: one for the visitor, one for the network
that they come from, and one for everybody together.

This page explains these limits, how you change them, and what they can't stop. To set up
the entry, see [install](../guide/operations/install.md#write-the-settings-and-secrets) and
[the office entry](../guide/operations/office-entry.md). When something looks like abuse
right now, go to [unusual traffic](../guide/operations/alarms.md#unusual-traffic).

A request passes three programs before the website sees it:

| Program | What it does |
| --- | --- |
| Nginx | Limits connections and requests, and sets the address of the visitor |
| Anubis | Lets the browser solve a small puzzle. This costs a person a moment, and a program that asks thousands of times a lot. |
| APISIX | Gives the visitor an identity and counts in the quota Redis |

## The quotas

| Limit | For each visitor | For each network | For everybody |
| --- | --- | --- | --- |
| Searches in an hour | 20 (`quota_per_guest`) | 60 (`quota_per_network`) | 300 (`quota_global`) |
| New conversations in an hour | 10 (`session_limit`) | 40 (`session_per_network`) | 1,000 (`session_global`) |
| Conversations at the same time | 2 | 20 | 1,000 |

A conversation ends after 30 minutes or 20 searches. A follow-up and a change of the
conditions count as a search. The AI overview doesn't, but there is at most one for each
search. To look at the pages costs nothing. A visitor's third conversation ends the oldest
one that has no running search.

The last row is fixed in the code. The names in the others are fields of `entryPolicy` in
the Helm values. Without a field, its default counts. [Release](../guide/operations/release.md#the-steps)
to change them:

```yaml
entryPolicy:
  quota_per_guest: 40
  quota_per_network: 150
  quota_global: 600
```

The release refuses numbers that don't fit together, and names the field:

- A visitor may not have more than the network, and a network not more than a quarter of
  everybody. So it takes at least four networks to use up the site. If their windows differ in
  length, the release compares how much can come together. So 100 searches in a day for a visitor
  fit into 60 in an hour for the network.
- `quota_window_seconds` and `session_window_seconds` replace the hour. A window has at least
  60 seconds. Searches may have up to 7 days, new conversations up to one day.
- Each limit for searches can have a window of its own: `quota_individual_window_seconds`,
  `quota_network_window_seconds` and `quota_global_window_seconds`.

A window starts at fixed times for everybody, for example at each full hour, and not with
the first search.

For bad days, prepare `tightened_quotas`, a second set of smaller numbers. Then you can
[switch to it](../guide/operations/alarms.md#close-or-limit-the-entry) without a release.

## What counts

APISIX counts a request before it passes it on, so many requests at once can't slip
through. It counts what was asked, not what came out: a search also counts if it fails, takes
too long, or gives only [plain results](SEARCH_CAPACITY.md) because the site is busy.

The three limits are counted one after the other: visitor, network, everybody. If the network has
none left, the search is refused, but it has already counted for the visitor.

A count comes back in two cases only, because nothing has happened in them:

- The site was so busy that the search never started (`busy`).
- There was no room for another conversation (`session_capacity`), or both conversations of
  the visitor still ran a search (`session_busy`).

To prove this, the website signs a random number that APISIX has sent along with the
request. A browser doesn't know the key, so it can't get a search for free. Only a count that
still runs is lowered, and never below zero. If Redis fails in this moment, the count stays.

| Used up | Error code |
| --- | --- |
| The limit of the visitor | `guest_quota_exceeded` |
| The limit of the network | `pool_quota_exceeded` |
| The limit of everybody | `global_quota_exceeded` |

The reply tells the browser how much is left of the visitor's own limit. What is left for the
network and for everybody stays inside.

There are also limits for the speed. The API takes 10 requests in a second from one network,
and 40 at once. The limits of each address are in
[the office entry](../guide/operations/office-entry.md#limits).

## Who is a visitor

A visitor is a browser that has solved the puzzle.

1. Anubis gives the browser a pass for 24 hours.
2. On the first request, APISIX makes an identity from this pass and puts it into an
   encrypted cookie, also for 24 hours.
3. Later requests bring the cookie. The website ties each conversation to this identity, so
   nobody can read a conversation with a stolen token alone.

If somebody deletes only the cookie, the same pass gives the same identity and the same
counts. For a new identity, the puzzle must be solved again. With neither of the two, the API
answers `403 challenge_required`, and the page leads to the puzzle.

The page does this by itself at most once in ten minutes for each tab. If a conversation is
open, it doesn't leave by itself, but shows a button. A search that wasn't taken is sent
again if the visitor comes back within two minutes. After that, the text stands in the box.

Anubis keeps the open puzzles in its own memory, apart from the counts in Redis. It keeps at
most 10,000 and drops the oldest first. The entry passes on at most 256 bytes of the browser's
name, so this memory has a limit too. After a restart of Anubis, whoever is at the puzzle must
start again. A pass stays valid, because it is signed.

If a browser sends two passes, it gets no new identity, because it isn't clear which one
Anubis has checked. APISIX deletes every `X-Depositar-*` header that a browser sends.

## What is a network

The first part of the address, a `/24` for IPv4 and a `/48` for IPv6. This is about one
school, office or home. IPv6 addresses that carry an IPv4 address (IPv4-mapped and 6to4)
count as this IPv4 address.

The address comes from the connection, or from a proxy that the settings name. What a
browser writes into `X-Real-IP`, `X-Forwarded-For` or `Forwarded` never counts. If the
address is still that of a proxy or of a Pod, the visitor's own one got lost on the way. Then
APISIX answers 503 instead of counting everybody as one network.

Redis stores no address, only a value that is made from the network with a secret. The same
goes for the pass.

## If the counts are lost

Redis writes each count to the disk before it answers, so a restart loses nothing. While it
isn't reachable, nobody can search, because without counts there would be no limit. Open
conversations can still be ended.

Don't empty the volume of the quota Redis to repair something: all limits would start again.
We keep no copy. If the disk is lost, start with an empty one.
[Rebuild from scratch](../MODEL_STORAGE_AND_RECOVERY.md#rebuild-from-scratch) says how. A new
`guest-session-secret` gives every visitor another identity. It also starts the limits of
visitors and networks again.

## What this can't stop

- **More identities.** Whoever solves the puzzle again is a new visitor, but still in the same
  network. The puzzle only makes this more expensive, and more so for a program that doesn't
  look like a browser (`policy.json`).
- **Many people behind one address.** A whole school shares the limit of its network.
- **Somebody with many networks.** With the defaults, five networks can use up all searches of
  an hour, and 50 can hold all conversations. Everybody else must then wait. The limit for
  everybody protects the GPUs, not the other visitors.
- **Plain results in place of full ones.** Many identities can keep the line for the models
  full, so that others get only plain results more often.
- **A full line to the internet.** This needs help from the network in front of the site.
- **A wrong proxy.** If a proxy in the settings doesn't write `X-Real-IP` itself, its visitors
  can choose their address.

## Where it is in the code

| File in `src/depositarai/` | What it does |
| --- | --- |
| `operations/deployment/public_entry/policy.py` | Defaults of the quotas |
| `operations/deployment/public_entry/profile.py` | Checks `entryPolicy` |
| `operations/deployment/public_entry/quota.py` | Writes the counters for APISIX |
| `operations/deployment/public_entry/quota_refund.lua`, `quota_response.lua` | Give a count back, and turn a refusal into the codes above |
| `operations/deployment/public_entry/identity.lua` | Visitor and network |
| `operations/deployment/public_entry/antibot.py`, `deploy/config/public-entry/antibot/` | Nginx and Anubis |
| `website_backend/identity.py`, `sessions.py`, `session_limits.py` | Check the visitor in the website server, and hold the conversations |

`make test TESTS=tests/deployment/public_entry` checks the settings without a container. The
tests in `tests/integration/public_entry` start the real Nginx, Anubis, APISIX and Redis, and
solve real puzzles. The development guide says
[how to run them](../guide/development.md#run-tests-while-you-edit).
