import { useState } from "react"
import { useTranslation } from "react-i18next"
import { useNavigate, useSearchParams } from "react-router-dom"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { Button } from "@/components/ui/button"
import { buildTraceDetailHref } from "@/agents/traces/sofaTraceTime"
import { TraceVerification } from "./onboarding/TraceVerification"
import { downloadOnboardingFile } from "./onboarding/download"
import { loongSuiteFrameworks } from "./onboarding/integrations"
import {
  OnboardingPageTemplate,
  type OnboardingCodeBlock,
} from "./onboarding/OnboardingPageTemplate"
import {
  useOnboardingCopy,
  useOnboardingProjects,
  useOnboardingDetection,
  useProjectOnboardingCredential,
  useOnboardingTraceVerification,
} from "./onboarding/useOnboarding"
import {
  environment,
  onboardingGuides as guides,
  supportMatrix,
  setupCommands,
} from "./onboarding/loongsuite"
import {
  javaApp,
  javaPom,
  nodeApp,
  nodeInstall,
  nodeRun,
} from "./onboarding/loongsuiteNative"

const categoryOrder = [
  "framework",
  "agentSdk",
  "modelSdk",
  "tools",
  "data",
  "manual",
] as const
const languages = ["Python", "Go", "Java", "TypeScript"]

const exampleFiles = {
  Python: { label: "app.py", language: "python" },
  Go: { label: "main.go", language: "go" },
} as const

const projectOptions = {
  product: "loongsuite",
  queryKeyPrefix: "loongsuite-onboarding",
}

export function LoongSuiteOnboardingPage() {
  const [params] = useSearchParams()
  const initialProjectId = params.get("agent_uuid")
  return (
    <LoongSuiteGuide
      key={initialProjectId}
      initialProjectId={initialProjectId}
    />
  )
}

