-- OBS accounting bot — Postgres schema (v0.1, 2026-12-09)
-- Nguyên tắc:
--   * Postgres là "nguồn sự thật" duy nhất; bot chỉ đọc web (AMIS/portal) + thư mục ảnh rồi ghi vào đây.
--   * Mọi dữ liệu thô lấy về đều giữ ở cột raw JSONB để soi lại khi có tranh chấp.
--   * Idempotency: các khóa UNIQUE (zalo_msg_id, image_sha256, idempotency_key...) chặn xử lý / gửi 2 lần.
--   * Việc "không thể rút lại" (xuất hoá đơn, gửi email, sửa AMIS) phải đi qua bảng approvals.

CREATE EXTENSION IF NOT EXISTS pg_trgm;   -- fuzzy match tên hàng / tên người chuyển khoản

-- ============ DANH MỤC ============

CREATE TABLE clients (
    id              SERIAL PRIMARY KEY,
    code            TEXT UNIQUE NOT NULL,           -- vd 'FRESHMART'
    name            TEXT NOT NULL,
    invoice_email   TEXT,                           -- email nhận hoá đơn (lấy từ AMIS)
    term_days       INT  NOT NULL DEFAULT 30,       -- R4: số ngày công nợ
    due_basis       TEXT NOT NULL DEFAULT 'order_date'
                    CHECK (due_basis IN ('order_date','end_of_month')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE stores (
    store_code          TEXT PRIMARY KEY,           -- vd '8412'
    client_id           INT NOT NULL REFERENCES clients(id),
    name                TEXT,
    responsible_email   TEXT,                       -- người phụ trách FreshMart+ (file Excel trên Drive)
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE items (
    id      SERIAL PRIMARY KEY,
    sku     TEXT UNIQUE,                            -- mã hàng trong AMIS
    fm_code TEXT UNIQUE,                            -- mã hàng FreshMart+ (in trên phiếu & PO)
    name    TEXT NOT NULL,
    unit    TEXT                                    -- kg, thùng, con...
);

-- Tên hàng viết khác nhau trên phiếu / portal / AMIS -> cùng 1 item
CREATE TABLE item_aliases (
    id          SERIAL PRIMARY KEY,
    alias       TEXT NOT NULL,
    item_id     INT  NOT NULL REFERENCES items(id),
    source      TEXT NOT NULL CHECK (source IN ('phieu','portal','amis','manual')),
    confirmed   BOOLEAN NOT NULL DEFAULT false,     -- người đã xác nhận chưa
    UNIQUE (alias, source)
);
CREATE INDEX item_aliases_trgm ON item_aliases USING gin (alias gin_trgm_ops);

-- ============ 3 NGUỒN CỦA THREE-WAY MATCH ============

-- Nguồn 1: đơn hàng AMIS (bot đọc từ AMIS web)
CREATE TABLE amis_orders (
    id              SERIAL PRIMARY KEY,
    amis_order_no   TEXT UNIQUE NOT NULL,
    client_id       INT REFERENCES clients(id),
    store_code      TEXT REFERENCES stores(store_code),
    po_no           TEXT,                           -- số PO FreshMart+ ghi trên đơn (nếu có)
    order_date      DATE,
    total_amount    NUMERIC(14,2),
    raw             JSONB,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON amis_orders (po_no);

CREATE TABLE amis_order_lines (
    id          SERIAL PRIMARY KEY,
    order_id    INT NOT NULL REFERENCES amis_orders(id) ON DELETE CASCADE,
    item_id     INT REFERENCES items(id),
    item_sku    TEXT,                               -- mã hàng AMIS; map sang fm_code qua items
    item_text   TEXT NOT NULL,
    qty         NUMERIC(12,3) NOT NULL,
    unit_price  NUMERIC(14,2),
    amount      NUMERIC(14,2)
);

-- Nguồn 2: PO trên portal FreshMart+
CREATE TABLE portal_pos (
    id          SERIAL PRIMARY KEY,
    po_no       TEXT UNIQUE NOT NULL,
    store_code  TEXT REFERENCES stores(store_code),
    po_date     DATE,
    status      TEXT,
    raw         JSONB,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE portal_po_lines (
    id          SERIAL PRIMARY KEY,
    po_id       INT NOT NULL REFERENCES portal_pos(id) ON DELETE CASCADE,
    item_id     INT REFERENCES items(id),
    item_code   TEXT,                               -- "Mã hàng" FreshMart+
    item_text   TEXT NOT NULL,
    qty         NUMERIC(12,3) NOT NULL,
    unit_price  NUMERIC(14,2)
);

-- Nguồn 3: phiếu nhập kho (R1 đọc ảnh từ thư mục inbox; tên bảng zalo_messages giữ từ bản cũ)
CREATE TABLE zalo_messages (
    id              SERIAL PRIMARY KEY,
    zalo_msg_id     TEXT UNIQUE,                    -- id tin nhắn nếu lấy được từ Zalo Web
    posted_at       TIMESTAMPTZ,
    sender          TEXT,
    caption         TEXT,                           -- vd '8412-10/12'
    image_path      TEXT NOT NULL,                  -- file ảnh đã tải về
    image_sha256    TEXT UNIQUE NOT NULL,           -- chặn đọc lại cùng 1 ảnh
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Kết quả R1 theo TỪNG ẢNH (1 ảnh = 1 trang). Adapter gom các trang cùng số phiếu thành 1 dòng phieu.
CREATE TABLE r1_pages (
    id              SERIAL PRIMARY KEY,
    zalo_message_id INT NOT NULL UNIQUE REFERENCES zalo_messages(id),
    so_phieu        TEXT,
    page_number     INT,
    total_pages     INT,
    triage          TEXT NOT NULL,                  -- ACCEPT / IGNORE / FLAG_NO_SEAL / HOLD_REVIEW (của R1)
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','assembled','superseded','ignored','review')),
    result          JSONB NOT NULL,                 -- R1ExtractionResult đầy đủ
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ON r1_pages (so_phieu);

CREATE TABLE phieu (
    id                  SERIAL PRIMARY KEY,
    zalo_message_id     INT NOT NULL REFERENCES zalo_messages(id),
    phieu_no            TEXT UNIQUE,                -- "Số Phiếu" in trên phiếu (chặn 1 phiếu gửi 2 lần)
    delivery_note       TEXT,
    supplier            TEXT,
    store_code          TEXT,                       -- đọc từ ảnh (đối chiếu với caption)
    delivery_date       DATE,
    caption_store_code  TEXT,
    caption_date        DATE,
    has_seal            BOOLEAN,                    -- có dấu "ĐÃ NHẬN HÀNG"
    seal_po_no          TEXT,
    seal_date           DATE,
    seal_has_signature  BOOLEAN,
    status              TEXT NOT NULL DEFAULT 'extracted'
                        CHECK (status IN ('extracted','needs_review','confirmed','rejected')),
    review_reasons      TEXT[] NOT NULL DEFAULT '{}',
    extraction          JSONB NOT NULL,             -- JSON đầy đủ model trả về
    model               TEXT,
    pdf_path            TEXT,                       -- bản PDF để gửi FreshMart+
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (zalo_message_id)
);

CREATE TABLE phieu_lines (
    id          SERIAL PRIMARY KEY,
    phieu_id    INT NOT NULL REFERENCES phieu(id) ON DELETE CASCADE,
    item_id     INT REFERENCES items(id),
    item_code   TEXT,                               -- "Mã hàng" FreshMart+
    item_text   TEXT NOT NULL,
    unit        TEXT,
    qty_raw     TEXT,                               -- số in trên phiếu, vd '8,450' (dấu phẩy thập phân)
    qty_ordered NUMERIC(12,3),
    qty_received NUMERIC(12,3)
);

-- Phiếu <-> PO là nhiều-nhiều (1 phiếu nhiều PO, 1 PO giao nhiều lần)
CREATE TABLE phieu_po_links (
    phieu_id    INT  NOT NULL REFERENCES phieu(id) ON DELETE CASCADE,
    po_no       TEXT NOT NULL,
    link_source TEXT NOT NULL CHECK (link_source IN ('printed_on_phieu','inferred','manual')),
    PRIMARY KEY (phieu_id, po_no)
);

-- ============ R2: KẾT QUẢ ĐỐI CHIẾU ============

CREATE TABLE match_results (
    id          SERIAL PRIMARY KEY,
    po_no       TEXT NOT NULL,
    run_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    outcome     TEXT NOT NULL CHECK (outcome IN ('MATCH','AUTO_CORRECT','HOLD')),
    diffs       JSONB NOT NULL DEFAULT '[]',        -- [{item, amis, portal, phieu, rule}]
    resolved_by TEXT,                               -- ai quyết khi HOLD
    resolved_at TIMESTAMPTZ
);
CREATE INDEX ON match_results (po_no);

-- ============ HÀNG ĐỢI DUYỆT (human-in-the-loop) ============

CREATE TABLE approvals (
    id              SERIAL PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN
                    ('issue_invoice','send_invoice_email','send_phieu_email','correct_amis_order','hold_decision','alert_obs')),
    idempotency_key TEXT UNIQUE NOT NULL,           -- vd 'issue_invoice:PO123'
    payload         JSONB NOT NULL,
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','approved','rejected','executed','failed','superseded')),  -- superseded = dữ liệu đổi, đề xuất cũ không còn đúng
    requested_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_by      TEXT,
    decided_at      TIMESTAMPTZ,
    executed_at     TIMESTAMPTZ,
    error           TEXT
);

-- ============ HOÁ ĐƠN & CÔNG NỢ (R2 xuất, R4 nhắc, R5 gạch nợ) ============

CREATE TABLE invoices (
    id              SERIAL PRIMARY KEY,
    invoice_no      TEXT UNIQUE,                    -- số hoá đơn AMIS sau khi xuất
    po_no           TEXT UNIQUE NOT NULL,           -- 1 PO -> tối đa 1 hoá đơn (chặn xuất 2 lần)
    client_id       INT NOT NULL REFERENCES clients(id),
    store_code      TEXT REFERENCES stores(store_code),
    order_date      DATE NOT NULL,
    issue_date      DATE,
    amount          NUMERIC(14,2) NOT NULL,
    paid_amount     NUMERIC(14,2) NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'draft'
                    CHECK (status IN ('draft','issued','partial','paid','cancelled'))
);

CREATE TABLE outbound_emails (
    id              SERIAL PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,           -- vd 'phieu_pdf:phieu=42'
    kind            TEXT NOT NULL CHECK (kind IN ('invoice','sealed_phieu','report','alert')),
    to_address      TEXT NOT NULL,
    subject         TEXT NOT NULL,
    attachment_path TEXT,
    status          TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft','approved','sent','failed')),
    sent_at         TIMESTAMPTZ
);

-- R4: hạn = ngày gốc + số ngày; ngày gốc = ngày đặt hàng hoặc cuối tháng, tuỳ khách
CREATE VIEW cong_no AS
SELECT i.*,
       c.name AS client_name,
       (CASE c.due_basis
            WHEN 'order_date'   THEN i.order_date
            WHEN 'end_of_month' THEN (date_trunc('month', i.order_date) + interval '1 month - 1 day')::date
        END + c.term_days) AS due_date,
       i.amount - i.paid_amount AS outstanding
FROM invoices i JOIN clients c ON c.id = i.client_id
WHERE i.status IN ('issued','partial');

-- ============ R3: BẢNG KÊ THANH TOÁN ============

CREATE TABLE bang_ke (
    id          SERIAL PRIMARY KEY,
    source_ref  TEXT UNIQUE NOT NULL,               -- message-id email của FreshMart+
    received_at TIMESTAMPTZ NOT NULL,
    file_path   TEXT,
    report      JSONB                               -- thiếu / thừa / lệch tiền
);

CREATE TABLE bang_ke_lines (
    id          SERIAL PRIMARY KEY,
    bang_ke_id  INT NOT NULL REFERENCES bang_ke(id) ON DELETE CASCADE,
    invoice_no  TEXT,
    amount      NUMERIC(14,2),
    raw         JSONB
);

-- ============ R5: SAO KÊ NGÂN HÀNG ============

CREATE TABLE bank_statements (
    id          SERIAL PRIMARY KEY,
    file_sha256 TEXT UNIQUE NOT NULL,               -- upload trùng file -> bỏ qua
    file_path   TEXT NOT NULL,
    uploaded_by TEXT,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE bank_txns (
    id              SERIAL PRIMARY KEY,
    statement_id    INT NOT NULL REFERENCES bank_statements(id),
    txn_ref         TEXT NOT NULL,                  -- mã giao dịch ngân hàng
    txn_date        DATE NOT NULL,
    amount          NUMERIC(14,2) NOT NULL,
    payer_name      TEXT,
    description     TEXT,
    client_id       INT REFERENCES clients(id),     -- NULL = chưa nhận ra người trả
    UNIQUE (txn_ref, txn_date, amount)
);

CREATE TABLE payer_aliases (
    id          SERIAL PRIMARY KEY,
    alias       TEXT UNIQUE NOT NULL,               -- tên trên sao kê
    client_id   INT NOT NULL REFERENCES clients(id),
    confirmed   BOOLEAN NOT NULL DEFAULT false      -- false = bot gợi ý, chờ người xác nhận
);
CREATE INDEX payer_aliases_trgm ON payer_aliases USING gin (alias gin_trgm_ops);

CREATE TABLE payment_allocations (
    bank_txn_id INT NOT NULL REFERENCES bank_txns(id),
    invoice_id  INT NOT NULL REFERENCES invoices(id),
    amount      NUMERIC(14,2) NOT NULL,
    PRIMARY KEY (bank_txn_id, invoice_id)
);

-- ============ VẬN HÀNH ============

CREATE TABLE job_runs (
    id          SERIAL PRIMARY KEY,
    routine     TEXT NOT NULL CHECK (routine IN ('R1','R2','R3','R4','R5')),
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    status      TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','failed')),
    stats       JSONB,
    error       TEXT
);

-- Ghi lại MỌI hành động của bot và của người: ai, làm gì, trước/sau
CREATE TABLE audit_log (
    id          BIGSERIAL PRIMARY KEY,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor       TEXT NOT NULL,                      -- 'bot:R2' hoặc 'minh'
    action      TEXT NOT NULL,
    entity      TEXT NOT NULL,
    entity_id   TEXT,
    before      JSONB,
    after       JSONB
);
