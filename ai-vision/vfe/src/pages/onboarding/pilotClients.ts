export type PilotClient = { id: string; client: string } & Record<
  "darwin" | "linux" | "win32",
  "supported" | "unsupported" | "unverified"
>

function clientOwner(row: PilotClient) {
  if (row.id === "qoder-jetbrains") return "qoder"
  if (row.id === "cursor-cli") return "cursor"
  if (row.id === "codebuddy-ide" && row.client.includes("International"))
    return "codebuddy-ide-intl"
  return row.id
}

export function clientOptions(
  rows: PilotClient[],
  variants: { product: string; label: string; appId?: string }[],
  platform: "unix" | "macos" | "linux" | "windows",
  supported: readonly string[]
) {
  return variants.flatMap(({ product, label, appId }) => {
    const clients = rows.filter((row) => clientOwner(row) === appId)
    if (!clients.length) return [{ product, label, clientId: appId }]
    return clients
      .filter((row) => {
        if (platform === "windows") return row.win32 === "supported"
        if (platform === "linux") return row.linux === "supported"
        if (platform === "macos") return row.darwin === "supported"
        return (
          (!supported.includes("macos") || row.darwin === "supported") &&
          (!supported.includes("linux") || row.linux === "supported")
        )
      })
      .map((row) => ({ product, label: row.client, clientId: row.id }))
  })
}
