# ADR 0013 — Parser XML fiscal endurecido

- **Estado:** parcial
- **Escopo:** D3 — parser e verificador puro de `procNFe`
- **Data:** 2026-12-05

## Decisão

Centralizar o parse de XML fiscal externo em `app.nfe.validacao` com `resolve_entities=False`, `no_network=True`, DTD desativado, `huge_tree=False` e limite de 2 MB. `DOCTYPE` é rejeitado explicitamente antes do parse.

Adicionar `app.nfe.nfeproc_verificacao.verificar_nfeproc` como verificador puro do artefato final:
compila o `procNFe_v4.00.xsd` local, exige vínculo único de `infNFe/@Id` e `Reference`, confere
`chNFe`, `tpAmb` e `digVal`, e aceita somente a política XMLDSig imposta pelo leiaute NF-e
(RSA-SHA1, SHA-1, C14N inclusiva e transformação enveloped). O resultado é rotulado como
`integridade_xml_dsig`, nunca como autorização SEFAZ.

## Limite

Esta fatia não declara D3 concluído: ainda falta integrar o verificador em `reconciliacao.py` e
`aplicar_recibo`, ajustar os fixtures de reconciliação e decidir a proveniência autenticada do
`protNFe`. O certificado usado nos testes é efêmero e sintético; nenhum certificado real ou
transmissão foi usado.

## Evidência

`pytest tests/test_nfe_protocolo_resposta.py -q --no-cov` -> passou; testes sintéticos cobrem
`procNFe` assinado, XSD, vínculo de chave e adulteração de `chNFe` sem transmissão.

