//go:build !windows

package cli

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
)

const (
	wantUnexpectedDeployArgs = "Unexpected positional arguments. Use --flag=false or --flag=true for boolean values."
	syntheticArgMarker       = "synthetic-deploy-arg-marker-7c9e2b"
)

func captureCLIOutput(t *testing.T, stdin string, fn func() error) (string, string, error) {
	t.Helper()
	oldIn, oldOut, oldErr := os.Stdin, os.Stdout, os.Stderr
	inR, inW, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	outR, outW, err := os.Pipe()
	if err != nil {
		_ = inR.Close()
		_ = inW.Close()
		t.Fatal(err)
	}
	errR, errW, err := os.Pipe()
	if err != nil {
		_ = inR.Close()
		_ = inW.Close()
		_ = outR.Close()
		_ = outW.Close()
		t.Fatal(err)
	}
	os.Stdin, os.Stdout, os.Stderr = inR, outW, errW
	defer func() {
		os.Stdin, os.Stdout, os.Stderr = oldIn, oldOut, oldErr
		_ = inR.Close()
		_ = outR.Close()
		_ = errR.Close()
	}()
	if _, err := io.WriteString(inW, stdin); err != nil {
		t.Fatal(err)
	}
	_ = inW.Close()

	var (
		stdoutBytes []byte
		stderrBytes []byte
		stdoutErr   error
		stderrErr   error
		wg          sync.WaitGroup
	)
	wg.Add(2)
	go func() {
		defer wg.Done()
		stdoutBytes, stdoutErr = io.ReadAll(outR)
	}()
	go func() {
		defer wg.Done()
		stderrBytes, stderrErr = io.ReadAll(errR)
	}()

	runErr := fn()
	_ = outW.Close()
	_ = errW.Close()
	wg.Wait()
	if stdoutErr != nil {
		t.Fatal(stdoutErr)
	}
	if stderrErr != nil {
		t.Fatal(stderrErr)
	}
	return string(stdoutBytes), string(stderrBytes), runErr
}

func assertUnexpectedDeployArgs(t *testing.T, stdout, stderr string, err error, markers ...string) {
	t.Helper()
	if err == nil || !errors.Is(err, errUnexpectedDeployArgs) || err.Error() != wantUnexpectedDeployArgs {
		t.Fatalf("err = %v, want %q", err, wantUnexpectedDeployArgs)
	}
	for _, marker := range markers {
		if strings.Contains(err.Error(), marker) {
			t.Fatalf("error echoed user-supplied marker %q: %q", marker, err.Error())
		}
		if strings.Contains(stdout, marker) {
			t.Fatalf("stdout echoed user-supplied marker %q: %q", marker, stdout)
		}
		if strings.Contains(stderr, marker) {
			t.Fatalf("stderr echoed user-supplied marker %q: %q", marker, stderr)
		}
	}
}

func assertNoDeploymentLock(t *testing.T, workdir string) {
	t.Helper()
	lockDir := filepath.Join(workdir, ".aivision-deployment-locks")
	if _, err := os.Stat(lockDir); !os.IsNotExist(err) {
		t.Fatalf("deployment lock directory created despite unexpected arguments: %v", err)
	}
}

