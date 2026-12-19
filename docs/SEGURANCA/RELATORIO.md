# Relatório de segurança — testes de ataque (E9)

**Data:** 2026-12-10 · **Agente:** claude · **Escopo:** API `/v1`, camada SOAP do autorizador, webhooks,
cota de emissão. Cada linha aponta o teste que prova; o que não foi provado está dito como tal.

## 1. BOLA/IDOR

| O quê | Prova |
|---|---|
| Toda rota `/v1` com identificador (caminho ou `chave`/`trace_id` na query) tem decisão de isolamento: dado público, plataforma (admin) ou caso de ataque. Rota nova sem decisão quebra a suíte | `tests/test_seguranca_bola.py::TestInventario` (lista gerada do app vivo; `include_in_schema=False` em `app/api` também quebra) |
| Para cada uma das 41 rotas de recurso de tenant: tenant B com chave de escopo completo, certificado e endpoints recebe **a mesma resposta** (status e corpo) para o id de A e para um id inexistente; rotas que buscam recurso local dão 404; nenhuma linha de A muda no banco | `tests/test_seguranca_bola.py::TestAtaque` (cenário em `tests/seguranca_rotas.py`) |
| Contraprova: o dono enxerga os próprios recursos | `TestAtaque::test_contraprova_o_dono_enxerga_os_proprios_recursos` |
| Chave de tenant não abre rota admin | `TestPlataforma` |

Resultado: nenhum vazamento entre tenants encontrado. Os testes por recurso anteriores
(`test_isolamento_recursos.py`, `test_isolamento_downloads.py`, `test_nfe_eventos_transmissao.py` etc.)
continuam valendo.

## 2. XML hostil

| O quê | Prova |
|---|---|
| **Corrigido:** a resposta do autorizador era desmontada (`soap.desenvelopar`/`extrair_falha`) com o parser padrão do lxml, que expande entidade interna; o intérprete recebia o elemento pronto e não via o `DOCTYPE`. Um retorno com `<!ENTITY ok "100">` e `<cStat>&ok;</cStat>` fazia `GET /v1/nfe/{chave}/situacao` responder autorizada. Agora `DOCTYPE` é recusado na porta, com parser sem entidade/DTD/rede | `tests/test_seguranca_xml_hostil.py::TestEnvelope`, `TestRotas::test_situacao_com_dtd_nao_autoriza_pela_entidade` |
| **Corrigido:** retorno fora do leiaute em `GET /v1/nfe|nfce/{chave}/situacao` e `POST /v1/nfe/{chave}/manifestar` dava **500**; agora 504 `AUTORIZADOR_INACESSIVEL` | `TestRotas::test_resposta_hostil_nao_vira_sucesso_nem_500` (6 rotas x DTD interno, entidade externa, bomba, raiz errada) |
| Upload de XML com XXE, bomba ou DTD em `POST /v1/representacoes` (4 formatos) é 422 sem eco do arquivo | `TestEntradaDoCliente` |
| XSW com assinatura **real** na verificação do `procNFe`: cópia assinada escondida com `ID`, `id` ou `Id` com prefixo não valida o `infNFe` adulterado | `TestXswNfe` |
| Já existia: `DOCTYPE` recusado em cada intérprete, XSW da NFS-e, bomba gzip do DF-e | `test_xsw_assinatura.py`, `test_nfeproc_verificacao_unit.py`, `test_nfe_dfe.py`, `test_xml_util.py` |

## 3. SSRF

