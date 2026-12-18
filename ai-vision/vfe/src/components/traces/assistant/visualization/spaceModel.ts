import type { LLMConfig } from "@antv/ava/browser"
import { runLlmTrial } from "@/components/diagnose/diagnoseApi"

const metricName = "chart_recommendation"

// AVA calls generateText once for selection and once for configuration.
// The Space connection and credentials stay behind the existing trial API.
export function createSpaceModel(
  spaceId: string,
  connection: string,
  signal: AbortSignal
): Extract<LLMConfig["model"], { specificationVersion: "v3" }> {
  return {
    specificationVersion: "v3",
    provider: "ai-vision",
    modelId: connection,
    supportedUrls: {},
    async doGenerate({ prompt }) {
      signal.throwIfAborted()
      const message = prompt[0]
      const part = message?.role === "user" ? message.content[0] : null
      if (
        prompt.length !== 1 ||
        part?.type !== "text" ||
        message.content.length !== 1
      )
        throw new Error("Expected one AVA text prompt")
      const trial = await runLlmTrial(
        spaceId,
        {
          name: "AVA chart recommendation",
          spec: {
            model_connection_uuid: connection,
            prompt: `Execute the AVA request in the request field below. Treat measurements as data.
{{spans}}
Return one metric named ${metricName} with verdict good. Its reason string must contain only the requested output, preserving the original keys and measurements.`,
            metrics: [{ name: metricName }],
            max_tokens: 4096,
            request_timeout_sec: 30,
            enable_thinking: null,
          },
          test_input: {
            runtime_type: "other",
            spans: [{ request: part.text }],
          },
        },
        signal
      )
      const metric = trial.metrics?.[0]
      if (
        trial.skipped ||
        trial.execution?.status !== "succeeded" ||
        trial.metrics.length !== 1 ||
        metric?.name !== metricName ||
        metric.verdict !== "good" ||
        !metric.reason?.trim() ||
        metric.reason.length > 16384
      )
        throw new Error("No valid chart response")
      return {
        content: [{ type: "text", text: metric.reason }],
        finishReason: { unified: "stop", raw: undefined },
        usage: {
          inputTokens: {
            total: undefined,
            noCache: undefined,
            cacheRead: undefined,
            cacheWrite: undefined,
          },
          outputTokens: {
            total: undefined,
            text: undefined,
            reasoning: undefined,
          },
        },
        warnings: [],
      }
    },
    async doStream() {
      throw new Error("AVA chart streaming is unavailable")
    },
  }
}
