# Model pricing and cost coverage

AI Vision estimates native text-token and explicitly measured multimodal costs using reported monetary values,
explicit deployment prices, Space pricing rules, and a models.dev catalog.
These estimates are observability data, not provider invoices.
Model pricing, coverage and converted display amounts are **Beta**.

## Calculation and precedence

For ordinary pay-as-you-go observations, reported costs win, including a reported zero. For an observation without
a reported amount, pricing requires an exact observed provider/model identity.
Estimated-price precedence is:

1. Space manual prices.
2. Explicit `AIVISION_MODEL_PRICES` deployment entries.
3. User-confirmed model aliases in the same billing provider.
4. Exact models.dev provider/model prices.
5. User-selected reference prices.

Rules with the same precedence use the newest applicable explicit effective
timestamp. Ambiguous identical timestamps remain unknown. Future rules do not
replace earlier applicable prices. Fuzzy candidates are suggestions only; they
are never selected automatically.

Legacy text-token rules use decimal USD per million tokens. Rich Space tariffs preserve the original currency and an explicit, versioned USD conversion. Canonical input includes cache reads
and writes, and output includes reasoning tokens. Cache reads, cache writes,
and reasoning use a separate rate (including an explicit zero) only when both
the rate and the token count are available. Measured optional tokens are
removed from the base-rate calculation. If a measured bucket has no rate,
the full call cost remains unknown and the priced usage, when present,
contributes to the known subtotal. Legacy text-token rules still price the
observed input or output when a breakdown is missing. Supplier tariffs require
the quantities for every separately priced bucket. Usage preserves the
difference between an unreported quantity and an explicit zero.
Missing required base rates or inclusive counts, overlapping buckets, and
unsupported legacy/catalog tariff conditions preserve a null cost with a reason.

The complete total remains unknown if any included billable call has unknown
cost. A separate known subtotal can be displayed for non-overlapping calls.
Reference costs are part of that subtotal and are also identified separately;
do not add them a second time. Nested generation calls with ambiguous ownership
disable additive totals and subtotals, even if every call reports a measurement.

## Supplier tariffs for multiple modalities

Space administrators can import up to 500 price rules at once from **Model
Pricing → Price rules → Import price rules**. Upload or paste JSON or YAML
(maximum 1 MiB), validate and review the preview, then import. Validation and
committing use the same server-side rules. The import is atomic. Existing
effective-dated rules with the same identity are rejected. Use plain YAML
without explicit tags, anchors or aliases. Both formats reject duplicate
keys and credential fields. Existing manual text-token rules still accept
their original `rates` format.

For an API import, send `format`, `document` and `preview: true` to
`POST /rules/import`. If any rule is an alias or reference, copy its returned
`catalogSnapshot` into the top level of the request with `preview: false`.
All catalog rows share one snapshot. A document may instead pin each catalog
row explicitly. A missing or stale pin rejects the whole batch, including
manual rows. Preview again to review changed prices before saving.

A rich manual rule supplies `tariff` instead of `rates`. It matches the exact
observed `gen_ai.provider.name` and `gen_ai.request.model`. The source
currency, quote, settlement discount, and frozen USD conversion factor remain
in the saved rule. The conversion factor is USD per one unit of the source
currency. This is a tariff input, separate from display-only FX snapshots.
For USD, use one or omit the conversion. For other currencies, supply the
conversion explicitly. Amounts and rates are decimal values; quote them as
strings in configuration to keep their precision.

The following synthetic example configures a supplier-wide 20% discount and
an image tariff. It also configures a different supplier for the same model.
Defaults apply to rich tariffs in the import document. A model-specific
tariff value takes precedence. The importer validates every supplier default,
including unused ones. A discount can stand alone. A conversion requires
its currency. Overriding the currency discards the inherited conversion,
so a switch to another non-USD currency requires its own rate.

