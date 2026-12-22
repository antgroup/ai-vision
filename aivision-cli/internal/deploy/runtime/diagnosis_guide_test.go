package runtime

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"testing/synctest"
	"time"
)

func TestDiagnosisMigrationLockRetry(t *testing.T) {
	for _, tc := range []struct {
		name, backend, code string
		retries             int
		success             bool
	}{
		{"unowned lock expires", "seekdb", "lock_unowned", 1, true},
		{"persistent failure", "seekdb", "lock_unowned", 1, false},
		{"competing migration", "seekdb", "lock_unavailable", 0, false},
		{"unknown error", "seekdb", "other", 0, false},
		{"different backend", "oceanbase", "lock_unowned", 0, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			calls := filepath.Join(t.TempDir(), "calls")
			t.Setenv("CALLS", calls)
			t.Setenv("CODE", tc.code)
			t.Setenv("SUCCEED", "no")
			if tc.success {
				t.Setenv("SUCCEED", "yes")
			}
			a := diagnosisTestApp(t, `
echo "$*" >> "$CALLS"
if [ "$SUCCEED" = yes ] && [ "$(wc -l < "$CALLS")" -eq 2 ]; then
  echo '{"state":"ready","installation_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}'
  exit 0
fi
echo '{"state":"inconsistent","code":"'"$CODE"'","reason":"private diagnostics"}'
exit 1`)
			a.Vars["OB_BACKEND"] = tc.backend
			synctest.Test(t, func(t *testing.T) {
				start := time.Now()
				r, err := a.runStorageTool("pinned", "apply", "operation", "approved")
				if (err == nil) != tc.success || (err == nil && r.State != "ready") || (err != nil && strings.Contains(err.Error(), "private")) {
					t.Fatalf("unexpected result: %v, %v", r, err)
				}
				if elapsed := time.Since(start); elapsed != time.Duration(tc.retries)*75*time.Second {
					t.Fatalf("unexpected wait %s", elapsed)
				}
			})
			raw, err := os.ReadFile(calls)
			got := strings.Split(strings.TrimSpace(string(raw)), "\n")
			if err != nil || len(got) != tc.retries+1 || got[0] != got[len(got)-1] {
				t.Fatalf("unexpected provider calls %q: %v", raw, err)
			}
		})
	}
}

func TestDiagnosisUpgradeConfirmation(t *testing.T) {
	a := diagnosisTestApp(t, "exit 1")
	r := testMigrationRun(a)
	for _, input := range []string{"y\n", " Yes\r\n", "Y\n", "\n", "n\n", "yes please\n", "y", "", "y" + strings.Repeat(" ", 128) + "\n"} {
		err := a.confirmMigration(DiagnosisMigrationOptions{guided: true}, strings.NewReader(input), r, "migrate")
		want := input == "y\n" || input == " Yes\r\n" || input == "Y\n"
		if (err == nil) != want {
			t.Errorf("unexpected confirmation for %q: %v", input, err)
		}
	}
	for _, action := range []string{"migrate", "resume", "rollback"} {
		if a.confirmMigration(DiagnosisMigrationOptions{}, strings.NewReader("y\n"), r, action) == nil {
			t.Errorf("standalone %s accepted an unbound confirmation", action)
		}
	}
}

