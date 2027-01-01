import { goGuides } from "./loongsuiteGo.ts"

export type Guide = {
  id: string
  name: string
  language: "Python" | "Go"
  category: "framework" | "agentSdk" | "modelSdk" | "tools" | "data"
  dependency: string
  example?: string
  mode?: "unavailable"
}

const examples = [
  { id: "langchain", name: "LangChain", dependency: "langchain==1.7.0 langchain-openai", example: `import os

from langchain.agents import create_agent
from langchain_openai import ChatOpenAI

agent = create_agent(
    model=ChatOpenAI(model="gpt-4o-mini", api_key=os.environ["OPENAI_API_KEY"]),
    tools=[],
    system_prompt="Answer briefly.",
)
result = agent.invoke({"messages": [{"role": "user", "content": "hello"}]})
print(result["messages"][-1].content)` },
  { id: "langgraph", name: "LangGraph", dependency: "langgraph==1.3.6 langchain-openai", example: `import os

from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langchain_core.messages import HumanMessage

model = ChatOpenAI(model="gpt-4o-mini", api_key=os.environ["OPENAI_API_KEY"])
graph = StateGraph(MessagesState)
graph.add_node("answer", lambda state: {"messages": model.invoke(state["messages"])})
graph.add_edge(START, "answer")
graph.add_edge("answer", END)
result = graph.compile().invoke({"messages": [HumanMessage("hello")]})
print(result["messages"][-1].content)` },
  { id: "deepagents", name: "Deep Agents", dependency: "deepagents==0.6.12 langchain-openai", example: `import os

from deepagents import create_deep_agent
from langchain_openai import ChatOpenAI

model = ChatOpenAI(model="gpt-4o-mini", api_key=os.environ["OPENAI_API_KEY"])
agent = create_deep_agent(model=model)
result = agent.invoke({"messages": [{"role": "user", "content": "hello"}]})
print(result["messages"][-1].content)` },
  { id: "openai-agents", name: "OpenAI Agents SDK", dependency: "openai-agents==0.28.0", example: `import asyncio

from agents import Agent, Runner, set_default_openai_api
from agents.tracing import remove_trace_processor
from agents.tracing.processors import default_processor

async def main():
    remove_trace_processor(default_processor())
    set_default_openai_api("chat_completions")
    agent = Agent(name="Assistant", instructions="Answer briefly.", model="gpt-4o-mini")
    result = await Runner.run(agent, "hello")
    print(result.final_output)

asyncio.run(main())` },
  { id: "claude-agent-sdk", name: "Claude Agent SDK", dependency: "claude-agent-sdk==0.1.7", example: `import asyncio

from claude_agent_sdk import query

async def main():
    async for message in query(prompt="hello"):
        print(message)

asyncio.run(main())` },
  { id: "google-adk", name: "Google ADK", dependency: "google-adk==2.17.1", example: `import asyncio

from google.adk.agents import Agent
from google.adk.runners import InMemoryRunner

async def main():
    runner = InMemoryRunner(agent=Agent(name="example", model="gemini-2.5-flash", instruction="Answer briefly."))
    try:
        await runner.run_debug("hello")
    finally:
        await runner.close()

asyncio.run(main())` },
  { id: "agentscope", name: "AgentScope", dependency: "agentscope==1.0.21", example: `import asyncio

from agentscope.agent import ReActAgent
from agentscope.message import Msg
from agentscope.model import OpenAIChatModel
from agentscope.formatter import OpenAIChatFormatter

async def main():
    agent = ReActAgent(name="demo", sys_prompt="Answer briefly.", model=OpenAIChatModel(model_name="gpt-4o-mini", stream=False), formatter=OpenAIChatFormatter())
    await agent(Msg("user", "hello", "user"))

asyncio.run(main())` },
]
function group(language: Guide["language"], category: Guide["category"], entries: [string, string, string, Guide["mode"]?][]): Guide[] {
  return entries.map(([id, name, dependency, mode]) => ({ id, name, dependency, language, category, mode }))
}

