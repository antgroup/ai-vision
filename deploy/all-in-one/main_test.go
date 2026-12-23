package main

import (
	"bytes"
	"errors"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestCapabilityKeysRequireExplicitChildEnvironment(t *testing.T) {
	for _, key := range []string{traceDeletionKeyEnv, diagnosisStorageKeyEnv} {
		t.Run(key, func(t *testing.T) {
			t.Setenv(key, "fixture-supervisor-key")
			t.Setenv("AIVISION_TRACE_DELETION_EPOCH", "fixture-epoch")
			collectorEnv := envWith(map[string]string{"GOMEMLIMIT": "576MiB"})
			if slices.ContainsFunc(collectorEnv, func(pair string) bool {
				return strings.HasPrefix(pair, key+"=")
			}) {
				t.Fatal("a child without an explicit capability key received one")
			}
			if !slices.Contains(collectorEnv, "AIVISION_TRACE_DELETION_EPOCH=fixture-epoch") {
				t.Fatal("the child lost its configured deletion epoch")
			}
			deletionEnv := envWith(map[string]string{key: "fixture-service-key"})
			if !slices.Contains(deletionEnv, key+"=fixture-service-key") || slices.Contains(deletionEnv, key+"=fixture-supervisor-key") {
				t.Fatal("the authorized child did not receive only its explicit capability key")
			}
		})
	}
}

func TestInstallSettingsPersistAcrossRestart(t *testing.T) {
	t.Setenv(traceHistoryStartEnv, "")
	dir := t.TempDir()
	now := time.Date(2026, 11, 14, 2, 3, 4, 0, time.FixedZone("UTC+8", 8*60*60))
	first, err := loadSettings(dir, now)
	if err != nil {
		t.Fatal(err)
	}
	second, err := loadSettings(dir, now.Add(24*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if len(first.DiagnosisStorageKey) != 64 || first.DiagnosisStorageKey == first.SignozKey {
		t.Fatal("a fresh volume needs a dedicated discovery key")
	}
	if first != second || first.TraceHistoryStart != "2026-11-13T00:00:00Z" || first.IngestSecret == first.SignozKey || len(first.SecretKey) < 32 {
		t.Fatalf("persistent settings did not retain distinct secrets and the initial UTC bound")
	}
}

func TestRejectUnmigratedVolumeBeforeWritingSettings(t *testing.T) {
	dir := t.TempDir()
	now := time.Now()
	t.Setenv(traceHistoryStartEnv, "")
	s := readInstallSettings(t, dir, now)
	s.DiagnosisStorageKey = ""
	path := filepath.Join(dir, "settings.json")
	if err := writeSettings(path, s); err != nil {
		t.Fatal(err)
	}
	before, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	t.Setenv(diagnosisStorageKeyEnv, "supervisor-override")
	if _, err := loadSettings(dir, now); err == nil || !strings.Contains(err.Error(), "migration") {
		t.Fatal("a pre-migration installation must not start")
	}
	after, err := os.ReadFile(path)
	if err != nil || !bytes.Equal(before, after) {
		t.Fatal("unexpected change to installation settings")
	}
}

func TestRefuseFreshCredentialsForRetainedData(t *testing.T) {
	t.Setenv(traceHistoryStartEnv, "")
	for _, store := range []string{"seekdb", "signoz"} {
		dir := t.TempDir()
		if err := os.Mkdir(filepath.Join(dir, store), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, store, "existing"), []byte("retained"), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := loadSettings(dir, time.Now()); err == nil {
			t.Fatalf("missing settings accepted for retained %s", store)
		}
		if _, err := os.Stat(filepath.Join(dir, "settings.json")); !errors.Is(err, os.ErrNotExist) {
			t.Fatal("generated credentials for a prior installation")
		}
	}
}

func TestFreshHistoryStartOverridePersists(t *testing.T) {
	dir := t.TempDir()
	now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
	t.Setenv(traceHistoryStartEnv, "2026-10-01T12:30:00.250+00:00")
	first := readInstallSettings(t, dir, now)
	if first.TraceHistoryStart != "2026-10-01T12:30:00.25Z" {
		t.Fatalf("fresh override persisted as %q", first.TraceHistoryStart)
	}
	t.Setenv(traceHistoryStartEnv, "")
	if readInstallSettings(t, dir, now.Add(time.Hour)) != first {
		t.Fatal("restart lost the history override or changed a secret")
	}
}

func TestFreshHistoryStartOverrideEpochBound(t *testing.T) {
	dir := t.TempDir()
	now := time.Date(1970, 6, 1, 2, 3, 4, 0, time.UTC)
	const epoch = "1970-01-01T00:00:00Z"
	t.Setenv(traceHistoryStartEnv, "1969-12-31T23:59:59.999999999Z")
	if _, err := loadSettings(dir, now); err == nil || !strings.Contains(err.Error(), epoch) {
		t.Fatalf("got %v, want an error naming the lower bound %s", err, epoch)
	}
	if _, err := os.Stat(filepath.Join(dir, "settings.json")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("settings.json must be absent after rejection, stat returned %v", err)
	}
	t.Setenv(traceHistoryStartEnv, epoch)
	first := readInstallSettings(t, dir, now)
	if first.TraceHistoryStart != epoch {
		t.Fatalf("history start = %q, want %q", first.TraceHistoryStart, epoch)
	}
	t.Setenv(traceHistoryStartEnv, "")
	if readInstallSettings(t, dir, now.Add(time.Hour)) != first {
		t.Fatal("restart lost the Unix epoch history start or changed a secret")
	}
}

func TestHistoryStartRestartBeyondWindowCapacity(t *testing.T) {
	t.Setenv("AIVISION_TELEMETRY_IMPORT_ENABLED", "false")
	for _, key := range []string{traceFutureSkewEnv, traceMaxWindowsEnv} {
		t.Setenv(key, "")
		if err := os.Unsetenv(key); err != nil {
			t.Fatal(err)
		}
	}

	now := time.Date(2026, 12, 7, 0, 0, 0, int(time.Millisecond), time.UTC)
	const window = 31 * 24 * time.Hour
	origin := now.Add(300*time.Second - 120*window).Format(time.RFC3339Nano)
	t.Setenv(traceHistoryStartEnv, origin)
	dir := t.TempDir()
	initial := readInstallSettings(t, dir, now)
	if initial.TraceHistoryStart != origin {
		t.Fatalf("history start = %q, want %q", initial.TraceHistoryStart, origin)
	}
	path := filepath.Join(dir, "settings.json")
	before, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	rawBefore, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}

	for _, elapsed := range []time.Duration{time.Millisecond, 24 * time.Hour} {
		for _, restart := range []struct {
			name         string
			omitOverride bool
		}{
			{name: "same override"},
			{name: "omitted override", omitOverride: true},
		} {
			t.Run(elapsed.String()+"/"+restart.name, func(t *testing.T) {
				if restart.omitOverride {
					t.Setenv(traceHistoryStartEnv, "")
					if err := os.Unsetenv(traceHistoryStartEnv); err != nil {
						t.Fatal(err)
					}
				}
				if readInstallSettings(t, dir, now.Add(elapsed)) != initial {
					t.Fatal("restart changed the history start or a secret")
				}
				after, err := os.Stat(path)
				if err != nil {
					t.Fatal(err)
				}
				rawAfter, err := os.ReadFile(path)
				if err != nil {
					t.Fatal(err)
				}
				if !os.SameFile(before, after) || !before.ModTime().Equal(after.ModTime()) || !bytes.Equal(rawBefore, rawAfter) {
					t.Fatal("restart modified settings.json")
				}
			})
		}
	}
}

func TestHistoryStartWindowCapacity(t *testing.T) {
	now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
	const epoch = "1970-01-01T00:00:00Z"
	const window = 31 * 24 * time.Hour
	defaultBoundary := now.Add(300*time.Second - 120*window)
	customBoundary := now.Add(-window)

	// Restore external configuration when the test finishes, while exercising
	// the supervisor's defaults with both environment variables unset.
	for _, key := range []string{traceFutureSkewEnv, traceMaxWindowsEnv} {
		t.Setenv(key, "")
		if err := os.Unsetenv(key); err != nil {
			t.Fatal(err)
		}
	}

	for _, tc := range []struct {
		name              string
		origin            string
		overrides         map[string]string
		wantError         string
		wantExistingError string
	}{
		{name: "exact default limit", origin: defaultBoundary.Format(time.RFC3339Nano)},
		{
			name: "one millisecond over default limit", origin: defaultBoundary.Add(-time.Millisecond).Format(time.RFC3339Nano),
			wantError: "requires 121 native 31-day windows, exceeding AIVISION_NATIVE_TRACE_MAX_WINDOWS=120",
		},
		{
			name: "epoch over default limit", origin: epoch,
			wantError: "requires 671 native 31-day windows, exceeding AIVISION_NATIVE_TRACE_MAX_WINDOWS=120",
		},
		{
			name: "custom higher limit allows epoch", origin: epoch,
			overrides: map[string]string{traceMaxWindowsEnv: "700"},
		},
		{
			name: "zero skew at custom limit", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "0", traceMaxWindowsEnv: "1"},
		},
		{
			name: "one second of skew adds a window", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "1", traceMaxWindowsEnv: "1"},
			wantError: "requires 2 native 31-day windows, exceeding AIVISION_NATIVE_TRACE_MAX_WINDOWS=1",
		},
		{
			name: "maximum valid skew", origin: now.Add(24*time.Hour - window).Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "86400", traceMaxWindowsEnv: "1"},
		},
		{
			name:              "zero skew empty range",
			origin:            now.Format(time.RFC3339Nano),
			overrides:         map[string]string{traceFutureSkewEnv: "0"},
			wantError:         "must be earlier than the end",
			wantExistingError: "later than the persisted history start",
		},
		{
			name: "negative skew", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "-1"}, wantError: traceFutureSkewEnv + " must be an integer",
		},
		{
			name: "excessive skew", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "86401"}, wantError: traceFutureSkewEnv + " must be an integer",
		},
		{
			name: "fractional skew", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceFutureSkewEnv: "0.5"}, wantError: traceFutureSkewEnv + " must be an integer",
		},
		{
			name: "zero maximum", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceMaxWindowsEnv: "0"}, wantError: traceMaxWindowsEnv + " must be a positive integer",
		},
		{
			name: "invalid maximum", origin: customBoundary.Format(time.RFC3339Nano),
			overrides: map[string]string{traceMaxWindowsEnv: ""}, wantError: traceMaxWindowsEnv + " must be a positive integer",
		},
	} {
		for _, install := range []string{"fresh", "existing"} {
			t.Run(tc.name+"/"+install, func(t *testing.T) {
				t.Setenv(traceHistoryStartEnv, "")
				dir := t.TempDir()
				path := filepath.Join(dir, "settings.json")
				var before os.FileInfo
				var rawBefore []byte
				var initial settings
				if install == "existing" {
					initial = readInstallSettings(t, dir, now)
					var err error
					before, err = os.Stat(path)
					if err != nil {
						t.Fatal(err)
					}
					rawBefore, err = os.ReadFile(path)
					if err != nil {
						t.Fatal(err)
					}
				}
				t.Setenv(traceHistoryStartEnv, tc.origin)
				for key, value := range tc.overrides {
					t.Setenv(key, value)
				}

				wantError := tc.wantError
				if install == "existing" && tc.wantExistingError != "" {
					wantError = tc.wantExistingError
				}
				got, err := loadSettings(dir, now)
				if wantError == "" {
					if err != nil || got.TraceHistoryStart != tc.origin {
						t.Fatalf("history start = %q, err = %v, want %q", got.TraceHistoryStart, err, tc.origin)
					}
					if before != nil {
						initial.TraceHistoryStart = tc.origin
						if got != initial {
							t.Fatal("changing the history start changed a secret")
						}
					}
					t.Setenv(traceHistoryStartEnv, "")
					if readInstallSettings(t, dir, now) != got {
						t.Fatal("restart lost the history start or changed a secret")
					}
					return
				}
				if err == nil || !strings.Contains(err.Error(), wantError) {
					t.Fatalf("got %v, want an error containing %q", err, wantError)
				}
				after, err := os.Stat(path)
				if before == nil {
					if !errors.Is(err, os.ErrNotExist) {
						t.Fatalf("settings.json must be absent after rejection, stat returned %v", err)
					}
					return
				}
				if err != nil {
					t.Fatal(err)
				}
				rawAfter, err := os.ReadFile(path)
				if err != nil {
					t.Fatal(err)
				}
				if !os.SameFile(before, after) || !before.ModTime().Equal(after.ModTime()) || !bytes.Equal(rawBefore, rawAfter) {
					t.Fatal("existing settings file was modified")
				}
			})
		}
	}
}

