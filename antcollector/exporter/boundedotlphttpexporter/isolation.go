package boundedotlphttpexporter

import (
	"context"
	"errors"
	"math"
	"net/http"
	"strconv"
	"strings"
	"time"

	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
)

func exporterRetryPolicy(set exporter.CreateSettings, cfg *otlphttpexporter.Config) (split, schedule bool, err error) {
	split, schedule, err = retryPolicy()
	if err != nil || set.ID.Name() != "signoz" {
		return false, false, err
	}
	if !schedule {
		return split, false, nil
	}
	q, r := cfg.QueueConfig, cfg.RetryConfig
	if !q.Enabled || q.StorageID != nil || q.NumConsumers < 2 || q.QueueSize < 1 {
		return false, false, errors.New("retry isolation requires an in-memory sending_queue with positive size and at least two consumers")
	}
	if !r.Enabled || r.InitialInterval <= 0 || r.MaxInterval <= 0 || r.MaxElapsedTime <= 0 ||
		r.Multiplier < 1 || math.IsNaN(r.Multiplier) || r.RandomizationFactor < 0 ||
		r.RandomizationFactor > 1 || math.IsNaN(r.RandomizationFactor) || cfg.Timeout <= 0 {
		return false, false, errors.New("retry isolation requires a positive HTTP timeout and bounded exponential retry_on_failure")
	}
	return split, true, nil
}

// Reuse the real OTLP HTTP client, encoding, auth and HTTP error classifier.
// Queueing and retry are owned by the scheduler only. The factory may be
// given the same config for other signals, including metrics.
func singleAttempt(set exporter.CreateSettings, cfg *otlphttpexporter.Config) (exporter.CreateSettings, *otlphttpexporter.Config) {
	attempt := *cfg
	attempt.QueueConfig.Enabled = false
	attempt.RetryConfig.Enabled = false
	attempt.CustomRoundTripper = func(rt http.RoundTripper) (http.RoundTripper, error) {
		if wrap := cfg.CustomRoundTripper; wrap != nil {
			var err error
			if rt, err = wrap(rt); err != nil {
				return nil, err
			}
		}
		return retryAfterTransport{rt}, nil
	}
	if set.Logger != nil {
		set.Logger = set.Logger.WithOptions(zap.WrapCore(func(core zapcore.Core) zapcore.Core {
			return attemptLog{core}
		}))
	}
	return set, &attempt
}

// exporterhelper assumes that a synchronous sender error means a final
// rejection. Only the scheduler knows when a queued envelope actually fails.
type attemptLog struct{ zapcore.Core }

func (l attemptLog) Check(e zapcore.Entry, checked *zapcore.CheckedEntry) *zapcore.CheckedEntry {
	if strings.HasPrefix(e.Message, "Exporting failed. Rejecting data.") {
		return checked
	}
	return l.Core.Check(e, checked)
}

type retryAfterTransport struct{ http.RoundTripper }
type retryAfterKey struct{}

// The helper's throttle delay is private. Collect the header on this exact
// attempt instead of parsing error strings or sharing delays across Traces.
func (t retryAfterTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	f, _ := r.Context().Value(feedbackKey{}).(*feedback)
	var start time.Time
	if f != nil {
		r = r.Clone(r.Context())
		r.Header.Set("X-Signoz-W1-Feedback", "1")
		start = time.Now()
	}
	res, err := t.RoundTripper.RoundTrip(r)
	if f != nil {
		f.observe(res, time.Since(start))
	}
	if res != nil && (res.StatusCode == http.StatusServiceUnavailable || res.StatusCode == http.StatusTooManyRequests) {
		if until, ok := r.Context().Value(retryAfterKey{}).(*time.Time); ok {
			*until = retryAfter(res.Header.Get("Retry-After"), time.Now())
		}
	}
	return res, err
}

func retryAfter(value string, now time.Time) time.Time {
	value = strings.TrimSpace(value)
	if value != "" && strings.Trim(value, "0123456789") == "" {
		seconds, err := strconv.ParseUint(value, 10, 64)
		if err != nil || seconds > math.MaxInt64/uint64(time.Second) {
			return now.Add(math.MaxInt64)
		}
		return now.Add(time.Duration(seconds) * time.Second)
	}
	t, _ := http.ParseTime(value)
	return t
}

type traceQueue struct{ *retryQueue }
type logQueue struct{ *retryQueue }

func scheduledTraces(set exporter.CreateSettings, cfg *otlphttpexporter.Config, next exporter.Traces, w1, window bool) exporter.Traces {
	q := newRetryQueue(set, cfg, "traces", next, func(ctx context.Context, raw []byte) error {
		td, err := (&ptrace.ProtoUnmarshaler{}).UnmarshalTraces(raw)
		if err != nil {
			return consumererror.NewPermanent(err)
		}
		return next.ConsumeTraces(ctx, td)
	})
	if w1 {
		// The native W1 receiver has two HTTP admission slots. Both direct
		// and queued attempts share them, with at most one in-flight retry.
		q.consumers = min(q.consumers, 2)
		if window {
			q.window = &sendWindow{limit: 2, ceiling: min(cfg.QueueConfig.NumConsumers, 4)}
		}
	}
	return traceQueue{q}
}

func scheduledLogs(set exporter.CreateSettings, cfg *otlphttpexporter.Config, next exporter.Logs) exporter.Logs {
	return logQueue{newRetryQueue(set, cfg, "logs", next, func(ctx context.Context, raw []byte) error {
		ld, err := (&plog.ProtoUnmarshaler{}).UnmarshalLogs(raw)
		if err != nil {
			return consumererror.NewPermanent(err)
		}
		return next.ConsumeLogs(ctx, ld)
	})}
}

func (*retryQueue) Capabilities() consumer.Capabilities {
	return consumer.Capabilities{MutatesData: false}
}

func (q traceQueue) ConsumeTraces(ctx context.Context, td ptrace.Traces) error {
	m := &ptrace.ProtoMarshaler{}
	return q.offer(ctx, td.SpanCount(), m.TracesSize(td), func() ([]byte, error) { return m.MarshalTraces(td) })
}

func (q logQueue) ConsumeLogs(ctx context.Context, ld plog.Logs) error {
	m := &plog.ProtoMarshaler{}
	return q.offer(ctx, ld.LogRecordCount(), m.LogsSize(ld), func() ([]byte, error) { return m.MarshalLogs(ld) })
}

// HasRetryQueue reports whether this exact downstream consumer is the
// authenticated exporter with a bounded, asynchronous retry scheduler.
func HasRetryQueue(next any) bool {
	switch e := next.(type) {
	case *tracesExporter:
		_, ok := e.Traces.(traceQueue)
		return ok
	case *logsExporter:
		_, ok := e.Logs.(logQueue)
		return ok
	}
	return false
}
