package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/go-chi/chi/v5"
)

func TestPhase2ShardHandlersAndETag(t *testing.T) {
	store, err := NewShardStore(t.TempDir())
	if err != nil {
		t.Fatalf("failed to create shard store: %v", err)
	}

	tel := NewTelemetry("", "http://edge-test:8080")
	cb := NewCircuitBreaker(tel, "http://edge-test:8080")

	r := chi.NewRouter()
	r.Put("/shard/{shard_id}", PutShardHandler(store, cb, tel))
	r.Get("/shard/{shard_id}", GetShardHandler(store, cb, tel))

	payload := []byte("phase2-shard-payload")
	digest := sha256.Sum256(payload)
	hashHex := hex.EncodeToString(digest[:])

	putReq := httptest.NewRequest(http.MethodPut, "/shard/s1", bytes.NewReader(payload))
	putReq.Header.Set("X-Shard-Hash", hashHex)
	putResp := httptest.NewRecorder()
	r.ServeHTTP(putResp, putReq)
	if putResp.Code != http.StatusCreated {
		t.Fatalf("expected 201 for valid shard put, got %d", putResp.Code)
	}

	badPutReq := httptest.NewRequest(http.MethodPut, "/shard/s2", bytes.NewReader(payload))
	badPutReq.Header.Set("X-Shard-Hash", "deadbeef")
	badPutResp := httptest.NewRecorder()
	r.ServeHTTP(badPutResp, badPutReq)
	if badPutResp.Code != http.StatusBadRequest {
		t.Fatalf("expected 400 for hash mismatch, got %d", badPutResp.Code)
	}

	getReq := httptest.NewRequest(http.MethodGet, "/shard/s1", nil)
	getResp := httptest.NewRecorder()
	r.ServeHTTP(getResp, getReq)
	if getResp.Code != http.StatusOK {
		t.Fatalf("expected 200 for shard get, got %d", getResp.Code)
	}

	body, err := io.ReadAll(getResp.Body)
	if err != nil {
		t.Fatalf("failed reading get body: %v", err)
	}
	if !bytes.Equal(body, payload) {
		t.Fatalf("unexpected payload returned from get")
	}

	etag := getResp.Header().Get("ETag")
	if etag != "\""+hashHex+"\"" {
		t.Fatalf("expected ETag %q, got %q", "\""+hashHex+"\"", etag)
	}

	condReq := httptest.NewRequest(http.MethodGet, "/shard/s1", nil)
	condReq.Header.Set("If-None-Match", etag)
	condResp := httptest.NewRecorder()
	r.ServeHTTP(condResp, condReq)
	if condResp.Code != http.StatusNotModified {
		t.Fatalf("expected 304 for If-None-Match hit, got %d", condResp.Code)
	}
}

func TestPhase2CircuitBreakerTransitions(t *testing.T) {
	tel := NewTelemetry("", "http://edge-test:8080")
	cb := NewCircuitBreaker(tel, "http://edge-test:8080")

	if got := cb.State(); got != "CLOSED" {
		t.Fatalf("expected initial CLOSED state, got %s", got)
	}

	cb.state.Store("OPEN")
	cb.openSince = time.Now().Add(-(RecoveryTime + time.Second))
	if got := cb.CheckRequest(); got != "HALF_OPEN" {
		t.Fatalf("expected HALF_OPEN after recovery timeout, got %s", got)
	}

	cb.RecordResult(true)
	if got := cb.State(); got != "CLOSED" {
		t.Fatalf("expected CLOSED after successful HALF_OPEN result, got %s", got)
	}
        // Test HALF_OPEN -> OPEN transition on failure
        cb.state.Store("OPEN")
        cb.openSince = time.Now().Add(-(RecoveryTime + time.Second))
        if got := cb.CheckRequest(); got != "HALF_OPEN" {
                t.Fatalf("expected HALF_OPEN again after recovery timeout, got %s", got)
        }

        cb.RecordResult(false)
        if got := cb.State(); got != "OPEN" {
                t.Fatalf("expected OPEN after failed HALF_OPEN result, got %s", got)
        }


	cb.state.Store("OPEN")
	cb.openSince = time.Now()
	if got := cb.CheckRequest(); got != "OPEN" {
		t.Fatalf("expected OPEN before recovery timeout, got %s", got)
	}
}
