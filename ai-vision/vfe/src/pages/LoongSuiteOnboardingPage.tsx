import { useState } from "react"
import { useTranslation } from "react-i18next"
import { Link, useNavigate } from "react-router-dom"
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { OnboardingPageTemplate, type OnboardingCodeBlock } from "./onboarding/OnboardingPageTemplate"
import { useOnboardingCopy, useOnboardingProjects, useOnboardingDetection, useProjectOnboardingCredential } from "./onboarding/useOnboarding"
import { environment, guides, install, nodeBootstrap, springPom } from "./onboarding/loongsuite"

const exampleFiles = {
  Python: { label: "app.py", language: "python" },
  Go: { label: "main.go", language: "go" },
  Java: { label: "App.java", language: "java" },
  TypeScript: { label: "app.ts", language: "typescript" },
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
  const go = guide.language === "Go"
  const languages = [...new Set(guides.map(item => item.language))]
  const byLanguage = guides.filter(item => item.language === guide.language)
  const categories = [...new Set(byLanguage.map(item => item.category))]
  const visible = byLanguage.filter(item => item.category === guide.category)
  const command = install(guide, complete && !!guide.example)
  const blocks: OnboardingCodeBlock[] = []
  if (uuid && command) {
    blocks.push({
      ...clipboard,
      label: t("langfuseOnboarding.environmentLabel"),
      language: "shell",
      value: environment(window.location.origin, uuid, credential.key, guide.language),
      credential,
      description: !credential.key && t("agentAccess.projectCredentialHint"),
    })
    if (complete && guide.example) {
      if (guide.language === "Java") {
        blocks.push({ ...clipboard, label: "pom.xml", language: "xml", value: springPom })
      }
      blocks.push({ ...clipboard, ...exampleFiles[guide.language], value: guide.example, description: t(guide.id === "local-agents" ? "loongsuite.offline" : "loongsuite.example") })
    }
    if (guide.language === "TypeScript") {
      blocks.push({ ...clipboard, label: "telemetry.cjs", language: "typescript", value: nodeBootstrap })
    }
    blocks.push({
      ...clipboard,
      label: guide.name,
      language: "shell",
      value: command,
    })
  }
  return <OnboardingPageTemplate
    title="LoongSuite"
    description={t("loongsuite.description")}
    backLabel={t("langfuseOnboarding.backToAccess")}
    onBack={() => navigate("/access?tab=market")}
    status={{
      label: !uuid ? t("langfuseOnboarding.selectProject") : detection.isError ? t("langfuseOnboarding.statusError") : detection.hasTraces ? t("langfuseOnboarding.statusConnected", {count: detection.traceCount}) : t("langfuseOnboarding.statusListening"),
      refreshLabel: t("langfuseOnboarding.refresh"),
      onRefresh: detection.refresh,
      isRefreshing: detection.isRefreshing,
      isError: detection.isError,
    }}
    supportTitle={t("relayOnboarding.supportMatrixTitle")}
    supportIntro={t("loongsuite.pending")}
    supportControls={<div className="mt-4 space-y-2">
      <Tabs value={guide.language} onValueChange={language => {
        const matches = guides.filter(item => item.language === language)
        select(matches.find(item => item.category === guide.category) ?? matches[0])
      }}>
        <TabsList className="h-auto flex-wrap" aria-label={t("frameworkOnboarding.language")}>
          {languages.map(language => <TabsTrigger key={language} value={language}>{language}</TabsTrigger>)}
        </TabsList>
      </Tabs>
      <Tabs value={guide.category} onValueChange={category => select(byLanguage.find(item => item.category === category) ?? guide)}>
        <TabsList className="h-auto flex-wrap" aria-label={t("loongsuite.category")}>
          {categories.map(category => <TabsTrigger key={category} value={category}>{t(`loongsuite.${category}`)}</TabsTrigger>)}
        </TabsList>
      </Tabs>
    </div>}
    supportOptions={visible.map(item => ({id: item.id, label: item.name, active: item.id === guide.id, onClick: () => select(item)}))}
    supportHelp={<div className="space-y-1">
      <p>{guide.dependency}</p>
      {guide.mode === "manual" && <p>{t(complete && guide.example ? "loongsuite.manualExample" : "loongsuite.manual")}</p>}
      {guide.id === "agentscope" && <p>{t("loongsuite.scope")}</p>}
      {guide.id === "mcp-workflow" && <p>{t("loongsuite.workflow")}</p>}
      {!command && <Link className="underline" to="/access/langfuse-onboarding">{t("loongsuite.unavailable")}</Link>}
    </div>}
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
      canCreateProject: projects.canCreateProject && !!command,
      isCreating: projects.isCreatingApplication,
      onCreate: () => projects.createApplication(),
      createError: projects.createApplicationFailed && t("langfuseOnboarding.createApplicationFailed"),
    }}
    setupHelp={<div className="space-y-2">
      {guide.example && <Tabs value={complete ? "complete" : "existing"} onValueChange={value => setComplete(value === "complete")}>
        <TabsList>
          <TabsTrigger value="complete">{t("frameworkOnboarding.completeExample")}</TabsTrigger>
          <TabsTrigger value="existing">{t("frameworkOnboarding.existingCode")}</TabsTrigger>
        </TabsList>
      </Tabs>}
      {go && <a className="underline" href="https://github.com/alibaba/loongsuite-go/releases/tag/v1.15.0">LoongSuite Go · otel v1.15.0</a>}
      {guide.language === "Python" && (!complete || !guide.example) && <p>{t("loongsuite.existing")}</p>}
      {guide.language === "Java" && <a className="underline" href="https://github.com/open-telemetry/opentelemetry-java-instrumentation/releases">opentelemetry-javaagent.jar</a>}
      {guide.id === "openai-agents" && <p>{t("loongsuite.source")}</p>}
    </div>}
    codeBlocks={blocks}
    codeBlocksEmpty={command ? t("langfuseOnboarding.selectProject") : t("loongsuite.unavailable")}
  />
}
