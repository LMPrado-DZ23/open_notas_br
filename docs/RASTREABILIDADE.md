# Rastreabilidade — requisito → fonte → implementação → teste → evidência → ambiente

> **Gerado por `python -m scripts.gerar_rastreabilidade`. Não edite à mão.**
> O gate roda `--check` e reprova se esta página divergir, se uma fonte citada não estiver em
> `sources/manifest.yaml`, ou se um caminho de implementação/teste não existir.

**19 requisitos.** Todo requisito `obrigatório` tem fonte oficial registrada; requisito interno (regra de engenharia, não norma fiscal) declara `—` de propósito e não é
tratado como lacuna.

| Requisito | Descrição | Fonte oficial | Implementação | Teste | Evidência | Ambiente |
|---|---|---|---|---|---|---|
| `R-001` | DPS da NFS-e nacional no leiaute vigente (NT 009) e validada contra o XSD oficial | [`F-XSD-NT009-20261124`](../sources/manifest.yaml) | [`app/nfse/dps.py`](../app/nfse/dps.py) | [`tests/test_nfse_dps.py`](../tests/test_nfse_dps.py) | — | produção restrita |
| `R-002` | Anexo I (DPS) versionado e conferido por hash antes de gerar | [`F-ANEXO-I-DPS-20261124`](../sources/manifest.yaml) | [`app/nfse/dps.py`](../app/nfse/dps.py) | [`tests/test_nfse_contrato.py`](../tests/test_nfse_contrato.py) | — | local |
| `R-003` | Endpoints do ADN/SEFIN por ambiente, com allowlist de host (sem SSRF) | [`F-MANUAL-ADN-1.1-20261103`](../sources/manifest.yaml) | [`app/nfse/transport.py`](../app/nfse/transport.py) | [`tests/test_nfse_transport_classificacao.py`](../tests/test_nfse_transport_classificacao.py) | — | local |
| `R-004` | Tabela NCM oficial do Siscomex, com procedência e vigência | [`F-NCM-SISCOMEX`](../sources/manifest.yaml) | [`app/tax/ncm.py`](../app/tax/ncm.py) | [`tests/test_ncm_tabela.py`](../tests/test_ncm_tabela.py) | — | local |
| `R-005` | CEST vigente pelo Convênio ICMS 142/2018; CEST revogado não volta como vigente | [`F-CEST-CV142`](../sources/manifest.yaml) | [`app/tax/cest.py`](../app/tax/cest.py) | [`tests/test_tabelas_fiscais.py`](../tests/test_tabelas_fiscais.py) | — | local |
| `R-006` | NBS (Nomenclatura Brasileira de Serviços) do Anexo B | [`F-ANEXO-B-NBS2`](../sources/manifest.yaml) | [`app/tax/nbs.py`](../app/tax/nbs.py) | [`tests/test_tabelas_fiscais.py`](../tests/test_tabelas_fiscais.py) | — | local |
| `R-007` | Schemas XSD da NFS-e conferidos por hash no gate | [`F-XSD-VIA-1.01`](../sources/manifest.yaml) | [`scripts/gerar_manifesto_xsd.py`](../scripts/gerar_manifesto_xsd.py) | [`tests/test_schema_dps.py`](../tests/test_schema_dps.py) | — | local |
| `R-008` | NF-e modelo 55 no leiaute 4.00, com XML validado contra o XSD versionado | [`xsd:nfe-4.00/leiauteNFe_v4.00.xsd`](../data/xsd_manifest.json) | [`app/nfe/gerador.py`](../app/nfe/gerador.py) | [`tests/test_nfe_pedido.py`](../tests/test_nfe_pedido.py) | — | local |
| `R-009` | Assinatura XMLDSig (RSA-SHA256, C14N exclusiva) sobre o infNFe | - (regra interna, sem norma) | [`app/nfe/assinatura.py`](../app/nfe/assinatura.py) | [`tests/test_assinatura_modulos.py`](../tests/test_assinatura_modulos.py) | — | local |
| `R-010` | Idempotência por chave e numeração atômica no banco (sem número repetido) | - (regra interna, sem norma) | [`app/core/idempotencia.py`](../app/core/idempotencia.py) | [`tests/test_concorrencia_numeracao.py`](../tests/test_concorrencia_numeracao.py) | — | local |
| `R-011` | Escopo de chave: leitura em GET/HEAD/OPTIONS, emissao no resto; [] nega | - (regra interna, sem norma) | [`app/api/deps.py`](../app/api/deps.py) | [`tests/test_catalogo_erros.py`](../tests/test_catalogo_erros.py) | — | local |
| `R-012` | Cobrança de ISS com alíquota em percentual (pAliq), não fração | [`F-ANEXO-VI-RN-1.04.02`](../sources/manifest.yaml) | [`app/nfse/servico.py`](../app/nfse/servico.py) | [`tests/test_nfse_servico.py`](../tests/test_nfse_servico.py) | — | produção restrita |
| `R-013` | Código de tributação nacional (cTribNac) do Anexo VII | [`F-ANEXO-VII-INDOp-1.03.00`](../sources/manifest.yaml) | [`app/nfse/dps.py`](../app/nfse/dps.py) | [`tests/test_nfse_cstat.py`](../tests/test_nfse_cstat.py) | — | local |
| `R-014` | Indicadores do Anexo VIII (INDOp) respeitados na DPS | [`F-ANEXO-VIII-1.02.00`](../sources/manifest.yaml) | [`app/nfse/dps.py`](../app/nfse/dps.py) | [`tests/test_nfse_dps.py`](../tests/test_nfse_dps.py) | — | local |
| `R-015` | IBS/CBS no XML da NF-e: recusa explícita enquanto faltar PL oficial com hash | [`F-NT-009-V1.01`](../sources/manifest.yaml) | [`app/nfe/reforma.py`](../app/nfe/reforma.py) | [`tests/test_nfe_reforma.py`](../tests/test_nfe_reforma.py) | — | local |
| `R-016` | Prazo de guarda de documento fiscal citado de fonte oficial (CTN art. 173: 5 anos) | [`F-CTN-L5172`](../sources/manifest.yaml) | [`app/core/retencao.py`](../app/core/retencao.py) | [`tests/test_retencao.py`](../tests/test_retencao.py) | — | local |
| `R-017` | Não aplicabilidade da inutilização no CT-e modelo 57, leiaute 4.00 | [`F-NT-CTE-2023-001-V1-03`](../sources/manifest.yaml) | [`docs/cte-inutilizacao-4.00-bloqueio.md`](../docs/cte-inutilizacao-4.00-bloqueio.md) | — | [`sources/oficiais/insumos-2026-12-06/cte/esquemas/PL_CTe_400_NT2026.001_v1.01_corrigido.zip`](../sources/oficiais/insumos-2026-12-06/cte/esquemas/PL_CTe_400_NT2026.001_v1.01_corrigido.zip) | local |
| `R-018` | infRespTec na NF-e/NFC-e/CT-e/CT-e OS/MDF-e e hashCSRT = base64(SHA-1(CSRT + chave)) na NF-e/NFC-e, até 5 CSRT por UF | [`F-INS-nfe-nt-2018-005-v-1-52`](../sources/manifest.yaml) | [`app/nfe/responsavel_tecnico.py`](../app/nfe/responsavel_tecnico.py) | [`tests/test_responsavel_tecnico.py`](../tests/test_responsavel_tecnico.py) | — | local |
| `R-019` | Preflight por UF: credenciamento da NF-e por tipo e UFs sem confirmação oficial bloqueando | [`F-INS-raiz-credenciamento-uf-e-municipios`](../sources/manifest.yaml) | [`app/api/v2/preflight.py`](../app/api/v2/preflight.py) | [`tests/test_preflight.py`](../tests/test_preflight.py) | — | local |

