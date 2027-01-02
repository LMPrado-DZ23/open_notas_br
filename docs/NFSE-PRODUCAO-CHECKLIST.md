# NFS-e nacional em produção (`tpAmb=1`) — checklist do dono

Curto de propósito. Ligar a produção é decisão do dono (D6 em `DEPENDENCIAS-DO-DONO.md`); o motor nunca a liga
sozinho. Nada aqui traz dado real: CNPJ, certificado, senha e chave ficam com o dono e no cofre, nunca em
documento.

## 1. O que o dono precisa ter

- [ ] **Certificado A1** ICP-Brasil do prestador, dentro da validade, enviado em `POST /v1/me/certificados`.
      Conferir `GET /v1/me/certificados/saude` (dias restantes).
- [ ] **Habilitação no Emissor Nacional** do prestador no município emissor (Portal Nacional da NFS-e). Se quem
      assina não é o prestador, **procuração eletrônica** vigente (ADR-016), registrada pelo operador; não há rota
      pública para cadastrá-la.
- [ ] **Uma emissão real em Produção Restrita** (`ambiente: "homologacao"`) com `cStat` 100 guardado, como manda o
      seção 2 de `docs/runbooks/primeira-emissao-producao.md`.
- [ ] **Parâmetro do município conferido em fonte oficial** (Painel Municipal): aderente ou não ao Emissor
      Nacional. O operador registra a data e a fonte da conferência na configuração fiscal; sem isso, em produção
      a emissão é recusada (`NFSE_ROTA_INDEFINIDA`).

## 2. O que o dono precisa decidir

| Decisão | Onde vira configuração | Padrão |
|---|---|---|
| Ligar a produção da NFS-e nacional para **este** tenant | operador: `PUT /v1/admin/tenants/{id}/producao` com `{"modelos": ["nfse-nacional"]}` | desligada |
| Dar à chave de API o escopo `producao` | operador: `POST /v1/admin/tenants/{id}/chave` com `escopos` incluindo `leitura` e `producao`, e `dias_validade` (os dois campos são obrigatórios). **A chave principal anterior para na hora da troca**: antes dela, siga a seção 3.1 de `docs/runbooks/primeira-emissao-producao.md`. A própria chave só mantém o escopo na rotação se já o tem; pedir sem ter é `403 ESCOPO_INSUFICIENTE` | sem o escopo |
| Série da DPS (1 a 49999; a 70000 é do Emissor Web) e número inicial | `PUT /v1/me/config-fiscal` (`serie_dps`, `proximo_numero_dps`) com `ambiente: "producao"` | série 1 |
| Leiaute da DPS em produção (1.02, ou 1.01 enquanto o portal mantiver os endpoints antigos) | `NFSE_VERSAO_LEIAUTE_PRODUCAO` (ADR 0017) | 1.02 |
| Quem cancela e quem substitui nota em produção | processo interno; as rotas exigem a mesma chave com `producao` | — |

## 3. O que o motor confere sozinho, antes de transmitir

- **Trava de produção** (E9): sem `nfse-nacional` em `producao_modelos` **e** sem o escopo `producao` na chave,
  emissão, cancelamento, eventos e substituição em produção são recusados com `AMBIENTE_PRODUCAO_NAO_HABILITADO`
  ou `ESCOPO_INSUFICIENTE`, antes de abrir o certificado, reservar número ou chamar a SEFIN.
- **Rota**: município não aderente vai para a rota municipal ou é recusado com a pendência; parâmetro não
  conferido em produção é recusado.
- **Leiaute e endpoint**: a DPS sai na versão do endpoint e o cliente recusa documento de outra versão.
- **Certificado e representação**: certificado de outro CNPJ só com procuração vigente.
- **Conteúdo**: `cIndOp` no catálogo do Anexo VII e em vigência; regras locais da substituição (prazo, motivo,
  campos que não mudam).
- **Ambiguidade**: queda de rede deixa a fatura `PROCESSANDO` e a reconciliação consulta a DPS antes de qualquer
  reenvio; nada é reenviado às cegas.

## 4. Como voltar atrás

1. **Desligar a produção**: operador chama `PUT /v1/admin/tenants/{id}/producao` com `{"modelos": []}` (ou sem
   `nfse-nacional`). Vale na hora para toda transmissão nova; a homologação continua.
2. **Tirar o escopo**: `POST /v1/me/rotacionar-chave` com `escopos` **sem** `producao`; a chave anterior deixa de valer. Sem corpo, a nova
   herda os escopos da atual. Esta chave não volta a ter `producao` por conta própria: para religar sem trocar de chave,
   use o passo 1.
3. **O que já foi autorizado não volta**: nota em produção é ato fiscal. Corrigir é cancelar
   (`POST /v1/emissoes/{id}/cancelamento`) ou substituir (`POST /v1/emissoes/{id}/substituicao`), dentro dos
   prazos do município, nunca apagar registro.
4. **Fatura em `PROCESSANDO`** depois de desligar: reconciliar (`POST /v1/emissoes/{id}/reconciliar`) só
   consulta, não transmite DPS nova; continua permitido.

Fontes: `app/core/transmissao.py` (trava), `app/api/v1/admin.py` (`/producao`), ADR 0017 (leiaute),
`app/nfse/roteamento.py` (rota), `app/nfse/substituicao.py` (regras da substituição).
