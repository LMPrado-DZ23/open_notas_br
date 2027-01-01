# Runbook — primeira emissão em produção

**Ligar a produção é ato da pessoa dona, por empresa e por modelo.** O motor nunca a liga sozinho, e nenhum passo daqui é
de agente ou automação: exigem certificado, credenciamento e decisão de negócio. Nota autorizada em produção é ato fiscal:
não se apaga, só se cancela ou corrige dentro das regras.

## Como ler

Os blocos `http` são os pedidos, na ordem: primeira linha com método e rota, depois os cabeçalhos ou campos do
formulário e o corpo JSON. Troque o que está entre `<...>` e `{...}` e os dados de exemplo (o município é Goiânia,
5208707). O teste `tests/test_runbook_producao.py` executa todos esses blocos contra o motor com o autorizador de
dublê. O que está marcado **(sem execução no teste)** não foi exercitado por ele.

A chave vai no cabeçalho `X-API-Key`; nas rotas `/v1/admin/`, a credencial do operador da plataforma (com
`ENVIRONMENT=production`, token de identidade com o papel `SUPER_ADMIN`: `docs/SEGURANCA/admin-producao.md`).

## 0. O que foi e o que não foi provado

Leia antes. `docs/ESTADO.md` e `docs/MATRIZ-CAPACIDADES.md` são a fonte de verdade.

- **Nenhum documento foi autorizado em produção (`tpAmb=1`).**
- O único retorno real de um autorizador é de uma NFS-e nacional em **Produção Restrita**, leiaute 1.01
  (`docs/REFERENCIAS.md` §15). O leiaute 1.02 não foi provado lá.
- NF-e, NFC-e, CT-e, CT-e OS, MDF-e e os demais modelos **transmitem e cancelam** pela `/v1` e, em simulação e homologação,
  pela `/v2`; os testes usam transporte simulado. Nenhuma SEFAZ autorizou nada deste motor.
- O `/v2` **não emite em produção**: com `ambiente: "producao"` responde `409 CAPACIDADE_INDISPONIVEL` até a homologação
  real. Produção sai pelas rotas `/v1`.

## 1. O que a empresa precisa ter

| Item | Onde |
|---|---|
| Certificado A1 ICP-Brasil do emitente, na validade | passo 2.2 |
| Credenciamento na SEFAZ da UF, por documento | portal da SEFAZ; `GET /v1/cadastro/credenciamento/{uf}` mostra o roteiro |
| Inscrição Estadual coerente com o CNPJ | cadastro estadual |
| NFS-e: situação do município | passo 2.1 (a palavra final por empresa é o preflight) |
| NFC-e: CSC da UF, para o QR Code da versão 2 (a versão 3 não usa CSC) | portal da SEFAZ da UF |
| Endereços oficiais carregados na instalação | `python -m scripts.importar_catalogo` (`docs/CATALOGO-FISCAL.md`) |
| Série e numeração | decisão fiscal da empresa; quem vem de outro sistema continua a sequência |

Sem endereço oficial para a UF e o ambiente, a resposta é `501 TRANSMISSAO_NAO_DISPONIVEL`; nada é enviado.

## 2. Teste prévio em homologação (NFS-e na Produção Restrita)

Faça antes de ligar qualquer produção. Só prova algo com o autorizador de verdade: `NFSE_ADAPTER=sefin` (o padrão). Com
`mock` é simulação. Na SEFAZ (NF-e e os demais), o teste prévio é o ambiente de homologação da UF **(sem execução no
teste)**.

### 2.1 A cidade

```http
GET /v1/municipios/5208707
```

`emissao` tem de ser `nacional`. Município fora do Emissor Nacional segue `docs/NFSE-MUNICIPAL-ABRASF.md`.

### 2.2 Certificado

```http
POST /v1/me/certificados
arquivo: @certificado.pfx
senha: <SENHA_DO_CERTIFICADO>
apelido: a1
```

```http
GET /v1/me/certificados/saude
```

### 2.3 Configuração em homologação

`municipio_ibge`, `regime_tributario` e `simples_nacional` são obrigatórios; os demais são o que esta nota precisa.
Declare o regime real da empresa.

```http
PUT /v1/me/config-fiscal
{
  "municipio_ibge": "5208707",
  "uf": "GO",
  "ambiente": "homologacao",
  "aderente_emissor_nacional": true,
  "regime_tributario": 3,
  "simples_nacional": false,
  "codigo_tributacao_nacional": "010701",
  "serie_dps": "1",
  "aliquota_iss": 0.05
}
```

