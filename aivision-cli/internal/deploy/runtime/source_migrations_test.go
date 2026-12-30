package runtime

import (
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/blueprint"
)

func TestSourceBlueprintAgentLensMigrationsAreNotOnce(t *testing.T) {
	paths := []string{
		filepath.Join("..", "..", "..", "..", "deploy", "blueprints", "aivision-source.yaml"),
		filepath.Join("..", "..", "..", "blueprints", "aivision-source.yaml"),
	}
	for _, path := range paths {
		t.Run(filepath.ToSlash(path), func(t *testing.T) {
			bp, err := blueprint.Load(path)
			if err != nil {
				t.Fatalf("load %s: %v", path, err)
			}
			comp := bp.Component("agentlens")
			if comp == nil {
				t.Fatalf("agentlens component missing in %s", path)
			}
			found := false
			for _, step := range comp.PreStart {
				if strings.Contains(step.Shell, "alembic -c obschema/alembic.ini upgrade head") {
					found = true
					if step.Once {
						t.Fatalf("agentlens preStart migration step %q must not set once: true", step.Name)
					}
				}
			}
			if !found {
				t.Fatalf("agentlens preStart alembic migration step not found in %s", path)
			}
		})
	}
}

func TestSourceAgentLensMigrationsRunOnUpgradeAndRepeatedDeploys(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("requires python3 for stubbed uvicorn TCP listener")
	}

	bpPath := filepath.Join("..", "..", "..", "..", "deploy", "blueprints", "aivision-source.yaml")
	bp, err := blueprint.Load(bpPath)
	if err != nil {
		t.Fatalf("load %s: %v", bpPath, err)
	}

	tmp := t.TempDir()
	workDir := filepath.Join(tmp, "work")
	sourceRoot := filepath.Join(tmp, "src")
	eventLog := filepath.Join(tmp, "events.log")

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("reserve ephemeral port: %v", err)
	}
	_, port, err := net.SplitHostPort(ln.Addr().String())
	_ = ln.Close()
	if err != nil {
		t.Fatalf("split listen address: %v", err)
	}

	bp.Metadata.Namespace = "source-upgrade"
	bp.Config.Workdir = workDir
	bp.Config.SourceRoot = sourceRoot
	bp.Config.Vars["AGENTLENS_PORT"] = port

	app, err := NewApp(bp, NewLogger(false), false, false)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	if err := app.State.EnsureDirs(); err != nil {
		t.Fatalf("EnsureDirs: %v", err)
	}

	comp := *bp.Component("agentlens")
	t.Cleanup(func() { app.stopProcess(comp) })

	compDir := app.ComponentDir(comp)
	venvBin := filepath.Join(compDir, ".venv", "bin")
	if err := os.MkdirAll(venvBin, 0o755); err != nil {
		t.Fatalf("mkdir venv bin: %v", err)
	}
	alembicScript := fmt.Sprintf(
		"#!/bin/sh\nprintf 'alembic env=%%s args=%%s\\n' \"$AIVISION_ENV\" \"$*\" >> %s\n",
		shq(eventLog),
	)
	if err := os.WriteFile(filepath.Join(venvBin, "alembic"), []byte(alembicScript), 0o755); err != nil {
		t.Fatalf("write stub alembic: %v", err)
	}
	// Write the uvicorn event before binding the port so the TCP health probe
	// synchronizes completion of each startup deterministically.
	uvicornScript := fmt.Sprintf(`#!%s
import signal, socket, sys, time

signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
port = 0
for i, arg in enumerate(sys.argv):
    if arg == "--port" and i + 1 < len(sys.argv):
        port = int(sys.argv[i + 1])

with open(%q, "a", encoding="utf-8") as fh:
    fh.write("uvicorn\n")
    fh.flush()

sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
sock.bind(("127.0.0.1", port))
sock.listen(5)
while True:
    try:
        conn, _ = sock.accept()
        conn.close()
    except OSError:
        time.sleep(0.05)
`, python, eventLog)
	if err := os.WriteFile(filepath.Join(venvBin, "uvicorn"), []byte(uvicornScript), 0o755); err != nil {
		t.Fatalf("write stub uvicorn: %v", err)
	}

	// Simulate an existing v0.7.1 deployment that previously wrote the legacy once-marker.
	migStep := comp.PreStart[0]
	if err := app.State.MarkDone(comp.Name, migStep.Name+migStep.Shell); err != nil {
		t.Fatalf("seed legacy once-marker: %v", err)
	}
	if !app.State.MarkerDone(comp.Name, migStep.Name+migStep.Shell) {
		t.Fatal("legacy once-marker was not created")
	}

	// Run 1: upgrade cast with legacy marker present and Force=false.
	if err := app.deployComponent(comp, nil); err != nil {
		t.Fatalf("upgrade deployComponent: %v", err)
	}
	// Run 2: repeated cast without --force.
	if err := app.deployComponent(comp, nil); err != nil {
		t.Fatalf("repeated deployComponent: %v", err)
	}
	// Run 3: non-purge redeploy (process stopped, state preserved, then cast again).
	app.stopProcess(comp)
	if err := app.deployComponent(comp, nil); err != nil {
		t.Fatalf("redeploy deployComponent: %v", err)
	}

	// Fresh deploy without a legacy marker must not create any new once-marker.
	app.State.ClearMarkers()
	app.stopProcess(comp)
	if err := app.deployComponent(comp, nil); err != nil {
		t.Fatalf("fresh deployComponent: %v", err)
	}
	if app.State.MarkerDone(comp.Name, migStep.Name+migStep.Shell) {
		t.Fatal("agentlens migration step unexpectedly wrote a once-marker")
	}

	raw, err := os.ReadFile(eventLog)
	if err != nil {
		t.Fatalf("read event log: %v", err)
	}
	got := strings.Split(strings.TrimSpace(string(raw)), "\n")
	wantMig := "alembic env=dev args=-c obschema/alembic.ini upgrade head"
	want := []string{
		wantMig, "uvicorn",
		wantMig, "uvicorn",
		wantMig, "uvicorn",
		wantMig, "uvicorn",
	}
	if len(got) != len(want) {
		t.Fatalf("events = %q, want %q", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("event[%d] = %q, want %q (all=%q)", i, got[i], want[i], got)
		}
	}
}

