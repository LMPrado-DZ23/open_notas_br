"""O perfil da NFAg no núcleo comum (`app.dfe_servicos`): nomes, leiaute e serviços do modelo 75."""

from __future__ import annotations

from pathlib import Path

from app.core import servicos_soap
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz
from app.dfe_servicos import Perfil
from app.nfag import MODELO, NS, REGRA_XSD, VERSAO, ErroNFAg

#: Página oficial de serviços extraída por `scripts.extrair_servicos_svrs` (documento nfag).
ARQUIVO_SERVICOS = Path(__file__).resolve().parents[2] / "data" / "nfag_servicos_svrs.json"

PERFIL = Perfil(
    modelo=MODELO,
    slug="nfag",
    radical="NFAg",
    rotulo="NFAg",
    moc="MOC NFAg 1.00l",
    ns=NS,
    versao=VERSAO,
    pasta_xsd="nfag-1.00",
    regra_xsd=REGRA_XSD,
    # `TNFAg/infNFAg/@Id`: "NFAG[0-9]{6}[A-Z0-9]{12}[0-9]{26}" no XSD (o exemplo do MOC §3.5.2 escreve "NFAg").
    prefixo_id="NFAG",
    tipo_documento=TipoDocumento.NFAG,
    formato_pdf="danfag",
    erro=ErroNFAg,
    recepcao=servicos_soap.NFAG_RECEPCAO,
    consulta=servicos_soap.NFAG_CONSULTA,
    evento=servicos_soap.NFAG_RECEPCAO_EVENTO,
    status=servicos_soap.NFAG_STATUS,
    ws_recepcao=ServicoSefaz.NFAG_RECEPCAO,
    ws_consulta=ServicoSefaz.NFAG_CONSULTA,
    ws_evento=ServicoSefaz.NFAG_RECEPCAO_EVENTO,
    ws_status=ServicoSefaz.NFAG_STATUS,
    arquivo_servicos=ARQUIVO_SERVICOS,
    # MOC NFAg 1.00l, Visão Geral §3.6.1 ("Relação dos Tipos de Evento", p. 20): sem NFAg de ajuste.
    eventos_fisco=(
        ("240140", "Autorizada NFAg de Substituição"),
        ("240160", "Autorizada NFAg de Faturamento Conjunto"),
        ("240161", "Cancelada NFAg de Faturamento Conjunto"),
        ("240162", "Substituída NFAg de Faturamento Conjunto"),
        ("240170", "Liberação Prazo Cancelamento"),
    ),
    # Regra L09 do evento de cancelamento (MOC NFAg 1.00l §6.1.1, rejeição 526).
    faturamento_conjunto="NFAg de Faturamento Conjunto",
)

__all__ = ["PERFIL"]
