/**
 * OpenCode Observability Plugin
 *
 * A TypeScript plugin for OpenCode CLI that captures agent lifecycle events
 * and exports them via OpenTelemetry OTLP protocol to Langfuse or other
 * OTLP-compatible backends.
 *
 * @example
 * ```json
 * // opencode.json
 * {
 *   "plugin": [["observ-opencode", {
 *     "enableTelemetry": true,
 *     "otelExporter": {
 *       "endpoint": "http://localhost:4318"
 *     }
 *   }]]
 * }
 * ```
 *
 * @see https://opencode.ai/docs/plugins/
 */

import type { PluginInput } from '@opencode-ai/plugin';
import {
  parseConfig,
  telemetryConfigLogSummary,
  type ObservOpencodeConfig,
} from './config.js';
import { initObservabilityTelemetry, type TelemetryRuntime } from './http-runtime.js';
import { bindRuntimeProfileLease, claimRuntimeProfile, createHooks, releaseRuntimeProfile } from './core.js';
import { initLogger, log, logError } from './logger.js';
import { resolveStandaloneConfigPath } from './config-api.js';
import {
  loadStandaloneConfigFile,
  mergeConfigOptions,
} from './standalone-config.js';
import {
  discoverVcsResourceAttributes,
  mergeVcsResourceAttributes,
  resolveVcsProbeDirectory,
} from './vcs.js';
import { createFileTurnCounterStore } from './turn-counter-store.js';

/**
 * Load config from standalone JSON file when no inline options are provided.
 * Returns undefined if the file doesn't exist or can't be parsed.
 */
function loadStandaloneConfig(standaloneConfigPath: string): Record<string, unknown> | undefined {
  try {
    return loadStandaloneConfigFile(standaloneConfigPath);
  } catch {
    log('WARNING: Failed to load standalone OpenCode telemetry config');
  }
  return undefined;
}


// OpenCode invokes every distinct function export as a Plugin factory. Keep
// runtime helper APIs in their dedicated config/core/http-runtime subpaths.
export type { ObservOpencodeConfig, TelemetryRuntime };

const HOOKS_CACHE_SLOT = Symbol.for('observ-opencode-loader.hooks.v2');

type ProductionHooks = Partial<ReturnType<typeof createHooks>>;
interface HooksCacheValue {
  mode: ObservOpencodeConfig['collectionMode'];
  hooks: Promise<ProductionHooks>;
}

type ProductionInput = Partial<Pick<PluginInput, 'client' | 'project' | 'directory' | 'worktree'>>;

function pluginGlobal(): typeof globalThis & { [HOOKS_CACHE_SLOT]?: HooksCacheValue } {
  return globalThis as typeof globalThis & { [HOOKS_CACHE_SLOT]?: HooksCacheValue };
}

/**
 * OpenCode Observability Plugin
 *
 * Captures agent lifecycle events (tool execution, message updates, session lifecycle)
 * and exports them as OpenTelemetry traces and metrics.
 *
 * Configuration options:
 * - `enableTelemetry`: Master switch (env: AGENT_ENABLE_TELEMETRY). Default: false
 * - `serviceName`: OpenTelemetry service name (env: OTEL_SERVICE_NAME). Default: "opencode"
 * - `otelExporter.attributes`: Common span/event/metric attributes; configure ant.username and ant.uid here
 * - `otelExporter.resourceAttributes`: Resource metadata; configure ant.agent.* here
 * - `otelExporter.endpoint`: OTLP endpoint URL (env: OTEL_EXPORTER_OTLP_ENDPOINT)
 * - `otelExporter.headers`: OTLP headers (env: OTEL_EXPORTER_OTLP_HEADERS)
 * - `log.spans.*`: Content logging controls (see config.ts for details)
 *
 * @param input - Plugin input from OpenCode (contains session info)
 * @param config - Resolved workspace plugin configuration
 * @returns Hooks object with tool execution hooks
 */
