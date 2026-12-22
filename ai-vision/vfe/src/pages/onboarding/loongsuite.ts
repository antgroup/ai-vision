import { localAgents } from "./localAgents.ts"

const example = `from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.tools import tool

@tool(description="Double an integer")
def double(number: int) -> int:
    return number * 2

model = FakeListChatModel(responses=["2"])
`

export type Guide = {
  id: string
  name: string
  language: "Python" | "Go" | "Java" | "TypeScript"
  category: "framework" | "agentSdk" | "modelSdk" | "tools"
  dependency: string
  example?: string
  mode?: "manual" | "unavailable"
}

const examples = [
  { id: "langchain", name: "LangChain", dependency: "langchain", example: example + `chain = model | (lambda message: {"number": int(message.content)}) | double
print(chain.invoke("Pick a number"))` },
  { id: "langgraph", name: "LangGraph", dependency: "langgraph", example: example + `from langgraph.graph import END, START, StateGraph
from typing import TypedDict

class State(TypedDict):
    number: int

graph = StateGraph(State)
graph.add_node("choose", lambda state: {"number": int(model.invoke("Choose").content)})
graph.add_node("apply_tool", lambda state: {"number": double.invoke(state)})
graph.add_edge(START, "choose")
graph.add_edge("choose", "apply_tool")
graph.add_edge("apply_tool", END)
print(graph.compile().invoke({"number": 1}))` },
  { id: "deepagents", name: "Deep Agents", dependency: "deepagents==0.6.12", example: `from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

class Demo(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

model = Demo(responses=[AIMessage(content="done")])
agent = create_deep_agent(model=model)
result = agent.invoke({"messages": [("user", "hello")]})
print(result["messages"][-1].content)` },
  { id: "eino", name: "Eino", dependency: "github.com/cloudwego/eino/compose@v0.7.13", example: `package main

import (
    "context"
    "fmt"
    "time"

    "github.com/cloudwego/eino/compose"
)

func main() {
    ctx := context.Background()
    chain := compose.NewChain[int, int]()
    chain.AppendLambda(compose.InvokableLambda(func(ctx context.Context, number int) (int, error) {
        return number * 2, nil
    }))
    run, err := chain.Compile(ctx)
    if err != nil { panic(err) }
    result, err := run.Invoke(ctx, 2)
    if err != nil { panic(err) }
    fmt.Println(result)
    time.Sleep(6 * time.Second)
}` },
  { id: "openai-agents", name: "OpenAI Agents SDK", dependency: "openai-agents==0.28.0", example: `from agents import trace, agent_span, function_span

with trace("local"):
    with agent_span(name="demo"):
        with function_span(name="double"):
            print(2 * 2)` },
  { id: "claude-agent-sdk", name: "Claude Agent SDK", dependency: "claude-agent-sdk==0.1.7", example: `import asyncio
from claude_agent_sdk import query

class LocalTransport:
    async def connect(self): pass
    async def close(self): pass
    async def end_input(self): pass
    async def read_messages(self):
        yield dict(type="assistant", message=dict(model="demo", content=[dict(type="text", text="done")]))
        yield dict(type="result", subtype="success", is_error=False, duration_ms=1,
                   duration_api_ms=1, num_turns=1, session_id="sample", result="done",
                   usage=dict(input_tokens=2, output_tokens=1))

async def run():
    async for message in query(prompt="hello", transport=LocalTransport()):
        print(type(message).__name__)

asyncio.run(run())` },
  { id: "google-adk", name: "Google ADK", dependency: "google-adk==2.17.1", example: `import asyncio
from google.adk.agents import Agent
from google.adk.runners import InMemoryRunner
from google.adk.models.llm_response import LlmResponse
from google.genai import types

def reply(callback_context, llm_request):
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text="done")]))

agent = Agent(name="example", model="gemini-2.5-flash", before_model_callback=reply)
asyncio.run(InMemoryRunner(agent=agent).run_debug("hello"))` },
]

const toolExample = `import { trace, SpanStatusCode } from "@opentelemetry/api"
import { tool } from "@langchain/core/tools"
import { z } from "zod"

const tracer = trace.getTracer("calculator")
function observed<T>(operation: string, name: string, run: () => Promise<T>) {
  return tracer.startActiveSpan(operation + " " + name, async span => {
    span.setAttribute("gen_ai.operation.name", operation)
    if (operation === "execute_tool") span.setAttribute("gen_ai.tool.name", name)
    try { return await run() }
    catch (error) { span.setStatus({ code: SpanStatusCode.ERROR }); throw error }
    finally { span.end() }
  })
}
const double = tool(({ value }) => observed("execute_tool", "double", async () => value * 2), {
  name: "double", description: "Double an integer", schema: z.object({ value: z.number() })
})
`

