// Package boundedotlphttpexporter isolates authenticated scopes and bounds
// Trace requests after gateway batching.
package boundedotlphttpexporter

import (
	"context"
	"errors"
	"fmt"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/collector/pdata/plog"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.opentelemetry.io/collector/pdata/ptrace/ptraceotlp"
	"go.uber.org/zap"
)

const maxTraceRequestBytes = 60 * 1024 * 1024

// NewFactory keeps the standard OTLP HTTP configuration and lifecycle.
// Splitting after processors and before queue admission prevents count-based
// batching from exceeding SigNoz's 64 MiB request admission limit.
func NewFactory() exporter.Factory {
	base := otlphttpexporter.NewFactory()
	return exporter.NewFactory(base.Type(), base.CreateDefaultConfig,
		exporter.WithTraces(func(ctx context.Context, set exporter.CreateSettings, cfg component.Config) (exporter.Traces, error) {
			isolated, err := TraceWriteIsolationEnabled()
			if err != nil {
				return nil, err
			}
			config := cfg.(*otlphttpexporter.Config)
			limit := maxTraceRequestBytes
			if isolated {
				if config.Encoding != otlphttpexporter.EncodingProto || config.Compression.IsCompressed() {
					return nil, errors.New("Trace write isolation requires uncompressed protobuf export")
				}
				limit = w1MaxBytes
			}
			split, schedule, err := exporterRetryPolicy(set, config)
			if err != nil {
				return nil, err
			}
			var window bool
			if set.ID.Name() == "signoz" {
				window, err = windowEnabled(isolated, schedule)
				if err != nil {
					return nil, err
				}
			}
			settings, configForSend := set, cfg
			if schedule {
				settings, configForSend = singleAttempt(set, config)
			}
			next, err := base.CreateTracesExporter(ctx, settings, configForSend)
			if err != nil {
				return nil, err
			}
			if schedule {
				next = scheduledTraces(set, config, next, isolated, window)
			}
			return &tracesExporter{Traces: next, encoding: config.Encoding, maxBytes: limit, logger: set.Logger, retryByTrace: split, isolated: isolated}, nil
		}, base.TracesExporterStability()),
		exporter.WithLogs(func(ctx context.Context, set exporter.CreateSettings, cfg component.Config) (exporter.Logs, error) {
			config := cfg.(*otlphttpexporter.Config)
			split, schedule, err := exporterRetryPolicy(set, config)
			if err != nil {
				return nil, err
			}
			settings, configForSend := set, cfg
			if schedule {
				settings, configForSend = singleAttempt(set, config)
			}
			next, err := base.CreateLogsExporter(ctx, settings, configForSend)
			if err != nil {
				return nil, err
			}
			if schedule {
				next = scheduledLogs(set, config, next)
			}
			return &logsExporter{Logs: next, logger: set.Logger, retryByTrace: split}, nil
		}, base.LogsExporterStability()),
		exporter.WithMetrics(base.CreateMetricsExporter, base.MetricsExporterStability()),
	)
}

type tracesExporter struct {
	exporter.Traces
	retryByTrace bool
	encoding     otlphttpexporter.EncodingType
	maxBytes     int
	logger       *zap.Logger
	isolated     bool
}

func requestSize(td ptrace.Traces, encoding otlphttpexporter.EncodingType) (int, error) {
	if encoding == otlphttpexporter.EncodingProto {
		return (&ptrace.ProtoMarshaler{}).TracesSize(td), nil
	}
	data, err := ptraceotlp.NewExportRequestFromTraces(td).MarshalJSON()
	return len(data), err
}

func (e *tracesExporter) ConsumeTraces(ctx context.Context, td ptrace.Traces) error {
	retryable, rejected := ptrace.NewTraces(), ptrace.NewTraces()
	var retryErrors, permanentErrors []error
	localRejects := 0
	var send func(ptrace.Traces)
	send = func(part ptrace.Traces) {
		if e.isolated && !fitsW1(part, e.maxBytes) {
			left, right, dropped := splitW1(part, e.maxBytes)
			localRejects += dropped
			if left.SpanCount() > 0 {
				send(left)
			}
			if right.SpanCount() > 0 {
				send(right)
			}
			return
		}
		if !e.isolated {
			size, err := requestSize(part, e.encoding)
			if err == nil && size > e.maxBytes && part.SpanCount() > 1 {
				middle := part.SpanCount() / 2
				send(spanRange(part, 0, middle))
				send(spanRange(part, middle, part.SpanCount()))
				return
			}
			if err != nil || size > e.maxBytes {
				if err == nil {
					err = fmt.Errorf("trace span exceeds the %d byte request limit", e.maxBytes)
				}
				appendTraces(rejected, part)
				permanentErrors = append(permanentErrors, err)
				return
			}
		}
		err := e.Traces.ConsumeTraces(ctx, part)
		if err == nil {
			return
		}
		failed := part
		var partial consumererror.Traces
		if errors.As(err, &partial) {
			failed = partial.Data()
		}
		if consumererror.IsPermanent(err) {
			appendTraces(rejected, failed)
			permanentErrors = append(permanentErrors, err)
		} else {
			appendTraces(retryable, failed)
			retryErrors = appendRetryError(retryErrors, err)
		}
	}
	remaining := retryHeaderBudget
	for _, part := range tracesByScope(td) {
		if e.retryByTrace {
			if groups := traceRetryGroups(part, &remaining, e.logger); len(groups) > 1 {
				for _, group := range groups {
					send(traceRetryPart(part, group))
				}
				continue
			}
		}
		send(part)
	}
	if localRejects > 0 {
		// The asynchronous receiver can only report a request-wide error. Do
		// not ask a sender to replay healthy spans already accepted by the queue.
		if e.logger != nil {
			e.logger.Warn("Unpackable Trace spans rejected before queue admission", zap.Int("rejected_spans", localRejects))
		}
		if localRejects == td.SpanCount() {
			return consumererror.NewPermanent(consumererror.NewTraces(errors.New("no Trace spans fit the native export envelope"), td))
		}
	}
	if rejected.SpanCount() > 0 && e.logger != nil {
		e.logger.Warn("Trace spans permanently rejected during bounded export", zap.Int("rejected_spans", rejected.SpanCount()))
	}
	if retryable.SpanCount() > 0 {
		// A permanent cause here would also discard the recoverable subset.
		return consumererror.NewTraces(errors.Join(retryErrors...), retryable)
	}
	if rejected.SpanCount() > 0 {
		return consumererror.NewPermanent(consumererror.NewTraces(errors.Join(permanentErrors...), rejected))
	}
	return nil
}

