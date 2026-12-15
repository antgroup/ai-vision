---
rfc: null
title: "Connect existing AI coding agents to AI Vision with LoongSuite Pilot"
kind: feature
status: draft
implementation_status: in_progress
created: "2026-12-07"
decision_record: null
---

# RFC: Connect existing AI coding agents to AI Vision with LoongSuite Pilot

**Recommend Pilot for new setups only after verifying the app and runtime together. Keep existing setup options working.** The #219 prototype includes a setup guide and ingestion changes. `in_progress` does not mean that this proposal has been accepted or that every listed app has passed verification.

| What we're connecting | Tracking issue | RFC |
| --- | --- | --- |
| **Existing AI coding agents.** If you already use Claude Code, Codex, WorkBuddy, or a similar app, use **LoongSuite Pilot** to collect traces on the machine where it runs. No changes to your application code are needed. | [#219](https://github.com/antgroup/ai-vision/issues/219) | **This RFC** |
| **Agents you build yourself.** If you build an agent with LangChain, LangGraph, Eino, or another framework, use **LoongSuite's framework instrumentation** to collect traces from the app. | [#228](https://github.com/antgroup/ai-vision/issues/228) | [Custom agent RFC (PR #244)](https://github.com/antgroup/ai-vision/pull/244) |

## 1. Why this is needed

Today, setting up trace collection in AI Vision usually means installing or configuring something different for each agent app. That also means more collection code for AI Vision to maintain. Pilot already collects traces from apps such as WorkBuddy, so we don't need to build those integrations again.

Pilot runs on the agent's machine and sends traces directly to AI Vision using the OpenTelemetry Protocol (OTLP). The prototype also sends HTTP events to supplement those traces. Neither path requires Agent Loop, Alibaba Cloud CloudMonitor, or Langfuse.

**Non-goals:** replacing native plugins, migrating historical traces, or building a separate ingestion service per app.

## 2. How users connect an app

**Keep one card per app in the Agent Market. Don't add a separate Pilot card.** Users can look for the app they already use without knowing what Pilot is.

For example, to connect Claude Code:

1. Go to **Agent Access → Agent Market → Agent App Setup → Claude Code** and open the setup guide.
2. The guide asks **“Where does the agent run?”** Choose macOS, Linux, native Windows (the agent runs as a Windows process), or WSL2 (the agent runs inside a Linux distribution on Windows). Don't infer the answer from the device opening the guide. Recommend **Connect with LoongSuite Pilot** only when the app, version, and runtime environment have been verified together. Keep the existing setup option available.
3. Choose the AI Vision space and project. The guide provides the endpoint, authentication settings, and setup steps. Install or configure Pilot where Claude Code runs, and enable collection only for the selected app. If Pilot is already installed, first check which apps it collects from and where it sends their traces. If it can't be reused safely, don't overwrite the configuration or rerun the installer.
4. Run a task that calls a model and a tool, then find its trace in the selected AI Vision project. The guide explains what to check if no trace shows up and how to stop collection.

**Default means the first option we recommend for a new setup.** It doesn't mean installing a plugin without asking, changing an existing setup, or removing an existing option. Don't recommend Pilot by default where it isn't supported or hasn't been tested. Kimi CLI, for example, keeps its existing setup.

## 3. How Pilot sends traces to AI Vision

The #219 prototype generates two outputs for the same AI Vision origin. Start with OTLP alone. Leave supplemental HTTP events off unless a verified feature needs them, and name that feature in the guide.

| Output | Endpoint | Contract |
| --- | --- | --- |
| `otlpTrace` | `/api/public/otel/v1/traces` | OTLP/HTTP binary protobuf, identity or gzip, not OTLP JSON. Preserve session, turn, model and tool relationships. |
| `http` | `/api/public/pilot/v1/events` | Pilot HTTP events grouped by app. Correlate model, tool and turn evidence with traces; never count the same call or tokens twice. |

**Routing.** Both outputs use `X-AIVision-Pilot-<appId>: Basic <base64(AgentUUID:SpaceKey)>`. Use HTTPS and redact these headers in logs. The generic OTLP path still accepts `Authorization: Basic <base64(AgentUUID:SpaceKey)>`; do not combine it with Pilot route headers. The source app selects a route, not permission to write. Check the key, active project, space, project authorization and catalog `pilot.agent_id` before forwarding. Derive `ant.agent.product` from the project's SigNoz `agent_product_filter`, never a Codex fallback. Require a product mapping before enabling a new app's dashboard.

**Content.** The prototype guide currently preselects content capture where offered. This differs from the proposed default: set `captureMessageContent=false` for both the app and `otlpTrace` before the first run. Without content, users can inspect structure, timings, status and reported usage, but not read omitted messages or use them for AgentLens diagnosis. Explain this before users explicitly opt in. Verify both outputs independently; if HTTP events leak content, disable that output or withhold the recommendation until fixed.

**Capacity.** Django decodes and rewrites traces and can block for up to 30 seconds on a downstream request. Limit initial traffic by rate and request size. Before wider rollout, test both outputs under sustained load, timeouts and downstream 503s while measuring worker saturation and login and trace-query latency. If control-plane targets fail, pause expansion and isolate ingestion or move adaptation and authorization to `antcollector`. Its internal Bearer token is not a client Basic credential.

### Alternatives and tradeoffs

| Proposal | Tradeoff |
| --- | --- |
| **Add Pilot as an option on each applicable app card.** | Users still start with their app. AI Vision can reuse Pilot while keeping the existing options. The guide needs to explain which operating systems, versions, and setup options apply. |
| Keep native plugins only | Retains app-specific features but requires a new integration for each unsupported app. |
| Add a standalone Pilot card | Centralizes instructions but makes users choose a collector before finding their app. |
| Send directly to `antcollector` | Avoids synchronous Django writes but requires a compatible authentication and routing path first. |

## 4. What happens to existing users

- **Check locally.** The browser cannot inspect Pilot's configuration. Run `loongsuite-pilot status` on the agent host and review enabled apps, destinations and content settings in the local configuration before editing it. Never paste credentials into a support ticket.
- **Compare features before switching.** Show verified support for skills, Git context, billing, attachments and privacy controls per method. A past `cdxhooks` turn does not establish that the plugin is still active. Label update notices as plugin-specific and suppress them after a confirmed switch to Pilot. Native Windows plugin support does not establish Pilot support.
- **Existing setups keep working.** Nothing in this change removes existing plugins or other app-specific setup options. It doesn't move or rewrite existing credentials, projects, or traces. Users who keep their current setup don't need to do anything. The Langfuse SDK and NeMo Relay paths for custom agents also stay in place.
- **Reuse Pilot only when it's safe.** If Cursor already sends traces to project A and a user wants to connect Claude Code to project B, don't just add B: Pilot v1.23.0 sends the same converted spans to every configured trace backend. Preserve existing app selections when configuring Windows. Start with one app and one export destination. Reuse an instance only after the isolation checks in §6 pass. Otherwise, leave its settings alone and offer the existing app-specific setup, if available.
- **Avoid collecting the same run twice.** Use one collection method per app and runtime when sending to the same project. Otherwise, users may see duplicate traces or double-counted tokens. When switching, follow the guide to stop the old collector for that app before enabling Pilot. Don't uninstall it automatically or change settings for other apps on the same machine.
- **Give users a way back.** Users can stop Pilot collection for an app and return to its existing setup, if one is available. If a version or platform has a problem, AI Vision can stop recommending Pilot for that combination without disconnecting existing users or other apps.

## 5. Rollout in three phases

| Order | What to deliver |
| --- | --- |
| **1. On macOS and Linux, start with apps both projects already support.** | Claude Code, Codex, OpenCode, OpenClaw, Pi, Hermes Agent, and DeepSeek Harness. Get the shared guide and trace export working first, then test each app and platform combination. Leave Kimi CLI on its existing setup. |
| **2. On macOS and Linux, add the other apps Pilot supports.** | Start with Antigravity, WorkBuddy, and Cursor. Use the general matrix below to select candidates, then verify each OS separately. Reuse the shared guide and endpoints. |
| **3. Ship native Windows and WSL2 support.** | Document and test the two environments separately. Start with WorkBuddy Desktop on native Windows. Test WSL2 by distribution and app. Windows doesn't block the first two phases, and initial coverage doesn't have to match macOS and Linux. |

**Shipping Windows last doesn't mean testing it last.** Some Windows users have already reported setup problems. We can test native Windows with the Pilot team while macOS and Linux work moves ahead. A passing WSL2 test doesn't count as native Windows support, and WSL2 isn't a requirement for users who run their agents directly on Windows.

### Pilot support matrix

Source: [Pilot v1.23.0 support matrix](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/README.md#supported-agents). This is a documentation snapshot, not a test version requirement. Check the matrix against the release selected in §6. These are **upstream capabilities, not AI Vision acceptance results**. The general table does not guarantee support on a particular OS. Log export and opt-in multimodal support do not mean the AI Vision guide enables them.

| Agent | Integration | Trace export | Log export | Token usage | Conversation / tool calls | Multimodal |
| --- | --- | --- | --- | --- | --- | --- |
| Antigravity App / new IDE | Read-only SQLite + transcript | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| Antigravity CLI (`agy`) | Read-only SQLite + transcript | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| Claude Code | Hook | Yes | Yes | Yes | Yes | No |
| CodeBuddy IDE, CN and International (macOS, experimental) | Shared lifecycle hooks + native IDE transcripts | Yes | Yes | When available | Craft text and tools | No |
| Codex | Hook | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| GitHub Copilot CLI | Native plugin + transcript / native OTel | Yes | Yes | Yes (native OTel) | Yes | No |
| Cursor | Hook | Yes | Yes | Yes | Yes | No |
| Cursor CLI | Shared Cursor hook | Yes | Yes | Yes | Yes | No |
| DeepSeek Harness | YAML patch plugin + local JSONL polling | Yes | Yes | Yes | Yes | No |
| Grok Build | Hook + local session logs | Yes | Yes | Yes | Yes | No |
| Hermes Agent | Native directory plugin | Yes | Yes | Yes | Yes | No |
| Kiro CLI | Hook / session polling | Yes | Yes | No | Yes | No |
| MiMo Code | Plugin injection | Yes | Yes | Yes | Yes | No |
| OpenClaw | Plugin injection | Yes | Yes | Yes | Yes | No |
| OpenCode | Plugin injection | Yes | Yes | Yes | Yes | No |
| Pi Coding Agent | Extension injection | Yes | Yes | Yes | Yes | No |
| Qoder | Hook | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| Qoder CN | Hook | Yes | Yes | Yes | Yes | No |
| Qoder for JetBrains | Detection-only | Yes | Yes | Yes | Yes | No |
| Qoder CLI | Hook / session polling | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| Qoder Work | Hook / local data polling | Yes | Yes | Yes | Yes | No |
| Qoder Work CN | Hook / local data polling | Yes | Yes | Yes | Yes | No |
| Qwen Code CLI | Hook | Yes | Yes | Yes | Yes | No |
| Qwen Work CN | Hook / local data polling | Yes | Yes | Yes | Yes | Yes (Opt-in) |
| trae-agent | Native trajectory polling | Yes | Yes | Yes | Yes | No |
| TRAE CN | Hook + local session data | Yes | Yes | Yes | Yes | No |
| Wukong | CLI API polling | Yes | Yes | Yes | Yes | No |
| WorkBuddy (CN) / WorkBuddy AI (International) | Hook wakeup + local transcript watch/poll fallback | Yes | Yes | Yes | When available | No |
| Doubao Work (macOS/Windows, experimental) | Read-only logs + execution metadata | Client turns, local tools + native sandbox executions | Metadata only | No | No | No |
| Doubao App (experimental) | Read-only logs, work trajectories and chat task store | Client turns, text chat + work-mode local tools/executions | Client events and available I/O | No | Text chat and work-mode content | No |

GitHub Copilot CLI automatic deployment requires a Unix shell. Windows and subagents are unsupported; exact per-call usage requires native OTel. OpenClaw requires 2026.3.8 or later and infers model-call timing before 2026.5.12. DeepSeek Harness loads its plugin from the user's `cordis.patch.yml`.

For each new app, register its `AgentTypeConfig` with a Pilot app ID and a SigNoz `agent_product_filter`. Start with trace-only access (`capabilities.supports_dashboard=false`) until the preset dashboard is verified. Test AgentLens separately. Do not infer either capability from trace export or turn unavailable token counts into zeros.

### Documented native Windows support

Use [Pilot's Windows table](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/README.md#documented-windows-agent-support) for Windows-specific requirements and usage limits. Omission is not proof of incompatibility. In particular, the general table describes Doubao Work on Windows as experimental; it is not one of the seven entries below.

| Agent | Windows integration | Trace export | Log export | Token usage | Conversation / tool calls | Requirement |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Code | Hook | Yes | Yes | Yes | Yes | — |
| Cursor | Hook | Yes | Yes | Yes | Yes | — |
| Qoder Work | Hook / local data source | Yes | Yes | No | Yes | User edition |
| Qoder CLI | Hook | Yes | Yes | No | Yes | — |
| Qoder IDE | Hook / local data source | Yes | Yes | Yes | Yes | Qoder 1.10.0 or later, User edition |
| OpenCode | Plugin injection | Yes | Yes | Yes | Yes | — |
| WorkBuddy | Hook wakeup + local transcript | Yes | Yes | Yes | Yes | WorkBuddy Desktop 5.3.5.0; Windows 11 installed-product E2E |

### Native Windows: start with WorkBuddy Desktop

The first proposed test is **Windows 11 x64 + WorkBuddy Desktop 5.3.5.0 + Pilot `latest`**. Pilot's installed-product test does not establish that the setup works with AI Vision. Codex is absent from the Windows table. Keep native Windows Codex marked as unverified and do not recommend it by default.

1. Use the same Windows account that runs WorkBuddy. Follow the PowerShell installation guide for the release selected in §6. Verify the installed version before collecting. Save the generated endpoints and route headers under `%USERPROFILE%\.loongsuite-pilot`, not just in PowerShell, so the user's logon task can read them.
2. Sign out of Windows and sign back in with the same account. From WorkBuddy Desktop, run an identifiable task that calls a model and a tool. Open its trace in the selected AI Vision space and project, and check the call hierarchy and reported usage. Run a failure case and check its status. Record the Windows version and architecture, WorkBuddy version, Pilot version, and AI Vision version.
3. Disable Pilot collection for WorkBuddy only and run another task. Check that it sends no new WorkBuddy trace through Pilot and that any other apps already connected safely keep working.

### WSL2: set up Pilot in the Linux distribution running the agent

If the agent runs in WSL2, install the Linux build of Pilot in the **same distribution, under the same Linux user**. Don't use the Windows instance of Pilot to collect for it. Restart the distribution, run a fresh task inside it, and verify that the trace reaches the selected project. Record the distribution and app version separately. If both native Windows and WSL2 collection are active on one machine, run a task in each and check that each trace appears only once, in its intended project.

## 6. How to verify a setup

### Before recommending an app and runtime

Use [Pilot `latest`](https://github.com/alibaba/loongsuite-pilot/releases/latest) for every acceptance round. Resolve it once at the start and use that release across all apps and platforms in the round. Verify the installed version on each host and record the actual release tag and build identifier, not just `latest`. Results apply only to the tested build.

Keep Pilot opt-in until [#219](https://github.com/antgroup/ai-vision/issues/219) records a fresh end-to-end run with one app and one destination. Record the app version, OS and architecture, Pilot release and artifact digest or source commit, enabled outputs, AI Vision and SigNoz builds, and redacted evidence.

1. **It reaches the right project.** Follow the guide and find the trace in the right space, project, and app. A disabled `SpaceKey` must be rejected, and a `SpaceKey` from another space must not be able to write to this project using its `Agent UUID`.
2. **The calls make sense.** Run a task with model and tool calls, then run a failure case. Check the order and hierarchy of the calls, the reported status, and token usage. Show missing data as unknown, not as a successful call or zero usage.
3. **Inspect the first outbound payloads.** Start with the content checkbox unchecked. Use distinct synthetic markers in the prompt, reply, tool arguments and result. Decode the first OTLP export and verify that call structure remains but none of the markers appear. Confirm no request reaches a disabled HTTP output. Test HTTP separately with capture still off and apply the same checks to its first batch. Document remaining metadata such as workspace paths and tool names in the guide. Repeat after explicit opt-in and confirm other apps' settings remain unchanged.
4. **Users can stop or switch back.** After disabling collection for the selected app, new runs from that app no longer send traces through Pilot. Other apps are unaffected. The old setup still works, and switching as documented doesn't duplicate traces from the same task.

**Token fixture.** Use two distinct LLM calls with 100 input / 30 output and 200 input / 50 output tokens. Their parent AGENT span reports the same turn total (300 / 80), not a third call. Send OTLP alone, then add matching HTTP events and replay both batches three times with unchanged call IDs. After each step require **two calls, 300 input, 80 output and 380 total** in the aggregate API, trace summary and dashboard where available. Do not add cache or reasoning subtotals already included in those counts. For real tasks, reconcile each call from the agent record through Pilot and SigNoz to the API and UI. Flag unavailable source data rather than treating agreement between exports as independent proof. See [Pilot's trace output](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/trace-output.md).

### Before recommending a shared instance

Pilot v1.23.0 repository filters and CMS project settings do not isolate generic OTLP destinations. Run two apps on one instance with distinct markers and different projects. Require each marker exactly once in its intended project and absent from the other. Reject missing or mismatched app routes. Stop one app, repeat both tasks and verify only the other app still exports. Repeat with roles reversed. Otherwise keep one app per instance and destination.

### Before expanding traffic

Run a dedicated Django load test. Publish the worker count, target requests per second, concurrency, maximum batch size in bytes and retry budget before testing. Compare with the same login and trace-query workload without Pilot ingestion. Proposed thresholds for review, not measured results:

- Sustain the target rate for 30 minutes. For login and trace queries separately, require p95 latency within 20% of baseline and an error rate below 1%.
- Return downstream 503s for 60 seconds while maintaining traffic. Preserve those control-plane limits, bound retries and surface failed exports rather than acknowledging lost data. Track worker saturation and queue depth.
- Within five minutes of restoring the downstream service, require successful new exports and backlog back to baseline. Verify retries did not inflate call or token totals. If any limit fails, hold expansion and follow §3.

## 7. Open questions and related records

- Which load limits protect the control plane, and which Pilot versions pass the two-output privacy checks? Publish results by app and runtime under [#219](https://github.com/antgroup/ai-vision/issues/219). A platform option in the guide is not verification; record WSL2 separately from Linux and native Windows.
- Share OTLP compatibility tests and the content-default decision with [#228](https://github.com/antgroup/ai-vision/issues/228). Keep Pilot-specific events and routing under #219. See [#172](https://github.com/antgroup/ai-vision/pull/172) for the historical Codex update proposal.

References: [AI Vision app setup](https://aivision.mintlify.site/zh-CN/integrations/agents) · [Pilot's OTLP trace output and multi-backend behavior](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/trace-output.md) · [Pilot app settings](https://github.com/alibaba/loongsuite-pilot/blob/v1.23.0/docs/agents.md)
