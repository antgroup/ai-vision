# Fixed-head production review

These read-only reviews ran after all applicable hosted checks passed for the recorded production heads. They are agent reviews, not GitHub approvals or maintainer merge authorization. Later test/evidence-only commits require the final-head reaffirmation recorded in the PR descriptions.

## Consumer and CLI

- Head: `8fa87f49a0276f10cbee4401c8b1de5010186335`.
- Comparison base: `9be8608de4fa2a76814ae6a5aa4402926c0548ad`.
- Paired producer: `92e3c1c661afa8c516267933aa7755d99ab769d5`.
- Independent reviewer found no demonstrated blocking issue after checking ordinary summaries, prepared fallback, canonical filters, authorization and revision proof, frozen query windows, UI/CLI retry termination, and the Session/raw/input-evidence exceptions.
- Consumer/UI/CLI production hashes matched the previously independently reviewed versions except for early parameter validation in `provider.py`; the reviewer inspected that CI fix. Exact-range whitespace checks passed. No fresh heavy tests or performance claims were made by this static pass.

## Producer

- Head: `92e3c1c661afa8c516267933aa7755d99ab769d5`.
- Comparison base: `541454b1892598a60fb468052d94271f2ff9b2f5`.
- Independent reviewer found no demonstrated blocker after checking candidate count/revision membership, the shared maintenance fence, repeatable-read serving, terminal-failure source CAS, leases/expiry, ninth-query eviction, tenant keys/routes and exact content-predicate classification.
- Existing Session/source-page production behavior remains at baseline. `trace_list_prepared.go` SHA-256: `cb1e8d075484e2f2aecca71644f4b39b7bef170a2873d4d2f229d2545a23c720`.
- The later SigNoz `bd2175aa49c654fb8eb24ec8af47b4793d6fc894` changes only benchmark coverage for actual UI request shapes; production bytes are unchanged.

## Costs and boundaries retained in the PR

Bounded page bodies do not make exact counts/facets or revision checks constant-time. Prepared discovery considers physical organization/Space candidates before canonical Agent filtering. Registration, work and publication use the shared maintenance fence; metadata work can contend with tracked writes. Cache quotas are per query/Space and are not global database/RSS ceilings. Idle cleanup occurs on later registration/eviction, not a periodic vacuum. Actual content and unsupported any-observation predicates retain bounded background source verification.

The root reviewer also inspected the new browser test's scope retention, page reset, cancellation/late-result behavior and zero eager detail/IO assertions. Its captured response is an interaction fixture; real SQL correctness and performance are established separately by the opt-in integration.
