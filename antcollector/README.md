# AI Vision OTLP 网关

Antcollector 接收经授权的 OTLP traces、logs、metrics，通过 OTLP HTTP 转发到 SigNoz ingest 端点。SigNoz 负责存储写入与查询。

## 组件

| 阶段 | 组件 | 用途 |
|---|---|---|
| 接收 | `otlp` | HTTP / gRPC 三类遥测 |
| 认证 | `aivisionauth` | 校验平台签发的采集令牌 |
| 处理 | `memory_limiter`、`spaceauth`、`modelbilling`、`batch` | 限制内存、写入可信空间与 Agent 身份、识别模型订阅、批处理 |
| 转发 | `otlphttp/signoz` | 携带内部密钥，将三类遥测转发到 SigNoz |
| 调试 | `pprof` | 性能诊断 |

唯一部署配置为 [gateway.yaml](conf/antcollectorsignoz/gateway.yaml)。空间身份来自认证结果，客户端自报属性不能覆盖它。
Agent 插件直接写入外部 Langfuse 时继续使用原 exporter。AI Vision 的 Langfuse 兼容入口将通过认证的 OTLP 转发至此网关。

When `AIVISION_TRACE_DELETION_EPOCH` enables native Trace deletion, the gateway
checks native OTLP Trace IDs within the authenticated Agent before queueing
traces or logs. Each probe covers up to 1,000 distinct IDs. All probes share
a one-second deadline. Empty batches and records without a Trace ID use the
Agent-wide check. The gateway returns HTTP 503 with `Retry-After` or gRPC
`UNAVAILABLE` only when every probe reports `source_busy`. A mixed batch
continues to SigNoz, which checks each Trace at write time. Older data planes
may still apply the Agent-wide gate or omit the check entirely. After batching, traces and logs are split
by authenticated organization, Space and Agent before exporter queue and
retry. Metrics keep the existing flow.

The gateway accepts OTLP HTTP and gRPC requests up to 64 MiB. By default, after trace
processors combine incoming spans, the OTLP HTTP exporter splits outgoing
trace requests at 60 MiB using their configured protobuf or JSON encoding.
Each piece enters the existing exporter queue independently. An individual
span that exceeds this bound is reported as a permanent rejection while
other spans continue. Recoverable failures retain only their failed spans
for retry. Media capture integrations apply their file and aggregate budgets
before export so oversized media can retain text and explicit budget markers.

## Optional Trace retry isolation

For an isolated trial, enable `SIGNOZ_AIVISION_TRACE_RETRY_ENABLED=true`
first on the matching SigNoz receiver, then on the gateway. Drain older
queues before cutover. The receiver tracks applied versions in the same
transaction as the write. A gateway alone cannot protect the database
from a full sender replay. See the [paired replay checks and limits](../docs/testing/trace-retry-and-diagnosis-oceanseek-20261228.md).

The enabled gateway queues each
Trace ID independently within its authenticated organization, Space and Agent.
The flag defaults to off. Only `true`, `false` and an empty setting are
accepted. Invalid settings prevent startup. This applies to traces and logs
sent through `otlphttp/signoz`, with either the legacy writer or W1. Other
exporters, metrics, compression and retry intervals keep their existing
configuration.

For example, if the writer returns HTTP 503 for Trace A during deletion and
accepts Trace B, the exporter retries A alone. Records retain their order
within a Trace. Concurrent queue consumers may deliver different Traces in
any order. Each additional request uses a queue slot. Check queue saturation,
request rate and downstream capacity before enabling this option. The
receiver still acknowledges asynchronous queue admission. A sender replay
or queue admission failure can still repeat earlier deliveries.

