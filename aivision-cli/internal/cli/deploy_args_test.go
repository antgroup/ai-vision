//go:build !windows

package cli

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
)

func TestDestroyRejectsUnexpectedPositionalArgsBeforePromptOrExecution(t *testing.T) {
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}

	t.Run("docker-and-kubernetes-bypass", func(t *testing.T) {
		for _, tc := range []struct {
			name    string
			extra   []string
			wantErr string
		}{
			{
				name:    "interactive-space-bool",
				extra:   []string{"--purge", "false", "--namespace", "staging"},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name:    "unattended-space-bool",
				extra:   []string{"-y", "--purge", "false", "--namespace", "staging"},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name:    "unattended-yes-space-bool",
				extra:   []string{"-y", "false", "--namespace", "staging"},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name:    "unattended-purge-repos-space-bool",
				extra:   []string{"-y", "--purge-repos", "false", "--namespace", "staging"},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name:    "double-dash-trailing-flags",
				extra:   []string{"--", "--namespace", "staging"},
				wantErr: "unexpected arguments: --namespace staging",
			},
			{
				name:    "space-bool-before-kubernetes-target",
				extra:   []string{"--purge", "false", "--target", "kubernetes", "--namespace", "staging"},
				wantErr: "unexpected arguments: false --target kubernetes --namespace staging",
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				dir := t.TempDir()
				marker := filepath.Join(dir, "teardown-ran")
				stateDir := filepath.Join(dir, "aivision", "state")
				if err := os.MkdirAll(stateDir, 0o700); err != nil {
					t.Fatal(err)
				}
				sentinel := filepath.Join(stateDir, "keep")
				if err := os.WriteFile(sentinel, []byte("keep"), 0o600); err != nil {
					t.Fatal(err)
				}
				bpPath := filepath.Join(dir, "blueprint.yaml")
				content := fmt.Sprintf(`metadata: {name: destroy-args, namespace: aivision}
config:
  workdir: %q
  sourceRoot: %q
components:
  - name: demo
    kind: process
    run: "true"
    teardown:
      - shell: "touch %s"
`, dir, dir, marker)
				if err := os.WriteFile(bpPath, []byte(content), 0o600); err != nil {
					t.Fatal(err)
				}

				args := append([]string{"--file", bpPath, "--workdir", dir}, tc.extra...)
				out, runErr := captureCLIStderr(t, "n\n", func() error {
					return cmdDestroy(args)
				})
				if runErr == nil || runErr.Error() != tc.wantErr {
					t.Fatalf("cmdDestroy(%q) err = %v, want %q", args, runErr, tc.wantErr)
				}
				if strings.Contains(out, "Continue?") {
					t.Fatalf("confirmation prompt ran despite unexpected arguments: %q", out)
				}
				if _, err := os.Stat(marker); !os.IsNotExist(err) {
					t.Fatalf("teardown ran despite unexpected arguments: %v", err)
				}
				if _, err := os.Stat(sentinel); err != nil {
					t.Fatalf("default namespace state was modified: %v", err)
				}
			})
		}
	})

	t.Run("compose-and-compose-file", func(t *testing.T) {
		for _, tc := range []struct {
			name    string
			args    func(work, composeFile string) []string
			wantErr string
		}{
			{
				name: "compose-interactive",
				args: func(work, _ string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--purge", "false", "--namespace", "staging"}
				},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name: "compose-unattended",
				args: func(work, _ string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "-y", "--purge", "false", "--namespace", "staging"}
				},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name: "compose-file-interactive",
				args: func(_, composeFile string) []string {
					return []string{"--target", "compose", "--compose-file", composeFile, "--purge", "false"}
				},
				wantErr: "unexpected arguments: false",
			},
			{
				name: "compose-file-unattended",
				args: func(_, composeFile string) []string {
					return []string{"--target", "compose", "--compose-file", composeFile, "-y", "--purge", "false"}
				},
				wantErr: "unexpected arguments: false",
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				work, capture := composeCLIExecutables(t)
				composeFile := filepath.Join(work, "compose.yaml")
				args := tc.args(work, composeFile)
				out, runErr := captureCLIStderr(t, "n\n", func() error {
					return cmdDestroy(args)
				})
				if runErr == nil || runErr.Error() != tc.wantErr {
					t.Fatalf("cmdDestroy(%q) err = %v, want %q", args, runErr, tc.wantErr)
				}
				if strings.Contains(out, "Continue?") {
					t.Fatalf("confirmation prompt ran despite unexpected arguments: %q", out)
				}
				if _, err := os.Stat(capture); !os.IsNotExist(err) {
					t.Fatalf("Compose CLI was invoked despite unexpected arguments")
				}
			})
		}
	})
}

