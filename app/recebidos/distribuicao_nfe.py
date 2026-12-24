"""O motor da NF-e na distribuição DF-e (`NFeDistribuicaoDFe`, NT 2014.002 v1.40).

As regras de NSU, lacuna, espera, retomada e concorrência são as comuns (`app.recebidos.distribuicao`). Aqui fica
só o que é da NF-e:

| O quê | NF-e | Fonte |
|---|---|---|
| pedido e retorno | `distDFeInt`/`retDistDFeInt` 1.01, namespace `.../nfe` | `nfe-distdfe-1.01` |
| conteúdo do `docZip` | `resNFe`, `nfeProc`, `resEvento`, `procEventoNFe` | `app.recebidos.leitura_nfe` |
| consumo indevido | `656`, "o CNPJ é bloqueado por 1 hora", nos três tipos de consulta | NT §3.11.4.1 e §3.11.4.2 |
| `docZip` ilegível | o documento fica de fora e o NSU vira lacuna | `app.nfe.dfe.interpretar_retorno` |
"""

from __future__ import annotations

from datetime import timedelta

from app.core import servicos_soap
from app.nfe import dfe
from app.recebidos import leitura_nfe
from app.recebidos.distribuicao import Motor
from app.recebidos.uso_do_an import LIMITE_DE_CONSULTAS

DOCUMENTO = "nfe"
#: NT 2014.002 v1.40 §3.11.4.1 e §3.11.4.2: "o CNPJ é bloqueado por 1 hora".
ESPERA_CONSUMO_INDEVIDO = timedelta(hours=1)
#: NT 2014.002 v1.40 §3.11.4.2: "ultrapassou o limite de 20 consultas por hora" (`consNSU` e `consChNFe`).
CONSULTAS_PONTUAIS_POR_HORA = LIMITE_DE_CONSULTAS[DOCUMENTO]

MOTOR = Motor(
    documento=DOCUMENTO,
    servico=servicos_soap.NFE_DISTRIBUICAO_DFE,
    montar_dist_nsu=dfe.montar_dist_nsu,
    montar_cons_nsu=dfe.montar_cons_nsu,
    schema_retorno=("nfe-distdfe-1.01", "retDistDFeInt_v1.01.xsd"),
    interpretar=dfe.interpretar_retorno,
    ler=leitura_nfe.ler,
    cstat_consumo_indevido=dfe.CSTAT_CONSUMO_INDEVIDO,
    espera_consumo_indevido=ESPERA_CONSUMO_INDEVIDO,
    consultas_pontuais_por_hora=CONSULTAS_PONTUAIS_POR_HORA,
    retoma_do_656=True,
)

__all__ = ["CONSULTAS_PONTUAIS_POR_HORA", "DOCUMENTO", "ESPERA_CONSUMO_INDEVIDO", "MOTOR"]
