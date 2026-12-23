export type PilotClient = { id: string; client: string } & Record<
  "darwin" | "linux" | "win32",
  "supported" | "unsupported" | "unverified"
>

export type PilotClientVariant = {
  product: string
  label: string
  appId?: string
  platforms?: readonly string[]
}

function clientOwner(row: PilotClient) {
  if (row.id === "qoder-jetbrains") return "qoder"
  if (row.id === "cursor-cli") return "cursor"
  if (row.id === "codebuddy-ide" && row.client.includes("International"))
    return "codebuddy-ide-intl"
  return row.id
}

export function clientOptions(
  rows: PilotClient[],
  variants: PilotClientVariant[],
  platform: "unix" | "macos" | "linux" | "windows",
  supported: readonly string[]
) {
  return variants.flatMap(({ product, label, appId, platforms }) => {
    const allowed = platforms ?? supported
    if (platform === "windows" && !allowed.includes("windows")) return []
    if (platform === "linux" && !allowed.includes("linux")) return []
    if (platform === "macos" && !allowed.includes("macos")) return []
    if (
      platform === "unix" &&
      !allowed.includes("macos") &&
      !allowed.includes("linux")
    )
      return []
    const clients = rows.filter((row) => clientOwner(row) === appId)
    if (!clients.length) return [{ product, label, clientId: appId }]
    return clients
      .filter((row) => {
        if (platform === "windows") return row.win32 === "supported"
        if (platform === "linux") return row.linux === "supported"
        if (platform === "macos") return row.darwin === "supported"
        return (
          (!allowed.includes("macos") || row.darwin === "supported") &&
          (!allowed.includes("linux") || row.linux === "supported")
        )
      })
      .map((row) => ({ product, label: row.client, clientId: row.id }))
  })
}

export function pilotPlatformChoices(
  rows: PilotClient[],
  variants: PilotClientVariant[],
  supported: readonly string[]
): ("unix" | "macos" | "linux" | "windows")[] {
  const choices = (platform: "macos" | "linux" | "windows") =>
    clientOptions(rows, variants, platform, supported)
      .map(
        ({ product, label, clientId }) =>
          `${product}\0${label}\0${clientId ?? ""}`
      )
      .sort()
  const macos = choices("macos")
  const linux = choices("linux")
  const windows = choices("windows")
  const result: ("unix" | "macos" | "linux" | "windows")[] = []
  if (macos.length && linux.length) {
    if (
      macos.length === linux.length &&
      macos.every((choice, index) => choice === linux[index])
    )
      result.push("unix")
    else result.push("macos", "linux")
  } else if (macos.length) result.push("macos")
  else if (linux.length) result.push("linux")
  if (windows.length) result.push("windows")
  return result
}
