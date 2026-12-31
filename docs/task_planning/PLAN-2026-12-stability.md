# Plan — a stable platform (EP-06)

*Written on 2026-12-31, after `v0.7.0-alpha`. Status: [INDEX.md](INDEX.md).*

The registry had no open defect, but "no known defect" is not "stable". This plan says what stable
means, so that the work has an end.

## Stable means

1. **A site can run for months without a developer.** Nothing grows until the disk is full, and
   every service comes back by itself after a crash or a power cut.
2. **The data survive.** A full backup, restored on an empty machine, gives the same site back:
   patients, orders, results, images, stock, accounts.
3. **An upgrade is a routine.** From the last release to the next, with clinical data, by following
   the written procedure.
4. **The same code gives the same platform.** Two builds of one version hold the same libraries,
   without a known vulnerability that has a fix.
5. **The platform does what it says.** No page, command or document promises something without effect.

Each point is proven on a running stack, not only by unit tests.

## Work

| Task | What | Proof | For |
|---|---|---|---|
| ST-01 | DEF-091: settings and switches of the dashboard without effect | e2e S5.15 | 5 |
| ST-02 | Limit the logs of the containers: Docker keeps them for ever by default | a service that writes a lot stays under the limit | 1 |
| ST-03 | Keycloak on PostgreSQL. Its embedded H2 database is not meant for production, and every account is in it. Existing sites are moved without losing an account | accounts, passwords and roles after the move | 1, 2 |
| ST-04 | Power cut: kill every container at once, with work in progress, and start again | no lost order, result or message; e2e passes | 1 |
| ST-05 | Full backup, empty machine, restore, with data in every profile | comparison of both sites | 2 |
| ST-06 | Fixed versions of the Python libraries, updated where a vulnerability is known; CI looks for new ones | two builds with the same list | 4 |
| ST-07 | What is left of the [remediation plan](REMEDIATION_PLAN.md): each task done, or closed with the reason | the plan has no silent box | 5 |
| ST-08 | Upgrade from `v0.7.0-alpha` with data in every profile, by the written guide | comparison before and after | 3 |
| ST-09 | A run of several hours with every profile, under light load | memory and disk do not grow without limit | 1 |
| ST-10 | New release | release page, images | — |
| ST-11 | Keycloak 26: version 24 gets no security fix any more | accounts, passwords, sign-in to every application and user management after the move | 4 |

A defect found on the way goes to the registry, and is part of this plan if it touches one of the
five points.

## Not in this plan

New functions, certification, several sites, a high-availability set-up. See the
[roadmap](../ROADMAP.md).
