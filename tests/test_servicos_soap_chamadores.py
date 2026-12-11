"""Chamadores do registro de serviços SOAP: as recusas que acontecem antes da rede.

- `evento_servico.registrar` ainda aceita `ns_servico` por compatibilidade com o `/v2` (outra frente): o envelope
  sai do registro, e um namespace diferente do registro é recusado antes de qualquer trabalho;
- `recepcao_compactada.enviar` só aceita entrada de recepção compactada e documento assinado.
"""

from __future__ import annotations

import pytest
from app.core import recepcao_compactada, servicos_soap
from app.nfe import evento_servico


class _SemRede:
    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise AssertionError("nada pode sair para a rede")


async def test_evento_com_namespace_divergente_do_registro_e_recusado_antes_de_tudo() -> None:
    with pytest.raises(ValueError, match="diverge do registro"):
        await evento_servico.registrar(
            None,  # type: ignore[arg-type]  # a recusa vem antes de qualquer acesso ao banco
            tenant_id=None,  # type: ignore[arg-type]
            chave="5" * 44,
            tipo=evento_servico.TP_CANCELAMENTO,
            texto="Cancelamento por erro de digitacao",
            cnpj="11222333000181",
            url="https://exemplo.invalido/ws",
            ns_servico="http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento",
            id_lote="1",
            certificado=None,
            transporte=_SemRede(),
        )


async def test_recepcao_compactada_recusa_entrada_que_nao_e_de_recepcao() -> None:
    with pytest.raises(ValueError, match="não é recepção compactada"):
        await recepcao_compactada.enviar(
            _SemRede(),
            url="https://exemplo.invalido/ws",
            xml_assinado=b"<eventoCTe><Signature/></eventoCTe>",
            servico=servicos_soap.CTE_RECEPCAO_EVENTO,
            rotulo="CT-e",
        )


async def test_recepcao_compactada_recusa_documento_sem_assinatura() -> None:
    with pytest.raises(ValueError, match="precisa estar assinado"):
        await recepcao_compactada.enviar(
            _SemRede(),
            url="https://exemplo.invalido/ws",
            xml_assinado=b"<CTe/>",
            servico=servicos_soap.CTE_RECEPCAO_SINC,
            rotulo="CT-e",
        )
