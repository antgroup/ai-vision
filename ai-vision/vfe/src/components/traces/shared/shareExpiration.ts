import { z } from "zod"

const expirationTimestamp = z.iso.datetime({ offset: true })

export function formatShareExpiration(value: unknown, locale?: string) {
  const result = expirationTimestamp.safeParse(value)
  if (!result.success) return null

  return new Date(result.data).toLocaleString(locale, { timeZoneName: "short" })
}
