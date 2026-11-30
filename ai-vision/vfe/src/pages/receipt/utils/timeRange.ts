/** The full local calendar month used by Usage receipts. */
export function getReceiptMonth(now = new Date()): {
  from: string
  to: string
} {
  const year = now.getFullYear()
  const month = now.getMonth()
  const start = new Date(year, month, 1)
  const end = new Date(year, month + 1, 0, 23, 59, 59)

  return { from: start.toISOString(), to: end.toISOString() }
}