```yaml
supplierDefaults:
  example-supplier-a:
    currency: CNY
    usdPerCurrencyUnit: "0.125"
    discount: "0.8"
rules:
  - provider: example-supplier-a
    model: illustration-v1
    kind: manual
    effectiveFrom: "2026-01-01T00:00:00Z"
    tariff:
      rates:
        images: {price: "1.25", per: "1"}
      overrides:
        - when:
            dimensions: {resolution: "2048x2048"}
          rates:
            images: {price: "2", per: "1"}
  - provider: example-supplier-b
    model: illustration-v1
    kind: manual
    effectiveFrom: "2026-01-01T00:00:00Z"
    tariff:
      currency: USD
      discount: "0.9"
      rates:
        images: {price: "0.20", per: "1"}
```

Each meter specifies its price and the measured quantity covered by that price.
Text rates default to one million tokens, including `embeddingTokens`. Other
meters default to one unit. A rule can combine independent meters in a call.
The supported meters are:

| Meter | Measurement |
| --- | --- |
| `input`, `output` | Inclusive text-token usage, with separately measured cache and reasoning buckets removed |
| `cacheReadInput`, `cacheWriteInput`, `reasoning` | The individual token bucket |
| `images` | Number of generated images |
| `videoSeconds` | Generated or billed video duration in seconds |
| `audioSeconds` | Billed audio duration in seconds, including speech synthesis or recognition |
| `characters` | Billed characters, for example for speech synthesis |
| `embeddingTokens` | Billed embedding tokens |
| `requests` | Number of billed API requests |

Overrides replace selected base rates in declaration order. Each override
can require an exclusive `aboveInputTokens` threshold, exact `dimensions`
(e.g. resolution, quality, provider service tier), or a local-time `window`.
Conditions within an override are combined with AND. For time-of-use prices,
specify the IANA `timezone`, weekdays 0 (Monday) to 6 (Sunday), and inclusive
`startMinute` / exclusive `endMinute` in the range 0–1440. Split a window that
crosses midnight into two entries. Use the off-peak price as the base and
override peak windows. The example below applies an independent context tier
and peak window to base token rates.

```json
{
  "currency": "CNY",
  "usdPerCurrencyUnit": "0.125",
  "discount": "0.65",
  "rates": {
    "input": {"price": "2"},
    "output": {"price": "8"},
    "cacheReadInput": {"price": "0.04"}
  },
  "overrides": [
    {
      "when": {"aboveInputTokens": 272000},
      "rates": {"input": {"price": "4"}, "output": {"price": "12"}}
    },
    {
      "when": {
        "window": {
          "timezone": "Asia/Shanghai",
          "weekdays": [0, 1, 2, 3, 4],
          "startMinute": 540,
          "endMinute": 720
        }
      },
      "rates": {"output": {"price": "16"}}
    }
  ]
}
```

### Report usage from an integration

Set `gen_ai.provider.name` to the actual billed supplier selected for this
call, and `gen_ai.request.model` to its configured model ID. Each actual
supplier attempt should have its own model-call Span. Supported operation
names include `image_generation`, `video_generation`, `audio_generation`,
`speech_synthesis`, `speech_recognition` and `model_request` in addition to the
existing text and embedding operations. Use `aivision.billing.mode=pay_as_you_go`
when the call is billed individually. An operation name alone cannot establish
per-call billing. Calls with the new JSON billing fields also require a billing
mode, even when an SDK labels the call as a generation. Subscription amounts
remain separate from attributable spend.

With the Langfuse SDK sending to AI Vision's native endpoint, set observation
metadata `aivisionBillingProvider` and `aivisionBillingMode`. Use
`aivisionBillingUsage`, `aivisionBillingDimensions` and `aivisionBillingCost`
for the corresponding JSON objects below. Direct span attributes take
precedence. The integration must supply the billed quantities or settlement.
The collector does not derive them from model names or attachments.

Report text and cache usage using the existing GenAI semantic attributes.
Report other measured meters and pricing dimensions as JSON object strings
on the Span. Example OpenTelemetry attributes:

```json
{
  "gen_ai.provider.name": "example-supplier-a",
  "gen_ai.request.model": "illustration-v1",
  "gen_ai.operation.name": "image_generation",
  "aivision.billing.mode": "pay_as_you_go",
  "aivision.billing.usage": "{\"images\":2}",
  "aivision.billing.dimensions": "{\"resolution\":\"2048x2048\"}"
}
```

