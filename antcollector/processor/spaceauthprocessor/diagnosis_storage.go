package spaceauthprocessor

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

var storagePrefix = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_]{0,31}$`)

// VerifyDiagnosisStorage checks the same internal endpoint for startup and
// readiness. The provider must be ready to isolate diagnosis publications.
func VerifyDiagnosisStorage(ctx context.Context) error {
	if mode := os.Getenv("AIVISION_DIAGNOSIS_STORAGE_MODE"); mode != "" && mode != "split" {
		return errors.New("spaceauth: diagnosis storage must be split")
	}
	key := os.Getenv("AIVISION_DIAGNOSIS_STORAGE_KEY")
	ingestKey := os.Getenv("SIGNOZ_INGEST_INTERNAL_KEY")
	if strings.TrimSpace(ingestKey) == "" {
		return errors.New("spaceauth: split diagnosis storage requires authenticated ingest")
	}
	if key == "" || key != strings.TrimSpace(key) || key == ingestKey ||
		key == os.Getenv("SIGNOZ_TRACE_DELETION_KEY") {
		return errors.New("spaceauth: diagnosis storage requires a dedicated capability key")
	}
	base, err := url.Parse(os.Getenv("SIGNOZ_INGEST_ENDPOINT"))
	if err != nil || (base.Scheme != "http" && base.Scheme != "https") || base.Hostname() == "" ||
		base.User != nil || base.RawQuery != "" || base.Fragment != "" || base.ForceQuery {
		return errors.New("spaceauth: invalid diagnosis storage endpoint")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, base.JoinPath("v1/diagnosis-storage").String(), nil)
	if err != nil {
		return errors.New("spaceauth: invalid diagnosis storage request")
	}
	req.Header.Set("X-AIVision-Diagnosis-Storage-Key", key)
	client := &http.Client{
		// This internal credential must never be forwarded via HTTP_PROXY.
		Transport:     &http.Transport{DisableKeepAlives: true},
		Timeout:       2 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
	resp, err := client.Do(req)
	if err != nil {
		return errors.New("spaceauth: diagnosis storage check unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("spaceauth: diagnosis storage check returned HTTP %d", resp.StatusCode)
	}

	const maxBytes = 4096
	body, err := io.ReadAll(io.LimitReader(resp.Body, maxBytes+1))
	var descriptor struct {
		InstallationID string `json:"installation_id"`
		Version        int    `json:"schema_version"`
		Mode           string `json:"mode"`
		Prefix         string `json:"prefix"`
		Business       string `json:"business_table"`
		Result         string `json:"result_table"`
	}
	if err != nil || len(body) > maxBytes || json.Unmarshal(body, &descriptor) != nil {
		return errors.New("spaceauth: invalid diagnosis storage descriptor")
	}
	expected := os.Getenv("SIGNOZ_SPANS_TABLE")
	if expected == "" {
		expected = "signoz_traces"
	}
	if descriptor.Version != 1 || !lowerHexID.MatchString(descriptor.InstallationID) ||
		descriptor.Mode != "split" || !storagePrefix.MatchString(descriptor.Prefix) ||
		descriptor.Business != descriptor.Prefix+"_traces" || descriptor.Business != expected || descriptor.Result != descriptor.Prefix+"_diagnosis_outputs" {
		return errors.New("spaceauth: incompatible diagnosis storage descriptor")
	}
	return nil
}
