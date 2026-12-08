---
rfc: null
title: "Connect existing AI coding agents to AI Vision 0.8 with LoongSuite Pilot"
kind: feature
status: draft
implementation_status: not_started
created: "2026-12-07"
decision_record: null
---

# RFC: Connect existing AI coding agents to AI Vision 0.8 with LoongSuite Pilot

**The goal for AI Vision 0.8 is to make LoongSuite the default way to connect mainstream AI coding agents and frameworks. Existing setup options will keep working.**

| What we're connecting | Tracking issue | RFC |
| --- | --- | --- |
| **Existing AI coding agents.** If you already use Claude Code, Codex, WorkBuddy, or a similar app, use **LoongSuite Pilot** to collect traces on the machine where it runs. No changes to your application code are needed. | [#219](https://github.com/antgroup/ai-vision/issues/219) | **This RFC** |
| **Agents you build yourself.** If you build an agent with LangChain, LangGraph, Eino, or another framework, use **LoongSuite's framework instrumentation** to collect traces from the app. | [#228](https://github.com/antgroup/ai-vision/issues/228) | [Custom agent RFC (PR #244)](https://github.com/antgroup/ai-vision/pull/244) |

## 1. Why this is needed

Today, setting up trace collection in AI Vision usually means installing or configuring something different for each agent app. That also means more collection code for AI Vision to maintain. Pilot already collects traces from apps such as WorkBuddy, so we don't need to build those integrations again.

**Pilot collects traces on the machine running the agent. AI Vision receives, stores, displays, and helps diagnose those traces.** Pilot sends traces using the OpenTelemetry Protocol (OTLP). Users don't need to set up Agent Loop, Alibaba Cloud CloudMonitor, or Langfuse to send traces to AI Vision, and AI Vision doesn't need a new ingestion backend.

## 2. How users connect an app

**Keep one card per app in the Agent Market. Don't add a separate Pilot card.** Users can look for the app they already use without knowing what Pilot is.

For example, to connect Claude Code:

1. Go to **Agent Access → Agent Market → Agent App Setup → Claude Code** and open the setup guide.
2. If Pilot has been tested with Claude Code on the chosen operating system, the guide shows **Connect with LoongSuite Pilot** by default. The existing option is still available. Users can choose the operating system of the machine running Claude Code, even if they're opening the guide on a different machine.
3. Choose the AI Vision space and project. The guide provides the endpoint, project credentials, and setup steps. Install or configure Pilot on the machine running Claude Code, enabling collection only for the selected app. If Pilot is already installed, reuse it without overwriting existing settings or export destinations.
4. Run a task that calls a model and a tool, then find its trace in the selected AI Vision project. The guide explains what to check if no trace shows up and how to stop collection.

**Default means the first option we recommend for a new setup.** It doesn't mean installing a plugin without asking, changing an existing setup, or removing an existing option. Don't recommend Pilot by default where it isn't supported or hasn't been tested. Kimi CLI, for example, keeps its existing setup.

## 3. How Pilot sends traces to AI Vision

**Agent app → Pilot on the same machine → AI Vision's OTLP trace endpoint → the selected space and project**

- **Use the existing endpoint.** Pilot lets users set an OTLP trace endpoint and request headers, and AI Vision already accepts OTLP traces. Start by checking that the two work together with the chosen versions, wire format, authentication, and project routing. Don't build a separate backend interface for each app or copy the setup for another backend as-is.
- **Put traces in the right place.** Credentials control where traces can be written. The app identifier tells AI Vision what produced them; it doesn't tell AI Vision which project owns them. Start with one app sending traces to one project. Ask the Pilot team how to handle separate destinations or credentials when the same Pilot instance collects from several apps.
- **Show what Pilot actually collected.** Keep the relationships between sessions, turns, model calls, and tool calls, together with the timings, errors, and token usage Pilot reports. If token usage is missing, show it as unknown, not zero. Logs, metrics, and multimodal uploads are outside the first trace rollout.
- **Tell users what gets sent.** Explain whether prompts, model replies, and tool inputs and outputs are sent, and how to turn content collection off. Test that a setup that sends only call structure and usage does not send sensitive content to AI Vision. Review the default content settings with the Pilot team. Recommending Pilot by default doesn't mean enabling content or multimodal uploads by default.

| Proposal | Tradeoff |
| --- | --- |
| **Add Pilot as an option on each applicable app card.** | Users still start with their app. AI Vision can reuse Pilot while keeping the existing options. The guide needs to explain which operating systems, versions, and setup options apply. |

## 4. What happens to existing users

- **Existing setups keep working.** Nothing in this change removes existing plugins or other app-specific setup options. It doesn't move or rewrite existing credentials, projects, or traces. Users who keep their current setup don't need to do anything. The Langfuse SDK and NeMo Relay paths for custom agents also stay in place.
- **Avoid collecting the same run twice.** Use one collection method per app and runtime when sending to the same project. Otherwise, users may see duplicate traces or double-counted tokens. When switching, follow the guide to stop the old collector for that app before enabling Pilot. Don't uninstall it automatically or change settings for other apps on the same machine.
- **Give users a way back.** Users can stop Pilot collection for an app and return to its existing setup, if one is available. If a version or platform has a problem, AI Vision can stop recommending Pilot for that combination without disconnecting existing users or other apps.

## 5. Rollout and verification

| Order | What to deliver |
| --- | --- |
| **1. On macOS and Linux, start with apps both projects already support.** | Claude Code, Codex, OpenCode, OpenClaw, Pi, Hermes Agent, and DeepSeek Harness. Get the shared guide and trace export working first, then test each app and platform combination. Leave Kimi CLI on its existing setup. |
| **2. On macOS and Linux, add the other apps Pilot supports.** | Start with apps such as Antigravity, WorkBuddy, and Cursor. Use [Pilot's macOS and Linux support list](https://help.aliyun.com/zh/cms/cloudmonitor-2-0/ai-application-access-ai-coding-agent/#h3-macos-li-01) to add app cards and record what was tested. Reuse the same guide and endpoint. |
| **3. Add Windows last.** | Check each app against [Pilot's Windows support list](https://help.aliyun.com/zh/cms/cloudmonitor-2-0/ai-application-access-ai-coding-agent/#h3-windows-01). Windows is the lowest priority and doesn't block the first two steps. Initial coverage doesn't have to match macOS and Linux. |

**An HTTP success response isn't enough. Users need to find the trace from the task they just ran.** For each combination we plan to recommend by default, record the app version, operating system, Pilot version, and AI Vision version, then check that:

1. The guide works, and the new trace appears under the right space, project, and app. Credentials cannot be used to write to a project they don't authorize.
2. A task with model and tool calls shows the calls in the correct order. Also run a failure case and check the reported status and usage. Missing data must not look like a successful call or zero usage.
3. With content collection turned off, prompts, replies, and tool inputs and outputs aren't sent. After stopping collection, new runs from that app no longer send traces through Pilot. The old setup still works, and switching doesn't produce duplicate traces for the same task.

Split the implementation into focused pull requests: **first the shared trace path and a test example, then the market guide and first apps, then the rest of the apps and platforms in batches.** Link each PR to [#219](https://github.com/antgroup/ai-vision/issues/219) and say what it delivers, what was tested, and what remains. Framework PRs go under [#228](https://github.com/antgroup/ai-vision/issues/228).

References: [AI Vision app setup](https://aivision.mintlify.site/zh-CN/integrations/agents) · [Agent apps supported by Pilot](https://github.com/alibaba/loongsuite-pilot/blob/main/README.zh-CN.md#支持的-agent) · [Pilot's generic OTLP trace output](https://github.com/alibaba/loongsuite-pilot/blob/main/docs/zh-CN/trace-output.md) · [Pilot app settings](https://github.com/alibaba/loongsuite-pilot/blob/main/docs/zh-CN/agents.md)
