/**
 * 诊断器详情抽屉：
 * - LLM 诊断器直接渲染完整 Prompt Markdown，不解析业务结构。
 * - 规则诊断器统一展示描述、诊断逻辑和诊断指标。
 *
 * 数据全部来自 Diagnoser 和 spec。
 */
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { X } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table"
import { cn } from "@/lib/utils"
import ReactMarkdown from "react-markdown"
import remarkGfm from "remark-gfm"
import { useTranslation } from "react-i18next"

import type { Diagnoser } from "../types"
import { builtinRuleSource } from "../builtinDiagnoserPolicy"
import { LazyCodeMirrorEditor } from "./LazyCodeMirrorEditor"

import { statusKeys } from "./management"

function MarkdownBody({ children }: { children: string }) {
  return (
    <div className="overflow-x-auto text-sm leading-relaxed wrap-anywhere text-muted-foreground [&_a]:underline [&_code]:rounded-sm [&_code]:bg-muted [&_code]:px-1 [&_code]:py-1 [&_h1]:my-4 [&_h1]:text-xl [&_h1]:font-medium [&_h1]:text-foreground [&_h2]:my-4 [&_h2]:text-base [&_h2]:font-medium [&_h2]:text-foreground [&_h3]:my-3 [&_h3]:text-sm [&_h3]:font-medium [&_h3]:text-foreground [&_h4]:my-2 [&_h4]:text-sm [&_h4]:font-medium [&_h4]:text-foreground [&_li]:my-1 [&_ol]:my-2 [&_ol]:list-decimal [&_ol]:pl-5 [&_p]:my-2 [&_p]:whitespace-pre-line [&_pre]:my-3 [&_pre]:overflow-x-auto [&_pre]:rounded-xl [&_pre]:bg-muted [&_pre]:p-4 [&_pre]:text-xs [&_pre]:text-foreground [&_table]:my-3 [&_table]:w-full [&_table]:border-collapse [&_td]:border [&_td]:p-2 [&_th]:border [&_th]:bg-muted [&_th]:p-2 [&_ul]:my-2 [&_ul]:list-disc [&_ul]:pl-5">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
    </div>
  )
}

function PromptReader({ spec }: { spec: Record<string, unknown> }) {
  const { t } = useTranslation()
  const tabs = [
    { key: "system", text: spec.system_prompt },
    { key: "user", text: spec.prompt },
    ...(spec.classification_enabled === true
      ? [
          { key: "attributionSystem", text: spec.classification_system_prompt },
          { key: "attributionUser", text: spec.classification_user_prompt },
        ]
      : []),
  ]
  const title = t("diagnose.diagnoser.form.logic")
  return (
    <section className="grid min-w-0 gap-3">
      <h4 className="text-base font-semibold">{title}</h4>
      <Tabs defaultValue="user" className="min-w-0 gap-3">
        <TabsList
          aria-label={title}
          className="grid w-full grid-cols-2 rounded-2xl group-data-horizontal/tabs:h-auto sm:flex sm:rounded-full"
        >
          {tabs.map(({ key }) => (
            <TabsTrigger
              key={key}
              value={key}
              className="min-h-8 min-w-0 px-2 text-xs sm:text-sm"
            >
              {t(`diagnose.diagnoser.management.${key}`)}
            </TabsTrigger>
          ))}
        </TabsList>
        {tabs.map(({ key, text }) => (
          <TabsContent
            key={key}
            value={key}
            className="min-w-0 rounded-xl border px-4 py-3 sm:px-5"
          >
            {typeof text === "string" && text.trim() ? (
              <MarkdownBody>{text}</MarkdownBody>
            ) : (
              <p className="my-2 text-sm text-muted-foreground">
                {t("diagnose.diagnoser.detail.noPrompt")}
              </p>
            )}
          </TabsContent>
        ))}
      </Tabs>
    </section>
  )
}

