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

Register LoongSuite as a distinct project type (`agent_product=loongsuite`). The guide should list and create only LoongSuite projects. Show the LoongSuite name and logo on the project card and open its guide with the selected project UUID when editing. A shared framework dashboard must preserve the product and UUID in every query.

Keep Langfuse and NeMo Relay projects, UUIDs and historical traces unchanged, including projects previously used with a different exporter. Never infer a project type from its name. To switch, create a LoongSuite project, stop the previous exporter, then start the replacement with the new UUID. Verify the first trace in the new project. To roll back, stop the replacement before restoring the original configuration.

### Export and routing contract

Use the [public ingestion handler](../../ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py) ([reference revision](https://github.com/antgroup/ai-vision/blob/a266b12f50397d57ab603de8f854eaa81a45d653/ai-vision/aivision-py-be/apps/core/views/langfuse_ingest.py#L992-L1005)). Share the OTLP transport and routing tests with Pilot, not its app-specific headers or event endpoint.

| Concern | Proposed contract |
| --- | --- |
| Transport | POST binary protobuf (`application/x-protobuf`) over HTTPS with identity or gzip encoding. No OTLP JSON or gRPC. Set `OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` or the equivalent trace-specific setting. |
| Target | Set `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT=https://<host>/api/public/otel/v1/traces`. If an SDK appends `/v1/traces`, supply only the base `https://<host>/api/public/otel`. Verify the final path exactly once. |
| Authentication | Send `Authorization: Basic <base64(AgentUUID:SpaceKey)>`. The active SpaceKey authorizes access to a space, **not** just one project. The UUID selects an active project within that space. A service name cannot override the destination. |
| Header encoding | Use a literal space and preserve Base64 padding on the wire. For exporters that URL-decode header values, encode the space as `%20` and padding as `%3D`; use literal values for exporters that do not decode. Test each SDK with dummy credentials. Never log the header. |
| Product | Provision a separate SigNoz DataSource with `agent_product_filter=loongsuite`. Derive `ant.agent.product` from the selected project's configured filter, not a UI alias or client override. Reject unresolved mappings rather than falling back to another product. |

The public endpoint forwards authorized traffic to `antcollector`. Internal Bearer tokens and collector ports are not client configuration. A project-only write grant would require a separate authorization decision.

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

**Attribute ownership.** Prefer upstream `gen_ai.*` conventions. Keep authentication and routing in ingestion. If released exporters disagree on field names, map documented aliases once in the shared trace reader used by consumers, with versioned fixtures. Preserve raw attributes and unknown values. Do not use framework-specific guesses in Django or count two siblings as duplicates merely because their token counts match.

## Validation and implementation scope

First, coordinate one shared OTLP contract and end-to-end test with Pilot. Prioritize Python LangChain, LangGraph and Deep Agents, plus Go Eino. Then evaluate other frameworks and languages independently. For each candidate pin one released runtime, framework, instrumentation and exporter combination and record the AI Vision revision. On upgrade, retest the proposed combination and the previous recommended baseline. Keep source-only packages experimental. Withdraw a recommendation if the baseline no longer passes.

### Acceptance criteria for each recommendation

1. **Routing.** Follow the guide from a clean environment. Find the task by trace ID in the selected project and not in a second project. A disabled key or a key from another space must fail without writing data. Check the wire format, product filter and actual destination. Verify that the standalone Go example sends traces only.
2. **Trace fidelity.** Run a real model and tool task, a failing tool and a cancelled stream. Check parentage, status, duration and partial usage. Test a custom model that reports usage explicitly if its SDK does not emit a generation span. Record limitations; mock responses alone cannot establish model coverage.
3. **Accounting.** Compare source usage with trace detail, list and dashboard. Count model calls once, not parent summaries or repeated deliveries of the same span. Test native tracing alongside plugins, repeated identical calls with distinct IDs, multiple turns and cache hits. Do not add cached tokens again when included in input. Keep zero distinct from unknown and label partial totals.
4. **Privacy and continuity.** Inspect outbound payloads with synthetic content before and after opt-in and after disabling it. Check the trace view and AgentLens with content off. Verify that the card works without a Langfuse catalog entry. With all three integrations enabled, check each picker, edit link and dashboard. Switching and rollback must not change the original project's type or history.

### Capacity gate for wider rollout

Django workers must decode, rewrite and serialize batches and wait for downstream HTTP requests. Start with bounded batch sizes and traffic. Before expanding, publish the target requests and spans per second, payload sizes, compression mix, worker count and timeout budget. Measure login and trace-query latency without ingestion on the same deployment.

Sustain the target mixed framework and Pilot traffic for 30 minutes. For login and trace queries separately, require p95 latency no more than 20% above baseline and errors below 1%. Inject downstream 503s for 60 seconds and test timeouts while maintaining traffic. Preserve those limits, surface failed exports, bound retries and verify recovery without double counting. Record worker saturation and queue depth. If the gate fails, pause expansion and isolate ingestion or move adaptation and authorization caching to `antcollector` with equivalent revocation and routing checks.

## Open questions and related records

- Which released Java and Node.js packages can meet the direct-export and privacy criteria without a bridge?
- What traffic envelope should the first production deployment support alongside Pilot?
- Track the proposal in [#228](https://github.com/antgroup/ai-vision/issues/228) and coordinate shared transport changes with [#243](https://github.com/antgroup/ai-vision/pull/243). Record the decision separately under [RFC 0003](0003-rfc-and-adr-process.md).
