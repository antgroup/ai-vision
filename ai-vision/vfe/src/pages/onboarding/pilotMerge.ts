import {
  pilotPolicyIds,
  pilotProjectId,
  protectQoderIdea,
} from "./pilotSetup.ts"

type Section = Record<string, unknown>
const prefix = "X-AIVision-Pilot-"

export class PilotMergeError extends Error {
  readonly app?: string

  constructor(message: string, app?: string) {
    super(message)
    this.app = app
  }
}

function object(value: unknown): Section {
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new PilotMergeError("invalid")
  return value as Section
}

function section(parent: Section, name: string) {
  if (!Object.hasOwn(parent, name)) parent[name] = {}
  return object(parent[name])
}

function headers(parent: Section) {
  const entries = section(parent, "headers")
  for (const [name, value] of Object.entries(entries)) {
    if (typeof value !== "string") throw new PilotMergeError("invalid")
    if (
      /^authorization$/i.test(name) ||
      (/^x-aivision-pilot-/i.test(name) && !name.startsWith(prefix))
    )
      throw new PilotMergeError("binding")
  }
  return entries
}

function project(value: unknown) {
  if (typeof value === "string" && value.startsWith("Basic ")) {
    try {
      const match =
        /^([a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}):[\x21-\x7e]+$/i.exec(
          atob(value.slice(6))
        )
      if (match) return match[1].toLowerCase()
    } catch {
      throw new PilotMergeError("binding")
    }
  }
  throw new PilotMergeError("binding")
}

function parseConfig(text: string) {
  try {
    const parsed = object(
      JSON.parse(text, (_key, value) => {
        if (
          typeof value === "number" &&
          (!Number.isFinite(value) ||
            (Number.isInteger(value) && !Number.isSafeInteger(value)))
        )
          throw new PilotMergeError("invalid")
        return value
      })
    )
    if (
      Object.keys(parsed).length &&
      ![
        "agents",
        "otlpTrace",
        "http",
        "collectTrace",
        "collectLog",
        "cms",
      ].some((key) => Object.hasOwn(parsed, key))
    )
      throw new PilotMergeError("invalid")
    const tokens = (input: string) =>
      input.match(/"(?:[^"\\]|\\.)*"\s*:/g)?.length
    if (tokens(text) !== tokens(JSON.stringify(parsed)))
      throw new PilotMergeError("invalid")
    return parsed
  } catch {
    throw new PilotMergeError("invalid")
  }
}

function httpEnabled(http: Section) {
  return http.enabled === undefined ? Boolean(http.url) : http.enabled === true
}

function contentOnly(entry?: Section) {
  return (
    entry?.captureMessageContent === false && Object.keys(entry).length === 1
  )
}

const appNames = new Map(
  Object.entries({
    codex: "Codex",
    opencode: "OpenCode",
    "claude-code": "Claude Code",
    qoder: "Qoder",
    "qoder-idea": "Qoder (JetBrains)",
    "cursor-cli": "Cursor CLI",
    "qoder-cn": "Qoder CN",
    "qoder-work": "QoderWork",
    "pi-coding-agent": "Pi",
    "hermes-agent": "Hermes Agent",
    workbuddy: "WorkBuddy",
    codebuddy: "CodeBuddy",
    openclaw: "OpenClaw",
    "gemini-cli": "Gemini CLI",
    "antigravity-cli": "Antigravity CLI",
    trae: "TRAE",
  })
)

