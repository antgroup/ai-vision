# Finding Contribution Opportunities

How people and agents find worthwhile work in AI Vision and turn an observation into a
contribution. A defect is one kind of opportunity; capability gaps, user-experience friction,
documentation, verification, and maintainability belong here too. For reviewing a prepared
change, use [REVIEW.md](../../REVIEW.md) and [CONTRIBUTING.md](../../CONTRIBUTING.md); this guide
covers the work that comes before there is anything to review. The discovery practices here
were recorded from project experience shared in
[#125](https://github.com/antgroup/ai-vision/issues/125),
[#126](https://github.com/antgroup/ai-vision/issues/126),
[#127](https://github.com/antgroup/ai-vision/issues/127), and
[#274](https://github.com/antgroup/ai-vision/issues/274).

## 1. Start from a task someone performs

- Name the task, the person doing it, the version or commit actually running, and the
  environment. "The session list is confusing" is not startable. "An on-call engineer on
  0.7.1 with forty Spaces cannot tell which Space a slow session belongs to" is.
- Become that user for one real path. Read the documentation, run the onboarding, upgrade,
  query, or diagnosis flow, and stop at every point where you hesitate, re-read, or guess.
  A place where you had to guess is a candidate, and it is worth writing down before you know
  whether it is a defect, a gap, or an inconvenience.
- Read what promises the behavior before judging it: the component `AGENTS.md`, the
  [knowledge index](../README.md), and the contract that owns the area — API and schema, ADR
  or RFC, or the user documentation for the workflow.
- A coding agent can explain how the current code implements a behavior, and this is the
  cheapest way to learn an unfamiliar module. Ask it to point at the code and the reasoning,
  not to summarize, and keep the judgment about what the user needs: whether an opportunity
  is worth taking, and what value it carries, is a product decision that stays with people.

## 2. Look at the seams between modules

Each module can be correct on its own while the journey through them is not. Recorded
experience from this project: a skipped diagnosis shows that nothing ran, but not what
evidence was missing or what to do next; a task history cannot reach the result or the
original Trace; a reopened Trace does not show the diagnoses it already went through. Every
part behaved as designed, and the user still could not follow their own investigation.

- Walk one journey across modules — Trace to Session to diagnosis task to result, or install to
  first data to query — and note where the thread is lost: a state without a link onward, a
  result without its source, a partial outcome with no explanation of the missing part.
- Check whether what the user sees carries an identifier to the next step and back, and whether
  a skipped or partial state says what is missing and what to do about it.
- Opportunities at the seams are easy to miss in single-module review and are often worth more
  than a defect inside one module.

## 3. Scan with four lenses

1. **Completeness.** Can the task be finished at all? Which capability, step, or document is
   missing, and does every required failure have a recovery path?
2. **Functional logic.** State transitions, boundary conditions, authorization, time windows
   and filters, and how each one changes the result the user sees.
3. **Code logic.** Follow the entry point to the state write or the response: the real call
   chain, bounds, deduplication, retries, ownership, and whether the tests assert behavior or
   merely the implementation.
4. **User experience.** Where the user stalls, which information they need first, and whether
   the result or the message tells them what to do next.

Write down what each lens returned before ranking anything. The lenses produce observations;
the next step decides what each observation is.

## 4. Classify the opportunity

| Kind | What it is | Evidence that makes it actionable | Where it goes |
|---|---|---|---|
| Defect | Behavior contradicts an agreed contract or a documented result | A reproduction with expected and actual result, or a code path with the condition under which it fails | Bug report form, or an issue if the form does not fit |
| Capability gap | The task cannot be completed because something is missing | The workflow stopping at a named step, and the closest existing capability | Feature request form; align on scope first when it crosses components |
| Improvement proposal | The task works but wastes time, misleads, or costs too much | The accepted limit or decision it argues with, the observed cost, and the tradeoff of changing it | Issue or RFC |
| Documentation, verification, maintainability | The cost is in understanding the system or in verifying it | The exact place a reader or agent fails, or the area no check covers | Refactor form, docs PR, or a focused test PR |

One record per opportunity. Say who benefits and what changes for them. Do not present a
defect as a feature request, and do not present a refactor as a fix. A first guess at the kind
is cheap to correct; the record is not worse for starting in the wrong row.

## 5. Match the evidence to the claim

- Keep three things apart: what a reproduction proved, what the code path indicates, and what
  remains a hypothesis. Every claim below is reporting one of those three.
- Choose the workflow the opportunity lives in. Telemetry work uses the end-to-end example: one
  authorized Agent request followed through ingestion, storage, query, and UI under a single
  trace or session identifier, proving that the data arrived, that the exposure layer carried
  the expected fields, and that the interface shows the same values. Deployment work follows
  the documented upgrade path and its failure branches. Authorization follows the role and
  membership edges. Diagnosis follows one task from scheduling to result. Documentation follows
  the page literally and records each stall.
- Pick the smallest check that can change the conclusion, and stop when two independent signals
  agree — for example, the observed output plus the code path that produces it. Note which
  competing explanation the check ruled out; that is what makes the conclusion re-usable.
- Keep the investigation proportional to the decision. Do not expand a one-line documentation
  gap into a full-stack run, and do not claim runtime behavior from a unit test. When runtime
  evidence is unavailable, report the code path and name the unverified scope.

## 6. Use known issues and decisions as context and leads

- Match the version, the integration path, and the existing decision. A different version is a
  reason to verify whether the entry applies, not an issue by itself: deduplicate by the
  underlying cause and the affected contract, and add new evidence to the existing record.
- A duplicate links to the existing record instead of opening a new one. A regression of
  previously fixed behavior is a new defect, and it names the fix that regressed. An accepted
  limit is the starting point of an improvement proposal, which states the tradeoff rather
  than reopening the original decision.
- Entries about received-data loss, duplication, or Space isolation remain platform
  responsibilities even when they are written down.

## 7. Bring it into the project

### Share the observation first

- Send the task and the person, the version and environment, what you expected and what you
  observed (or the need that is not met), the evidence you already have, and what you do not
  know yet. That is a complete record; the smallest fix, the internal contracts, and the full
  caller list are not required.
- Questions and unmet needs are welcome without a commitment to implement, as
  [CONTRIBUTING.md](../../CONTRIBUTING.md) already says. Classification and implementation
  scope are settled together with maintainers, and a contributor may never need to touch code.

### Bound the implementation when you plan it

- When you do plan the change, state the smallest change that delivers the value, the contract
  or interface it touches, the callers and providers that must stay consistent, what
  deliberately stays out of scope, and how a reviewer can verify the same result.
- Cross-component protocols, public contracts, or major architecture changes align in an issue
  or RFC first. For a documentation or test fix, use or open a related issue and reference it in
  the PR body; no RFC is required.

## Worked example

The CLI 0.7.0 case in [#274](https://github.com/antgroup/ai-vision/issues/274), fixed in
[#275](https://github.com/antgroup/ai-vision/pull/275): with the Docker daemon stopped,
`aiv status` reported every component as `absent` or down, and the four lifecycle commands
exited with an internal ownership-preflight message instead of something the operator could act
on. The case is recorded for its judgment, not as current behavior — the fix is merged, so the
symptoms no longer reproduce on the current branch.

- **Task and promise.** The operator checks component state. A component reported `absent`
  should rest on a successful query, and a lifecycle command should fail fast with an
  actionable message.
- **Competing explanations.** The CLI maps any inspect failure to "component absent"; the
  ownership preflight runs before the daemon check; the components are genuinely down. The
  first two explain both symptoms; "genuinely down" does not explain the internal wording.
- **Cheapest discriminating check.** Point `DOCKER_BIN` at a binary that does not exist, or
  stop Docker, and exercise each symptom on its own path: `aiv status` against the component
  state lookup for the false `absent`, and `aiv gauge` for the preflight error. Then read
  `Gauge()` and `Docker.ContainerState()` in the CLI. The observed output and the discarded
  inspect error in the container-state path are two independent signals, so the investigation
  stopped there and the full stack was never started.
- **Classification.** Defect: the commands exist, the design is not contested, and the behavior
  conflicts with the promised failure handling.
- **Bounded fix, when planned.** Order the preflight after the daemon check or map its error,
  and make `status` distinguish "Docker unreachable" from "component absent", covering those
  entry points only.

After this example, a reader should be able to say what `aiv status` must report when Docker is
unreachable, and what the four lifecycle commands must print instead of the internal error.

## Anti-patterns

- A list of unverified suspicions in place of one established observation.
- Scanning files without a task or a contract to judge them against.
- Applying the defect evidence bar to a documentation gap, or a documentation bar to a defect.
- Treating a known-issue entry as a forbidden area, or as a fresh discovery when the cause is
  the same.
- Demanding full-stack runtime proof from a small observation, or claiming runtime behavior
  from a passing unit test.
- One record per symptom when a single cause explains all of them.
- Style or refactoring requests presented as defects.
- Waiting for the smallest fix, the affected contracts, or the full caller list before
  reporting a reproducible problem.
- Reviewing modules one at a time and never walking the journey between them.