async function initializeObservOpencodePlugin(
  input: ProductionInput,
  config: ObservOpencodeConfig,
): Promise<ProductionHooks> {
  const runtimeProfileLease = claimRuntimeProfile('production');

  log('Initializing telemetry plugin...');

  // Initialize OTLP telemetry
  let runtime: TelemetryRuntime | undefined;
  try {
    let effectiveConfig = config;
    const configuredResource = config.otelExporter.resourceAttributes;
    const hasConfiguredRepository = Boolean(configuredResource['vcs.repository.url.full']?.trim());
    const hasConfiguredBranch = Boolean(configuredResource['vcs.ref.head.name']?.trim());
    if (!hasConfiguredRepository || !hasConfiguredBranch) {
      try {
        const vcsDirectory = resolveVcsProbeDirectory(input);
        if (vcsDirectory) {
          const detectedVcsAttributes = await discoverVcsResourceAttributes(vcsDirectory);
          effectiveConfig = mergeVcsResourceAttributes(config, detectedVcsAttributes);
        }
      } catch (error) {
        logError('VCS Resource discovery failed unexpectedly; continuing without automatic attributes', error);
      }
    }

    runtime = bindRuntimeProfileLease(initObservabilityTelemetry(effectiveConfig), runtimeProfileLease);
    const hooks: ProductionHooks = createHooks(runtime, config, {
      turnCounterStore: createFileTurnCounterStore(),
    });
    if (!runtime.tracesEnabled) delete hooks['command.execute.before'];

    log('Hooks created:', Object.keys(hooks));
    log('========== PLUGIN INITIALIZED ==========');

    return hooks;
  } catch (error) {
    try {
      if (runtime) await runtime.shutdown();
      else releaseRuntimeProfile(runtimeProfileLease);
    } catch (cleanupError) {
      throw new AggregateError([error, cleanupError], 'Production plugin initialization and cleanup failed');
    }
    throw error;
  }
}

/**
 * OpenCode Desktop may request the same plugin from multiple workspace
 * directories in one process. Share the runtime only when the resolved modes
 * agree, since collection mode is fixed by the process-wide providers.
 */
export async function productionHooks(
  input: ProductionInput,
  options?: Record<string, unknown>,
  standaloneConfigPath = resolveStandaloneConfigPath(),
): Promise<ProductionHooks> {
  const host = pluginGlobal();
  const standalone = loadStandaloneConfig(standaloneConfigPath);
  const config = parseConfig(standalone ? mergeConfigOptions(standalone, options ?? {}) : options);
  if (!config.enableTelemetry) return {};

  const existing = host[HOOKS_CACHE_SLOT];
  if (existing) {
    if (existing.mode !== config.collectionMode) {
      throw new Error(
        `OpenCode telemetry collection mode conflict: this process is configured for ${existing.mode}, `
        + `but this workspace requested ${config.collectionMode}. Use separate OpenCode processes for different modes.`,
      );
    }
    return existing.hooks;
  }

  initLogger(config.logDir, config.debug, config.collectionMode);
  log('========== PLUGIN LOADED ==========');
  log('Host options keys:', options ? Object.keys(options).join(', ') : '(none)');
  log(`Standalone config path: ${standaloneConfigPath} (${standalone ? 'loaded' : 'not found'})`);
  log('Standalone config keys:', standalone ? Object.keys(standalone).join(', ') : '(none)');
  log('Input:', JSON.stringify({
    hasClient: !!input?.client,
    hasProject: !!input?.project,
    directory: input?.directory,
  }));
  log(`Resolved plugin log directory: ${config.logDir}`);
  log('Resolved telemetry config:', telemetryConfigLogSummary(config));

  const hooks = initializeObservOpencodePlugin(input, config).catch(error => {
    if (host[HOOKS_CACHE_SLOT]?.hooks === hooks) delete host[HOOKS_CACHE_SLOT];
    throw error;
  });
  host[HOOKS_CACHE_SLOT] = { mode: config.collectionMode, hooks };
  return hooks;
}
