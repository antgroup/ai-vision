package state

import (
	"os"
	"path/filepath"
	"testing"
)

func TestDriverLockDarwinVolumeCaseRules(t *testing.T) {
	for _, scenario := range []struct {
		name, variable string
		insensitive    bool
	}{
		{"insensitive", "AIV_TEST_CASE_INSENSITIVE_DIR", true},
		{"sensitive", "AIV_TEST_CASE_SENSITIVE_DIR", false},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			base := os.Getenv(scenario.variable)
			root, err := os.MkdirTemp(base, "aiv-case-")
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { _ = os.RemoveAll(root) })
			probe := filepath.Join(root, "CaseProbe")
			if err := os.Mkdir(probe, 0700); err != nil {
				t.Fatal(err)
			}
			_, err = os.Stat(filepath.Join(root, "caseprobe"))
			if err != nil && !os.IsNotExist(err) {
				t.Fatal(err)
			}
			if (err == nil) != scenario.insensitive {
				if base != "" {
					t.Fatalf("%s does not select a %s volume", scenario.variable, scenario.name)
				}
				t.Skipf("default temporary volume is not case-%s; set %s", scenario.name, scenario.variable)
			}
			upper, lower := filepath.Join(root, "NewState"), filepath.Join(root, "newstate")
			verify := func() {
				t.Helper()
				first, err := driverLockName(upper)
				if err != nil {
					t.Fatal(err)
				}
				second, err := driverLockName(lower)
				if err != nil {
					t.Fatal(err)
				}
				if (first == second) != scenario.insensitive {
					t.Fatalf("unexpected lock identity on %s volume: %s vs %s", scenario.name, first, second)
				}
			}
			verify()
			if err := os.Mkdir(upper, 0700); err != nil {
				t.Fatal(err)
			}
			if scenario.insensitive {
				spelling, err := deploymentEntrySpelling(root, filepath.Base(lower))
				if err != nil || spelling != filepath.Base(upper) {
					t.Fatalf("expected on-disk spelling %q, got %q: %v", filepath.Base(upper), spelling, err)
				}
			} else if err := os.Mkdir(lower, 0700); err != nil {
				t.Fatal(err)
			}
			verify()
		})
	}
}

func TestDriverOwnershipLockThroughSearchOnlyAncestor(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("requires an ordinary user without permission bypass")
	}
	ancestor := filepath.Join(t.TempDir(), "search-only")
	dir := filepath.Join(ancestor, "project", "state")
	if err := os.MkdirAll(dir, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(ancestor, 0100); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chmod(ancestor, 0700) })
	if _, err := os.ReadDir(ancestor); !os.IsPermission(err) {
		t.Fatalf("expected directory listings to be denied: %v", err)
	}
	if err := os.WriteFile(filepath.Join(dir, "can-write"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	unlock, err := AcquireDriverOwnershipLock(dir)
	if err != nil {
		t.Fatalf("could not lock writable state through a searchable ancestor: %v", err)
	}
	unlock()
}
