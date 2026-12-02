---
rfc: null
title: "Collector update checks for Codex"
kind: design
status: draft
implementation_status: not_started
created: "2026-12-02"
decision_record: null
---

# Collector update checks for Codex

## Problem and goals

Once a user has connected Codex to a Space, the Agent card shows “Connected.” If that deployment later starts offering a newer collector, how does the user find out? AI Vision and the collector have independent release cycles. Users need to see when the collector available to them has changed and which versions are involved.

Phase 1 proposes showing an update on the connected Codex card as soon as the deployment can verify the version change. For example, when the deployment moves from `0.3.18` to `0.3.19`, the user sees “New version available” beside “Connected” and can inspect the version pair on hover or keyboard focus. This display needs no fresh Trace from the user. A user who wants to know whether the update applies to a particular Mac can run a read-only local check. Several Macs can share a Space and use different versions or collection modes.

This proposal covers update visibility for AI Vision-managed Codex collectors, starting with macOS ARM64. Desktop-only onboarding and update or recovery through a host plugin channel are separate workstreams in [issue #79](https://github.com/antgroup/ai-vision/issues/79).

## Proposal

| Owner | Proposed responsibility |
| --- | --- |
| Collector release maintainers and release pipeline | Publish the collector version and SHA-256 for each supported OS and architecture. Bind optional update guidance to the target artifact and channel. Record affected source versions and collection modes, the urgency (recommended or required), and the reason. Validate the metadata against the packaged artifact. A platform release alone supplies no evidence of a collector update. |
| Deployment backend | At startup, verify the collector the deployment actually serves. Persist the previous and current comparable versions per target. Expose an optional version pair in the public onboarding catalog after a verified forward transition. The first observation establishes a baseline. An identical restart preserves the previous transition. Rollback, a same-version replacement or a gap in verified history suppresses the badge until another comparable advance. |
| Agent card | On a connected Codex card, show “New version available” next to “Connected” when the catalog supplies a verified transition. Hover or keyboard focus shows only “Deployment collector: 0.3.18 → 0.3.19.” Escape dismisses the tooltip. Connection details keep their existing purpose. |
| AI Vision CLI | On demand, `aiv agent check-update codex` reads the selected deployment's catalog and the local managed installation. Check the installation record against the binary's digest and architecture, verify the deployment and Space context, then apply the policy to the installed version and saved collection mode. Return a reason the user can act on. |
| Installation channel | AI Vision owns updates and recovery for installations it manages. A host-managed plugin delegates those operations to the host's plugin channel. A recommendation requires evidence for that channel. |

For example, a release rule may recommend updating a privacy-mode installation of `0.3.18`. The same source version in full mode can be `unaffected` by that rule. Matching the target version and digest yields `on_target`. A matching rule yields `recommended` or `required` according to its urgency. Missing evidence or a conflicting digest yields `unknown` and a reason to verify the installation. These outcomes describe the selected deployment's offer. Compatibility with a particular Codex host release needs its own evidence.

**Proposed card interaction.** The first image illustrates what a user sees when opening the Agent page. The second illustrates the detail available on hover or keyboard focus.

![Connected Codex card with a new-version badge](https://raw.githubusercontent.com/zclonely/ai-vision/0a7e87ccf8447dfd82730bce1437905db3c2d202/collector-update/offer-card.png)

![Tooltip showing the deployment collector moving from 0.3.18 to 0.3.19](https://raw.githubusercontent.com/zclonely/ai-vision/0a7e87ccf8447dfd82730bce1437905db3c2d202/collector-update/offer-hover.png)

### How the deployment learns about a managed update

When a user upgrades the collector through `aiv connect codex`, the installer already has a point at which it contacts the deployment. On the current `main` branch, it writes the collector version, SHA-256 and detected host version to the local installation record. Once the hooks are registered, it sends an authenticated `POST /openapi/v1/agents/{agent_uuid}/installation-complete` with an empty body. The backend confirms the Agent's connection status. [Installer](https://github.com/antgroup/ai-vision/blob/faf1080e3780296879a42aba827121f3ce2c717d/ai-vision/agent-plugins/scripts/connect#L662-L675) · [Backend](https://github.com/antgroup/ai-vision/blob/faf1080e3780296879a42aba827121f3ce2c717d/ai-vision/aivision-py-be/apps/core/views/ingest_tokens.py#L226-L253)

We propose carrying the collector version, its verified artifact digest and platform in that same confirmation. The backend would record the installer-reported version and its own receipt time for the authorized installation when it accepts the call. This gives the deployment an observation during installation, even on an idle host. Existing callers can keep sending an empty body. An empty confirmation supplies no new version evidence. A repeated acknowledgment of the same update should be safe.

One Space can contain multiple installations of the same Agent. Keep observations scoped to the authenticated installation. An authorization can change on reinstall, and some callers use a shared Space key. Where identity continuity cannot be established, leave the host association unknown. Using the latest confirmation as the version for the whole Agent would misidentify other installations. The shared card continues to describe the version offered by the deployment.

The receipt identifies what the installer registered. A fresh Trace carrying the version separately shows when that version ran and delivered telemetry. Record those times separately. If the user updates the Codex CLI itself through an external package manager, that action does not invoke this installer. A later hook invocation or explicit host check could observe the host version. Updating the AI Vision CLI executable alone also does not establish a collector update.

## Alternatives and tradeoffs

| Approach | What the user can learn | Limitation or cost |
| --- | --- | --- |
| Deployment card and local check (proposed) | The card identifies a newer deployment offer. The command checks this installation immediately, even before its next Trace. | Users must run the check on the relevant machine. The shared card keeps its badge after an individual upgrade. |
| Show the last version observed on a Trace | A Trace can establish which version ran at a particular time and reached the intended Space. | Idle or broken collectors stop providing evidence. A per-host display requires a way to distinguish installations sharing a Space and to label stale observations. |
| Add a periodic heartbeat | An idle installation could periodically report its version and last contact. | This adds background network traffic and requires installation identity, a reporting interval and a stale-data policy. A heartbeat alone cannot verify that a real task produces a Trace. |

Phase 1 proposes the first approach. Users who work only inside Codex may miss a card in AI Vision. In-session notifications and fleet-wide installation visibility remain separate product decisions.

## Impact and compatibility

The catalog additions are optional. Existing clients can continue using artifact downloads. A deployment with insufficient version history omits the transition. An installation missing the evidence needed for a recommendation gets an explanation from the local check. Reading the catalog or running the check leaves hook configuration, credentials, Space selection and collection mode intact.

An eventual AI Vision-managed update should preserve Space and collection settings, support restoring the previous working artifact, and verify operation with a fresh Trace in the intended Space. Changing the collector executable path can prompt Codex to request trust for the updated hook command. The local file check can succeed before Codex has run that hook.

## Validation and implementation scope

Phase 1 covers update discovery in AI Vision and an on-demand check for an AI Vision-managed Codex installation on macOS ARM64. Use the following scenarios to evaluate an implementation.

| Scenario | Acceptance criterion |
| --- | --- |
| First connection and later release | Establish a baseline with a verified collector. When a newer collector becomes available in the same deployment, opening the Agent page shows the notice beside “Connected,” even if the host has been idle. Hover or keyboard focus reveals the two deployment versions. Escape dismisses the tooltip. |
| Restart, rollback and missing history | Restarting with the same artifact preserves the recorded transition. A platform-only release creates no new transition. A rollback, a same-version replacement, or unverifiable history produces no upgrade notice. |
| Two installations in one Space | Both installations see the shared deployment notice. Given a rule that recommends updating a particular source version in privacy mode, the local check returns `recommended` for that installation and `unaffected` for the same version in full mode. A matching required-update rule returns `required` with its reason. |
| Install confirmation before the first Trace | Run a managed update on an idle host. When the confirmation succeeds, the backend can read the version reported for that installation. Its last successful Trace time and another installation's version remain unchanged. Repeat the confirmation and verify that a legacy empty request still succeeds. |
| Matching or incomplete installation evidence | An installed version and digest that match the offered artifact yield `on_target`. An unreadable collection mode or a binary that conflicts with its installation record yields `unknown` with a reason. The check preserves the installation and its settings. |

Desktop-only onboarding, updates through host-managed plugin channels, recovery, and support for other platforms need separate validation. For future installation or recovery work, validate each supported path with a fresh test Trace in the intended Space.

## Open questions and related records

1. For Phase 1, does an update notice on the connected card, with the previous and current deployment versions on hover or focus, give users enough information to discover a new collector? Is a local check sufficient for users who also need an installation-specific recommendation?
2. If Phase 1 must show installation source, update owner, observed version and last successful report in AI Vision, how should users select an installation within a shared Space and interpret an old observation?
3. Can release maintainers supply and verify the applicability rules above for the AI Vision-managed channel? Which evidence would they require before declaring a host version compatible or an update required?

[Issue #79](https://github.com/antgroup/ai-vision/issues/79) describes the broader goals for desktop onboarding, collector updates and recovery.
