# ADR 0013 — Parser XML fiscal endurecido

- **Estado:** parcial
- **Escopo:** D3 — primeira fatia
- **Data:** 2026-12-05

## Decisão

Centralizar o parse de XML fiscal externo em `app.nfe.validacao` com `resolve_entities=False`, `no_network=True`, DTD desativado, `huge_tree=False` e limite de 2 MB. `DOCTYPE` é rejeitado explicitamente antes do parse.

## Limite

Esta fatia não declara D3 concluído: ainda falta aplicar `procNFe_v4.00.xsd` ao artefato final da reconciliação e verificar XMLDSig/anti-XSW com o certificado do tenant. Nenhum certificado real ou transmissão foi usado.

## Evidência

`pytest tests/test_nfe_consulta.py tests/test_nfce_consulta.py -q` -> passou; regressões específicas cobrem XML malformado, DOCTYPE/entidade e limite de payload.

