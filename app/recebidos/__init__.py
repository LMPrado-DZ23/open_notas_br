"""Documentos recebidos e tomados (bloco "Recebidas e tomadas" da matriz; V7 E12, ONB-220 a ONB-224).

- `leitura_nfe`: o que vem dentro de cada `docZip` da distribuição da NF-e, validado no XSD oficial;
- `distribuicao_nfe`: um lote do `NFeDistribuicaoDFe` com NSU contínuo e espera persistida;
- `repositorio`: a visão por chave (`documentos_recebidos`), listagem por cursor e controle de NSU;
- `manifestacao_nfe`: a manifestação do destinatário ligada ao documento recebido.
"""