The gateway groups records without an OTLP Trace ID separately. It keeps the
existing scoped batch when Space or Agent identity is unavailable, when a
missing Span ID would be derived from a different position, or when distinct
Traces may share an explicit log UID. This includes structured or binary UID
values. It also keeps a scope together if splitting it would exhaust the
input's 8 MiB budget for repeated resource and instrumentation scope headers.
The estimate uses protobuf size plus 128 bytes per repeated wrapper. The
existing request size limits still apply. These fallback cases can retry
multiple Traces together.

Run the local HTTP queue regression from `antcollector/` with
`go test -mod=vendor -count=1 -v ./exporter/boundedotlphttpexporter -run TestRetryQueuesOnlyBusyTrace`.
It injects a single HTTP 503 and checks the records delivered by the real
asynchronous exporter, including the default and gzip configurations.

### Optional nonblocking retry scheduling

Set `SIGNOZ_AIVISION_TRACE_RETRY_ISOLATION_ENABLED=true` on the gateway
only after enabling the paired Trace retry profile above. This additional
switch defaults to off. An invalid value or enabling it without
`SIGNOZ_AIVISION_TRACE_RETRY_ENABLED=true` prevents startup.

The scheduler replaces the blocking retry loop for traces and logs sent to
`otlphttp/signoz`. A delayed request holds a queue slot and releases its
worker. Due retries have priority on all but one worker, so first attempts
can still make progress. All workers can serve first attempts.

By default, W1 traces use `min(num_consumers, 2)` workers to match the receiver's two
admission slots. At most one retry runs alongside a first attempt. This
limit includes synchronous first attempts and applies to each exporter
instance independently. Other gateways may still compete for the same
receiver slots. Logs and non-W1 traces use the configured worker count,
so four workers allow up to three concurrent retries. Slow first attempts,
an unavailable service or full queues can still delay or reject traffic.

- Each signal has one in-memory queue. Initial sends, running requests and
  delayed retries together count against `queue_size` and 96 MiB of
  uncompressed protobuf data. Decoded data, HTTP buffers and runtime overhead
  consume additional memory. An envelope that cannot fit by itself is a
  permanent error. Existing W1 limits and grouping fallbacks still apply.
- For queues larger than one slot, reserve 6 MiB and the smaller of
  `ceil(queue_size / 16)` and `floor(effective_workers / 2)` slots for
  synchronous first attempts. This limits asynchronous admissions before a
  burst can turn entirely into delayed retries. With 10,000 slots and four
  configured workers, W1 traces reserve one slot and other signals using
  this scheduler reserve two. The asynchronous byte limit is 90 MiB.
  A one-slot queue retains its original backpressure behavior.
- An envelope that would cross this soft limit can borrow an available
  worker permit for one synchronous HTTP attempt, within the same hard
  limits. The caller waits for that result. A temporary failure returns
  a retryable error to the caller without adding a hidden retry. A full
  reserve, all workers busy or the hard queue limit also cause backpressure.
  Existing queued work retains its retry budget.
- Use at least two consumers, positive queue size and HTTP timeout, and
  enabled retries with positive intervals, multiplier of at least one and a
  finite, positive `max_elapsed_time`. Persistent queues are unsupported.
  The supplied gateway configuration already meets these requirements.
- The real OTLP HTTP client handles each attempt. HTTP 429 and 503 apply the
  later of exponential backoff and `Retry-After` (seconds or HTTP date).
  The retry deadline starts at the first attempt. A retry beyond that
  deadline expires without sending early. Shutdown stops admission and
  drains for up to 30 seconds or the caller's earlier deadline. A drain
  timeout cancels pending work and returns an error. The queue is volatile.
- The supplied gateway passes trace and log requests directly from the last
  processor to this queue. A full queue returns HTTP 503 with
  `Retry-After: 1` or gRPC `Unavailable`. Success normally acknowledges
  asynchronous admission. Only the reserved first attempts wait for an
  upstream response. Replaying a partially admitted request can repeat
  accepted items. A custom upstream asynchronous processor or a fan-out to
  multiple exporters can still acknowledge requests before queue admission.
  Metrics and other exporters keep their existing pipelines.

