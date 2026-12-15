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

The #219 guide generates two outputs for the same AI Vision origin:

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
- **Reuse Pilot only when it's safe.** If Cursor already sends traces to project A and a user wants to connect Claude Code to project B, don't just add B: Pilot v1.22.0 sends the same batch to all configured backends. Rerunning the Windows installer with only Claude Code selected can also turn off Cursor collection. Start with one app and one export destination. Reuse an instance that already collects other apps or sends to other destinations only if routing has been verified. Otherwise, leave its settings alone and offer the existing app-specific setup, if available. Before expanding shared use, test that each of two projects receives traces only from its intended app and that turning off collection for one app doesn't affect the other.
- **Avoid collecting the same run twice.** Use one collection method per app and runtime when sending to the same project. Otherwise, users may see duplicate traces or double-counted tokens. When switching, follow the guide to stop the old collector for that app before enabling Pilot. Don't uninstall it automatically or change settings for other apps on the same machine.
- **Give users a way back.** Users can stop Pilot collection for an app and return to its existing setup, if one is available. If a version or platform has a problem, AI Vision can stop recommending Pilot for that combination without disconnecting existing users or other apps.

## 5. Rollout in three phases

| Order | What to deliver |
| --- | --- |
| **1. On macOS and Linux, start with apps both projects already support.** | Claude Code, Codex, OpenCode, OpenClaw, Pi, Hermes Agent, and DeepSeek Harness. Get the shared guide and trace export working first, then test each app and platform combination. Leave Kimi CLI on its existing setup. |
| **2. On macOS and Linux, add the other apps Pilot supports.** | Start with apps such as Antigravity, WorkBuddy, and Cursor. Use [Pilot's macOS and Linux support list](https://help.aliyun.com/zh/cms/cloudmonitor-2-0/ai-application-access-ai-coding-agent/#h3-macos-li-01) to add app cards and record what was tested. Reuse the same guide and endpoint. |
| **3. Ship native Windows and WSL2 support.** | Document and test the two environments separately. Start with WorkBuddy Desktop on native Windows. Test WSL2 by distribution and app. Windows doesn't block the first two phases, and initial coverage doesn't have to match macOS and Linux. |

**Shipping Windows last doesn't mean testing it last.** Some Windows users have already reported setup problems. We can test native Windows with the Pilot team while macOS and Linux work moves ahead. A passing WSL2 test doesn't count as native Windows support, and WSL2 isn't a requirement for users who run their agents directly on Windows.

### Native Windows: start with WorkBuddy Desktop

The first proposed test is **Windows 11 x64 + WorkBuddy Desktop 5.3.5.0 + Pilot v1.22.0**. The [Pilot v1.22.0 Windows support list](https://github.com/alibaba/loongsuite-pilot/blob/v1.22.0/README.zh-CN.md#L89-L103) records a test of the installed WorkBuddy app. It doesn't establish that the setup works with AI Vision. Codex appears in the [Alibaba Cloud Windows support list](https://help.aliyun.com/zh/cms/cloudmonitor-2-0/ai-application-access-ai-coding-agent/#h3-windows-01), but Pilot v1.22.0 doesn't explicitly list it for Windows. Leave native Windows Codex marked as not yet verified and don't recommend it by default.

1. Use the same Windows account that runs WorkBuddy and follow the [released PowerShell installation guide (Chinese)](https://github.com/alibaba/loongsuite-pilot/blob/v1.22.0/docs/zh-CN/installation.md#L25-L37). Verify that the selected version supports the outputs in §3. Save the generated endpoints and route headers under `%USERPROFILE%\.loongsuite-pilot`, not just in PowerShell, so the user's logon task can read them.
2. Sign out of Windows and sign back in with the same account. From WorkBuddy Desktop, run an identifiable task that calls a model and a tool. Open its trace in the selected AI Vision space and project, and check the call hierarchy and reported usage. Run a failure case and check its status. Record the Windows version and architecture, WorkBuddy version, Pilot version, and AI Vision version.
3. Disable Pilot collection for WorkBuddy only and run another task. Check that it sends no new WorkBuddy trace through Pilot and that any other apps already connected safely keep working.

### WSL2: set up Pilot in the Linux distribution running the agent

If the agent runs in WSL2, install the Linux build of Pilot in the **same distribution, under the same Linux user**. Don't use the Windows instance of Pilot to collect for it. Restart the distribution, run a fresh task inside it, and verify that the trace reaches the selected project. Record the distribution and app version separately. If both native Windows and WSL2 collection are active on one machine, run a task in each and check that each trace appears only once, in its intended project.

## 6. How to verify a setup

**A successful install or export response isn't enough. Users need to find the trace from the task they just ran.** For each combination we plan to recommend by default, record the tested app version, runtime environment, Pilot version, and AI Vision version. Then check:

1. **It reaches the right project.** Follow the guide and find the trace in the right space, project, and app. A disabled `SpaceKey` must be rejected, and a `SpaceKey` from another space must not be able to write to this project using its `Agent UUID`.
2. **The calls make sense.** Run a task with model and tool calls, then run a failure case. Check the order and hierarchy of the calls, the reported status, and token usage. Show missing data as unknown, not as a successful call or zero usage.
3. **Both outputs respect the user's choice.** With untouched defaults, inspect the first OTLP and HTTP payloads for identifiable test prompts, replies and tool inputs and outputs. Require call structure without test content. Repeat after explicit opt-in and confirm other apps' settings remain unchanged.
4. **Users can stop or switch back.** After disabling collection for the selected app, new runs from that app no longer send traces through Pilot. Other apps are unaffected. The old setup still works, and switching as documented doesn't duplicate traces from the same task.

5. **Routes stay isolated.** Test two apps in different projects, missing and mismatched routes, and replayed events. Verify project isolation and compare call counts and usage with the source. Repeat these checks after Pilot upgrades before recommending a new version.

## 7. Open questions and related records

- Which load limits protect the control plane, and which Pilot versions pass the two-output privacy checks? Publish results by app and runtime under [#219](https://github.com/antgroup/ai-vision/issues/219). A platform option in the guide is not verification; record WSL2 separately from Linux and native Windows.
- Share OTLP compatibility tests and the content-default decision with [#228](https://github.com/antgroup/ai-vision/issues/228). Keep Pilot-specific events and routing under #219. See [#172](https://github.com/antgroup/ai-vision/pull/172) for the historical Codex update proposal.

References: [AI Vision app setup](https://aivision.mintlify.site/zh-CN/integrations/agents) · [Pilot's OTLP trace output and multi-backend behavior](https://github.com/alibaba/loongsuite-pilot/blob/v1.22.0/docs/zh-CN/trace-output.md) · [Pilot app settings](https://github.com/alibaba/loongsuite-pilot/blob/v1.22.0/docs/zh-CN/agents.md)