function LoongSuiteGuide({
  initialProjectId,
}: {
  initialProjectId: string | null
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [choice, select] = useState<(typeof guides)[number]>()
  const projects = useOnboardingProjects({
    ...projectOptions,
    initialProjectId,
  })
  const uuid = projects.selectedProjectUuid
  const [httpProject, setHttpProject] = useState<string | null>(null)
  const insecure = window.location.protocol === "http:"
  const allowCredentials = !insecure || httpProject === uuid
  const credential = useProjectOnboardingCredential(
    allowCredentials ? uuid : null,
    undefined,
    projects.selectedProject?.status === 2
  )
  const detection = useOnboardingDetection({
    ...projectOptions,
    projectUuid: uuid,
  })
  const { copiedLabel, copyErrorLabel, copy } = useOnboardingCopy()
  const clipboard = { copiedLabel, copyErrorLabel, onCopy: copy }
  const [complete, setComplete] = useState(true)
  const [format, setFormat] = useState<"shell" | "dotenv">("shell")
  const savedFramework = projects.selectedProject?.metadata?.framework
  const guide =
    choice ?? guides.find((item) => item.id === savedFramework) ?? guides[0]
  const language = guide.language
  const java = language === "Java"
  const go = language === "Go"
  const byLanguage = guides.filter((item) => item.language === language)
  const categories = categoryOrder.filter((category) =>
    byLanguage.some((item) => item.category === category)
  )
  const visible = byLanguage.filter((item) => item.category === guide.category)
  const alternatives = supportMatrix.filter(
    (item) =>
      item.language === language &&
      item.category === guide.category &&
      (item.status === "alternative_path" || item.status === "requires_adapter")
  )
  const skipInstall = t("loongsuite.skipInstall")
  const verification = useOnboardingTraceVerification({
    product: projectOptions.product,
    projectUuid: uuid,
    verificationFramework: guide.id,
    frameworkUpdate:
      initialProjectId && choice && choice.id !== savedFramework
        ? choice.id
        : undefined,
  })
  function environmentBlock(key: string | null): OnboardingCodeBlock {
    const shell = environment(window.location.origin, uuid ?? "", key, language)
    return {
      ...clipboard,
      label: t("langfuseOnboarding.environmentLabel"),
      language: format,
      value: format === "shell" ? shell : shell.replace(/^export /gm, ""),
      credential: initialProjectId ? undefined : credential,
      description:
        !initialProjectId && !key && t("agentAccess.projectCredentialHint"),
      headerLeft: (
        <Tabs
          value={format}
          onValueChange={(value) =>
            setFormat(value === "dotenv" ? "dotenv" : "shell")
          }
        >
          <TabsList className="h-7">
            <TabsTrigger value="shell">Shell</TabsTrigger>
            <TabsTrigger value="dotenv">.env</TabsTrigger>
          </TabsList>
        </Tabs>
      ),
    }
  }
  const download = (filename: string, source: string) => (
    <Button
      size="sm"
      variant="ghost"
      onClick={() => downloadOnboardingFile(filename, source)}
    >
      {t("frameworkOnboarding.downloadExample")}
    </Button>
  )
  const blocks: OnboardingCodeBlock[] = []
  const addEnvironment = () => {
    if (!initialProjectId && allowCredentials)
      blocks.push(environmentBlock(credential.key))
  }
  if (uuid) {
    const run = format === "dotenv" ? "set -a\n. ./.env\nset +a\n" : ""
    if (guide.category === "manual") {
      const filename = java ? "App.java" : "app.mjs"
      const source = java ? javaApp : nodeApp
      blocks.push({
        ...clipboard,
        label: java ? "pom.xml" : t("langfuseOnboarding.installLabel"),
        description: skipInstall,
        language: java ? "xml" : "shell",
        value: java ? javaPom : nodeInstall,
        headerRight: java ? download("pom.xml", javaPom) : undefined,
      })
      addEnvironment()
      blocks.push({
        ...clipboard,
        label: filename,
        language: java ? "java" : "typescript",
        value: source,
        headerRight: download(filename, source),
      })
      blocks.push({
        ...clipboard,
        label: t("frameworkOnboarding.runExample"),
        language: "shell",
        value:
          run +
          (java
            ? "mvn dependency:copy-dependencies && java -cp 'target/dependency/*' App.java"
            : nodeRun),
      })
    } else {
      const showExample = complete && !!guide.example
      const command = setupCommands(guide, showExample)
      const file = exampleFiles[guide.language]

      const modeSelector = guide.example ? (
        <Tabs
          value={complete ? "complete" : "existing"}
          onValueChange={(value) => setComplete(value === "complete")}
        >
          <TabsList className="h-7">
            <TabsTrigger value="existing">
              {t("frameworkOnboarding.existingCode")}
            </TabsTrigger>
            <TabsTrigger value="complete">
              {t("frameworkOnboarding.completeExample")}
            </TabsTrigger>
          </TabsList>
        </Tabs>
      ) : undefined
      if (command?.install)
        blocks.push({
          ...clipboard,
          label: t("langfuseOnboarding.installLabel"),
          description: skipInstall,
          language: "shell",
          value: command.install,
          headerLeft: (
            <span className="inline-flex h-7 items-center rounded-md bg-muted px-3 text-sm font-medium text-foreground">
              {go ? "go modules" : "pip"}
            </span>
          ),
        })
      addEnvironment()
      if (showExample && guide.example)
        blocks.push({
          ...clipboard,
          label: t("langfuseOnboarding.exampleTitle"),
          language: file.language,
          value: guide.example,
          headerLeft: modeSelector,
          headerRight: download(file.label, guide.example),
          description: guide.language === "Go"
            ? null
            : t("loongsuite.example"),
        })
      if (command)
        blocks.push({
          ...clipboard,
          label: t("frameworkOnboarding.runExample"),
          language: "shell",
          value: run + command.run,
          headerLeft: !showExample ? modeSelector : undefined,
        })
    }
  }
  return (
    <OnboardingPageTemplate
      title={t("loongsuite.title")}
      description={t("loongsuite.description")}
      backLabel={t("langfuseOnboarding.backToAccess")}
      onBack={() =>
        navigate(initialProjectId ? "/access" : "/access?tab=market")
      }
      status={{
        label: !uuid
          ? t("langfuseOnboarding.selectProject")
          : verification.verified
            ? t("frameworkOnboarding.traceVerified")
            : detection.isError
              ? t("langfuseOnboarding.statusError")
              : detection.hasTraces
                ? t("langfuseOnboarding.statusConnected", {
                    count: detection.traceCount,
                  })
                : detection.isListeningTimeout
                  ? t("langfuseOnboarding.statusTimeout")
                  : detection.isRefreshing
                    ? t("langfuseOnboarding.statusChecking")
                    : t("langfuseOnboarding.statusListening"),
        refreshLabel: t("langfuseOnboarding.refresh"),
        onRefresh: detection.refresh,
        isRefreshing: detection.isRefreshing,
        isError: !verification.verified && detection.isError,
        isConnected: verification.verified,
        viewGraphLabel: t("langfuseOnboarding.viewGraph"),
        onViewGraph: () =>
          navigate(
            buildTraceDetailHref(
              new URLSearchParams({
                agent: projectOptions.product,
                agent_uuid: uuid ?? "",
                spaceId: projects.spaceId,
              }),
              verification.traceId.trim().toLowerCase(),
              verification.traceWindow
            )
          ),
      }}
      supportTitle={t("langfuseOnboarding.supportMatrixTitle")}
      supportIntro={
        <p className="mt-4 text-sm leading-6 text-muted-foreground">
          {t("loongsuite.supportIntro")}
        </p>
      }
      featuredSupportOptionCount={6}
      supportControls={
        <div className="mt-4 space-y-2">
          <Tabs
            value={language}
            onValueChange={(language) => {
              const matches = guides.filter(
                (item) => item.language === language
              )
              select(
                matches.find((item) => item.category === guide.category) ??
                  matches[0]
              )
            }}
          >
            <TabsList
              className="h-auto flex-wrap"
              aria-label={t("frameworkOnboarding.language")}
            >
              {languages.map((language) => (
                <TabsTrigger key={language} value={language}>
                  {language}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          <Tabs
            value={guide.category}
            onValueChange={(category) => {
              select(
                byLanguage.find((item) => item.category === category) ?? guide
              )
            }}
          >
            <TabsList
              className="h-auto flex-wrap"
              aria-label={t("loongsuite.category")}
            >
              {categories.map((category) => (
                <TabsTrigger key={category} value={category}>
                  {t(`loongsuite.${category}`)}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          <p className="text-sm text-muted-foreground">
            {guide.name} · {t(`loongsuite.${guide.status}`)} ·{" "}
            <a className="underline" href={guide.url} target="_blank" rel="noreferrer">
              LoongSuite {language} {guide.version}
            </a>
          </p>
          {alternatives.map((item) => (
            <a key={item.id} className="block text-sm text-muted-foreground underline" href={item.url} target="_blank" rel="noreferrer">
              {item.name} · {t(`loongsuite.${item.status}`)}
            </a>
          ))}
        </div>
      }
      supportOptions={visible.map((item) => ({
        ...loongSuiteFrameworks.find((entry) => entry.id === item.id),
        id: item.id,
        label: item.name,
        active: item.id === guide.id,
        onClick: () => select(item),
      }))}
      supportHelp={
        insecure && uuid && (
          <div className="mt-4 space-y-2 rounded-lg border border-border p-3 text-sm">
            <p role="alert" className="text-destructive">
              {t("loongsuite.httpWarning")}
            </p>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={allowCredentials}
                onChange={(event) =>
                  setHttpProject(event.target.checked ? uuid : null)
                }
              />
              {t("loongsuite.allowDevHttp")}
            </label>
          </div>
        )
      }
      project={{
        product: projectOptions.product,
        target: initialProjectId
          ? {
              spaceId: projects.spaceId,
              sdk: "LoongSuite",
              loading: projects.loading,
              credentials: {
                credential,
                buildCodeBlocks: (key) =>
                  allowCredentials ? [environmentBlock(key)] : [],
              },
            }
          : undefined,
        projects: projects.projects,
        selectedId: uuid,
        onSelect: (projectId) => {
          if (projectId !== uuid) {
            select(undefined)
            setHttpProject(null)
          }
          projects.setSelectedProjectId(projectId)
        },
        selectLabel: t("langfuseOnboarding.selectProject"),
        searchLabel: t("langfuseOnboarding.searchProject"),
        emptyLabel: t("langfuseOnboarding.projectSearchEmpty"),
        namePlaceholder: t("langfuseOnboarding.applicationNamePlaceholder"),
        name: projects.applicationName,
        onNameChange: projects.setApplicationName,
        createLabel: t("langfuseOnboarding.createApplication"),
        canCreateProject: projects.canCreateProject,
        isCreating: projects.isCreatingApplication,
        onCreate: () => projects.createApplication({ framework: guide.id }),
        createError:
          projects.createApplicationFailed &&
          t("langfuseOnboarding.createApplicationFailed"),
      }}
      verification={
        <TraceVerification
          verification={verification}
          help={t("loongsuite.verifyHelp")}
        />
      }
      advanced={<p>{t("frameworkOnboarding.lifecycleHelp")}</p>}
      setupHelp={
        guide.category === "manual" ? (
          <p>{t(java ? "loongsuite.javaLibrary" : "loongsuite.nodeLibrary")}</p>
        ) : (
          <div className="space-y-2">
            <p>{t("frameworkOnboarding.envHelp")}</p>
            <details>
              <summary className="cursor-pointer">
                {t("loongsuite.dependencies")}
              </summary>
              <code className="break-all">
                {guide.id === "mcp" && !complete
                  ? "mcp >=1.3.0, <=1.25.0"
                  : guide.dependency}
              </code>
            </details>
            {guide.id === "agentscope" && <p>{t("loongsuite.scope")}</p>}
            {guide.id === "claude-agent-sdk" && <p>{t("loongsuite.claudeRuntime")}</p>}
            {["langchain", "langgraph"].includes(guide.id) && (
              <p>{t("loongsuite.singleCapture")}</p>
            )}
            {guide.id === "vertexai" && <p>{t("loongsuite.vertex")}</p>}
            {["langchain", "langgraph", "deepagents"].includes(guide.id) && (
              <p>{t("loongsuite.toolPrivacy")}</p>
            )}
            {go && <p>{t("loongsuite.goRuntime")}</p>}
            {guide.id === "go-openai" && <p>{t("loongsuite.goModel")}</p>}
            {go && <p>{t("loongsuite.goPrivacy")}</p>}
            {guide.language === "Python" && (!complete || !guide.example) && (
              <p>{t("loongsuite.existing")}</p>
            )}
            {guide.id === "openai-agents" && <p>{t("loongsuite.source")}</p>}
            {guide.id === "google-adk" && <p>{t("loongsuite.adk")}</p>}
            {guide.id === "adk-go" && <p>{t("loongsuite.adkGo")}</p>}
            {guide.id === "qwen-agent" && <p>{t("loongsuite.qwenAgent")}</p>}
          </div>
        )
      }
      codeBlocks={blocks}
    />
  )
}
