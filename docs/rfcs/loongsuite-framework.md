---
rfc: null
title: "Connect custom agents to AI Vision with LoongSuite"
kind: feature
status: draft
implementation_status: in_progress
created: "2026-12-08"
decision_record: null
---

# RFC: Connect custom agents to AI Vision with LoongSuite

## Problem and goals

Developers building an agent usually know their framework, not which exporter to choose. They need to know where a task will appear, what data leaves the application, and whether the trace will connect model calls to tools. A list of upstream packages alone cannot answer those questions.

This RFC proposes a guided path from a custom agent to its first trace in a selected AI Vision project. Recommend LoongSuite only for combinations that meet the acceptance criteria below. Keep the Langfuse SDK and NeMo Relay available independently.

### Non-goals

Do not grant new write permissions, migrate historical traces or install instrumentation automatically. Collection from existing applications belongs to the [Pilot proposal](loongsuite-pilot.md). This proposal does not require a generic OTLP card or promise parity with native application plugins.

## Proposal

### Entry point and project selection

Add **Connect with LoongSuite** alongside the Langfuse SDK and NeMo Relay cards. Let the developer choose a language and framework, select or create a project, configure the exporter, run a task and open its trace. Show the target space and project before copying configuration. If detection times out, distinguish an export failure from an empty project where possible.

Register LoongSuite as a distinct project type (`agent_product=loongsuite`, `AgentTypeConfig.runtime_type=loongsuite`) using the existing `observability_sdk` integration kind. Map the `loongsuite` runtime to the shared `FrameworkDashboard` in the UI and `FrameworkProjector` in AgentLens. Dashboard queries must preserve the product and project UUID.

The guide should list and create only LoongSuite projects. Show the LoongSuite name and logo on the project card and open its guide with the selected project UUID when editing. In the header and project pickers, display each project's name and identify it by UUID, not by the shared product name.

Keep Langfuse and NeMo Relay projects, UUIDs and historical traces unchanged, including projects previously used with a different exporter. Never infer a project type from its name. To switch, create a LoongSuite project, stop the previous exporter, then start the replacement with the new UUID. Verify the first trace in the new project. To roll back, stop the replacement before restoring the original configuration.

### Export and routing contract

