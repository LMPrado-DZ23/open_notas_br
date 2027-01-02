# Como contribuir

Obrigado pelo interesse. Este projeto lida com **documento fiscal**, então a regra
que vale acima das outras é: **não inventar**. Se algo não está confirmado contra a
documentação oficial, tem que estar marcado como tal.

Antes de escrever código, vale saber como decisões são tomadas: [`GOVERNANCE.md`](GOVERNANCE.md).
E o que já foi decidido como fora de escopo: [`docs/ESCOPO-NEGATIVO.md`](docs/ESCOPO-NEGATIVO.md).

## 1. Preparar o ambiente

Pré-requisitos: **Python 3.12+**, **Docker** (com Compose) e **git**.

```bash
git clone https://github.com/<seu-usuario>/open_notas_br.git
cd open_notas_br
git remote add upstream https://github.com/LMPrado-DZ23/open_notas_br.git
```

Há dois caminhos. Escolha um:

**Automático (recomendado na primeira vez)**

```bash
bash scripts/bootstrap_dev.sh
```

O script é idempotente: confere pré-requisitos, cria a venv, instala as dependências de
desenvolvimento, sobe o Compose, aplica as migrations e roda o `check_ci` uma vez.

**Manual**

```bash
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1
source .venv/bin/activate

python -m pip install -e ".[app,dev]"

# infraestrutura de teste (Postgres em 55434, Redis em 56379)
docker compose up -d postgres redis
cp .env.example .env        # ajuste se precisar
```

As migrations rodam no Compose pelo serviço `migrate`. Fora do Compose:

```bash
alembic upgrade head
```

O teste de backup e restore (`tests/test_backup_restore.py`) roda `pg_dump`/`pg_restore` de verdade. Eles vêm
do `PATH`, de `OPS_PG_BIN` (diretório do cliente PostgreSQL 16) ou de `OPS_PG_CONTAINER` (nome do contêiner do
banco); sem nenhum dos três, o script usa o contêiner Docker que publica a porta do banco de teste
(o `docker compose up -d postgres` acima já serve).

> **Nenhum certificado real é preciso para contribuir.** A suíte gera os seus. Na API com `NFSE_ADAPTER=mock` nada sai
> para a rede, mas o A1 continua exigido (a simulação assina e valida como o autorizador): gere um de teste com
> `python -m scripts.gerar_a1_de_teste --cnpj <CNPJ>`. Só a emissão em Produção Restrita (`tpAmb=2`) pede A1 real.

## 2. Rodar os testes e o gate

```bash
pytest                      # suíte completa
python -m scripts.check_ci  # as 9 verificações que o CI roda
```

O `check_ci` é a fonte de verdade do que o CI aceita: lint, formatação, tipagem,
segredos, dependências, contrato OpenAPI, manifesto dos 115 XSD, integridade dos XSD
e schema da DPS. **Se o `check_ci` passa, o CI passa.**

### Receitas para rodar menos

Quando o ajuste é localizado, filtre em vez de rodar a suíte inteira em loop:

```bash
pytest tests/test_fase3_emissao.py -k emissao     # -k filtra testes pelo nome
pytest -x                                     # para no primeiro erro
pytest -q --lf                                # só os que falharam na última rodada
```

O caminho `tests/test_fase3_emissao.py` é um exemplo — troque pelo arquivo do ajuste
(para cancelamento, por exemplo, existem `tests/test_cancelamento.py` e
`tests/test_evento_cancelamento.py`). As receitas são só filtros do pytest: nenhuma
delas depende de serviço externo. **Antes do PR, o `check_ci` completo continua
obrigatório.**

Cobertura é piso de configuração, não sugestão: `fail_under = 100` com
`branch = true` no `pyproject.toml`. Um caminho novo sem teste falha o gate — e é
intencional.

## 3. Padrão de código

| Regra | Ferramenta | Comando |
|---|---|---|
| Lint | `ruff check` | `ruff check .` |
| Formatação | `ruff format` | `ruff format .` |
| Tipagem | `mypy` | `mypy app src` |
| Testes | `pytest` | `pytest -q` |

Convenções que o lint não pega:

- **Português** em nome de domínio fiscal (`nota`, `cancelamento`, `tomador`) e em
  mensagem de erro; inglês em nome de conceito técnico consagrado (`webhook`, `token`).
- **Docstring só onde explica decisão**, não onde repete a assinatura.
- **Comentário carrega o porquê**, nunca o quê — e cita a fonte quando a decisão é fiscal.

### Estrutura de pastas

O mapa completo, gerado do código, é [`docs/MAPA.md`](docs/MAPA.md): pastas, módulos, rotas e onde mexer por
documento fiscal. O resumo:

```
app/                    serviço (FastAPI): rotas, serviços, modelos, adaptadores
  api/v1/               uma rota por arquivo de recurso
  nfse/                 padrão nacional (DPS → SEFIN/ADN) e drivers ABRASF
  nfe/ cte/ mdfe/ ...   um pacote por documento fiscal
  tax/                  motor tributário (simulação e apuração)
  certificates/         cofre de certificado (AES-256-GCM) e assinatura
  core/                 configuração, métricas, resiliência, middleware
src/notasbr/            auditoria de XML, SDK Python e os XSD oficiais
tests/                  suíte; dados de teste em tests/fixtures/
docs/                   documentação; runbooks em docs/runbooks/
sources/oficiais/       fontes oficiais baixadas + manifest.yaml (hashes)
scripts/                check_ci, geração de painel/postman, bootstrap
```