func TestSourceAgentLensMigrationFailureAbortsBeforeStart(t *testing.T) {
	bpPath := filepath.Join("..", "..", "..", "..", "deploy", "blueprints", "aivision-source.yaml")
	bp, err := blueprint.Load(bpPath)
	if err != nil {
		t.Fatalf("load %s: %v", bpPath, err)
	}

	tmp := t.TempDir()
	bp.Metadata.Namespace = "source-fail"
	bp.Config.Workdir = filepath.Join(tmp, "work")
	bp.Config.SourceRoot = filepath.Join(tmp, "src")

	app, err := NewApp(bp, NewLogger(false), false, false)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	if err := app.State.EnsureDirs(); err != nil {
		t.Fatalf("EnsureDirs: %v", err)
	}

	comp := *bp.Component("agentlens")
	t.Cleanup(func() { app.stopProcess(comp) })

	compDir := app.ComponentDir(comp)
	venvBin := filepath.Join(compDir, ".venv", "bin")
	if err := os.MkdirAll(venvBin, 0o755); err != nil {
		t.Fatalf("mkdir venv bin: %v", err)
	}
	uvicornStarted := filepath.Join(tmp, "uvicorn.started")
	if err := os.WriteFile(filepath.Join(venvBin, "alembic"), []byte("#!/bin/sh\necho 'simulated migration error' >&2\nexit 1\n"), 0o755); err != nil {
		t.Fatalf("write failing alembic: %v", err)
	}
	uvicornScript := fmt.Sprintf("#!/bin/sh\ntouch %s\nexec sleep 60\n", shq(uvicornStarted))
	if err := os.WriteFile(filepath.Join(venvBin, "uvicorn"), []byte(uvicornScript), 0o755); err != nil {
		t.Fatalf("write stub uvicorn: %v", err)
	}

	err = app.deployComponent(comp, nil)
	if err == nil {
		t.Fatal("deployComponent succeeded despite failing alembic migration")
	}
	if !strings.Contains(err.Error(), "agentlens control-plane migrations") {
		t.Fatalf("error = %q, want migration step name", err.Error())
	}
	if _, statErr := os.Stat(uvicornStarted); !os.IsNotExist(statErr) {
		t.Fatalf("uvicorn started despite preStart migration failure (statErr=%v)", statErr)
	}
	if pid := app.State.ReadPid(comp.Name); pid != 0 {
		t.Fatalf("agentlens pidfile written despite migration failure: pid=%d", pid)
	}
}
