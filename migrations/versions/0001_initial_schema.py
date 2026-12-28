"""Initial PostgreSQL schema with reference sources.

Revision ID: 0001
Revises:
Create Date: 2026-12-28
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE sources (
            code VARCHAR(32) PRIMARY KEY,
            name TEXT NOT NULL,
            feed_kind VARCHAR(32) NOT NULL,
            file_format VARCHAR(16) NOT NULL,
            is_authoritative BOOLEAN NOT NULL DEFAULT FALSE,
            CONSTRAINT ck_sources_feed_kind
                CHECK (feed_kind IN ('product_snapshot', 'stock_ledger')),
            CONSTRAINT ck_sources_file_format
                CHECK (file_format IN ('csv', 'json'))
        )
        """
    )

    op.execute(
        """
        CREATE TABLE sync_runs (
            id BIGSERIAL PRIMARY KEY,
            source_code VARCHAR(32) NOT NULL REFERENCES sources(code) ON DELETE RESTRICT,
            status VARCHAR(32) NOT NULL DEFAULT 'running',
            filename TEXT,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at TIMESTAMPTZ,
            received_count INTEGER NOT NULL DEFAULT 0,
            accepted_count INTEGER NOT NULL DEFAULT 0,
            unchanged_count INTEGER NOT NULL DEFAULT 0,
            rejected_count INTEGER NOT NULL DEFAULT 0,
            ignored_count INTEGER NOT NULL DEFAULT 0,
            open_discrepancies INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            CONSTRAINT ck_sync_runs_status
                CHECK (status IN ('running', 'completed', 'completed_with_errors', 'failed'))
        )
        """
    )
    op.execute("CREATE INDEX ix_sync_runs_source_id ON sync_runs (source_code, id)")

    op.execute(
        """
        CREATE TABLE products (
            sku VARCHAR(50) PRIMARY KEY,
            name TEXT NOT NULL,
            price_cents BIGINT NOT NULL,
            currency CHAR(3) NOT NULL,
            stock_quantity INTEGER NOT NULL,
            source_updated_at TIMESTAMPTZ NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by_run BIGINT REFERENCES sync_runs(id) ON DELETE RESTRICT,
            CONSTRAINT ck_products_price_non_negative CHECK (price_cents >= 0),
            CONSTRAINT ck_products_stock_non_negative CHECK (stock_quantity >= 0),
            CONSTRAINT ck_products_currency_iso CHECK (currency ~ '^[A-Z]{3}$')
        )
        """
    )

    op.execute(
        """
        CREATE TABLE source_records (
            source_code VARCHAR(32) NOT NULL REFERENCES sources(code) ON DELETE RESTRICT,
            sku VARCHAR(50) NOT NULL,
            name TEXT NOT NULL,
            price_cents BIGINT NOT NULL,
            currency CHAR(3) NOT NULL,
            stock_quantity INTEGER NOT NULL,
            source_updated_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            sync_run_id BIGINT NOT NULL REFERENCES sync_runs(id) ON DELETE RESTRICT,
            PRIMARY KEY (source_code, sku),
            CONSTRAINT ck_source_records_price_non_negative CHECK (price_cents >= 0),
            CONSTRAINT ck_source_records_stock_non_negative CHECK (stock_quantity >= 0),
            CONSTRAINT ck_source_records_currency_iso CHECK (currency ~ '^[A-Z]{3}$')
        )
        """
    )
    op.execute("CREATE INDEX ix_source_records_sku_source ON source_records (sku, source_code)")

    op.execute(
        """
        CREATE TABLE stock_events (
            event_id VARCHAR(80) PRIMARY KEY,
            sku VARCHAR(50) NOT NULL REFERENCES products(sku) ON DELETE RESTRICT,
            delta INTEGER NOT NULL,
            occurred_at TIMESTAMPTZ NOT NULL,
            ingested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            sync_run_id BIGINT NOT NULL REFERENCES sync_runs(id) ON DELETE RESTRICT,
            CONSTRAINT ck_stock_events_delta_non_zero CHECK (delta <> 0)
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_stock_events_sku_occurred ON stock_events (sku, occurred_at)"
    )

    op.execute(
        """
        CREATE TABLE sync_errors (
            id BIGSERIAL PRIMARY KEY,
            sync_run_id BIGINT NOT NULL REFERENCES sync_runs(id) ON DELETE CASCADE,
            row_number INTEGER,
            sku VARCHAR(50),
            code VARCHAR(64) NOT NULL,
            message TEXT NOT NULL,
            severity VARCHAR(16) NOT NULL,
            raw_data JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT ck_sync_errors_severity CHECK (severity IN ('error', 'warning'))
        )
        """
    )
    op.execute("CREATE INDEX ix_sync_errors_run ON sync_errors (sync_run_id)")

    op.execute(
        """
        CREATE TABLE discrepancies (
            id BIGSERIAL PRIMARY KEY,
            sku VARCHAR(50) NOT NULL,
            kind VARCHAR(40) NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'open',
            details JSONB NOT NULL,
            first_detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_detected_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            resolved_at TIMESTAMPTZ,
            CONSTRAINT uq_discrepancies_sku_kind UNIQUE (sku, kind),
            CONSTRAINT ck_discrepancies_kind CHECK (
                kind IN (
                    'missing_in_store',
                    'missing_in_erp',
                    'price_mismatch',
                    'stock_mismatch',
                    'stock_ledger_mismatch'
                )
            ),
            CONSTRAINT ck_discrepancies_status CHECK (status IN ('open', 'resolved'))
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_discrepancies_status_kind ON discrepancies (status, kind)"
    )

    op.execute(
        """
        INSERT INTO sources (code, name, feed_kind, file_format, is_authoritative)
        VALUES
            ('erp', 'ERP catalogue', 'product_snapshot', 'csv', TRUE),
            ('store', 'Storefront catalogue', 'product_snapshot', 'json', FALSE),
            ('warehouse', 'Warehouse stock ledger', 'stock_ledger', 'csv', FALSE)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS discrepancies")
    op.execute("DROP TABLE IF EXISTS sync_errors")
    op.execute("DROP TABLE IF EXISTS stock_events")
    op.execute("DROP TABLE IF EXISTS source_records")
    op.execute("DROP TABLE IF EXISTS products")
    op.execute("DROP TABLE IF EXISTS sync_runs")
    op.execute("DROP TABLE IF EXISTS sources")
