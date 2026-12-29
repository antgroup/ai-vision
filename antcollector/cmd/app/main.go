// AI Vision's authenticated OTLP gateway: verifies the aivision ingest token,
// stamps the authoritative space/user identity, and forwards all signals over
// OTLP to the signoz-ob ingest endpoint. The gateway is the sole external
// data-plane writer; signoz-ob owns storage and retrieval.
package main

import (
	"context"
	"log"
	"os"
	_ "time/tzdata"

	"github.com/open-telemetry/opentelemetry-collector-contrib/extension/pprofextension"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/extension"
	"go.opentelemetry.io/collector/otelcol"
	"go.opentelemetry.io/collector/processor"
	"go.opentelemetry.io/collector/processor/batchprocessor"
	"go.opentelemetry.io/collector/processor/memorylimiterprocessor"
	"go.opentelemetry.io/collector/receiver"
	"go.opentelemetry.io/collector/receiver/otlpreceiver"

	"aivision/collector/exporter/boundedotlphttpexporter"
	"aivision/collector/extension/aivisionauthextension"
	"aivision/collector/processor/modelbillingprocessor"
	"aivision/collector/processor/spaceauthprocessor"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		if err := runHealthcheck(os.Args[2:]); err != nil {
			log.Fatal(err)
		}
		return
	}
	settings := otelcol.CollectorSettings{
		Factories: components,
		BuildInfo: component.BuildInfo{
			Command: "otelcorecol", Description: "AI Vision SigNoz OTLP gateway", Version: "0.102.1-dev",
		},
	}
	if err := otelcol.NewCommand(settings).Execute(); err != nil {
		log.Fatal(err)
	}
}

func components() (otelcol.Factories, error) {
	var err error
	factories := otelcol.Factories{}
	factories.Extensions, err = extension.MakeFactoryMap(pprofextension.NewFactory(), aivisionauthextension.NewFactory())
	if err != nil {
		return otelcol.Factories{}, err
	}
	factories.Receivers, err = receiver.MakeFactoryMap(otlpreceiver.NewFactory())
	if err != nil {
		return otelcol.Factories{}, err
	}
	split, err := boundedotlphttpexporter.TraceRetryIsolationEnabled()
	if err != nil {
		return otelcol.Factories{}, err
	}
	isolated, err := boundedotlphttpexporter.TraceWriteIsolationEnabled()
	if err != nil {
		return otelcol.Factories{}, err
	}
	factories.Processors, err = processor.MakeFactoryMap(
		memorylimiterprocessor.NewFactory(), spaceauthprocessor.NewFactory(),
		modelbillingprocessor.NewFactory(), gatewayBatchFactory(isolated, split),
	)
	if err != nil {
		return otelcol.Factories{}, err
	}
	factories.Exporters, err = exporter.MakeFactoryMap(boundedotlphttpexporter.NewFactory())
	if err != nil {
		return otelcol.Factories{}, err
	}
	return factories, nil
}

// W1 keeps input boundaries up to conflict-aware packing. With scheduled
// retries a queue full error must reach the receiver before it replies. Only
// bypass an asynchronous batch directly feeding that single native exporter.
func gatewayBatchFactory(isolated, split bool) processor.Factory {
	base := batchprocessor.NewFactory()
	if !isolated && !split {
		return base
	}
	return processor.NewFactory(base.Type(), base.CreateDefaultConfig,
		processor.WithTraces(func(ctx context.Context, set processor.CreateSettings, cfg component.Config, next consumer.Traces) (processor.Traces, error) {
			if isolated || boundedotlphttpexporter.HasRetryQueue(next) {
				return requestTraces{Traces: next}, nil
			}
			return base.CreateTracesProcessor(ctx, set, cfg, next)
		}, base.TracesProcessorStability()),
		processor.WithLogs(func(ctx context.Context, set processor.CreateSettings, cfg component.Config, next consumer.Logs) (processor.Logs, error) {
			if boundedotlphttpexporter.HasRetryQueue(next) {
				return requestLogs{Logs: next}, nil
			}
			return base.CreateLogsProcessor(ctx, set, cfg, next)
		}, base.LogsProcessorStability()),
		processor.WithMetrics(base.CreateMetricsProcessor, base.MetricsProcessorStability()))
}

type requestTraces struct {
	component.StartFunc
	component.ShutdownFunc
	consumer.Traces
}

type requestLogs struct {
	component.StartFunc
	component.ShutdownFunc
	consumer.Logs
}
