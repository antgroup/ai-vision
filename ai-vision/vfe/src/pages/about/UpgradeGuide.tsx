import { useId, useState, type RefObject } from "react"
import { useTranslation } from "react-i18next"
import { ChevronDown, Copy, ExternalLink } from "lucide-react"

import { Button } from "@/components/ui/button"
import { writeClipboardText } from "@/lib/clipboard"
import type { ReleaseInfo } from "@/features/version-updates/releaseInfo"

const modes = [
  "auto",
  "personal",
  "docker",
  "compose",
  "kubernetes",
  "custom",
] as const
type Mode = (typeof modes)[number]
type Step = { text: string; code?: string; fallback?: string }

const refs =
  "https://github.com/ob-labs/ai-vision-skills/blob/main/skills/aivision-deploy/reference/"
const guides: Record<Mode, string> = {
  auto: "https://github.com/ob-labs/ai-vision-skills/blob/main/skills/aivision-deploy/SKILL.md",
  personal: refs + "all-in-one.md#stop-restart-or-recreate",
  docker: refs + "upgrade.md",
  compose: refs + "upgrade.md",
  kubernetes: refs + "kubernetes.md",
  custom:
    "https://github.com/antgroup/ai-vision/blob/develop/docs/deployment/README.md",
}
const cliPlatforms = [
  ["Linux/x86_64", "aiv-linux-x64.tar.gz"],
  ["Linux/aarch64|Linux/arm64", "aiv-linux-arm64.tar.gz"],
  ["Darwin/x86_64", "aiv-darwin-x64.tar.gz"],
  ["Darwin/arm64", "aiv-darwin-arm64.tar.gz"],
] as const

function personalPlatforms(assets: Set<string>) {
  return ["amd64", "arm64"].filter((arch) =>
    [
      "install-all-in-one.py",
      arch === "amd64"
        ? "all-in-one-manifest.json"
        : "all-in-one-manifest-arm64.json",
      arch === "amd64" ? "aiv-linux-x64.tar.gz" : "aiv-linux-arm64.tar.gz",
      `aiv-all-in-one-linux-${arch}.tar.gz`,
    ].every((name) => assets.has(name))
  )
}

function askValue(variable: string) {
  return `read -r -p '${variable}: ' ${variable}`
}

function installerDownloads(release: ReleaseInfo, asset: string) {
  return [
    '  cd "$setup_dir" &&',
    `  base='https://github.com/antgroup/ai-vision/releases/download/${release.tag_name}' &&`,
    "  curl -fsSLO --proto '=https' \"$base/SHA256SUMS\" &&",
    `  curl -fsSLO --proto '=https' "$base/${asset}" &&`,
    `  awk '$2=="${asset}" {print; n++} END{exit(n!=1)}' SHA256SUMS > installer.sha256 &&`,
    "  if command -v sha256sum >/dev/null; then sha256sum -c installer.sha256; else shasum -a 256 -c installer.sha256; fi &&",
  ]
}

function installCLI(release: ReleaseInfo) {
  return [
    '( setup_dir="$(mktemp -d)" &&',
    "  trap 'rm -rf \"$setup_dir\"' EXIT &&",
    ...installerDownloads(release, "install-aiv.sh"),
    `  sh ./install-aiv.sh --repository antgroup/ai-vision --version '${release.tag_name}' --install-dir "$HOME/.local/bin"`,
    ') && export PATH="$HOME/.local/bin:$PATH" && aiv --version',
  ].join("\n")
}

function personalTrialCommands(release: ReleaseInfo, platforms: string[]) {
  return [
    '( setup_dir="$(mktemp -d)" &&',
    "  trap 'rm -rf \"$setup_dir\"' EXIT &&",
    '  case "$(uname -s)/$(uname -m)" in',
    ...platforms.map((arch) =>
      arch === "amd64"
        ? "    Linux/x86_64) ;;"
        : "    Linux/aarch64|Linux/arm64) ;;"
    ),
    '    *) echo "No published All-in-One package for this host" >&2; exit 1 ;;',
    "  esac &&",
    ...installerDownloads(release, "install-all-in-one.py"),
    ...["AIV_NEW_NAME", "AIV_NEW_WEB_PORT", "AIV_NEW_OTLP_PORT"].map(
      (variable) => "  " + askValue(variable) + " &&"
    ),
    `  python3 install-all-in-one.py --tag '${release.tag_name}' \\`,
    '    --name "${AIV_NEW_NAME:?}" --web-port "${AIV_NEW_WEB_PORT:?}" --otlp-port "${AIV_NEW_OTLP_PORT:?}"',
    ")",
  ].join("\n")
}

