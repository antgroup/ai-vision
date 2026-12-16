package runtime

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func TestDeferredConfigurationRejectsTargetChangeBeforeDocker(t *testing.T) {
	target := &state.DatabaseTarget{Host: "original", Port: "2881", Tenant: "app"}
	app := &App{State: state.NewState(t.TempDir(), "test"), Vars: map[string]string{"OB_MANAGED": "false"}, Deferred: &state.DeferredDeployment{
		Version: 1, ID: "installation", Phase: state.DBInitFailed, Target: target,
	}}
	err := app.ConfigureDeferredDatabase(&state.DatabaseTarget{Host: "replacement", Port: "2881", Tenant: "app"})
	if err == nil || !strings.Contains(err.Error(), "recorded host") {
		t.Fatalf("target change accepted: %v", err)
	}
	if app.Deferred.Phase != state.DBInitFailed || app.Deferred.Target != target {
		t.Fatal("rejected target changed saved intent")
	}
}

func TestBootstrapWaitCommandPreservesShellChildPID(t *testing.T) {
	command := expand(bootstrapWaitCommand, nil)
	if !strings.Contains(command, "wait $!") {
		t.Fatal("blueprint expansion removed shell child PID")
	}
}

func TestDeferredDSNPasswordsAreSecrets(t *testing.T) {
	for _, key := range []string{"OCEANBASE_DSN", "AGENTLENS_OB_URL", "DATABASE_URL"} {
		if !isSecretKey(key) {
			t.Fatalf("connection setting %s is not classified as secret", key)
		}
	}
}
func TestBootstrapDiagnosticPersistsOnlySafeFields(t *testing.T) {
	text := "Applying core.0007_example...\nOperationalError: (1050, table already exists) mysql://root:SyntheticPassword@host/db token=PrivateToken"
	diagnostic := bootstrapDiagnostic("be/migration", text, []string{"SyntheticPassword", "PrivateToken"})
	if diagnostic.Category != "schema_conflict" || diagnostic.Revision != "core.0007_example" || !diagnostic.ManualInspection {
		t.Fatalf("incomplete diagnostic: %+v", diagnostic)
	}
	raw := fmt.Sprintf("%+v", diagnostic)
	for _, secret := range []string{"SyntheticPassword", "PrivateToken", "mysql://"} {
		if strings.Contains(raw, secret) {
			t.Fatal("diagnostic leaked secret")
		}
	}
	poisoned := bootstrapDiagnostic("be/migration", "Applying core.0007_SyntheticPassword...", []string{"SyntheticPassword"})
	if poisoned.Revision != "" {
		t.Fatal("credential-bearing revision retained")
	}
}

func TestDeferredConsumersRejectIndependentTargetsAndDatabaseNames(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := a.ValidateDeferredDeployment(); err != nil {
		t.Fatal(err)
	}
	a.Vars["OCEANBASE_DSN"] = "root:SyntheticPassword@tcp(other:2881)/otherdb"
	if err := a.PrepareDeferredDatabase(); err == nil || strings.Contains(err.Error(), "SyntheticPassword") {
		t.Fatal("independent DSN accepted or error leaked password")
	}
	if _, err := os.Stat(filepath.Join(a.State.StateDir, state.DeferredStateFile)); !os.IsNotExist(err) {
		t.Fatal("rejected credential-bearing DSN created ordinary deployment state")
	}
	a, err = datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.BP.Component("be").Env["DB_NAME"] = "otherdb"
	if err := a.ValidateDeferredDeployment(); err == nil {
		t.Fatal("independent application database accepted")
	}
}

