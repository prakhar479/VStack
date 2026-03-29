package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"os"
	"strings"
	"time"
)

type Telemetry struct {
	dashboardURL string
	nodeURL      string
	client       *http.Client
}

func NewTelemetry(dashboardURL, nodeURL string) *Telemetry {
	return &Telemetry{
		dashboardURL: strings.TrimRight(dashboardURL, "/"),
		nodeURL:      nodeURL,
		client:       &http.Client{},
	}
}

func (t *Telemetry) Post(event string, fields map[string]any) {
	if fields == nil {
		fields = map[string]any{}
	}
	fields["event"] = event
	fields["component"] = "edge"
	fields["node_url"] = t.nodeURL
	fields["ts"] = time.Now().UTC().Format(time.RFC3339Nano)
	fields["level"] = "INFO"

	enc, _ := json.Marshal(fields)
	os.Stdout.Write(enc)
	os.Stdout.Write([]byte("\n"))

	if t.dashboardURL == "" {
		return
	}

	go func(payload []byte) {
		ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
		defer cancel()

		req, err := http.NewRequestWithContext(ctx, http.MethodPost, t.dashboardURL+"/events/ingest", bytes.NewReader(payload))
		if err != nil {
			return
		}
		req.Header.Set("Content-Type", "application/json")
		_, _ = t.client.Do(req)
	}(enc)
}