| O quê | Prova |
|---|---|
| **Corrigido:** IPv4 em forma numérica (`2130706433`, `127.1`, `0x7f.0.0.1`, `0177.0.0.1`) passava como nome DNS; no glibc (Linux) resolve para `127.0.0.1` | `tests/test_seguranca_ssrf.py::TestLiteral` |
| **Corrigido:** só endereço global é destino (CGNAT `100.64/10`, metadata `100.100.100.200`, IPv6 com IPv4 embutido, `localhost.`) | `TestLiteral` |
| **Corrigido:** nome DNS que resolve para endereço interno é recusado na configuração e de novo na entrega | `TestResolucao`, `TestConfiguracaoPelaApi`, `TestEntrega::test_nome_que_passou_a_resolver_interno_nao_e_entregue` |
| **Corrigido:** `webhook_url` em `POST /v1/tenants` só checava o esquema | `TestConfiguracaoPelaApi::test_criacao_de_tenant_recusa_webhook_interno` |
| Redirect do destino para metadata não é seguido pelo cliente padrão da entrega | `TestEntrega::test_redirect_para_metadata_nao_e_seguido` |
| CEP/CNPJ: só alfanumérico chega ao caminho da URL do provedor; host fixo no código | `TestIdentificadorNaUrlDoProvedor` |
| URL de autorizador SEFAZ/SEFIN e de frete vem de tabela/configuração do operador, não do tenant | leitura de código; `test_webhook_destino.py`, `app/nfse/transport.verificar_destino` |

**DNS rebinding** entre a checagem e a conexão: fechado para webhook e LCR (`app/webhooks/service.transporte_de_saida`,
`tests/test_revogacao_contrato.py`), que conectam no endereço validado. Risco residual declarado: com proxy de saída no
ambiente, quem resolve o nome é o proxy.

## 4. Path traversal

Nenhum caminho de arquivo do `app/` é montado com entrada (inventário por leitura). Prova pela superfície:
toda rota `/v1` com parâmetro de caminho (enumerada do app vivo) e o `StaticFiles` do painel recebem seis
formas de traversal; nenhuma responde 2xx/5xx nem devolve conteúdo de arquivo —
`tests/test_seguranca_traversal.py`. Exceção documentada no teste: `GET /v1/cadastro/credenciamento/{uf}`
aceita UF livre e devolve o roteiro genérico constante, ecoando a UF.

## 5. Rate limit distribuído fail-closed

| O quê | Prova |
|---|---|
| **Corrigido:** a cota de emissão (`COTA_PADRAO`) contava em memória — com N réplicas o limite era N x 120/min, e com Redis fora a emissão seguia liberada. Agora conta no Redis | `tests/test_seguranca_ratelimit.py::TestCotaDeEmissaoDistribuida` |
| Redis **real** fora do ar (cliente apontando para porta fechada): `POST /v1/nfe/emitir` devolve 503 `LIMITADOR_INDISPONIVEL` sem transmitir; com o middleware ligado, rotas `/v1` devolvem 503 com `Retry-After`, `/health/live` continua 200 | `test_emissao_com_redis_fora_recusa_sem_transmitir`, `TestMiddlewareNoAppReal` |

Efeito colateral declarado: a emissão de NF-e/NFC-e passa a depender do Redis estar no ar (é a política
fail-closed). O middleware global continua desligado por padrão (`rate_limit_habilitado=False`, decisão F15).

## 6. mTLS na transmissão ao autorizador

