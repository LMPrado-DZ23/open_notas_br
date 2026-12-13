"""Contingência dos documentos fiscais eletrônicos: NF-e (SVC e EPEC), NFC-e (off-line) e MDF-e (off-line).

`regras` diz quais modalidades cada manual oficial prevê — inclusive as do CT-e e do CT-e OS, que ainda **não** têm
emissão nem transmissão neste motor —, qual `tpEmis` entra na chave e o prazo de transmissão; `servico` grava e
consulta o estado da regularização (`documentos_contingencia`); `transmissao` envia ao autorizador normal o
documento que nasceu sem autorização, com a mesma chave.
"""