const manualExamples: Record<string, string> = {
  "langchain-js": toolExample + `observed("chain", "calculator", () => double.invoke({ value: 21 })).then(console.log)`,
  "langgraph-js": toolExample + `import { Annotation, StateGraph, START, END } from "@langchain/langgraph"
const state = Annotation.Root({ value: Annotation<number>() })
const graph = new StateGraph(state)
  .addNode("calculate", async ({ value }) => ({ value: Number(await double.invoke({ value })) }))
  .addEdge(START, "calculate").addEdge("calculate", END).compile()
observed("invoke_workflow", "calculator", () => graph.invoke({ value: 21 })).then(console.log)`,
  "spring-ai": `import io.opentelemetry.api.GlobalOpenTelemetry;
import io.opentelemetry.api.trace.StatusCode;
import org.springframework.ai.tool.function.FunctionToolCallback;

public class App {
    public record Input(int value) {}
    public static void main(String[] args) {
        var tool = FunctionToolCallback.builder("double", (Input input) -> input.value() * 2)
            .description("Double an integer").inputType(Input.class).build();
        var span = GlobalOpenTelemetry.getTracer("calculator").spanBuilder("execute_tool double")
            .setAttribute("gen_ai.operation.name", "execute_tool")
            .setAttribute("gen_ai.tool.name", "double").startSpan();
        try (var scope = span.makeCurrent()) {
            System.out.println(tool.call("{\\"value\\":21}"));
        } catch (RuntimeException error) {
            span.setStatus(StatusCode.ERROR);
            throw error;
        } finally { span.end(); }
    }
}`,
}

const goOpenAI = `package main

import (
    "context"
    "fmt"
    "net/http"
    "net/http/httptest"
    "time"

    "github.com/sashabaranov/go-openai"
)

func main() {
    server := httptest.NewServer(http.HandlerFunc(func(writer http.ResponseWriter, request *http.Request) {
        if request.URL.Path != "/v1/chat/completions" {
            http.NotFound(writer, request)
            return
        }
        writer.Header().Set("Content-Type", "application/json")
        fmt.Fprint(writer, \`{"model":"local-fixture","choices":[{"message":{"role":"assistant","content":"42"},"finish_reason":"stop"}],"usage":{"prompt_tokens":5,"completion_tokens":1,"total_tokens":6}}\`)
    }))
    defer server.Close()
    config := openai.DefaultConfig("local-only")
    config.BaseURL = server.URL + "/v1"
    client := openai.NewClientWithConfig(config)
    ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
    defer cancel()
    result, err := client.CreateChatCompletion(ctx, openai.ChatCompletionRequest{
        Model: "local-fixture",
        Messages: []openai.ChatCompletionMessage{{Role: "user", Content: "6 * 7"}},
    })
    if err != nil { panic(err) }
    fmt.Println(result.Choices[0].Message.Content)
    time.Sleep(6 * time.Second)
}`

export const springPom = `<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>example</groupId><artifactId>calculator</artifactId><version>1</version>
  <dependencies>
    <dependency><groupId>org.springframework.ai</groupId><artifactId>spring-ai-model</artifactId><version>1.1.0</version></dependency>
    <dependency><groupId>io.opentelemetry</groupId><artifactId>opentelemetry-api</artifactId><version>1.28.0</version></dependency>
  </dependencies>
</project>`

function group(language: Guide["language"], category: Guide["category"], entries: [string, string, string, Guide["mode"]?][]): Guide[] {
  return entries.map(([id, name, dependency, mode]) => ({ id, name, dependency, language, category, mode, example: manualExamples[id] }))
}

const mcpWorkflow = `import asyncio
import sys
from collections import Counter
from contextlib import contextmanager
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from opentelemetry import trace

tracer = trace.get_tracer("knowledge-workflow")
server = FastMCP("catalog")
documents = ["blue price 13", "red price 42", "green size 7"]

@server.tool()
def lookup(index: int) -> str:
    return documents[index]

@contextmanager
def step(operation, name, kind, **metadata):
    with tracer.start_as_current_span(
        operation + " " + name,
        attributes={"gen_ai.operation.name": operation, "gen_ai.span.kind": kind, **metadata},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception:
            span.set_status(trace.StatusCode.ERROR)
            raise

def research(query):
    with step("invoke_agent", "research", "AGENT", **{"gen_ai.agent.name": "research"}):
        with step("retrieval", "catalog", "RETRIEVER") as search:
            with step("embeddings", "bag-of-words", "EMBEDDING"):
                vectors = [Counter(text.split()) for text in documents]
                target = Counter(query.split())
            matches = [index for index, vector in enumerate(vectors) if vector & target]
            search.set_attribute("app.matches", len(matches))
        with step("rerank", "overlap", "RERANKER"):
            return max(matches, key=lambda index: sum((vectors[index] & target).values()))

async def answer(client, index, generate):
    with step("invoke_agent", "answer", "AGENT", **{"gen_ai.agent.name": "answer"}):
        with step("execute_tool", "lookup", "MCP", **{
            "gen_ai.tool.name": "lookup", "mcp.server.name": "catalog"
        }):
            result = await client.call_tool("lookup", {"index": index})
            if result.isError:
                raise RuntimeError("lookup failed")
        with step("skill", "extract-price", "SKILL", **{"gen_ai.skill.name": "extract-price"}):
            return generate(result.content[0].text.split()[-1])

async def run(generate=str, fail=False):
    async with create_connected_server_and_client_session(server) as client:
        with step("workflow", "catalog", "WORKFLOW"):
            with step("memory", "write", "CHAIN"):
                memory = {"color": "red"}
            with step("memory", "read", "CHAIN"):
                query = memory["color"] + " price"
            index = research(query)
            return await answer(client, len(documents) if fail else index, generate)

if __name__ == "__main__":
    print(asyncio.run(run(fail="--fail" in sys.argv)))`

