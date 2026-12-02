// The version API observes the responding backend. The open browser verifies
// its own frontend bundle against the other component in the same manifest.
export function verificationCommands(version: string): string {
  return [
    "(",
    "set -o pipefail",
    "read -r -p 'AIV_BASE_URL: ' AIV_BASE_URL || exit 1",
    ': "${AIV_BASE_URL:?}"',
    'curl -fsS "${AIV_BASE_URL%/}/api/v1/version" |',
    `jq -ser --arg target '${version}' '`,
    "  def build: {component, product_version, component_version, source_sha, build_id, built_at, target_channel, dirty};",
    '  if length != 1 or .[0].code != 0 or .[0].data.scope != "responding_instance"',
    '  then error("version endpoint: invalid response") else .[0].data end |',
    '  if .expected.product_version != $target then error("manifest: expected " + $target) else',
    '    ("manifest: OK " + $target),',
    '    (.expected.components["aivision-be"] as $want |',
    '     if $want.component == "aivision-be" and $want.dirty == false and',
    '        ([$want.product_version, $want.source_sha, $want.build_id, $want.built_at, $want.target_channel] | all(type == "string" and length > 0)) and',
    "        (.backend | build) == ($want | build)",
    '     then "backend: OK " + $want.build_id',
    '     else error("backend: responding build does not match the target manifest") end)',
    "  end'",
    ")",
  ].join("\n")
}
