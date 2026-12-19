"""Resposta REAL da SEFAZ-GO (status, homologação), lida pelo caminho que as rotas usam.

`tests/fixtures/evidencias/sefaz_go_status_homolog_2026-11-26.xml` não foi escrito à mão: é a resposta literal de
`NFeStatusServico4` em `homolog.sefaz.go.gov.br`, obtida em 2026-11-26 com o certificado A1 da empresa (mTLS, SOAP
1.2).

O leitor é o de produção: `ClienteSefaz.chamar` (envelope, desenvelope e `RespostaSefaz`), o mesmo que
`GET /v2/{modelo}/status-servico` e o status da SVC na emissão leem (`cStat`, `xMotivo`, `dhRecbto`). Até 18/12 este
teste lia o XML por `app.nfe.retorno.ler`, módulo que nenhuma rota chamava e que foi apagado.
"""

from __future__ import annotations

import pathlib

from app.core import servicos_soap
from app.nfe.lote import montar_consStatServ
from app.nfe.transporte import ClienteSefaz

EVIDENCIA = (
    pathlib.Path(__file__).parent
    / "fixtures"
    / "evidencias"
    / "sefaz_go_status_homolog_2026-11-26.xml"
)
URL = "https://homolog.sefaz.go.gov.br/nfe/services/NFeStatusServico4"


class _RespostaGravada:
    """Transporte que devolve o envelope gravado da SEFAZ, sem rede."""

    def __init__(self) -> None:
        self.urls: list[str] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.urls.append(url)
        return EVIDENCIA.read_bytes()


class TestRespostaRealDASefaz:
    def test_arquivo_de_evidencia_existe(self) -> None:
        assert EVIDENCIA.is_file(), "a evidência da chamada real precisa estar versionada"
        assert EVIDENCIA.stat().st_size > 0

    async def test_o_leitor_em_uso_le_o_retorno_real(self) -> None:
        transporte = _RespostaGravada()
        resposta = await ClienteSefaz(transporte).chamar(
            url=URL,
            xml_fiscal=montar_consStatServ(uf="GO", ambiente="2"),
            servico=servicos_soap.NFE_STATUS,
        )
        assert transporte.urls == [URL]
        # 107 = "Serviço em operação": é o código que a SEFAZ devolveu de fato.
        assert resposta.cstat == "107"
        assert resposta.texto("xMotivo") == "Serviço em operação"
        assert resposta.texto("tpAmb") == "2"
        assert resposta.texto("cUF") == "52"
        assert resposta.texto("dhRecbto")
        assert resposta.xml == EVIDENCIA.read_bytes(), "a resposta bruta fica para auditoria"
        assert resposta.xml_fiscal.lstrip().startswith(b"<retConsStatServ")

    def test_metadata_da_resposta_real(self) -> None:
        bruto = EVIDENCIA.read_text(encoding="utf-8")
        # Prova que é de homologação de GO, e não um retorno inventado.
        assert "<tpAmb>2</tpAmb>" in bruto
        assert "<cUF>52</cUF>" in bruto
        assert "GO4.0" in bruto
