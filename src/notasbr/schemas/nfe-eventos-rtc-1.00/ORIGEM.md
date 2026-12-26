# Schemas dos eventos RTC da NF-e — origem e versão

Parte específica (`detEvento`) dos eventos da Reforma Tributária, pasta `Evento/` do **PL 010i v1.03** (NT 2025.002
e NT 2026.011 v1.00), baixado do Portal Nacional da NF-e em 2026-12-22 (fonte `F-XSD-NFE-PL-010I-V1-03` em
`sources/manifest.yaml`). Da v1.02 para a v1.03 só mudou o `e110001`, que ganha o evento 110300 na enumeração. Substitui os arquivos do pacote de eventos da NT 2025.002 v1.40.

- 20 schemas de evento e `tiposBasico_v1.03.xsd`, bytes do ZIP sem normalização (`*.xsd -text`);
- novos no 010i: `e211122` (apropriação de crédito de CBS na devolução de venda anterior a 2027, autorizado no
  Ambiente Nacional), `e211134` (aceite de crédito por nota de débito), `e412150` e `e412154` (desembaraço em área
  incentivada, autor Fisco);
- os outros dez eventos novos da NT 2026.011 (112124, 112160, 211114, 211118, 211144, 211154, 211158, 211170,
  211180, 211190) **não têm schema** neste pacote.

Integridade: SHA-256 por arquivo em `data/xsd_manifest.json`.