export interface DiagnoserDetailDrawerProps {
  open: boolean
  onClose: () => void
  diagnoser: Diagnoser | null
  directorySettings?: React.ReactNode
  version?: string
  coreVariant?: string | null
  onConfigModel?: () => void
  onConfigure?: () => void
  onCopy?: () => void
  onWritePython?: () => void
  /** 展示用 spec，内置规则的说明已按当前语言转换。 */
  spec: Record<string, unknown> | null
}

export function DiagnoserDetailDrawer({
  open,
  onClose,
  diagnoser,
  version,
  directorySettings,
  coreVariant,
  onConfigModel,
  onConfigure,
  onCopy,
  onWritePython,
  spec,
}: DiagnoserDetailDrawerProps) {
  const { t, i18n } = useTranslation()
  if (!diagnoser) return null

  const isBuiltin = diagnoser.type === "builtin"
  const source = builtinRuleSource(spec)
  const modelConnection = diagnoser.modelConnection
  const coreModelKeyMissing =
    !!coreVariant && modelConnection?.apiKeyConfigured === false
  const modelConnectionStatus = !diagnoser.modelConnectionUuid
    ? t("diagnose.diagnoser.detail.modelNotConfigured")
    : modelConnection?.status === "available" && !coreModelKeyMissing
      ? t("diagnose.diagnoser.form.connected")
      : modelConnection?.status === "unavailable" || coreModelKeyMissing
        ? t("diagnose.diagnoser.form.connectionFailed")
        : t("diagnose.diagnoser.form.untested")
  const modelLabel =
    modelConnection?.name || modelConnection?.modelName || modelConnectionStatus
  const managementKey = "diagnose.diagnoser.management"
  const optionLabel = (value: unknown) =>
    t(
      `${managementKey}.${value === true ? "on" : value === false ? "off" : "modelDefault"}`
    )
  const pathLabel = diagnoser.legacyCategoryLabelKey
    ? t(diagnoser.legacyCategoryLabelKey)
    : diagnoser.categoryPath?.join(" / ") ||
      t("diagnose.diagnoser.management.uncategorized")

  const prompt = typeof spec?.prompt === "string" ? spec.prompt : ""
  const attentionPoints = Array.isArray(spec?.attention_points)
    ? (spec!.attention_points as string[])
    : []

  // spec.detail 是规则诊断器的结构化展示元数据。
  const detail =
    (spec?.detail as Record<string, unknown> | undefined) ?? undefined
  const detailScoring = detail?.scoring as Record<string, unknown> | undefined
  const detailScoringText =
    typeof detailScoring?.text === "string" ? detailScoring.text : undefined
  const detailLogic = Array.isArray(detail?.logic)
    ? (detail.logic as string[])
    : undefined
  const detailMaterials = Array.isArray(detail?.materials)
    ? detail.materials.filter(
        (item): item is { key: string; desc?: unknown; label?: unknown } =>
          typeof item?.key === "string" && !!item.key
      )
    : []
  const hasLogic = !!detailLogic?.length
  const hasDistinctScoring =
    hasLogic && detailScoringText && !detailLogic.includes(detailScoringText)

  const isCurrentBuiltinRule =
    (isBuiltin || !!source) &&
    diagnoser.engine === "rule" &&
    (source?.version ?? version) === "3.0.0"
  const toolSuccessMinimum =
    typeof spec?.tool_success_min_rate === "number"
      ? spec.tool_success_min_rate
      : null
  const latencyBudget =
    typeof spec?.latency_budget_ms === "number" ? spec.latency_budget_ms : null
  const policyKey = "diagnose.diagnoser.detail.policy"
  let policy: { label: string; value: string; help?: string } | null = null
  if (isCurrentBuiltinRule && spec?.executor === "tool_success") {
    policy = {
      label: t(`${policyKey}.minimumToolSuccess`),
      value:
        toolSuccessMinimum === null
          ? t(`${policyKey}.defaultToolSuccess`)
          : new Intl.NumberFormat(i18n.resolvedLanguage, {
              style: "percent",
              maximumSignificantDigits: 15,
            }).format(toolSuccessMinimum),
      help:
        toolSuccessMinimum === null
          ? undefined
          : t(`${policyKey}.toolSuccessHelp`),
    }
  } else if (isCurrentBuiltinRule && spec?.executor === "total_latency") {
    policy = {
      label: t(`${policyKey}.latencyBudget`),
      value:
        latencyBudget === null
          ? t(`${policyKey}.defaultLatency`)
          : t(`${policyKey}.latencyValue`, {
              value: new Intl.NumberFormat(i18n.resolvedLanguage, {
                maximumSignificantDigits: 15,
              }).format(latencyBudget),
            }),
      help: latencyBudget === null ? undefined : t(`${policyKey}.latencyHelp`),
    }
  }

  const ruleCode = typeof spec?.code === "string" ? spec.code : ""
  const metrics = Array.isArray(spec?.metrics)
    ? (spec.metrics as Array<Record<string, unknown>>)
    : []

  return (
    <Sheet open={open} onOpenChange={(v) => !v && onClose()}>
      <SheetContent
        showCloseButton={false}
        className="flex flex-col gap-0 overflow-hidden p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-[clamp(600px,50vw,900px)]"
      >
        <div className="flex shrink-0 items-center justify-between gap-3 border-b px-4 py-3 sm:px-6">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-3">
            <SheetTitle className="min-w-0 text-lg font-semibold wrap-anywhere">
              {diagnoser.name}
            </SheetTitle>
            <span className="font-mono text-xs wrap-anywhere text-muted-foreground">
              {diagnoser.uuid}
            </span>
          </div>
          <Button
            variant="ghost"
            size="icon"
            aria-label={t("common.close")}
            onClick={onClose}
          >
            <X />
          </Button>
        </div>
        <div className="min-h-0 min-w-0 flex-1 overflow-y-auto px-4 py-6 sm:px-6">
          <div className="flex flex-wrap items-center gap-2 [&_[data-slot=badge]]:h-auto [&_[data-slot=badge]]:min-h-6 [&_[data-slot=badge]]:max-w-full [&_[data-slot=badge]]:rounded-md [&_[data-slot=badge]]:wrap-anywhere [&_[data-slot=badge]]:whitespace-normal">
            <Badge
              variant="secondary"
              className={cn(
                diagnoser.managementStatus === "上线" &&
                  "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400",
                diagnoser.managementStatus === "调试中" &&
                  "bg-amber-500/15 text-amber-700 dark:text-amber-400"
              )}
            >
              {t(statusKeys[diagnoser.managementStatus ?? "unknown"])}
            </Badge>
            <Badge
              variant="secondary"
              className={
                diagnoser.engine === "rule"
                  ? "bg-sky-500/10 text-sky-700 dark:text-sky-400"
                  : "bg-violet-500/10 text-violet-700 dark:text-violet-400"
              }
            >
              {diagnoser.engine === "rule"
                ? t("diagnose.diagnoser.engineRule")
                : "LLM"}
            </Badge>
            <Badge
              variant="secondary"
              className={
                isBuiltin
                  ? "text-muted-foreground"
                  : "bg-cyan-500/10 text-cyan-700 dark:text-cyan-400"
              }
            >
              {t(
                isBuiltin
                  ? "diagnose.diagnoser.sourceBuiltin"
                  : "diagnose.diagnoser.sourceCustom"
              )}
            </Badge>
            <Badge
              variant="secondary"
              className="bg-sky-500/10 text-sky-700 dark:text-sky-300"
            >
              {pathLabel}
            </Badge>
            {diagnoser.engine === "llm" && (
              <Badge
                variant="secondary"
                title={[modelConnection?.modelName, modelConnectionStatus]
                  .filter(Boolean)
                  .join(" · ")}
                className="text-muted-foreground"
              >
                <span
                  aria-hidden
                  className={cn(
                    "size-2 shrink-0 rounded-full bg-muted-foreground",
                    modelConnection?.status === "available" &&
                      !coreModelKeyMissing &&
                      "bg-emerald-500",
                    (modelConnection?.status === "unavailable" ||
                      coreModelKeyMissing) &&
                      "bg-red-500"
                  )}
                />
                {modelLabel}
                {modelConnection && (
                  <span className="sr-only">{modelConnectionStatus}</span>
                )}
              </Badge>
            )}
            {diagnoser.engine === "llm" && !coreVariant && spec && (
              <Badge variant="secondary" className="text-muted-foreground">
                {t("diagnose.diagnoser.detail.modelSummary", {
                  temperature: spec.temperature ?? 0,
                  thinking: optionLabel(
                    "enable_thinking" in spec ? spec.enable_thinking : false
                  ),
                  probability: optionLabel(spec.logprobs),
                })}
              </Badge>
            )}
          </div>
          {directorySettings}
          {(onConfigModel || onConfigure || onCopy || onWritePython) && (
            <div className="mt-3 flex flex-wrap gap-2">
              {onConfigModel && (
                <Button variant="outline" size="sm" onClick={onConfigModel}>
                  {t("diagnose.diagnoser.configModel")}
                </Button>
              )}
              {onConfigure && (
                <Button variant="outline" size="sm" onClick={onConfigure}>
                  {t(
                    isBuiltin
                      ? "diagnose.diagnoser.ruleManagement.editThreshold"
                      : "diagnose.diagnoser.editConfig"
                  )}
                </Button>
              )}
              {onCopy && (
                <Button variant="outline" size="sm" onClick={onCopy}>
                  {t("diagnose.diagnoser.ruleManagement.copy")}
                </Button>
              )}
              {onWritePython && (
                <Button variant="outline" size="sm" onClick={onWritePython}>
                  {t("diagnose.diagnoser.ruleManagement.writePython")}
                </Button>
              )}
            </div>
          )}
          <div className="mt-6 flex flex-col gap-6">
            {coreVariant && (
              <div className="flex flex-col gap-4 text-sm">
                <p>{diagnoser.description}</p>
                <section className="flex flex-col gap-2">
                  <h4 className="text-base font-medium">
                    {t("diagnose.diagnoser.detail.materials")}
                  </h4>
                  <p className="text-muted-foreground">
                    {t(
                      `diagnose.diagnoser.core.variants.${coreVariant}.materials`
                    )}
                  </p>
                  <p className="text-muted-foreground">
                    {t("diagnose.diagnoser.core.materialHint")}
                  </p>
                </section>
                {prompt && (
                  <details className="rounded-lg border p-3">
                    <summary className="cursor-pointer font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
                      {t("diagnose.diagnoser.core.prompt")}
                    </summary>
                    <div className="mt-3">
                      <MarkdownBody>{prompt}</MarkdownBody>
                    </div>
                  </details>
                )}
              </div>
            )}

            {diagnoser.engine === "llm" && !coreVariant && (
              <>
                {diagnoser.description && (
                  <section className="grid gap-2">
                    <h4 className="text-base font-semibold">
                      {t("diagnose.common.description")}
                    </h4>
                    <p className="text-sm leading-relaxed whitespace-pre-line text-muted-foreground">
                      {diagnoser.description}
                    </p>
                  </section>
                )}
                <PromptReader key={diagnoser.uuid} spec={spec ?? {}} />
              </>
            )}

            {diagnoser.engine === "rule" && (
              <>
                {diagnoser.description && (
                  <p className="text-sm leading-relaxed text-muted-foreground">
                    {diagnoser.description}
                  </p>
                )}

                {source && (
                  <p className="text-sm text-muted-foreground">
                    {t("diagnose.diagnoser.ruleManagement.copySource", {
                      name: t(
                        `diagnose.diagnoser.builtinNamesV3.${source.key}`,
                        { defaultValue: source.key }
                      ),
                    })}
                  </p>
                )}
                {(isBuiltin || source) && (source?.version ?? version) && (
                  <dl className="flex flex-wrap gap-x-2 text-sm">
                    <dt className="text-muted-foreground">
                      {t("diagnose.diagnoser.detail.ruleVersion")}
                    </dt>
                    <dd>{source?.version ?? version}</dd>
                  </dl>
                )}

                <section className="flex flex-col gap-2">
                  <h4 className="text-base font-medium text-foreground">
                    {t("diagnose.diagnoser.form.logic")}
                  </h4>
                  {ruleCode ? (
                    <LazyCodeMirrorEditor
                      value={ruleCode}
                      language="python"
                      readOnly
                      height="420px"
                      label="Python"
                      allowFullscreen
                      title={t("diagnose.diagnoser.detail.fullscreenPython")}
                    />
                  ) : hasLogic ? (
                    <ul className="flex flex-col gap-2 pl-4">
                      {detailLogic.map((item, index) => (
                        <li
                          key={index}
                          className="list-disc text-sm leading-relaxed text-muted-foreground"
                        >
                          {item}
                        </li>
                      ))}
                    </ul>
                  ) : detailScoringText ? (
                    <p className="text-sm leading-relaxed whitespace-pre-line text-muted-foreground">
                      {detailScoringText}
                    </p>
                  ) : attentionPoints.length > 0 ? (
                    <ul className="flex flex-col gap-2 pl-4">
                      {attentionPoints.map((item, index) => (
                        <li
                          key={index}
                          className="list-disc text-sm leading-relaxed text-muted-foreground"
                        >
                          {item}
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-sm text-muted-foreground">
                      {t("diagnose.diagnoser.detail.logicUnavailable")}
                    </p>
                  )}
                  {hasDistinctScoring && (
                    <div className="flex flex-col gap-1">
                      <h5 className="text-sm font-medium">
                        {t("diagnose.diagnoser.detail.scoring")}
                      </h5>
                      <p className="text-sm whitespace-pre-line text-muted-foreground">
                        {detailScoringText}
                      </p>
                    </div>
                  )}
                  {policy && (
                    <dl className="space-y-1 rounded-lg border p-3 text-sm">
                      <dt className="font-medium">{policy.label}</dt>
                      <dd>{policy.value}</dd>
                      {policy.help && (
                        <dd className="text-muted-foreground">{policy.help}</dd>
                      )}
                    </dl>
                  )}
                </section>

                {detailMaterials.length > 0 && (
                  <section className="flex flex-col gap-2">
                    <h4 className="text-base font-medium text-foreground">
                      {t("diagnose.diagnoser.detail.materials")}
                    </h4>
                    <dl className="space-y-2 text-sm">
                      {detailMaterials.map(({ key, desc, label }) => {
                        const description =
                          typeof desc === "string" && desc
                            ? desc
                            : typeof label === "string" && label
                        return (
                          <div key={key}>
                            <dt className="font-mono wrap-anywhere">{key}</dt>
                            {description && (
                              <dd className="text-muted-foreground">
                                {description}
                              </dd>
                            )}
                          </div>
                        )
                      })}
                    </dl>
                  </section>
                )}
              </>
            )}
            {(diagnoser.engine === "rule" || metrics.length > 0) && (
              <section className="flex flex-col gap-2">
                <h4 className="text-base font-medium text-foreground">
                  {t("diagnose.diagnoser.metrics.title")}
                </h4>
                {metrics.length > 0 ? (
                  <div className="overflow-hidden rounded-xl border border-[var(--color-border)]">
                    <Table>
                      <TableHeader>
                        <TableRow className="hover:bg-transparent">
                          <TableHead className="bg-[var(--color-bg-subtle)] text-[var(--color-text-secondary)]">
                            {t("diagnose.diagnoser.metrics.name")}
                          </TableHead>
                          <TableHead className="bg-[var(--color-bg-subtle)] text-[var(--color-text-secondary)]">
                            {t("diagnose.diagnoser.metrics.description")}
                          </TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {metrics.map((metric, index) => (
                          <TableRow key={index}>
                            <TableCell className="font-mono text-sm">
                              {(metric.name as string) || "—"}
                            </TableCell>
                            <TableCell className="text-sm">
                              {(metric.desc as string) || "—"}
                            </TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </div>
                ) : (
                  <p className="text-sm text-muted-foreground">—</p>
                )}
              </section>
            )}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  )
}
