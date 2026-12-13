"""Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).

- `distribuicao`: um lote da distribuição DF-e com NSU contínuo, lacunas, espera persistida e aviso
  `recebido.novo`, igual para todo documento com motor;
- `distribuicao_nfe`, `distribuicao_mdfe` e `distribuicao_cte`: o que é próprio de cada documento (leiaute,
  serviço, leitor, código e prazo do consumo indevido; no CT-e, o `cUFAutor` obrigatório);
- `conteudo`, `leitura_nfe`, `leitura_mdfe` e `leitura_cte`: o que vem dentro de cada `docZip`, validado no XSD
  oficial;
- `repositorio`: a visão por chave (`documentos_recebidos`), listagem por cursor e controle de NSU;
- `manifestacao_nfe`: a manifestação do destinatário ligada à NF-e recebida.

Próximo motor (o desenho já o comporta: `Motor`, `documentos_recebidos` com `nfse`, direção `tomado` e chave de
50 posições): a NFS-e tomada espera o transporte REST do ADN.
"""
