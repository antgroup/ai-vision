//go:build !windows

package runtime

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestOfflineUpgradeKeepsLocalOnlyPullScopedToOneApply(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "docker")
	log := filepath.Join(dir, "observed")
	t.Setenv("DOCKER_BIN", path)
	t.Setenv("DRILL_LOG", log)
	script := `#!/bin/sh
case "$1" in
    inspect) exit 1 ;;
    container) test "$2" = ls ;;
    run) printf '%s\n' "$*" >> "$DRILL_LOG" ;;
    *) exit 2 ;;
esac
`
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	app, err := datastoreApp(t, "aivision.yaml", map[string]string{"IMAGE_PULL": "always"})
	if err != nil {
		t.Fatal(err)
	}
	fe := *app.BP.Component("fe")
	fe.Health = nil
	if len(fe.PreStart) != 1 || fe.PreStart[0].Name != "pull image" {
		t.Fatal("unexpected frontend pull hook")
	}
	fe.PreStart = []Step{
		{Name: "pull image", Shell: `echo pull >> "$DRILL_LOG"`},
		{Name: "prepare", Shell: `echo prepare >> "$DRILL_LOG"`},
	}
	for _, offline := range []bool{true, false} {
		app.offlineUpgrade = offline
		if err := app.deployComponent(fe, nil); err != nil {
			t.Fatal(err)
		}
	}
	data, err := os.ReadFile(log)
	if err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(string(data)), "\n")
	if len(lines) != 5 || lines[0] != "prepare" || !strings.Contains(lines[1], "--pull never") ||
		lines[2] != "pull" || lines[3] != "prepare" || strings.Contains(lines[4], "--pull") ||
		app.Vars["IMAGE_PULL"] != "always" {
		t.Fatal("offline pull policy leaked or skipped an unrelated hook")
	}
}
