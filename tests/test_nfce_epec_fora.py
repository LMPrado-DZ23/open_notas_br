"""EPEC da NFC-e (tpEmis 4): recusado com o motivo e as fontes, sem reservar número nem transmitir.

A fonte diz que a modalidade existe só "a critério da UF" e que só a SEFAZ-SP a mantém; o repositório tem o leiaute do
evento, mas não o endereço do serviço nem as regras dele. Os testes conferem os trechos citados nos próprios arquivos
oficiais, para a recusa não citar o que a fonte não diz, e travam que a recusa sai antes de qualquer efeito.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pytest
from app.db.models.invoice import FiscalDocument
from app.nfe.pedido import EPEC_NFCE_FORA, PedidoNfceIn
from pydantic import ValidationError
from pypdf import PdfReader
from sqlalchemy import select

from tests.test_contingencia_nfce import CONTINGENCIA, _pedido

RAIZ = Path(__file__).resolve().parent.parent
NFE = RAIZ / "sources" / "oficiais" / "insumos-2026-12-03" / "nfe"


def _texto_pdf(arquivo: Path, paginas: range) -> str:
    leitor = PdfReader(str(arquivo))
    return re.sub(r"\s+", " ", " ".join(leitor.pages[i].extract_text() or "" for i in paginas))


def test_fontes_citadas_dizem_o_que_a_recusa_afirma() -> None:
    nt = _texto_pdf(NFE / "notas-tecnicas" / "NT-2016.002-v.1.61.pdf", range(2, 5))
    assert "SEFAZ-SP mantém a possibilidade de uso do EPEC para a NFC-e" in nt
    with zipfile.ZipFile(NFE / "evento-EPEC-NFCe-v1.00.zip") as pacote:
        nomes = {Path(nome).name for nome in pacote.namelist()}
    assert "eventoEPEC_v0.01.xsd" in nomes, "o leiaute do evento existe na fonte oficial"
    pagina_sp = (
        RAIZ / "sources" / "oficiais" / "insumos-2026-12-03" / "sp-portal-url-webservices.aspx"
    ).read_text(encoding="utf-8", errors="replace")
    assert "nferecepcaoevento4.asmx" in pagina_sp and "EPEC" not in pagina_sp.upper(), (
        "a página oficial da SEFAZ-SP no repositório não traz endereço de EPEC da NFC-e"
    )


def test_pedido_com_tpemis_4_e_recusado_com_o_motivo() -> None:
    with pytest.raises(ValidationError) as exc:
        PedidoNfceIn(**_pedido(tipo_emissao="4", contingencia=CONTINGENCIA))
    assert EPEC_NFCE_FORA in str(exc.value)
    assert "NT 2016.002 v1.61" in EPEC_NFCE_FORA and "B22-60" in EPEC_NFCE_FORA
    offline = PedidoNfceIn(
        **_pedido(tipo_emissao="9", assinatura_qrcode="YQ==", contingencia=CONTINGENCIA)
    )
    assert offline.tipo_emissao == "9", "só o 4 é interceptado; o off-line segue valendo"


async def test_emitir_nfce_em_epec_e_422_sem_numero_nem_envio(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    enviados: list[bytes] = []

    async def proibido(*, url, corpo, timeout_s):
        enviados.append(corpo)
        raise AssertionError("EPEC da NFC-e não transmite")

    transporte_falso["impl"] = proibido
    for rota in ("/v1/nfce/emitir", "/v1/nfce/gerar"):
        resposta = await cliente.post(
            rota,
            json=_pedido(tipo_emissao="4", contingencia=CONTINGENCIA),
            headers={**tenant_pronto["cabecalho"], "Idempotency-Key": "nfce-epec-0001"},
        )
        assert resposta.status_code == 422, resposta.text
        assert "NT 2016.002 v1.61" in resposta.text
    assert enviados == []
    assert (await sessao_db.scalars(select(FiscalDocument))).all() == []


def test_matriz_tem_linha_propria_do_epec_da_nfce() -> None:
    """A célula genérica de contingência não mostra o EPEC; a linha própria mostra a falta e a fonte pendente."""
    from scripts.matriz import CELULAS, Dependencia, Implementacao

    (linha,) = [
        c
        for c in CELULAS
        if c.documento == "NFC-e (65)"
        and c.capacidade == "contingência"
        and c.escopo.operacao == "EPEC (tpEmis 4)"
    ]
    assert linha.implementacao is Implementacao.NOT_STARTED
    assert linha.dependencia is Dependencia.FONTE_OFICIAL_INDISPONIVEL
    assert linha.evidencia == "tests/test_nfce_epec_fora.py"
    assert "SEFAZ-SP" in linha.fonte
