# Schemas XSD oficiais da NFS-e Nacional (leiaute 1.02)

**Origem**: pacote oficial `esquemas-xsd-v1.02-20261208.zip` do portal da NFS-e
(`https://www.gov.br/nfse/pt-br/biblioteca/documentacao-tecnica/`), versionado em
`sources/oficiais/nfse-nacional-v102-2026-12-14/` com sha256 em `sources/manifest.yaml`
(`F-NFSE-XSD-V1.02-20261208`). Os 10 arquivos daqui são os bytes do ZIP, sem edição
(`tests/test_nfse_leiaute_102.py` confere byte a byte).

**Escopo**: leiaute 1.02 (Releases 1 a 3 da NT 009 v1.02), aceito só pelos endpoints
"Ambiente 2" de produção (`sefin.nfse.gov.br/v2`, `adn.nfse.gov.br/v2`). O `TSVer` deste
pacote casa apenas `1.02`; o pacote `nfse-1.01` continua valendo para os endpoints antigos
(ADR 0016).

**Aviso**: o schema é a referência de *forma*. Ele não prova aceitação pela SEFIN —
isso depende de regra de negócio, cadastro do município e do emissor. Validação
contra o XSD pega erro de estrutura, não erro fiscal.
