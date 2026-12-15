"""O perfil da NFGás no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 76."""

from __future__ import annotations

from pathlib import Path

from app.core import servicos_soap
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dfe_servicos import Perfil
from app.nfgas import MODELO, NS, REGRA_XSD, VERSAO, ErroNFGas

#: Página oficial de serviços extraída por `scripts.extrair_servicos_svrs` (documento nfgas).
ARQUIVO_SERVICOS = Path(__file__).resolve().parents[2] / "data" / "nfgas_servicos_svrs.json"

PERFIL = Perfil(
    modelo=MODELO,
    slug="nfgas",
    radical="NFGas",
    rotulo="NFGás",
    moc="MOC NFGas 1.00g",
    ns=NS,
    versao=VERSAO,
    pasta_xsd="nfgas-1.00",
    regra_xsd=REGRA_XSD,
    # `TNFGas/infNFGas/@Id`: "NFGas" + chave no XSD.
    prefixo_id="NFGas",
    tipo_documento=TipoDocumento.NFGAS,
    formato_pdf="danfgas",
    erro=ErroNFGas,
    recepcao=servicos_soap.NFGAS_RECEPCAO,
    consulta=servicos_soap.NFGAS_CONSULTA,
    evento=servicos_soap.NFGAS_RECEPCAO_EVENTO,
    status=servicos_soap.NFGAS_STATUS,
    ws_recepcao=ServicoSefaz.NFGAS_RECEPCAO,
    ws_consulta=ServicoSefaz.NFGAS_CONSULTA,
    ws_evento=ServicoSefaz.NFGAS_RECEPCAO_EVENTO,
    ws_status=ServicoSefaz.NFGAS_STATUS,
    arquivo_servicos=ARQUIVO_SERVICOS,
    # MOC NFGas 1.00g, Visão Geral §3.6.1 ("Relação dos Tipos de Evento"): sem NFGas de ajuste.
    eventos_fisco=(
        ("240140", "Autorizada NFGas de Substituição"),
        ("240160", "Autorizada NFGas Agregadora"),
        ("240161", "Cancelada NFGas Agregadora"),
        ("240162", "Substituída NFGas Agregadora"),
        ("240170", "Liberação Prazo Cancelamento"),
    ),
    # Regra L09 do evento de cancelamento (MOC NFGas 1.00g §6.1.1, rejeição 526).
    faturamento_conjunto="NFGas Agregadora",
)

__all__ = ["PERFIL"]
