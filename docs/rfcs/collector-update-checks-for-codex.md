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

**Prototype on the test deployment.** The badge is visible without opening connection details. The second screenshot shows the version pair on hover.

![Connected Codex card with a new-version badge](https://raw.githubusercontent.com/zclonely/ai-vision/0a7e87ccf8447dfd82730bce1437905db3c2d202/collector-update/offer-card.png)

![Tooltip showing the deployment collector moving from 0.3.18 to 0.3.19](https://raw.githubusercontent.com/zclonely/ai-vision/0a7e87ccf8447dfd82730bce1437905db3c2d202/collector-update/offer-hover.png)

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

The fork prototype ran on a Linux amd64 test deployment with one macOS ARM64 host. The following observations concern a locally built test artifact. The upstream design decision and release are pending.

| Scenario | Observed result |
| --- | --- |
| Baseline, promotion and restart | The first verified `0.3.18` offer showed no badge. Promotion to test `0.3.19` showed the version pair on hover and keyboard focus. Restarting with the same artifact preserved the pair. |
| Read-only policy checks | The original privacy-mode installation returned `recommended`. An isolated full-mode configuration returned `unaffected`. Missing mode or a modified binary returned `unknown`. |
| Upgrade on the actual Mac | After installing the test build, the local check returned `on_target`. After the user trusted the updated hooks, two interactive CLI sessions produced Traces reporting `0.3.19` in privacy mode. The deployment badge persisted after the local upgrade. A separate non-interactive run completed without a matching Trace in the verification window. |

Before broadening support, test the desktop app on a machine without the Codex CLI, CLI-only and mixed installations, host-managed plugin updates, rollback and other OS/architecture combinations. Each installation or recovery path needs a fresh test Trace in the intended Space. The interactive CLI observations cover one execution path on the test Mac.

## Open questions and related records

1. For Phase 1, does an update notice on the connected card, with the previous and current deployment versions on hover or focus, give users enough information to discover a new collector? Is a local check sufficient for users who also need an installation-specific recommendation?
2. If Phase 1 must show installation source, update owner, observed version and last successful report in AI Vision, how should users select an installation within a shared Space and interpret an old observation?
3. Can release maintainers supply and verify the applicability rules above for the AI Vision-managed channel? Which evidence would they require before declaring a host version compatible or an update required?

The onboarding, update guidance and recovery workstreams originated in [upstream issue #79](https://github.com/antgroup/ai-vision/issues/79). The [fork prototype and test deployment observations](https://github.com/zclonely/ai-vision/pull/1#issuecomment-7306592872) provide evidence for the update-guidance discussion. The [prototype tracking issue](https://github.com/zclonely/ai-vision/issues/2) records the fork work.
