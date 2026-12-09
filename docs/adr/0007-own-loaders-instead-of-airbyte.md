# ADR 0007 — Hand-written loaders instead of Airbyte (build vs buy for ingestion)

- **Date:** 2026-12-09
- **Status:** Accepted

## Context

The plan said to load one source through **Airbyte**, an open-source ingestion tool: you pick a
source and a destination in a UI and it copies the data, with ready-made connectors for hundreds
of systems. Fivetran (paid, hosted) and dlt (a Python library) solve the same problem. This is
the classic **build vs buy** choice for ingestion.

By the time this came up, every LendStack source already had a hand-written, tested loader
(Postgres, MongoDB, processor CSV, FRED, CFPB → landing → bronze), orchestrated by Airflow.

Resource check: Airbyte OSS installs with `abctl` as a small Kubernetes cluster inside Docker. Its
docs recommend 4+ CPUs and 8 GB of memory, and even `--low-resource-mode` needs 2 CPUs and 8 GB.
This laptop has 8 GB in total and Docker gets about 4 GB, already used by the stack (ADR 0002).

## Decision

**Don't run Airbyte. Keep the hand-written loaders.** Record when a tool would be the better
choice, and which one LendStack would pick.

Why our loaders fit LendStack better:

| Need | Our loaders | A generic connector |
|---|---|---|
| Processor CSV: TRAILER control line, data contract, quarantine of broken files | built in (6/6 broken files caught) | a file connector loads rows; contract + quarantine would be extra work around it |
| Bronze partitioned by `_load_date`, a re-run replaces its day (715/715 identical) | built in | the tool's own sync modes (full refresh / incremental append / dedup) and its own metadata columns |
| Raw landing copy of every API response | built in | not by default |
| CFPB API: split a time window in half when results are cut off | built in | would need a custom connector |
| Teaching goal: explain every line in an interview | yes | the important logic is inside the tool |

## When a tool is the better choice (and which)

| Situation | Better choice |
|---|---|
| Many **standard SaaS sources** (Salesforce, HubSpot, Stripe, Google Ads...), small team | **Fivetran / Airbyte Cloud**: vendor maintains connectors and API changes; pay per volume |
| Same, but self-hosted and free, with a platform team and a Kubernetes cluster | **Airbyte OSS** |
| Python team that wants connectors + incremental loading **as a library inside Airflow tasks**, no extra server | **dlt** |
| Unusual sources, special checks (contracts, quarantine), or strict control over layout and idempotency | **hand-written loaders** (LendStack) |

Typical real setup: a tool for the long tail of standard SaaS sources, plus custom code for the
few core or unusual sources.

## Alternatives considered

| Option | Why not (now) |
|---|---|
| Airbyte OSS locally (`abctl`) | Needs about 8 GB for Docker; we have about 4 GB in total. |
| Airbyte Cloud / Fivetran | Hosted accounts and cost for a demo; the Postgres source runs on localhost. Revisit in the cloud phase if useful. |
| dlt for one API source | Fits in memory (a library, no server) and is a fair "use a tool" demo. Not needed now: it would replace a loader that already works and is tested. Option kept open. |

## Consequences

- We own connector maintenance: if FRED or CFPB change their API, we fix our code. Tests with
  pretend APIs (`httpx.MockTransport`) and retries reduce that risk.
- The "tool" experience is covered by this written comparison, not by a running Airbyte.
- Revisit if the project gains several standard SaaS sources, or in the cloud phase (Phase 8).