## Contagem por ambiente

| Ambiente | Requisitos |
|---|---|
| local | 17 |
| produção restrita | 2 |

## Observações registradas

- `R-001` — XSD aceito pela SEFIN na autorização real (docs/REFERENCIAS.md §15)
- `R-004` — 15.157 códigos; busca por texto não valida item de nota (8 dígitos)
- `R-005` — item revogado é excluído da busca
- `R-008` — XSD em src/notasbr/schemas/nfe-4.00
- `R-009` — regra técnica (W3C XMLDSig), não norma fiscal brasileira
- `R-010` — regra de engenharia; provada com dois contextos de banco
- `R-011` — regra de autorização interna
- `R-012` — unidade errada vale 100x no imposto; rejeição E0429 observada
- `R-015` — quando o PL entrar em sources/, a recusa vira emissão e este requisito muda
- `R-016` — o teste lê o arquivo do CTN e confere a letra do art. 173
- `R-017` — NT registra desativação; MOC 4.00 e pacote oficial 4.00 corroboram; escopo não inclui NF-e/NFC-e
- `R-018` — o teste confere o sha256 da NT e o exemplo do §2.4; CT-e, CT-e OS e MDF-e sem hashCSRT: o XSD deles deixa o cálculo para futura NT (tests/test_responsavel_tecnico_transportes.py)
- `R-019` — levantamento sobre fontes oficiais; RJ, SE, RR, AL, AP, PA e PB pendentes de confirmação

## Lacunas conhecidas (declaradas, não escondidas)

- Requisitos de NF-e/CT-e/MDF-e cuja fonte oficial ainda não está no manifesto aparecem como
  pendência em `docs/DEPENDENCIAS-DO-DONO.md` (D10-D13).
- Esta matriz cobre os requisitos **mapeados**; ela não prova que todo o código tem requisito
  rastreado — isso é trabalho contínuo, e a lacuna é visível por ausência de `R-xxx`.
