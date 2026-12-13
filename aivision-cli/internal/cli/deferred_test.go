//go:build !windows

package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func TestDeferredCredentialsNormalizeTargetAndTenantAccount(t *testing.T) {
	t.Setenv("TEST_DEFERRED_PASSWORD", "secret_pass")
	g := globalOpts{obHost: " DB.EXAMPLE ", obPort: "02881", obTenant: "app", obUser: "operator@app", obPasswordEnv: "TEST_DEFERRED_PASSWORD"}
	target, vars, err := g.deferredCredentials()
	if err != nil {
		t.Fatal(err)
	}
	if *target != (state.DatabaseTarget{Host: "db.example", Port: "2881", Tenant: "app"}) || vars["OB_USER"] != "operator@app" {
		t.Fatalf("unexpected connection target %v user %s", target, vars["OB_USER"])
	}
}
func TestDeferredCredentialsRejectMissingPasswordAndTenantMismatch(t *testing.T) {
	g := globalOpts{obHost: "db", obTenant: "app"}
	if _, _, err := g.deferredCredentials(); err == nil {
		t.Fatal("accepted missing credential")
	}
	t.Setenv("TEST_DEFERRED_PASSWORD", "secret_pass")
	g.obPasswordEnv = "TEST_DEFERRED_PASSWORD"
	g.obUser = "root@other"
	if _, _, err := g.deferredCredentials(); err == nil {
		t.Fatal("accepted mismatched account tenant")
	}
}

func TestDeferredResumeBindsBlueprintBeforeDocker(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "product.yaml")
	content, err := os.ReadFile("../../blueprints/aivision.yaml")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, content, 0600); err != nil {
		t.Fatal(err)
	}
	g := &globalOpts{file: path, namespace: "bound", workdir: dir}
	first, err := buildApp(g)
	if err != nil {
		t.Fatal(err)
	}
	if err := first.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	if err := first.State.SaveDeferredSecrets(map[string]string{}, false); err != nil {
		t.Fatal(err)
	}
	// Obtain the production fingerprint through preparation with an existing
	// image fixture, so the test exercises the public install/resume path.
	fake := filepath.Join(dir, "docker")
	script := `#!/bin/sh
case "$1 $2" in
 'image inspect') exit 0;;
 'container inspect') echo "Error: No such container: $3" >&2; exit 1;;
 'volume inspect') echo "Error: No such volume: $3" >&2; exit 1;;
esac
exit 0
`
	if err := os.WriteFile(fake, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	first.Docker.Bin = fake
	if err := first.PrepareDeferredDatabase(); err != nil {
		t.Fatal(err)
	}
	t.Setenv("TEST_DEFERRED_PASSWORD", "new_password")
	configure := &globalOpts{file: path, namespace: "bound", workdir: dir, configureDB: true, obHost: "db", obTenant: "app", obPasswordEnv: "TEST_DEFERRED_PASSWORD"}
	if _, err := buildApp(configure); err != nil {
		t.Fatalf("same blueprint could not configure its target: %v", err)
	}
	changed := strings.Replace(string(content), "image: ${FE_IMAGE}", "image: replacement:latest", 1)
	if changed == string(content) {
		t.Fatal("fixture image was not replaced")
	}
	if err := os.WriteFile(path, []byte(changed), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := buildApp(configure); err == nil {
		t.Fatal("replacement blueprint accepted")
	}
	saved, err := first.State.LoadDeferred()
	if err != nil || saved.Phase != state.DBConfigRequired {
		t.Fatal("rejected blueprint changed phase")
	}
}

func TestDeferredResumeRejectsChangedEffectiveNetworkAndImages(t *testing.T) {
	for _, changed := range []string{"REV_NET", "REV_TAG"} {
		t.Run(changed, func(t *testing.T) {
			t.Setenv("REV_NET", "network-a")
			t.Setenv("REV_TAG", "one")
			dir := t.TempDir()
			fake := filepath.Join(dir, "docker")
			script := `#!/bin/sh
case "$1 $2" in
 'image inspect') exit 0;;
 'container inspect') echo "Error: No such container: $3" >&2; exit 1;;
 'volume inspect') echo "Error: No such volume: $3" >&2; exit 1;;
esac
exit 0
`
			if err := os.WriteFile(fake, []byte(script), 0700); err != nil {
				t.Fatal(err)
			}
			t.Setenv("DOCKER_BIN", fake)
			first, err := buildApp(&globalOpts{file: "../../blueprints/aivision.yaml", namespace: "effective", workdir: dir, vars: varFlags{"DOCKER_NETWORK=${REV_NET}", "IMAGE_TAG=${REV_TAG}"}})
			if err != nil {
				t.Fatal(err)
			}
			if first.DockerNetwork() != "network-a" || !strings.HasSuffix(first.Vars["BE_IMAGE"], ":one") {
				t.Fatal("original effective settings not reproduced")
			}
			if err := first.PrepareDeferredDatabase(); err != nil {
				t.Fatal(err)
			}
			t.Setenv("TEST_DEFERRED_PASSWORD", "fixture_password")
			configure := &globalOpts{file: "../../blueprints/aivision.yaml", namespace: "effective", workdir: dir, configureDB: true, obHost: "db", obTenant: "app", obPasswordEnv: "TEST_DEFERRED_PASSWORD"}
			if _, err := buildApp(configure); err != nil {
				t.Fatalf("unchanged environment should allow database configuration: %v", err)
			}
			t.Setenv(changed, map[string]string{"REV_NET": "network-b", "REV_TAG": "two"}[changed])
			resumed, err := buildApp(configure)
			if err == nil && (resumed.DockerNetwork() != "network-a" || !strings.HasSuffix(resumed.Vars["BE_IMAGE"], ":one")) {
				t.Error("environment change silently replaced effective network or image")
			}
			saved, loadErr := first.State.LoadDeferred()
			if loadErr != nil || saved.Phase != state.DBConfigRequired || saved.Target != nil {
				t.Fatal("settings validation mutated the pending database target")
			}
		})
	}
}
