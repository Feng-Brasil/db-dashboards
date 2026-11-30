# Dashboards de banco de dados

Hub de dashboards de banco no Grafana. Cada assunto é um **módulo**, numa pasta em `modules/`, com os
próprios dashboards e, se precisar, os próprios serviços (coletor, banco de métricas) e datasources.
O Grafana é um só, compartilhado por todos os módulos: cada módulo aparece como uma pasta lá.

Para criar um módulo ou contribuir com um dashboard, veja o [CONTRIBUTING.md](CONTRIBUTING.md).

## Módulos

| Módulo | Pasta no Grafana | O que mostra | Responsável |
| --- | --- | --- | --- |
| [monitoring](modules/monitoring/README.md) | `Monitoring` | Monitoramento dos bancos dos clientes (RDS e Aurora) com o pgwatch: saúde, queries, tabelas, índices, baseline mensal | Lucas Fiorelli |

## Estrutura

```
docker-compose.yml        Grafana + include do compose de cada módulo
.env.example              variáveis do núcleo e de cada módulo (o .env real fica fora do git)
grafana/provisioning/
  dashboards/<modulo>.yml   pasta do módulo no Grafana
  datasources/<modulo>.yml  datasources do módulo
modules/<modulo>/         README, dashboards/ e o que mais o módulo precisar
modules/_template/        ponto de partida para um módulo novo
tools/check_panels.py     roda as queries de todos os painéis e lista os erros
```

## Requisitos

- Linux com Docker Engine e o plugin Docker Compose (2.20 ou mais novo, pelo `include`).
- Porta 3000 liberada para quem vai abrir o Grafana (rede interna / VPN).
- Os requisitos de cada módulo estão no README dele (disco, acesso de rede aos bancos).

## Subir

```bash
cp .env.example .env
# preencher as senhas no .env (ex.: python3 -c "import secrets; print(secrets.token_urlsafe(18))")
chmod 600 .env
docker compose up -d --build
```

Todos os serviços usam `restart: unless-stopped`: voltam sozinhos depois de um reboot, se o Docker
subir com a máquina. Os passos seguintes de cada módulo estão no README dele.

O nome do projeto Compose é fixo (`name: pgwatch-monitoring` no `docker-compose.yml`). Assim os
containers e os volumes (`pgwatch-monitoring_pgdata`, `pgwatch-monitoring_grafana-data`) têm o mesmo
nome em qualquer clone. Não mude esse nome numa instalação que já tem dados: o Docker criaria
volumes novos e vazios.

## Grafana

- **Endereço:** `http://<máquina>:3000`, login com `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD`.
  Acesso anônimo e cadastro livre ficam desligados.
- **Usuários:** Administration → Users and access → Users → New user.
  - **Viewer** só consulta.
  - **Editor** cria e edita dashboards e usa o Explore.
  - Para alguém editar só uma pasta, deixe a pessoa como Viewer e dê Edit na pasta (Folder actions → Manage permissions).
- **Dashboards dos módulos:** vêm dos arquivos do repositório e não salvam mudanças feitas na tela.
  Para mudar, edite o JSON e abra um PR. O Grafana relê os arquivos a cada 30 s.
- **Dashboards criados pela tela:** ficam no banco interno do Grafana (volume `grafana-data`), fora
  do git. Os que forem para ficar devem virar arquivo num módulo (veja o CONTRIBUTING).

## Manutenção

- **Conferir os painéis:** roda as queries de todos os dashboards pelo Grafana e lista os erros.
  `EMPTY` é normal em painel sem dados; `ERR` precisa de correção.
  ```bash
  GRAFANA_URL=http://localhost:3000 GRAFANA_AUTH=admin:<senha> python3 tools/check_panels.py <fonte>
  ```
  Para um módulo só, passe os arquivos: `... check_panels.py <fonte> modules/<modulo>/dashboards/*.json`.
- **Atualizar imagens:** trocar a tag no compose (`docker-compose.yml` ou `modules/<modulo>/compose.yml`)
  e `docker compose up -d`.
- **Atualizar a instalação:** `git pull` e `docker compose up -d`. Nunca use `down -v`, que apaga os volumes.
- **Renomear a pasta de um módulo:** trocar só o `folder:` do provider cria uma pasta nova vazia, e os
  dashboards continuam na antiga (o Grafana só move um dashboard quando o JSON dele muda). Em cada
  instalação que já existe, renomeie antes a pasta pela tela (Dashboards → pasta → editar o título)
  para o nome novo, e depois faça o `git pull`. Assim a pasta mantém as permissões e os dashboards
  criados pela tela dentro dela.

## Backup e migração para outra máquina

1. **Grafana:** usuários, permissões e os dashboards criados pela tela ficam no volume `grafana-data`.
   Com o Grafana parado, rode na raiz do repositório:
   ```bash
   docker compose stop grafana
   docker run --rm -v pgwatch-monitoring_grafana-data:/data -v "$PWD":/backup alpine tar czf /backup/grafana-data.tgz -C /data .
   docker compose start grafana
   ```
   Na máquina nova, antes do primeiro `up`:
   ```bash
   docker volume create pgwatch-monitoring_grafana-data
   docker run --rm -v pgwatch-monitoring_grafana-data:/data -v "$PWD":/backup alpine tar xzf /backup/grafana-data.tgz -C /data
   ```
2. **Módulos:** cada README explica o backup do módulo. O monitoring, por exemplo, faz `pg_dump` das
   fontes e da baseline.
3. **Na máquina nova:** clonar o repositório, copiar o `.env` e rodar `docker compose up -d --build`.
   Depois, restaurar os backups dos módulos.