### 2.4 Preflight, emissão e conferência

Em homologação o preflight confere a série (e, na NFC-e, o CSC da versão 2) **de homologação**, não os de produção.

```http
GET /v2/preflight?modelo=nfse&ambiente=homologacao&cnpj=<CNPJ_DO_EMITENTE>&municipio=5208707
```

```http
POST /v1/emissoes
Idempotency-Key: teste-homologacao-0001
{"valor": "1.00", "descricao": "<descrição do serviço>", "ambiente": "homologacao"}
```

```http
GET /v1/emissoes/{invoice_id}
```

```http
GET /v1/emissoes/{invoice_id}/representacao?formato=danfse
```

Guarde o `cStat` e a chave: sem eles, "passou" é opinião. Depois cancele a nota de teste:

```http
POST /v1/emissoes/{invoice_id}/cancelamento
{"c_motivo": "1", "x_motivo": "Nota de teste da homologação"}
```

Se algo falhar, **pare**. Não ajuste alíquota ou código para a nota passar: o erro está no cadastro.

## 3. Ligar a produção

São **duas travas**, e as duas precisam estar abertas: o modelo habilitado na empresa e o escopo `producao` na chave. A
falta de qualquer uma recusa antes de abrir o certificado, reservar número ou conectar.

> **ATENÇÃO: trocar a chave principal derruba a anterior NA HORA.** `POST /v1/admin/tenants/{tenant_id}/chave` (passo
> 3.4) e `POST /v1/me/rotacionar-chave` não têm sobreposição. Toda integração que usa a chave antiga (o Brizu, o ERP, o
> painel) para de responder no mesmo instante. Faça o passo 3.1 antes.

### 3.1 Saída segura: dar à integração uma chave própria

Chave adicional não é afetada pela troca da principal. Crie uma com os escopos que a integração usa hoje, grave-a na
integração e confirme que ela responde **antes** do passo 3.4, com o último pedido abaixo.

```http
GET /v1/admin/tenants/{tenant_id}/chaves
```

```http
POST /v1/admin/tenants/{tenant_id}/chaves
{"nome": "integracao", "escopos": ["leitura", "emissao", "eventos"], "dias_validade": 365}
```

Confirme com a própria chave adicional, pela lista de emissões. O `200` basta; não use a rota dos dados da conta
(`GET /v1/me`), que responde `403` a toda chave adicional.

```http
GET /v1/emissoes?limite=1
X-API-Key: <CHAVE_DA_INTEGRACAO>
```

Os dois campos `escopos` e `dias_validade` são obrigatórios. Chave adicional **não** recebe `producao` e não administra
certificado, CSC nem webhook (este só com o escopo `webhook`): integração que precisa disso, ou que já emite em
produção, usa a principal, e a troca dela tem de ser combinada com hora marcada.

### 3.2 Habilitar o modelo

A lista substitui a anterior. Habilite só o que vai emitir agora. Modelos: `nfe`, `nfce`, `cte`, `cteos`, `mdfe`, `bpe`,
`bpe-tm`, `bpe-ta`, `nf3e`, `nfcom`, `nfag`, `nfgas`, `dce`, `nfse-nacional`, `nfse-municipal`, `integra-contador`.

```http
PUT /v1/admin/tenants/{tenant_id}/producao
{"modelos": ["nfse-nacional"]}
```

### 3.3 Configuração de produção

Os mesmos campos do passo 2.3, com `ambiente: "producao"`. `aderente_emissor_nacional` tem de ser `true` para a nota
sair pelo Emissor Nacional: omitido, vale `false` e a emissão é procurada na rota municipal. Para a numeração, use
`serie_dps` e, vindo de outro sistema, `proximo_numero_dps`.

```http
PUT /v1/me/config-fiscal
{
  "municipio_ibge": "5208707",
  "uf": "GO",
  "ambiente": "producao",
  "aderente_emissor_nacional": true,
  "regime_tributario": 3,
  "simples_nacional": false,
  "codigo_tributacao_nacional": "010701",
  "serie_dps": "1",
  "aliquota_iss": 0.05
}
```

Em produção o parâmetro do município precisa estar **conferido em fonte oficial**: o operador grava
`aderente_confirmado_em` e `aderente_fonte` na configuração. **Não há rota para isso (sem execução no teste).** Sem
isso, `NFSE_ROTA_INDEFINIDA`. MEI e ME/EPP do Simples (competência a partir de 2026-11) vão pelo Emissor Nacional sem
depender disso.

