import path from "path"
import { fileURLToPath } from "node:url"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig, type ProxyOptions } from "vite"
import { loadBuildInfo } from "./scripts/buildInfo"

const currentDir = fileURLToPath(new URL(".", import.meta.url))
const proxyHostMode = process.env.VITE_DEV_API_PRESERVE_HOST
const apiProxy: ProxyOptions = {
  target: process.env.VITE_DEV_API_TARGET || "http://localhost:8000",
  changeOrigin: proxyHostMode !== "1",
  configure(proxy) {
    if (proxyHostMode !== "loopback") return
    proxy.on("proxyReq", (proxyRequest, request) => {
      const host = request.headers.host
      if (host && /^(?:localhost|127\.0\.0\.1)(?::[0-9]+)?$/i.test(host)) {
        proxyRequest.setHeader("Host", host)
      }
    })
  },
}

// https://vite.dev/config/
export default defineConfig(() => ({
  define: {
    __AIVISION_BUILD_INFO__: JSON.stringify(
      loadBuildInfo(currentDir, process.env.AIVISION_BUILD_INFO_BASE64)
    ),
  },
  base: "/",
  build: {
    assetsDir: "assets",
    outDir: path.resolve(currentDir, "../dist"),
  },
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(currentDir, "./src"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5174,
    proxy: {
      "/api": apiProxy,
      "/openapi": apiProxy,
      "/project/": apiProxy,
    },
  },
}))
