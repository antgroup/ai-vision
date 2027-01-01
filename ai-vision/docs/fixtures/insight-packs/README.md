# Synthetic Insights trace packs

## Daily and weekly reviews

The [traffic generator](../../../aivision-py-be/apps/core/tests/insight_volume.py)
varies order amounts, meeting times, business parameters, phrasing and the
mix of outcomes for twelve fictional Agents. Each complete day in Asia/Shanghai
contains 52–68 traces per Agent. Failures have a same-request success for
comparison. The rest of the traffic includes standalone successes and
requests with insufficient evidence. Start in `ai-vision/aivision-py-be`.

```sh
export AIVISION_INSIGHT_HISTORY="$(mktemp -d)"
.venv/bin/python -m apps.core.tests.insight_history --as-of 2026-12-13 --out "$AIVISION_INSIGHT_HISTORY/dataset"
.venv/bin/python manage.py test apps.core.tests.test_insight_history
```

Each Agent gets one binary OTLP request per day and two separate JSON files
for decoded traces and expected answers. Only ingest the `.otlp` files.
Omit `--as-of` for the last 14 complete local days. Use `--days` for a
different duration (1–31) and `--pack commerce` for a single Agent.

The fixed replay covers November 29 through December 12, 2026. The calendar
reports cover December 12 and the preceding Monday–Sunday week of November
30 through December 6. They intentionally exclude the current partial week
from last week's results. Each column counts all matching traces before
filtering by outcome.

| Pack | Yesterday | Last week | All 14 days |
| --- | ---: | ---: | ---: |
| commerce | 62 | 442 | 864 |
| travel | 64 | 418 | 846 |
| logistics | 58 | 400 | 810 |
| knowledge | 64 | 422 | 848 |
| learning | 68 | 420 | 852 |
| calendar | 68 | 402 | 830 |
| analytics | 52 | 434 | 852 |
| coding | 62 | 446 | 882 |
| release | 62 | 412 | 842 |
| creator | 68 | 424 | 854 |
| operations | 58 | 414 | 834 |
| research | 62 | 410 | 828 |
| Total | 748 | 5,044 | 10,142 |

### Review four work scenarios

Use `--pack release`, `--pack creator`, `--pack operations` or `--pack research`
to export one of these Agents. Each includes a failed tool call, a recovery
that retains the error signal, incorrect answers without a tool error and
cases that cannot yet be decided. The following examples use the seed values.
The calendar generator changes the names and quantities in each turn.

| Agent | What to inspect | Example of a misleading outcome |
| --- | --- | --- |
| Release engineering | Latest revision approvals, CI, test coverage, merge queue scope, rollout and rollback | Counting old approvals toward the latest revision, or treating a rollout cap as remaining capacity |
| Content creation | Topic selection, fact checking, narration, subtitles, cover copy and draft permissions | Reporting event totals as opening-day attendance or scheduling a draft before approval |
| Content operations | Funnel denominators, weekly trends, comment moderation, editorial commitments and publishing times | Using plays in place of impressions or hiding comments during a read-only count |
| User research | Quote fidelity, unique participants, cohorts, consent, anonymization and interview questions | Counting repeated observations as distinct people or presenting a volunteer sample as the population |

For a controlled comparison, hold the Agent, window and sample size constant.
Run both directions and align the resulting traces by ID. The same request
can have two different answers. Score each against its own expected result.
Review disagreements between directions separately from the counts of issues
and successes. A failed run with no published rows has no accuracy score.

The [calendar tests](../../../aivision-py-be/apps/core/tests/test_insight_history.py)
exercise paginated sampling and multiple model batches in both directions.
The tests write `reports.json` when `AIVISION_INSIGHT_HISTORY` is set. From
the same shell, run the [browser checks](../../../vfe/tests/e2e/insights.spec.ts).

```sh
cd ../vfe
npm run test:e2e -- tests/e2e/insights.spec.ts -g 'Insights calendar|Insights history'
```

For a live trial, use the ingestion endpoint below and a fresh Agent for
each pack. Choose yesterday (100 traces) or last week (500 traces) in a
batch report. Leave the error filter off. A December promotion increases
the frequency of incorrect list-price refunds in the commerce pack.
Compare the user's request and final answer against the tool receipt.
The worker sees input and output excerpts. The tool result is available
to the reviewer from the source trace. Model judgments in the automated
replay come from annotations and cannot establish live inference quality.

### Read a release engineering report

In this example, the model marked 99 of 412 traces as problems. Of those
99, 75 had no execution error. Select **Test coverage** (测试覆盖) to narrow
the daily chart to 17 traces, or 17.2% of the 99 problems. Clear the
selection to restore the full problem distribution. The 75 traces form
a subset of the problems, so adding them to the total would double count them.

![Weekly release engineering report with 99 problems, 306 successes and 7 inconclusive outcomes](../../assets/insights/release-week.webp)