func TestDestroyExplicitBoolValuesSelectIntendedNamespaceAndPurgeMode(t *testing.T) {
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		name           string
		target         string
		purgeFlag      string
		wantPurgeLines bool
	}{
		{name: "docker-purge-false", target: "docker", purgeFlag: "--purge=false", wantPurgeLines: false},
		{name: "docker-purge-true", target: "docker", purgeFlag: "--purge=true", wantPurgeLines: true},
		{name: "compose-purge-false", target: "compose", purgeFlag: "--purge=false", wantPurgeLines: false},
		{name: "compose-purge-true", target: "compose", purgeFlag: "--purge=true", wantPurgeLines: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			work := t.TempDir()
			args := []string{"--file", bpAbs, "--workdir", work, tc.purgeFlag, "--namespace", "staging"}
			if tc.target != "docker" {
				args = append(args, "--target", tc.target)
			}
			out, runErr := captureCLIStderr(t, "n\n", func() error {
				return cmdDestroy(args)
			})
			if runErr != nil {
				t.Fatalf("cmdDestroy(%q) unexpected err: %v", args, runErr)
			}
			if !strings.Contains(out, "namespace 'staging'") || !strings.Contains(out, "Continue? [y/N]") {
				t.Fatalf("expected staging confirmation prompt, got: %q", out)
			}
			if strings.Contains(out, "namespace 'aivision'") {
				t.Fatalf("prompt targeted default namespace instead of staging: %q", out)
			}
			hasPurge := strings.Contains(out, "--purge")
			if hasPurge != tc.wantPurgeLines {
				t.Fatalf("purge warning present=%v, want %v; output=%q", hasPurge, tc.wantPurgeLines, out)
			}
		})
	}
}

func TestRedeployRejectsUnexpectedPositionalArgsBeforePurge(t *testing.T) {
	t.Run("docker-blocks-promptless-purge", func(t *testing.T) {
		dir := t.TempDir()
		marker := filepath.Join(dir, "teardown-ran")
		stateDir := filepath.Join(dir, "aivision", "state")
		if err := os.MkdirAll(stateDir, 0o700); err != nil {
			t.Fatal(err)
		}
		sentinel := filepath.Join(stateDir, "keep")
		if err := os.WriteFile(sentinel, []byte("keep"), 0o600); err != nil {
			t.Fatal(err)
		}
		bpPath := filepath.Join(dir, "blueprint.yaml")
		content := fmt.Sprintf(`metadata: {name: redeploy-args, namespace: aivision}
config:
  workdir: %q
  sourceRoot: %q
components:
  - name: demo
    kind: process
    run: "true"
    teardown:
      - shell: "touch %s"
`, dir, dir, marker)
		if err := os.WriteFile(bpPath, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}

		err := cmdRedeploy([]string{"--file", bpPath, "--workdir", dir, "--purge", "false", "--namespace", "staging"})
		if err == nil || err.Error() != "unexpected arguments: false --namespace staging" {
			t.Fatalf("cmdRedeploy err = %v, want unexpected arguments", err)
		}
		if _, statErr := os.Stat(marker); !os.IsNotExist(statErr) {
			t.Fatalf("redeploy teardown ran despite unexpected arguments: %v", statErr)
		}
		if _, statErr := os.Stat(sentinel); statErr != nil {
			t.Fatalf("redeploy purged default namespace state despite unexpected arguments: %v", statErr)
		}
	})

	t.Run("compose-and-compose-file", func(t *testing.T) {
		bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
		if err != nil {
			t.Fatal(err)
		}
		for _, tc := range []struct {
			name    string
			args    func(work string) []string
			wantErr string
		}{
			{
				name: "compose",
				args: func(work string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--purge", "false", "--namespace", "staging"}
				},
				wantErr: "unexpected arguments: false --namespace staging",
			},
			{
				name: "compose-file",
				args: func(work string) []string {
					return []string{"--target", "compose", "--compose-file", filepath.Join(work, "compose.yaml"), "--purge", "false"}
				},
				wantErr: "unexpected arguments: false",
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				work, capture := composeCLIExecutables(t)
				err := cmdRedeploy(tc.args(work))
				if err == nil || err.Error() != tc.wantErr {
					t.Fatalf("cmdRedeploy err = %v, want %q", err, tc.wantErr)
				}
				if _, statErr := os.Stat(capture); !os.IsNotExist(statErr) {
					t.Fatal("redeploy invoked Compose despite unexpected arguments")
				}
			})
		}
	})
}