Monitor `aivision.exporter.outstanding_batches`,
`aivision.exporter.outstanding_bytes` and `aivision.exporter.delivery_items`
by signal. The `synchronous` event counts reserved first attempts. The
`acknowledged` event counts input items in requests the OTLP exporter
acknowledged. A successful response can contain OTLP `partial_success`.
The exporter logs rejected counts and does not retry that envelope.
An acknowledgment therefore cannot establish how many records were stored.
Other events track retries, rejected admission, oversized envelopes,
permanent errors, expiry and shutdown. The underlying exporter counts
individual HTTP attempts, including transient failures that later recover.

Run the actual gateway startup and queue tests from `antcollector/` with
`go test -mod=vendor -race -count=1 ./cmd/app ./exporter/boundedotlphttpexporter -run 'TestRetry(Isolation|After)'`.
The tests use synthetic requests and local HTTP and gRPC listeners.

### Optional remote W1 send window

For an isolated trial, set
`SIGNOZ_AIVISION_TRACE_SEND_WINDOW_ENABLED=true` on Antcollector.
The flag defaults to off. It applies only to traces on `otlphttp/signoz`
and requires W1, Trace retry grouping and retry isolation. Invalid flag
values and missing prerequisites fail exporter creation. Use the matching
SigNoz concurrency trial for receiver feedback.

- Each small, single-Span protobuf request (up to 64 KiB) asks for
  `X-Signoz-W1-Feedback: 1`. The receiver independently classifies the
  payload. A successful ordinary write can return
  `X-Signoz-W1-Service-Us`, including admission and storage time.
  This is an optional scheduling hint. Continue to check OTLP receipts
  and storage separately.
- Start with two in-flight HTTP attempts. If the measured transport
  time minus reported service is at least 40 ms and service is below
  50 ms, add one permit per eligible response, up to
  `min(num_consumers, 4)`. Space expanded sends 20–30 ms apart. A slow
  success on that path caps the window at three, or two at 100 ms of
  service. It spaces sends by 35 ms and pauses growth for one round trip,
  up to 250 ms. Additional permits require a healthy timing sample within
  75 ms. This guards against silence before a slow response arrives.
  Missing or invalid timing on success or a short path restores the
  two-permit limit. Receiver write concurrency is unchanged.
- A small-request 429 or transport failure reduces the window to two
  with 25 ms spacing for a one-second cooldown. A 503 can be scoped
  to one Trace. Both status codes keep their individual retry deadlines.
  At most one retry and one sender-classified bulk request can run at once.
  Fresh and retry queues each select the oldest eligible class. All
  classes share the existing item and byte limits. Only small requests
  can borrow the synchronous reserve.
- When the oldest waiting first attempt of a class has waited one second,
  refuse new admissions to that class with a retryable error. Allow up to
  one more second only for ordinary traffic with two confirmed first
  attempts in the last 500 ms, including one in the last 250 ms. Neither
  retries nor direct or bulk sends qualify. Track the
  `backpressure` outcome on `aivision.exporter.delivery_items`.
  Already accepted items retain their original retry policy. This gate
  applies only to new offers. A client must
  honor backpressure. Never treat a rejected offer as an acknowledgment.

Run `go test -mod=vendor -race -count=1 ./cmd/app ./exporter/boundedotlphttpexporter -run TestSendWindow`
to check activation, timing feedback, retry and bulk isolation, and
HTTP and gRPC backpressure through the gateway. Drain the queue before
disabling the trial. The default deployment does not enable it.

## Optional Trace write isolation (W1)

For an isolated trial, set `SIGNOZ_AIVISION_TRACE_W1_ENABLED=true` on the
gateway and the matching SigNoz native writer. Coordinate the switch across
all writers and drain existing queues before changing profiles. The default
is off. An invalid boolean prevents gateway startup. The supplied
[gateway configuration](conf/antcollectorsignoz/gateway.yaml) needs no edits.

