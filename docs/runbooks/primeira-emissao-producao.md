# Runbook — primeira emissão em produção

**Ligar a produção é ato da pessoa dona, por empresa e por modelo.** O motor nunca a liga sozinho, e nenhum passo daqui é
de agente ou automação: exigem certificado, credenciamento e decisão de negócio. Nota autorizada em produção é ato fiscal:
não se apaga, só se cancela ou corrige dentro das regras.

## 0. O que foi e o que não foi provado

Leia antes. `docs/ESTADO.md` e `docs/MATRIZ-CAPACIDADES.md` são a fonte de verdade.

- **Nenhum documento foi autorizado em produção (`tpAmb=1`).**
- O único retorno real de um autorizador é de uma NFS-e nacional em **Produção Restrita**, leiaute 1.01
  (`docs/REFERENCIAS.md` §15). O leiaute 1.02 não foi provado lá.
- NF-e, NFC-e, CT-e, CT-e OS, MDF-e e os demais modelos **transmitem e cancelam** pela `/v1` e, em simulação e homologação,
  pela `/v2`; os testes usam transporte simulado. Nenhuma SEFAZ autorizou nada deste motor.
- O `/v2` **não emite em produção**: com `ambiente: "producao"` responde `409 CAPACIDADE_INDISPONIVEL` até a homologação
  real. Produção sai pelas rotas `/v1`.
- Antes da produção, faça o teste em ambiente oficial de homologação: `docs/runbooks/teste-producao-restrita.md`
  (Produção Restrita da NFS-e) e, na SEFAZ, o ambiente de homologação da UF.

## 1. O que a empresa precisa ter

| Item | Onde |
|---|---|
| Certificado A1 ICP-Brasil do emitente, na validade | `POST /v1/me/certificados`; conferir `GET /v1/me/certificados/saude` |
| Credenciamento na SEFAZ da UF, por documento | portal da SEFAZ; `GET /v1/cadastro/credenciamento/{uf}` mostra o roteiro |
| Inscrição Estadual coerente com o CNPJ | cadastro estadual |
| NFS-e: situação do município | `GET /v1/municipios/{codigo_ibge}` (a palavra final por empresa é o preflight) |
| NFC-e: CSC da UF, para o QR Code da versão 2 (a versão 3 não usa CSC) | portal da SEFAZ da UF |
| Endereços oficiais carregados na instalação | `python -m scripts.importar_catalogo` (`docs/CATALOGO-FISCAL.md`) |
| Série e numeração | decisão fiscal da empresa; quem vem de outro sistema continua a sequência |

Sem endereço oficial para a UF e o ambiente, a resposta é `501 TRANSMISSAO_NAO_DISPONIVEL`; nada é enviado.

## 2. Ligar a produção

São **duas travas**, e as duas precisam estar abertas. A falta de qualquer uma recusa antes de abrir o certificado,
reservar número ou conectar.

1. **Modelo habilitado na empresa.** O operador da plataforma chama `PUT /v1/admin/tenants/{tenant_id}/producao` com
   `{"modelos": ["nfe"]}` (a lista substitui a anterior). Modelos: `nfe`, `nfce`, `cte`, `cteos`, `mdfe`, `bpe`, `bpe-tm`,
   `bpe-ta`, `nf3e`, `nfcom`, `nfag`, `nfgas`, `dce`, `nfse-nacional`, `nfse-municipal`, `integra-contador`. Sem isso:
   `AMBIENTE_PRODUCAO_NAO_HABILITADO`.
2. **Escopo `producao` na chave de API.** Só a plataforma concede: `POST /v1/admin/tenants/{tenant_id}/chave` com
   `escopos` contendo `producao` e `emissao`. Sem isso: `ESCOPO_INSUFICIENTE`.

Com `ENVIRONMENT=production`, a administração é por token de identidade com o papel `SUPER_ADMIN`
(`docs/SEGURANCA/admin-producao.md`).

Habilite só o modelo que vai emitir agora.

## 3. Preflight

`GET /v2/preflight?modelo=<modelo>&ambiente=<ambiente>&cnpj=<cnpj>` (com `uf` na NF-e e NFC-e, `municipio` na NFS-e). Só
lê: não reserva número, não abre o cofre, não envia nada. `GET /v2/capacidades` diz o que a instalação faz.

- **NFS-e:** use `modelo=nfse&ambiente=producao`. Ele confere as duas travas e a rota da emissão.
- **Demais modelos:** o preflight é do `/v2`, que não emite em produção; com `ambiente=producao` o item `ambiente` sempre
  falta. Use `ambiente=homologacao` para conferir certificado, credencial, série e cadastro, e confira as duas travas pelo
  passo 2.