func TestFreshDefaultHistoryStartWithInvalidWindowSettings(t *testing.T) {
	dir := t.TempDir()
	now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
	t.Setenv(traceHistoryStartEnv, "")
	t.Setenv(traceFutureSkewEnv, "300")
	t.Setenv(traceMaxWindowsEnv, "0")
	if _, err := loadSettings(dir, now); err == nil || !strings.Contains(err.Error(), traceMaxWindowsEnv) {
		t.Fatalf("got %v, want an invalid %s error", err, traceMaxWindowsEnv)
	}
	if _, err := os.Stat(filepath.Join(dir, "settings.json")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("settings.json must be absent after rejection, stat returned %v", err)
	}
}

func TestHistoryStartMovesEarlierWithSecretsPreserved(t *testing.T) {
	dir := t.TempDir()
	now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
	t.Setenv(traceHistoryStartEnv, "")
	want := readInstallSettings(t, dir, now)
	want.TraceHistoryStart = "2026-10-01T00:00:00Z"
	t.Setenv(traceHistoryStartEnv, want.TraceHistoryStart)
	restart := now.Add(24 * time.Hour)
	if readInstallSettings(t, dir, restart) != want {
		t.Fatal("backdating failed or changed a secret")
	}
	t.Setenv(traceHistoryStartEnv, "")
	if readInstallSettings(t, dir, restart.Add(24*time.Hour)) != want {
		t.Fatal("restart lost the earlier history start or changed a secret")
	}
}

