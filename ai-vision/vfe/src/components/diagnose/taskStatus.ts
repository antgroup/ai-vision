import type { TaskStatus } from "./types"

export function isCanceling(status?: TaskStatus) {
  return status === "cancel_requested" || status === "canceling"
}

export function isActiveTask(status?: TaskStatus) {
  return (
    status === "pending" ||
    status === "dispatched" ||
    status === "running" ||
    isCanceling(status)
  )
}
