//go:build unix

package compose

import (
	"bytes"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func TestDockerAndComposeCannotClaimSameState(t *testing.T) {
	for _, first := range []string{"docker", "compose"} {
		t.Run(first+"-first", func(t *testing.T) {
			file, config := lifecycleFixture(t)
			bp, err := blueprint.Load("../../../blueprints/aivision.yaml")
			if err != nil {
				t.Fatal(err)
			}
			bp.Metadata.Namespace = "sample"
			bp.Config.Workdir = filepath.Dir(file)
			app, err := runtime.NewApp(bp, runtime.NewLogger(false), false, false)
			if err != nil {
				t.Fatal(err)
			}
			// Compose uses an alias of the workdir, including before the state
			// directory exists. Both routes must lock the canonical location.
			alias := filepath.Join(t.TempDir(), "alias")
			if err := os.Symlink(bp.Config.Workdir, alias); err != nil {
				t.Fatal(err)
			}
			config["x-aivision"].(map[string]any)["state_dir"] = filepath.Join(alias, "sample", "state")
			volume := config["volumes"].(map[string]any)["database-data-0"].(map[string]any)
			volume["labels"].(map[string]string)["io.aivision.state-dir"] = app.State.StateDir

			ready, resume := make(chan struct{}), make(chan struct{})
			dir := t.TempDir()
			signal, gate := filepath.Join(dir, "signal"), filepath.Join(dir, "gate")
			if first == "docker" {
				for _, path := range []string{signal, gate} {
					if err := syscall.Mkfifo(path, 0600); err != nil {
						t.Fatal(err)
					}
				}
				t.Setenv("AIV_CLAIM_SIGNAL", signal)
				t.Setenv("AIV_CLAIM_GATE", gate)
				go func() {
					if _, err := os.ReadFile(signal); err != nil {
						return
					}
					close(ready)
					<-resume
					_ = os.WriteFile(gate, []byte("go\n"), 0600)
				}()
			}
			t.Setenv("AIV_CLAIM_FIRST", first)
			docker := filepath.Join(dir, "docker")
			dockerCalls := filepath.Join(dir, "docker-calls")
			t.Setenv("AIV_CLAIM_DOCKER_CALLS", dockerCalls)
			script := `#!/bin/sh
printf '%s %s\n' "$1" "$2" >> "$AIV_CLAIM_DOCKER_CALLS"
case "$1 $2" in
 'container inspect') echo "Error: No such container: $3" >&2; exit 1;;
 'volume inspect') echo "Error: No such volume: $3" >&2; exit 1;;
 'image inspect')
  case "$3:$AIV_CLAIM_FIRST" in
   *frontend*:docker) echo ready > "$AIV_CLAIM_SIGNAL"; read -r answer < "$AIV_CLAIM_GATE";;
  esac
  exit 0;;
esac
exit 88
`
			if err := os.WriteFile(docker, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			app.Docker.Bin = docker
			var calls [][]string
			base := fixtureExecutor(t, config, &calls)
			composeCast := func() error {
				paused := false
				return runLifecycle(func(args []string, capture bool) (dockerResult, error) {
					if first == "compose" && !paused && len(args) > 1 && args[0] == "container" && args[1] == "inspect" {
						paused = true
						close(ready)
						<-resume
					}
					return base(args, capture)
				}, file, os.DevNull, "up", false)
			}
			dockerCast := func() error {
				unlock, err := app.State.AcquireDeploymentLock()
				if err != nil {
					return err
				}
				defer unlock()
				return app.PrepareDeferredDatabase()
			}
			winner, loser, want := dockerCast, composeCast, LegacyOwner
			if first == "compose" {
				winner, loser, want = composeCast, dockerCast, ComposeOwner
			}
			done := make(chan error, 1)
			go func() { done <- winner() }()
			select {
			case <-ready:
			case err := <-done:
				t.Fatalf("first claim exited before barrier: %v", err)
			case <-time.After(10 * time.Second):
				t.Fatal("first claim did not reach barrier")
			}
			loserErr := loser()
			close(resume)
			if err := <-done; err != nil {
				t.Errorf("first claim did not succeed: %v", err)
			}
			if loserErr == nil {
				t.Error("second claim also succeeded")
			}
			owner, err := Ownership(app.State.StateDir)
			if err != nil || owner != want {
				t.Errorf("ownership = %s, want %s: %v", owner, want, err)
			}
			winnerMarker, loserMarker := state.DeferredStateFile, ".compose-state.json"
			if first == "compose" {
				winnerMarker, loserMarker = loserMarker, winnerMarker
			}
			markerPath := filepath.Join(app.State.StateDir, winnerMarker)
			before, err := os.ReadFile(markerPath)
			if err != nil {
				t.Fatal(err)
			}
			if err := loser(); err == nil {
				t.Error("repeated losing claim succeeded after the winner published ownership")
			}
			after, err := os.ReadFile(markerPath)
			if err != nil || !bytes.Equal(before, after) {
				t.Errorf("loser modified winning marker: %v", err)
			}
			if _, err := os.Lstat(filepath.Join(app.State.StateDir, loserMarker)); !os.IsNotExist(err) {
				t.Errorf("loser left a marker: %v", err)
			}
			if first == "docker" {
				for _, args := range calls {
					for _, arg := range args {
						if strings.Contains("|up|stop|rm|run|down|", "|"+arg+"|") {
							t.Errorf("losing Compose mutated containers: %v", args)
						}
					}
				}
			} else if data, err := os.ReadFile(dockerCalls); !os.IsNotExist(err) {
				t.Errorf("losing Docker reached Docker commands: %s (%v)", data, err)
			}
		})
	}
}

func TestExistingFileComposeDoesNotNeedWritableStateGrandparent(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("requires an ordinary user without permission bypass")
	}
	file, config := lifecycleFixture(t)
	ancestor := filepath.Join(filepath.Dir(file), "protected")
	stateDir := filepath.Join(ancestor, "project", "state")
	if err := os.MkdirAll(stateDir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(ancestor, 0100); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(ancestor, 0700) })
	if err := os.Mkdir(filepath.Join(ancestor, "prove-denied"), 0700); !os.IsPermission(err) {
		t.Fatalf("expected no write access to the state grandparent: %v", err)
	}
	config["x-aivision"].(map[string]any)["state_dir"] = stateDir
	volume := config["volumes"].(map[string]any)["database-data-0"].(map[string]any)
	volume["labels"].(map[string]string)["io.aivision.state-dir"] = stateDir
	var calls [][]string
	execute := fixtureExecutor(t, config, &calls)
	if err := os.Chmod(ancestor, 0000); err != nil {
		t.Fatal(err)
	}
	err := runLifecycle(execute, file, os.DevNull, "up", false)
	if !errors.Is(err, os.ErrPermission) {
		t.Fatalf("expected Compose to fail with insufficient path permissions: %v", err)
	}
	if err := os.Chmod(ancestor, 0100); err != nil {
		t.Fatal(err)
	}
	if owner, err := Ownership(stateDir); err != nil || owner != Unowned {
		t.Fatalf("insufficient permissions left a marker: %s, %v", owner, err)
	}
	for _, command := range calls {
		for _, arg := range command {
			switch arg {
			case "up", "down", "stop", "rm", "run":
				t.Fatalf("insufficient permissions allowed a Docker mutation: %v", command)
			}
		}
	}
	if err := runLifecycle(execute, file, os.DevNull, "up", false); err != nil {
		t.Fatal(err)
	}
	if owner, err := Ownership(stateDir); err != nil || owner != ComposeOwner {
		t.Fatalf("expected Compose ownership, got %s: %v", owner, err)
	}
	if err := runLifecycle(execute, file, os.DevNull, "down", true); err != nil {
		t.Fatal(err)
	}
}
