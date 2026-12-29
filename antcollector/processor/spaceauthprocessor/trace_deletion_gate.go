package spaceauthprocessor

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"io"
	"iter"
	"net/http"
	"os"
	"strings"
	"time"

	"go.opentelemetry.io/collector/pdata/pcommon"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"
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

// Stream native OTLP IDs only. Resource and record attributes are not trusted
// for either the trace identifier or the authenticated tenant partition.
func spanTraceIDs(td ptrace.Traces) iter.Seq[pcommon.TraceID] {
	return func(yield func(pcommon.TraceID) bool) {
		resources := td.ResourceSpans()
		for i := 0; i < resources.Len(); i++ {
			scopes := resources.At(i).ScopeSpans()
			for j := 0; j < scopes.Len(); j++ {
				spans := scopes.At(j).Spans()
				for k := 0; k < spans.Len(); k++ {
					if !yield(spans.At(k).TraceID()) {
						return
					}
				}
			}
		}
	}
}

func logTraceIDs(ld plog.Logs) iter.Seq[pcommon.TraceID] {
	return func(yield func(pcommon.TraceID) bool) {
		resources := ld.ResourceLogs()
		for i := 0; i < resources.Len(); i++ {
			scopes := resources.At(i).ScopeLogs()
			for j := 0; j < scopes.Len(); j++ {
				records := scopes.At(j).LogRecords()
				for k := 0; k < records.Len(); k++ {
					if !yield(records.At(k).TraceID()) {
						return
					}
				}
			}
		}
	}
}

const maxGateTraceIDs = 1000

func (gate *traceDeletionGate) check(ctx context.Context, claims *ingestidentity.Claims, source iter.Seq[pcommon.TraceID]) error {
	if gate == nil || claims == nil || claims.SpaceID == "" || claims.AgentID == "" {
		return nil
	}
	// Share one probe deadline across all chunks. An open or inconclusive
	// chunk leaves the whole request to the writer's atomic per-Trace check.
	ctx, cancel := context.WithTimeout(ctx, time.Second)
	defer cancel()
	seen := make(map[pcommon.TraceID]struct{})
	var ids []string
	unknown := false
	for id := range source {
		if id.IsEmpty() {
			unknown = true
			continue
		}
		if _, ok := seen[id]; ok {
			continue
		}
		if len(ids) == maxGateTraceIDs {
			if !gate.busy(ctx, claims, ids) {
				return nil
			}
			ids = ids[:0]
			clear(seen)
		}
		seen[id] = struct{}{}
		ids = append(ids, hex.EncodeToString(id[:]))
	}
	if len(ids) > 0 && !gate.busy(ctx, claims, ids) {
		return nil
	}
	// Empty batches and uncorrelated records retain the Agent-wide probe.
	// An unrelated known Trace must not be rejected alongside such records.
	if (len(ids) == 0 || unknown) && !gate.busy(ctx, claims, nil) {
		return nil
	}
	return status.Error(codes.Unavailable, "Agent trace deletion is in progress")
}

func (gate *traceDeletionGate) busy(ctx context.Context, claims *ingestidentity.Claims, ids []string) bool {
	payload, err := json.Marshal(struct {
		OrgID    string   `json:"org_id"`
		SpaceID  string   `json:"space_id"`
		AgentID  string   `json:"agent_id"`
		TraceIDs []string `json:"trace_ids,omitempty"`
	}{claims.OrgID, claims.SpaceID, claims.AgentID, ids})
	if err != nil {
		return false
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, gate.endpoint, bytes.NewReader(payload))
	if err != nil {
		return false
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Signoz-Ingest-Key", gate.key)
	response, err := gate.client.Do(req)
	if err != nil {
		return false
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
			return true
		}
	} else {
		_, _ = io.Copy(io.Discard, body)
	}
	return false
}