export function pilotSummary(
  source: string,
  output: string,
  appId: string,
  kept: string[]
) {
  const before = JSON.parse(source.trim() || "{}")
  const after = JSON.parse(output)
  const apps = [
    ...new Set([
      ...pilotPolicyIds(appId),
      ...Object.keys(after.agents).filter((id) => pilotProjectId(id) === appId),
      ...kept,
    ]),
  ]
  const changes = apps.flatMap((name) => {
    const policy = after.agents[name]
    const key = prefix + pilotProjectId(name)
    const protectionOnly = (entry: Section | undefined, route: unknown) =>
      contentOnly(entry) && (route === undefined || name === "qoder-idea")
    if (
      policy?.enabled === false ||
      protectionOnly(policy, after.otlpTrace.headers[key])
    )
      return []
    const previous = before.agents?.[name]
    const linked =
      before.otlpTrace?.headers?.[key] ?? before.http?.headers?.[key]
    const existing =
      !protectionOnly(previous, linked) &&
      previous?.enabled !== false &&
      (previous !== undefined || linked !== undefined)
    const capture =
      after.otlpTrace.captureMessageContent !== false &&
      (policy === undefined || policy.captureMessageContent === true)
    const wasCapturing =
      before.otlpTrace?.captureMessageContent !== false &&
      (previous === undefined || previous.captureMessageContent === true)
    const action = !existing
      ? capture
        ? "addOn"
        : "addOff"
      : capture === wasCapturing
        ? capture
          ? "keepOn"
          : "keepOff"
        : capture
          ? "start"
          : "stop"
    const moved =
      linked !== undefined &&
      project(linked) !== project(after.otlpTrace.headers[key])
    const label =
      appNames.get(name) ??
      (/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(name)
        ? name
            .split("-")
            .map((part) => part[0].toUpperCase() + part.slice(1))
            .join(" ")
        : null)
    return { label, action, moved }
  })
  return {
    changes,
    reporting: httpEnabled(before.http ?? {})
      ? undefined
      : httpEnabled(after.http),
  }
}

export function pilotCaptureEnabled(text: string, app: string) {
  try {
    const root = parseConfig(text)
    const agents = section(root, "agents")
    return (
      section(root, "otlpTrace").captureMessageContent !== false &&
      section(agents, app).captureMessageContent === true
    )
  } catch {
    return false
  }
}