Use actual billed quantities, including explicit zero where applicable.
`aivision.billing.usage` must be a JSON object with unique, supported meter
names and finite, non-negative decimal quantities. Malformed or unsupported
usage leaves the estimate unknown (`invalid_metered_usage`), even when
token prices are available. A reported settlement still takes precedence.

When a tariff prices cache reads or writes separately, a missing count also
leaves the ordinary input quantity unknown. The same applies to reasoning
tokens within output. For example, if a call reports 100 input tokens and
two images at USD 1 each but omits a required cache count, only the USD 2
image charge contributes to the known subtotal. An explicit cache count of
zero lets all 100 input tokens use the base rate. Overlapping token counts
leave the call cost unknown.

An override requires its dimensions only when it affects a positive quantity. For example,
a missing image quality does not affect token costs when zero images were billed.
AI Vision does not infer billed duration or image count
from an attachment, and does not assume that a missing request count is one.
For the image example, two 2048x2048 images cost CNY 3.20 after discount or
USD 0.40 at the explicitly configured conversion. These estimates participate
in existing cost coverage and exact-provider inventory grouping.

A positive measured quantity without a price leaves the total unknown.
Independently priced quantities contribute to the known subtotal after discount
and currency conversion, even if another meter lacks a quantity or a required
pricing condition. Only a complete estimate has a native total. An explicit
zero price counts as a priced quantity. When the call reports metered usage
or matches a tariff, SDK input and output charges alone cannot establish
the final amount. AI Vision keeps these amounts in `reportedCost` and checks
them against the estimate. For example, an unmatched USD 2 input charge
leaves the total unknown, while an independent USD 0.25 image estimate
contributes to the known subtotal.

In Langfuse `cost_details`, `input` and `input_cost` both exclude separate
cache charges. Likewise, `output` and `output_cost` exclude separate reasoning
charges. AI Vision compares each supplied component with its estimated charge.
If the SDK reports only the base charge, measured cache or reasoning tokens
can still be priced by the tariff. Standard OpenTelemetry
`gen_ai.usage.input_cost` and `gen_ai.usage.output_cost` include those
sub-buckets and are checked against the corresponding inclusive totals.

Aliases for the same SDK charge must agree numerically. A conflict between
`total` and `total_cost` leaves the call total and subtotal unknown, even
when one value is zero. The original amounts remain in `reportedCost.details`.
A single reported zero is a valid settlement. An independent
`aivision.billing.cost` takes precedence over SDK charges.

When the integration already knows the final settled cost, report it once
on the billed call as `aivision.billing.cost`. For example:

```json
{
  "aivision.billing.mode": "pay_as_you_go",
  "aivision.billing.cost": "{\"currency\":\"CNY\",\"total\":\"3.20\",\"usdPerCurrencyUnit\":\"0.125\"}"
}
```

The explicit reported amount takes precedence over a tariff estimate and
legacy cost attributes. Invalid monetary evidence remains unknown. Subscription
classification still applies. The original currency and amount are returned on
the observation as `nativeCurrency` and `nativeTotal`; canonical aggregates
remain in USD to avoid summing unlike currencies. The separate display
currency option remains available.

No database migration is required. Rich rules are stored in the existing
Space-owned versioned rates JSON field. Older backends do not evaluate rich
tariffs, so these rules require an updated backend before use.

## Catalog and history

The public models.dev catalog is shared across Spaces. Space rules are private
to their Space and do not contain model connection credentials. Members may
view pricing; Space administrators may create/delete rules and synchronize
the shared catalog. A catalog synchronization can affect default estimates in
all Spaces and is labeled accordingly in the UI.
Successful catalog synchronization invalidates derived pricing caches across
Spaces in the same browser. Space rule changes invalidate only their own Space.

Catalog imports validate all entries before publishing a new durable snapshot.
The backend ships a [bundled models.dev snapshot](../../aivision-py-be/apps/core/data/models-dev-NOTICE.txt).
An empty deployment can use it offline. For online updates, Space administrators
can select **Model Pricing → Pricing and currency settings → Public price
catalog → Sync public catalog**. The default tries the public JSON API first,
then the fixed `anomalyco/models.dev` GitHub source archive. Use **Advanced
settings → Sync source → models.dev API** to update from the API alone. If a
sync fails, the previous successful snapshot stays active. Fetches use bounded body
sizes/timeouts and reject redirects. No telemetry, prompts, API keys, or Space
rules are sent to either source.

