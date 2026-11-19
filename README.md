# Monitoramento PostgreSQL (pgwatch + Grafana)

Coleta de métricas dos bancos PostgreSQL dos clientes (Amazon RDS e Aurora) e dashboards no Grafana.
A documentação completa (métricas, dashboards, análise de queries, baseline, revisão periódica e
implantação nos clientes) está no Notion: [Monitoramento PostgreSQL com pgwatch](https://app.notion.com/p/3fd5bcd8271880adaf8ed5b5eaa3579b).

## O que sobe

| Serviço | Imagem | Porta | Papel |
| --- | --- | --- | --- |
| `postgres` | `postgres:17` + `pg_cron` (build local) | `127.0.0.1:5432` | Bancos `pgwatch` (fontes, métricas, presets) e `pgwatch_metrics` (medições, schema `feng`) |
| `pgwatch` | `cybertecpostgresql/pgwatch:6.0.0` | `8080` | Coletor: lê os bancos monitorados e grava no `pgwatch_metrics`. UI web para cadastrar fontes |
| `pgwatch-init` | `postgres:17` (só o `psql`) | — | Roda uma vez a cada `up` os arquivos de `pgwatch/`: cadastra as métricas `db_stats_aurora` e `index_usage` e ajusta os presets `aurora` e `rds` |
| `grafana` | `grafana/grafana:13.1` | `3000` | Dashboards (18, pasta `pgwatch (postgres)`) |

Todos com `restart: unless-stopped`: voltam sozinhos depois de um reboot, se o Docker subir com a máquina.

## Requisitos

- Linux com Docker Engine e o plugin Docker Compose.
- Uns 10 GB de disco por banco monitorado (40 dias de retenção). Medido num cliente com ~300 tabelas: ~240 MB/dia.
- Acesso de rede da máquina à porta 5432 dos bancos monitorados.
- Porta 3000 liberada para quem vai abrir o Grafana (rede interna / VPN).

## Subir

```bash
cp .env.example .env
# preencher as senhas no .env (ex.: python3 -c "import secrets; print(secrets.token_urlsafe(18))")
chmod 600 .env
docker compose up -d --build
docker compose logs pgwatch-init   # deve terminar com "db_stats_aurora.sql ok" e "index_usage.sql ok"
```

Se o build da imagem do Postgres travar no `apt-get` (rede lenta dentro do Docker, ex.: com VPN
ligada), gere a imagem pela rede da máquina e suba de novo:
`docker build --network host -t pgwatch-monitoring-postgres:17 postgres/ && docker compose up -d`.

Na primeira subida, o Postgres cria os bancos, as roles `pgwatch` e `grafana_ro`, o schema `feng` e o
job mensal da baseline (`postgres/init`). O pgwatch cria as próprias tabelas de configuração e de
métricas ao conectar.

Grafana: `http://<máquina>:3000`, login com `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`.
Acesso anônimo e cadastro livre ficam desligados. Usuários: Administration → Users and access →
Users → New user, com papel **Viewer** para quem só consulta.

## Cadastrar um banco monitorado

No banco do cliente (usuário master), conforme a seção "Implantação em clientes" da documentação:
`pg_stat_statements` no parameter group, `CREATE EXTENSION pg_stat_statements` e a role `pgwatch`
com `pg_monitor`.

Depois, aqui, pela UI do pgwatch (`http://<máquina>:8080`, aba Sources) ou por SQL:

```bash
# editar tools/register-source.sql (nome, connstr, preset) e rodar:
docker compose exec -T postgres psql -U pgwatch -d pgwatch < tools/register-source.sql
```

- Preset `rds` para Amazon RDS, `aurora` para Aurora PostgreSQL. No `aurora`, o `stat_activity` roda a
  cada 60 s em vez de 30 s: o pgwatch manda as métricas de cada ciclo num lote só, com prazo igual ao
  ciclo (o menor divisor comum dos intervalos), e em banco grande o lote passava de 30 s e a coleta
  daquele ciclo se perdia (`timeout: context deadline exceeded` no log). E o `change_events` roda a
  cada 1 h em vez de 5 min: a detecção de mudanças roda fora do lote, com limite fixo de 60 s, e em
  banco grande travava as outras coletas da fonte por uns 2 min a cada execução.
- Os dois presets ganham a métrica `index_usage` (a cada 1 h), usada pelo dashboard `7. Index Usage`:
  o `index_stats` do pgwatch só traz uns 300 índices por banco (os maiores, os mais lidos e os mais
  usados), e quase nenhum índice sem uso entra nessa lista. A `index_usage` traz o número de scans e o
  tamanho de todos os índices.
- O nome da fonte é o que aparece no seletor `Database` do Grafana. Padrão: `cliente-ambiente`.
- O pgwatch relê as fontes a cada 2 minutos. Os gráficos aparecem a partir da segunda coleta.

### Fontes via túnel (Teleport)

Enquanto a máquina não acessa os bancos direto, as fontes passam por túneis do Teleport
(`tsh proxy db --tunnel --port=<porta> ...`), que só escutam em `127.0.0.1`, e o container não
enxerga o `127.0.0.1` da máquina. O `tools/tunnels.sh` repassa cada porta para a interface do Docker
(socat), e a connstr da fonte usa `host.docker.internal:<porta>`.

```bash
# portas no .env: TUNNEL_PORTS="15547 15540"  (ou passar na linha de comando)
tools/tunnels.sh start     # sobe os repasses
tools/tunnels.sh status    # RELAY = socat, TUNNEL = túnel do tsh em 127.0.0.1
tools/tunnels.sh stop      # derruba todos (ou só as portas passadas)
```

- Precisa do `socat` instalado. Os repasses não voltam sozinhos depois de um reboot: rodar o `start` de novo.
- O login do Teleport expira em algumas horas. Quando vence, a coleta das fontes via túnel para até
  o próximo `tsh login` (o status mostra `TUNNEL down` se o `tsh proxy` cair).
- O `pg_isready` não serve para testar o túnel (o Teleport recusa o usuário padrão). Use os gráficos ou
  os logs do pgwatch (`docker compose logs pgwatch`).

## Baseline

Gerada automaticamente no dia 1 de cada mês, às 00:30, pelo `pg_cron` (job `feng-baseline`). Para
gerar um mês à mão:

```bash
docker compose exec postgres psql -U pgwatch -d pgwatch_metrics \
  -c "SELECT feng.generate_baseline('<nome da fonte>', date '2026-11-01');"
```

O dashboard `6-baseline.json` é gerado por `tools/build_baseline_dash.py`:

```bash
python3 tools/build_baseline_dash.py grafana/dashboards/6-baseline.json
```

## Manutenção

- **Dashboards:** são provisionados por arquivo e não salvam mudanças feitas na tela. Edite o JSON em
  `grafana/dashboards/` (o Grafana relê a pasta a cada 30 s).
- **Funções `feng`:** depois de mudar `feng/*.sql`, aplique de novo:
  `docker compose exec -T postgres psql -U pgwatch -d pgwatch_metrics < feng/baseline.sql`
- **Backup:** o `pgwatch_metrics` guarda o histórico das baselines (`feng.baseline`), que não dá para
  reconstruir, e o `pgwatch` guarda as fontes cadastradas. No mínimo:
  ```bash
  docker compose exec postgres pg_dump -U pgwatch -Fc pgwatch > pgwatch.dump
  docker compose exec postgres pg_dump -U pgwatch -Fc -t feng.baseline pgwatch_metrics > baseline.dump
  ```
- **Conferir os painéis:** roda todas as queries dos dashboards pelo Grafana e lista os erros
  (`EMPTY` é normal em painel sem dados; `ERR` precisa de correção):
  `GRAFANA_URL=http://localhost:3000 GRAFANA_AUTH=admin:<senha> python3 tools/check_panels.py <fonte>`
- **Atualizar imagens:** trocar a tag no `docker-compose.yml` e `docker compose up -d`.

## Migrar para outra máquina

1. Na máquina antiga: os dois `pg_dump` acima.
2. Na nova: clonar o repositório, copiar o `.env` e `docker compose up -d --build`.
3. Restaurar as fontes e a baseline:
   ```bash
   docker compose exec -T postgres pg_restore -U pgwatch -d pgwatch --clean --if-exists < pgwatch.dump
   docker compose exec -T postgres pg_restore -U pgwatch -d pgwatch_metrics --data-only < baseline.dump
   docker compose restart pgwatch
   ```

As medições brutas não precisam ir: só valem por 40 dias e recomeçam na máquina nova.
