import assert from "node:assert/strict"
import { spawnSync } from "node:child_process"
import test from "node:test"
import { verificationCommands } from "../src/pages/about/upgradeVerification.ts"

// Exercise the exact snippet copied by a Bash operator, including jq's exit code.
const shellAvailable = ["bash", "jq"].every(
  (tool) => spawnSync(tool, ["--version"]).status === 0
)

test(
  "copied checks accept a reused backend and report an incomplete rollout",
  {
    skip: !shellAvailable,
  },
  () => {
    const target = "0.6.1"
    const component = {
      component: "aivision-be",
      product_version: "0.6.0",
      component_version: "0.6.0",
      source_sha: "a".repeat(40),
      build_id: "older.1",
      built_at: "2026-11-25T00:00:00Z",
      target_channel: "stable",
      dirty: false,
    }
    function verify(actual: unknown, expected: unknown) {
      const response = {
        code: 0,
        data: { scope: "responding_instance", backend: actual, expected },
      }
      return spawnSync(
        "bash",
        [
          "-c",
          'curl() { printf "%s\\n" "$FIXTURE"; }\n' +
            verificationCommands(target),
        ],
        {
          input: "http://localhost\n",
          encoding: "utf8",
          env: { ...process.env, FIXTURE: JSON.stringify(response) },
        }
      )
    }
    const expected = {
      product_version: target,
      components: { "aivision-be": component },
    }
    const ok = verify(component, expected)
    assert.equal(ok.status, 0, ok.stderr)
    assert.match(ok.stdout, /manifest: OK 0\.6\.1\nbackend: OK older\.1/)
    const mixed = verify({ ...component, build_id: "other.2" }, expected)
    assert.notEqual(mixed.status, 0)
    assert.match(mixed.stdout, /manifest: OK/)
    assert.match(mixed.stderr, /backend: responding build/)
    assert.notEqual(
      verify(component, { ...expected, product_version: "0.6.0" }).status,
      0
    )
    assert.notEqual(
      verify(null, { product_version: target, components: {} }).status,
      0
    )
  }
)
