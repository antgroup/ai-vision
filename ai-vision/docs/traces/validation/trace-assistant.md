# Trace assistant runtime checks

See **Screenshots and interaction** in [PR #308](https://github.com/antgroup/ai-vision/pull/308)
for the English screenshots from these checks.

## Complete native windows on All-in-One

A local Linux arm64 All-in-One 0.7.1 container ran the working-tree Django
code and production web build with the image's own seekdb 1.4.0.0, collector
and SigNoz services. An isolated Space and Codex agent received 120 synthetic
one-span traces over OTLP. Each hour had one trace per minute and two model
labels with 40 and 20 calls. Each hour included one explicit zero-token call.

Direct SQL over the scoped root rows in `signoz.signoz_traces` used the
nearest rank over measured durations. Six CLI pages, the two complete metric
responses and the browser values agreed with this independent check.

| Scope | Traces | Root errors | P95 (ms) | Known calls | Known tokens |
| --- | ---: | ---: | ---: | ---: | ---: |
| Previous hour | 60 | 5 | 842 | 57 | 7,474 |
| Current hour | 60 | 12 | 2,640 | 53 | 11,797 |
| Latest page of current hour | 20 | 0 | 116 | 19 | 1,621 |

To check scope and ranking, open the list on page one and select **Trace
assistant → Full time range**. Both unfiltered reads returned
`statistics_aggregate`. P95 led the recommendations with an increase of
1,798 ms. The error rate increased by 11.67 percentage points. Switching
among the five charts made no further metric or list request. **Execution
details** opened the recorded turn with 60 current traces, no sample and
the steps `period.fetch` and `ava.analyze`.

For the last two 15-minute windows, the error count fell from two to zero.
Error rate ranked first and P95 carried a small-sample explanation. Filtering
the original hours to root errors returned 5 and 12 traces through
`hybrid_snapshot`. Two current calls lacked usage and the first question
changed to token coverage.

The Chromium checks covered English and Chinese desktop views and English and
Japanese dark views at 390 px. The data and labels were synthetic. This check
used a prepared container with application code overlaid. It did not exercise
an image upgrade, a published candidate image, a live language model or a
Langfuse deployment.

## Pricing and nested generation checks

A second isolated All-in-One instance used the same two-hour distribution.
Both models first had no matching price. The assistant showed zero priced
calls and an unknown cost. Its link opened the model pricing overview for
both hours. Two synthetic manual rules were then saved through the local
Space pricing API. The rates in USD per million input and output tokens
were 2 and 8 for model-a, 5 and 15 for model-b. Both rules took effect
before the first call. An independent integer calculation used the input
and output counters for each call. The prices are test data.

| Window pair | Previous | Current | Expected behavior |
| --- | --- | --- | --- |
| Two hours | USD 0.035678 for 57/60 | USD 0.057679 for 53/60 | Refresh the open assistant. Show known subtotals and coverage without a total delta. |
| Two consecutive 13-minute periods | USD 0.008856 for 13/13 | USD 0.009854 for 13/13 | Show the estimated increase of USD 0.000998. Keep an explicit zero-token call in coverage. |

A single priced trace showed USD 0.000348. A typed session cost question
showed USD 0.004464 for ten calls without querying the two time windows.
A separate pair of windows had three unnamed calls apiece. The second
contained nested calls with duplicate token reporting. The assistant grouped
blank, whitespace and absent model names together, preserved 3/3 token
coverage, flagged possible overlap and withheld the second token subtotal.

## Charts in conversation

An isolated Linux arm64 All-in-One 0.7.1 instance received 402 synthetic
OTLP traces across 14 hours. The production web build used the local Django
service and embedded seekdb. The hourly and model counts matched the input
generator. Two synthetic price rules were active.

- Type “Show the slowest traces on this page in a chart”. The current page
  has 20 measured durations. The chart shows 118, 116, 114, 112 and 110 ms.
  Changing the selected citation updates its name and duration.
- Compare 00:00–06:00 and 06:00–12:00 UTC. The waterfall starts at 141
  calls. Model B adds 60 and model A adds 38, reaching 239. The hourly
  counts are 32, 19, 26, 42, 60 and 60. Switching questions within the
  comparison makes no further metrics requests.
- In the fully priced 04:00–10:00 UTC example, model B costs an estimated
  USD 0.142705 and model A costs USD 0.055028. The total is USD 0.197733.

Chromium exercised the English and Chinese desktop views and a Japanese
dark view at 390 px. A separate browser fixture supplied a model response
with a fabricated duration, a duplicate reference and an invalid reference.
The chart retained two measured calls, showed 2 s and 100 ms, and opened
the selected tool span. The chart checks did not call a live language model.

## Local comparisons and coverage

The [browser fixture](../../../vfe/tests/e2e/traceAssistantInsights.spec.ts)
includes one root and 40 tool calls. The initial suggestions identified four
failures in 20 `github.search` calls and a P95 of 2.10 s against a median of
100 ms. All 20 `cache.lookup` calls succeeded. Opening reference 39 from the
grouped answer selected the original failed call. Previewing suggestions
created no assistant trace. Submitting the question created one.

In a separate four-record fixture on a narrow display, two rows had durations,
three had statuses and none had Token counts. The answer showed the three
denominators and explained why P95 equaled the maximum for this sample.

## AVA Skill and AI Vision query Skills

This separate interoperability check used an isolated AI Vision 0.7.1
Linux arm64 container with 24 synthetic, single-span OTLP traces. The
`aivision-trace` and `aivision-metric` workflows used the same Space,
Agent, source and UTC interval for detail and native aggregate queries.
The AVA Skill used CLI 4.0.7 to profile sanitized rows and independently
calculate nearest-rank P95, means, failures and usage in SQL.

Both paths reported 24 traces, four failures, a mean of 389.25 ms and
a P95 of 2,100 ms. Of 22 reported Token counts, one was zero. The known
subtotal was 2,948. Two missing values left the complete total unknown.
The native per-model comparison covered counts only (12 per model).
The three failures in one group and one in the other came from detail rows.

The Skill check exercised the released query APIs. It did not run the PR
frontend against that container or invoke a model. Neither the Skills nor
the AVA CLI are runtime requirements for the browser.

## Earlier checks

The following live checks predate the removal of rating controls. The current
assistant still records execution traces automatically and lets users search
saved answers. The [browser checks](../assistant.md#verification) cover both
flows with previously rated records.

## Finding a late tool failure and audio

This Chromium check used the review fixes on top of `c824ea08`. The
[120-call fixture](../../../vfe/tests/e2e/traceAssistantComplex.spec.ts)
has five failed model calls with images at positions 2–6, one audio label
at 107 and a tool at 108. The tool reports an error in its structured
result even though its OTel status is OK.

The local AVA answer linked to tool 108. For a separate live check, a local
Django test client and the AgentLens trial function sent two questions to
GPT-4.1 mini through the OpenAI API. The browser sent 100 rows per question.
The checked sample excluded the raw tool result, media URL and audio bytes.
The answers cited only 108 for the failed tool and 107 for the audio.
The model still used the field name `call_type` in its first answer.
These two examples check evidence selection and citation accuracy.

## Automatic tracing with a live model

This Chromium check used a production build of the project changes
on top of `608e7959`. Synthetic business records and a fixture Space
connection fed the browser. An authenticated Django test client with CSRF
checks handled question, project and feedback requests against migrated
in-memory SQLite. A local process called the AgentLens trial function in
place of the service HTTP hop. GPT-4.1 mini ran through the OpenAI API.

One local analysis and two model questions produced three distinct traces
in a single session. No save action was taken. The tester marked the last
answer **Helpful**, opened **Execution details** and returned to the chat.
After a reload, **History → Execution traces** showed all three turns inside
the same assistant panel. The rating survived the reload and the business
URL stayed unchanged. The project received no question, answer or business
trace text.

The local trace contained three spans. Each model trace contained six,
including server measurements of the trial and citation validation.
The last turn took 2.93 s in the browser. The answer cited the two-second
failed child call. These timings describe different executions.

## Browser fixtures

The following four checks exercised the [assistant](../assistant.md) in Chromium at
1440 × 1000 using the English UI. Playwright ran against a local production
build of `874ec5fc2d6507766fee98cb7de2d3ad36dc8b8b`. AVA ran in the browser.
The platform responses, traces and model replies were fixtures. There was no
assistant panel on the baseline. No customer data was used.

## Comparing adjacent periods

The browser queried a fixture list twice with identical filters, sort and page.
AVA computed the sample P95 locally. It rose from 1.90 s to 3.80 s. The root
error rate rose by 15 percentage points. Each page contains 20 measurements.

## Following a failed call

The first question identified the failed search tool. The follow-up asked
how long it took. Both answers link to call 4, which took 2 s. The root took 6 s.

## Finding skills and attachments in a long trace

Local analysis covered 110 calls. The answers linked two skill loads or reads
to calls 104 and 106 and four media types to call 107. Selecting the last
citation opened the attachment call. The browser made no media request.

## Reviewing a saved answer

After confirmation the user reloaded the page, reopened the saved answer,
marked it helpful and removed it. The archived citation could not open
a record from the new sample.

## Separate live model check

An earlier worktree based on `a33320b5a70927316cb618ef362e4cc6d1538094`
used synthetic traces and a test model connection. An authenticated Django
test session used CSRF and in-memory SQLite. A local process bridge replaced
the HTTP hop to the AgentLens trial function, which called GPT-4.1 mini
through the OpenAI API.

The follow-up returned 2,000 ms for call 4. With 100 sampled rows out of 110,
the model cited calls 104 and 106 for the two skills and 107 for the four
media types. The test also saved, rated and removed an answer. These cases
cover specific regressions. General answer quality and a deployed Space
connection remain unverified.
