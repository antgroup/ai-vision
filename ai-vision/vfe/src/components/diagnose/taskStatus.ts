import type { TaskStatus } from "./types"

/** Still executing, waiting to execute, or stopping. */
export function isTaskUnfinished(status: TaskStatus | undefined): boolean {
  return (
    status === "pending" ||
    status === "dispatched" ||
    status === "running" ||
    status === "canceling"
  )
}