Use the [public ingestion handler](https://github.com/antgroup/ai-vision/blob/05af106fbb8b9816b985652bc73cb2666bb455dc/ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py#L1176-L1309) (verified against `develop` at `05af106f`). Share the OTLP transport and routing tests with Pilot, not its app-specific headers or event endpoint.

| Concern | Proposed contract |
| --- | --- |
| Transport | POST binary protobuf (`application/x-protobuf`) over HTTPS with identity or gzip encoding. No OTLP JSON or gRPC. Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` or the equivalent trace-specific setting. |
| Target | Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://<host>/api/public/otel/v1/traces`. If an SDK appends `/v1/traces`, supply only the base `https://<host>/api/public/otel`. Verify the final path exactly once. |
| Request size | The public Nginx location allows an encoded body up to 64 MiB (`client_max_body_size 64m`). The handler requires a decimal `Content-Length` within `AIVISION_OTLP_MEDIA_REQUEST_MAX_BYTES` (default 64 MiB), otherwise it returns 413. A gzip request whose encoded body passes this check but whose decompressed payload exceeds the same setting returns 400. For `Transfer-Encoding: chunked`, verify that the bounded WSGI adapter handles the exact `chunked` encoding and supplies the length before the handler runs. |
| Authentication | Send `Authorization: Basic <base64(AgentUUID:SpaceKey)>`. Invalid, disabled or revoked keys return HTTP 401. |
| Write scope | The onboarding guide issues a `SpaceKey` bound to one project via `onboarding_agent`. A manually created space-level key can write to any active project in its space. With a valid key, an absent, inactive or out-of-scope project returns HTTP 404. A service name cannot override the destination. |
| Pilot separation | Do not mix `Authorization` with `X-AIVision-Pilot-*` routing headers (400). Reserve `service.namespace=loongsuite-pilot` for Pilot: invalid Pilot batches or project mismatches can return 400 or 403. |
| Header encoding | Use a literal space and preserve Base64 padding on the wire. For exporters that URL-decode header values, encode the space as `%20` and padding as `%3D`; use literal values for exporters that do not decode. Test each SDK with dummy credentials. Never log the header. |
| Product | Provision a separate SigNoz DataSource with `agent_product_filter=loongsuite`. Derive `ant.agent.product` from the selected project's configured filter, not a UI alias or client override. An unresolved filter returns a persistent HTTP 503 without `Retry-After` rather than falling back to another product. Exercise bounded exporter retries for this configuration failure in the capacity gate. |

The public endpoint enforces the existing write scopes before forwarding traffic to `antcollector`. This proposal adds no new roles or permissions. Internal Bearer tokens and collector ports are not client configuration.

### Framework coverage

Use the [upstream overview (Chinese)](https://help.aliyun.com/zh/cms/cloudmonitor-2-0/overview-of-ai-application-monitoring-access) for discovery, not proof of compatibility. Separate frameworks, Agent SDKs, model SDKs and tool protocols. Include Java in the language selector and its type definition.

| Language | Candidates for evaluation | Question to resolve before recommendation |
| --- | --- | --- |
| [Python](https://github.com/alibaba/loongsuite-python) | LangChain, LangGraph, Deep Agents, AgentScope; OpenAI Agents SDK, Claude Agent SDK, Google ADK | Does the combination capture the agent root, tools and exactly one generation per model invocation? Check graph-based agents with the required graph instrumentation and avoid overlapping native and plugin tracing. |
| [Go](https://github.com/alibaba/loongsuite-go) | Eino, LangChainGo, Google ADK for Go, tRPC-Agent-Go; go-openai and MCP separately | Which compiler, build tool and framework versions work together? For the standalone Eino example, set `OTEL_METRICS_EXPORTER=none` because [v1.15.0 enables metrics by default](https://github.com/alibaba/loongsuite-go/blob/v1.15.0/docs/user/sdk-config.md#L6-L13). Disable unused log export too. |
| [Java](https://github.com/alibaba/loongsuite-java) | AgentScope Java, Spring AI, Spring AI Alibaba, OpenAI and MCP SDKs | Distinguish framework-native export, Java agent instrumentation and manual GenAI Utils spans. A manual example does not establish automatic coverage. |
| [Node.js / TypeScript](https://github.com/alibaba/loongsuite-js) | LangChain, LangGraph, Vercel AI SDK, Claude Agent SDK | Require a released framework package and an export path. Claude Code and OpenClaw application plugins do not establish support for custom agents. |

Classify each combination as `not_verified` by default, `requires_adapter` if a bridge is necessary, `alternative_path` if another integration is preferable, or `verified` after the checks below. Only recommend verified combinations. Link to alternatives instead of offering a command that cannot work.

## Alternatives and tradeoffs

- **Keep two cards.** Lowest maintenance, but developers must translate framework instructions into exporter settings themselves.
- **Add a generic OTLP card.** Useful for teams with working instrumentation, but it cannot explain framework dependencies or conflicting collectors.
- **Add a third card with its own project type (proposed).** Makes ownership, editing and filtering unambiguous. Switching requires a new project, and historical comparisons span two projects.
- **Start with a framework picker.** Makes discovery easier but requires comparing all integrations and changing existing navigation. Revisit if users cannot choose the correct card.

## Impact and compatibility

**Privacy.** Default to metadata only, as in the Pilot proposal. Set `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false` where supported and configure any native SDK controls separately. Do not recommend a setup until its default export excludes prompts, responses, tool arguments and results, including events and error text. Explain these fields before users explicitly opt in for a workload. Document the SDK-specific switch and how to turn it off again. Changing the setting does not remove stored content.

With content off, the trace view and AgentLens should retain timing, hierarchy, status and reported usage. They cannot reconstruct conversations, inspect tool payloads or reliably diagnose answer quality. Do not infer billing mode, decision spans, skills, memory or attachments from generic calls. Direct users who require those capabilities or cancellation-safe streaming to a native integration with documented support, or to explicit application instrumentation.

**Attribute ownership.** Prefer upstream `gen_ai.*` conventions. Keep authentication and routing in ingestion. Django and AgentLens read SigNoz independently. Use shared, versioned fixtures to check documented aliases, operation and span-kind precedence, and token accounting (including cache and reasoning tokens) across Django trace semantics, AgentLens mapping and projection, and the trace UI. Document intentional differences in display labels. Preserve raw attributes and unknown values. Do not use framework-specific guesses in Django or count two siblings as duplicates merely because their token counts match.

## Validation and implementation scope

First, coordinate one shared OTLP contract and end-to-end test with Pilot. Prioritize Python LangChain, LangGraph and Deep Agents, plus Go Eino. Then evaluate other frameworks and languages independently. For each candidate pin one released runtime, framework, instrumentation and exporter combination and record the AI Vision revision. On upgrade, retest the proposed combination and the previous recommended baseline. Keep source-only packages experimental. Withdraw a recommendation if the baseline no longer passes.

### Acceptance criteria for each recommendation

1. **Routing.** Follow the guide from a clean environment. Create two LoongSuite projects in one space. Switch between them in the header and verify that each edit link and dashboard uses the selected UUID. Find the task by trace ID only in the intended project. Verify that the first project's onboarding key cannot write to the second (404), while a manual key for the space can write to both. Check that a valid key from another space returns 404 and an invalid, disabled or revoked key returns 401. Rejected requests must write no data. Check the wire format, product filter and actual destination. Verify that the standalone Go example sends traces only.
2. **Trace fidelity.** Run a real model and tool task, a failing tool and a cancelled stream. Check parentage, status, duration and partial usage. Test a custom model that reports usage explicitly if its SDK does not emit a generation span. Record limitations; mock responses alone cannot establish model coverage.
3. **Accounting.** Compare source usage with trace detail, list and dashboard. Count model calls once, not parent summaries or repeated deliveries of the same span. Test native tracing alongside plugins, repeated identical calls with distinct IDs, multiple turns and cache hits. Do not add cached tokens again when included in input. Keep zero distinct from unknown and label partial totals.
4. **Privacy and continuity.** Inspect outbound payloads with synthetic content before and after opt-in and after disabling it. Check the trace view and AgentLens with content off. Verify that the card works without a Langfuse catalog entry. With all three integrations enabled, check each picker, edit link and dashboard. Switching and rollback must not change the original project's type or history. Verify [native trace deletion](0004-trace-deletion.md) in a LoongSuite project without affecting traces in another project.

### Capacity gate for wider rollout

Django workers must decode, rewrite and serialize batches and wait for downstream HTTP requests. Start with bounded batch sizes and traffic. Before expanding, publish the target requests and spans per second, payload sizes, compression mix, worker count and timeout budget. Measure login and trace-query latency without ingestion on the same deployment.

Sustain the target mixed framework and Pilot traffic for 30 minutes. For login and trace queries separately, require p95 latency no more than 20% above baseline and errors below 1%. Publish each exporter's maximum attempts and elapsed retry time per batch. Maintain traffic and enforce the latency and error limits during both tests:

- **Transient downstream or database failure.** Inject `antcollector` 503s for 60 seconds and test timeouts. Verify that Django forwards a numeric upstream `Retry-After` when supplied and returns 503 with `Retry-After: 1` when database access is temporarily unavailable. Verify that exports resume after recovery without double counting.
- **Persistent configuration failure.** Leave one test project's `agent_product_filter` unresolved beyond the retry budget. Django must return 503 without `Retry-After` and must not forward the batch or fall back to another product. Verify that the exporter stops retrying each batch within both limits and reports the failure. Unaffected projects must continue ingesting. Restore the filter and verify that a new batch reaches only the intended project, exactly once.

Record retry counts, elapsed time, worker saturation and queue depth. If the gate fails, pause expansion and isolate ingestion or move adaptation and authorization caching to `antcollector` with equivalent revocation and routing checks.

## Open questions and related records

- Which released Java and Node.js packages can meet the direct-export and privacy criteria without a bridge?
- What traffic envelope should the first production deployment support alongside Pilot?
- Track the proposal in [#228](https://github.com/antgroup/ai-vision/issues/228) and the initial Python and Go implementation in [#650](https://github.com/antgroup/ai-vision/issues/650). Coordinate shared transport changes with [#243](https://github.com/antgroup/ai-vision/pull/243). Record the decision separately under [RFC 0003](0003-rfc-and-adr-process.md).
