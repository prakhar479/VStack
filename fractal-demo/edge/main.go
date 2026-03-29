package main

import (
	"bytes"
	"crypto/subtle"
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/go-chi/chi/v5"
)

type healthResponse struct {
	CircuitState string `json:"circuit_state"`
	ShardCount   int    `json:"shard_count"`
	NodeURL      string `json:"node_url"`
}

func main() {
	var (
		port      = flag.Int("port", 8080, "HTTP listen port")
		nodeURL   = flag.String("node-url", envOr("NODE_URL", "http://localhost:8080"), "Node URL")
		metadata  = flag.String("metadata", envOr("METADATA_URL", "http://localhost:8000"), "Metadata service URL")
		dashboard = flag.String("dashboard", envOr("DASHBOARD_URL", ""), "Dashboard URL")
		storeDir  = flag.String("store-dir", envOr("STORE_DIR", "/tmp/fractal-shards"), "Local shard store path")
	)
	flag.Parse()

	token := os.Getenv("FRACTAL_TOKEN")

	store, err := NewShardStore(*storeDir)
	if err != nil {
		log.Fatalf("failed to initialize shard store: %v", err)
	}

	tel := NewTelemetry(*dashboard, *nodeURL)
	cb := NewCircuitBreaker(tel, *nodeURL)
	cb.Start()
	rsCodec := NewRSCodec()

	if err := registerNodeWithRetry(*metadata, *nodeURL, token); err != nil {
		log.Fatalf("node self-registration failed: %v", err)
	}

	r := chi.NewRouter()
	r.Use(tokenMiddleware(token))
	r.Put("/shard/{shard_id}", PutShardHandler(store, cb, tel))
	r.Get("/shard/{shard_id}", GetShardHandler(store, cb, tel))
	r.Delete("/shard/{shard_id}", DeleteShardHandler(store, tel))
	r.Post("/cmd/morph", MorphHandler(store, rsCodec, tel, token))
	r.Get("/health", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(healthResponse{
			CircuitState: cb.State(),
			ShardCount:   store.Count(),
			NodeURL:      *nodeURL,
		})
	})

	addr := fmt.Sprintf(":%d", *port)
	log.Printf("edge node listening at %s (%s)", addr, *nodeURL)
	if err := http.ListenAndServe(addr, r); err != nil {
		log.Fatalf("server terminated: %v", err)
	}
}

func envOr(key, fallback string) string {
	v := strings.TrimSpace(os.Getenv(key))
	if v == "" {
		return fallback
	}
	return v
}

func tokenMiddleware(expectedToken string) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if expectedToken == "" {
				next.ServeHTTP(w, r)
				return
			}
			tok := r.Header.Get("X-Fractal-Token")
			if tok == "" || subtle.ConstantTimeCompare([]byte(tok), []byte(expectedToken)) != 1 {
				w.WriteHeader(http.StatusUnauthorized)
				_ = json.NewEncoder(w).Encode(map[string]string{
					"error":  "unauthorized",
					"detail": "invalid_or_missing_fractal_token",
				})
				return
			}
			next.ServeHTTP(w, r)
		})
	}
}

func registerNodeWithRetry(metadataURL, nodeURL, token string) error {
	payload := map[string]string{"node_url": nodeURL}
	body, _ := json.Marshal(payload)

	deadline := time.Now().Add(30 * time.Second)
	delay := time.Second
	for {
		req, err := http.NewRequest(http.MethodPost, metadataURL+"/nodes/register", bytes.NewReader(body))
		if err == nil {
			req.Header.Set("Content-Type", "application/json")
			if token != "" {
				req.Header.Set("X-Fractal-Token", token)
			}
			resp, err := http.DefaultClient.Do(req)
			if err == nil {
				_ = resp.Body.Close()
				if resp.StatusCode >= 200 && resp.StatusCode < 300 {
					return nil
				}
			}
		}

		if time.Now().After(deadline) {
			return fmt.Errorf("registration timed out")
		}

		time.Sleep(delay)
		delay *= 2
		if delay > 16*time.Second {
			delay = 16 * time.Second
		}
	}
}
