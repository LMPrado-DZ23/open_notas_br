# Primeira emissão em produção — checklist do dono

Este runbook é do **dono do negócio**, não do agente. Nenhum passo aqui é executável por automação: cada um
exige certificado, credencial estadual ou decisão de negócio. O agente prepara e verifica; o dono faz.

> **Estado do software:** `docs/ESTADO.md` é a fonte de verdade. NFS-e nacional está `PASS` para geração,
> assinatura, consulta e cancelamento, com **uma** autorização real em Produção Restrita. NF-e, CT-e e MDF-e
> geram e **assinam**, e **não transmitem** — não há rota de transmissão. NFC-e, contingência e representação
> por procuração estão `BLOCKED` com código de erro estável.

## 0. Antes de começar: o que precisa existir

| Item | Onde obter | Por que é do dono |
|---|---|---|
| Certificado A1 (ICP-Brasil) do emitente | Autoridade Certificadora | é a identidade jurídica da empresa; o segredo não passa por agente |
| Credenciamento na SEFAZ da UF | Portal da SEFAZ do estado | ato do contribuinte; o software não credencia ninguém |
| Inscrição Estadual ativa e coerente com o CNPJ | SEFAZ / cadastro estadual | dado cadastral do contribuinte |
| Habilitação no padrão nacional da NFS-e | Portal Nacional da NFS-e | depende do município ser aderente |
| CSC e `idToken` (**só NFC-e**) | Portal da SEFAZ da UF | hoje fora do escopo: NFC-e é `BLOCKED` |
| Série e numeração de DPS | decisão fiscal interna | o software reserva número no banco, mas a série é escolha do emitente |

Fontes oficiais usadas para esta lista (acesso em 2026-12-02):

- Portal Nacional da NF-e — <https://www.nfe.fazenda.gov.br/portal/principal.aspx> (manuais e XSD oficiais;
  é de lá que saem os pacotes versionados em `sources/`).
- Secretaria da Economia de Goiás, serviços de NF-e/CT-e —
  <https://goias.gov.br/economia/lista-de-servicos-da-receita-estadual-nota-fiscal-eletronica-nf-e-conhecimento-de-transporte-eletronico-ct-e/>
  (ponto de entrada do credenciamento no estado; o ato acontece no portal de documentos fiscais da SEFAZ-GO).

Se a UF não for Goiás, troque a referência acima pelo portal da SEFAZ correspondente. **Não** use este
documento como fonte de regra de outra UF.

## 1. NFS-e nacional — ambiente de Produção Restrita (homologação)

Este é o caminho que já tem prova real no repositório (`docs/REFERENCIAS.md` §15).

- [ ] **1.1** Confirmar que o município do emitente está no padrão nacional. Consulta local:
      `GET /v1/municipios/{codigo_ibge}`. Município fora do padrão → `MUNICIPIO_NAO_ADERENTE`.
- [ ] **1.2** Enviar o A1: `POST /v1/me/certificados` (multipart, campo `arquivo`, `senha`, `apelido`).
      Conferir `GET /v1/me/certificados/saude` — validade e dias restantes.
- [ ] **1.3** Configurar `PUT /v1/me/config-fiscal` com `ambiente: "homologacao"`,
      `municipio_ibge`, `uf`, `codigo_tributacao_nacional`, `serie_dps`, `aliquota_iss`.
- [ ] **1.4** Emitir **uma** nota de teste com valor baixo, pelo caminho real (sem mock):
      `POST /v1/emissoes` com `Idempotency-Key`.
- [ ] **1.5** Conferir a resposta: `status`, `chave`, e `GET /v1/emissoes/{id}` com `codigo_status`.
- [ ] **1.6** Guardar a evidência do `cStat` e da chave. Sem isso, "passou" é opinião.
- [ ] **1.7** Baixar a representação: `GET /v1/emissoes/{id}/representacao` (DANFSe) e conferir os dados.

Se qualquer passo falhar, **pare**. Não "ajuste" alíquota ou código de tributação para a nota passar: o erro
está no cadastro, e o software recusa em vez de inventar.

## 2. NFS-e nacional — produção (`tpAmb=1`)

Só depois de 1.1–1.7 estarem verdes **e** com o hábito de conferir `codigo_status`.

