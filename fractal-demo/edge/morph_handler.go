package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"time"
)

type ShardLocation struct {
	ShardID    string `json:"shard_id"`
	ShardIndex int    `json:"shard_index"`
	NodeURL    string `json:"node_url"`
}

type MorphCmd struct {
	ChunkID               string          `json:"chunk_id"`
	CurrentFormat         string          `json:"current_format"`
	TargetFormat          string          `json:"target_format"`
	CurrentEpoch          int             `json:"current_epoch"`
	NewEpoch              int             `json:"new_epoch"`
	CurrentShardLocations []ShardLocation `json:"current_shard_locations"`
	PeerNodes             []string        `json:"peer_nodes"`
	MetadataURL           string          `json:"metadata_url"`
	DashboardURL          string          `json:"dashboard_url"`
}

type metadataPatchRequest struct {
	MorphState string  `json:"morph_state"`
	Format     *string `json:"format,omitempty"`
	Epoch      *int    `json:"epoch,omitempty"`
	DwellUntil *string `json:"dwell_until,omitempty"`
}

func MorphHandler(store *ShardStore, rsCodec *RSCodec, tel *Telemetry, token string) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var cmd MorphCmd
		if err := json.NewDecoder(r.Body).Decode(&cmd); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "invalid_json", "detail": err.Error()})
			return
		}

		w.WriteHeader(http.StatusAccepted)
		_ = json.NewEncoder(w).Encode(map[string]string{"status": "morph_accepted"})

		go runMorph(cmd, rsCodec, tel, token)
	}
}

func runMorph(cmd MorphCmd, rs *RSCodec, tel *Telemetry, token string) {
	fail := func(stage string, err error, resetToStable bool) {
		tel.Post("morph_failed", map[string]any{
			"chunk_id": cmd.ChunkID,
			"stage":    stage,
			"detail":   err.Error(),
			"epoch":    cmd.NewEpoch,
		})
		if resetToStable {
			if patchErr := patchECState(
				cmd.MetadataURL,
				cmd.ChunkID,
				metadataPatchRequest{MorphState: "STABLE"},
				token,
			); patchErr != nil {
				tel.Post("morph_failed", map[string]any{
					"chunk_id": cmd.ChunkID,
					"stage":    "RESET_STABLE",
					"detail":   patchErr.Error(),
					"epoch":    cmd.NewEpoch,
				})
			}
		}
	}

	transition := func(fromState, toState string) error {
		if err := patchECState(
			cmd.MetadataURL,
			cmd.ChunkID,
			metadataPatchRequest{MorphState: toState},
			token,
		); err != nil {
			return err
		}
		tel.Post("morph_saga_transition", map[string]any{
			"chunk_id":   cmd.ChunkID,
			"from_state": fromState,
			"to_state":   toState,
			"epoch":      cmd.NewEpoch,
		})
		return nil
	}

	if err := transition("STABLE", "PREPARING"); err != nil {
		fail("PREPARING", err, true)
		return
	}
	rawBytes, err := reconstructChunk(cmd.CurrentShardLocations, cmd.CurrentFormat, rs, token)
	if err != nil {
		fail("RECONSTRUCT", err, true)
		return
	}

	newShards, err := rs.Encode(rawBytes, cmd.TargetFormat)
	if err != nil {
		fail("REENCODE", err, true)
		return
	}

	if err := transition("PREPARING", "DISTRIBUTED"); err != nil {
		fail("DISTRIBUTED", err, true)
		return
	}
	if len(cmd.PeerNodes) == 0 && len(cmd.CurrentShardLocations) == 0 {
		fail("DISTRIBUTED", fmt.Errorf("no peer nodes or shard locations available"), true)
		return
	}
	registrations := make([]map[string]any, 0, len(newShards))
	uploadedNewShards := make([]ShardLocation, 0, len(newShards))
	for idx, shardBytes := range newShards {
		shardID := sha256Hex(fmt.Sprintf("%s:%d:%d", cmd.ChunkID, cmd.NewEpoch, idx))
		var nodeURL string
		if len(cmd.PeerNodes) > 0 {
			nodeURL = cmd.PeerNodes[idx%len(cmd.PeerNodes)]
		} else {
			nodeURL = cmd.CurrentShardLocations[idx%len(cmd.CurrentShardLocations)].NodeURL
		}
		digest := sha256.Sum256(shardBytes)
		shardHash := hex.EncodeToString(digest[:])
		if err := putShard(nodeURL, shardID, shardBytes, shardHash, token); err != nil {
			for _, uploaded := range uploadedNewShards {
				_ = deleteShard(uploaded.NodeURL, uploaded.ShardID, token)
			}
			fail("UPLOAD_NEW_SHARDS", err, true)
			return
		}
		uploadedNewShards = append(uploadedNewShards, ShardLocation{
			ShardID:    shardID,
			ShardIndex: idx,
			NodeURL:    nodeURL,
		})
		registrations = append(registrations, map[string]any{
			"shard_id":    shardID,
			"chunk_id":    cmd.ChunkID,
			"epoch":       cmd.NewEpoch,
			"shard_index": idx,
			"node_url":    nodeURL,
			"shard_hash":  shardHash,
		})
	}

	for _, reg := range registrations {
		if err := postShardRegister(cmd.MetadataURL, reg, token); err != nil {
			for _, uploaded := range uploadedNewShards {
				_ = deleteShard(uploaded.NodeURL, uploaded.ShardID, token)
			}
			fail("REGISTER_NEW_SHARDS", err, true)
			return
		}
	}

	if err := transition("DISTRIBUTED", "CLEANUP"); err != nil {
		fail("CLEANUP", err, true)
		return
	}
	for _, oldShard := range cmd.CurrentShardLocations {
		if err := deleteShard(oldShard.NodeURL, oldShard.ShardID, token); err != nil {
			tel.Post("morph_cleanup_delete_failed", map[string]any{
				"chunk_id": cmd.ChunkID,
				"shard_id": oldShard.ShardID,
				"node_url": oldShard.NodeURL,
				"detail":   err.Error(),
				"epoch":    cmd.NewEpoch,
			})
		}
	}

	dwellUntil := time.Now().UTC().Add(10 * time.Minute).Format(time.RFC3339)
	if err := patchECState(
		cmd.MetadataURL,
		cmd.ChunkID,
		metadataPatchRequest{
			MorphState: "STABLE",
			Format:     &cmd.TargetFormat,
			Epoch:      &cmd.NewEpoch,
			DwellUntil: &dwellUntil,
		},
		token,
	); err != nil {
		fail("FINALIZE", err, false)
		return
	}
	if err := transition("CLEANUP", "STABLE"); err != nil {
		fail("STABLE", err, false)
	}
}