func TestDeployCommandsRejectUnexpectedPositionalArgsBeforeRuntime(t *testing.T) {
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}

	kubectlDir := t.TempDir()
	kubectlCapture := filepath.Join(kubectlDir, "kubectl-called")
	kubectlScript := fmt.Sprintf("#!/bin/sh\ntouch %q\nexit 1\n", kubectlCapture)
	if err := os.WriteFile(filepath.Join(kubectlDir, "kubectl"), []byte(kubectlScript), 0o700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", kubectlDir+string(os.PathListSeparator)+os.Getenv("PATH"))

	for _, tc := range []struct {
		name    string
		run     func(work string) error
		wantErr string
	}{
		{
			name: "cast-docker-force-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--force", "false", "--namespace", "staging"})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "cast-docker-defer-db-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--defer-db", "false", "--namespace", "staging"})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "cast-compose-force-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--force", "false", "--namespace", "staging"})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "cast-compose-file-space-bool-before-target",
			run: func(work string) error {
				return cmdCast([]string{"--compose-file", filepath.Join(work, "compose.yaml"), "--force", "false", "--target", "compose"})
			},
			wantErr: "unexpected arguments: false --target compose",
		},
		{
			name: "cast-kubernetes-after-target",
			run: func(_ string) error {
				return cmdCast([]string{"--target", "kubernetes", "--reset-vars", "false", "--namespace", "staging"})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "cast-kubernetes-before-target",
			run: func(_ string) error {
				return cmdCast([]string{"--reset-vars", "false", "--target", "kubernetes", "--namespace", "staging"})
			},
			wantErr: "unexpected arguments: false --target kubernetes --namespace staging",
		},
		{
			name: "gauge-docker",
			run: func(work string) error {
				return cmdSimple("gauge", []string{"--file", bpAbs, "--workdir", work, "--reset-vars", "false", "--namespace", "staging"}, func(*runtime.App) error {
					t.Fatal("docker gauge runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "forge-docker",
			run: func(work string) error {
				return cmdSimple("forge", []string{"--file", bpAbs, "--workdir", work, "--force", "false", "--namespace", "staging"}, func(*runtime.App) error {
					t.Fatal("docker forge runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "status-docker",
			run: func(work string) error {
				return cmdSimple("status", []string{"--file", bpAbs, "--workdir", work, "--reset-vars", "false", "--namespace", "staging"}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "status-compose",
			run: func(work string) error {
				return cmdSimple("status", []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--reset-vars", "false", "--namespace", "staging"}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: false --namespace staging",
		},
		{
			name: "gauge-compose-file",
			run: func(work string) error {
				return cmdSimple("gauge", []string{"--target", "compose", "--compose-file", filepath.Join(work, "compose.yaml"), "extra"}, func(*runtime.App) error {
					t.Fatal("docker gauge runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: extra",
		},
		{
			name: "status-kubernetes-before-target",
			run: func(_ string) error {
				return cmdSimple("status", []string{"--reset-vars", "false", "--target", "kubernetes", "--namespace", "staging"}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
			wantErr: "unexpected arguments: false --target kubernetes --namespace staging",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			work, capture := composeCLIExecutables(t)
			t.Setenv("AIV_COMPOSE_TEST_EXPECT_DIRECT", "1")
			err := tc.run(work)
			if err == nil || err.Error() != tc.wantErr {
				t.Fatalf("err = %v, want %q", err, tc.wantErr)
			}
			if _, statErr := os.Stat(capture); !os.IsNotExist(statErr) {
				t.Fatal("Compose CLI invoked despite unexpected arguments")
			}
			if _, statErr := os.Stat(filepath.Join(work, "direct-docker")); !os.IsNotExist(statErr) {
				t.Fatal("Docker runtime invoked despite unexpected arguments")
			}
			if _, statErr := os.Stat(kubectlCapture); !os.IsNotExist(statErr) {
				t.Fatal("kubectl invoked despite unexpected arguments")
			}
		})
	}
}

func TestGenerateAndGenRejectUnexpectedPositionalArgsBeforeWriting(t *testing.T) {
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}
	content, err := os.ReadFile(bpAbs)
	if err != nil {
		t.Fatal(err)
	}
	previous := defaultBlueprintYAML
	defaultBlueprintYAML = string(content)
	defer func() { defaultBlueprintYAML = previous }()

	t.Run("generate-rejects-extra-args", func(t *testing.T) {
		cwd := t.TempDir()
		t.Chdir(cwd)
		out := filepath.Join(cwd, "out")
		for _, tc := range []struct {
			name    string
			args    []string
			wantErr string
		}{
			{
				name:    "space-bool-after-target",
				args:    []string{"--file", bpAbs, "--target", "compose", "--force", "false", "--namespace", "staging", "-o", out},
				wantErr: "unexpected arguments: false --namespace staging -o " + out,
			},
			{
				name:    "space-bool-before-target",
				args:    []string{"--file", bpAbs, "--force", "false", "--target", "compose", "-o", out},
				wantErr: "unexpected arguments: false --target compose -o " + out,
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				err := cmdGenerate(tc.args)
				if err == nil || err.Error() != tc.wantErr {
					t.Fatalf("cmdGenerate err = %v, want %q", err, tc.wantErr)
				}
				if _, statErr := os.Stat(out); !os.IsNotExist(statErr) {
					t.Fatalf("generate wrote %s despite unexpected arguments", out)
				}
				if _, statErr := os.Stat(filepath.Join(cwd, "pours")); !os.IsNotExist(statErr) {
					t.Fatal("generate wrote default pours/ despite unexpected arguments")
				}
			})
		}
	})

	t.Run("gen-rejects-extra-args-and-accepts-explicit-bool", func(t *testing.T) {
		cwd := t.TempDir()
		t.Chdir(cwd)
		custom := filepath.Join(cwd, "custom.yaml")

		err := cmdGen([]string{"--vars", "false", "-o", custom})
		wantErr := "unexpected arguments: false -o " + custom
		if err == nil || err.Error() != wantErr {
			t.Fatalf("cmdGen err = %v, want %q", err, wantErr)
		}
		for _, name := range []string{custom, filepath.Join(cwd, "blueprint.yaml"), filepath.Join(cwd, "aivision.vars.yaml")} {
			if _, statErr := os.Stat(name); !os.IsNotExist(statErr) {
				t.Fatalf("gen wrote %s despite unexpected arguments", name)
			}
		}

		bpOut := filepath.Join(cwd, "explicit-bp.yaml")
		if err := cmdGen([]string{"--vars=false", "-o", bpOut}); err != nil {
			t.Fatalf("cmdGen --vars=false failed: %v", err)
		}
		if data, err := os.ReadFile(bpOut); err != nil || !strings.Contains(string(data), "apiVersion:") {
			t.Fatalf("cmdGen --vars=false did not write blueprint: %v", err)
		}

		varsOut := filepath.Join(cwd, "explicit-vars.yaml")
		if err := cmdGen([]string{"--vars=true", "-o", varsOut}); err != nil {
			t.Fatalf("cmdGen --vars=true failed: %v", err)
		}
		if data, err := os.ReadFile(varsOut); err != nil || !strings.Contains(string(data), "aiv variable overrides") {
			t.Fatalf("cmdGen --vars=true did not write vars template: %v", err)
		}
	})
}

func TestLogsPreservesValidComponentAndBoolSyntax(t *testing.T) {
	for _, tc := range []struct {
		name      string
		args      []string
		target    string
		namespace string
		component string
		follow    bool
	}{
		{
			name:      "docker-explicit-follow-false",
			args:      []string{"--follow=false", "--namespace", "staging", "backend"},
			target:    "docker",
			namespace: "staging",
			component: "backend",
			follow:    false,
		},
		{
			name:      "compose-explicit-follow-false",
			args:      []string{"--target", "compose", "--follow=false", "--namespace", "staging", "be"},
			target:    "compose",
			namespace: "staging",
			component: "be",
			follow:    false,
		},
		{
			name:      "kubernetes-explicit-follow-false",
			args:      []string{"--target", "kubernetes", "--follow=false", "--namespace", "staging", "frontend"},
			target:    "kubernetes",
			namespace: "staging",
			component: "frontend",
			follow:    false,
		},
		{
			name:      "component-before-explicit-follow-true",
			args:      []string{"backend", "--follow=true", "--namespace", "staging"},
			target:    "docker",
			namespace: "staging",
			component: "backend",
			follow:    true,
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			g, component, _, follow, err := parseLogsArgs(tc.args)
			if err != nil {
				t.Fatalf("parseLogsArgs(%q) unexpected err: %v", tc.args, err)
			}
			if g.target != tc.target || g.namespace != tc.namespace || component != tc.component || follow != tc.follow {
				t.Fatalf("parseLogsArgs(%q) = target=%q ns=%q component=%q follow=%v", tc.args, g.target, g.namespace, component, follow)
			}
		})
	}

	if _, _, _, _, err := parseLogsArgs([]string{"--follow", "false", "--namespace", "staging", "backend"}); err == nil {
		t.Fatal("logs accepted space-separated boolean alongside a component name")
	}
}
