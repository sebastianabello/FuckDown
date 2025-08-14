CREATE INDEX IF NOT EXISTS ix_domains_active_first ON domains(active, first_seen);
CREATE INDEX IF NOT EXISTS ix_domains_active_last  ON domains(active, last_seen);
CREATE INDEX IF NOT EXISTS ix_domains_last_seen  ON domains(last_seen);