func TestDeferredBlueprintIdentityAndComponentsGuardReady(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "install", Phase: state.DBInitialized,
		Target: &state.DatabaseTarget{Host: "db", Port: "2881", Tenant: "app"}, OrgID: "org", User: "root@app"}
	a.Deferred.BlueprintHash = a.deferredBlueprintHash()
	if err := a.ValidateDeferredDeployment(); err != nil {
		t.Fatal(err)
	}
	a.BP.Component("be").Image = "replacement:latest"
	if err := a.StartDeferredServices(); err == nil {
		t.Fatal("replacement blueprint accepted")
	}
	if a.Deferred.Phase != state.DBInitialized {
		t.Fatal("invalid blueprint advanced the phase")
	}
	a.Deferred.BlueprintHash = a.deferredBlueprintHash()
	a.BP.Component("be").Name = "missing-backend"
	if err := a.ValidateDeferredDeployment(); err == nil {
		t.Fatal("missing backend accepted")
	}
	a.BP.Component("missing-backend").Name = "be"
	a.BP.Component("fe").Health = nil
	if err := a.ValidateDeferredDeployment(); err == nil {
		t.Fatal("missing service health accepted")
	}
}

func probeFixture(t *testing.T, a *App, owner string) string {
	t.Helper()
	dir := t.TempDir()
	trace := filepath.Join(dir, "mutations")
	script := fmt.Sprintf(`#!/bin/sh
case "$1" in
 container) printf '%%s\n' '[{"Id":"probe-id","Config":{"Labels":{"io.aivision.deferred-id":"%s","aivision.forge.namespace":"%s"}}}]';;
 inspect)
  case "$3" in
   *io.aivision.component*) echo database-probe;;
   *) printf '%%s\n' '{"id":"probe-id","labels":{"io.aivision.deferred-id":"%s","aivision.forge.namespace":"%s"}}';;
  esac;;
 stop|rm) echo "$1" >> '%s';;
 logs) printf '%%s\n' 'Applying core.0007_example...' 'OperationalError: (1050, already exists) mysql://root:SyntheticPassword@host/db';;
esac
`, owner, a.State.Namespace, owner, a.State.Namespace, trace)
	path := filepath.Join(dir, "docker")
	if err := os.WriteFile(path, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	a.Docker.Bin = path
	return trace
}

func TestDeferredProbeCleanupRequiresInstallationOwnership(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "own", Phase: state.DBInitializing}
	trace := probeFixture(t, a, "foreign")
	if err := a.cleanupDeferredProbe(); err == nil {
		t.Fatal("foreign probe accepted")
	}
	if _, err := os.Stat(trace); !os.IsNotExist(err) {
		t.Fatal("foreign container mutated")
	}
	trace = probeFixture(t, a, "own")
	script, err := os.ReadFile(a.Docker.Bin)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(a.Docker.Bin, []byte(strings.ReplaceAll(string(script), `"aivision.forge.namespace":"`+a.State.Namespace+`"`, `"aivision.forge.namespace":"other-namespace"`)), 0700); err != nil {
		t.Fatal(err)
	}
	if err := a.cleanupDeferredProbe(); err == nil {
		t.Fatal("foreign namespace accepted")
	}
	if _, err := os.Stat(trace); !os.IsNotExist(err) {
		t.Fatal("foreign namespace mutated")
	}
	trace = probeFixture(t, a, "own")
	if err := a.cleanupDeferredProbe(); err != nil {
		t.Fatal(err)
	}
	data, err := os.ReadFile(trace)
	if err != nil || string(data) != "stop\nrm\n" {
		t.Fatalf("owned probe not stopped and removed: %q %v", data, err)
	}
}

func TestDeferredFailureDiagnosticSurvivesContainerCleanup(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "own", Phase: state.DBInitializing}
	a.bootstrapFailureRole = "be"
	a.bootstrapFailureStage = "migration_and_application_initialization"
	a.Vars["OB_TENANT_PASSWORD"] = "SyntheticPassword"
	probeFixture(t, a, "own")
	if err := a.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	if err := a.persistBootstrapFailure(); err != nil {
		t.Fatal(err)
	}
	loaded, err := a.State.LoadDeferred()
	if err != nil {
		t.Fatal(err)
	}
	if loaded.Phase != state.DBInitFailed || loaded.Failure == nil || loaded.Failure.Revision != "core.0007_example" || loaded.Failure.Category != "schema_conflict" {
		t.Fatalf("diagnostic did not persist: %+v", loaded)
	}
	raw, err := os.ReadFile(filepath.Join(a.State.StateDir, state.DeferredStateFile))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), "SyntheticPassword") || strings.Contains(string(raw), "mysql://") {
		t.Fatal("raw connection data persisted")
	}
}

