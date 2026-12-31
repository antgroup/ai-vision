//go:build !windows

package upgrade

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"reflect"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
)

func versionEndpoint(base, port string) (string, error) {
	if base == "" {
		base = "http://127.0.0.1:" + port
	}
	u, err := url.Parse(base)
	if err != nil || u.Hostname() == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" ||
		(u.Scheme != "https" && u.Scheme != "http") || strings.Trim(u.Path, "/") != "" {
		return "", errors.New("--base-url must be an HTTP or HTTPS origin without credentials")
	}
	return u.JoinPath("/api/v1/version").String(), nil
}

func verifyVersion(ctx context.Context, endpoint string, want *releasekit.Manifest) error {
	client := http.Client{Timeout: 15 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return errors.New("invalid version endpoint")
	}
	resp, err := client.Do(req)
	if err != nil {
		return errors.New("could not reach /api/v1/version")
	}
	defer resp.Body.Close()
	var report struct {
		Code *int `json:"code"`
		Data struct {
			Scope    string `json:"scope"`
			Expected struct {
				releasekit.Identity
				Components map[string]releasekit.Build `json:"components"`
			} `json:"expected"`
			Backend releasekit.Build `json:"backend"`
		} `json:"data"`
	}
	const limit = 1 << 20
	raw, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil || resp.StatusCode != http.StatusOK || len(raw) > limit || json.Unmarshal(raw, &report) != nil ||
		report.Code == nil || *report.Code != 0 || report.Data.Scope != "responding_instance" {
		return errors.New("invalid /api/v1/version response")
	}
	actual := report.Data.Expected
	if actual.Identity != want.Identity || !reflect.DeepEqual(report.Data.Backend, want.Builds["aivision-be"]) {
		return fmt.Errorf("responding backend or installed release differs from %s", want.Tag)
	}
	for _, name := range []string{"aivision-be", "aivision-fe"} {
		if !reflect.DeepEqual(actual.Components[name], want.Builds[name]) {
			return fmt.Errorf("installed %s build differs from %s", name, want.Tag)
		}
	}
	return nil
}