Repository synchronization parses static `models/**/*.toml` and
`providers/*/models/**/*.toml`, resolving the upstream base-model inheritance
and provider overrides. It never installs dependencies or executes upstream
code. Archive member counts, expanded size and per-file sizes are bounded;
unsafe paths/links and malformed references fail the import atomically.
Upstream-authored model symlinks resolve only to verified model files inside
the repository data tree, with bounded depth and cycle/escape checks; tar
members are never extracted onto the filesystem.
The root repository `models.json` is a separate OpenRouter-shaped snapshot,
not the generated provider pricing API, and is not used for this import.
The adapter follows the v2 source tree: it includes v2-only model files and
omits legacy `v1_alias` provider definitions that have no model files of their
own. Repository and generated v1 API record counts may therefore differ.

Each snapshot records its content version, source and retrieval time. Repository
archives retain the exact Git commit from the archive metadata; an optional
requested commit must match it. Local directories and offline JSON files retain
a content digest and do not expose local filesystem paths in the API. Source
provenance participates in snapshot identity, including when two commits happen
to contain the same model prices. Retrieval time
does not prove when a provider price became effective. Automatic catalog costs
therefore carry `valuationBasis=current_catalog`: they value usage with the
selected catalog snapshot, including usage older than the snapshot. They must
not be described as historical provider charges.

Manual rules require an explicit timezone-aware effective timestamp. Confirmed
alias/reference rules freeze the selected catalog rates and snapshot; later
catalog synchronization does not silently replace those rates. Enter a new rule
to introduce a new effective price version. Deleting a rule removes that rule
from derived calculations and may expose another applicable rule or catalog
price. Original reported telemetry is never rewritten.

The models.dev v1 `api.json` projection contains token prices but can omit
conditions present in upstream provider definitions, such as multiple cache
write TTLs or service-tier/region multipliers. Its prices are standard token
estimates. Explicit unsupported conditions in imported data remain unsupported;
they must not be flattened into a supposedly complete price. Audio/video/image
units and provider bill reconciliation remain outside this phase. Subscription
handling and display currency conversion follow the explicit contracts below.

Repository data retains the richer v2 prices. Unconditional text-token prices,
scalar cache read/write rates and separate reasoning prices are supported.
Non-token units, multiple cache-write TTL rates, context overrides, multipliers
and mode-specific prices remain explicitly unsupported. Normalized eligibility
participates in snapshot identity, so parser improvements cannot accidentally
reuse an older interpretation of the same upstream commit. Importing
a larger directory therefore does not imply that every model is automatically
calculable; manual prices and confirmed references can fill supported gaps.

## Management and API

Open **Integrations → Model pricing**. The default **Cost overview** shows known
costs, separate subscription equivalents and a model worklist for the selected
period. Models needing attention appear first; missing prices, missing evidence
and subscriptions remain distinct. Narrow screens use a vertical worklist so
model identity and its action stay visible together.

Choose a model's action to search and explicitly confirm a price, or configure
manual rates or a subscription. **Price rules** holds existing overrides and
their effective dates. **Prices and exchange rates** holds occasional catalog
and FX maintenance; source/version details are collapsed by default.

The observed inventory uses a bounded complete native telemetry window and
reports why calls cannot be priced. Missing required usage cannot be repaired by
selecting a price. Refreshing a relative period advances its end to the current
time; a custom period keeps both explicit boundaries.

Inventory reuses the native metrics snapshot: canonical per-observation model,
usage, pricing and ancestry facts are read without fetching each Trace's full
messages. Dirty or boundary-crossing Traces retain the snapshot's verified raw
recovery; older data planes can use the existing bounded legacy fallback.
Across Space, product, and Agent scopes, inventory opts into symmetric
cross-window ownership context (`X-AIVision-Pricing-Context: 1`) so
boundary-crossing Traces carry allowlisted out-of-window spans from the same
snapshot for parent/child overlap detection without altering call counts,
totals, or non-pricing callers. When an older data plane or a pagination or
legacy fallback omits pricing context, clean projected Traces remain additive
while affected unverified raw or residual Traces withhold subtotals and report
`window_boundary_ownership_unverified` in `costCoverage.ownershipReason`.
The reader validates compact cost evidence and checks its per-Trace coverage
against the canonical summary. Incomplete, malformed, or inconsistent snapshots
return a structured error.

