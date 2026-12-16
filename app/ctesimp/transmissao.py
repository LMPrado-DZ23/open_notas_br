"""Transmissão do CT-e Simplificado pelo serviço `CTeRecepcaoSimpV4` (NT CT-e 2024.002 v1.05 §2).

| Item | Valor | Fonte |
|---|---|---|
| serviço | `CTeRecepcaoSimpV4` | §2, "Nome Serviço" (o `V4` é a correção da v1.04) |
| método | `cteRecepcaoSimp` | §2, "Método" |
| processo | síncrono, sem lote | §2 |
| área de dados | `cteDadosMsg`, **GZip + Base64** | §2, "Compactada utilizando GZip (Base64)" |
| retorno | `retCTeSimp` com o `protCTe` do CT-e | §2.1.2 e §2.1.3 |

A compactação e o envelope são os de `app.core.recepcao_compactada`, os mesmos da recepção do CT-e, do CT-e OS e do
MDF-e; o resto do serviço (namespace, action, retorno) está no registro único `app.core.servicos_soap`. Nenhuma URL
aqui: o endpoint vem da tabela `webservices_sefaz` (`CTeRecepcaoSimp`, modelo 57), importada da página oficial de
serviços do Portal SVRS do CT-e.
"""

from __future__ import annotations

from app.core import recepcao_compactada, servicos_soap
from app.nfe.transporte import RespostaSefaz, TransporteSOAP

SERVICO = servicos_soap.CTE_RECEPCAO_SIMP


async def enviar(
    transporte: TransporteSOAP,
    *,
    url: str,
    ctesimp_assinado: bytes,
    timeout_s: float = recepcao_compactada.TIMEOUT_PADRAO_S,
) -> RespostaSefaz:
    """Envia um CT-e Simplificado já assinado, compactado, e devolve o `retCTeSimp` desenvelopado."""
    return await recepcao_compactada.enviar(
        transporte,
        url=url,
        xml_assinado=ctesimp_assinado,
        servico=SERVICO,
        rotulo="CT-e Simplificado",
        timeout_s=timeout_s,
    )


__all__ = ["SERVICO", "enviar"]
