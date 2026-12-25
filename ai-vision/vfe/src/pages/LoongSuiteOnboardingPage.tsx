import { useState } from "react"
import { useTranslation } from "react-i18next"
import { useNavigate } from "react-router-dom"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { OnboardingPageTemplate, type OnboardingCodeBlock } from "./onboarding/OnboardingPageTemplate"
import { useOnboardingCopy, useOnboardingProjects, useOnboardingDetection, useProjectOnboardingCredential } from "./onboarding/useOnboarding"
import { environment, guides as catalog, install } from "./onboarding/loongsuite"
import { collectorConfig, javaApp, javaPom, jsPlugins, openClawConfig, pluginSetup, type Plugin } from "./onboarding/loongsuiteNative"

const guides = catalog.filter(guide => guide.mode !== "unavailable")

const exampleFiles = {
  Python: { label: "app.py", language: "python" },
  Go: { label: "main.go", language: "go" },
} as const

const projectOptions = { product: "langfuse", queryKeyPrefix: "loongsuite-onboarding" }

export function LoongSuiteOnboardingPage() {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const [guide, select] = useState(guides[0])
  const projects = useOnboardingProjects(projectOptions)
  const uuid = projects.selectedProjectUuid
  const credential = useProjectOnboardingCredential(uuid, undefined, projects.selectedProject?.status === 2)
  const detection = useOnboardingDetection({ ...projectOptions, projectUuid: uuid })
  const { copiedLabel, copyErrorLabel, copy } = useOnboardingCopy()
  const clipboard = { copiedLabel, copyErrorLabel, onCopy: copy }
  const [complete, setComplete] = useState(true)
  const [language, setLanguage] = useState<string>(guide.language)
  const [plugin, setPlugin] = useState<Plugin>(jsPlugins[0])
  const java = language === "Java"
  const js = language === "TypeScript"
  const go = language === "Go"
  const languages = ["Python", "Go", "Java", "TypeScript"]
  const byLanguage = guides.filter(item => item.language === language)
  const categories = [...new Set(byLanguage.map(item => item.category))]
  const visible = byLanguage.filter(item => item.category === guide.category)
  const command = install(guide, complete && !!guide.example)
  const blocks: OnboardingCodeBlock[] = []
  if (uuid && js) {
    const auth = credential.key ? `Basic ${btoa(`${uuid}:${credential.key}`)}` : "Basic <project-credential>"
    blocks.push(
      { ...clipboard, label: "collector.yaml", language: "yaml", value: collectorConfig(window.location.origin) },
      { ...clipboard, label: "otelcol-contrib", language: "shell", credential,
        description: !credential.key && t("agentAccess.projectCredentialHint"),
        value: `AIV_PROJECT_AUTH='${auth}' otelcol-contrib --config=collector.yaml` },
      { ...clipboard, label: plugin, language: "shell", value: pluginSetup(plugin) },
    )
    if (plugin === "OpenClaw") {
      blocks.push({ ...clipboard, label: "~/.openclaw/openclaw.json", language: "typescript", value: openClawConfig },
        { ...clipboard, label: "OpenClaw Gateway", language: "shell", value: "openclaw gateway restart" })
    } else {
      blocks.push({ ...clipboard, label: "Claude Code · OTLP", language: "shell", value: "export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:14318\nclaude" })
    }
  } else if (uuid && command) {
    blocks.push({
      ...clipboard,
      label: t("langfuseOnboarding.environmentLabel"),
      language: "shell",
      value: environment(window.location.origin, uuid, credential.key, java ? "Java" : guide.language),
      credential,
      description: !credential.key && t("agentAccess.projectCredentialHint"),
    })
    if (java) {
      blocks.push({ ...clipboard, label: "pom.xml", language: "xml", value: javaPom },
        { ...clipboard, label: "App.java", language: "java", value: javaApp })
    } else if (complete && guide.example) {
      blocks.push({ ...clipboard, ...exampleFiles[guide.language], value: guide.example, description: t(guide.id === "local-agents" ? "loongsuite.offline" : "loongsuite.example") })
    }
    blocks.push({
      ...clipboard,
      label: java ? "LoongSuite Java" : guide.name,
      language: "shell",
      value: java ? "mvn dependency:copy-dependencies && java -cp 'target/dependency/*' App.java" : command,
    })
  }
  return <OnboardingPageTemplate
    title="LoongSuite"
    description={t("loongsuite.description")}
    backLabel={t("langfuseOnboarding.backToAccess")}
    onBack={() => navigate("/access?tab=market")}
    status={uuid ? {
      label: detection.isError ? t("langfuseOnboarding.statusError") : detection.hasTraces ? t("langfuseOnboarding.statusConnected", {count: detection.traceCount}) : t("langfuseOnboarding.statusListening"),
      refreshLabel: t("langfuseOnboarding.refresh"),
      onRefresh: detection.refresh,
      isRefreshing: detection.isRefreshing,
      isError: detection.isError,
    } : undefined}
    supportTitle={t("relayOnboarding.supportMatrixTitle")}
    supportIntro={t("loongsuite.supportIntro")}
    supportControls={<div className="mt-4 space-y-2">
      <Tabs value={language} onValueChange={language => {
        setLanguage(language)
        if (language === "Java" || language === "TypeScript") return
        const matches = guides.filter(item => item.language === language)
        select(matches.find(item => item.category === guide.category) ?? matches[0])
      }}>
        <TabsList className="h-auto flex-wrap" aria-label={t("frameworkOnboarding.language")}>
          {languages.map(language => <TabsTrigger key={language} value={language}>{language}</TabsTrigger>)}
        </TabsList>
      </Tabs>
      {!java && !js && <Tabs value={guide.category} onValueChange={category => select(byLanguage.find(item => item.category === category) ?? guide)}>
        <TabsList className="h-auto flex-wrap" aria-label={t("loongsuite.category")}>
          {categories.map(category => <TabsTrigger key={category} value={category}>{t(`loongsuite.${category}`)}</TabsTrigger>)}
        </TabsList>
      </Tabs>}
    </div>}
    supportOptions={java || js ? (java ? [] : jsPlugins.map(name => ({ id: name, label: name, active: plugin === name, onClick: () => setPlugin(name) }))) : visible.map(item => ({id: item.id, label: item.name, active: item.id === guide.id, onClick: () => select(item)}))}
    project={{
      product: projectOptions.product,
      projects: projects.projects,
      selectedId: uuid,
      onSelect: projects.setSelectedProjectId,
      selectLabel: t("langfuseOnboarding.selectProject"),
      searchLabel: t("langfuseOnboarding.searchProject"),
      emptyLabel: t("langfuseOnboarding.projectSearchEmpty"),
      namePlaceholder: t("langfuseOnboarding.applicationNamePlaceholder"),
      name: projects.applicationName,
      onNameChange: projects.setApplicationName,
      createLabel: t("langfuseOnboarding.createApplication"),
      canCreateProject: projects.canCreateProject,
      isCreating: projects.isCreatingApplication,
      onCreate: () => projects.createApplication(),
      createError: projects.createApplicationFailed && t("langfuseOnboarding.createApplicationFailed"),
    }}
    setupHelp={uuid && (java || js ? <p>{t(java ? "loongsuite.javaLibrary" : "loongsuite.jsPlugin")}</p> : <div className="space-y-2">
      {guide.example && <Tabs value={complete ? "complete" : "existing"} onValueChange={value => setComplete(value === "complete")}>
        <TabsList>
          <TabsTrigger value="complete">{t("frameworkOnboarding.completeExample")}</TabsTrigger>
          <TabsTrigger value="existing">{t("frameworkOnboarding.existingCode")}</TabsTrigger>
        </TabsList>
      </Tabs>}
      {guide.id === "agentscope" && <p>{t("loongsuite.scope")}</p>}
      {guide.id === "mcp-workflow" && <p>{t("loongsuite.workflow")}</p>}
      {go && <a className="underline" href="https://github.com/alibaba/loongsuite-go/releases/tag/v1.15.0">LoongSuite Go · otel v1.15.0</a>}
      {guide.language === "Python" && (!complete || !guide.example) && <p>{t("loongsuite.existing")}</p>}
      {guide.id === "openai-agents" && <p>{t("loongsuite.source")}</p>}
      {guide.id === "google-adk" && <p>{t("loongsuite.adk")}</p>}
    </div>)}
    codeBlocks={blocks}
  />
}
