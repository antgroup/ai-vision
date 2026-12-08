import assert from "node:assert/strict"
import { test } from "node:test"
import { readFileSync } from "node:fs"
import ts from "typescript"
import { traceRecordedTextPart } from "../src/components/traces/shared/traceCodeTextParts.ts"
import {
  tracePreviewFileName,
  traceRecordedFileName,
} from "../src/components/traces/shared/tracePreviewFileName.ts"

// Load the projection with its privacy dependency, as the DOM harness does.
const source = readFileSync(
  new URL(
    "../src/components/traces/shared/traceMediaProjection.ts",
    import.meta.url
  ),
  "utf8"
)
const js = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS },
}).outputText
const module = {
  exports: {} as {
    traceArtifactMediaParts: (
      value: unknown,
      existingParts?: readonly unknown[]
    ) => unknown
    traceMediaParts: (value: unknown) => unknown
  },
}
new Function("module", "exports", "require", js)(
  module,
  module.exports,
  (id: string) => {
    if (id === "./traceCodeTextParts") return { traceRecordedTextPart }
    if (id === "./tracePreviewFileName")
      return { tracePreviewFileName, traceRecordedFileName }
    return { hasPrivacyMarker: (v: string) => /\[REDACTED/.test(v) }
  }
)
const project = module.exports.traceMediaParts

test("recorded artifact URLs preserve signatures and reject filtered or unsafe sources", () => {
  const slides = {
    filename: "Review deck.pptx",
    contentType:
      "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    download_url:
      "https://files.example/deck?signature=signed%2Bquery&expires=123",
  }
  assert.deepEqual(project(slides), [
    {
      kind: "media",
      mime: slides.contentType,
      source: slides.download_url,
      fileName: slides.filename,
    },
  ])
  assert.deepEqual(
    project([
      { ...slides, download_url: "javascript:alert(1)" },
      { ...slides, download_url: "https://name:secret@files.example/deck" },
      { ...slides, download_url: "[REDACTED]" },
      { ...slides, filename: "[REDACTED]" },
    ]),
    [
      { kind: "invalid", reason: "invalid" },
      { kind: "invalid", reason: "invalid" },
      { kind: "invalid", reason: "filtered" },
      { kind: "invalid", reason: "filtered" },
    ]
  )
  assert.deepEqual(
    module.exports.traceArtifactMediaParts({
      artifacts: [
        { id: "opaque", download_url: "https://files.example/report.pdf" },
        {
          mime_type: "application/octet-stream",
          url: "https://files.example/other.pdf",
        },
      ],
    }),
    [
      {
        kind: "media",
        mime: "application/pdf",
        source: "https://files.example/report.pdf",
      },
      {
        kind: "media",
        mime: "application/pdf",
        source: "https://files.example/other.pdf",
      },
    ]
  )
  assert.equal(
    project({
      type: "http_response",
      contentType: "text/plain",
      url: "https://example.test/status",
    }),
    null
  )
  assert.equal(
    project({ download_url: "https://files.example/report.pdf" }),
    null
  )
  assert.deepEqual(
    project({ type: "file", download_url: "https://files.example/report.pdf" }),
    [
      {
        kind: "media",
        mime: "application/pdf",
        source: "https://files.example/report.pdf",
      },
    ]
  )
})

test("file labels preserve declared names across inline, remote and stored media", () => {
  const image = {
    type: "image_url",
    image_url: { url: "https://example.invalid/blob" },
  }
  const parts = project([
    {
      type: "file",
      mime_type: "text/html",
      data: "AAAA",
      filename: "报告.html",
    },
    { ...image, image_url: { ...image.image_url, file_name: "Chart.png" } },
    {
      type: "aivision_attachment",
      id: "a".repeat(64),
      mimeType: "text/markdown",
      fileName: "Notes.md",
    },
    ...["private/folder.png", "results.png?token=secret", "[REDACTED].png"].map(
      (filename) => ({ ...image, filename })
    ),
  ]) as Array<{ kind: string; fileName?: string }>
  assert.ok(parts.every((part) => part.kind === "media"))
  assert.deepEqual(
    parts.map((part) => part.fileName),
    ["报告.html", "Chart.png", "Notes.md", undefined, undefined, undefined]
  )
})

test("typed file URLs and nested artifact collections preserve the recorded source", () => {
  const url = "https://files.example/report.pdf?signature=signed%2Bquery"
  const media = [{ kind: "media", mime: "application/pdf", source: url }]
  assert.deepEqual(project({ type: "file", url }), media)
  assert.deepEqual(project({ type: "file", file_url: url }), media)
  assert.deepEqual(
    project({
      type: "file",
      url: "https://name:secret@files.example/report.pdf",
    }),
    [{ kind: "invalid", reason: "invalid" }]
  )
  assert.equal(project({ type: "http_response", url }), null)

  const artifacts = [{ download_url: url }]
  const projectArtifacts = module.exports.traceArtifactMediaParts
  assert.deepEqual(
    projectArtifacts({
      status: "success",
      result: { artifacts, output: { attachments: artifacts } },
    }),
    media
  )
  assert.deepEqual(
    projectArtifacts(
      { result: { attachments: artifacts }, files: [{ type: "file", url }] },
      media
    ),
    []
  )
  assert.deepEqual(
    projectArtifacts({
      metadata: { artifacts },
      content: [
        { type: "text", text: "quoted", result: { artifacts } },
        { role: "user", content: JSON.stringify({ artifacts }) },
      ],
    }),
    []
  )
})

test("artifact discovery stays within its depth and node budgets", () => {
  const reference = {
    artifacts: [{ download_url: "https://files.example/report.pdf" }],
  }
  let nested: unknown = reference
  for (let depth = 0; depth < 100; depth++) nested = { result: nested }
  const projectArtifacts = module.exports.traceArtifactMediaParts
  assert.deepEqual(projectArtifacts(nested), [])
  assert.deepEqual(
    projectArtifacts({
      result: Array.from({ length: 30_000 }).concat(reference),
    }),
    []
  )
})

test("recognized result envelopes supply file actions without decoding quoted chat text", () => {
  const pdf = "https://files.example/typed.pdf"
  const wav = "https://files.example/download?signature=recorded"
  const file = { type: "pdf", url: pdf }
  const artifact = {
    filename: "recorded.wav",
    mime_type: "binary/octet-stream",
    download_url: wav,
  }
  const result = { artifacts: [file, artifact] }
  const projectArtifacts = module.exports.traceArtifactMediaParts
  assert.deepEqual(
    projectArtifacts({
      result: file,
      output: JSON.stringify(result),
      messages: [{ role: "assistant", content: JSON.stringify(result) }],
    }),
    [
      { kind: "media", mime: "application/pdf", source: pdf },
      {
        kind: "media",
        mime: "audio/wav",
        source: wav,
        fileName: "recorded.wav",
      },
    ]
  )
  assert.deepEqual(
    projectArtifacts([
      { role: "assistant", content: JSON.stringify(result) },
      { role: "user", parts: [JSON.stringify(result)] },
      {
        result: JSON.stringify({
          ...result,
          padding: "x".repeat(4 * 1024 * 1024),
        }),
      },
      { result: JSON.stringify(result).slice(0, -1) },
    ]),
    []
  )
})

test("recorded filenames resolve generic download MIME across supported file types", () => {
  const files = [
    ["photo.avif", "image/avif"],
    ["recording.wav", "audio/wav"],
    ["clip.webm", "video/webm"],
    ["report.pdf", "application/pdf"],
    ["notes.md", "text/markdown"],
    ["report.html", "text/html"],
    [
      "briefing.pptx",
      "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ],
  ]
  const filesWithMime = files.map(([filename, mime], i) => ({
    filename,
    mime,
    url: `https://files.example/download?id=${i}`,
  }))
  const result = project(
    filesWithMime.map(({ filename, url }) => ({
      type: "file",
      filename,
      mime_type: "application/octet-stream",
      download_url: url,
    }))
  )
  assert.deepEqual(
    result,
    filesWithMime.map(({ filename, mime, url }) => ({
      kind: "media",
      fileName: filename,
      mime,
      source: url,
    }))
  )
})

test("generic file evidence works in recorded envelopes and canonicalizes the Markdown MIME", () => {
  const pdf = "https://files.example/report.pdf"
  const markdown = "https://files.example/report.md"
  const result = {
    result: [
      { mime_type: "application/pdf", url: pdf },
      {
        filename: "report.md",
        contentType: "Text/X-Markdown; charset=utf-8",
        url: markdown,
      },
      { contentType: "application/pdf", url: "https://files.example/page" },
    ],
  }
  assert.deepEqual(module.exports.traceArtifactMediaParts(result), [
    { kind: "media", mime: "application/pdf", source: pdf },
    {
      kind: "media",
      mime: "text/markdown",
      source: markdown,
      fileName: "report.md",
    },
  ])
  assert.deepEqual(
    module.exports.traceArtifactMediaParts({
      content: [{ role: "assistant", content: JSON.stringify(result) }],
    }),
    []
  )
  assert.deepEqual(project("data:text/x-markdown;base64,SGk="), [
    {
      kind: "media",
      mime: "text/markdown",
      source: "data:text/x-markdown;base64,SGk=",
    },
  ])
})

test("explicit media preserves order and rejects filtered, invalid, unsupported and oversized data", () => {
  const result = project([
    { type: "text", text: "first" },
    { type: "input_image", image_url: "https://example.test/a" },
    { type: "input_audio", input_audio: { data: "broken!", format: "wav" } },
    {
      type: "document",
      source: {
        media_type: "application/pdf",
        data: "[FILTERED_INLINE_IMAGE]",
      },
    },
    {
      type: "document",
      source: { media_type: "application/x-unknown", data: "AAAA" },
    },
    {
      type: "document",
      source: {
        media_type: "application/pdf",
        data: "A".repeat(4 * 1024 * 1024 + 4),
      },
    },
    { type: "text", text: "last" },
  ]) as Array<{ kind: string; reason?: string }>
  assert.deepEqual(
    result.map((v) => v.kind),
    ["text", "media", "invalid", "invalid", "invalid", "invalid", "text"]
  )
  assert.deepEqual(
    result.slice(2, 6).map((v) => v.reason),
    ["invalid", "filtered", "unsupported", "budget"]
  )
  assert.equal(project("SGVsbG8="), null)
  assert.equal(project({ arbitrary: "data:image/png;base64,AAAA" }), null)
})

test("only known text blocks use string content and keep text precedence", () => {
  const unknown = { type: "custom_payload", content: "Keep this field." }
  const image = {
    type: "image_url",
    image_url: { url: "https://example.test/image.png" },
  }
  const content = { type: "input_text", content: "Caption" }
  assert.deepEqual(
    project([
      content,
      image,
      { type: "output_text", text: "", content: "Ignored" },
      { type: "text", text: 1, content: "Fallback" },
      unknown,
    ]),
    [
      { kind: "text", text: "Caption" },
      { kind: "media", mime: "image/png", source: image.image_url.url },
      { kind: "text", text: "" },
      { kind: "text", text: "Fallback" },
      { kind: "unknown", value: unknown },
    ]
  )
  assert.equal(project([content]), null)
})

test("SDK private media references remain unavailable and are never loaded", () => {
  const result = project([
    {
      type: "image_url",
      image_url: {
        url: "@@@langfuseMedia:type=image/jpeg|id=example|source=base64_data_uri@@@",
      },
    },
  ]) as Array<{ kind: string; reason?: string }>
  assert.deepEqual(result, [{ kind: "invalid", reason: "externalReference" }])
})

test("large valid inline media reports its budget without exhausting the call stack", () => {
  const encoded = "A".repeat(7 * 1024 * 1024)
  assert.deepEqual(
    project({ type: "image", mime_type: "image/png", data: encoded }),
    [{ kind: "invalid", reason: "budget" }]
  )
  assert.deepEqual(project(`data:image/png;base64,${encoded}`), [
    { kind: "invalid", reason: "budget" },
  ])
})

test("typed tool output URLs are recognized without guessing untyped URLs", () => {
  const value = {
    summary: "Generated image",
    imageUrl: "https://example.invalid/image",
    mimeType: "image/png",
    width: 512,
  }
  assert.deepEqual(project(value), [
    { kind: "media", mime: "image/png", source: value.imageUrl },
  ])
  assert.equal(project({ imageUrl: value.imageUrl }), null)
  assert.deepEqual(
    project({ imageUrl: value.imageUrl, mimeType: "image/svg+xml" }),
    [{ kind: "media", mime: "image/svg+xml", source: value.imageUrl }]
  )
})

test("typed input and output fields share the same media types", () => {
  const samples = [
    ["imageUrl", "image/png"],
    ["audioUrl", "audio/wav"],
    ["videoUrl", "video/webm"],
    ["fileUrl", "application/pdf"],
    ["url", "text/plain"],
    ["url", "text/markdown"],
  ] as const
  for (const [field, mime] of samples) {
    const source = "https://example.invalid/resource"
    assert.deepEqual(project({ [field]: source, mimeType: mime }), [
      { kind: "media", mime, source },
    ])
    assert.deepEqual(
      project({ type: "file", source: { url: source, media_type: mime } }),
      [{ kind: "media", mime, source }]
    )
  }
})

test("HTML file bodies and declared URLs reach the static preview path", () => {
  const mime = "text/html"
  const data = Buffer.from("<h1>Example</h1>").toString("base64")
  const source = "https://example.invalid/report.html"
  assert.deepEqual(
    project([
      { type: "file", source: { media_type: mime, data } },
      { type: "file", mime_type: mime, url: source },
    ]),
    [
      { kind: "media", mime, source: `data:${mime};base64,${data}` },
      { kind: "media", mime, source },
    ]
  )
  assert.deepEqual(
    project({
      type: "aivision_attachment",
      mimeType: mime,
      id: "b".repeat(64),
    }),
    [{ kind: "invalid", reason: "unsupported" }]
  )
})

test("server-side unavailable media renders an error without parsing source Base64", () => {
  assert.deepEqual(
    project([{ type: "aivision_media_error", reason: "budget" }]),
    [{ kind: "invalid", reason: "budget" }]
  )
  assert.deepEqual(
    project([{ type: "aivision_media_error", reason: "invalid" }]),
    [{ kind: "invalid", reason: "invalid" }]
  )
})