type logsExporter struct {
	exporter.Logs
	retryByTrace bool
	logger       *zap.Logger
}

func (e *logsExporter) ConsumeLogs(ctx context.Context, ld plog.Logs) error {
	parts := logsByScope(ld)
	if len(parts) == 1 && !e.retryByTrace {
		return e.Logs.ConsumeLogs(ctx, ld)
	}
	retryable, rejected := plog.NewLogs(), plog.NewLogs()
	var retryErrors, permanentErrors []error
	send := func(part plog.Logs) {
		err := e.Logs.ConsumeLogs(ctx, part)
		if err == nil {
			return
		}
		failed := part
		var partial consumererror.Logs
		if errors.As(err, &partial) {
			failed = partial.Data()
		}
		if consumererror.IsPermanent(err) {
			appendLogs(rejected, failed)
			permanentErrors = append(permanentErrors, err)
		} else {
			appendLogs(retryable, failed)
			retryErrors = appendRetryError(retryErrors, err)
		}
	}
	remaining := retryHeaderBudget
	for _, part := range parts {
		if e.retryByTrace {
			if groups := logRetryGroups(part, &remaining, e.logger); len(groups) > 1 {
				for _, group := range groups {
					send(logRetryPart(part, group))
				}
				continue
			}
		}
		send(part)
	}
	if rejected.LogRecordCount() > 0 && e.logger != nil {
		e.logger.Warn("Log records permanently rejected during scoped export", zap.Int("rejected_records", rejected.LogRecordCount()))
	}
	if retryable.LogRecordCount() > 0 {
		return consumererror.NewLogs(errors.Join(retryErrors...), retryable)
	}
	if rejected.LogRecordCount() > 0 {
		return consumererror.NewPermanent(consumererror.NewLogs(errors.Join(permanentErrors...), rejected))
	}
	return nil
}

// A single saturated input can reject thousands of split Traces. Keep the
// complete retryable subset, but report the same admission reason just once.
func appendRetryError(errs []error, err error) []error {
	if (err == errQueueFull || err == errQueueClosed || err == errFirstAttempt) && len(errs) > 0 && errs[len(errs)-1] == err {
		return errs
	}
	return append(errs, err)
}

func appendLogs(destination, source plog.Logs) {
	resources := source.ResourceLogs()
	for i := 0; i < resources.Len(); i++ {
		resources.At(i).CopyTo(destination.ResourceLogs().AppendEmpty())
	}
}

func appendTraces(destination, source ptrace.Traces) {
	resources := source.ResourceSpans()
	for i := 0; i < resources.Len(); i++ {
		resources.At(i).CopyTo(destination.ResourceSpans().AppendEmpty())
	}
}

// spanRange retains resource/scope grouping and every span field without
// mutating the original pdata, which may be shared with another consumer.
func spanRange(source ptrace.Traces, start, end int) ptrace.Traces {
	return selectSpans(source, func(index int) bool { return index >= start && index < end })
}

func selectSpans(source ptrace.Traces, include func(int) bool) ptrace.Traces {
	result := ptrace.NewTraces()
	index := 0
	resources := source.ResourceSpans()
	for i := 0; i < resources.Len(); i++ {
		resource := resources.At(i)
		scopes := resource.ScopeSpans()
		var copiedResource ptrace.ResourceSpans
		hasResource := false
		for j := 0; j < scopes.Len(); j++ {
			scope := scopes.At(j)
			spans := scope.Spans()
			var copiedScope ptrace.ScopeSpans
			hasScope := false
			for k := 0; k < spans.Len(); k++ {
				selected := include(index)
				index++
				if !selected {
					continue
				}
				if !hasResource {
					copiedResource = result.ResourceSpans().AppendEmpty()
					resource.Resource().CopyTo(copiedResource.Resource())
					copiedResource.SetSchemaUrl(resource.SchemaUrl())
					hasResource = true
				}
				if !hasScope {
					copiedScope = copiedResource.ScopeSpans().AppendEmpty()
					scope.Scope().CopyTo(copiedScope.Scope())
					copiedScope.SetSchemaUrl(scope.SchemaUrl())
					hasScope = true
				}
				spans.At(k).CopyTo(copiedScope.Spans().AppendEmpty())
			}
		}
	}
	return result
}