### 3.4 Chave principal com `producao`

Só a plataforma concede. Leia o aviso do começo desta seção. Os dois campos são obrigatórios. `leitura` é o que permite
o preflight, a consulta e o impresso; inclua também os escopos que a principal tinha e você ainda usa.

```http
POST /v1/admin/tenants/{tenant_id}/chave
{"escopos": ["leitura", "emissao", "producao"], "dias_validade": 90}
```

A resposta mostra a chave uma única vez. Guarde-a no cofre de segredos.

## 4. Preflight de produção

```http
GET /v2/preflight?modelo=nfse&ambiente=producao&cnpj=<CNPJ_DO_EMITENTE>&municipio=5208707
```

Nenhum item em `falta` ou `pendente_confirmacao_oficial` deve sobrar. `acao_externa` é com a empresa (o motor não a vê).
Só lê: não reserva número, não abre o cofre, não envia nada.

Nos demais modelos o preflight é do `/v2`, que não emite em produção: com `ambiente=producao` o item `ambiente` sempre
falta. Confira-os com `ambiente=homologacao` e as duas travas pela seção 3 **(sem execução no teste)**.

## 4.1 A primeira nota: NFS-e

Use sempre `Idempotency-Key`. Comece por **uma** nota, de operação real, com o valor e o serviço reais.

```http
POST /v1/emissoes
Idempotency-Key: producao-primeira-nota-0001
{"valor": "1.00", "descricao": "<descrição do serviço>", "ambiente": "producao"}
```

```http
GET /v1/emissoes/{invoice_id}
```

```http
GET /v1/emissoes/{invoice_id}/representacao?formato=danfse
```

Cancelar a nota de produção é ato fiscal: só com motivo real, dentro do prazo do município.

```http
POST /v1/emissoes/{invoice_id}/cancelamento
{"c_motivo": "1", "x_motivo": "<motivo real do cancelamento>"}
```

```http
GET /v1/emissoes/{invoice_id}
```

- **Leiaute 1.02:** a DPS de produção sai em 1.02 nos endereços `/v2` do Emissor Nacional (padrão de
  `NFSE_VERSAO_LEIAUTE_PRODUCAO`; `1.01` é escolha explícita). Nunca foi exercitado em produção (ADR 0017).
- Município com sistema próprio: só com cadastro em `municipios_nfse` marcado `homologado`. Hoje nenhuma prefeitura está
  cadastrada (`docs/NFSE-MUNICIPAL-ABRASF.md`).
- Os passos e a volta atrás da NFS-e nacional estão em `docs/NFSE-PRODUCAO-CHECKLIST.md`.

## 4.2 Os outros documentos (sem execução no teste)

| Documento | Emitir | Observação |
|---|---|---|
| NF-e | `POST /v1/nfe/emitir` com `ambiente: "1"` (`"2"` é homologação) | conferir `GET /v1/nfe/{chave}/situacao` |
| NFC-e | `POST /v1/nfce/emitir` com `ambiente: "1"` | `POST /v1/nfce/gerar` só gera e assina |
| CT-e, CT-e OS, CT-e Simplificado, MDF-e | `POST /v1/transportes/cte/emitir`, `POST /v1/transportes/cte-os/emitir`, `POST /v1/transportes/cte-simplificado/emitir`, `POST /v1/transportes/mdfe/emitir` | as rotas sem `/emitir` só geram, em homologação |
| BP-e, NF3e, NFCom, NFAg, NFGás, DC-e | `POST /v1/bpe/emitir`, `POST /v1/nf3e/emitir`, `POST /v1/nfcom/emitir`, `POST /v1/nfag/emitir`, `POST /v1/nfgas/emitir`, `POST /v1/dce/emitir` | |

## 4.3 Se não houver resposta (sem execução no teste)

Não emita de novo com outra chave. Consulte antes: `POST /v1/emissoes/{invoice_id}/reconciliar` (NFS-e),
`POST /v1/nfe/{chave}/reconciliar`, `POST /v1/nfce/{chave}/reconciliar`, e ver `docs/runbooks/emissao-travada.md`.

## 5. Contingência (sem execução no teste)

Só com o motivo real (autorizador fora do ar): `docs/runbooks/autorizador-indisponivel.md`. NF-e (SVC e EPEC), NFC-e
(off-line), CT-e (SVC e off-line), MDF-e (off-line). A NFS-e não tem contingência neste motor.

