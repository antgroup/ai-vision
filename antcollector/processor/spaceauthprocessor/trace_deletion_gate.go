package spaceauthprocessor

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"

	"aivision/collector/pkg/ingestidentity"
)

type traceDeletionGate struct {
	endpoint string
	key      string
	client   *http.Client
}

func newTraceDeletionGate(cfg *Config) *traceDeletionGate {
	if cfg.TraceDeletionGateEndpoint == "" {
		return nil
	}
	if cfg.TraceDeletionGateRequiresEpoch && strings.TrimSpace(os.Getenv("AIVISION_TRACE_DELETION_EPOCH")) == "" {
		return nil
	}
	return &traceDeletionGate{
		endpoint: cfg.TraceDeletionGateEndpoint,
		key:      string(cfg.TraceDeletionGateKey),
		client: &http.Client{
			Timeout: time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
}

func (gate *traceDeletionGate) check(ctx context.Context, claims *ingestidentity.Claims) error {
	if gate == nil || claims == nil || claims.SpaceID == "" || claims.AgentID == "" {
		return nil
	}
	payload, err := json.Marshal(struct {
		OrgID   string `json:"org_id"`
		SpaceID string `json:"space_id"`
		AgentID string `json:"agent_id"`
	}{claims.OrgID, claims.SpaceID, claims.AgentID})
	if err != nil {
		return nil
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, gate.endpoint, bytes.NewReader(payload))
	if err != nil {
		return nil
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Signoz-Ingest-Key", gate.key)
	response, err := gate.client.Do(req)
	if err != nil {
		return nil
	}
	defer response.Body.Close()

	// Only the definitive busy result blocks admission here. Older data
	// planes may not implement the check, and errors cannot safely decide
	// whether the gate is open. The storage write still checks atomically.
	body := io.LimitReader(response.Body, 4096)
	if response.StatusCode == http.StatusConflict {
		var result struct {
			Code string `json:"code"`
		}
		if json.NewDecoder(body).Decode(&result) == nil && result.Code == "source_busy" {
			return status.Error(codes.Unavailable, "Agent trace deletion is in progress")
		}
	} else {
		_, _ = io.Copy(io.Discard, body)
	}
	return nil
}
