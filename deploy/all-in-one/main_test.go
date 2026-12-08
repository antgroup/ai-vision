package main

import (
	"errors"
	"os/exec"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestTraceDeletionKeyRequiresExplicitChildEnvironment(t *testing.T) {
	const key = "SIGNOZ_TRACE_DELETION_KEY"
	t.Setenv(key, "fixture-supervisor-key")
	t.Setenv("AIVISION_TRACE_DELETION_EPOCH", "fixture-epoch")
	collectorEnv := envWith(map[string]string{"GOMEMLIMIT": "576MiB"})
	if slices.ContainsFunc(collectorEnv, func(pair string) bool {
		return strings.HasPrefix(pair, key+"=")
	}) {
		t.Fatal("a child without an explicit deletion key received one")
	}
	if !slices.Contains(collectorEnv, "AIVISION_TRACE_DELETION_EPOCH=fixture-epoch") {
		t.Fatal("the child lost its configured deletion epoch")
	}
	deletionEnv := envWith(map[string]string{key: "fixture-service-key"})
	if !slices.Contains(deletionEnv, key+"=fixture-service-key") || slices.Contains(deletionEnv, key+"=fixture-supervisor-key") {
		t.Fatal("the authorized child did not receive only its explicit deletion key")
	}
}

func TestInstallSettingsPersistAcrossRestart(t *testing.T) {
	dir := t.TempDir()
	now := time.Date(2026, 11, 13, 2, 3, 4, 0, time.UTC)
	first, err := loadSettings(dir, now)
	if err != nil {
		t.Fatal(err)
	}
	second, err := loadSettings(dir, now.Add(24*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	if first != second || first.TraceHistoryStart != "2026-11-13T00:00:00Z" || first.IngestSecret == first.SignozKey || len(first.SecretKey) < 32 {
		t.Fatalf("persistent settings did not retain distinct secrets and the initial UTC bound")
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
