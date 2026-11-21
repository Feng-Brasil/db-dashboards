# Como contribuir

Qualquer pessoa pode criar um módulo novo ou adicionar dashboards num módulo existente. Toda mudança
entra por **branch + PR** no GitHub, revisado pelo responsável do módulo (está no README do módulo).

## Adicionar um dashboard num módulo

1. **Monte o dash pela tela do Grafana**, numa pasta de rascunho (ex.: `Rascunhos`), usando os
   datasources que já existem. Os dashs dos módulos não salvam pela tela, então não dá para editar
   direto na pasta do módulo.
2. **Exporte o JSON:** no dash, Export → Export as JSON → Download file (ou Copy to clipboard).
3. **Salve o arquivo** em `modules/<modulo>/dashboards/<nome>.json` e confira:
   - `metadata.name` (o `uid`) é único no Grafana inteiro e não muda depois: os links usam ele;
   - os painéis apontam para o datasource pelo uid (`"datasource": {"name": "<uid do datasource>"}`),
     nunca por um id numérico.
4. **Abra o PR.** Quando ele entrar e a instalação fizer `git pull`, o dash aparece na pasta do módulo
   em até 30 s.
5. **Rascunho:** se o arquivo manteve o `uid` do rascunho, o Grafana substitui o rascunho pelo arquivo
   e o leva para a pasta do módulo, sem precisar fazer nada. Se o `uid` mudou, apague o rascunho para
   não ficarem dois dashs iguais.

Para mudar um dash que já existe, edite o JSON. Também dá para usar "Save as" para uma cópia de
rascunho, editar pela tela, exportar e trocar o arquivo, mantendo o `uid` original.

## Criar um módulo

1. **Copie o modelo:** `cp -r modules/_template modules/<nome>` e preencha o README. Ele precisa dizer
   o que o módulo mostra, de onde vêm os dados e quem é o responsável. Acrescente o módulo na tabela
   do README da raiz.
2. **Crie a pasta no Grafana:** `grafana/provisioning/dashboards/<nome>.yml`.
   ```yaml
   apiVersion: 1
   providers:
     - name: <nome>
       orgId: 1
       folder: <título da pasta no Grafana>
       type: file
       allowUiUpdates: false
       updateIntervalSeconds: 30
       options:
         path: /var/lib/grafana/modules/<nome>/dashboards
   ```
3. **Datasource próprio (se precisar):** `grafana/provisioning/datasources/<nome>.yml`.
   ```yaml
   apiVersion: 1
   datasources:
     - name: <nome legível>
       uid: <nome>-<banco>            # estável: os dashboards referenciam este uid
       type: grafana-postgresql-datasource
       url: <host>:5432
       user: <usuário só leitura>
       secureJsonData:
         password: $<MODULO>_<BANCO>_PASSWORD
       jsonData:
         database: <banco>
         sslmode: require
       editable: false
   ```
   Depois:
   - acrescente a variável no `.env.example` (seção do módulo) e no `.env` da instalação;
   - repasse a variável no `environment` do serviço `grafana` do `docker-compose.yml`. Não use
     `env_file`, para o Grafana não receber as senhas dos outros serviços.
4. **Serviços próprios (se precisar):** coletor, banco de métricas etc. vão em
   `modules/<nome>/compose.yml`, e esse arquivo entra na lista `include` do `docker-compose.yml`:
   ```yaml
   include:
     - path: modules/<nome>/compose.yml
       env_file: .env
   ```
   Os caminhos relativos do `compose.yml` são resolvidos a partir da pasta do módulo. Use nomes de
   serviço e de volume que não colidam com os de outros módulos.

## Regras para datasources

- **Sempre com usuário só leitura** e, de preferência, apontando para uma réplica, não para o primário.
- **Todo Editor consulta todo datasource.** O Grafana gratuito não tem permissão por datasource, então
  qualquer Editor consegue rodar SQL livre (só leitura) em qualquer banco cadastrado. Cadastre só o
  que pode ser visto por todos os Editores.
- **Nunca coloque senha, host interno sensível ou dado de cliente no repositório.** Senha vai no `.env`.

## Convenções

- Títulos, descrições e textos dos dashboards em inglês; READMEs e documentação em português.
- O seletor de banco se chama `Database` (variável `dbname`, quando o módulo tiver vários bancos).
- Toda query tem um comentário curto quando a lógica não é óbvia (ex.: tratamento de reset de contadores).
- Antes do PR, rode o verificador numa instalação com dados e corrija qualquer `ERR`:
  ```bash
  GRAFANA_URL=http://localhost:3000 GRAFANA_AUTH=admin:<senha> \
    python3 tools/check_panels.py [<fonte>] [variavel=valor ...] modules/<modulo>/dashboards/*.json
  ```