### Onde entra código novo

- **Novo documento fiscal** → `app/<doc>/` com gerador + transporte + esquema, rota em
  `app/api/v1/`, XSD em `src/notasbr/schemas/<doc>-<versao>/`, e a fonte oficial
  registrada em `sources/manifest.yaml` **com hash**. Sem fonte, não entra.
- **Novo município** → o driver genérico ABRASF 2.04 está em `app/nfse/abrasf204/` e o município entra no cadastro
  (`municipios_nfse`); precisa de URL, leiaute e contrato com fonte oficial. Enquanto não houver, fica `[A VALIDAR]` e
  isolado — nunca no caminho principal.
- **Novo webhook** → `app/webhooks/`; assinatura HMAC-SHA256 com janela, repetição
  idempotente e registro na fila de retentativa. Há teste de HMAC que serve de modelo.

## 4. Abrir uma issue

Use os templates: [bug](.github/ISSUE_TEMPLATE/bug_report.yml) e
[melhoria](.github/ISSUE_TEMPLATE/feature_request.yml). Issue em branco está desabilitada
de propósito — o campo do adaptador (`mock` × real) e o de ambiente mudam a triagem.

**Falha de segurança não vai em issue.** Use o canal privado de [`SECURITY.md`](SECURITY.md).

## 5. Enviar um Pull Request

1. Branch a partir de `main`, com nome descritivo: `fix/dh-emi-fuso`, `feat/nfce-csc`.
2. Commits em **Conventional Commits** (veja abaixo).
3. PR preenchido com o [template](.github/PULL_REQUEST_TEMPLATE.md) — inclusive o
   checklist e a saída real do `check_ci`.
4. Um PR resolve um assunto. Se precisar de "e também", provavelmente são dois PRs.

### Política de commits

```
tipo(escopo): descrição no imperativo, em minúscula, sem ponto final
```

Tipos: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `chore`, `ci`, `build`.
`!` marca quebra de compatibilidade (`feat(api)!: remove campo X`).

O tipo é o que define o próximo número de versão: `feat!` → major, `feat` → minor,
`fix`/`docs`/`chore` → patch. Por isso a mensagem importa — ver [`GOVERNANCE.md`](GOVERNANCE.md).

## 6. Regras de contribuição

1. **Transparência obrigatória.** Toda referência a endpoint, código de erro, layout
   ou regra fiscal precisa de etiqueta:
   - `[CONFIRMADO]` — verificado contra fonte oficial (cite qual).
   - `[INFERIDO]` — inferência razoável (explique de onde veio).
   - `[A VALIDAR]` — depende de acesso ou validação que ainda não existe.

2. **`[A VALIDAR]` fica isolado.** Vai em adapter, dublê ou tabela substituível —
   nunca espalhado na lógica principal.

3. **Sem código incompleto.** Nada de `TODO`, `...` ou `raise NotImplementedError`
   como marcador de trabalho futuro na lógica principal. Se falta informação,
   documente o que falta e por quê.

4. **Sem segredo no repositório.** Nenhum `.pfx`, `.p12`, `.env`, token ou senha.
   Há teste que falha se aparecer.

5. **Teste o comportamento, não o inventário.** Um teste que afirma que uma lista
   tem 7 itens quebra a cada item novo sem indicar defeito. Prefira verificar o que
   o código garante.

6. **Controle negativo quando validar contrato.** Se você escreve um teste que diz
   "meu XML valida contra o XSD", inclua um caso que o schema *recusa* — senão o
   teste pode estar passando sem validar nada.

7. **Não baixe a régua para ficar verde.** Se um teste falha, corrija a causa. Ajustar
   a asserção, marcar `skip` ou reduzir cobertura para o gate passar é o único atalho
   que este projeto não aceita.

## 7. Onde é mais fácil ajudar

- **Novos tipos de evento**: o catálogo fica em `app/nfse/eventos_tipos.py` e já
  cobre os 16 do leiaute 1.01.
- **Municípios que não aderiram ao padrão nacional**: a integração municipal está
  como `[A VALIDAR]` e precisa de um adapter por padrão de prefeitura.
- **Guias de arrecadação (MAN/DNA, DAS)**: os provedores são determinísticos; falta
  a chamada real.
- **DACTE/DAMDFE**: o leiaute visual está `[A VALIDAR]` contra os MOC oficiais. O DANFE A4 foi conferido item a item
  (`docs/DECISOES.md`, 2026-12-28) e `tests/test_danfe_modelo.py` mede o PDF: é o padrão a seguir.
- **Exemplos e documentação**: `examples/` e `docs/integrations/` aceitam contribuição
  sem tocar em regra fiscal — é a porta de entrada mais segura.

## 8. Reportando problema fiscal

Se um documento foi gerado com dado errado, abra issue com:
- o XML gerado (pode anonimizar nome e documento do tomador),
- a etiqueta de confiança daquela parte do código,
- e o que a SEFIN respondeu, se houver.

Não cole certificado, senha ou dado pessoal de terceiro.

## 9. Código de conduta

Ao participar, você concorda com o [`CODE_OF_CONDUCT.md`](.github/CODE_OF_CONDUCT.md).

## 10. Licença

Ao contribuir você concorda em licenciar sua contribuição sob a licença MIT deste
repositório.
