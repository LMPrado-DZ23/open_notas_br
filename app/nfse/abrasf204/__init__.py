"""Driver genérico da NFS-e municipal no padrão ABRASF 2.04.

Fontes (versionadas, com sha256 em `sources/manifest.yaml`):

- XSD oficial `schema nfse v2-04.xsd` — validação feita contra a **errata** compilável em
  `src/notasbr/schemas/abrasf-2.04-errata/` (ver `ORIGEM.md` da pasta);
- WSDL oficial `nfse.wsdl` — operações, `soapAction` e o envelope `nfseCabecMsg`/`nfseDadosMsg`;
- Manual de Orientação do Contribuinte 2.04 — assinatura (7.3.3), cabeçalho (7.4.1), formatos (8.1).

Módulos:

- `esquema`: parse seguro e validação XSD;
- `modelo`: entrada tipada (espelho dos tipos complexos do XSD);
- `montagem`: XML de envio;
- `assinatura`: XMLDSig no subconjunto do manual;
- `soap`: envelope do WSDL;
- `retorno`: leitura de sucesso, erros (`ListaMensagemRetorno[Lote]`) e alertas;
- `driver`: operações GerarNfse, RecepcionarLoteRps[Sincrono], ConsultarNfsePorRps, ConsultarLoteRps e
  CancelarNfse;
- `roteamento`: liga a decisão nacional/municipal ao registro `municipios_nfse`.

Nenhuma URL de prefeitura neste pacote: endpoint vem do registro, com `fonte_url`.
"""
