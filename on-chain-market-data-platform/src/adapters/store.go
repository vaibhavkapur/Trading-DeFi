package adapters

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"

	"on-chain-market-data-platform/src/domain"
)

// StateStore persists and restores full checkpointed engine snapshots.
type StateStore interface {
	Load() (*domain.EngineSnapshot, bool, error)
	Save(snap domain.EngineSnapshot) error
}

type checkpointEnvelope struct {
	FormatVersion string                `json:"format_version"`
	SHA256        string                `json:"sha256"`
	Snapshot      domain.EngineSnapshot `json:"snapshot"`
}

// FileCheckpointStore writes atomic, checksum-verified JSON checkpoint snapshots to disk.
type FileCheckpointStore struct {
	Path string
}

func NewFileCheckpointStore(path string) *FileCheckpointStore {
	return &FileCheckpointStore{Path: path}
}

func (s *FileCheckpointStore) Load() (*domain.EngineSnapshot, bool, error) {
	raw, err := os.ReadFile(s.Path)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil, false, nil
		}
		return nil, false, domain.WrapError("CHECKPOINT_READ_ERROR", domain.ErrCheckpointCorrupt, err.Error())
	}
	var env checkpointEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return nil, false, domain.WrapError("CHECKPOINT_JSON_CORRUPT", domain.ErrCheckpointCorrupt, err.Error())
	}
	if env.FormatVersion != "1.0.0" {
		return nil, false, domain.WrapError("CHECKPOINT_VERSION_UNSUPPORTED", domain.ErrCheckpointCorrupt, fmt.Sprintf("unsupported format_version %q", env.FormatVersion))
	}
	payload, err := json.Marshal(env.Snapshot)
	if err != nil {
		return nil, false, domain.WrapError("CHECKPOINT_HASH_VERIFY_ERR", domain.ErrCheckpointCorrupt, err.Error())
	}
	sum := sha256.Sum256(payload)
	expected := hex.EncodeToString(sum[:])
	if env.SHA256 != expected {
		return nil, false, domain.WrapError("CHECKPOINT_CHECKSUM_MISMATCH", domain.ErrCheckpointCorrupt, fmt.Sprintf("checksum mismatch: file=%s computed=%s", env.SHA256, expected))
	}
	return &env.Snapshot, true, nil
}

func (s *FileCheckpointStore) Save(snap domain.EngineSnapshot) error {
	if err := os.MkdirAll(filepath.Dir(s.Path), 0o755); err != nil {
		return fmt.Errorf("create checkpoint dir: %w", err)
	}
	payload, err := json.Marshal(snap)
	if err != nil {
		return err
	}
	sum := sha256.Sum256(payload)
	env := checkpointEnvelope{
		FormatVersion: "1.0.0",
		SHA256:        hex.EncodeToString(sum[:]),
		Snapshot:      snap,
	}
	encoded, err := json.MarshalIndent(env, "", "  ")
	if err != nil {
		return err
	}
	encoded = append(encoded, '\n')

	tmpPath := s.Path + ".tmp"
	f, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return err
	}
	if _, err := f.Write(encoded); err != nil {
		f.Close()
		_ = os.Remove(tmpPath)
		return err
	}
	if err := f.Sync(); err != nil {
		f.Close()
		_ = os.Remove(tmpPath)
		return err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return err
	}
	return os.Rename(tmpPath, s.Path)
}

// MemoryStore is an in-memory StateStore used in benchmarks and unit tests.
type MemoryStore struct {
	snap *domain.EngineSnapshot
}

func NewMemoryStore() *MemoryStore {
	return &MemoryStore{}
}

func (m *MemoryStore) Load() (*domain.EngineSnapshot, bool, error) {
	if m.snap == nil {
		return nil, false, nil
	}
	cp := *m.snap
	return &cp, true, nil
}

func (m *MemoryStore) Save(snap domain.EngineSnapshot) error {
	cp := snap
	m.snap = &cp
	return nil
}