| O quê | Prova |
|---|---|
| **Corrigido:** a dependência de transporte das rotas que falam com a SEFAZ (`nfe_emissao.obter_transporte`, usada por NF-e, NFC-e, CT-e e MDF-e, e as cópias em DF-e, manifestação e eventos RTC) devolvia `TransporteHTTP()` sem certificado de cliente — nenhuma chamada real autenticaria. Agora todas passam por um ponto único (`app/nfe/transporte_tenant.transporte_do_tenant`): A1 ativo **do tenant** pelo cofre, uso registrado em `certificado_usos`, `CERTIFICADO_AUSENTE`/`CERTIFICADO_VENCIDO` antes de qualquer conexão, verificação do servidor ligada | `tests/test_transporte_mtls.py` — servidor HTTPS local com `CERT_REQUIRED` e AC de teste, por família de rota: certificado recebido, ausência sem conexão, isolamento A/B |
| **Corrigido:** a `action` SOAP de cada serviço não chegava ao HTTP (`action=""`). Agora vai por chamada, tirada da entrada do registro de serviços (`ClienteSefaz.chamar(servico=...)`, §7), na versão SOAP do envelope | `test_rota_apresenta_certificado_do_tenant_e_action_do_servico`, `test_action_e_aplicada_por_chamada_no_mesmo_transporte` |
| **Corrigido:** erro de conexão/TLS/timeout do `httpx` escapava do `ClienteSefaz` como 500; agora é `ErroTransporte` → `AUTORIZADOR_INACESSIVEL` | `test_servidor_recusa_cliente_sem_certificado_e_rota_responde_504`, `test_falha_de_conexao_do_httpx_vira_erro_de_transporte` |
| Inventário: rota nova com dependência de transporte fora do ponto único, `TransporteHTTP` sem `ssl_context` ou chamada sem `servico=` do registro reprovam a suíte | `tests/test_transporte_inventario.py` |
| Abertura **preguiçosa**: a dependência devolve `TransporteDoTenant`, que só abre o A1 (com registro de uso) na primeira chamada de rede. Repetição idempotente, recusas anteriores (escopo, cota, idempotência, validação) e a simulação do `/v2` não tocam o cofre; duas chamadas na mesma requisição abrem uma vez | `test_replay_de_emissao_autorizada_sem_certificado_devolve_o_documento`, `tests/test_transporte_ordem_recusas.py` (passa igual contra a `main` anterior), `test_duas_chamadas_de_rede_abrem_o_certificado_uma_vez`, `test_v2_simulacao_nao_abre_o_cofre_para_transmitir` |
| **Corrigido:** dois A1 ativos (`CertificadoAmbiguo`) viravam 500 fora da NFS-e; agora 409 `CERTIFICADO_AMBIGUO` | `test_dois_certificados_ativos_viram_409_do_catalogo` |

Todo envelope de autorizador sai do `ClienteSefaz.chamar(servico=...)` — inclusive a recepção compactada de CT-e,
CT-e OS e MDF-e; `transporte.enviar(...)` direto em `app/` reprova o inventário. A variação por autorizador (Bahia)
está no §7.

## 7. Envelope SOAP por serviço — registro único

**O que estava errado** (a action já chegava certa; o **corpo** não):

| Serviço | Antes | Depois |
|---|---|---|
| autorização de NF-e/NFC-e (`/v1` e `/v2`) e consulta de protocolo (`/v1`, `/v2`, reconciliação), status e recibo | `ns_servico=None`: `nfeDadosMsg` no namespace **fiscal** (`.../nfe`) — o SVRS recusa com cStat 242 | `nfeDadosMsg` no namespace do WSDL (`.../nfe/wsdl/<Serviço>`) |
| eventos de NF-e (cancelamento/CC-e, manifestação, eventos RTC, `/v2`) | elemento de dados `envEvento` (o nome do documento fiscal) no lugar de `nfeDadosMsg` | `nfeDadosMsg` |
| inutilização de NF-e/NFC-e | elemento de dados `inutNFe` no lugar de `nfeDadosMsg` | `nfeDadosMsg` |
| retorno de todos os serviços | aceito qualquer `*ResultMsg`/`*Result` em qualquer namespace, ou qualquer elemento no `Body` | só a raiz fiscal do serviço (XSD), direto no `Body` ou nos elementos de retorno declarados, **no namespace do serviço**; o resto é `RetornoForaDoServico` → `ErroTransporte` (nunca sucesso; na autorização o documento fica sem confirmação, para a reconciliação) |
| action da Bahia (NF-e 55) para consulta de protocolo e evento | a nacional | a de `[SOAP_V4_BA]` do ACBr, escolhida pelo host da URL |
| versão SOAP de NF-e/NFC-e no SVRS | 1.2 (o SVRS respondeu 215 a 1.2 e 107 a 1.1, medido em 2026-11 no status) | 1.1 nos hosts de NF-e/NFC-e do SVRS (variação "SVRS"; oficial no status, inferido nos demais serviços) |

