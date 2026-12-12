# Finding Contribution Opportunities

How people and agents find worthwhile work in AI Vision and turn an observation into a
bounded contribution. A defect is one kind of opportunity; capability gaps, user-experience
friction, documentation, verification, and maintainability belong here too. For reviewing a
prepared change, use [REVIEW.md](../../REVIEW.md) and [CONTRIBUTING.md](../../CONTRIBUTING.md);
this guide covers the work that comes before there is anything to review.

## 1. Start from a task someone performs

- Name the task, the person doing it, the version or commit actually running, and the
  environment. "The session list is confusing" is not startable. "An on-call engineer on
  0.7.1 with forty Spaces cannot tell which Space a slow session belongs to" is.
- Read what promises the behavior before judging it: the component `AGENTS.md`, the
  [knowledge index](../README.md), and the contract that owns the area — API and schema,
  ADR or RFC, or the user documentation for the workflow.
- Read [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) as context. It holds accepted limits,
  history, and open contribution directions; see section 5 for how to use it without
  suppressing a regression or ignoring an improvement.

## 2. Scan with four lenses

1. **Completeness.** Can the task be finished at all? Which capability, step, or document
   is missing, and does every required failure have a recovery path?
2. **Functional logic.** State transitions, boundary conditions, authorization, time
   windows and filters, and how each one changes the result the user sees.
3. **Code logic.** Follow the entry point to the state write or the response: the real call
   chain, bounds, deduplication, retries, ownership, and whether the tests assert behavior
   or merely the implementation.
4. **User experience.** Where the user stalls, which information they need first, and
   whether the result or the message tells them what to do next.

Write down what each lens returned before ranking anything. The four lenses produce
observations; the next step decides what each observation is.

## 3. Classify the opportunity, then choose its evidence bar

| Kind | What it is | Evidence that makes it actionable | Where it goes |
|---|---|---|---|
| Defect | Behavior contradicts an agreed contract or a documented result | A reproduction with expected and actual result, or a code path with the condition under which it fails | Bug report form, or an issue if the form does not fit |
| Capability gap | The task cannot be completed because something is missing | The workflow stopping at a named step, and the closest existing capability | Feature request form; align on scope first when it crosses components |
| Improvement proposal | The task works but wastes time, misleads, or costs too much | The accepted limit or decision it argues with, the observed cost, and the tradeoff of changing it | Issue or RFC |
| Documentation, verification, maintainability | The cost is in understanding the system or in verifying it | The exact place a reader or agent fails, or the area no check covers | Refactor form, docs PR, or a focused test PR |

One record per opportunity. Say who benefits and what changes for them. Do not present a
defect as a feature request, and do not present a refactor as a fix.

## 4. Match the evidence to the claim

- Keep three things apart: what a reproduction proved, what the code path indicates, and
  what remains a hypothesis. Every claim below is reporting one of those three.
- Choose the workflow the opportunity lives in. Telemetry work uses the end-to-end example:
  one authorized Agent request followed through ingestion, storage, query, and UI under a
  single trace or session identifier, proving that the data arrived, that the exposure layer
  carried the expected fields, and that the interface shows the same values. Deployment work
  follows the documented upgrade path and its failure branches. Authorization follows the
  role and membership edges. Diagnosis follows one task from scheduling to result.
  Documentation follows the page literally and records each stall.
- Keep the investigation proportional to the decision. Do not expand a one-line
  documentation gap into a full-stack run, and do not claim runtime behavior from a unit
  test. When runtime evidence is unavailable, report the code path and name the unverified
  scope.

## 5. Use known issues and decisions as context and as leads

- Match the version, the integration path, and the existing decision before concluding.
  The same symptom on a different version or integration is not the same record.
- A duplicate links to the existing record instead of opening a new one. A regression of
  previously fixed behavior is a new defect, and it names the fix that regressed. An
  accepted limit is the starting point of an improvement proposal, which must state the
  tradeoff rather than reopening the original decision.
- Entries about received-data loss, duplication, or Space isolation remain platform
  responsibilities even when they are written down.

## 6. Bound the contribution

State the smallest change that delivers the value, the contract or interface it touches,
the callers and providers that must stay consistent, what deliberately stays out of scope,
and how a reviewer can verify the same result. A record nobody can finish is not an
opportunity yet.

**Illustrative example.** An implementer follows the onboarding page for an Agent that
already exports OTLP and cannot tell which collector endpoint to use.

- Observation: the page covers the fresh-install path; the already-exporting path is
  implied but never stated.
- Evidence: the page text, plus the gateway default in
  `antcollector/conf/antcollectorsignoz/gateway.yaml` — code-path evidence, no runtime run.
- Classification: documentation gap, with a separate product lead (showing the resolved
  endpoint in the UI).
- Bound: one paragraph and one link on the page; the UI lead becomes its own feature
  request so the documentation change does not grow into UI work.
- Verification: follow the page as written and confirm the placeholder is gone.

## 7. Bring it into the project

- Search existing issues and pull requests first, including closed ones; a good lead often
  already has a record that only needs the new evidence.
- Write the record so someone else can act: the task and the person, the version, the kind
  from section 3, the current behavior, the evidence, the value, the proposed bound, and the
  open questions.
- Cross-component protocols, public contracts, or major architecture changes align in an
  issue or RFC first, per [CONTRIBUTING.md](../../CONTRIBUTING.md). A documentation or test
  fix can go straight to a focused PR that references the issue.

## 8. Write it up

Lead with the opportunity and its value, then the evidence, then the bound, then what
remains unverified and which decision is needed. Attach the evidence that lets a reader
re-check it: file and line, reproduction steps and result, test output, or a reviewable
trace or session identifier — with enough context to repeat the observation.

## Anti-patterns

- A list of unverified suspicions in place of one established opportunity.
- Scanning files without a task or a contract to judge them against.
- Applying the defect evidence bar to a documentation gap, or a documentation bar to a
  defect.
- Treating a known-issue entry as either a forbidden area or a fresh discovery.
- Demanding full-stack runtime proof from a small change, or claiming runtime behavior from
  a passing unit test.
- One record per symptom when a single cause explains all of them.
- Style or refactoring requests presented as defects.
- Opening a record with no bound, so nobody can tell when it is finished.
