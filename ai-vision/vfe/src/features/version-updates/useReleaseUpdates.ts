import { useEffect, useSyncExternalStore } from "react"

import { useUser } from "@/contexts/UserContext"
import { parseReleaseResponse, type ReleaseState } from "./releaseInfo"

const idle: ReleaseState = { status: "idle", latest: null, checked_at: null }
const initial = {
  auto: true,
  ignoredVersion: null as string | null,
  release: idle,
}
const subscribeToNothing = () => () => {}
const initialSnapshot = () => initial

function stored(key: string): string | null | undefined {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return undefined
  }
}

function save(key: string, value: string): boolean {
  try {
    window.localStorage.setItem(key, value)
    return true
  } catch {
    return false
  }
}

function catalogRevision(encoded: string | null | undefined): string | null {
  if (!encoded) return null
  try {
    const value = JSON.parse(encoded)
    return (
      value.revision ??
      JSON.stringify([
        value.day,
        value.release?.checked_at,
        value.release?.status,
        value.release?.latest?.version,
      ])
    )
  } catch {
    return null
  }
}

function recordsOf(release: ReleaseState) {
  return release.releases ?? (release.latest ? [release.latest] : undefined)
}

function historyOnly(release: ReleaseState): ReleaseState {
  return {
    ...idle,
    latest: release.latest,
    releases: recordsOf(release),
    checked_at: release.checked_at,
    truncated: release.truncated,
  }
}

let activeUser: string | undefined
let activeStore: UpdateStore | null = null

class UpdateStore {
  private readonly prefix: string
  private state = initial
  private checkedOn = ""
  private cacheValue: string | null = null
  private unsavedPreferences = new Map<string, string>()
  private pending: {
    controller: AbortController
    before: ReleaseState
    automatic: boolean
  } | null = null
  private listeners = new Set<() => void>()

  constructor(user: string) {
    this.prefix = "ai-vision:release-updates:v1:" + user + ":"
    this.syncFromStorage()
  }

  snapshot = () => this.state
  private set(next: Partial<typeof initial>) {
    this.state = { ...this.state, ...next }
    this.listeners.forEach((notify) => notify())
  }

  private persistPreference(key: string, value: string) {
    if (save(this.prefix + key, value)) this.unsavedPreferences.delete(key)
    else this.unsavedPreferences.set(key, value)
  }

  private syncFromStorage() {
    const auto =
      this.unsavedPreferences.get("auto") ?? stored(this.prefix + "auto")
    if (auto !== undefined && this.state.auto !== (auto !== "off"))
      this.setAuto(auto !== "off", false)
    const ignored =
      this.unsavedPreferences.get("ignored") ?? stored(this.prefix + "ignored")
    if (ignored !== undefined && this.state.ignoredVersion !== ignored)
      this.set({ ignoredVersion: ignored })
    this.readCache()
    this.expireResult()
  }

  private expireResult() {
    if (
      this.checkedOn &&
      this.checkedOn !== new Date().toDateString() &&
      !this.pending &&
      this.state.release.status !== "idle"
    )
      this.set({ release: historyOnly(this.state.release) })
  }

  private readCache() {
    try {
      if (this.pending) return
      const catalog = stored(this.prefix + "result")
      const failure = stored(this.prefix + "failure")
      const previous = catalog ? JSON.parse(catalog) : null
      const failed = failure ? JSON.parse(failure) : null
      // A failure describes the catalog visible when its request started.
      // A success in another tab independently supersedes that failure.
      const useFailure = failed && failed.after === catalogRevision(catalog)
      const encoded = useFailure ? failure : catalog
      if (!encoded || this.cacheValue === encoded) return
      const value = useFailure ? failed : previous
      if (!value || typeof value.day !== "string") return
      const release = parseReleaseResponse({ code: 0, data: value.release })
      const savedHistory =
        useFailure && previous?.release?.status === "available"
          ? previous.release
          : (value.history ?? previous?.history)
      if (
        (release.status === "unavailable" || release.status === "disabled") &&
        savedHistory
      ) {
        const history = parseReleaseResponse({ code: 0, data: savedHistory })
        release.latest = history.latest
        release.releases = history.releases
        release.truncated = history.truncated
      }
      this.cacheValue = encoded
      this.checkedOn = value.day
      this.set({
        release:
          this.checkedOn === new Date().toDateString()
            ? release
            : historyOnly(release),
      })
    } catch {
      /* An unreadable browser cache can be fetched again. */
    }
  }

  private onStorage = (event: StorageEvent) => {
    if (event.key === this.prefix + "auto") {
      this.unsavedPreferences.delete("auto")
      this.setAuto(event.newValue !== "off", false)
    }
    if (event.key === this.prefix + "ignored") {
      this.unsavedPreferences.delete("ignored")
      this.set({ ignoredVersion: event.newValue })
    }
    if (
      event.key === this.prefix + "result" ||
      event.key === this.prefix + "failure"
    )
      this.readCache()
  }