The Trace batch processor passes each input request through separately.
W1 alone keeps the existing batching for logs and metrics. Within each
request the exporter groups by authenticated organization, Space and Agent, then queues
uncompressed protobuf envelopes of at most 4 MiB, 256 Spans, 128 resources
and 256 scopes. This also applies to JSON input. The exporter checks nested
values, attributes, events, links and traversal work against the native
structural budgets. The external receiver still uses its existing limits.

All versions of a Trace ID and Span ID within one authenticated group stay
in a single envelope for native conflict detection. If that set cannot fit,
the gateway drops the set and logs the rejected Span count without payloads.
It continues queuing other sets. A wholly unpackable request returns a
permanent error. A mixed request can succeed with local rejections. Queue
failures remain errors and the exporter preserves the retryable subset.

The `sending_queue` remains asynchronous. Success acknowledges queue admission
for eligible Spans only. It provides neither a durable commit receipt nor
per-Span downstream outcomes. Native admission can still reject a Span that
fits a gateway envelope. See the [capacity decision](../docs/adr/trace-data-flow/layered-capacity-isolation.md)
for the separate external acknowledgment profile.

## Model billing evidence

The trace pipeline preserves a per-call `aivision.billing.mode` supplied by
the model connection (`subscription` or `pay_as_you_go`). If the mode is absent,
`modelbilling` recognizes dedicated model endpoints for Baidu Qianfan Token Plan
Personal and GLM Coding Plan OpenAI Chat Completions (BigModel and Z.ai).
It uses `url.full`, then `http.url`, or the combination of `server.address`
and `url.path` from the same model span. A hostname alone is insufficient.

The processor fills `gen_ai.provider.name` when missing and can correct a
model-prefix guess marked by the Langfuse compatibility bridge. An explicit
provider is preserved. For shared routes, custom proxies, and other providers,
report the mode explicitly for each model call. Subscription identification
does not use or require a provider credential.

## 构建与验证

源码构建需要 Go 1.26.11 或更高版本。

```bash
go build -mod=vendor -o app ./cmd/app
go test -mod=vendor ./...
./app --config conf/antcollectorsignoz/gateway.yaml
```

运行前设置以下环境变量：

| 变量 | 用途 |
|---|---|
| `AIVISION_INGEST_SECRET` | 与 AI Vision 后端一致的采集令牌签名密钥 |
| `SIGNOZ_INGEST_ENDPOINT` | SigNoz ingest 地址，例如 `http://signoz-ob:8080` |
| `SIGNOZ_INGEST_INTERNAL_KEY` | 与 SigNoz 一致的内部转发密钥 |
| `AIVISION_BACKEND_ENDPOINT` | 设置后 `spaceauth` 会查询 Space/Agent 是否仍允许写入：归档的空间即使令牌未过期也拒收，无法确认准入状态时返回可重试错误。兼容的网关需先于后端开放 Archive 部署；之后即使关闭 `AIVISION_SPACE_ARCHIVE_ENABLED`，已有归档空间的拦截仍然生效 |

