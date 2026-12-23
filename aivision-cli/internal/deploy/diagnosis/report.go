// Package diagnosis defines the CLI side of the offline data-backend command.
// Only bounded, structured fields may reach operator output.
package diagnosis

import (
	"encoding/json"
	"fmt"
	"regexp"
)

var (
	ID    = regexp.MustCompile("^[0-9a-f]{32}$")
	Plan  = regexp.MustCompile("^[0-9a-f]{64}$")
	field = regexp.MustCompile("^[a-z][a-z0-9_]{0,63}$")
)

type Report struct {
	State          string           `json:"state"`
	Code           string           `json:"code,omitempty"`
	InstallationID string           `json:"installation_id"`
	Plan           string           `json:"plan"`
	Blocked        int64            `json:"blocked"`
	RequiredBytes  int64            `json:"required_bytes"`
	Counts         map[string]int64 `json:"counts"`
	Stage          string           `json:"stage"`
	RunID          string           `json:"run_id"`
	Completed      int64            `json:"completed"`
}

func Parse(data []byte) (Report, error) {
	return parse(data, false)
}

// ParseScan accepts rollback blockers on a ready installation. The offline
// scan and a refused rollback can report these counts. Probes use Parse.
func ParseScan(data []byte) (Report, error) {
	return parse(data, true)
}

func parse(data []byte, scan bool) (Report, error) {
	var r Report
	err := fmt.Errorf("unrecognized diagnosis storage response")
	if len(data) > 65536 || json.Unmarshal(data, &r) != nil || r.Blocked < 0 || r.RequiredBytes < 0 || r.Completed < 0 ||
		(r.RunID != "" && !ID.MatchString(r.RunID)) ||
		(r.InstallationID != "" && !ID.MatchString(r.InstallationID)) ||
		(r.Plan != "" && !Plan.MatchString(r.Plan)) || (r.Stage != "" && !field.MatchString(r.Stage)) ||
		(r.Code != "" && (r.State != "inconsistent" || !field.MatchString(r.Code))) {
		return Report{}, err
	}
	for key, count := range r.Counts {
		if !field.MatchString(key) || count < 0 {
			return Report{}, err
		}
	}
	switch r.State {
	case "fresh", "legacy", "interrupted", "inconsistent":
	case "ready":
		if r.InstallationID == "" || (!scan && r.Blocked != 0) {
			return Report{}, err
		}
	default:
		return Report{}, err
	}
	return r, nil
}

func Probe() []string {
	return []string{"/app/signoz", "migrate", "diagnosis-storage", "--action", "probe"}
}
