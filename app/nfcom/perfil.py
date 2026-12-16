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
    # Status do serviço (MOC §4.4) pela v1 (`GET /v1/nfcom/status-servico`); `/v2/nfcom/status-servico` segue 409.
    status=servicos_soap.NFCOM_STATUS,
    ws_recepcao=ServicoSefaz.NFCOM_RECEPCAO,
    ws_consulta=ServicoSefaz.NFCOM_CONSULTA,
    ws_evento=ServicoSefaz.NFCOM_RECEPCAO_EVENTO,
    ws_status=ServicoSefaz.NFCOM_STATUS,
    arquivo_servicos=ARQUIVO,
    # MOC NFCom 1.00a, Visão Geral §3.6.1 ("Relação dos Tipos de Evento") e §3.6.2.
    eventos_fisco=(
        ("240140", "Autorizada NFCom de Substituição"),
        ("240150", "Autorizada NFCom de Ajuste"),
        ("240151", "Cancelada NFCom de Ajuste"),
        ("240160", "Autorizada NFCom de Cofaturamento"),
        ("240161", "Cancelada NFCom de Cofaturamento"),
        ("240162", "Substituída NFCom de Cofaturamento"),
        ("240170", "Liberação Prazo Cancelamento"),
    ),
    # Regra L09 do evento de cancelamento (MOC NFCom 1.00a §6.1.1, rejeição 526).
    faturamento_conjunto="NFCom de Cofaturamento",
)

__all__ = ["PERFIL"]
