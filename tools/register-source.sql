-- Example: register a monitored database (pgwatch database, as pgwatch). Edit, then run:
--   docker compose exec -T postgres psql -U pgwatch -d pgwatch < tools/register-source.sql
-- name is what appears in the Grafana "Database" selector: client-environment, no spaces.
-- preset_config: 'rds' for Amazon RDS, 'aurora' for Aurora PostgreSQL.
INSERT INTO pgwatch.source (name, connstr, preset_config, "group", custom_tags)
VALUES (
  'cliente-acme-prod',
  'postgresql://pgwatch:<senha>@<endpoint>:5432/<banco>?sslmode=require',
  'aurora',
  'acme',
  '{"cliente": "acme", "ambiente": "prod"}'
);
