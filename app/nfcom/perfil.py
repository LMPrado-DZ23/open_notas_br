"""O perfil da NFCom no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 62."""

from __future__ import annotations

from app.core import servicos_soap
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dfe_servicos import Perfil
from app.nfcom import MODELO, NS, REGRA_XSD, VERSAO, ErroNFCom
from app.nfcom.qrcode import ARQUIVO

PERFIL = Perfil(
    modelo=MODELO,
    slug="nfcom",
    radical="NFCom",
    rotulo="NFCom",
    moc="MOC NFCom 1.00a",
    ns=NS,
    versao=VERSAO,
    pasta_xsd="nfcom-1.00",
    regra_xsd=REGRA_XSD,
    prefixo_id="NFCom",
    tipo_documento=TipoDocumento.NFCOM,
    formato_pdf="danfecom",
    erro=ErroNFCom,
    recepcao=servicos_soap.NFCOM_RECEPCAO,
    consulta=servicos_soap.NFCOM_CONSULTA,
    evento=servicos_soap.NFCOM_RECEPCAO_EVENTO,
    # A NFCom ainda não oferece o status do serviço por rota (`/v2/nfcom/status-servico` é 409).
    status=None,
    ws_recepcao=ServicoSefaz.NFCOM_RECEPCAO,
    ws_consulta=ServicoSefaz.NFCOM_CONSULTA,
    ws_evento=ServicoSefaz.NFCOM_RECEPCAO_EVENTO,
    ws_status=None,
    arquivo_servicos=ARQUIVO,
)

__all__ = ["PERFIL"]