The screenshot shows a replay of one model run on the synthetic release
pack. Topic names and judgments can vary. Use the separate answer key to
check a run rather than treating the screenshot as the expected labels.

## Smaller incremental regression cases

Each source JSON file defines one fictional Agent, its analysis question, pairs of
identical requests with different outcomes, and two inconclusive turns. The
[generator](../../../aivision-py-be/apps/core/tests/insight_packs.py) builds
a parent Agent span, one or two tool calls and a final model response for
each turn. All durations, token counts, identifiers and messages are synthetic.

| Pack | Scenario | Initial | Later | Spans |
| --- | --- | ---: | ---: | ---: |
| [commerce](commerce.json) | Refund amount, shipping limits and authorization | 14 | 4 | 55 |
| [travel](travel.json) | Rebooking under time, airport and budget constraints | 14 | 4 | 55 |
| [logistics](logistics.json) | Available stock, transfers and shipment cutoffs | 14 | 4 | 55 |
| [knowledge](knowledge.json) | Document versions, scope and missing evidence | 14 | 4 | 55 |
| [learning](learning.json) | Arithmetic and following the learner's instructions | 14 | 4 | 55 |
| [calendar](calendar.json) | Time slots, duration and recurring meetings | 12 | 4 | 49 |
| [analytics](analytics.json) | Business metrics and aggregation rules | 12 | 4 | 49 |
| [coding](coding.json) | Code interpretation and test results | 12 | 4 | 49 |
| [release](release.json) | PR review, CI and release controls | 16 | 4 | 61 |
| [creator](creator.json) | Editorial and video production | 16 | 4 | 61 |
| [operations](operations.json) | Content metrics and community management | 16 | 4 | 61 |
| [research](research.json) | Interview analysis and evidence quality | 16 | 4 | 61 |
| Total | 97 paired requests and 24 inconclusive turns | 170 | 48 | 666 |

### Generate a paired set

Run in `ai-vision/aivision-py-be` with the backend dependencies installed.
Use a fresh output directory. A repeat run replaces the same output names.

```sh
export AIVISION_INSIGHT_REPLAY="$(mktemp -d)"
.venv/bin/python -m apps.core.tests.insight_packs --out "$AIVISION_INSIGHT_REPLAY/samples" --end-ms 1797094800000
.venv/bin/python manage.py test apps.core.tests.test_insight_packs
```

The fixed end time matches the regression test. Omit `--end-ms` to generate recent
timestamps for a live trial. Use `--pack commerce` for a single Agent. The
default history is 120 hours. Use `--hours 6` for a fresh deployment that
only accepts recent traces. Changing the time changes the trace IDs.

Each output directory contains two binary OTLP requests, `initial.otlp` and
`incremental.otlp`, plus decoded details in `traces.json`. Reference outcomes,
possible causes, practices and actions live in `expected.json`. Keep this
answer key and the source files out of model input. Generation is local.

### Replay in the product UI

The [Django test](../../../aivision-py-be/apps/core/tests/test_insight_packs.py)
decodes the binary payloads, projects native previews and exercises the
API and worker. It substitutes the provider data source and replays fixed
model judgments matched by request and answer. With the environment variable
set it writes the 48 report snapshots, captured runs and original details to
`reports.json`. Without the variable it writes no files.

From the same shell, switch from the backend directory to the frontend.

```sh
cd ../vfe
npm run test:e2e -- tests/e2e/insights.spec.ts tests/e2e/sidebarTraceInstance.spec.ts
```

The [browser tests](../../../vfe/tests/e2e/insights.spec.ts) use the saved
responses to check positive and negative reports in both modes, evidence,
source detail links, execution history and the recording switch. The tests
measure the workflow. Model accuracy requires an independent evaluation.

### Live trial on a disposable test Agent

Use one empty Agent per scenario. The existing [ingestion endpoint](../../../aivision-py-be/apps/core/views/langfuse_ingest.py)
accepts each binary payload as an HTTP POST to `/api/public/otel/v1/traces`
with `Content-Type: application/x-protobuf` and the Agent's configured Basic
credentials. Ingestion persists data. A live analysis can incur model charges.

- For batch analysis, import both files, wait for the trace list to populate,
  then use the pack's question, seven days and a sample size of 20. Leave
  the error filter off. Each pack contains three root errors including a
  successful recovery. Across all packs, 73 of the 97 problems have no root
  error. Inconclusive traces omit token usage.
- For continuous analysis, start with only the initial file. Once discovery
  completes, wait 15 minutes, regenerate the same pack with the current clock
  into a second directory, and import only its incremental file. Request the
  next check. The four new trace starts must fall after the previous cursor
  and before the next cutoff. Reusing old timestamps can skip all four.
  Each direction has one familiar factor and one new pattern in this window.
- In the replay, only the two problem analyses explicitly opt in to recording.
  Positive reports exercise the default off behavior. A live run can choose
  either option. See [Insights](../../insights.md) for access and retention.
