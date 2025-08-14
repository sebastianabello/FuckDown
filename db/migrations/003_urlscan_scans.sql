CREATE TABLE IF NOT EXISTS urlscan_scans (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  ticket_id uuid NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
  scan_uuid uuid,                          -- el ID de urlscan
  status text NOT NULL DEFAULT 'pending',  -- 'pending' | 'ready' | 'error'
  visibility text NOT NULL DEFAULT 'public',
  submitted_at timestamptz NOT NULL DEFAULT now(),
  ready_at timestamptz,
  report_url text,                         -- https://urlscan.io/result/{scan_uuid}/
  screenshot_url text,                     -- https://urlscan.io/screenshots/{scan_uuid}.png
  result jsonb,                            -- JSON completo del resultado
  summary jsonb,
  error text
);

-- Opcional: evita duplicar escaneos muy seguidos por ticket
CREATE INDEX IF NOT EXISTS urlscan_scans_ticket_created_idx ON urlscan_scans (ticket_id, submitted_at DESC);