function prepareLegacyRelease(release: ReleaseInfo, vars: string) {
  return [
    'AIV_RELEASE_DIR="$(mktemp -d)" && (',
    "  set -e",
    '  cd "$AIV_RELEASE_DIR"',
    `  base='https://github.com/antgroup/ai-vision/releases/download/${release.tag_name}'`,
    '  case "$(uname -s)/$(uname -m)" in',
    ...cliPlatforms
      .filter(([, archive]) => release.assets?.includes(archive))
      .map(([host, archive]) => `    ${host}) cli=${archive} ;;`),
    '    *) echo "No published CLI for $(uname -s)/$(uname -m)" >&2; exit 1 ;;',
    "  esac",
    `  files=(release-manifest.json ${vars} "$cli")`,
    '  for f in SHA256SUMS "${files[@]}"; do',
    "    curl -fsSLO --proto '=https' --retry 2 \"$base/$f\"",
    "  done",
    `  python3 - '${release.tag_name}' '${release.version}' "\${files[@]}" <<'PY'`,
    "import hashlib, json, pathlib, sys",
    "tag, version, *files = sys.argv[1:]",
    'rows = [line.split() for line in pathlib.Path("SHA256SUMS").read_text().splitlines()]',
    "for name in files:",
    "    hashes = [r[0] for r in rows if len(r) == 2 and r[1] == name]",
    "    if hashes != [hashlib.sha256(pathlib.Path(name).read_bytes()).hexdigest()]:",
    '        raise SystemExit("SHA-256: " + name)',
    'm = json.loads(pathlib.Path("release-manifest.json").read_text())',
    'if (m.get("source_repository"), m.get("release_tag"), m.get("product_version")) != ("antgroup/ai-vision", tag, version):',
    '    raise SystemExit("release-manifest.json")',
    "PY",
    '  tar -xzf "$cli" aiv',
    `  test "$(./aiv --version)" = 'aiv ${release.version}'`,
    ")",
  ].join("\n")
}

function castCommands(
  mode: "docker" | "compose" | "kubernetes",
  version: string
) {
  const cluster = mode === "kubernetes"
  const selectors = cluster
    ? '--context "${AIV_CONTEXT:?}" --namespace "${AIV_NAMESPACE:?}"'
    : '--namespace "${AIV_NAMESPACE:?}" --workdir "${AIV_WORKDIR:?}"'
  const setup = [
    "(",
    "set +x",
    "set -e",
    ...[
      cluster ? "AIV_CONTEXT" : "AIV_WORKDIR",
      "AIV_NAMESPACE",
      "AIV_PRIVATE_VARS",
    ].map(askValue),
    `selectors=(--target ${mode} ${selectors})`,
  ]
  if (!cluster)
    setup.push(
      askValue("AIV_BLUEPRINT"),
      'if [[ -n ${AIV_BLUEPRINT:-} ]]; then selectors+=(--file "$AIV_BLUEPRINT"); fi'
    )
  return [
    ...setup,
    "unset AIV_VAR_FRONTEND_IMAGE AIV_VAR_FE_IMAGE AIV_VAR_BACKEND_IMAGE AIV_VAR_BE_IMAGE",
    "unset AIV_VAR_INGEST_GATEWAY_IMAGE AIV_VAR_GATEWAY_IMAGE AIV_VAR_DIAGNOSIS_IMAGE AIV_VAR_AGENTLENS_IMAGE",
    "unset AIV_VAR_DATA_BACKEND_IMAGE AIV_VAR_SIGNOZ_IMAGE AIV_VAR_AIVISION_RELEASE_MANIFEST_BASE64",
    'cli="${AIV_RELEASE_DIR:?}/aiv"',
    `test "$("$cli" --version)" = 'aiv ${version}' || exit 1`,
    '"$cli" status "${selectors[@]}" || exit 1',
    'printf "%s\\n" "Verify that the selected resources and persistent storage belong to the existing installation."',
    "if ! read -r -p 'AIV_CONFIRM_EXISTING_NAMESPACE (blank to stop): ' AIV_CONFIRM_EXISTING_NAMESPACE ||",
    '   [[ "$AIV_CONFIRM_EXISTING_NAMESPACE" != "$AIV_NAMESPACE" ]]; then',
    '  printf "%s\\n" "Upgrade stopped. Confirm the original deployment namespace before continuing." >&2',
    '  exit 1',
    'fi',
    '"$cli" gauge "${selectors[@]}" --vars-file "${AIV_PRIVATE_VARS:?}" &&',
    '"$cli" cast "${selectors[@]}" --vars-file "$AIV_PRIVATE_VARS" &&',
    '"$cli" status "${selectors[@]}"',
    ")",
  ].join("\n")
}