For a single Agent, supporting data planes exclude Traces proven to belong to
another Agent before applying payload limits. In one database snapshot the
reader combines per-model billing totals from whole, current Traces with
individual spans from Traces that lack eligible pricing facts. Each Trace
retains its parent/child overlap decision across midnight. When residual amounts
exceed the precision of the stored totals, the reader recomputes the inventory
from individual observations for the same Agent and time window.
After a capacity error on an older data plane, a one-Trace page checks the
total. For 2–200 Traces a second, independently complete page supplies the
entire inventory. A larger window retains the capacity error.

Inventory returns structured errors for capacity (HTTP 413, `3036`) and concurrency
(HTTP 429, `3037`) limits, upstream HTTP/connection failures (HTTP 502, `3035`), and
transport timeouts including response-body reads (HTTP 504, `3035`). Invalid
or excessively nested successful upstream JSON returns
`3035`; upstream URLs, credentials and database error bodies are not exposed.
Both cost views retry a busy inventory once after `Retry-After` (up to 30
seconds, default one second). Leaving the query cancels the pending retry.

Saving or deleting a price rule also invalidates this Space's cached Trace,
Session and framework cost queries. An already viewed historical Trace can be
re-estimated from its original usage when the rule's effective date covers that
call; no model rerun or telemetry rewrite is needed. Missing required usage
remains unknown for pricing, and reported costs keep their normal precedence.

Before deleting a Space rule, administrators can preview its effect with
`GET /rules/{uuid}/delete-preview` over an explicit time window (up to 31 days)
and optional `agent_uuid` filter. The preview reads one verified raw native
snapshot (with cross-window ownership context `X-AIVision-Pricing-Context: 1`)
and reprices every in-window billable call twice against the same frozen price
book—with and without the target rule—without modifying database or telemetry
state. Affected calls are partitioned mutually exclusively into fallback
repricing, newly unpriced calls (with reasons), newly priced calls, and other
resolution changes; authoritative reported charges remain unaffected. Cost
deltas are computed strictly over paired calls that have complete USD totals on
both sides, and are withheld whenever nested ownership is ambiguous or
unverified (`window_boundary_ownership_unverified`). Spaces without SigNoz
configured or previews scoped to an external non-SigNoz Agent return
`coverage.telemetryEvaluated: false` with `impact: null` rather than reporting
zero affected calls, while mixed Spaces mark `coverage.complete: false` and
list `unsupportedSources`. Each preview returns a signed `previewToken` bound
to the Space, rule UUID, and canonical `pricingConfigVersion`. Passing it in
`X-Pricing-Preview-Token` on `DELETE /rules/{uuid}` validates the live Space
rules and shared catalog under lock and rejects stale previews with HTTP 409
(`PRICING_PREVIEW_STALE`); omitting the header keeps direct deletion
backward-compatible. Capacity (413, `3036`), busy (429, `3037` with
`Retry-After`), malformed snapshot (422, `3035`), upstream (502), and timeout
(504) errors fail closed without returning preview data or a token.

Trace and Session lists, their details, and framework summaries share a compact
cost row showing the amount and calculation coverage. **Details** opens pricing
sources, exchange-rate date and source, and unresolved reasons without expanding
the surrounding layout. Its default view explains the amount in plain language;
**More details** retains the source counters and complete coverage evidence.
Missing usage or unsupported pricing remains visible in the default explanation.
Partial subtotals and currency warnings remain visible. For a pure subscription
scope with a calculable equivalent, the reference amount is the primary result,
with the actual subscription charge explicitly unknown. Mixed billing keeps
the monetary subtotal and subscription equivalent separate. Token shares use
two decimal places; cached-input help explains its selected rate and inclusion
in input usage without double charging.

