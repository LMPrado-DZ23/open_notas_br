# ORIGEM — DOC-ICP-04 compilado (ITI)

- **Arquivo:** `Resolucao179_DOC-ICP-04_compilada.htm`
- **URL:** https://repositorio.iti.gov.br/resolucoes/Resolucao179_DOC-ICP-04_compilada.htm
- **Órgão:** Instituto Nacional de Tecnologia da Informação (ITI) / Comitê Gestor da ICP-Brasil
- **Documento:** DOC-ICP-04, "Requisitos mínimos para as políticas de certificado na ICP-Brasil", versão 8.4 (compilado da Resolução 179)
- **Baixado em:** 2026-12-15, pelo coordenador do lote; copiado sem alteração
- **SHA-256:** `281f157169bd32a1c247aba54b9a5af8ccf9569521b0b20edbe36d8213a6691c`
- **Bytes:** 2 662 834 (sem normalização de fim de linha: `.gitattributes` marca a pasta como `-text`)

## Para que o projeto usa

`app/certificates/titular.py` (ADR 0040, adendo do e-CPF):

- **e-CPF:** `otherName` OID **2.16.76.1.3.1** do SAN — "nas primeiras 8 (oito) posições, a data de nascimento do
  titular, no formato ddmmaaaa; nas 11 (onze) posições subsequentes, o Cadastro de Pessoa Física (CPF) do titular;
  nas 11 (onze) posições subsequentes, o Número de Identificação Social – NIS (PIS, PASEP ou CI); nas 15 (quinze)
  posições subsequentes, o número do Registro Geral (RG) do titular; nas 10 (dez) posições subsequentes, as siglas
  do órgão expedidor do RG e respectiva UF". O projeto lê **só** as posições 9 a 19 (CPF).
- **Transição:** a nota (*) do campo diz que o `otherName` é mantido "de forma provisória, até 31/12/2028", para as
  aplicações passarem a obter a informação pelo atributo **serialNumber (OID 2.5.4.5)** do DN do titular; "após
  31/12/2028, fica opcional o uso desse otherName". O DN do titular traz `serialNumber = <número CPF>` (e-CPF) e
  `serialNumber = <número CNPJ>` (e-CNPJ). A mesma nota vale para o OID 2.16.76.1.3.3 do e-CNPJ.
