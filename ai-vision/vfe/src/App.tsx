import { useSyncExternalStore } from "react"
import { RouterProvider } from "react-router-dom"

import { ThemeProvider } from "@/components/layout/theme-provider"
import { Toaster } from "@/components/ui/sonner"
import { useThemeToggle } from "@/hooks/use-theme-toggle"
import { router } from "@/router"

const systemColorScheme = "(prefers-color-scheme: dark)"

function subscribeToSystemTheme(onChange: () => void) {
  const media = window.matchMedia(systemColorScheme)
  media.addEventListener("change", onChange)
  return () => media.removeEventListener("change", onChange)
}

function getSystemTheme() {
  return window.matchMedia(systemColorScheme).matches ? "dark" : "light"
}

function getLinkTheme() {
  const { location, matches } = router.state
  if (!matches.some(({ route }) => route.handle?.allowLinkTheme === true))
    return

  const theme = new URLSearchParams(location.search).get("theme")
  if (theme === "light" || theme === "dark" || theme === "system") return theme
}

function AppRoutes() {
  useThemeToggle()

  return <RouterProvider router={router} />
}

export function App() {
  const linkTheme = useSyncExternalStore(router.subscribe, getLinkTheme)
  const systemTheme = useSyncExternalStore(
    subscribeToSystemTheme,
    getSystemTheme
  )
  // next-themes keeps forced themes fixed across system appearance changes.
  const forcedTheme = linkTheme === "system" ? systemTheme : linkTheme

  return (
    <ThemeProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      disableTransitionOnChange
      forcedTheme={forcedTheme}
    >
      <AppRoutes />
      <Toaster
        position="bottom-right"
        {...(forcedTheme ? { theme: forcedTheme } : {})}
      />
    </ThemeProvider>
  )
}

export default App