func diagnosisInventoryApp(t *testing.T) (*App, string) {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("LAB", dir)
	t.Setenv("IMAGE", "sha256:"+fingerprint("image"))
	t.Setenv("PROBE", "unavailable")
	t.Setenv("UPDATED_SCAN", "")
	t.Setenv("SCAN", `{"state":"legacy","plan":"`+fingerprint("plan")+`","counts":{"business_traces":5,"record_versions":3,"feedback":1}}`)
	a := diagnosisTestApp(t, `
case "$1 $2" in
 "container inspect")
   if [ ! -f "$LAB/$3" ]; then echo "No such container: $3" >&2; exit 1; fi
   cat "$LAB/$3";;
 "inspect --format") test "$4" = "$RECOVERY_DB"; echo "$DB_STATE";;
 "rename "*|"start "*) test -f "$LAB/$2"; echo "$*" >> "$LAB/restores";;
 "volume inspect") echo '[{"Name":"'"$3"'","Labels":{}}]';;
 "exec "*) test "$PROBE" != unavailable || exit 1; echo "$PROBE";;
 "image inspect")
   if [ "$3" != --format ]; then exit 1; fi
   case "$4" in *Labels*) echo split-v1;; *) echo "$IMAGE";; esac;;
 "pull "*) echo "$2" >> "$LAB/pulls";;
 "run --rm")
   case "$*" in
    *"--action scan --managed")
      echo scan >> "$LAB/scans"
      if [ -n "$UPDATED_SCAN" ] && [ -f "$LAB/recheck" ]; then
        echo "$UPDATED_SCAN"
      else
        if [ -n "$UPDATED_SCAN" ]; then touch "$LAB/recheck"; fi
        echo "$SCAN"
      fi;;
    *"--action probe") echo "$RECOVERY_PROBE";;
    *"--action rollback --managed --run-id "*)
      if [ -n "$REFUSAL" ]; then echo "$REFUSAL"; exit 1; fi
      echo "$REVERTED";;
    *"du -sk"*) printf '12\tdata\n1\tmeta\nfs 1000000 13 999987 0%% /\n';;
    *) echo run >> "$LAB/unexpected"; exit 2;;
   esac;;
 *) echo "$1" >> "$LAB/unexpected"; exit 2;;
esac`)
	meta := DeployMeta{Namespace: a.State.Namespace, DatastoreBackend: "seekdb", Containers: map[string]string{}}
	for _, role := range append([]string{databaseName}, appNames...) {
		c := *a.BP.Component(role)
		name := a.ContainerName(c)
		meta.Containers[role] = name
		var mounts []map[string]string
		if role == databaseName {
			for _, volume := range c.Volumes {
				vol, target, _ := strings.Cut(expand(volume, a.ComponentVars(c)), ":")
				mounts = append(mounts, map[string]string{"Type": "volume", "Name": vol, "Destination": target})
			}
		} else if role == dataBackend {
			mounts = append(mounts, map[string]string{"Type": "bind", "Source": a.Vars["SIGNOZ_METASTORE_DIR"], "Destination": "/var/lib/signoz"})
		}
		data, err := json.Marshal([]map[string]any{{
			"Id": fingerprint(name), "Image": os.Getenv("IMAGE"), "Name": "/" + name, "Mounts": mounts,
			"Config": map[string]any{
				"Labels": map[string]string{"aivision.forge.namespace": meta.Namespace, "aivision.forge.component": role},
				"Env":    []string{"AGENTLENS_TOKEN=" + a.Vars["AGENTLENS_TOKEN"], "SIGNOZ_TELEMETRYSTORE_OCEANBASE_DSN=" + a.Vars["OCEANBASE_DSN"]},
			},
			"State":           map[string]bool{"Running": true},
			"NetworkSettings": map[string]any{"Networks": map[string]any{a.DockerNetwork(): struct{}{}}},
		}})
		if err != nil {
			t.Fatal(err)
		}
		if err = os.WriteFile(filepath.Join(dir, name), data, 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := a.State.SaveMeta(meta); err != nil {
		t.Fatal(err)
	}
	a.VarsFile = "upgrade settings.yaml"
	return a, dir
}

func TestGuidedDiagnosisUpgradeAdmission(t *testing.T) {
	a, dir := diagnosisInventoryApp(t)
	// Old providers may not implement the probe. All normal upgrades must
	// stop here, before redeploy can destroy the installed containers.
	var check *DiagnosisUpgradeCheck
	for _, run := range []func(bool, bool) error{a.Cast, a.Redeploy} {
		if err := run(false, false); !errors.As(err, &check) || !strings.Contains(err.Error(), "--vars-file 'upgrade settings.yaml'") {
			t.Fatalf("missing guidance: %v", err)
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "pulls")); !os.IsNotExist(err) {
		t.Fatal("pulled before interactive admission")
	}
	if err := a.GuideDiagnosisUpgrade(strings.NewReader("N\n")); err == nil || !strings.Contains(err.Error(), "cancelled") {
		t.Fatalf("did not reach confirmation: %v", err)
	}
	pulls, err := os.ReadFile(filepath.Join(dir, "pulls"))
	if err != nil || len(strings.Fields(string(pulls))) != len(appNames) || strings.Contains(string(pulls), a.Vars["OB_IMAGE"]) {
		t.Fatalf("unexpected pulls %q: %v", pulls, err)
	}
	for _, tc := range []struct {
		name, prompt string
		opts         DiagnosisMigrationOptions
	}{
		{"guided", "Back up and upgrade now?", DiagnosisMigrationOptions{guided: true}},
		{"dry run", "confirmation code:", DiagnosisMigrationOptions{DryRun: true}},
	} {
		t.Run(tc.name+" legacy key review", func(t *testing.T) {
			output, err := os.CreateTemp(dir, "review")
			if err != nil {
				t.Fatal(err)
			}
			defer output.Close()
			stdout, logger := os.Stdout, a.Log
			os.Stdout = output
			a.Log = NewLogger(false)
			os.Stdout = stdout
			defer func() { a.Log = logger }()

			t.Setenv("SCAN", `{"state":"legacy","plan":"`+fingerprint("plan")+`","counts":{"legacy_key_outputs":3}}`)
			err = a.MigrateDiagnosisStorage(tc.opts, strings.NewReader("n\n"))
			if (tc.opts.DryRun && err != nil) || (tc.opts.guided && (err == nil || !strings.Contains(err.Error(), "cancelled"))) {
				t.Fatalf("unexpected approval result: %v", err)
			}
			t.Setenv("SCAN", `{"state":"legacy","blocked":2,"counts":{"legacy_key_outputs":3,"legacy_key_conflicts":1,"legacy_missing_jobs":1}}`)
			if err := a.MigrateDiagnosisStorage(tc.opts, strings.NewReader("y\n")); err == nil {
				t.Fatal("accepted conflicting publisher identity")
			}

			data, err := os.ReadFile(output.Name())
			if err != nil {
				t.Fatal(err)
			}
			before, after, found := strings.Cut(string(data), tc.prompt)
			if !found || !strings.Contains(before, "diagnosis outputs (3)") ||
				!strings.Contains(before, "trusted ingest gateway") || !strings.Contains(before, "'agentlens' alias") {
				t.Fatalf("missing review before approval: %s", data)
			}
			if strings.Contains(after, tc.prompt) || !strings.Contains(after, "Review legacy_key_conflicts") ||
				!strings.Contains(after, "Review legacy_missing_jobs") {
				t.Fatalf("expected conflict guidance without another approval: %s", data)
			}
		})
	}
	t.Run("writer drains during confirmation", func(t *testing.T) {
		t.Setenv("UPDATED_SCAN", `{"state":"legacy","plan":"`+fingerprint("new trace")+`","counts":{"business_traces":6}}`)
		if err := a.GuideDiagnosisUpgrade(strings.NewReader("y\n")); err == nil || !strings.Contains(err.Error(), "inventory changed during confirmation") {
			t.Fatalf("accepted a stale plan: %v", err)
		}
	})
	for _, scan := range []string{`{"state":"inconsistent"}`, `{"state":"ready","installation_id":"` + strings.Repeat("d", 32) + `"}`, `{"state":"legacy","blocked":1,"plan":"` + fingerprint("plan") + `"}`} {
		t.Setenv("SCAN", scan)
		input := strings.NewReader("y\n")
		if err := a.GuideDiagnosisUpgrade(input); err == nil || input.Len() != 2 {
			t.Errorf("offered migration for %s: %v", scan, err)
		}
	}
	for _, path := range []string{a.migrationPath(), filepath.Join(a.State.StateDir, "secrets"), filepath.Join(dir, "unexpected")} {
		if _, err := os.Stat(path); !os.IsNotExist(err) {
			t.Errorf("unexpected side effect %s", path)
		}
	}
	t.Setenv("PROBE", `{"state":"interrupted"}`)
	if err := a.CheckDiagnosisUpgrade(); err == nil || errors.As(err, &check) {
		t.Fatalf("interrupted installation eligible: %v", err)
	}
	a.Vars[storageModeEnv] = "legacy"
	for _, src := range []string{"file", "flag", "env", "saved"} {
		a.VarSources = map[string]string{storageModeEnv: src}
		if err := a.CheckDiagnosisUpgrade(); err == nil || errors.As(err, &check) != (src == "saved") {
			t.Errorf("unexpected result for %s override: %v", src, err)
		}
	}
}