export const guides: Guide[] = [
  ...examples.map((entry): Guide => ({
    ...entry,
    language: entry.id === "eino" ? "Go" : "Python",
    category: ["openai-agents", "claude-agent-sdk", "google-adk"].includes(entry.id) ? "agentSdk" : "framework",
  })),
  {
    id: "mcp",
    name: "MCP",
    language: "Python",
    category: "tools",
    dependency: "mcp==1.25.0",
    example: `import asyncio
import socket
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.fastmcp import FastMCP

server = FastMCP("catalog", stateless_http=True, json_response=True)

@server.tool()
def lookup(query: str) -> str:
    return "42" if query == "price" else "unknown"

async def query_catalog(url):
    async with streamable_http_client(url) as (reader, writer, _):
        async with ClientSession(reader, writer) as client:
            await client.initialize()
            result = await client.call_tool("lookup", {"query": "price"})
            print(result.content[0].text)

async def run():
    http = uvicorn.Server(uvicorn.Config(server.streamable_http_app()))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        task = asyncio.create_task(http.serve(sockets=[listener]))
        try:
            while not http.started:
                if task.done():
                    raise RuntimeError("MCP server failed to start")
                await asyncio.sleep(0.01)
            await query_catalog(f"http://127.0.0.1:{port}/mcp")
        finally:
            http.should_exit = True
            await task

asyncio.run(run())`,
  },
  ...group("Python", "framework", [
    ["crewai", "CrewAI", "crewai >=0.80"],
    ["autogen", "AutoGen", "autogen-agentchat >=0.7,<0.8"],
    ["microsoft-agent-framework", "Microsoft Agent Framework", "agent-framework-core >=1.0"],
    ["qwen-agent", "Qwen-Agent", "qwen-agent >=0.0.20"],
    ["agno", "Agno", "agno >=2,<3"],
    ["llama-index", "LlamaIndex", "llama-index-core >=0.11.0"],
    ["agentuniverse", "agentUniverse", "agentuniverse==0.1.0a2 · Python >=3.10,<3.13", "unavailable"],
    ["deerflow", "DeerFlow", "bytedance/deer-flow (source) >=2,<3 · Python >=3.12", "unavailable"],
  ]),
  ...group("Python", "agentSdk", [["strands", "Strands Agents", "strands-agents >=1.50.2,<2"]]),
  ...group("Python", "modelSdk", [
    ["google-genai", "Google GenAI", "google-genai >=1.32,<3"],
    ["dashscope", "DashScope", "dashscope >=1.0"],
    ["litellm", "LiteLLM", "litellm >=1.0"],
    ["openai", "OpenAI", "openai >=1.26.0"],
    ["anthropic", "Anthropic", "anthropic >=0.16.0"],
    ["vertexai", "Vertex AI", "google-cloud-aiplatform==2.13.0"],
  ]),
  ...group("Python", "tools", [["a2a", "A2A", "a2a-sdk==1.4.1"]]),
  ...group("Python", "data", [
    ["mem0", "Mem0", "mem0ai==1.0.11"],
    ["weaviate", "Weaviate", "weaviate-client >=3,<5", "unavailable"],
  ]),
  ...goGuides,
  { id: "go-openai", name: "go-openai", language: "Go", category: "modelSdk", dependency: "github.com/sashabaranov/go-openai@v1.41.2", example: `package main

import (
    "context"
    "fmt"
    "os"

    "github.com/sashabaranov/go-openai"
)

func main() {
    key := os.Getenv("OPENAI_API_KEY")
    if key == "" { panic("OPENAI_API_KEY is required") }
    config := openai.DefaultConfig(key)
    if endpoint := os.Getenv("OPENAI_BASE_URL"); endpoint != "" {
        config.BaseURL = endpoint
    }
    client := openai.NewClientWithConfig(config)
    result, err := client.CreateChatCompletion(context.Background(), openai.ChatCompletionRequest{
        Model: "gpt-4o-mini",
        Messages: []openai.ChatCompletionMessage{{Role: "user", Content: "hello"}},
    })
    if err != nil { panic(err) }
    fmt.Println(result.Choices[0].Message.Content)
}` },
]

