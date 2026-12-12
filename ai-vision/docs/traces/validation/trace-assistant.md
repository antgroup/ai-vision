# Trace assistant runtime checks

These screenshots show the new [assistant](../assistant.md) in Chromium at
1440 × 1000 using the English UI. Playwright ran against a local production
build of `874ec5fc2d6507766fee98cb7de2d3ad36dc8b8b`. AVA ran in the browser.
The platform responses, traces and model replies were fixtures. There was no
assistant panel on the baseline. No customer data was used.

## Comparing adjacent periods

The browser queried a fixture list twice with identical filters, sort and page.
AVA computed the sample P95 locally. It rose from 1.90 s to 3.80 s. The root
error rate rose by 15 percentage points. Each page contains 20 measurements.

![Comparing the same page of filtered traces](trace-assistant/period-comparison.png)

## Following a failed call

The first question identified the failed search tool. The follow-up asked
how long it took. Both answers link to call 4, which took 2 s. The root took 6 s.

![Tool failure and a follow-up on the same call](trace-assistant/followup-dark.png)

## Finding skills and attachments in a long trace

Local analysis covered 110 calls. The answers linked two skill loads or reads
to calls 104 and 106 and four media types to call 107. Selecting the last
citation opened the attachment call. The browser made no media request.

![Skill and media evidence in a branched trace](trace-assistant/complex-signals.png)

## Reviewing a saved answer

After confirmation the user reloaded the page, reopened the saved answer,
marked it helpful and removed it. The archived citation could not open
a record from the new sample.

![A private saved answer with helpful feedback](trace-assistant/saved-runs.png)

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
