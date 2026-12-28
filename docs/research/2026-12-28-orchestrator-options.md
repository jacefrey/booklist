# Smaller hosted orchestrators

Date: 2026-12-28. Status: research for a decision; nothing has been built.

Follows `../architecture/2026-12-28-config-only-options.md`, which compared
the big clouds' workflow services. This note looks at independent platforms
in the spirit of Astronomer, excluding Google Cloud, AWS and Azure.

## Requirements

- Hosted and headless: no server, container or image for us to build or maintain.
- Configuration over code where possible.
- Schedules, HTTP calls to public JSON APIs, and writes to Couchbase Capella.
- Runs on its own once released; no dependency on GitHub or CI.
- Cheap at our volume: a few thousand API calls a month.

## Candidates

| Platform | How pipelines are defined | Hosted, no containers? | Couchbase | Cost signal | Fit |
|---|---|---|---|---|---|
| **Kestra** | Declarative YAML flows; 600+ plugins; schedule and polling triggers | Kestra Cloud is managed, but in early access ("request access"), usage-billed, no published rates | Official plugin: `Query` task runs SQL++; a `Trigger` polls a query | Core is free and open source; Cloud rates unpublished | **Best match**, if Cloud access is granted |
| **Windmill** | Scripts (TypeScript, Python…) joined into flows; flows are stored as JSON/YAML (OpenFlow) | Windmill Cloud runs everything; nothing to build | Through a script using the Couchbase SDK, or HTTP to the Capella Data API | Cloud free tier reported as 1,000 executions/day or /month (sources disagree); Team about $10/user/month | Good fallback; more code than Kestra |
| **Prefect Cloud (managed execution)** | Python flows | "Managed" work pools run flows on Prefect's infrastructure with no worker or image | Python SDK | Free Hobby tier: 1 concurrent run, roughly 10 compute hours a month (beta limits) | Workable, but code-first |
| **Dagster+ Serverless** | Python assets and jobs | Code ships as PEX files, not Docker images | Python SDK | Since May 2026: Solo $10/month + credits; serverless compute $0.010/minute; no free credits | Strong lineage tools; code-first and deploys usually go through CI |
| **Val Town** | Small TypeScript functions with cron | Fully hosted | HTTP to the Capella Data API | Free: 15-minute cron, 1-minute run limit; Pro about $21/month | Tiny and simple; code, not config |
| **Orchestra** | Orchestrates other data tools (dbt, warehouses) | Hosted | Not a focus | Free Lean plan; Scale-Up $200/month | Poor fit: built to coordinate other tools, not fetch APIs |
| **Redpanda Connect** | YAML pipelines (inputs → processors → outputs) | Redpanda Cloud hosts them | Couchbase output is marked self-managed only | n/a | Ruled out for hosted use |
| **Pipedream** | Low-code workflows | Hosted | n/a | n/a | Ruled out: Workflows shut down on 2027-03-31 |

## Update: Kestra Cloud is not open to individuals

The maintainer found on 2026-12-28 that Kestra Cloud access isn't offered to
individuals. Self-hosting Kestra would mean running a server or container,
which the requirements rule out. Kestra is therefore out for now, and
**Windmill Cloud** moves up from fallback and is now the chosen orchestrator; a
draft is in `../../pipelines/`. The original reasoning is kept
below for reference.

## Original recommendation (superseded)

**Kestra Cloud.** It matches the brief almost exactly:

- Flows are YAML: an HTTP request task, a `Query` task to Capella, a schedule trigger. Together with SQL++ in Capella, a release is all configuration.
- It has a first-party Couchbase plugin, so Capella is reached directly without the Data API add-on.
- Flows are created through Kestra's UI or API; git is optional.
- It is open source (Apache 2.0), so the same YAML runs on any Kestra if the hosted service changes.

Risks to settle first:

1. Kestra Cloud is in early access with unpublished pricing. Request access and get a quote.
2. Kestra runs script tasks (Python, shell) in containers by default. Plugin tasks such as HTTP and Couchbase do not need them, and on Kestra Cloud the hosting is Kestra's problem, not ours. Keep flows to plugin tasks.

**Fallback: Windmill Cloud.** Hosted, cheap, active. Flows are stored as JSON/YAML, but the steps are small scripts.

## Sources

- Kestra pricing: https://kestra.io/pricing.html, https://automationatlas.io/answers/kestra-pricing-explained-2026/
- Kestra Couchbase plugin: https://kestra.io/plugins/plugin-couchbase, https://kestra.io/plugins/plugin-couchbase/tasks/io.kestra.plugin.couchbase.query
- Windmill pricing: https://www.windmill.dev/pricing, https://dev.to/beton/windmill-pricing-teardown-2026-18c9, https://automationatlas.io/answers/windmill-pricing-explained-2026/
- Prefect managed execution: https://docs.prefect.io/v3/how-to-guides/deployment_infra/managed.md, https://www.prefect.io/free-to-hobby-july2025
- Dagster+ Serverless: https://docs.dagster.io/deployment/dagster-plus/serverless/runtime-environment, https://support.dagster.io/articles/3171123463-dagster-solo-and-starter-pricing-updates-may-2026
- Val Town: https://freetier.co/directory/products/val-town, https://geekchamp.com/products/val-town/
- Orchestra: https://www.getorchestra.io/blog/data-orchestration-pricing-deep-dive, https://g2.com/products/orchestra-orchestra/pricing
- Redpanda Connect Couchbase output: https://docs.redpanda.com/connect/components/outputs/couchbase/
- Pipedream shutdown: https://pipedream.com/docs/pricing
- Overview of Airflow alternatives: https://kestra.io/blogs/2026-01-18-enterprise-airflow-alternatives, https://www.getorchestra.io/guides/the-best-airflow-alternatives-in-2026-a-complete-guide-for-modern-data-teams