func TestDestroyRejectsUnexpectedPositionalArgsBeforePromptOrExecution(t *testing.T) {
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}

	t.Run("docker-and-kubernetes-bypass", func(t *testing.T) {
		for _, tc := range []struct {
			name  string
			extra []string
		}{
			{
				name:  "interactive-space-bool",
				extra: []string{"--purge", "false", "--namespace", "staging", syntheticArgMarker},
			},
			{
				name:  "unattended-space-bool",
				extra: []string{"-y", "--purge", "false", "--namespace", "staging", syntheticArgMarker},
			},
			{
				name:  "unattended-yes-space-bool",
				extra: []string{"-y", "false", "--namespace", "staging", syntheticArgMarker},
			},
			{
				name:  "unattended-purge-repos-space-bool",
				extra: []string{"-y", "--purge-repos", "false", "--namespace", "staging", syntheticArgMarker},
			},
			{
				name:  "double-dash-trailing-flags",
				extra: []string{"--", "--namespace", "staging", syntheticArgMarker},
			},
			{
				name:  "space-bool-before-kubernetes-target",
				extra: []string{"--purge", "false", "--target", "kubernetes", "--namespace", "staging", syntheticArgMarker},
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
				stdout, stderr, runErr := captureCLIOutput(t, "n\n", func() error {
					return cmdDestroy(args)
				})
				assertUnexpectedDeployArgs(t, stdout, stderr, runErr, syntheticArgMarker, "staging")
				if strings.Contains(stdout, "Continue?") || strings.Contains(stderr, "Continue?") {
					t.Fatalf("confirmation prompt ran despite unexpected arguments: stdout=%q stderr=%q", stdout, stderr)
				}
				assertNoDeploymentLock(t, dir)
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
			name string
			args func(work, composeFile string) []string
		}{
			{
				name: "compose-interactive",
				args: func(work, _ string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--purge", "false", "--namespace", "staging", syntheticArgMarker}
				},
			},
			{
				name: "compose-unattended",
				args: func(work, _ string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "-y", "--purge", "false", "--namespace", "staging", syntheticArgMarker}
				},
			},
			{
				name: "compose-file-interactive",
				args: func(_, composeFile string) []string {
					return []string{"--target", "compose", "--compose-file", composeFile, "--purge", "false", syntheticArgMarker}
				},
			},
			{
				name: "compose-file-unattended",
				args: func(_, composeFile string) []string {
					return []string{"--target", "compose", "--compose-file", composeFile, "-y", "--purge", "false", syntheticArgMarker}
				},
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				work, capture := composeCLIExecutables(t)
				composeFile := filepath.Join(work, "compose.yaml")
				args := tc.args(work, composeFile)
				stdout, stderr, runErr := captureCLIOutput(t, "n\n", func() error {
					return cmdDestroy(args)
				})
				assertUnexpectedDeployArgs(t, stdout, stderr, runErr, syntheticArgMarker)
				if strings.Contains(stdout, "Continue?") || strings.Contains(stderr, "Continue?") {
					t.Fatalf("confirmation prompt ran despite unexpected arguments: stdout=%q stderr=%q", stdout, stderr)
				}
				assertNoDeploymentLock(t, work)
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

		stdout, stderr, err := captureCLIOutput(t, "", func() error {
			return cmdRedeploy([]string{"--file", bpPath, "--workdir", dir, "--purge", "false", "--namespace", "staging", syntheticArgMarker})
		})
		assertUnexpectedDeployArgs(t, stdout, stderr, err, syntheticArgMarker, "staging")
		assertNoDeploymentLock(t, dir)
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
			name string
			args func(work string) []string
		}{
			{
				name: "compose",
				args: func(work string) []string {
					return []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--purge", "false", "--namespace", "staging", syntheticArgMarker}
				},
			},
			{
				name: "compose-file",
				args: func(work string) []string {
					return []string{"--target", "compose", "--compose-file", filepath.Join(work, "compose.yaml"), "--purge", "false", syntheticArgMarker}
				},
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				work, capture := composeCLIExecutables(t)
				stdout, stderr, err := captureCLIOutput(t, "", func() error {
					return cmdRedeploy(tc.args(work))
				})
				assertUnexpectedDeployArgs(t, stdout, stderr, err, syntheticArgMarker)
				assertNoDeploymentLock(t, work)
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
		name string
		run  func(work string) error
	}{
		{
			name: "cast-docker-force-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--force", "false", "--namespace", "staging", syntheticArgMarker})
			},
		},
		{
			name: "cast-docker-defer-db-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--defer-db", "false", "--namespace", "staging", syntheticArgMarker})
			},
		},
		{
			name: "cast-compose-force-space-bool",
			run: func(work string) error {
				return cmdCast([]string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--force", "false", "--namespace", "staging", syntheticArgMarker})
			},
		},
		{
			name: "cast-compose-file-space-bool-before-target",
			run: func(work string) error {
				return cmdCast([]string{"--compose-file", filepath.Join(work, "compose.yaml"), "--force", "false", "--target", "compose", syntheticArgMarker})
			},
		},
		{
			name: "cast-kubernetes-after-target",
			run: func(_ string) error {
				return cmdCast([]string{"--target", "kubernetes", "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker})
			},
		},
		{
			name: "cast-kubernetes-before-target",
			run: func(_ string) error {
				return cmdCast([]string{"--reset-vars", "false", "--target", "kubernetes", "--namespace", "staging", syntheticArgMarker})
			},
		},
		{
			name: "gauge-docker",
			run: func(work string) error {
				return cmdSimple("gauge", []string{"--file", bpAbs, "--workdir", work, "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker gauge runtime called")
					return nil
				})
			},
		},
		{
			name: "forge-docker",
			run: func(work string) error {
				return cmdSimple("forge", []string{"--file", bpAbs, "--workdir", work, "--force", "false", "--namespace", "staging", syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker forge runtime called")
					return nil
				})
			},
		},
		{
			name: "status-docker",
			run: func(work string) error {
				return cmdSimple("status", []string{"--file", bpAbs, "--workdir", work, "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
		},
		{
			name: "status-compose",
			run: func(work string) error {
				return cmdSimple("status", []string{"--file", bpAbs, "--workdir", work, "--target", "compose", "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
		},
		{
			name: "gauge-compose-file",
			run: func(work string) error {
				return cmdSimple("gauge", []string{"--target", "compose", "--compose-file", filepath.Join(work, "compose.yaml"), syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker gauge runtime called")
					return nil
				})
			},
		},
		{
			name: "status-kubernetes-before-target",
			run: func(_ string) error {
				return cmdSimple("status", []string{"--reset-vars", "false", "--target", "kubernetes", "--namespace", "staging", syntheticArgMarker}, func(*runtime.App) error {
					t.Fatal("docker status runtime called")
					return nil
				})
			},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			work, capture := composeCLIExecutables(t)
			t.Setenv("AIV_COMPOSE_TEST_EXPECT_DIRECT", "1")
			stdout, stderr, err := captureCLIOutput(t, "", func() error {
				return tc.run(work)
			})
			assertUnexpectedDeployArgs(t, stdout, stderr, err, syntheticArgMarker)
			assertNoDeploymentLock(t, work)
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
			name string
			args []string
		}{
			{
				name: "space-bool-after-target",
				args: []string{"--file", bpAbs, "--target", "compose", "--force", "false", "--namespace", "staging", "-o", out, syntheticArgMarker},
			},
			{
				name: "space-bool-before-target",
				args: []string{"--file", bpAbs, "--force", "false", "--target", "compose", "-o", out, syntheticArgMarker},
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				stdout, stderr, err := captureCLIOutput(t, "", func() error {
					return cmdGenerate(tc.args)
				})
				assertUnexpectedDeployArgs(t, stdout, stderr, err, syntheticArgMarker, out)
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

		stdout, stderr, err := captureCLIOutput(t, "", func() error {
			return cmdGen([]string{"--vars", "false", "-o", custom, syntheticArgMarker})
		})
		assertUnexpectedDeployArgs(t, stdout, stderr, err, syntheticArgMarker, custom)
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

// Exercise Run in a subprocess across all 8 deploy commands so process exit
// status, stdout, and stderr are verified end-to-end without echoing user input.
func TestDeployCommandsSubprocessExitNonzeroWithoutEchoingArgs(t *testing.T) {
	if os.Getenv("AIV_TEST_DEPLOY_ARGS_PROCESS") == "1" {
		var embedded string
		if bpPath := os.Getenv("AIV_TEST_DEPLOY_ARGS_BP"); bpPath != "" {
			data, err := os.ReadFile(bpPath)
			if err != nil {
				t.Fatal(err)
			}
			embedded = string(data)
		}
		for i, arg := range os.Args {
			if arg == "--" {
				os.Args = append([]string{"aiv"}, os.Args[i+1:]...)
				Run(embedded)
				return
			}
		}
		t.Fatal("missing subprocess arguments")
	}

	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	bpAbs, err := filepath.Abs("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}

	for _, tc := range []struct {
		name string
		args func(bpPath, work, outDir, outFile string) []string
	}{
		{
			name: "destroy",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"destroy", "--file", bpPath, "--workdir", work, "--purge", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "redeploy",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"redeploy", "--file", bpPath, "--workdir", work, "--purge", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "cast",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"cast", "--file", bpPath, "--workdir", work, "--force", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "gauge",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"gauge", "--file", bpPath, "--workdir", work, "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "forge",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"forge", "--file", bpPath, "--workdir", work, "--force", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "status",
			args: func(bpPath, work, _, _ string) []string {
				return []string{"status", "--file", bpPath, "--workdir", work, "--reset-vars", "false", "--namespace", "staging", syntheticArgMarker}
			},
		},
		{
			name: "generate",
			args: func(bpPath, work, outDir, _ string) []string {
				return []string{"generate", "--file", bpPath, "--workdir", work, "--target", "compose", "--force", "false", "-o", outDir, syntheticArgMarker}
			},
		},
		{
			name: "gen",
			args: func(_, _, _, outFile string) []string {
				return []string{"gen", "--vars", "false", "-o", outFile, syntheticArgMarker}
			},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			work := t.TempDir()
			cwd := t.TempDir()
			outDir := filepath.Join(cwd, "generated")
			outFile := filepath.Join(cwd, "custom.yaml")
			teardownMarker := filepath.Join(work, "teardown-ran")
			stateDir := filepath.Join(work, "aivision", "state")
			if err := os.MkdirAll(stateDir, 0o700); err != nil {
				t.Fatal(err)
			}
			sentinel := filepath.Join(stateDir, "keep")
			if err := os.WriteFile(sentinel, []byte("keep"), 0o600); err != nil {
				t.Fatal(err)
			}

			localBP := filepath.Join(work, "blueprint.yaml")
			content := fmt.Sprintf(`metadata: {name: deploy-args-subproc, namespace: aivision}
config:
  workdir: %q
  sourceRoot: %q
components:
  - name: demo
    kind: process
    run: "touch %s"
    teardown:
      - shell: "touch %s"
`, work, work, teardownMarker, teardownMarker)
			if err := os.WriteFile(localBP, []byte(content), 0o600); err != nil {
				t.Fatal(err)
			}

			binDir := t.TempDir()
			runtimeCalled := filepath.Join(binDir, "runtime-called")
			stub := fmt.Sprintf("#!/bin/sh\ntouch %q\nexit 1\n", runtimeCalled)
			for _, name := range []string{"docker", "kubectl"} {
				if err := os.WriteFile(filepath.Join(binDir, name), []byte(stub), 0o700); err != nil {
					t.Fatal(err)
				}
			}

			cliArgs := tc.args(localBP, work, outDir, outFile)
			if tc.name == "generate" {
				cliArgs = tc.args(bpAbs, work, outDir, outFile)
			}
			childArgs := append([]string{"-test.run=^TestDeployCommandsSubprocessExitNonzeroWithoutEchoingArgs$", "--"}, cliArgs...)
			child := exec.Command(executable, childArgs...)
			child.Dir = cwd
			child.Stdin = strings.NewReader("y\n")
			child.Env = append(os.Environ(),
				"AIV_TEST_DEPLOY_ARGS_PROCESS=1",
				"AIV_TEST_DEPLOY_ARGS_BP="+bpAbs,
				"DOCKER_BIN="+filepath.Join(binDir, "docker"),
				"PATH="+binDir+string(os.PathListSeparator)+os.Getenv("PATH"),
			)
			var stdout, stderr bytes.Buffer
			child.Stdout = &stdout
			child.Stderr = &stderr

			runErr := child.Run()
			var exitErr *exec.ExitError
			if !errors.As(runErr, &exitErr) || exitErr.ExitCode() != 1 {
				t.Fatalf("command %v exit err = %v, want exit code 1 (stdout=%q stderr=%q)", cliArgs, runErr, stdout.String(), stderr.String())
			}
			if stdout.String() != "" {
				t.Fatalf("expected empty stdout, got %q", stdout.String())
			}
			wantStderr := "aiv: " + wantUnexpectedDeployArgs
			if got := strings.TrimSpace(stderr.String()); got != wantStderr {
				t.Fatalf("stderr = %q, want %q", got, wantStderr)
			}
			for _, forbidden := range []string{syntheticArgMarker, "Continue?"} {
				if strings.Contains(stdout.String(), forbidden) {
					t.Fatalf("stdout contained forbidden text %q: %q", forbidden, stdout.String())
				}
				if strings.Contains(stderr.String(), forbidden) {
					t.Fatalf("stderr contained forbidden text %q: %q", forbidden, stderr.String())
				}
			}

			assertNoDeploymentLock(t, work)
			for _, unexpected := range []string{
				teardownMarker,
				runtimeCalled,
				outDir,
				outFile,
				filepath.Join(cwd, "pours"),
				filepath.Join(cwd, "blueprint.yaml"),
				filepath.Join(cwd, "aivision.vars.yaml"),
			} {
				if _, statErr := os.Stat(unexpected); !os.IsNotExist(statErr) {
					t.Fatalf("unexpected side effect %s occurred despite rejected arguments", unexpected)
				}
			}
			if _, statErr := os.Stat(sentinel); statErr != nil {
				t.Fatalf("default namespace state sentinel was modified: %v", statErr)
			}
		})
	}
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