**O registro** (`app/core/servicos_soap.py`) declara, por serviço: versão SOAP, namespace do WSDL, elemento de
dados (e o de operação do DF-e), compactação, action, elementos de retorno, raiz fiscal do retorno, variações por
autorizador e, para cada grupo de campos, a fonte e a procedência (`oficial`/`terceiro`/`nao_confirmado`, com a
pendência quando não é oficial). `envelopar`, `desenvelopar`, `ClienteSefaz` e a recepção compactada só leem dali;
o inventário reprova parâmetro de envelope solto, literal de namespace de WSDL/elemento de dados fora do registro e
entrada sem fonte. Nenhum serviço leva `Header` (NF-e 4.00, CT-e 4.00a e MDF-e 3.00b o eliminaram — fontes no
registro).

| Serviço | SOAP | namespace (`.../wsdl/`) | elemento de dados | método (action = namespace/método) | envelope | namespace e action | retorno | entrada |
|---|---|---|---|---|---|---|---|---|
| nfe.autorizacao | 1.2 | `NFeAutorizacao4` | `nfeDadosMsg` | `nfeAutorizacaoLote` | oficial | terceiro | não confirmado | não confirmado |
| nfe.ret_autorizacao | 1.2 | `NFeRetAutorizacao4` | `nfeDadosMsg` | `nfeRetAutorizacaoLote` | oficial | terceiro | não confirmado | não confirmado |
| nfe.inutilizacao | 1.2 | `NFeInutilizacao4` | `nfeDadosMsg` | `nfeInutilizacaoNF` | oficial | terceiro | não confirmado | não confirmado |
| nfe.consulta_protocolo | 1.2 | `NFeConsultaProtocolo4` | `nfeDadosMsg` | `nfeConsultaNF`; BA: `NFeConsulta4/nfeConsultaNF` | oficial | terceiro | não confirmado | não confirmado |
| nfe.status | 1.2 | `NFeStatusServico4` | `nfeDadosMsg` | `nfeStatusServicoNF` | oficial | oficial | oficial | oficial |
| nfe.recepcao_evento | 1.2 | `NFeRecepcaoEvento4` | `nfeDadosMsg` | `nfeRecepcaoEvento`; BA: `nfeRecepcaoEventoNF` | oficial | terceiro | não confirmado | não confirmado |
| nfe.distribuicao_dfe | 1.2 | `NFeDistribuicaoDFe` | `nfeDistDFeInteresse/nfeDadosMsg` | `nfeDistDFeInteresse` | oficial | terceiro | terceiro | terceiro |
| cte.status | 1.2 | `CTeStatusServicoV4` | `cteDadosMsg` | `cteStatusServicoCT` | oficial | oficial | não confirmado | não confirmado |
| cte.consulta | 1.2 | `CTeConsultaV4` | `cteDadosMsg` | `cteConsultaCT` | oficial | oficial | não confirmado | não confirmado |
| cte.recepcao_sinc | 1.2 | `CTeRecepcaoSincV4` | `cteDadosMsg` (GZip+Base64) | `cteRecepcao` | oficial | oficial | não confirmado | não confirmado |
| cteos.recepcao | 1.2 | `CTeRecepcaoOSV4` | `cteDadosMsg` (GZip+Base64) | `cteRecepcaoOS` | oficial | não confirmado | não confirmado | não confirmado |
| cte.recepcao_evento | 1.2 | `CTeRecepcaoEventoV4` | `cteDadosMsg` | `cteRecepcaoEvento` | oficial | não confirmado | não confirmado | não confirmado |
| mdfe.status | 1.2 | `MDFeStatusServico` | `mdfeDadosMsg` | `mdfeStatusServicoMDF` | oficial | oficial | não confirmado | não confirmado |
| mdfe.consulta | 1.2 | `MDFeConsulta` | `mdfeDadosMsg` | `mdfeConsultaMDF` | oficial | não confirmado | não confirmado | não confirmado |
| mdfe.recepcao_sinc | 1.2 | `MDFeRecepcaoSinc` | `mdfeDadosMsg` (GZip+Base64) | `mdfeRecepcao` | oficial | oficial | não confirmado | não confirmado |
| mdfe.recepcao_evento | 1.2 | `MDFeRecepcaoEvento` | `mdfeDadosMsg` | `mdfeRecepcaoEvento` | oficial | oficial | não confirmado | não confirmado |
| mdfe.consulta_nao_encerrados | 1.2 | `MDFeConsNaoEnc` | `mdfeDadosMsg` | `mdfeConsNaoEnc` | oficial | não confirmado | não confirmado | não confirmado |
| mdfe.distribuicao_dfe | 1.2 | `MDFeDistribuicaoDFe` | `mdfeDadosMsg` (direto no Body, sem `mdfeCabecMsg`) | `mdfeDistDFeInteresse` | oficial | não confirmado | não confirmado | não confirmado |

