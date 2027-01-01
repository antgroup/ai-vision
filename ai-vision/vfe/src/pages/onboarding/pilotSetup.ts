export type CodexPilotPlatform = "unix" | "windows"
export type PilotGuidePlatform = CodexPilotPlatform | "macos" | "linux"

const latestPilotRelease =
  "https://github.com/alibaba/loongsuite-pilot/releases/latest/download"

export const pilotCheckCommands: Record<CodexPilotPlatform, string> = {
  unix: [
    'export PATH="$HOME/.local/bin:$PATH"',
    "command -v loongsuite-pilot && loongsuite-pilot status",
  ].join("\n"),
  windows: [
    '$env:Path = "$env:USERPROFILE\\.local\\bin;$env:Path"',
    "if (Get-Command loongsuite-pilot) { loongsuite-pilot status }",
  ].join("\n"),
}

type PilotDevice = Pick<
  Navigator,
  "platform" | "userAgent" | "maxTouchPoints"
> & {
  userAgentData?: { platform: string }
}

export function detectPilotEnvironment(
  device: PilotDevice
): "macos" | "linux" | "windows" | "" {
  const platform = device.userAgentData?.platform || device.platform
  const isIPad = platform === "MacIntel" && device.maxTouchPoints > 1
  if (isIPad || /Android|iPhone|iPad|iPod|CrOS/i.test(device.userAgent))
    return ""
  if (/^win/i.test(platform)) return "windows"
  if (/^mac/i.test(platform)) return "macos"
  if (/^(linux|x11)/i.test(platform)) return "linux"
  if (/Windows NT/i.test(device.userAgent)) return "windows"
  if (/Macintosh/i.test(device.userAgent)) return "macos"
  if (/Linux/i.test(device.userAgent)) return "linux"
  return ""
}

export function detectCodexPilotPlatform(
  device: PilotDevice
): CodexPilotPlatform | "" {
  const environment = detectPilotEnvironment(device)
  return environment === "macos" || environment === "linux"
    ? "unix"
    : environment
}

export type PilotEnvironment = "macos" | "linux" | "windows"

const loopbackHosts = new Set(["localhost", "127.0.0.1", "[::1]"])

export function pilotUsesCleartextHttp(deploymentUrl: string) {
  try {
    const url = new URL(deploymentUrl)
    return url.protocol === "http:" && !loopbackHosts.has(url.hostname)
  } catch {
    return false
  }
}

export function pilotTraceEndpoint(deploymentUrl: string, allowHttp = false) {
  let url: URL
  try {
    url = new URL(deploymentUrl)
  } catch {
    return null
  }
  const loopback = loopbackHosts.has(url.hostname)
  if (
    (url.protocol !== "https:" &&
      !(url.protocol === "http:" && (loopback || allowHttp))) ||
    url.username ||
    url.password ||
    url.search ||
    url.hash ||
    url.pathname !== "/"
  )
    return null

  return `${url.origin}/api/public/otel/v1/traces`
}

export function pilotConfigOrigin(
  deploymentUrl: string,
  browserOrigin: string,
  allowSameOriginHttp = false
) {
  if (pilotTraceEndpoint(deploymentUrl)) return deploymentUrl
  const httpEndpoint =
    allowSameOriginHttp && pilotTraceEndpoint(deploymentUrl, true)
  if (httpEndpoint && new URL(httpEndpoint).origin === browserOrigin)
    return deploymentUrl
  if (
    /^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/.test(
      browserOrigin
    ) &&
    pilotTraceEndpoint(browserOrigin)
  ) {
    return browserOrigin
  }
  return null
}

type PilotConfigurationOptions = {
  deploymentUrl: string
  agentId: string
  projectUuid: string
  projectKey: string
  allowHttp?: boolean
  captureMessageContent?: boolean
  supplementalHttp?: boolean
}

const AGENT_ONBOARDING_SOURCE_METADATA_KEY = "onboarding_source"
const AGENT_PILOT_APP_ID_METADATA_KEY = "pilot_app_id"
export type AgentOnboardingSource = "pilot" | "native"

export function agentOnboardingMetadata(
  source: AgentOnboardingSource,
  pilotAppId?: string
) {
  return {
    [AGENT_ONBOARDING_SOURCE_METADATA_KEY]: source,
    ...(source === "pilot" && pilotAppId
      ? { [AGENT_PILOT_APP_ID_METADATA_KEY]: pilotAppId }
      : {}),
  }
}

