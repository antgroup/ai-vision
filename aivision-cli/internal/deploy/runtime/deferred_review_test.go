package runtime

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func deferredProbeReviewFixture(t *testing.T, output string, code int) (*App, string) {
	t.Helper()
	a, err := datastoreApp(t, "aivision.yaml", map[string]string{
		"OB_MANAGED": "false", "OB_HOST": "typo.example", "OB_TENANT": "app", "OB_USER": "root@app",
	})
	if err != nil {
		t.Fatal(err)
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "unchanged-installation", Phase: state.DBConfigRequired}
	a.Deferred.BlueprintHash = a.deferredBlueprintHash()
	if err := a.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	hosts := filepath.Join(dir, "hosts")
	script := fmt.Sprintf(`#!/bin/sh
case "$1 $2" in
 'network inspect'|'network create') test "$AIV_PREWRITE_FAULT" != network; exit $?;;
 'image inspect'|'pull '*) test "$AIV_PREWRITE_FAULT" != image; exit $?;;
 'container inspect') echo "Error: No such container: $3" >&2; exit 1;;
esac
if test "$1" = run; then
 printf '%%s\n' "$OB_HOST" >> '%s'
 printf '%%s\n' '%s'
 exit %d
fi
exit 0
`, hosts, output, code)
	fake := filepath.Join(dir, "docker")
	if err := os.WriteFile(fake, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	a.Docker.Bin = fake
	t.Setenv("PATH", dir+string(os.PathListSeparator)+os.Getenv("PATH"))
	return a, hosts
}

func TestDeferredCorrectedHostAfterConnectionFailure(t *testing.T) {
	a, hosts := deferredProbeReviewFixture(t, "database initialization failed: RuntimeError: database did not become ready (SQL 2003)\nAIVISION_DATABASE_PROBE_PREWRITE_V1", 42)
	for _, host := range []string{"typo.example", "db.example"} {
		for key, value := range a.Vars {
			a.Vars[key] = strings.ReplaceAll(value, "typo.example", host)
		}
		err := a.ConfigureDeferredDatabase(&state.DatabaseTarget{Host: host, Port: a.Vars["OB_HOST_PORT"], Tenant: "app"})
		if err == nil {
			t.Fatal("fixture connection failure accepted")
		}
	}
	got, err := os.ReadFile(hosts)
	if err != nil || string(got) != "typo.example\ndb.example\n" {
		t.Fatalf("both hosts must reach the probe, got %q: %v", got, err)
	}
	saved, err := a.State.LoadDeferred()
	if err != nil {
		t.Fatal(err)
	}
	if saved.ID != "unchanged-installation" || saved.Target != nil || saved.Phase != state.DBInitFailed {
		t.Fatalf("unexpected retry state: %+v", saved)
	}
}

func TestDeferredRetryAfterKnownPrewriteFailure(t *testing.T) {
	for _, scenario := range []struct {
		fault, output string
		code          int
		hosts         string
	}{
		{"network", "database initialization failed: RuntimeError: database did not become ready (SQL 2003)\nAIVISION_DATABASE_PROBE_PREWRITE_V1", 42, "db.example\n"},
		{"image", "database initialization failed: RuntimeError: database did not become ready (SQL 2003)\nAIVISION_DATABASE_PROBE_PREWRITE_V1", 42, "db.example\n"},
		{"engine", "AIVISION_DATABASE_PROBE_PREWRITE_V1", 42, "typo.example\ndb.example\n"},
		{"mode", "AIVISION_DATABASE_PROBE_PREWRITE_V1", 42, "typo.example\ndb.example\n"},
	} {
		t.Run(scenario.fault, func(t *testing.T) {
			a, hosts := deferredProbeReviewFixture(t, scenario.output, scenario.code)
			t.Setenv("AIV_PREWRITE_FAULT", scenario.fault)
			for _, host := range []string{"typo.example", "db.example"} {
				for key, value := range a.Vars {
					a.Vars[key] = strings.ReplaceAll(value, "typo.example", host)
				}
				if err := a.ConfigureDeferredDatabase(&state.DatabaseTarget{Host: host, Port: a.Vars["OB_HOST_PORT"], Tenant: "app"}); err == nil {
					t.Fatal("expected fixture to fail")
				}
				t.Setenv("AIV_PREWRITE_FAULT", "")
				saved, err := a.State.LoadDeferred()
				if err != nil || saved.ID != "unchanged-installation" {
					t.Fatalf("installation record changed: %v", err)
				}
			}
			data, err := os.ReadFile(hosts)
			if err != nil || string(data) != scenario.hosts {
				t.Fatalf("probe hosts = %q, want %q: %v", data, scenario.hosts, err)
			}
		})
	}
}

func TestDeferredProbeUnknownOrWriteFailureKeepsTarget(t *testing.T) {
	for _, tc := range []struct {
		name, output string
		code         int
		pinned       bool
	}{
		{"interrupted", "database initialization failed: RuntimeError: database did not become ready (SQL 2003)\nAIVISION_DATABASE_PROBE_PREWRITE_V1", 137, false},
		{"ddl_authentication_error", "OperationalError: (1045, denied after CREATE DATABASE)\nAIVISION_DATABASE_PROBE_WRITE_POSSIBLE_V1", 1, false},
		{"unknown", "probe disconnected", 1, false},
		{"previously_pinned", "database initialization failed: RuntimeError: database did not become ready (SQL 2003)\nAIVISION_DATABASE_PROBE_PREWRITE_V1", 42, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a, _ := deferredProbeReviewFixture(t, tc.output, tc.code)
			target := &state.DatabaseTarget{Host: "typo.example", Port: a.Vars["OB_HOST_PORT"], Tenant: "app"}
			if tc.pinned {
				a.Deferred.Target = target
			}
			if err := a.ConfigureDeferredDatabase(target); err == nil {
				t.Fatal("expected probe failure")
			}
			saved, err := a.State.LoadDeferred()
			if err != nil {
				t.Fatal(err)
			}
			if saved.Target == nil || *saved.Target != *target {
				t.Fatal("uncertain or write-stage outcome released target")
			}
		})
	}
}

