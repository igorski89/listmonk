package postgres_test

import (
	"context"
	"testing"
	"time"

	"github.com/knadh/listmonk/internal/store"
)

// TestQueryOneConn runs a subscriber query on a pool of one connection.
// Loading the lists on a second connection while the query's read-only
// transaction holds the only one deadlocked (knadh/listmonk#3380).
func TestQueryOneConn(t *testing.T) {
	st, db := openPG(t, store.Options{})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	if _, err := st.Subscribers().Insert(ctx, store.SubscriberInput{Email: "pool@example.com", Name: "Pool", Status: "enabled"}, store.ListChange{Status: "confirmed"}); err != nil {
		t.Fatal(err)
	}
	db.SetMaxOpenConns(1)

	// The status filter skips the cached count, so the query runs in a
	// transaction. A deadlock only ends when ctx expires (database/sql then
	// releases the transaction's connection), so check the time too.
	start := time.Now()
	out, total, err := st.Subscribers().Query(ctx, store.SubscriberFilter{Status: "enabled"}, store.Sort{}, store.Page{Limit: 10})
	if err != nil {
		t.Fatalf("query on a one-connection pool: %v", err)
	}
	if d := time.Since(start); d > 5*time.Second {
		t.Fatalf("query on a one-connection pool took %s (deadlocked until the timeout)", d)
	}
	if total != 1 || len(out) != 1 || out[0].Lists == nil {
		t.Fatalf("got total %d, %d subscribers, lists %s", total, len(out), out[0].Lists)
	}
}

// TestExportReadOnly checks that export batches, which carry the caller's
// raw expression, run in a read-only transaction (upstream 14035ecb).
func TestExportReadOnly(t *testing.T) {
	st, _ := openPG(t, store.Options{})
	ctx := context.Background()

	if _, err := st.Subscribers().Insert(ctx, store.SubscriberInput{Email: "ro@example.com", Name: "RO", Status: "enabled"}, store.ListChange{Status: "confirmed"}); err != nil {
		t.Fatal(err)
	}
	next, err := st.Subscribers().Export(ctx, store.SubscriberFilter{Expr: "current_setting('transaction_read_only') = 'on'"})
	if err != nil {
		t.Fatal(err)
	}
	out, err := next(0, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(out) != 1 {
		t.Fatalf("export batch outside a read-only transaction: got %d rows, want 1", len(out))
	}
}
