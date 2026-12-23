export const javaPom = `<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId><artifactId>genai</artifactId><version>1</version>
  <dependencies>
    <dependency><groupId>com.alibaba.loongsuite</groupId><artifactId>otel-util-genai</artifactId><version>0.3.0</version></dependency>
    <dependency><groupId>io.opentelemetry</groupId><artifactId>opentelemetry-sdk-extension-autoconfigure</artifactId><version>1.62.0</version></dependency>
    <dependency><groupId>io.opentelemetry</groupId><artifactId>opentelemetry-exporter-otlp</artifactId><version>1.62.0</version></dependency>
  </dependencies>
</project>`

export const javaApp = `import com.alibaba.loongsuite.otel.util.genai.GenAiTelemetryHandler;
import io.opentelemetry.sdk.autoconfigure.AutoConfiguredOpenTelemetrySdk;

public class App {
    public static void main(String[] args) {
        try (var sdk = AutoConfiguredOpenTelemetrySdk.initialize().getOpenTelemetrySdk()) {
            var handler = GenAiTelemetryHandler.create(sdk);
            handler.workflowRun("calculator", workflow ->
                handler.toolRun("multiply", tool -> System.out.println(Math.multiplyExact(6, 7))));
        }
    }
}`

export const jsPlugins = ["Claude Code", "OpenClaw"] as const
export type Plugin = typeof jsPlugins[number]

export function pluginSetup(plugin: Plugin) {
  const openClaw = plugin === "OpenClaw"
  const directory = openClaw ? "openclaw" : "claude"
  return `git clone https://github.com/alibaba/loongsuite-js.git &&
cd loongsuite-js &&
git checkout --detach 7a23a2e9f6ff3dfcdfffeb8c1e692fa5380df97f &&
cd opentelemetry-instrumentation-${directory} &&
${openClaw ? "openclaw plugins install ." : "bash scripts/install.sh"}`
}

export const openClawConfig = JSON.stringify({
  plugins: { entries: {
    "opentelemetry-instrumentation-openclaw": {
      enabled: true,
      hooks: { allowConversationAccess: false },
      config: { endpoint: "http://127.0.0.1:14318", serviceName: "openclaw" },
    },
  } },
}, null, 2)

export function collectorConfig(origin: string) {
  return `receivers:
  otlp:
    protocols:
      http:
        endpoint: 127.0.0.1:14318
processors:
  transform:
    error_mode: propagate
    trace_statements:
      - context: resource
        statements:
          - keep_keys(attributes, ["service.name", "service.version"])
      - context: span
        statements:
          - keep_keys(attributes, ["gen_ai.operation.name", "gen_ai.span.kind", "gen_ai.tool.name", "gen_ai.request.model", "gen_ai.response.model", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.total_tokens"])
          - set(name, "agent")
          - set(name, attributes["gen_ai.operation.name"]) where attributes["gen_ai.operation.name"] != nil
          - set(status.message, "")
  filter:
    traces:
      spanevent: ['true']
exporters:
  otlphttp:
    traces_endpoint: ${origin}/api/public/otel/v1/traces
    compression: none
    headers:
      Authorization: "\${env:AIV_PROJECT_AUTH}"
service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [transform, filter]
      exporters: [otlphttp]`
}