const pythonRelease = "0.10.0"
const upstream = {
  Python: { version: pythonRelease, url: `https://github.com/alibaba/loongsuite-python/releases/tag/v${pythonRelease}` },
  Go: { version: "1.15.0", url: "https://github.com/alibaba/loongsuite-go/releases/tag/v1.15.0" },
  Java: { version: "0.3.0", url: "https://github.com/alibaba/loongsuite-java/tree/v0.3.0" },
  TypeScript: { version: "0.1.1", url: "https://www.npmjs.com/package/@loongsuite/otel-util-genai/v/0.1.1" },
}

type Verification = {
  version: string
  dependency: string
  evidence: string
}

const candidates = [
  ...guides,
  { id: "java", language: "Java", category: "manual", name: "LoongSuite Java · otel-util-genai" } as const,
  { id: "nodejs", language: "TypeScript", category: "manual", name: "@loongsuite/otel-util-genai" } as const,
]

export function buildSupportMatrix(verified: Record<string, Verification>) {
  return candidates.map((guide) => {
    const { version, url } = upstream[guide.language]
    const dependency = "dependency" in guide ? guide.dependency : guide.name
    const record = verified[guide.id]
    if (guide.id === "deerflow") {
      return { ...guide, version, url: "https://github.com/bytedance/deer-flow", status: "alternative_path" as const }
    }
    if (guide.id === "weaviate") {
      return { ...guide, version, url, status: "requires_adapter" as const }
    }
    if (
      !("mode" in guide && guide.mode) &&
      record?.version === version &&
      record.dependency === dependency &&
      record.evidence.trim()
    ) {
      return { ...guide, version, url, status: "verified" as const, evidence: record.evidence }
    }
    return { ...guide, version, url, status: "not_verified" as const }
  })
}

export const supportMatrix = buildSupportMatrix({})

export const onboardingGuides = supportMatrix
  .filter((guide) => guide.status !== "alternative_path" && guide.status !== "requires_adapter" && !("mode" in guide && guide.mode === "unavailable"))
  .sort((left, right) => Number(right.status === "verified") - Number(left.status === "verified"))

export function environment(origin: string, uuid: string, key: string | null, language: Guide["language"] | "Java" | "TypeScript" = "Python") {
  const basic = key ? `Basic ${btoa(`${uuid}:${key}`)}` : "Basic <project-credential>"
  const auth = language === "Java" ? basic : encodeURIComponent(basic)
  return [
    "export OTEL_TRACES_EXPORTER=otlp",
    "export OTEL_METRICS_EXPORTER=none",
    "export OTEL_LOGS_EXPORTER=none",
    `export OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=${language === "Python" || language === "TypeScript" ? "NO_CONTENT" : "false"}`,
    ...(language === "Python" ? [
      "export OTEL_INSTRUMENTATION_MCP_CAPTURE_INPUT=false",
      "export ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS=false",
      "export ADK_CAPTURE_MCP_HTTP_BODIES=false",
    ] : []),
    "export OTEL_EXPORTER_OTLP_TRACES_PROTOCOL=http/protobuf",
    `export OTEL_EXPORTER_OTLP_TRACES_ENDPOINT='${origin}/api/public/otel/v1/traces'`,
    `export OTEL_EXPORTER_OTLP_TRACES_HEADERS='Authorization=${auth}'`,
  ].join("\n")
}

export function install(guide: Guide, complete = false) {
  const commands = setupCommands(guide, complete)
  return commands && [commands.install, commands.run].filter(Boolean).join(" && ")
}

const releasePlugins: Record<string, string> = {
  a2a: "a2a",
  mem0: "mem0",
  vertexai: "vertexai",
  agno: "agno",
  "llama-index": "llama-index",
  mcp: "mcp",
  openai: "openai-v2",
  "qwen-agent": "openai-v2",
  "openai-agents": "openai-agents",
}

