# AI Vision Skills

[ob-labs/ai-vision-skills](https://github.com/ob-labs/ai-vision-skills) is the
maintained source for AI Vision Skills, including their bundled references,
scripts, and tests. If access is restricted, authenticate
with a GitHub account that can read the repository. Product source, CLI builds,
deployment assets, images, and product releases are maintained in the
[official AI Vision repository](https://github.com/antgroup/ai-vision).

| Skill | Purpose |
|---|---|
| [`aivision-quickstart`](https://github.com/ob-labs/ai-vision-skills/tree/main/skills/aivision-quickstart) | Connect an agent, verify its first trace, or try a demo on an existing instance |
| [`aivision-deploy`](https://github.com/ob-labs/ai-vision-skills/tree/main/skills/aivision-deploy) | Deploy, verify, and upgrade AI Vision using released CLI assets |
| [`aivision-trace`](https://github.com/ob-labs/ai-vision-skills/tree/main/skills/aivision-trace) | Inspect a trace by ID, find slow calls, or export traces |
| [`aivision-metric`](https://github.com/ob-labs/ai-vision-skills/tree/main/skills/aivision-metric) | Query latency, errors, and available usage metrics |

## Help a user see their first trace

When a user asks to connect an agent or framework, check which Skills are already
available. [Install any missing Skills](#install-or-migrate) from the catalog
above. Read each `SKILL.md` and keep its references and scripts together.

1. **Find the instance.** Reuse the user's AI Vision URL and space. If they need
   a new instance, use `aivision-deploy` to check the Linux Docker host and
   deploy [All-in-One](https://aivision.mintlify.site/en/deployment/all-in-one).
   Have the user sign in locally and confirm the target space.
2. **Connect the requested target.** Use `aivision-quickstart` to open **Agent Access**.
   - **Agent app (Codex).** Choose the [app](../ai-vision/agent-plugins/README.md)
     the user wants to trace, which may differ from the setup assistant. Review
     the [collection mode](https://aivision.mintlify.site/en/guides/privacy),
     follow the setup guide on the app's host, and restart the app. For Codex,
     confirm hook approvals and ask it to read a test project's README in a new session.
   - **Framework (LangChain).** For a Python app, select **Via Langfuse SDK**
     and use the project's connection settings with the
     [LangChain example](../ai-vision/agent-plugins/langfuse/examples/langchain.yaml).
     Run one request with the tracing callback enabled and note its trace ID.
3. **Verify the trace.** Find [that run](https://aivision.mintlify.site/en/web-quickstart#first-trace)
   in the same space and agent by trace ID or start time. Reopen the trace URL
   while signed in and send the user that link with one call's name, status,
   and duration. Keep the trace private. If the trace is missing,
   [troubleshoot collection](https://aivision.mintlify.site/en/help/no-data).
   Keep sample traces clearly labeled as examples.

## Install or migrate

For a new global installation:

```bash
npx skills add ob-labs/ai-vision-skills --skill aivision-quickstart --global
npx skills add ob-labs/ai-vision-skills --skill aivision-deploy --global
npx skills add ob-labs/ai-vision-skills --skill aivision-trace --global
npx skills add ob-labs/ai-vision-skills --skill aivision-metric --global
```

Install only the Skills you need. Omit `--global` for a project installation;
use the same scope and agent targets when migrating an existing installation.

If you installed the Skills from an earlier product repository, explicitly reinstall
them from `ob-labs/ai-vision-skills`. The `npx skills update` command uses the
recorded origin. Before reinstalling, inspect the installed copies and preserve
any local edits. Remove only the old-source copies of the four
named Skills that you are migrating, including their agent-specific links, then
run the corresponding commands above for the same scope and targets. Confirm
that each migrated Skill has one installed copy with the new origin and its
bundled resources. Preserve unrelated user Skills and their copies; do not
remove an entire agent skills directory or its shared store.

For manual installations, copy the complete selected Skill directory from the
new repository into the agent's skills directory, after preserving any edited
old copy. The Skills use released CLI assets. For direct CLI use, see the
[deployment guide](../docs/deployment/README.md), [query guide](../aivision-cli/docs/query.md),
or [source-build instructions](../aivision-cli/README.md#source-build-pointing-at-a-different-repo-or-branch).