function CopyAction({ text, label }: { text: string; label: string }) {
  const { t } = useTranslation(undefined, { keyPrefix: "upgradeGuide" })
  const [copy, setCopy] = useState<{ text: string; ok: boolean } | null>(null)
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={async () => {
          try {
            await writeClipboardText(text)
            setCopy({ text, ok: true })
          } catch {
            setCopy({ text, ok: false })
          }
        }}
      >
        <Copy aria-hidden className="size-3.5" />
        {label}
      </Button>
      {copy?.text === text && (
        <span role="status" className="text-xs text-muted-foreground">
          {t(copy.ok ? "copied" : "copyFailed")}
        </span>
      )}
    </span>
  )
}

function GuideLink({ href, children }: { href: string; children: string }) {
  return (
    <a
      className="inline-flex items-center gap-1 text-sm text-primary underline-offset-4 hover:underline"
      href={href}
      target="_blank"
      rel="noreferrer"
    >
      {children}
      <ExternalLink aria-hidden className="size-3.5" />
    </a>
  )
}

function CommandBlock({ code, label }: { code: string; label: string }) {
  const { t } = useTranslation(undefined, { keyPrefix: "upgradeGuide" })
  return (
    <div className="min-w-0 space-y-1">
      <CopyAction text={code} label={t("copyCommand")} />
      <pre
        tabIndex={0}
        aria-label={label}
        className="max-h-60 max-w-full overflow-auto rounded-md bg-muted p-3 text-xs leading-relaxed [overflow-wrap:anywhere] whitespace-pre-wrap focus-visible:outline-2"
        dir="ltr"
      >
        <code>{code}</code>
      </pre>
    </div>
  )
}

