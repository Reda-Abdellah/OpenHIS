# Product backlog

What is left of the objectives written in March 2026, checked against the code on 2027-01-02. The tasks that are done
are not listed any more: see the history of this file, and the [board](INDEX.md). Nothing here is planned: to start an
item, add it to the board.

## OBJ 5 — Compliance

- **5.1 One audit log for the whole platform.** Today each part has its own ([security.md](../explaining_the_project/security.md#audit)):
  whoever looks for what an account did opens several pages. Needs one shape for the rows (`ts`, `service`, `actor`, `action`,
  `resource`, `outcome`), and a stream of its own on Redis: the stream of the events keeps 50,000 of them only.
- **5.3 Erase a patient (GDPR, article 17).** By hand today, application by application
  ([data-retention.md](../explaining_the_project/data-retention.md)).

## OBJ 6 — Open source

- **6.2 `openhis-opm` on PyPI.** The job is ready; the publisher must be declared on pypi.org (R-03).
- **6.3 The architecture as a picture** in `README.md`, and a short film of the first start (R-04).

## OBJ 7 — Tests

- **7.3 Make the checks of CI compulsory on `master`**, in the settings of the GitHub repository. Today a red pull request
  can be merged.

## OBJ 8 — Supervision

- **8.2 Tell somebody when a service is down.** The admin page shows it to whoever looks; nobody is told. A site with its own
  Prometheus can use [`alerts-example.yml`](../../infra/prometheus/alerts-example.yml). For the others: call an address
  (`OPENHIS_ALERT_WEBHOOK`) after two failed checks in a row.
