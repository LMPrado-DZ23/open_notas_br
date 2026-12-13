"""Contingência dos documentos fiscais eletrônicos (NF-e, NFC-e, CT-e, CT-e OS e MDF-e).

`regras` diz quais modalidades cada manual oficial prevê, qual `tpEmis` entra na chave e o prazo de transmissão;
`servico` grava e consulta o estado da regularização (`documentos_contingencia`); `transmissao` envia ao
autorizador normal o documento que nasceu sem autorização, com a mesma chave.
"""
