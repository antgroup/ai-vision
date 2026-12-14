# CLI validation record

Final production SHA-256:

- `internal/query/client.go`: `93d87a9871ddb175ea66abbfe8446e6c2d2bba136028be1fc3fe6f637b0a116a`
- `internal/query/preparation.go`: `935f6cc630aff62bfa3052c28fee67db755a838778927f2f8a76a17abf8fc359`

The implementation agent ran `go test -mod=vendor ./... -count=1`: all CLI packages passed (including `internal/cli` 21.333 s, `internal/query` 1.379 s and runtime 36.006 s). This preceded the final transport fix that rejects a canceled/truncated HTTP 200 response instead of returning empty success.

After that fix, the affected `internal/query` and `internal/cli` suites passed again (0.306 s / 14.118 s). An independent reviewer ran `go test -mod=vendor ./internal/query ./internal/cli -count=1` on the final source: PASS (0.310 s / 14.247 s), with a clean whitespace check. Other CLI packages were unchanged after their full-suite pass.

These are recorded command outcomes, not a raw terminal transcript. Tests use local HTTP fixtures. They cover bounded retries, fixed/default time scope, later pages, onboarding, export scope, terminal errors, cancellation, delayed bodies and malformed success. A released/deployed CLI flow was not exercised.