export function agentRemovalHints(
  metadata: Record<string, unknown> | null | undefined,
  pilotAppId?: string
): { native: boolean; pilot: boolean; pilotAppId?: string } {
  const source = metadata?.[AGENT_ONBOARDING_SOURCE_METADATA_KEY]
  const storedPilotAppId = metadata?.[AGENT_PILOT_APP_ID_METADATA_KEY]
  const resolvedPilotAppId =
    typeof storedPilotAppId === "string" && storedPilotAppId
      ? storedPilotAppId
      : pilotAppId
  if (source === "pilot") {
    return resolvedPilotAppId
      ? { native: false, pilot: true, pilotAppId: resolvedPilotAppId }
      : { native: false, pilot: true }
  }
  if (source === "native") {
    if (typeof storedPilotAppId === "string" && storedPilotAppId) {
      return { native: true, pilot: true, pilotAppId: resolvedPilotAppId }
    }
    return { native: true, pilot: false }
  }
  return resolvedPilotAppId
    ? { native: true, pilot: true, pilotAppId: resolvedPilotAppId }
    : { native: true, pilot: true }
}

const sharedPolicies = new Map([
  ["qoder", "qoder-idea"],
  ["cursor", "cursor-cli"],
])

export function pilotProjectId(id: string) {
  for (const [project, output] of sharedPolicies) {
    if (id === output) return project
  }
  return id
}

export function pilotPolicyIds(id: string) {
  if (id === "qoder") return [id]
  return pilotProjectPolicyIds(id)
}

export function pilotProjectPolicyIds(id: string) {
  const project = pilotProjectId(id)
  const output = sharedPolicies.get(project)
  return output ? [project, output] : [project]
}

export function protectQoderIdea(agents: Record<string, unknown>) {
  if (Object.hasOwn(agents, "qoder-idea")) return
  agents["qoder-idea"] = { captureMessageContent: false }
}

function pilotAgentPolicies(appId: string, captureMessageContent: boolean) {
  const agents = Object.fromEntries(
    pilotPolicyIds(appId).map((id) => [
      id,
      { enabled: true, captureMessageContent },
    ])
  )
  if (appId === "qoder" && captureMessageContent) protectQoderIdea(agents)
  return agents
}

function pilotConfigurationParts({
  deploymentUrl,
  agentId: appId,
  projectUuid,
  projectKey,
  allowHttp = false,
}: PilotConfigurationOptions) {
  const endpoint = pilotTraceEndpoint(deploymentUrl, allowHttp)
  if (
    !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(appId) ||
    !endpoint ||
    !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(projectUuid) ||
    !/^[\x21-\x7e]+$/.test(projectKey) ||
    projectKey.includes(":")
  )
    return null
  return {
    endpoint,
    origin: new URL(endpoint).origin,
    headers: {
      [`X-AIVision-Pilot-${pilotProjectId(appId)}`]: `Basic ${btoa(`${projectUuid}:${projectKey}`)}`,
    },
  }
}

export function pilotConfiguration(options: PilotConfigurationOptions) {
  const parts = pilotConfigurationParts(options)
  if (!parts) return null
  const {
    agentId: appId,
    captureMessageContent = false,
    supplementalHttp = false,
  } = options
  const { endpoint, origin, headers } = parts
  return JSON.stringify(
    {
      collectLog: false,
      collectTrace: true,
      cms: { enabled: false },
      agents: pilotAgentPolicies(appId, captureMessageContent),
      http: supplementalHttp
        ? {
            enabled: true,
            url: `${origin}/api/public/pilot/v1/events`,
            headers,
          }
        : { enabled: false },
      otlpTrace: {
        endpoint,
        headers,
        captureMessageContent,
      },
    },
    null,
    2
  )
}

/** Use the same policy generator before a setup credential is available. */
export function pilotConfigurationPreview({
  deploymentUrl,
  ...options
}: Omit<PilotConfigurationOptions, "deploymentUrl" | "projectKey"> & {
  deploymentUrl?: string | null
}) {
  const previewOrigin = "https://example.invalid"
  const previewKey = "<PROJECT_KEY>"
  return pilotConfiguration({
    ...options,
    deploymentUrl: deploymentUrl || previewOrigin,
    projectKey: previewKey,
  })
    ?.replaceAll(
      btoa(`${options.projectUuid}:${previewKey}`),
      "<BASE64_AGENT_UUID_AND_PROJECT_KEY>"
    )
    .replaceAll(previewOrigin, "<AI_VISION_ORIGIN>")
}

export const pilotInstallCommands: Record<CodexPilotPlatform, string> = {
  unix: `curl -fsSL ${latestPilotRelease}/installer.sh -o /tmp/loongsuite-pilot-installer.sh && bash /tmp/loongsuite-pilot-installer.sh install --package-url ${latestPilotRelease}/loongsuite-pilot.tar.gz`,
  windows: [
    '$installer = "$env:TEMP\\loongsuite-pilot-installer.ps1"',
    "Invoke-WebRequest `",
    `  -Uri "${latestPilotRelease}/installer.ps1" \``,
    "  -OutFile $installer",
    `powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer install -PackageUrl "${latestPilotRelease}/loongsuite-pilot.zip"`,
  ].join("\n"),
}