func TestDeferredProbeCommandHasRecoveryIdentity(t *testing.T) {
	vars := map[string]string{"OB_HOST": "db", "OB_PREFLIGHT_IMAGE": "diagnosis:test", "NAMESPACE": "test-ns",
		"DEFERRED_PROBE_NAME": "test-ns-database-probe", "DEFERRED_INSTALLATION_ID": "install", "OB_TENANT_PASSWORD": "SyntheticPassword"}
	command := obPreflightCommand(vars, 5, false)
	for _, expected := range []string{"--name 'test-ns-database-probe'", "aivision.forge.namespace=test-ns", "io.aivision.deferred-id=install", "io.aivision.component=database-probe"} {
		if !strings.Contains(command, expected) {
			t.Fatalf("missing recovery identity %s", expected)
		}
	}
	if strings.Contains(command, "docker pull") || !strings.Contains(command, "exec docker run") {
		t.Fatal("probe shell can perform work before launching a later SQL container")
	}
	if strings.Contains(command, "SyntheticPassword") {
		t.Fatal("probe command contains password")
	}
}

func TestBootstrapDiagnosticRecognizesAlembicRevision(t *testing.T) {
	d := bootstrapDiagnostic("agentlens/migration", "INFO [alembic.runtime.migration] Running upgrade 001 -> 002, task windows\nProgrammingError: (1142, command denied)", nil)
	if d.Revision != "002" || d.Category != "permission_denied" {
		t.Fatalf("missing revision or category: %+v", d)
	}
}

func TestDeferredProbeCleanupToleratesConcurrentAutoRemoval(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "own", Phase: state.DBInitializing}
	probeFixture(t, a, "own")
	script, err := os.ReadFile(a.Docker.Bin)
	if err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(filepath.Dir(a.Docker.Bin), "removed")
	body := strings.Replace(string(script), "container) printf", fmt.Sprintf("container) if test -f '%s'; then echo \"Error: No such container: $3\" >&2; exit 1; fi; printf", marker), 1)
	body = strings.Replace(body, "stop|rm)", fmt.Sprintf("stop) touch '%s'; exit 1;;\nrm)", marker), 1)
	if err := os.WriteFile(a.Docker.Bin, []byte(body), 0700); err != nil {
		t.Fatal(err)
	}
	if err := a.cleanupDeferredProbe(); err != nil {
		t.Fatalf("already removed probe caused an initialization failure: %v", err)
	}
}

func TestDeferredProbeUsesRecordedNamespaceForOwnership(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{ID: "own", Phase: state.DBInitializing}
	a.Vars["NAMESPACE"] = "misleading-variable"
	dir := t.TempDir()
	trace := filepath.Join(dir, "probe-command")
	script := fmt.Sprintf(`#!/bin/sh
case "$1 $2" in
 'container inspect') echo "Error: No such container: $3" >&2; exit 1;;
esac
if test "$1" = run; then printf '%%s\n' "$*" > '%s'; fi
exit 0
`, trace)
	fake := filepath.Join(dir, "docker")
	if err := os.WriteFile(fake, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	a.Docker.Bin = fake
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	if err := a.deferredPreflight(); err != nil {
		t.Fatal(err)
	}
	command, err := os.ReadFile(trace)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(command), "aivision.forge.namespace="+a.State.Namespace) || strings.Contains(string(command), "misleading-variable") {
		t.Fatal("probe ownership followed an override instead of installation identity")
	}
}
