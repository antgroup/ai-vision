import { useEffect, useState } from "react"
import { parseVersionObservation, type BackendState } from "./versionInfo"

export function useVersionObservation(view?: "checkout") {
  const [backend, setBackend] = useState<BackendState>({
    status: "loading",
    observation: null,
  })
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let active = true
    const controller = new AbortController()
    const timeout = setTimeout(() => controller.abort(), 10_000)
    async function readBackend() {
      try {
        const url =
          view === "checkout"
            ? "/api/v1/version?view=checkout"
            : "/api/v1/version"
        const response = await fetch(url, {
          credentials: "same-origin",
          cache: "no-store",
          headers: { Accept: "application/json" },
          signal: controller.signal,
        })
        if (!response.ok) throw new Error("Version request failed")
        const observation = parseVersionObservation(await response.json())
        if (active) setBackend({ status: "ready", observation })
      } catch {
        if (active) setBackend({ status: "unavailable", observation: null })
      } finally {
        clearTimeout(timeout)
      }
    }
    void readBackend()
    return () => {
      active = false
      clearTimeout(timeout)
      controller.abort()
    }
  }, [revision, view])
  function refreshBackend() {
    setBackend({ status: "loading", observation: null })
    setRevision((value) => value + 1)
  }
  return { backend, refreshBackend }
}
