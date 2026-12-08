//go:build amd64 && !native_distribution

package cli

import "fmt"

const windowsOnboardingUsage = `  connect Install Codex or MiniMax Code telemetry from a compatible deployment
  agent   Inspect the local Codex or MiniMax Code installation

Local server deployment uses a Linux or macOS CLI.
`

func windowsOnboardingCommand(cmd string, args []string) (bool, error) {
	switch cmd {
	case "connect":
		return true, cmdConnect(args)
	case "agent":
		return true, cmdAgent(args)
	default:
		return false, nil
	}
}

func validateOnboardingTarget(command, plugin string) error {
	if canonical := pluginAliases[plugin]; canonical != "" {
		plugin = canonical
	}
	if plugin == "" || plugin == "codex" || plugin == "minimax-code" {
		return nil
	}
	return fmt.Errorf("%s is unavailable in the Windows remote client for %s; Windows x64 Agent installation supports codex and minimax-code", command, plugin)
}

func connectHelp() string {
	return `Install telemetry for Codex CLI, Codex App, or MiniMax Code CLI on Windows x64.

Usage:
  aiv.exe connect <codex|minimax-code> [--profile NAME] [--config-dir DIR]
                  [--collection-mode full|privacy] [--dry-run] [--python PATH]
  aiv.exe connect <codex|minimax-code> --base-url URL --space-id SPACE_ID --agent-uuid UUID
                  --installation-token TOKEN [--config-dir DIR]

Requires Python 3.11+ and a deployment serving the source-compatible installer
and the selected Agent's telemetry artifact. Codex CLI and App share hooks when
they use the same Codex home. On restart, review and trust the AI Vision hooks.
MiniMax Code also requires mcode and a compatible Node.js runtime.
Sign in and select a space for account onboarding, or pass the authorization
from the Agent market. Dry runs check prerequisites without changing state.
`
}

func agentHelp() string {
	return `Check Codex or MiniMax Code installation, credentials, and recent traces on Windows x64.

Usage:
  aiv.exe agent status <codex|minimax-code> [--profile NAME] [--config-dir DIR]
                       [--python PATH] [--format text|json]

Requires a saved profile and the deployment's source-compatible installer.
Trace lookup uses the current space and an authorized query SpaceKey.
`
}
