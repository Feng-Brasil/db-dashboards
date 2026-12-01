# Módulo monitoring (pgwatch)

Coleta de métricas dos bancos PostgreSQL dos clientes (Amazon RDS e Aurora) com o pgwatch, e os
dashboards da pasta `pgwatch (postgres)` no Grafana. A documentação completa (métricas, dashboards,
análise de queries, baseline, revisão periódica e implantação nos clientes) está no Notion:
[Monitoramento PostgreSQL com pgwatch](https://app.notion.com/p/3fd5bcd8271880adaf8ed5b5eaa3579b).

Responsável: Lucas Fiorelli. Os comandos abaixo rodam na raiz do repositório.

## O que sobe

| Serviço | Imagem | Porta | Papel |
| --- | --- | --- | --- |
| `postgres` | `postgres:17` + `pg_cron` (build local) | `127.0.0.1:5432` | Bancos `pgwatch` (fontes, métricas, presets) e `pgwatch_metrics` (medições, schema `feng`) |
| `pgwatch` | `cybertecpostgresql/pgwatch:6.0.0` | `8080` | Coletor: lê os bancos monitorados e grava no `pgwatch_metrics`. UI web para cadastrar fontes |
| `pgwatch-init` | `postgres:17` (só o `psql`) | — | Roda uma vez a cada `up` os arquivos de `pgwatch/`: cadastra as métricas `db_stats_aurora` e `index_usage` e ajusta os presets `aurora` e `rds` |

Os 20 dashboards ficam em `dashboards/`, e o datasource `pgwatch-metrics` (role só leitura
`grafana_ro`) em `grafana/provisioning/datasources/monitoring.yml`, na raiz.

Na primeira subida, o Postgres cria os bancos, as roles `pgwatch` e `grafana_ro`, o schema `feng` e o
job mensal da baseline (`postgres/init`). O pgwatch cria as próprias tabelas de configuração e de
métricas ao conectar. Depois do `up`, confira:

```bash
docker compose logs pgwatch-init   # deve terminar com "db_stats_aurora.sql ok" e "index_usage.sql ok"
```

Se o build da imagem do Postgres travar no `apt-get` (rede lenta dentro do Docker, ex.: com VPN
ligada), gere a imagem pela rede da máquina e suba de novo:
`docker build --network host -t pgwatch-monitoring-postgres:17 modules/monitoring/postgres/ && docker compose up -d`.

## Requisitos

- Uns 10 GB de disco por banco monitorado (40 dias de retenção). Medido num cliente com ~300 tabelas: ~240 MB/dia.
- Acesso de rede da máquina à porta 5432 dos bancos monitorados.

## Cadastrar um banco monitorado

No banco do cliente (usuário master), conforme a seção "Implantação em clientes" da documentação:
`pg_stat_statements` no parameter group, `CREATE EXTENSION pg_stat_statements` e a role `pgwatch`
com `pg_monitor`.

Depois, aqui, pela UI do pgwatch (`http://<máquina>:8080`, aba Sources) ou por SQL:

```bash
# editar modules/monitoring/tools/register-source.sql (nome, connstr, preset) e rodar:
docker compose exec -T postgres psql -U pgwatch -d pgwatch < modules/monitoring/tools/register-source.sql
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
# portas no .env da raiz: TUNNEL_PORTS="15547 15540"  (ou passar na linha de comando)
modules/monitoring/tools/tunnels.sh start     # sobe os repasses
modules/monitoring/tools/tunnels.sh status    # RELAY = socat, TUNNEL = túnel do tsh em 127.0.0.1
modules/monitoring/tools/tunnels.sh stop      # derruba todos (ou só as portas passadas)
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
python3 modules/monitoring/tools/build_baseline_dash.py modules/monitoring/dashboards/6-baseline.json
```

## Crescimento anormal de tabelas

O dashboard `8. Crescimento anormal de tabelas` (usado na revisão mensal de riscos) junta todos os clientes e
lista as tabelas cujo maior ganho em um dia foi pelo menos 3 vezes o ganho diário normal delas (mediana) e
pelo menos 10 MB. Lê só a última coleta do `table_stats` de cada dia, pelo índice `(dbname, time)`; nada é
gravado. As cores dos clientes, o critério e o piso ficam no gerador:

```bash
python3 modules/monitoring/tools/build_table_growth_dash.py modules/monitoring/dashboards/
```

## Falhas e jobs instáveis

O dashboard `9. Falhas e jobs instáveis` mostra os jobs do `pg_cron` de todos os clientes que falharam, que
demoraram muito mais que o normal ou que pararam de rodar. Os dados vêm da métrica `cron_job_runs`
(`pgwatch/cron_job_runs.sql`, a cada 1 h nos presets `aurora` e `rds`).

O `pg_cron` roda num database separado; cada cliente tem um ETL que copia o `cron.job_run_details` para
`public.cron_job_run_details` no banco do cliente, e a métrica lê essa cópia. A role `pgwatch` precisa de
leitura nela, uma vez por cliente (`tools/grant-cron-monitor.sql`):

```sql
GRANT SELECT ON public.cron_job_run_details TO pgwatch;
```

Cliente sem a tabela ou sem o GRANT não aparece no dashboard (a coleta registra erro no log do pgwatch).
A cópia não tem o `cron.job`: o job é identificado pelo procedimento que o comando chama (o comando inteiro
não é guardado, porque pode ter credenciais) e um job desativado de propósito aparece como parado. O card
"Cópia do ETL atualizada há" mostra se o ETL está em dia.

O JSON é gerado por `tools/build_jobs_dash.py` (critérios e cores dos clientes ficam lá):

```bash
python3 modules/monitoring/tools/build_jobs_dash.py modules/monitoring/dashboards/
```

## Manutenção

- **Funções `feng`:** depois de mudar `feng/*.sql`, aplique de novo:
  `docker compose exec -T postgres psql -U pgwatch -d pgwatch_metrics < modules/monitoring/feng/baseline.sql`
- **Métricas e presets do pgwatch:** os arquivos de `pgwatch/` são aplicados pelo `pgwatch-init` a cada
  `docker compose up -d`.
- **Backup:** o `pgwatch_metrics` guarda o histórico das baselines (`feng.baseline`), que não dá para
  reconstruir, e o `pgwatch` guarda as fontes cadastradas. No mínimo:
  ```bash
  docker compose exec postgres pg_dump -U pgwatch -Fc pgwatch > pgwatch.dump
  docker compose exec postgres pg_dump -U pgwatch -Fc -t feng.baseline pgwatch_metrics > baseline.dump
  ```
- **Restaurar numa máquina nova** (depois do `docker compose up -d --build` lá):
  ```bash
  docker compose exec -T postgres pg_restore -U pgwatch -d pgwatch --clean --if-exists < pgwatch.dump
  docker compose exec -T postgres pg_restore -U pgwatch -d pgwatch_metrics --data-only < baseline.dump
  docker compose restart pgwatch
  ```
  As medições brutas não precisam ir: só valem por 40 dias e recomeçam na máquina nova.