Nenhum item em `falta` ou `pendente_confirmacao_oficial` deve sobrar. `acao_externa` é com a empresa (o motor não a vê).

## 4. Emitir a primeira nota

Use sempre `Idempotency-Key`. Comece por **uma** nota, de operação real e valor baixo.

### 4.1 NFS-e

- Configure `PUT /v1/me/config-fiscal` com `ambiente: "producao"`, o município, a série (`serie_dps`) e, se for o caso,
  `proximo_numero_dps`.
- Em produção, o parâmetro do município (aderente ou não ao Emissor Nacional) precisa estar **conferido em fonte
  oficial**; o operador registra data e fonte na configuração (não há rota). Sem isso, `NFSE_ROTA_INDEFINIDA`. MEI e
  ME/EPP do Simples (competência a partir de 2026-11) vão pelo Emissor Nacional sem depender disso.
- Emita por `POST /v1/emissoes` e confira por `GET /v1/emissoes/{invoice_id}`.
- **Leiaute 1.02:** a DPS de produção sai em 1.02 nos endereços `/v2` do Emissor Nacional (padrão de
  `NFSE_VERSAO_LEIAUTE_PRODUCAO`; `1.01` é escolha explícita). Nunca foi exercitado em produção (ADR 0017).
- Município com sistema próprio: só com cadastro em `municipios_nfse` marcado `homologado`. Hoje nenhuma prefeitura está
  cadastrada (`docs/NFSE-MUNICIPAL-ABRASF.md`).
- Os passos e a volta atrás da NFS-e nacional estão em `docs/NFSE-PRODUCAO-CHECKLIST.md`.

### 4.2 NF-e

`POST /v1/nfe/emitir` com `ambiente: "1"` (produção; `"2"` é homologação). Confira `GET /v1/nfe/{chave}/situacao`.

### 4.3 NFC-e

`POST /v1/nfce/emitir` com `ambiente: "1"`. `POST /v1/nfce/gerar` só gera e assina, sem transmitir.

### 4.4 CT-e, CT-e OS, CT-e Simplificado e MDF-e

`POST /v1/transportes/cte/emitir`, `POST /v1/transportes/cte-os/emitir`, `POST /v1/transportes/cte-simplificado/emitir`,
`POST /v1/transportes/mdfe/emitir`. As rotas sem `/emitir` (`POST /v1/transportes/cte`, `POST /v1/transportes/mdfe`) só
geram, em homologação.

### 4.5 Demais modelos

`POST /v1/bpe/emitir`, `POST /v1/nf3e/emitir`, `POST /v1/nfcom/emitir`, `POST /v1/nfag/emitir`, `POST /v1/nfgas/emitir`,
`POST /v1/dce/emitir`.

### 4.6 Se não houver resposta

Não emita de novo com outra chave. Consulte antes: `POST /v1/emissoes/{invoice_id}/reconciliar` (NFS-e),
`POST /v1/nfe/{chave}/reconciliar`, `POST /v1/nfce/{chave}/reconciliar`, e ver `docs/runbooks/emissao-travada.md`.

## 5. Contingência

Só com o motivo real (autorizador fora do ar): `docs/runbooks/autorizador-indisponivel.md`. NF-e (SVC e EPEC), NFC-e
(off-line), CT-e (SVC e off-line), MDF-e (off-line). A NFS-e não tem contingência neste motor.

- `GET /v1/contingencia` mostra o que está pendente e o prazo de cada um.
- `POST /v1/contingencia/{chave}/transmitir` envia o documento guardado, com a mesma chave; `POST /v1/contingencia/{chave}/epec`
  reenvia o EPEC da NF-e. Documento autorizado na SVC não se retransmite.
- NFC-e off-line: transmitir até o fim do primeiro dia útil seguinte.

Nenhuma contingência foi homologada com autorizador real.

## 6. Cancelar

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

## 7. Como parar

1. **Desligar a produção da empresa:** o operador chama `PUT /v1/admin/tenants/{tenant_id}/producao` com
   `{"modelos": []}`. Vale para toda transmissão nova; a homologação continua.
2. **Tirar o escopo da chave:** `POST /v1/me/rotacionar-chave` com `escopos` sem `producao`.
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
3. O impresso conferido (NFS-e: `GET /v1/emissoes/{invoice_id}/representacao`).
4. Data, UF, município, série e número no controle da empresa.

Sem os quatro, o estado é "tentou", não "emitiu".