func reconstructChunk(locations []ShardLocation, currentFormat string, rs *RSCodec, token string) ([]byte, error) {
	shardMap := make(map[int][]byte)
	for _, loc := range locations {
		data, err := getShard(loc.NodeURL, loc.ShardID, token)
		if err != nil {
			continue
		}
		shardMap[loc.ShardIndex] = data
	}

	if currentFormat == "REP_3" {
		for _, b := range shardMap {
			return b, nil
		}
		return nil, fmt.Errorf("no replica shard available")
	}

	k, _, err := FormatParams(currentFormat)
	if err != nil {
		return nil, err
	}
	if len(shardMap) < k {
		return nil, fmt.Errorf("insufficient shards: have=%d need=%d", len(shardMap), k)
	}

	raw, err := rs.Decode(shardMap, currentFormat, inferRawSize(shardMap, k))
	if err != nil {
		return nil, err
	}
	return raw, nil
}

func inferRawSize(shardMap map[int][]byte, k int) int {
	for idx, shard := range shardMap {
		if idx < k {
			return len(shard) * k
		}
	}
	for _, shard := range shardMap {
		return len(shard) * k
	}
	return 0
}

func sha256Hex(v string) string {
	digest := sha256.Sum256([]byte(v))
	return hex.EncodeToString(digest[:])
}

func patchECState(metadataURL, chunkID string, payload metadataPatchRequest, token string) error {
	body, _ := json.Marshal(payload)
	req, err := http.NewRequest(http.MethodPatch, fmt.Sprintf("%s/chunk/%s/ec-state", metadataURL, chunkID), bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("X-Fractal-Token", token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("patch ec state failed: %d", resp.StatusCode)
	}
	return nil
}

func postShardRegister(metadataURL string, payload map[string]any, token string) error {
	body, _ := json.Marshal(payload)
	req, err := http.NewRequest(http.MethodPost, metadataURL+"/shard/register", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("X-Fractal-Token", token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("shard register failed: %d", resp.StatusCode)
	}
	return nil
}

func putShard(nodeURL, shardID string, data []byte, hash, token string) error {
	req, err := http.NewRequest(http.MethodPut, fmt.Sprintf("%s/shard/%s", nodeURL, shardID), bytes.NewReader(data))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/octet-stream")
	req.Header.Set("X-Shard-Hash", hash)
	if token != "" {
		req.Header.Set("X-Fractal-Token", token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("put shard failed: %d", resp.StatusCode)
	}
	return nil
}

func getShard(nodeURL, shardID, token string) ([]byte, error) {
	req, err := http.NewRequest(http.MethodGet, fmt.Sprintf("%s/shard/%s", nodeURL, shardID), nil)
	if err != nil {
		return nil, err
	}
	if token != "" {
		req.Header.Set("X-Fractal-Token", token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return nil, fmt.Errorf("get shard failed: %d", resp.StatusCode)
	}
	return io.ReadAll(resp.Body)
}

func deleteShard(nodeURL, shardID, token string) error {
	req, err := http.NewRequest(http.MethodDelete, fmt.Sprintf("%s/shard/%s", nodeURL, shardID), nil)
	if err != nil {
		return err
	}
	if token != "" {
		req.Header.Set("X-Fractal-Token", token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 300 {
		return fmt.Errorf("delete shard failed: %d", resp.StatusCode)
	}
	return nil
}
