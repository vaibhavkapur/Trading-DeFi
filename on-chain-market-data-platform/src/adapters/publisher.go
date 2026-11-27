package adapters

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sync"

	"on-chain-market-data-platform/src/domain"
)

// EventPublisher is the optional streaming sink boundary (Kafka-compatible envelope).
type EventPublisher interface {
	PublishBlockResult(res domain.BlockIngestResult) error
	Close() error
}

// NoopPublisher is the default offline sink when Kafka streaming is disabled.
type NoopPublisher struct{}

func (NoopPublisher) PublishBlockResult(domain.BlockIngestResult) error { return nil }
func (NoopPublisher) Close() error                                      { return nil }

// JSONLTopicPublisher appends deterministic topic records to a local NDJSON file.
type JSONLTopicPublisher struct {
	mu   sync.Mutex
	file *os.File
}

func NewJSONLTopicPublisher(path string) (*JSONLTopicPublisher, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return nil, err
	}
	return &JSONLTopicPublisher{file: f}, nil
}

func (p *JSONLTopicPublisher) PublishBlockResult(res domain.BlockIngestResult) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	line, err := json.Marshal(res)
	if err != nil {
		return err
	}
	_, err = p.file.Write(append(line, '\n'))
	return err
}

func (p *JSONLTopicPublisher) Close() error {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.file != nil {
		return p.file.Close()
	}
	return nil
}