整套服务部署见 [Docker 部署](https://aivision.mintlify.site/zh-CN/deployment/docker)。

## scratch 运行镜像

镜像保留静态 Collector、默认配置和原 Alpine 信任库的 CA 证书，时区数据嵌入 Go 二进制，可通过 `TZ` 配置。默认管线支持只读根文件系统，不需要额外的可写 `/tmp`；自定义文件日志或性能剖析输出需要挂载对应的可写目录。

Run `/app/collector healthcheck` for local liveness: the pprof endpoint on
`127.0.0.1:13133` must return HTTP 200 within two seconds. Add `--ready` to also
require an HTTP 401 from an empty, unauthenticated OTLP POST on port 4318 and
HTTP 200 from `${SIGNOZ_INGEST_ENDPOINT}/api/v1/ready`. Each request has a
two-second timeout; configure the outer readiness timeout to at least eight
seconds. Redirects, unexpected HTTP statuses and unsupported arguments fail.
The data backend must implement this SQL readiness endpoint: it runs a read-only
`SELECT 1` with a one-second deadline and returns HTTP 503 on database failure.
Its plain `/api/v1/health` stays available during a database outage and is not a
readiness substitute. Older images returning HTTP 404 fail the check.
Downstream failures affect readiness only. These probes do not replace signed
OTLP ingestion and query validation.

Compose 部署需要同时使用包含原生探针配置的新版 CLI/blueprint。从源码构建时应一起更新 CLI，避免旧健康检查继续调用镜像中不存在的 curl 或 Bash。产品日常状态与日志使用 `aiv status`、`aiv logs -n 80 ingest-gateway`，并保留原 target、namespace、workdir、blueprint 或 Compose file/env 参数。镜像没有 shell；底层只读排障可用宿主机的 `docker logs` 查看日志、`docker cp` 检查配置，或访问已映射的 pprof 端口。探针的直接执行方式见 [命令说明](cmd/app/README.md#container-health-probes)。

依赖采用 vendor 模式。网关基于公开上游版本构建，并在 vendor 中保留下述兼容补丁。裁剪基于网关和组件测试在 Linux amd64/arm64、macOS arm64 的依赖集合。保留模块的平台源码、嵌入资源与许可证。

The vendored `go-m1cpu` frequency reader checks for missing, non-data, or truncated
IOKit voltage-state properties before reading them. Some Apple Silicon hosts do
not expose these properties; CPU frequency stays unavailable (zero) instead of
crashing the gateway during package initialization. Preserve this guard when
refreshing vendor until the upstream dependency provides equivalent validation.

The vendored OTLP HTTP receiver carries a local retry-status patch in
`vendor/go.opentelemetry.io/collector/receiver/otlpreceiver/otlphttp.go`.
Export failures already classified as gRPC `Unavailable` (including memory
limiter refusals) return HTTP 503 with `Retry-After: 1`; permanent and unknown
export failures retain HTTP 500. The receiver also registers each configured
route alongside the standard route, with the same authentication middleware.
Preserve these patches when refreshing vendor. The public-factory
regression test at `scripts/test/receiver/otlphttp_test.go` runs in the normal
`go test -mod=vendor ./...` suite and checks all three signals, default and
custom routes, JSON and protobuf, recovery, malformed input, and authentication.

The vendored HTTP configuration applies the configured body size to both
wire bytes and decoded bytes. The gateway retains streaming Snappy decoding so
the configured limit also applies during that path. The gRPC Zstd codec keeps
its decoder synchronous and releases it when gRPC finishes reading.
[OpenTelemetry Collector change #10289](https://github.com/open-telemetry/opentelemetry-collector/pull/10289)

The HTTP and gRPC Zstd decoders bound the history window by the configured
request or receive size, with an 8 MiB minimum for default encoders and the
library maximum as a ceiling. The process-wide gRPC codec uses the largest
configured receive limit. Preserve this backport when refreshing vendor.
[OpenTelemetry Collector change #16281](https://github.com/open-telemetry/opentelemetry-collector/pull/16281)

The gateway uses OpenTelemetry Collector's built-in receiver and exporter
self-telemetry. Its vendored exporter modules come from upstream `v0.102.1`,
with the trace request limit applied in the `exporter/boundedotlphttpexporter`
wrapper. The receiver starts from public upstream `v0.102.1`, and pdata starts
from public upstream `v1.9.0`. The local pdata compatibility code preserves
Table rows when decoding, copying, counting and forwarding OTLP. Table and
the upstream metric Metadata field can coexist. Use
`-mod=vendor` for product builds. Refreshing vendor requires retaining the
compatibility code and rerunning the receiver and pdata regression tests.