export function UpgradeGuide({
  release,
  detailsRef,
  cached = false,
}: {
  release: ReleaseInfo
  detailsRef?: RefObject<HTMLDetailsElement | null>
  cached?: boolean
}) {
  const { t } = useTranslation(undefined, { keyPrefix: "upgradeGuide" })
  const id = useId()
  const [mode, setMode] = useState<Mode>("auto")
  const [db, setDb] = useState("ce")
  const [method, setMethod] = useState<"agent" | "manual">("agent")

  const team = mode === "docker" || mode === "compose"
  const vars =
    team && db === "seekdb"
      ? "release-seekdb.vars.yaml"
      : "release-images.vars.yaml"
  const assets = new Set(release.assets)
  const platforms = personalPlatforms(assets)
  const archives = cliPlatforms
    .map(([, archive]) => archive)
    .filter((name) => assets.has(name))
  const cliInstaller =
    assets.has("install-aiv.sh") && archives.length ? installCLI(release) : null
  const supported =
    assets.has("SHA256SUMS") &&
    assets.has("release-manifest.json") &&
    (mode === "personal"
      ? platforms.length > 0
      : assets.has(vars) && archives.length > 0)
  const modeLabel =
    t("modes." + mode) +
    (team ? " · " + (db === "ce" ? "OceanBase CE" : "seekdb") : "")
  const steps: Step[] = []
  if (mode === "auto") {
    steps.push(
      { text: t("autoRoute") },
      { text: t("autoSafety") },
      { text: t("verify") }
    )
  } else if (mode === "custom") {
    steps.push({ text: t("customIdentity") }, { text: t("customPath") })
  } else if (!supported) {
    steps.push(
      { text: t("missingAssets") },
      {
        text: t("missingAction"),
        code: `gh release view '${release.tag_name}' --repo antgroup/ai-vision --json assets --jq '.assets[].name'`,
      }
    )
  } else if (mode === "personal") {
    steps.push(
      { text: t("personalLimit") },
      {
        text: t("personalBackup"),
        code:
          "(\n" +
          askValue("AIV_CONTAINER") +
          "\n" +
          "docker inspect --format '{{.State.Health.Status}} {{range .Mounts}}{{.Name}}:{{.Destination}} {{end}}' \"${AIV_CONTAINER:?}\"\n)",
      },
      {
        text: t("personalTrial", { platforms: platforms.join(", ") }),
        code: personalTrialCommands(release, platforms),
      },
      { text: t("personalVerify") }
    )
  } else {
    steps.push(
      { text: t("backup") },
      {
        text: t("prepareRelease", { vars }),
        code: [
          `aiv release prepare --version '${release.tag_name}' --database ${team && db === "seekdb" ? "seekdb" : "ce"} &&`,
          `AIV_RELEASE_DIR="$PWD/aiv-release-v${release.version}"`,
        ].join("\n"),
        fallback: prepareLegacyRelease(release, vars),
      },
      {
        text:
          mode === "kubernetes"
            ? t("clusterConfig", { vars })
            : t("teamConfig", { vars }),
      },
      {
        text:
          mode === "kubernetes" ? t("clusterOverrides") : t("teamOverrides"),
        code: "compgen -e | awk '/^AIV_VAR_/'",
      },
      {
        text:
          mode === "kubernetes" ? t("clusterSelectors") : t("teamSelectors"),
        code: castCommands(mode, release.version),
      },
      { text: t("verify") }
    )
  }
  if (supported && mode !== "custom" && mode !== "auto") {
    steps[steps.length - 1].code =
      "(\n" +
      askValue("AIV_BASE_URL") +
      "\n" +
      `set -o pipefail\n: "\${AIV_BASE_URL:?}"\ncurl -fsS "\${AIV_BASE_URL%/}/api/v1/version" | jq -e --arg target '${release.version}' '.code == 0 and .data.expected.product_version == $target'\n)`
  }

  if (supported && (team || mode === "kubernetes")) {
    steps.push({
      text: t("permanentCli"),
      code: "command -v aiv && aiv --version",
    })
  }
  const formattedSteps = steps
    .map(({ text, code, fallback }, index) =>
      [
        `${index + 1}. ${text}`,
        ...(code ? [code] : []),
        ...(fallback ? [t("legacyPrepare"), fallback] : []),
      ].join("\n")
    )
    .join("\n\n")
  const cachedNotice = cached
    ? [t("cachedNotice", { version: release.version })]
    : []
  const prompt = [
    ...cachedNotice,
    mode === "auto"
      ? t("autoGoal", { tag: release.tag_name })
      : t("agentGoal", { tag: release.tag_name, mode: modeLabel }),
    release.url,
    t("agentScope"),
    guides[mode],
    mode === "personal"
      ? t("agentPersonal")
      : mode === "custom" || (!supported && mode !== "auto")
        ? t("agentUnsupported")
        : t("agentExecute"),
    formattedSteps,
  ].join("\n\n")
  const content =
    method === "agent"
      ? prompt
      : [
          ...cachedNotice,
          release.url,
          t("bashScope"),
          ...(cliInstaller && supported && (team || mode === "kubernetes")
            ? [t("installCLITitle"), t("installCLIText"), cliInstaller]
            : []),
          formattedSteps,
          guides[mode],
        ].join("\n\n")
  return (
    <details ref={detailsRef} className="group scroll-mt-4 rounded-lg border">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 rounded-lg px-4 py-3 text-sm font-medium focus-visible:outline-2">
        {t(cached ? "cachedTitle" : "title", { version: release.version })}
        <ChevronDown
          aria-hidden
          className="size-4 shrink-0 text-muted-foreground transition-transform group-open:rotate-180"
        />
      </summary>
      <div className="space-y-4 border-t p-4">
        {cached && (
          <p className="rounded-md bg-muted p-2.5 text-sm text-muted-foreground">
            {cachedNotice[0]}
          </p>
        )}
        <div className="flex flex-wrap items-end gap-3">
          <label
            className="flex flex-col gap-1 text-xs text-muted-foreground"
            htmlFor={id + "-mode"}
          >
            {t("deployment")}
            <select
              className="rounded-md border bg-background px-2 py-1.5 text-sm text-foreground"
              id={id + "-mode"}
              value={mode}
              onChange={(e) => setMode(e.target.value as Mode)}
            >
              {modes.map((item) => (
                <option key={item} value={item}>
                  {t("modes." + item)}
                </option>
              ))}
            </select>
          </label>
          {team && (
            <label
              className="flex flex-col gap-1 text-xs text-muted-foreground"
              htmlFor={id + "-db"}
            >
              {t("database")}
              <select
                className="rounded-md border bg-background px-2 py-1.5 text-sm text-foreground"
                id={id + "-db"}
                value={db}
                onChange={(e) => setDb(e.target.value)}
              >
                <option value="ce">OceanBase CE</option>
                <option value="seekdb">seekdb</option>
              </select>
            </label>
          )}
        </div>
        <div
          className="flex flex-wrap gap-1"
          role="group"
          aria-label={t("method")}
        >
          {(["agent", "manual"] as const).map((item) => (
            <Button
              type="button"
              size="sm"
              variant={method === item ? "secondary" : "ghost"}
              aria-pressed={method === item}
              key={item}
              onClick={() => setMethod(item)}
            >
              {t(item)}
            </Button>
          ))}
        </div>
        {method === "agent" ? (
          <textarea
            readOnly
            aria-label={t("agent")}
            className="max-h-80 min-h-40 w-full resize-y rounded-md border bg-muted/30 p-3 text-sm leading-relaxed"
            value={prompt}
          />
        ) : mode === "auto" ? (
          <p className="text-sm text-muted-foreground">{t("selectMode")}</p>
        ) : (
          <div className="space-y-3">
            {cliInstaller && supported && (team || mode === "kubernetes") && (
              <details className="rounded-md border bg-muted/20 p-3">
                <summary className="cursor-pointer text-sm font-medium">
                  {t("installCLITitle")}
                </summary>
                <div className="mt-2 space-y-2 text-sm text-muted-foreground">
                  <p>{t("installCLIText")}</p>
                  <CommandBlock
                    code={cliInstaller}
                    label={t("installCLITitle")}
                  />
                  <GuideLink href="https://github.com/antgroup/ai-vision/blob/develop/aivision-cli/README.md#windows-x64-remote-client">
                    {t("otherPlatforms")}
                  </GuideLink>
                </div>
              </details>
            )}
            {supported && mode !== "custom" && (
              <p className="text-xs text-muted-foreground">{t("bashScope")}</p>
            )}
            <ol className="list-decimal space-y-3 ps-5 text-sm">
              {steps.map(({ text, code, fallback }, index) => (
                <li key={index} className="space-y-2 ps-1">
                  <p>{text}</p>
                  {code && (
                    <CommandBlock
                      code={code}
                      label={t("commandPreview", { step: index + 1 })}
                    />
                  )}
                  {fallback && (
                    <details className="min-w-0 rounded-md border p-2.5">
                      <summary className="cursor-pointer text-sm font-medium">
                        {t("legacyPrepare")}
                      </summary>
                      <div className="mt-2">
                        <CommandBlock
                          code={fallback}
                          label={t("legacyPrepare")}
                        />
                      </div>
                    </details>
                  )}
                </li>
              ))}
            </ol>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          {(method === "agent" || mode !== "auto") && (
            <CopyAction
              text={content}
              label={t(method === "agent" ? "copyAgent" : "copyManual")}
            />
          )}
          <GuideLink href={release.url}>{t("release")}</GuideLink>
          <GuideLink href={guides[mode]}>{t("guide")}</GuideLink>
        </div>
      </div>
    </details>
  )
}