Native model-call details receive the server's canonical `usage` and
`costCoverage` alongside the original span. Per-call coverage retains ownership
checks from the complete trace; the browser never calculates prices from raw
attributes. For an oversized trace, the native detail reader uses the scoped
outline and span count to verify the ancestry of an individually loaded call.
If the outline omits billing evidence, the drawer can verify up to 24 calls
in a single batch, prioritizing explicit pay-as-you-go calls. A legacy call
whose billing evidence cannot be verified keeps its token counts but leaves
the overall cost unknown. This limit applies to the drawer's outline, not
to the inventory computed from complete observations.
External Langfuse views retain source-provided USD amounts, display
them in the selected currency with exchange-rate evidence, and preserve explicit
zero. Catalog price supplementation applies to native records only.

Native Span filters support an independent monetary lower bound. The condition
stores decimal `amount`, explicit `currency` (USD/CNY/JPY), and `metric` (`cost`
or `listPriceEquivalent`) under optional `minCost`; old saved combinations remain
valid. Only additive, server-projected single-call evidence can match. Unknown
amounts, ambiguous ownership and raw SDK attributes cannot substitute for that
evidence; an explicit zero matches a zero threshold. Ordinary monetary amounts
and subscription references are never selected or added together implicitly.

Comparison converts canonical USD evidence with decimal arithmetic and compares
unrounded values. The saved condition retains its currency when display language
changes; a missing CNY/JPY rate cannot reinterpret it as USD. The filter keeps its
FX warning visible while collapsed. Chain, Graph and Timeline share the matched
IDs and preserve ancestors as context; Graph semantics are projected from the
complete trace before hiding branches. This is a filter within the current native
Trace, not an account-wide budget, alert or an external Langfuse filter.

## Subscriptions and Coding Plans

A monthly Coding Plan fee is not a per-token price. Providers may meter requests,
tokens, rolling windows or shared account quotas. A generic SDK `cost` field may
represent the list-price value of usage rather than an actual payment. AI Vision
does not infer the billing mode from a model name or protocol-compatible provider.

Administrators can create an effective `kind=subscription` rule for an exact
observed provider/model in a Space. This is a broad default for **all matching
calls**, not a connection-specific account setting. It takes precedence over
token-price rules until deactivated. When paid API accounts and subscriptions
share that identity, collectors should supply the explicit per-call attribute
`aivision.billing.mode=subscription|pay_as_you_go`; that evidence overrides the
Space default. Missing or invalid effective-time evidence stays unknown.

