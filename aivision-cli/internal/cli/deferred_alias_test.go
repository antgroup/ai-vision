//go:build !windows

package cli

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestDeferredDockerAliasProcesses(t *testing.T) {
	if work := os.Getenv("AIV_ALIAS_WORK"); work != "" {
		g := &globalOpts{file: "../../blueprints/aivision.yaml", workdir: work, namespace: os.Getenv("AIV_ALIAS_NAMESPACE"), deferDB: true}
		release, err := lockDeployment(g)
		if err != nil {
			t.Fatal(err)
		}
		defer release()
		app, err := buildApp(g)
		if err != nil {
			t.Fatal(err)
		}
		app.Docker.Bin = os.Getenv("AIV_ALIAS_DOCKER")
		fmt.Println("loaded")
		_, _ = bufio.NewReader(os.Stdin).ReadString('\n')
		if err := runDeferredCast(app, g); err != nil {
			t.Fatal(err)
		}
		return
	}
	for _, scenario := range []string{"symlink", "case", "identical"} {
		t.Run(scenario, func(t *testing.T) {
			root := t.TempDir()
			if scenario == "case" && os.Getenv("AIV_TEST_CASE_INSENSITIVE_DIR") != "" {
				var err error
				root, err = os.MkdirTemp(os.Getenv("AIV_TEST_CASE_INSENSITIVE_DIR"), "aiv-clients-")
				if err != nil {
					t.Fatal(err)
				}
				t.Cleanup(func() { _ = os.RemoveAll(root) })
			}
			workA, workB, nsB := filepath.Join(root, "a"), filepath.Join(root, "b"), "sample"
			stateA := filepath.Join(workA, "sample", "state")
			if err := os.MkdirAll(stateA, 0700); err != nil {
				t.Fatal(err)
			}
			if scenario == "case" {
				if runtime.GOOS != "darwin" {
					t.Skip("requires macOS case-insensitive volume")
				}
				if _, err := os.Stat(filepath.Join(workA, "Sample")); err != nil {
					t.Skip("temporary volume is case-sensitive")
				}
				workB, nsB = workA, "Sample"
			} else if scenario == "identical" {
				workB = workA
			} else {
				if err := os.MkdirAll(filepath.Join(workB, nsB), 0700); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink(stateA, filepath.Join(workB, nsB, "state")); err != nil {
					t.Fatal(err)
				}
			}
			docker := filepath.Join(root, "docker")
			script := "#!/bin/sh\ncase \"$1 $2\" in\n 'image inspect') exit 0;;\n 'container inspect') echo \"Error: No such container: $3\" >&2; exit 1;;\n 'volume inspect') echo \"Error: No such volume: $3\" >&2; exit 1;;\nesac\nexit 91\n"
			if err := os.WriteFile(docker, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			start := func(work, namespace string) (*exec.Cmd, func(), *bufio.Reader) {
				t.Helper()
				ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
				t.Cleanup(cancel)
				cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestDeferredDockerAliasProcesses$")
				cmd.Env = append(os.Environ(), "AIV_ALIAS_WORK="+work, "AIV_ALIAS_NAMESPACE="+namespace, "AIV_ALIAS_DOCKER="+docker)
				input, err := cmd.StdinPipe()
				if err != nil {
					t.Fatal(err)
				}
				output, err := cmd.StdoutPipe()
				if err != nil {
					t.Fatal(err)
				}
				cmd.Stderr = cmd.Stdout
				if err := cmd.Start(); err != nil {
					t.Fatal(err)
				}
				t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
				reader := bufio.NewReader(output)
				if line, err := reader.ReadString('\n'); err != nil || line != "loaded\n" {
					t.Fatalf("load barrier: %q, %v", line, err)
				}
				return cmd, func() { _, _ = fmt.Fprintln(input, "continue"); _ = input.Close() }, reader
			}
			a, resumeA, outA := start(workA, "sample")
			var b *exec.Cmd
			var resumeB func()
			var outB *bufio.Reader
			if scenario != "identical" {
				// Both processes load empty state before the first claim.
				b, resumeB, outB = start(workB, nsB)
			}
			resumeA()
			_, _ = io.ReadAll(outA)
			if err := a.Wait(); err != nil {
				t.Fatal(err)
			}
			snapshot := func() map[string]string {
				t.Helper()
				files := map[string]string{}
				err := filepath.WalkDir(stateA, func(path string, entry os.DirEntry, err error) error {
					if err != nil {
						return err
					}
					if !entry.IsDir() {
						data, err := os.ReadFile(path)
						if err != nil {
							return err
						}
						files[strings.TrimPrefix(path, stateA)] = string(data)
					}
					return nil
				})
				if err != nil {
					t.Fatal(err)
				}
				return files
			}
			before := snapshot()
			if scenario == "identical" {
				b, resumeB, outB = start(workB, nsB)
			}
			resumeB()
			output, _ := io.ReadAll(outB)
			err := b.Wait()
			if scenario == "identical" {
				if err != nil {
					t.Fatalf("identical retry: %v: %s", err, output)
				}
			} else if err == nil || !strings.Contains(string(output), "another operation prepared") {
				t.Errorf("stale client accepted or wrong rejection: %v: %s", err, output)
			}
			if !reflect.DeepEqual(before, snapshot()) {
				t.Fatal("second client changed installation bytes, secrets or markers")
			}
			retry, resumeRetry, retryOut := start(workA, "sample")
			resumeRetry()
			_, _ = io.ReadAll(retryOut)
			if err := retry.Wait(); err != nil {
				t.Fatalf("original retry: %v", err)
			}
		})
	}
}