func TestHistoryStartOverrideLeavesExistingFileUntouched(t *testing.T) {
	for _, test := range []struct {
		name, override, wantError string
	}{
		{name: "equal", override: "2026-11-13T00:00:00.000+00:00"},
		{name: "later", override: "2026-11-13T00:00:00.001Z", wantError: "later than the persisted history start"},
		{name: "future", override: "2026-11-14T00:00:00Z", wantError: "must not be in the future"},
		{name: "before epoch", override: "1969-12-31T23:59:59Z", wantError: "1970-01-01T00:00:00Z"},
		{name: "invalid date", override: "2026-02-30T00:00:00Z", wantError: "UTC RFC3339 timestamp"},
		{name: "invalid format", override: "2026-10-01T0:00:00,5Z", wantError: "UTC RFC3339 timestamp"},
		{name: "non-UTC offset", override: "2026-10-01T01:00:00+01:00", wantError: "UTC RFC3339 timestamp"},
	} {
		t.Run(test.name, func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "settings.json")
			now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
			t.Setenv(traceHistoryStartEnv, "")
			want := readInstallSettings(t, dir, now)
			before, err := os.Stat(path)
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv(traceHistoryStartEnv, test.override)
			got, err := loadSettings(dir, now)
			if test.wantError == "" {
				if err != nil || got != want {
					t.Fatal("equal history origin failed or changed settings")
				}
			} else if err == nil || !strings.Contains(err.Error(), test.wantError) {
				t.Fatalf("got %v, want an error containing %q", err, test.wantError)
			}
			after, err := os.Stat(path)
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv(traceHistoryStartEnv, "")
			if !os.SameFile(before, after) || !before.ModTime().Equal(after.ModTime()) ||
				readInstallSettings(t, dir, now) != want {
				t.Fatal("existing settings file was modified")
			}
		})
	}
}