export const guides: Guide[] = [
  ...examples.map((entry): Guide => ({
    ...entry,
    language: entry.id === "eino" ? "Go" : "Python",
    category: ["openai-agents", "claude-agent-sdk", "google-adk"].includes(entry.id) ? "agentSdk" : "framework",
  })),
  { id: "mcp-workflow", name: "MCP + RAG", language: "Python", category: "tools", dependency: "mcp==1.30.0", example: mcpWorkflow },
  { id: "local-agents", name: "LangChain + RAG", language: "Python", category: "framework", dependency: "langchain==1.7.0", example: localAgents },
  {
    id: "agentscope",
    name: "AgentScope",
    language: "Python",
    category: "framework",
    dependency: "agentscope==1.0.21",
    example: `import asyncio
from agentscope.agent import ReActAgent
from agentscope.message import Msg, TextBlock
from agentscope.model import ChatModelBase, ChatResponse
from agentscope.formatter import OpenAIChatFormatter

class Local(ChatModelBase):
    async def __call__(self, messages, **kwargs):
        return ChatResponse(content=[TextBlock(type="text", text="done")])

agent = ReActAgent(name="demo", sys_prompt="Answer briefly",
                   model=Local("demo", stream=False), formatter=OpenAIChatFormatter())
asyncio.run(agent(Msg("user", "hello", "user")))`,
  },
  ...group("Python", "framework", [
    ["crewai", "CrewAI", "crewai >=0.80"],
    ["autogen", "AutoGen", "autogen-agentchat >=0.7,<0.8"],
    ["microsoft-agent-framework", "Microsoft Agent Framework", "agent-framework-core >=1.0"],
    ["qwen-agent", "Qwen-Agent", "qwen-agent >=0.0.20"],
    ["agno", "Agno", "agno", "unavailable"],
    ["llama-index", "LlamaIndex", "llama-index", "unavailable"],
  ]),
  ...group("Python", "agentSdk", [["strands", "Strands Agents", "strands-agents >=1.50.2,<2"]]),
  ...group("Python", "modelSdk", [
    ["google-genai", "Google GenAI", "google-genai >=1.32,<3"],
    ["dashscope", "DashScope", "dashscope >=1.0"],
    ["litellm", "LiteLLM", "litellm >=1.0"],
    ["openai", "OpenAI", "openai", "unavailable"],
    ["anthropic", "Anthropic", "anthropic", "unavailable"],
  ]),
  ...group("Go", "framework", [
    ["langchaingo", "LangChainGo", "github.com/tmc/langchaingo ≥ v0.1.13"],
    ["trpc-agent-go", "tRPC-Agent-Go", "trpc-agent-go ≥ v0.1.0"],
  ]),
  ...group("Go", "agentSdk", [["adk-go", "Google ADK", "google.golang.org/adk ≥ v0.2.0"]]),
  ...group("Go", "modelSdk", [
    ["openai-go", "OpenAI Go", "github.com/openai/openai-go ≥ v1.5.0"],
    ["anthropic-go", "Anthropic Go", "anthropic-sdk-go ≥ v1.25.0"],
    ["genai-go", "Google GenAI", "google.golang.org/genai ≥ v1.30.0"],
    ["deepseek-go", "DeepSeek Go", "github.com/cohesion-org/deepseek-go ≥ v1.3.0"],
  ]),
  ...group("Go", "tools", [["mcp-go", "MCP Go SDK", "github.com/modelcontextprotocol/go-sdk ≥ v0.7.0"]]),
  { id: "go-openai", name: "go-openai", language: "Go", category: "modelSdk", dependency: "github.com/sashabaranov/go-openai@v1.41.2", example: goOpenAI },
  ...group("Java", "framework", [
    ["agentscope-java", "AgentScope Java", "AgentScope", "manual"],
    ["spring-ai", "Spring AI", "spring-ai-model", "manual"],
    ["spring-ai-alibaba", "Spring AI Alibaba", "Spring AI Alibaba", "manual"],
  ]),
  ...group("Java", "modelSdk", [["openai-java", "OpenAI Java SDK", "OpenAI", "manual"]]),
  ...group("Java", "tools", [["mcp-java", "MCP Java SDK", "MCP", "manual"]]),
  ...group("TypeScript", "framework", [["langchain-js", "LangChain", "@langchain/core", "manual"], ["langgraph-js", "LangGraph", "@langchain/langgraph", "manual"]]),
  ...group("TypeScript", "agentSdk", [["claude-js", "Claude Agent SDK", "@anthropic-ai/claude-agent-sdk", "manual"], ["openai-agents-js", "OpenAI Agents SDK", "@openai/agents", "manual"], ["vercel-ai", "Vercel AI SDK", "ai", "manual"]]),
  ...group("TypeScript", "modelSdk", [["openai-js", "OpenAI", "openai", "manual"]]),
]