func deferredReadinessReviewFixture(t *testing.T) (*App, string) {
	t.Helper()
	a, err := datastoreApp(t, "aivision.yaml", map[string]string{"OB_MANAGED": "false"})
	if err != nil {
		t.Fatal(err)
	}
	// Keep the real deployment/status control flow; Docker alone is external.
	for i := range a.BP.Components {
		c := &a.BP.Components[i]
		c.PreStart = nil
		c.PostStart = nil
		c.Discover = nil
		c.Volumes = nil
		c.Mounts = nil
		c.Ports = nil
		c.Health = &Health{ExecArgv: []string{"/fixture-health"}, Retries: 1, Interval: "1ms", Timeout: "1s"}
	}
	a.Deferred = &state.DeferredDeployment{Version: 1, ID: "installation-a", Phase: state.DBInitialized,
		Target: &state.DatabaseTarget{Host: a.Vars["OB_HOST"], Port: a.Vars["OB_HOST_PORT"], Tenant: a.Vars["OB_TENANT"]}, User: a.Vars["OB_USER"], OrgID: "retained-org"}
	a.Deferred.BlueprintHash = a.deferredBlueprintHash()
	if err := a.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	script := `#!/usr/bin/env python3
import json,os,pathlib,sys
root=pathlib.Path(os.environ['AIV_READY_FIXTURE'])
args=sys.argv[1:]
name=args[-1]
records=root/'containers.json'
containers=json.loads(records.read_text()) if records.exists() else {}
def save():records.write_text(json.dumps(containers))
def absent():
 print('Error: No such container: '+name,file=sys.stderr);sys.exit(1)
if args[:2]==['container','inspect']:
 if name not in containers:absent()
 if '-f' in args:print(containers[name]['status'])
 else:print(json.dumps([{'Id':'a'*64,'Config':{'Labels':containers[name]['labels'],'Env':containers[name].get('env',[])}}]))
elif args[0]=='inspect':
 if name not in containers:absent()
 c=containers[name]
 if '--format' in args:
  f=args[args.index('--format')+1]
  if f=='{{.Id}}':print(name)
  elif '"labels"' in f:print(json.dumps({'id':name,'labels':c['labels']}))
  elif '"State"' in f:print(json.dumps({'ID':name,'State':{'Status':c['status'],'Running':c['status']=='running','ExitCode':0}}))
  else:raise AssertionError(f)
 elif '-f' in args:print(c['status'])
elif args[0]=='run':
 name=args[args.index('--name')+1]
 labels=dict(args[i+1].split('=',1) for i,x in enumerate(args) if x=='--label')
 containers[name]={'labels':labels,'status':'running','env':['SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN='+os.environ.get('SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN','')]}
 if labels.get('io.aivision.component')=='frontend' and (root/'exit-gateway').exists():
  for n,c in containers.items():
   if c['labels'].get('io.aivision.component')=='ingest-gateway':c['status']='exited'
 save()
elif args[0]=='kill':
 containers[name]['status']='exited';save()
elif args[0]=='rm':
 containers.pop(name,None);save()
elif args[0]=='exec':
 if args[2:]==['/app/signoz','migrate','diagnosis-storage','--action','probe']:print(json.dumps({'state':'ready','installation_id':'1'*32}))
 if args[2:]==['cat','/proc/1/cmdline']:print('python\0manage.py\0serve_with_projector\0',end='')
 # Endpoint can remain responsive even when its expected container exited.
elif args[:2] in (['network','inspect'],['image','inspect']):pass
elif args[:2]==['container','ls']:print('\n'.join(containers))
else:raise AssertionError(args)
`
	fake := filepath.Join(dir, "docker")
	if err := os.WriteFile(fake, []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AIV_READY_FIXTURE", dir)
	a.Docker.Bin = fake
	return a, dir
}

func TestDeferredFinalReadinessRejectsGatewayExitAndResumes(t *testing.T) {
	a, dir := deferredReadinessReviewFixture(t)
	marker := filepath.Join(dir, "exit-gateway")
	if err := os.WriteFile(marker, nil, 0600); err != nil {
		t.Fatal(err)
	}
	output, openErr := os.CreateTemp(dir, "deploy-output")
	if openErr != nil {
		t.Fatal(openErr)
	}
	defer output.Close()
	stdout := os.Stdout
	os.Stdout = output
	a.Log = NewLogger(false)
	os.Stdout = stdout
	err := a.StartDeferredServices()
	data, readErr := os.ReadFile(output.Name())
	if readErr != nil {
		t.Fatal(readErr)
	}
	if strings.Contains(string(data), "deploy complete") {
		t.Error("reported deployment success before READY")
	}
	if err == nil {
		t.Error("saved READY after gateway exited during frontend startup")
	}
	saved, loadErr := a.State.LoadDeferred()
	if loadErr != nil {
		t.Fatal(loadErr)
	}
	if saved.Phase != state.ServicesStarting || saved.Target == nil || saved.OrgID != "retained-org" {
		t.Errorf("initialized deployment not resumable: %+v", saved)
	}
	if err := os.Remove(marker); err != nil {
		t.Fatal(err)
	}
	if err := a.StartDeferredServices(); err != nil {
		t.Fatalf("plain cast service resume: %v", err)
	}
	saved, loadErr = a.State.LoadDeferred()
	if loadErr != nil || saved.Phase != state.DeploymentReady {
		t.Fatal("healthy retry did not reach READY")
	}
	data, readErr = os.ReadFile(output.Name())
	if readErr != nil || strings.Count(string(data), "deploy complete") != 1 || strings.Index(string(data), "deploy complete") < strings.Index(string(data), "ok READY") {
		t.Fatalf("expected success only after READY: %v", readErr)
	}
}

func TestDeferredStatusCountsOnlyOwnedHealthyContainers(t *testing.T) {
	for _, tc := range []struct {
		name, id, namespace string
		ready               bool
	}{
		{"other_installation", "installation-b", "aivision", false},
		{"other_namespace", "installation-a", "another", false},
		{"owned", "installation-a", "aivision", true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a, dir := deferredReadinessReviewFixture(t)
			entries := map[string]any{}
			for _, c := range a.BP.OrderedComponents() {
				entries[a.ContainerName(c)] = map[string]any{"status": "running", "labels": map[string]string{deferredIDLabel: tc.id, "aivision.forge.namespace": tc.namespace}}
			}
			data, _ := json.Marshal(entries)
			if err := os.WriteFile(filepath.Join(dir, "containers.json"), data, 0600); err != nil {
				t.Fatal(err)
			}
			a.Deferred.Phase = state.DeploymentReady
			output, err := os.CreateTemp(dir, "status")
			if err != nil {
				t.Fatal(err)
			}
			defer output.Close()
			stdout := os.Stdout
			os.Stdout = output
			a.Log = NewLogger(false)
			os.Stdout = stdout
			err = a.Status()
			text, readErr := os.ReadFile(output.Name())
			if readErr != nil {
				t.Fatal(readErr)
			}
			if tc.ready {
				if err != nil || !strings.Contains(string(text), "Deployment phase: READY") {
					t.Fatalf("owned healthy status: %v %s", err, text)
				}
			} else {
				if strings.Contains(string(text), "Deployment phase: READY") {
					t.Errorf("foreign healthy containers counted as this installation: %s", text)
				}
				if err == nil && !strings.Contains(string(text), "does not belong") {
					t.Error("ownership mismatch not reported")
				}
			}
		})
	}
}