The OTLP gateway can recognize the dedicated Baidu Qianfan Token Plan and GLM
Coding Plan endpoints from request attributes on a model span. For shared
endpoints, proxies, and other providers, set the billing mode on the connection
and report it on each model call. The gateway preserves an explicit mode.
Langfuse clients can supply the mode and provider as [model connection
metadata](../../agent-plugins/langfuse/README.md#订阅与按量账户).
Codex clients with a fixed billing connection can declare the mode in their
[launch environment](../../agent-plugins/codex/cdxhooks/config.md#turn-导出与补偿).

Subscription calls preserve token usage but leave canonical `cost.total`,
`input` and `output` null with `reason=subscription_billing`. Existing reported
monetary telemetry is retained under `cost.reportedCost`; even a reported zero
is not silently interpreted as an attributable subscription charge.

AI Vision automatically estimates subscription usage with the model publisher's
base text-token price from the current models.dev snapshot. It uses the resolved
response model when available and matches exact model identities and catalog
aliases. The estimate carries the publisher, model and snapshot in
`cost.listPriceEquivalent` with `pricingSource=official_catalog`.

Publisher rate cards fill specific catalog gaps for subscription comparisons.
DeepSeek confirmed that V4.1 Flash and its 1017 upgrade have the same prices,
so an exact V4.1 Flash identity can use the 1017 publisher tariff. The retired
V4 Flash 0731 uses the last published DeepSeek base rate as a historical
comparison, with the source and original tariff period in `publisherTariff`.
It does not use the current price for the recycled `deepseek-v4-flash` API name.
See the [DeepSeek changelog](https://api-docs.deepseek.com/updates/) and
[archived rate card](https://api-docs.deepseek.com/img/v4_260813_price_en.png).

For the two ERNIE models, the [Baidu China online inference tariff](https://cloud.baidu.com/doc/qianfan/s/wmh4sv6ya)
supplies CNY prices. The Light model uses its flat rate and the Flash Preview
uses its published undiscounted off-peak rate. The saved ECB snapshot converts
these rates to the USD comparison base so they can be added to other estimates.
The amount's evidence retains the original currency, rates, source, and FX
snapshot. Without that FX snapshot the CNY-based estimate stays unknown.
These supplements apply only to subscription estimates, with provenance
`official_publisher` for current cards and `archived_publisher` for retired ones.

The estimate uses published base rates, excluding time, context, service tier,
and tool surcharges. The same optional rate rules apply to cache and reasoning
breakdowns. Missing measurements stay unknown in usage. An
unresolvable model, unsupported base tariff, or missing required usage leaves
the estimate unknown. Legacy
`estimateListPrice` rule inputs and `aivision.billing.estimate_list_price` span
attributes are accepted for compatibility. The estimate is automatic.

`costCoverage.subscriptionCalls` is a subset of unknown monetary calls.
`listPriceEquivalentCalls` counts only fully priced subscription estimates.
Priced usage from an incomplete estimate can still contribute to the
subscription subtotal, and the call stays in the estimate's unknown reasons.
`listPriceEquivalentSubtotal` is separate from both `knownSubtotal` and
`referenceSubtotal`, and must never be added to them. This lets a user assess
the approximate pay-as-you-go scale of a subscription month without claiming
that amount was charged. Ambiguous nested generations still prohibit additive
subtotals. No subscription invoice, monthly fee allocation, savings figure or
remaining provider quota is inferred. Those require an account/period ledger
and billing evidence beyond model and token usage.

Successful estimates retain their source in
`costCoverage.listPriceEquivalentSources`. When required evidence is missing,
`costCoverage.listPriceEquivalentUnknownReasons` counts those failures separately
from `unknownReasons.subscription_billing`. Cost **Details** shows the causes.

### Codex and mixed billing

Codex calls covered by a ChatGPT subscription use the base price of the model
from the official API catalog. The
[official Codex pricing guide](https://learn.chatgpt.com/docs/pricing) distinguishes
included usage, additional credits, and API-key billing. Token usage alone does
not establish which balance paid for a call or turn credits into a USD payment.

An explicit per-call `aivision.billing.mode=pay_as_you_go` overrides a matching
Space subscription rule. That call follows ordinary reported/estimated cost
precedence; subscription calls retain their separate equivalents. Without
per-call billing evidence, AI Vision does not infer that a subscription ran out
or automatically switched to paid API usage.

For pay-as-you-go calls with unsupported catalog tariffs, administrators can
enter supported scalar rates from the [official API price list](https://developers.openai.com/api/docs/pricing)
for a chosen scenario. Cached input is included in total input, and reasoning
is included in output. Each Token contributes to the estimate once.

## Display currencies

Canonical rates and costs remain decimal USD. Chinese, English and Japanese
interfaces default to CNY, USD and JPY respectively, with a user-selectable
display currency. Converted estimates are reference amounts in that currency,
not the provider's settlement currency or an exchange transaction.

Administrators explicitly synchronize the fixed official
[ECB daily reference rates](https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml).
USD cross rates derive from the published EUR quotes using Decimal. Immutable
snapshots retain their rate date, source quotes, content identity and fetch time.
Conversion metadata remains separate from canonical pricing evidence. The UI
shows the rate date and source; missing rates visibly fall back to USD, stale
rates are marked, and a failed refresh retains the last successful snapshot.
Ordinary telemetry reads never fetch external rates. Sub-cent positive amounts
must remain distinguishable from explicit zero.
See [display currency operations](model-pricing-currency.md) for source validation,
refresh behavior and the API contract.

The authenticated API base is
`/api/v1/spaces/{space_id}/model-pricing`. Responses use the standard
`{code, message, data}` envelope; mutating browser requests require CSRF.

| Method and suffix | Behavior |
| --- | --- |
| `GET` base | Catalog status, active Space rules, server-resolved group history (`historyAt`, `ruleHistory`; optional `at`), and management capability |
| `GET /catalog` | Search provider/model candidates; reference search must be explicit |
| `POST /sync` | Refresh shared catalog; optional `source=auto\|api\|repository` and repository `revision`; administrator only |
| `POST /rules` | Create an immutable effective rule version; administrator only |
| `POST /rules/import` | Atomic administrator-only import or preview, with `{format, document, preview}` |
| `GET /rules/{uuid}/delete-preview` | Read-only administrator preview of affected native calls, coverage shifts, paired USD cost delta, and signed `previewToken` for explicit `from`/`to` bounds (up to 31 days) and optional `agent_uuid` |
| `DELETE /rules/{uuid}` | Deactivate a rule within this Space; administrator only; optional `X-Pricing-Preview-Token` rejects stale previews with HTTP 409 (`PRICING_PREVIEW_STALE`) |
| `GET /inventory` | Model-level native cost evidence for explicit `from`/`to` bounds |
| `GET /explain` | Read-only effective rule resolution, saved versions, and half-open `[start, end)` intervals for `(provider, model)` at an optional timestamp and billing mode; Space members (`MODEL_PRICING_READ`) |
| `GET /exchange-rates` | Current dated public FX snapshot and refresh capability; Space members |
| `POST /exchange-rates/sync` | Explicit bounded ECB refresh, no body options; administrator only |

Native usage responses add `costCoverage` with call counts by pricing source,
unknown reasons, additive known/reference subtotals, and a currency. Existing
`cost.source=reported|estimated` and nullable `cost.total` remain compatible.
When an incomplete call contributes to the known subtotal, `partialCostSources`
records the source of that priced portion. The call remains outside the counts
of fully priced calls.
Consumers must not infer monetary completeness from model-name matches or
reconstruct totals from the spans loaded in a browser. Catalog/rule versions
participate in derived projection fingerprints to prevent reuse of stale prices.

## Upgrade and verification boundaries

Apply backend migrations `0030_model_pricing`, `0031_model_pricing_source`,
`0032_model_pricing_subscription` and `0033_model_exchange_rates`
before serving the pricing endpoints.
Packaged backend startup imports the bundled catalog in a background process
when the migrated database has no active snapshot. The API starts independently.
Existing snapshots, including offline imports, take precedence on subsequent
starts and upgrades. The catalog settings show the source and the content
version. Telemetry queries use the saved snapshot. Retain
`AIVISION_MODEL_PRICES` for existing explicitly configured prices.

From `ai-vision/aivision-py-be/`, synchronize on demand with
`uv run python manage.py sync_model_pricing`. For custom or development server
launchers, run `uv run python manage.py sync_model_pricing --bundled --if-missing` to
initialize the catalog once. To select the repository directly,
use `uv run python manage.py sync_model_pricing --source repository`; add
`--revision <40-character-commit-sha>` for a pinned archive. API-only mode is
`--source api`.

For offline updates, download the public catalog on a connected machine and
transfer `api.json` to the backend host. If the backend runs in a container,
copy or mount the file into the backend container before importing it.

```sh
curl --fail --location https://models.dev/api.json --output api.json
# On the backend host, from ai-vision/aivision-py-be/
uv run python manage.py sync_model_pricing --file /path/to/api.json
```

In the source backend image, run `python manage.py sync_model_pricing --file
/path/to/api.json` from `/app`. In the native image, run the same command using
`./manage` instead of `python manage.py`. The importer validates the file before
activating it as the shared snapshot. Refresh the pricing page to see the new
catalog. A local models.dev checkout can also be imported with
`uv run python manage.py sync_model_pricing --repository /path/to/models.dev`.
These offline inputs are mutually exclusive and cannot be combined with network
source/revision options. Every path validates the complete catalog before
replacing the active snapshot. Offline data has the same historical-valuation
limits; local content hashes do not establish an official upstream revision.

Run `uv run python manage.py sync_model_exchange_rates` to refresh the public FX
snapshot explicitly. It does not refresh model prices or change canonical USD
costs.

This pricing path covers canonical native Trace, Session, and framework metrics.
External Langfuse-backed costs continue to come from that source; the catalog
does not replace its provider-side cost configuration. Inventory failures or
incomplete scans must be visible instead of returning an empty success result.

For source verification, use the focused model-pricing API/semantics tests,
existing native trace/session projection regressions, frontend pricing tests,
and the pricing Playwright flow. Catalog/telemetry fixtures verify application
behavior; they do not establish live models.dev availability or vendor billing
accuracy.