export function environment(origin: string, uuid: string, key: string | null, language: Guide["language"] = "Python") {
  const basic = key ? `Basic ${btoa(`${uuid}:${key}`)}` : "Basic <project-credential>"
  const auth = language === "Java" ? basic : encodeURIComponent(basic)
  return [
    "export OTEL_TRACES_EXPORTER=otlp",
    "export OTEL_METRICS_EXPORTER=none",
    "export OTEL_LOGS_EXPORTER=none",
    "export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false",
    "export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf",
    `export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='${origin}/api/public/otel/v1/traces'`,
    `export OTEL_EXPORTER_OTLP_TRACES_HEADERS='Authorization=${auth}'`,
  ].join("\n")
}

export function install(guide: Guide, complete = false) {
  if (guide.mode === "unavailable") return null
  if (complete && !guide.example) return null
  if (guide.language === "Java" && complete) return `mvn dependency:copy-dependencies && java -javaagent:./opentelemetry-javaagent.jar -cp 'target/dependency/*' App.java`
  if (guide.language === "Java") return 'java -javaagent:./opentelemetry-javaagent.jar -jar app.jar'
  if (guide.language === "TypeScript" && complete) {
    const graph = guide.id === "langgraph-js" ? " @langchain/langgraph@1.1.2" : ""
    return `npm install @langchain/core@1.5.6${graph} zod@4 tsx@4 @opentelemetry/api@1.9.0 @opentelemetry/sdk-node@0.57.2 @opentelemetry/exporter-trace-otlp-proto@0.57.2 && node --require ./telemetry.cjs --import tsx app.ts`
  }
  if (guide.language === "TypeScript") return `npm install @opentelemetry/api@1.9.0 @opentelemetry/sdk-node@0.57.2 @opentelemetry/exporter-trace-otlp-proto@0.57.2 && node --require ./telemetry.cjs dist/app.js`
  if (guide.language === "Go") {
    const build = "otel go build -o ./instrumented-app . && ./instrumented-app"
    return complete ? `go mod init example.org/tracecheck && go get ${guide.dependency} && ${build}` : build
  }
  const plugins = guide.id === "mcp-workflow" ? [] : [guide.id === "local-agents" ? "langchain" : guide.id]
  if (["deepagents", "langgraph"].includes(guide.id)) plugins.push("langchain")
  if (guide.id === "deepagents") plugins.push("langgraph")
  const source = "https://github.com/alibaba/loongsuite-python/archive/67e82cfd43a4b339624db6e880701d6c0713a640.zip#subdirectory="
  const packages = guide.id === "openai-agents"
    ? [`'${source}util/opentelemetry-util-genai'`, `'${source}instrumentation-loongsuite/loongsuite-instrumentation-openai-agents'`]
    : plugins.map((name) => `'loongsuite-instrumentation-${name}${complete ? "[instruments]" : ""}==0.9.0'`)
  if (guide.id === "local-agents" && complete) packages.push("torch==2.8.0", "transformers==4.56.2")
  if (guide.id === "agentscope" && complete) {
    packages.push("mcp==1.30.0", "greenlet==3.5.6", "tqdm==4.70.2")
  }
  return `python -m pip install ${complete ? guide.dependency + " " : ""}loongsuite-distro==0.9.0 opentelemetry-exporter-otlp-proto-http==1.45.2 ${packages.join(" ")} && loongsuite-instrument python app.py`
}

export const nodeBootstrap = `const { NodeSDK } = require("@opentelemetry/sdk-node")
const { OTLPTraceExporter } = require("@opentelemetry/exporter-trace-otlp-proto")
const sdk = new NodeSDK({ traceExporter: new OTLPTraceExporter() })
sdk.start()
process.once("beforeExit", () => sdk.shutdown().catch(console.error))`