export function mergePilotConfig(
  text: string,
  config: string,
  replaceProject = false,
  captureEdited = false,
  selectedClient?: string
) {
  const root = parseConfig(text)
  const before = JSON.stringify(root)
  const next = JSON.parse(config)
  const added = new Set(
    Object.keys(next.agents).filter((id) => next.agents[id].enabled === true)
  )
  const [key] = Object.keys(next.otlpTrace.headers)
  const credential = next.otlpTrace.headers[key]
  const agents = section(root, "agents")
  const hasReporting = [
    "http",
    "otlpTrace",
    "cms",
    "sls",
    "jsonl",
    "collectTrace",
    "collectLog",
  ].some((name) => Object.hasOwn(root, name))
  const trace = section(root, "otlpTrace")
  const http = section(root, "http")
  const cms = root.cms === undefined ? undefined : object(root.cms)
  const endpoint = next.otlpTrace.endpoint
  const url = new URL("/api/public/pilot/v1/events", endpoint).href
  if (
    (cms?.licenseKey && cms.endpoint && cms.endpoint !== endpoint) ||
    (trace.endpoint !== undefined && trace.endpoint !== endpoint) ||
    (http.url !== undefined && http.url !== url)
  )
    throw new PilotMergeError("destination")
  if (root.collectTrace === false) throw new PilotMergeError("disabled")
  for (const value of [
    root.collectTrace,
    http.enabled,
    trace.captureMessageContent,
    ...Object.values(agents).map((agent) => object(agent).captureMessageContent),
  ]) {
    if (value !== undefined && typeof value !== "boolean")
      throw new PilotMergeError("invalid")
  }
  const otlp = headers(trace)
  const routes = http.headers === undefined ? {} : headers(http)
  for (const table of [otlp, routes]) {
    if (
      Object.hasOwn(table, key) &&
      project(table[key]) !== project(credential) &&
      !replaceProject
    )
      throw new PilotMergeError("project")
  }
  // Stopping collection removes route headers but leaves the destination
  // and content policies. Any remaining route still needs a valid binding.
  const sameDestination = trace.endpoint === endpoint || http.url === url
  const apps = new Set(
    Object.keys(agents).filter(
      (name) => !sameDestination || !contentOnly(object(agents[name]))
    )
  )
  for (const table of [otlp, routes]) {
    for (const header of Object.keys(table)) {
      if (!header.startsWith(prefix)) continue
      const name = header.slice(prefix.length)
      if (
        !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(name) ||
        pilotProjectId(name) !== name
      )
        throw new PilotMergeError("binding")
      for (const id of pilotPolicyIds(name)) apps.add(id)
    }
  }
  const kept = [...apps].filter((name) => {
    if (added.has(name)) return false
    if (!Object.hasOwn(agents, name)) return true
    const enabled = object(agents[name]).enabled
    if (enabled !== undefined && typeof enabled !== "boolean")
      throw new PilotMergeError("invalid")
    return enabled !== false
  })
  root.collectTrace = true
  const projectId = key.slice(prefix.length)
  const selected =
    selectedClient ??
    (Object.hasOwn(next.agents, projectId)
      ? projectId
      : Object.keys(next.agents)[0])
  // Both installers list Codex and OpenCode even when only one is selected.
  // Do not infer first setup from a partial file that omits the other client.
  const others = Object.keys(agents).filter((id) => id !== selected)
  const firstConnection =
    !hasReporting &&
    Object.hasOwn(agents, selected) &&
    object(agents[selected]).enabled === true &&
    others.length > 0 &&
    (selected !== "codex" || others.includes("opencode")) &&
    (selected !== "opencode" || others.includes("codex")) &&
    others.every((id) => object(agents[id]).enabled === false)
  const disabled = new Set<string>()
  for (const name of added) {
    if (name === selected || !Object.hasOwn(agents, name)) continue
    const current = object(agents[name])
    if (current.enabled === false) disabled.add(name)
  }
  const existingProject = Object.keys(agents).some(
    (name) =>
      apps.has(name) && pilotProjectId(name) === pilotProjectId(selected)
  )
  for (const name of kept) {
    if (pilotProjectId(name) !== projectId || !Object.hasOwn(agents, name))
      continue
    object(agents[name]).captureMessageContent ??= false
  }
  if (!captureEdited) {
    for (const name of added) {
      if (disabled.has(name)) continue
      if (!apps.has(name) || !Object.hasOwn(agents, name)) {
        if (existingProject && name !== selected)
          next.agents[name].captureMessageContent = false
        continue
      }
      const existing = object(agents[name]).captureMessageContent
      next.agents[name].captureMessageContent =
        trace.captureMessageContent !== false && existing === true
    }
  }
  const applied = new Set<string>()
  for (const name of added) {
    if (disabled.has(name)) continue
    Object.assign(section(agents, name), next.agents[name])
    applied.add(name)
  }
  trace.endpoint = endpoint
  otlp[key] = credential
  const captureWasOff = trace.captureMessageContent === false
  if ([...applied].some((name) => next.agents[name].captureMessageContent)) {
    if (captureWasOff) {
      for (const name of kept)
        section(agents, name).captureMessageContent = false
    }
    trace.captureMessageContent = true
  } else if (
    kept.every(
      (name) =>
        Object.hasOwn(agents, name) &&
        object(agents[name]).captureMessageContent === false
    )
  ) {
    trace.captureMessageContent = false
  }
  if (
    trace.captureMessageContent !== false &&
    (applied.has("qoder") || (captureWasOff && kept.includes("qoder"))) &&
    !Object.hasOwn(agents, "qoder-idea")
  ) {
    protectQoderIdea(agents)
    kept.push("qoder-idea")
  }
  if (firstConnection) {
    for (const [name, policy] of Object.entries(next.agents)) {
      if (!Object.hasOwn(agents, name) && contentOnly(object(policy)))
        agents[name] = policy
    }
  }
  http.enabled = firstConnection || httpEnabled(http)
  if (http.enabled || Object.hasOwn(routes, key)) routes[key] = credential
  const projects = new Set(kept.map(pilotProjectId))
  for (const name of projects) {
    const header = prefix + name
    if (otlp[header] === undefined && http.url === url)
      otlp[header] = routes[header]
    try {
      const id = project(otlp[header])
      if (!http.enabled) continue
      routes[header] ??= otlp[header]
      if (project(routes[header]) !== id) throw new PilotMergeError("binding")
    } catch {
      throw new PilotMergeError("binding", name)
    }
  }
  if (http.enabled) {
    http.url = url
    http.headers = routes
  }
  const changed = before !== JSON.stringify(root)
  return {
    changed,
    output: changed ? JSON.stringify(root, null, 2) + "\n" : text,
    kept,
  }
}