- [ ] **2.1** Repetir 1.1–1.3 apontando `ambiente: "producao"`.
- [ ] **2.2** Emitir uma nota real de valor mínimo, com serviço real e tomador real.
- [ ] **2.3** Conferir a autorização e **não** cancelar por esporte: o cancelamento em produção é ato fiscal.
- [ ] **2.4** Registrar a data da virada e a primeira chave autorizada em produção.

## 3. NF-e (modelo 55)

Hoje o software **gera e assina**; **não transmite**. A transmissão é do dono, pelo meio que ele já usa.

- [ ] **3.1** Credenciar o emitente na SEFAZ da UF (passo do dono, no portal do estado).
- [ ] **3.2** Ter A1 ativo no tenant (mesmo passo 1.2).
- [ ] **3.3** Gerar o XML: `POST /v1/nfe/gerar`. Guardar `chave` e `xml`.
- [ ] **3.4** Validar o XML no validador da SEFAZ **antes** de transmitir.
- [ ] **3.5** Transmitir pelo canal do dono. Este software não tem rota para isso e não vai ganhar uma por
      conveniência: transmissão exige credenciamento e responsabilidade do emitente.

O pedido de NF-e **não** aceita hoje (código de erro no contrato): IBS/CBS (`NFE_REFORMA_SEM_FONTE`),
modelo 65 (`NFCE_NAO_SUPORTADA` nessa rota), CSOSN/ST/IPI/PIS/COFINS/DIFAL (sem campo no gerador — fora do
contrato). Para geração local de NFC-e, use `POST /v1/nfce/gerar`; não há autorização ou transmissão.
Frete, seguro e outras despesas **entram** no total; frete > 0 exige modalidade diferente
de 9 ("sem ocorrência de transporte").

## 4. CT-e e MDF-e

- [ ] **4.1** Credenciamento específico do transportador na UF.
- [ ] **4.2** Gerar e assinar por `POST /v1/transportes/cte` e `/v1/transportes/mdfe` (devolvem XML, não
      transmitem).
- [ ] **4.3** Transmitir pelo canal do dono.

## 5. Como parar

- **Parar tudo:** `docker compose stop api worker` (o banco e o Redis podem ficar de pé).
- **Parar só a emissão:** `NFSE_ADAPTER=mock` (não emite) ou revogar a chave do tenant
  (`POST /v1/admin/tenants/{tenant_id}/revogar-chave`, quando `ADMIN_API_TOKEN` estiver configurado).
- **Parar um tenant específico:** a mesma rota, com `encerrar_vinculos=true`, encerra todas as chaves dele e as autorizações a
  outros consumidores. As chaves dos outros tenants seguem válidas.
- **Rollback de release:** voltar a imagem anterior no `docker compose` e rodar
  `python -m alembic downgrade -1` **só** se a migration nova for a causa (toda migration deste repositório
  tem teste upgrade → downgrade → upgrade).

## 6. Cancelamento — onde é permitido

| Documento | Cancelamento | Observação |
|---|---|---|
| NFS-e nacional | **permitido** (`POST /v1/emissoes/{id}/cancelamento`, `c_motivo` + `x_motivo`) | exige janela e motivo válidos; conferir `GET /v1/emissoes/cancelamento/motivos` |
| NF-e | **não há rota** | evento depende de transmissão, que não existe aqui |
| CT-e / MDF-e | **não há rota** | idem |

Cancelar é ato fiscal: faça no ambiente em que a emissão aconteceu. Cancelar em produção uma nota emitida
em homologação (ou o contrário) não existe.

## 7. O que **não** fazer

- Não ligar `ambiente: "producao"` para "ver se funciona". Produção Restrita existe para isso.
- Não editar XML assinado à mão: qualquer alteração invalida a assinatura.
- Não transmitir com certificado de terceiro ou procuração: bloqueado pelo ADR 0005.
- Não transmitir NFC-e: a rota `/v1/nfce/gerar` só gera/assina localmente e devolve `transmitido=false`.
- Não repetir emissão trocando a `Idempotency-Key` para "resolver" erro: isso cria documento novo.

## 8. Evidência mínima para considerar "primeira emissão feita"

1. `GET /v1/me/certificados/saude` mostrando A1 válido na data.
2. `GET /v1/emissoes/{id}` com `codigo_status` de autorização e a `chave`.
3. Representação em PDF conferida.
4. Data, UF, município, série e número registrados no controle interno do dono.

Sem esses quatro, o estado é "tentou", não "emitiu".