  subscribe = (listener: () => void) => {
    if (!this.listeners.size) {
      window.addEventListener("storage", this.onStorage)
      this.syncFromStorage()
    }
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
      if (!this.listeners.size) {
        window.removeEventListener("storage", this.onStorage)
        this.cancel()
      }
    }
  }

  private cancel() {
    if (!this.pending) return
    const { controller, before } = this.pending
    this.pending = null
    controller.abort()
    this.set({ release: before })
    this.readCache()
    this.expireResult()
  }

  setAuto = (enabled: boolean, persist = true) => {
    if (persist) this.persistPreference("auto", enabled ? "on" : "off")
    if (!enabled && this.pending?.automatic) this.cancel()
    this.set({ auto: enabled })
  }

  ignore = (version: string) => {
    this.persistPreference("ignored", version)
    this.set({ ignoredVersion: version })
  }

  refreshDay(allowAutomatic: boolean) {
    this.expireResult()
    if (
      allowAutomatic &&
      this.state.auto &&
      this.checkedOn !== new Date().toDateString()
    )
      void this.check(true)
  }

  async check(automatic = false) {
    if (this.pending) return
    this.readCache()
    const startingRevision = catalogRevision(stored(this.prefix + "result"))
    const controller = new AbortController()
    const before = this.state.release
    this.pending = { controller, before, automatic }
    this.set({ release: { ...historyOnly(before), status: "loading" } })
    const timeout = setTimeout(() => controller.abort(), 20_000)
    let release: ReleaseState
    try {
      const response = await fetch("/api/v1/releases?view=history", {
        credentials: "same-origin",
        cache: "no-store",
        headers: { Accept: "application/json" },
        signal: controller.signal,
      })
      if (!response.ok) throw new Error("Release history unavailable")
      release = parseReleaseResponse(await response.json())
    } catch {
      release = {
        ...idle,
        status: "unavailable",
        checked_at: new Date().toISOString(),
      }
    } finally {
      clearTimeout(timeout)
    }
    if (this.pending?.controller !== controller || activeStore !== this) return
    this.pending = null
    this.checkedOn = new Date().toDateString()
    const records = recordsOf(before)
    const history =
      (release.status === "unavailable" || release.status === "disabled") &&
      records?.length
        ? {
            status: "available",
            releases: records,
            latest: before.latest,
            checked_at: before.checked_at,
            truncated: before.truncated,
          }
        : undefined
    const failed =
      release.status === "unavailable" || release.status === "disabled"
    const encoded = JSON.stringify({
      day: this.checkedOn,
      release,
      ...(failed
        ? { after: startingRevision }
        : { revision: Date.now().toString(36) + Math.random().toString(36) }),
    })
    if (save(this.prefix + (failed ? "failure" : "result"), encoded))
      this.cacheValue = encoded
    this.set({
      release: history
        ? {
            ...release,
            latest: history.latest,
            releases: history.releases,
            truncated: history.truncated,
          }
        : release,
    })
    if (failed) this.readCache()
  }
}

function userStore(id: string | undefined) {
  if (!id) return null
  if (activeUser !== id) {
    activeUser = id
    activeStore = new UpdateStore(id)
  }
  return activeStore
}

export function useReleaseUpdates({
  enabled,
}: {
  enabled: boolean | undefined
}) {
  const { user } = useUser()
  const store = userStore(user?.user_uuid)
  const state = useSyncExternalStore(
    store?.subscribe ?? subscribeToNothing,
    store?.snapshot ?? initialSnapshot,
    initialSnapshot
  )
  useEffect(() => {
    if (!store) return
    const check = () =>
      store.refreshDay(
        enabled === true && document.visibilityState !== "hidden"
      )
    let timer: number
    function atMidnight() {
      const tomorrow = new Date()
      tomorrow.setHours(24, 0, 0, 0)
      timer = window.setTimeout(
        () => {
          check()
          atMidnight()
        },
        Math.max(1, tomorrow.getTime() - Date.now())
      )
    }
    store.refreshDay(enabled === true)
    atMidnight()
    window.addEventListener("focus", check)
    document.addEventListener("visibilitychange", check)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener("focus", check)
      document.removeEventListener("visibilitychange", check)
    }
  }, [enabled, store, state.auto])
  const release =
    enabled === false
      ? { ...historyOnly(state.release), status: "disabled" as const }
      : state.release
  return {
    release,
    auto: state.auto,
    ignoredVersion: state.ignoredVersion,
    setAuto: (value: boolean) => {
      if (enabled !== false) store?.setAuto(value)
    },
    ignore: (version: string) => store?.ignore(version),
    check: () => {
      if (enabled !== false) void store?.check()
    },
  }
}
