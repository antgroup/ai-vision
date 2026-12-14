package query

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"time"
)

// Preparation is asynchronous, but an interactive CLI command must terminate.
// The overall deadline also bounds slow individual HTTP attempts.
type tracePreparationRetryPolicy struct {
	attempts int
	delay    time.Duration
	timeout  time.Duration
}

var defaultTracePreparationRetry = tracePreparationRetryPolicy{
	attempts: 61, delay: 2 * time.Second, timeout: 2 * time.Minute,
}

// APIError retains the business code and bounded response data without changing
// existing authentication/error messages. Only 3039 can trigger list retries.
type APIError struct {
	Status int
	Code   int
	Data   json.RawMessage
	cause  error
}

func (e *APIError) Error() string { return e.cause.Error() }
func (e *APIError) Unwrap() error { return e.cause }

type preparedWindow struct {
	From    *int64 `json:"from"`
	To      *int64 `json:"to"`
	QueryID string `json:"query_id"`
}

func (p preparedWindow) valid() bool {
	return p.From != nil && p.To != nil && *p.From >= 0 && *p.To > *p.From
}

// Mutate the caller's request map intentionally: pagination and export detail
// reads must keep the same server-frozen window after preparation succeeds.
func (c *Client) postTraceList(ctx context.Context, fullURL string, body map[string]any, policy tracePreparationRetryPolicy) (json.RawMessage, error) {
	ctx, cancel := context.WithTimeout(ctx, policy.timeout)
	defer cancel()
	var frozen preparedWindow
	encoded, _ := json.Marshal(map[string]any{"from": body["from"], "to": body["to"]})
	_ = json.Unmarshal(encoded, &frozen)
	var last error
	for attempt := 0; attempt < policy.attempts; attempt++ {
		data, err := c.do(ctx, http.MethodPost, fullURL, body)
		if err == nil {
			return data, nil
		}
		if ctx.Err() != nil && last != nil {
			if errors.Is(ctx.Err(), context.Canceled) {
				return nil, ctx.Err()
			}
			return nil, preparationPendingError(frozen, last)
		}
		var response *APIError
		if !errors.As(err, &response) || response.Code != 3039 || (response.Status != http.StatusServiceUnavailable && response.Status != http.StatusOK) {
			return nil, err
		}
		last = err
		var receipt preparedWindow
		if json.Unmarshal(response.Data, &receipt) != nil || !receipt.valid() {
			return nil, fmt.Errorf("Trace preparation response has invalid frozen time bounds: %w", err)
		}
		if frozen.valid() && (*receipt.From != *frozen.From || *receipt.To != *frozen.To) {
			return nil, fmt.Errorf("Trace preparation response changed the frozen time bounds: %w", err)
		}
		if len(receipt.QueryID) != 64 {
			receipt.QueryID = ""
		} else if _, err := hex.DecodeString(receipt.QueryID); err != nil {
			receipt.QueryID = ""
		}
		frozen = receipt
		body["from"], body["to"] = *receipt.From, *receipt.To
		if attempt+1 == policy.attempts {
			break
		}
		timer := time.NewTimer(policy.delay)
		select {
		case <-ctx.Done():
			timer.Stop()
			if errors.Is(ctx.Err(), context.Canceled) {
				return nil, ctx.Err()
			}
			return nil, preparationPendingError(frozen, last)
		case <-timer.C:
		}
	}
	return nil, preparationPendingError(frozen, last)
}
func preparationPendingError(window preparedWindow, last error) error {
	if !window.valid() {
		return last
	}
	diagnostic := ""
	if window.QueryID != "" {
		diagnostic = " (query " + window.QueryID + ")"
	}
	return fmt.Errorf("Trace summaries are still being prepared%s; retry with --param from=%d --param to=%d: %w", diagnostic, *window.From, *window.To, last)
}
