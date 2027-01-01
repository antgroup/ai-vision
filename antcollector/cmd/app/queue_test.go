package main

import (
	"bytes"
	"context"
	"errors"
	"testing"
	"time"

	"github.com/open-telemetry/opentelemetry-collector-contrib/extension/storage/filestorage"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/config/configretry"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/exporterhelper"
	"go.opentelemetry.io/collector/extension"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
)

type queueHost struct {
	component.Host
	extensions map[component.ID]component.Component
}

func (h queueHost) GetExtensions() map[component.ID]component.Component { return h.extensions }

func TestQueueShutdownAccounting(t *testing.T) {
	for _, tc := range []struct {
		name                        string
		persistent, permanent, full bool
	}{
		{"memory shutdown", false, false, false},
		{"persistent shutdown", true, false, false},
		{"full restart", true, false, true},
		{"persistent rejection", true, true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := context.Background()
			var logs bytes.Buffer
			telemetry := componenttest.NewNopTelemetrySettings()
			telemetry.Logger = zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()),
				zapcore.Lock(zapcore.AddSync(&logs)), zap.InfoLevel))
			host := queueHost{Host: componenttest.NewNopHost()}
			q := exporterhelper.NewDefaultQueueSettings()
			q.NumConsumers = 1
			if tc.full {
				q.QueueSize = 1
			}
			if tc.persistent {
				id := component.NewID(component.MustNewType("file_storage"))
				factories, err := components()
				require.NoError(t, err)
				f := factories.Extensions[id.Type()]
				require.NotNil(t, f)
				cfg := f.CreateDefaultConfig().(*filestorage.Config)
				cfg.Directory, cfg.FSync = t.TempDir(), true
				store, err := f.CreateExtension(ctx, extension.CreateSettings{ID: id, TelemetrySettings: telemetry}, cfg)
				require.NoError(t, err)
				require.NoError(t, store.Start(ctx, host))
				defer func() { require.NoError(t, store.Shutdown(ctx)) }()
				host.extensions = map[component.ID]component.Component{id: store}
				q.StorageID = &id
			}
			start := func(push consumer.ConsumeTracesFunc) exporter.Traces {
				retry := configretry.NewDefaultBackOffConfig()
				retry.MaxElapsedTime = 0
				set := exporter.CreateSettings{ID: component.NewID(component.MustNewType("otlphttp")), TelemetrySettings: telemetry}
				e, err := exporterhelper.NewTracesExporter(ctx, set, &q, push,
					exporterhelper.WithRetry(retry), exporterhelper.WithQueue(q))
				require.NoError(t, err)
				require.NoError(t, e.Start(ctx, host))
				return e
			}
			attempted := make(chan struct{}, 1)
			e := start(func(context.Context, ptrace.Traces) error {
				select {
				case attempted <- struct{}{}:
				default:
				}
				err := errors.New("unavailable")
				if tc.permanent {
					return consumererror.NewPermanent(err)
				}
				return err
			})
			td := ptrace.NewTraces()
			spans := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans()
			spans.AppendEmpty()
			spans.AppendEmpty()
			require.NoError(t, e.ConsumeTraces(ctx, td))
			select {
			case <-attempted:
			case <-time.After(5 * time.Second):
				e.Shutdown(ctx)
				t.Fatal("no export attempt")
			}
			// A is in retry. Fill the only waiting slot with a distinct batch B.
			want := []int{2}
			if tc.full {
				b := ptrace.NewTraces()
				b.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans().AppendEmpty()
				require.NoError(t, e.ConsumeTraces(ctx, b))
				want = append(want, 1)
			}
			require.NoError(t, e.Shutdown(ctx))
			if !tc.persistent || tc.permanent {
				require.Contains(t, logs.String(), `"dropped_items":2`)
				require.NotContains(t, logs.String(), "retained_items")
				return
			}
			require.Contains(t, logs.String(), `"retained_items":2`)
			require.NotContains(t, logs.String(), "dropped_items")
			replayed := make(chan int, 4)
			healthy := func(_ context.Context, td ptrace.Traces) error {
				replayed <- td.SpanCount()
				return nil
			}
			restarted := start(healthy)
			var got []int
			for range want {
				select {
				case count := <-replayed:
					got = append(got, count)
				case <-time.After(5 * time.Second):
					require.NoError(t, restarted.Shutdown(ctx))
					t.Fatalf("expected batches %v after restart, got %v", want, got)
				}
			}
			require.NoError(t, restarted.Shutdown(ctx))
			require.ElementsMatch(t, want, got)

			// A single consumer must reach a new three-span probe without
			// replaying either old batch. No sleep is needed to infer an empty queue.
			clean := start(healthy)
			defer func() { require.NoError(t, clean.Shutdown(ctx)) }()
			probe := ptrace.NewTraces()
			probeSpans := probe.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans()
			for range 3 {
				probeSpans.AppendEmpty()
			}
			require.NoError(t, clean.ConsumeTraces(ctx, probe))
			select {
			case count := <-replayed:
				require.Equal(t, 3, count, "unexpected replay on second restart")
			case <-time.After(5 * time.Second):
				t.Fatal("second restart did not export the probe")
			}
			require.Empty(t, replayed)
		})
	}
}