function installReleasePlugin(plugin: string, requirements: string[]) {
  const wheel = `loongsuite_instrumentation_${plugin.replaceAll("-", "_")}-${pythonRelease}-py3-none-any.whl`
  return `python -c '
import hashlib, io, pathlib, subprocess, sys, tarfile, tempfile, urllib.request

url = "https://api.github.com/repos/alibaba/loongsuite-python/releases/assets/931989205"
request = urllib.request.Request(url, headers={"Accept": "application/octet-stream"})
archive_path = pathlib.Path("loongsuite-python-${pythonRelease}.tar.gz")
if archive_path.is_file():
    data = archive_path.read_bytes()
else:
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            data = response.read()
    except OSError as error:
        raise SystemExit(f"{error}. Download {archive_path} from https://github.com/alibaba/loongsuite-python/releases/tag/v${pythonRelease} into this directory and retry.")
if hashlib.sha256(data).hexdigest() != "a4d6a9bb0d80fb3caf56fda2ef5568bf1de1ccf4d0ecb7e0c01be37fb99376f0":
    raise SystemExit("LoongSuite release checksum mismatch")
with tempfile.TemporaryDirectory() as directory, tarfile.open(fileobj=io.BytesIO(data)) as archive:
    wheel = pathlib.Path(directory) / "${wheel}"
    wheel.write_bytes(archive.extractfile(wheel.name).read())
    subprocess.check_call([sys.executable, "-m", "pip", "install", str(wheel), *${JSON.stringify(requirements)}])
'`
}

export function setupCommands(guide: Guide, complete = false) {
  if (guide.mode === "unavailable") return null
  if (complete && !guide.example) return null
  if (guide.language === "Go") {
    const build = "otel go build -o ./instrumented-app . && ./instrumented-app"
    const initialize = complete
      ? `go mod init example.org/tracecheck && go get ${guide.dependency}`
      : null
    return { install: initialize, run: build }
  }
  const packages = [
    ...(complete ? [guide.dependency] : []),
    `loongsuite-distro==${pythonRelease}`,
    "opentelemetry-exporter-otlp-proto-http==1.45.2",
  ]
  const releasePlugin = releasePlugins[guide.id]
  if (releasePlugin) {
    if (guide.id === "qwen-agent") packages.push(`loongsuite-instrumentation-qwen-agent==${pythonRelease}`)
    if (guide.id === "openai") packages.push("wrapt==1.17.3", "httpx>=0.28.1,<1")
    return {
      install: installReleasePlugin(releasePlugin, packages),
      run: guide.id === "mem0" ? "MEM0_TELEMETRY=false loongsuite-instrument python app.py" : "loongsuite-instrument python app.py",
    }
  }
  const plugins = guide.id === "google-adk" ? [] : [guide.id]
  if (["deepagents", "langgraph"].includes(guide.id)) plugins.push("langchain")
  if (["deepagents", "langchain"].includes(guide.id)) plugins.push("langgraph")
  packages.push(...plugins.map((name) => `'loongsuite-instrumentation-${name}${complete ? "[instruments]" : ""}==${pythonRelease}'`))
  if (guide.id === "agentscope" && complete) {
    packages.push("mcp==1.30.0", "greenlet==3.5.6", "tqdm==4.70.2", "openai==2.25.0", "httpx==0.28.1")
  }
  const disabled = guide.id === "google-adk" ? "google-adk" : guide.id === "deepagents" ? "langchain,langgraph" : null
  const runtime = disabled
    ? `OTEL_PYTHON_DISABLED_INSTRUMENTATIONS="\${OTEL_PYTHON_DISABLED_INSTRUMENTATIONS:+$OTEL_PYTHON_DISABLED_INSTRUMENTATIONS,}${disabled}" loongsuite-instrument python app.py`
    : "loongsuite-instrument python app.py"
  return {
    install: `python -m pip install ${packages.join(" ")}`,
    run: runtime,
  }
}
