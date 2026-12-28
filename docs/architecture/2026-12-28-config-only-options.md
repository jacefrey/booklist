# Booklist: config-only architecture options

Date: 2026-12-28. Status: comparison for a decision; nothing has been built.

## Constraints

- Couchbase Capella is the database. It stores raw API responses as JSON and does relational work in SQL++.
- The running system depends on nothing in GitHub or the repo's devops tooling.
- No containers. Ideally the whole system is configuration loaded into managed, headless cloud services.

## The shape all options share

| Layer | Job | Where it lives |
|---|---|---|
| Schedule | Start jobs: weekly prize checks, monthly ID re-checks | Orchestrator's scheduler |
| Fetch | Call Open Library, Wikidata, the Wikipedia API and Library of Congress; save each response as-is to `raw` | Orchestrator |
| Transform | Rebuild `core` (works, authors, awards, results) from `raw` + `decisions` | SQL++ statements stored with the project, run inside Capella |
| Review | Put ambiguous matches in `ops.review_queue` | SQL++ |

The orchestrator only moves HTTP payloads. The logic is SQL++ inside Capella, so the orchestrator can be swapped without rewriting it. Fuzzy matching that SQL++ can't settle goes to the review queue.

## Options

| | A. Capella Eventing only | B. Google Cloud Workflows | C. AWS Step Functions |
|---|---|---|---|
| Definition format | JavaScript functions stored in Capella | YAML | JSON state machine, with JSONata expressions |
| Scheduling | Eventing timers that reset themselves | Cloud Scheduler | EventBridge Scheduler |
| Outside HTTP calls | Eventing cURL calls | Built-in `http.get` / `http.post` with retries | HTTP Task; needs an EventBridge connection, 60 s timeout |
| Writing to Capella | Direct (runs inside the cluster) | Capella Data API over HTTPS | Capella Data API over HTTPS |
| Platforms to manage | 1 | 2 (Google Cloud + Capella) | 2 (AWS + Capella) |
| Truly config-only? | No: small JavaScript programs, but no runtime to maintain | Yes | Yes |
| Orchestrator cost at our volume | None beyond Capella | Free allowance 5,000 internal + 2,000 external steps/month; then $0.01 / $0.025 per 1,000 | Free allowance 4,000 state transitions/month; about $25 per million after |
| Main risk | Eventing may not be on Capella's Basic tier | Data API is a paid Capella add-on | More setup (IAM, connections); Data API add-on as in B |

Estimated volume: about 4,000 Open Library re-checks a month plus weekly checks on about 50 prizes. That is roughly 10,000 to 20,000 steps or transitions a month: well under $1 a month on B or C. Capella's cluster is the real cost in every option.

## Capella costs and open questions

- **Basic tier:** about $0.15 per node-hour in the latest snapshot found (older pages show $0.28). One node running all month is roughly $110. Not confirmed; check the pricing page.
- **Eventing:** listed for Enterprise; sources disagree on whether Basic includes it. Not on the Free tier.
- **Data API:** HTTP access to key-value and SQL++ at `https://{clusterId}.data.cloud.couchbase.com`; SQL++ goes through a passthrough to the Query Service. Enabling it costs extra. Whether the Free tier offers it: unknown.
- **Free tier:** one node, 8 GB. Older sources said free clusters are deleted after 30 days of inactivity; the Capella console now says a Free Tier cluster is kept running "for as long as you need".

## Recommendation

**Option B: Google Cloud Workflows + Cloud Scheduler for scheduling and fetching, SQL++ in Capella for every transformation, Capella Data API between them.**

- It is configuration only: YAML workflows, SQL++ scripts, index definitions and a sources/prizes config file.
- Workflows' HTTP calls and retries are built in, and its free allowance covers this volume.
- The maintainer already works in Google services.
- If Eventing turns out to be on the tier you pay for anyway, Option A becomes a good one-platform alternative.

## A release

A folder of files, loaded into the services by their consoles or management APIs:

- `workflows/*.yaml`: one workflow per job (fetch Open Library, fetch Wikidata, check prizes, rebuild core)
- `sql/*.sqlpp`: scopes, collections, indexes and the transformation statements
- `config/sources.yaml`: prizes, lists, endpoints, schedules
- `seed/`: Master v2 converted to documents, for the first load

## Proposed next step

A proof of concept before committing: one workflow that fetches one Open Library work on a schedule and writes it to `raw`, and one SQL++ statement that builds the `core` work document from it. It needs a Capella cluster with the Data API turned on, and a Google Cloud project with Workflows and Cloud Scheduler enabled. Only the account owner can create these.

## Sources

- Capella Data API: https://docs.couchbase.com/cloud/data-api-guide/data-api-intro.html, https://docs.couchbase.com/cloud/data-api-guide/data-api-use.html
- Capella pricing: https://www.couchbase.com/pricing/, https://www.gappsy.com/tools/couchbase-capella/pricing/
- Capella Free tier: https://www.couchbase.com/blog/free-tier-capella-dev-available/
- Eventing timers and cURL: https://docs.couchbase.com/cloud/eventing/eventing-timers.html, https://docs.couchbase.com/cloud/eventing/eventing-examples-rest-via-curl-get.html
- Google Cloud Workflows pricing: https://cloud.google.com/workflows/pricing
- AWS Step Functions pricing and HTTP tasks: https://aws.amazon.com/step-functions/pricing/, https://docs.aws.amazon.com/step-functions/latest/dg/call-https-apis.html
