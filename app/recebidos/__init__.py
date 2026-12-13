"""Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).

- `distribuicao`: um lote da distribuição DF-e com NSU contínuo, lacunas, espera persistida e aviso
  `recebido.novo`, igual para todo documento com motor;
- `distribuicao_nfe` e `distribuicao_mdfe`: o que é próprio de cada documento (leiaute, serviço, leitor, código e
  prazo do consumo indevido);
- `conteudo`, `leitura_nfe` e `leitura_mdfe`: o que vem dentro de cada `docZip`, validado no XSD oficial;
- `repositorio`: a visão por chave (`documentos_recebidos`), listagem por cursor e controle de NSU;
- `manifestacao_nfe`: a manifestação do destinatário ligada à NF-e recebida.

Próximos motores (o desenho já os comporta: `Motor`, `documentos_recebidos` com `cte`/`nfse`, direção `tomado` e
chave de 50 posições): o CT-e espera o pacote oficial do `CTeDistribuicaoDFe` (XSD do pedido e do retorno, e a NT
com a regra de espera), que não está em `src/notasbr/schemas`; a NFS-e tomada espera o transporte REST do ADN.
"""
