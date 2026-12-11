# NFS-e municipal pelo ABRASF 2.04

Município que **não** aderiu ao Emissor Nacional não autoriza a NFS-e pela SEFIN: a nota sai pelo
webservice da prefeitura. Este serviço liga o driver genérico ABRASF 2.04 (`app/nfse/abrasf204/`) ao
fluxo de emissão (`app/nfse/emissao_municipal.py`), pelas mesmas rotas do nacional.

> **Estado em 2026-12-11:** o mecanismo está completo e testado contra servidor local e retornos no
> leiaute oficial, mas o **cadastro versionado de municípios está vazio**
> ([`data/nfse-municipios-abrasf.json`](../data/nfse-municipios-abrasf.json)). Nenhuma fonte versionada
> confirma endpoint ABRASF 2.04 por ambiente para município não aderente. Hoje, toda emissão de rota
> municipal recusa com `NFSE_MUNICIPIO_SEM_REGISTRO` — de propósito: sem endpoint confirmado, nada é
> enviado. Nenhuma prefeitura foi exercitada.

## Quando a rota é municipal

A decisão é a de `app/nfse/roteamento.py` (`decidir_rota`), feita com a configuração fiscal do tenant:

1. ME/EPP do Simples com competência a partir de 2026-11 → **nacional** (obrigação legal);
2. parâmetro `aderenteEmissorNacional` não confirmado → bloqueio em produção, nacional fora dela;
3. município aderente → **nacional**;
4. município **não aderente**, parâmetro confirmado, contribuinte fora da obrigação → **municipal**.

Só no caso 4 a emissão consulta o registro `municipios_nfse`. Município aderente continua nacional mesmo
com registro ABRASF.

## O que configurar

| Onde | Campo | Para quê |
|---|---|---|
| `PUT /v1/me/config-fiscal` | `municipio_ibge`, `ambiente`, `aderente_emissor_nacional: false`, `serie_dps`, `inscricao_municipal`, `simples_nacional`, `optante_mei`, `cnae_principal` | município, ambiente, série e número do RPS, prestador |
| operação (sem rota) | `aderente_confirmado_em`, `aderente_fonte` | confirma o parâmetro municipal em fonte oficial |
| operação (sem rota) | `extra.item_lista_servico` | **obrigatório**: `ItemListaServico` (subitem da LC 116/2003). Não é derivado do código nacional |
| operação (sem rota) | `extra.exigibilidade_iss` (1–7), `extra.iss_retido` (true/false), `extra.incentivo_fiscal` (true/false) | **obrigatórios**: declarações do RPS, nunca presumidas. Exigibilidade 6 ou 7 exige `extra.numero_processo`; ISS retido exige tomador identificado e declara o tomador como responsável (`ResponsavelRetencao` 1) |
| operação (sem rota) | `extra.c_trib_mun`, `extra.regime_especial_tributacao` (1–6) | opcionais do RPS |
| `POST /v1/me/certificados` | A1 do **prestador** | assina RPS e pedido de cancelamento e abre o mTLS |
| `data/nfse-municipios-abrasf.json` + `python -m scripts.registrar_municipios_abrasf` | município, URL por ambiente com `fonte_id` do `sources/manifest.yaml` | quem atende a nota |

Regras do cadastro (o script recusa o arquivo inteiro se uma falhar): provedor `abrasf_2_04` e versão
`2.04`; código IBGE do catálogo versionado; URL `https`, sem host interno, com `fonte_id` registrado e
**host igual ao da fonte**. `homologado` nunca regride; produção exige `homologado`.

## Operações

| Operação | Rota | Operação ABRASF |
|---|---|---|
| emitir | `POST /v1/emissoes` (idempotente por `Idempotency-Key`) | `GerarNfse` (um RPS, síncrono) |
| emitir em lote | `POST /v1/lotes` | `GerarNfse` por linha |
| reconciliar desfecho ambíguo | `POST /v1/emissoes/{id}/reconciliar` e o varredor do worker | `ConsultarNfsePorRps` |
| cancelar | `POST /v1/emissoes/{id}/cancelamento` com `c_motivo` 1 a 5 (`tsCodigoCancelamentoNfse`) | `CancelarNfse` |
| consultar localmente | `GET /v1/emissoes/{id}` (traz o `CompNfse` em `xml_autorizado`) | — |

A NFS-e municipal **não tem chave de acesso**: `chave` é o identificador interno `NFSE-<IBGE>-<Número>`.

Garantias, na ordem do caminho nacional: idempotência antes de tudo; recusa por registro **antes** de abrir
o certificado; RPS montado e validado no XSD **antes** de reservar o número (recusa local não gasta
numeração); tomador com documento exige nome (`RazaoSocial` é obrigatória no 2.04); competência = data de
emissão, como a `dCompet` da DPS nacional; reconciliação trava a linha da fatura (duas reconciliações
simultâneas não gravam dois documentos); número do RPS pelo contador da configuração fiscal (o mesmo da DPS);
falha de transporte, retorno ilegível ou retorno que não corresponde ao pedido viram consulta por RPS
antes de qualquer conclusão — sem nota encontrada, a fatura fica `PROCESSANDO` com o evento
`timeout_ambiguo` e a reconciliação resolve depois. Recusa do município (`ListaMensagemRetorno`) responde
502 com os códigos do município e a fatura fica `REJEITADA`.

Transporte: `TransporteAbrasfDoTenant` (`app/nfse/abrasf204/transporte.py`), SOAP 1.1 com `SOAPAction`,
mTLS com o A1 ativo do tenant pelo mesmo ponto único do NF-e (`app/nfe/transporte_tenant.py`).

## O que não é suportado (e o erro que sai)

| Caso | Resposta |
|---|---|
| município sem registro / provedor sem driver / registro incompleto ou incompatível | 422 `NFSE_MUNICIPIO_SEM_REGISTRO`, `NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER`, `NFSE_REGISTRO_MUNICIPAL_INCOMPLETO`, `NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL`, com `pendencia` |
| produção em município não homologado | 422 `NFSE_MUNICIPIO_NAO_HOMOLOGADO` |
| município que exige usuário/senha de webservice | 422 `NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO`: o padrão 2.04 não define como enviar |
| certificado de outro CNPJ (procuração) | 409 `representação bloqueada (MUNICIPAL_SEM_PROCURACAO)`: o 2.04 não tem procurador |
| lote ABRASF (`RecepcionarLoteRps[Sincrono]`, `ConsultarLoteRps`) | não ligado: o lote ABRASF é tudo-ou-nada e o `/v1/lotes` é linha a linha com falha parcial |
| eventos do leiaute nacional (`/emissoes/{id}/eventos`) | 422: não existem no 2.04 |
| DANFSe (`/danfse`, `/representacao?formato=danfse`) | 422: o DANFSe nacional sairia em branco com o XML 2.04 |
| substituição de NFS-e, consulta por faixa/serviço prestado/tomado | não implementado no driver |

## Provas

- fluxo pela API, com dublê de transporte e retornos no leiaute oficial: `tests/test_nfse_emissao_municipal.py`;
- transporte real (mTLS) contra servidor HTTPS local que exige certificado: `tests/test_abrasf204_transporte_tenant.py`;
- cadastro versionado e sua aplicação: `tests/test_registrar_municipios_abrasf.py`;
- driver, montagem, assinatura, SOAP e retorno: `tests/test_abrasf204_*.py`.

Não exercitado: nenhuma prefeitura, nem em homologação. Transmissão oficial exige autorização do dono e
o contrato/credencial municipal (`docs/DEPENDENCIAS-DO-DONO.md`, D4).