- `GET /v1/contingencia` mostra o que está pendente e o prazo de cada um.
- `POST /v1/contingencia/{chave}/transmitir` envia o documento guardado, com a mesma chave; `POST /v1/contingencia/{chave}/epec`
  reenvia o EPEC da NF-e. Documento autorizado na SVC não se retransmite.
- NFC-e off-line: transmitir até o fim do primeiro dia útil seguinte.

Nenhuma contingência foi homologada com autorizador real.

## 6. Cancelar (a tabela não é executada pelo teste)

Cancele no mesmo ambiente em que emitiu. O prazo é do autorizador, que decide; a coluna diz o que o motor sabe.

| Documento | Rota | Prazo e fonte |
|---|---|---|
| NFS-e | `POST /v1/emissoes/{invoice_id}/cancelamento` (motivos em `GET /v1/emissoes/cancelamento/motivos`) | do município (regra E0822 do Emissor Nacional); o motor não o conhece |
| NF-e | `POST /v1/nfe/{chave}/cancelar` | 24 h (Ajuste SINIEF 07/05, cláusula 12). O `/v2` recusa fora do prazo; a `/v1` envia e a SEFAZ decide |
| NFC-e | `POST /v1/nfce/{chave}/cancelamento` | conferido pela SEFAZ da UF; o motor não guarda o número |
| NFC-e por substituição | `POST /v1/nfce/{chave}/cancelamento-substituicao` | 168 h (NT 2018.004, regra 2P12-18; a UF pode reduzir). O motor recusa fora |
| CT-e, CT-e OS, CT-e Simplificado | `POST /v1/transportes/cte/{chave}/cancelar`, `POST /v1/transportes/cte-os/{chave}/cancelar` | 168 h (Ajuste SINIEF 09/2007, cláusula 14ª; MOC CT-e 4.00 §6.2.1). O motor avisa e envia |
| MDF-e | `POST /v1/transportes/mdfe/{chave}/cancelar` | 24 h, sem encerramento nem circulação registrada (MOC MDF-e 3.00b), conferido pela SEFAZ. Viagem feita se **encerra**: `POST /v1/transportes/mdfe/{chave}/encerrar` |
| DC-e | `POST /v1/dce/{chave}/cancelar` | 24 h (Manual DC-e); o autorizador pode aceitar fora (155) |
| BP-e | `POST /v1/bpe/{chave}/eventos` | conferido pelo autorizador |
| NF3e, NFCom, NFAg, NFGás | `POST /v1/nf3e/{chave}/cancelar`, `POST /v1/nfcom/{chave}/cancelar`, `POST /v1/nfag/{chave}/cancelar`, `POST /v1/nfgas/{chave}/cancelar` | conferido pelo autorizador |

Numeração de NF-e que não virou documento se inutiliza: `POST /v1/nfe/inutilizacao`.

## 7. Como parar (sem execução no teste)

1. **Desligar a produção da empresa:** o operador chama `PUT /v1/admin/tenants/{tenant_id}/producao` com
   `{"modelos": []}`. Vale para toda transmissão nova; a homologação continua.
2. **Tirar o escopo da chave:** `POST /v1/me/rotacionar-chave` com `escopos` sem `producao`. A chave atual cai na hora
   (aviso da seção 3).
3. **Suspeita de vazamento:** o operador chama `POST /v1/admin/tenants/{tenant_id}/revogar-chave` (com
   `encerrar_vinculos=true`, também as autorizações a outros consumidores).
4. **Parar a instalação:** `docker compose stop api worker`.

O que já foi autorizado não volta: só cancelamento ou correção, dentro dos prazos.

## 8. O que nunca fazer

- Ligar a produção "para ver se funciona": para isso existe a homologação.
- Emitir em produção nota de teste, com tomador, valor ou serviço inventado.
- Repetir a emissão com outra `Idempotency-Key` para "resolver" erro ou silêncio: cria outro documento.
- Editar XML assinado.
- Ajustar alíquota ou código para a nota passar: o erro está no cadastro.
- Colocar certificado, senha, CSC ou chave de API em documento, log ou conversa.

## 9. Evidência da primeira emissão

1. `GET /v1/me/certificados/saude` com o A1 válido na data.
2. A consulta do documento com a situação autorizada, o protocolo e a chave.
3. O impresso conferido (NFS-e: passo 4.1, com `formato=danfse`).
4. Data, UF, município, série e número no controle da empresa.

Sem os quatro, o estado é "tentou", não "emitiu".