Fontes: **envelope** — MOC 7.0 NF-e §4.2.2/§4.4.1, MOC CT-e 4.00 §3.2.2/§3.4.1, MOC MDF-e 3.00b §3.2.2/§3.4.1;
**namespace e action** — WSDL oficial versionado (`tests/fixtures/wsdl/NfeStatusServico4_svrs_homolog.wsdl`, lido
de forma programática), MOC (nome do serviço e método) mais WSDL lido com mTLS e transcrito em
`docs/auditoria_inicial.md` §31/§37 (CT-e status, consulta e recepção; MDF-e status e recepção), exemplo literal do
MOC MDF-e §3.4.1 (recepção e eventos), ACBr `[WSDL_V4]`/`[SOAP_V4]`/`[SOAP_V4_BA]` (terceiro, NF-e) e NFePHP/Zeus
(terceiro, DF-e), NT MDF-e 2015.002 §2.1.2/§2.1.7/§3 (namespace, `mdfeDadosMsg` e método da distribuição do MDF-e; a NT ainda mostra o `mdfeCabecMsg`, que o MOC MDF-e 3.00b §3.4.1, posterior, descontinuou — o registro segue o MOC e não o envia) e MOC MDF-e §4.4 (não encerrados); **retorno** — WSDL versionado e resposta real da SEFAZ-GO (status de NF-e); nos demais, o mesmo
padrão inferido. A raiz fiscal de todo retorno vem do XSD versionado (oficial).

As seções `[SOAP_V4_SP]`/`[WSDL_V4_SP]` do ACBr não são referidas por nenhuma seção de UF e não entram (um teste
acusa se isso mudar). **O que falta para confirmar**: os WSDL de cada serviço — todos exigem certificado de
cliente; sondados sem certificado em 2026-12-10, os `.asmx` do SVRS, SP e BA respondem HTTP 403 e os demais
recusam o aperto de mão. Ler com o A1 do emitente em homologação e versionar, como o do status de NF-e.

| Prova | Onde |
|---|---|
| corpo que chega ao servidor mTLS local, por família de rota e por leitura, conferido contra o registro | `test_rota_apresenta_certificado_do_tenant_e_action_do_servico`, `test_leitura_envia_o_envelope_do_registro` (`tests/test_transporte_mtls.py`) |
| registro contra a fonte (WSDL programático, ACBr, XSD), envelope e retorno por entrada, variação da Bahia | `tests/test_servicos_soap.py` |
| nenhum envelope fora do registro, nenhuma entrada sem fonte | `tests/test_transporte_inventario.py` |
