# Trace assistant runtime checks

These screenshots show the new [assistant](../assistant.md) in Chromium at
1440 × 1000 with Chinese UI and synthetic trace data. The capture used a local
production build of the feature on top of
`a33320b5a70927316cb618ef362e4cc6d1538094`, before the Django dependency
update, the audit target change and additional local lookup checks. There
was no assistant panel on the baseline. No customer data was used.

## Comparing adjacent periods

The browser queried a fixture list twice with identical filters, sort and page.
AVA computed the sample P95 locally. It rose from 1.90 s to 3.80 s. The root
error rate rose by 15 percentage points. Each page contains 20 measurements.

![Comparing the same page of filtered traces](trace-assistant/period-comparison.png)

## Following a failed call

For the remaining captures, the local test supplied the trace data and model
connection. A Django test session used CSRF and in-memory SQLite. A local
process bridge replaced the HTTP hop to the AgentLens trial function, which
called the OpenAI API with GPT-4.1 mini. No deployed service was involved.

The first question identified the failed tool. Its duration was 2,000 ms.
Both answers link to call 4, while the root took 6,000 ms.

![Tool failure and a follow-up on the same call](trace-assistant/real-followup.png)

## Finding skills and attachments in a long trace

AVA covered 110 calls and the model saw 100 rows. The answer linked the two
skills to calls 104 and 106 and the media types to call 107. Selecting the
last citation opened the attachment call. The browser made no media request.

![Skill and media evidence in a branched trace](trace-assistant/real-complex.png)

## Reviewing a saved answer

After confirmation the user reloaded the page, reopened the saved answer,
marked it helpful and removed it. The archived citation could not open
a record from the new sample.

![A private saved answer with helpful feedback](trace-assistant/real-saved.png)