func readInstallSettings(t *testing.T, dir string, now time.Time) settings {
	t.Helper()
	state, err := loadSettings(dir, now)
	if err != nil {
		t.Fatal(err)
	}
	return state
}

func TestTelemetryImportEnvDefaultsAndOverrides(t *testing.T) {
	defaults := map[string]string{
		"AIVISION_TELEMETRY_IMPORT_ENABLED":              "false",
		"AIVISION_TELEMETRY_IMPORT_WORKER_MODE":          "embedded",
		"AIVISION_TELEMETRY_IMPORT_MAX_RUNNING":          "1",
		"AIVISION_TELEMETRY_IMPORT_WAKE_FILE":            "",
		"AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS":        "",
		"AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS":     "1",
		"AIVISION_TELEMETRY_IMPORT_MAX_WINDOW_DAYS":      "30",
		"AIVISION_TELEMETRY_IMPORT_MAX_TRACES":           "100000",
		"AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS": "2.0",
	}
	for key := range defaults {
		t.Setenv(key, "")
	}
	if got := telemetryImportEnv(); !maps.Equal(got, defaults) {
		t.Fatalf("defaults = %v, want %v", got, defaults)
	}

	overrides := map[string]string{
		"AIVISION_TELEMETRY_IMPORT_ENABLED":              "true",
		"AIVISION_TELEMETRY_IMPORT_WORKER_MODE":          "external",
		"AIVISION_TELEMETRY_IMPORT_MAX_RUNNING":          "2",
		"AIVISION_TELEMETRY_IMPORT_WAKE_FILE":            "/data/import.wake",
		"AIVISION_TELEMETRY_IMPORT_ALLOWED_HOSTS":        "langfuse.example.test",
		"AIVISION_TELEMETRY_IMPORT_MAX_WINDOW_DAYS":      "14",
		"AIVISION_TELEMETRY_IMPORT_MAX_TRACES":           "30000",
		"AIVISION_TELEMETRY_IMPORT_WRITE_RATE_LIMIT_RPS": "1.5",
	}
	for key, value := range overrides {
		t.Setenv(key, value)
	}
	t.Setenv("AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS", "2")
	overrides["AIVISION_TELEMETRY_IMPORT_BACKEND_REPLICAS"] = "1"
	if got := telemetryImportEnv(); !maps.Equal(got, overrides) {
		t.Fatalf("overrides = %v, want %v", got, overrides)
	}
}

func TestStopReportsSeekdbOwnerExit(t *testing.T) {
	for _, tc := range []struct {
		name string
		code string
		want int
	}{
		{name: "clean", code: "0", want: 0},
		{name: "failed", code: "42", want: 42},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var s stack
			owner, err := s.start("seekdb", t.TempDir(), nil, "sh", "-c", `exit "$1"`, "seekdb-test", tc.code)
			if err != nil {
				t.Fatal(err)
			}
			<-owner.done
			err = s.stop()
			if tc.want == 0 {
				if err != nil {
					t.Fatalf("clean shutdown returned %v", err)
				}
				return
			}
			var exit *exec.ExitError
			if !errors.As(err, &exit) || exit.ExitCode() != tc.want {
				t.Fatalf("shutdown returned %v, want seekdb exit %d", err, tc.want)
			}
		})
	}
}
