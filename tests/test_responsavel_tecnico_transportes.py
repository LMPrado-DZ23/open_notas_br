"""infRespTec no CT-e (57), CT-e OS (67), MDF-e (58) e na NFC-e de `/v1/nfce/gerar` (V7 §10.10).

Fontes:

- CT-e 4.00 e MDF-e 3.00: o grupo é `TRespTec` (`src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd` e
  `src/notasbr/schemas/mdfe-3.00/mdfeTiposBasico_v3.00.xsd`): CNPJ, xContato, email, fone e, opcional, o par
  idCSRT/hashCSRT, cuja anotação no XSD diz "(Implementação em futura NT)". Sem a NT que defina o cálculo nesses
  documentos, o `hashCSRT` não é emitido e o cofre nem é aberto; o teste trava o trecho do XSD, para que a
  publicação da NT obrigue a rever esta decisão.
- NFC-e: NT 2018.005 v1.52 §2.3 e §2.4 (o mesmo cálculo da NF-e, já provado em `tests/test_responsavel_tecnico.py`).

Dados sintéticos: o responsável técnico real do dono é a dependência D23 (CSRT do PR, SC e PA: D24 a D26).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from app.cte.gerador import gerar_assinado as gerar_cte
from app.cteos.gerador import gerar_assinado as gerar_cteos
from app.db.models.invoice import FiscalDocument
from app.mdfe.gerador import gerar_assinado as gerar_mdfe
from app.nfe.responsavel_tecnico import ResponsavelTecnico, hash_csrt
from app.nfe.validacao import validar_xsd
from lxml import etree
from sqlalchemy import select

from tests import cteos_comum
from tests import test_transporte_schemas as schemas
from tests.test_contingencia_cte import (
    CHAVE_OFFLINE,
    CHAVE_OFFLINE_OS,
    URL_NORMAL,
    _cte_enviado,
    endpoints,  # noqa: F401
    pedido_offline,
    pedido_offline_os,
    ret_cte,
)
from tests.test_contingencia_mdfe import CHAVE as CHAVE_MDFE_OFFLINE
from tests.test_contingencia_mdfe import endpoint_mdfe  # noqa: F401
from tests.test_contingencia_mdfe import payload as pedido_mdfe_offline
from tests.test_contingencia_nfce import _offline as nfce_offline
from tests.test_contingencia_nfce import _pedido as nfce_online
from tests.test_cte_gerador import dados as dados_cte
from tests.test_mdfe_gerador import dados as dados_mdfe
from tests.test_responsavel_tecnico import CSRT, DADOS, _configurar
from tests.test_transporte_schemas import CHAVE as CHAVE_CTE
from tests.test_transporte_schemas import cte

RAIZ = Path(__file__).resolve().parent.parent
NS_CTE = "{http://www.portalfiscal.inf.br/cte}"
NS_MDFE = "{http://www.portalfiscal.inf.br/mdfe}"
NS_NFE = "{http://www.portalfiscal.inf.br/nfe}"
XSD_SEM_CALCULO = {
    "CT-e": RAIZ / "src/notasbr/schemas/cte-4.00/cteTiposBasico_v4.00.xsd",
    "MDF-e": RAIZ / "src/notasbr/schemas/mdfe-3.00/mdfeTiposBasico_v3.00.xsd",
}
CAMPOS = ["CNPJ", "xContato", "email", "fone"]
#: Responsável com CSRT em memória: mesmo assim CT-e, CT-e OS e MDF-e não podem levar o hash.
RESPONSAVEL = ResponsavelTecnico(
    DADOS["cnpj"], DADOS["contato"], DADOS["email"], DADOS["fone"], id_csrt="01", csrt=CSRT
)


def _grupo(xml: bytes | str, ns: str) -> list[tuple[str, str]] | None:
    raiz = etree.fromstring(xml.encode() if isinstance(xml, str) else xml)
    grupo = raiz.find(f".//{ns}infRespTec")
    if grupo is None:
        return None
    # Fecha o `inf*` e vem uma vez só.
    assert grupo.getparent()[-1] is grupo
    assert len(raiz.findall(f".//{ns}infRespTec")) == 1
    return [(filho.tag.removeprefix(ns), filho.text or "") for filho in grupo]


ESPERADO = [
    (c, DADOS[k]) for c, k in zip(CAMPOS, ["cnpj", "contato", "email", "fone"], strict=True)
]


class TestFonteSemCalculo:
    @pytest.mark.parametrize("documento", sorted(XSD_SEM_CALCULO))
    def test_xsd_deixa_o_hash_csrt_para_futura_nt(self, documento) -> None:
        """Se o XSD passar a definir o cálculo, este teste falha: é hora de emitir o hash com a nova fonte."""
        texto = XSD_SEM_CALCULO[documento].read_text(encoding="utf-8")
        anotacao = re.search(
            r'<xs:element name="hashCSRT">\s*<xs:annotation>(.*?)</xs:annotation>', texto, re.S
        )
        assert anotacao is not None
        assert "(Implementação em futura NT)" in anotacao.group(1)
        assert texto.count('<xs:element name="hashCSRT">') == 1


@pytest.fixture(scope="module")
def certificado():
    from app.certificates.cofre import CertificadoA1

    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TestGeradores:
    def test_cte_leva_o_grupo_sem_csrt_e_passa_no_xsd(self, certificado) -> None:
        xml = gerar_cte(dados_cte(responsavel_tecnico=RESPONSAVEL), certificado)
        assert _grupo(xml, NS_CTE) == ESPERADO
        assert CSRT.encode() not in xml

    def test_cteos_leva_o_grupo_sem_csrt_e_passa_no_xsd(self, certificado) -> None:
        xml = gerar_cteos(cteos_comum.dados(responsavel_tecnico=RESPONSAVEL), certificado)
        assert _grupo(xml, NS_CTE) == ESPERADO

    def test_mdfe_leva_o_grupo_sem_csrt_e_passa_no_xsd(self, certificado) -> None:
        xml = gerar_mdfe(dados_mdfe(responsavel_tecnico=RESPONSAVEL), certificado)
        assert _grupo(xml, NS_MDFE) == ESPERADO

    def test_sem_responsavel_nada_muda(self, certificado) -> None:
        assert _grupo(gerar_cte(dados_cte(), certificado), NS_CTE) is None
        assert _grupo(gerar_cteos(cteos_comum.dados(), certificado), NS_CTE) is None
        assert _grupo(gerar_mdfe(dados_mdfe(), certificado), NS_MDFE) is None

    def test_campos_sem_csrt_na_ordem_do_xsd(self) -> None:
        assert list(RESPONSAVEL.campos_sem_csrt()) == CAMPOS
        assert list(RESPONSAVEL.grupo("1" * 44)) == [*CAMPOS, "idCSRT", "hashCSRT"]


@pytest.fixture
def cofre_trancado(monkeypatch):
    """CT-e, CT-e OS e MDF-e não abrem o cofre: o CSRT não tem uso neles."""

    def proibido():
        raise AssertionError("o cofre não pode ser aberto para CT-e, CT-e OS ou MDF-e")

    monkeypatch.setattr("app.nfe.responsavel_tecnico_servico.obter_cofre", proibido)


async def _documento(sessao_db, chave: str) -> FiscalDocument:
    documento = await sessao_db.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))
    assert documento is not None
    return documento


class TestRotasDeTransporte:
    async def test_geracao_dos_tres_com_o_tenant_configurado(
        self, cliente, tenant_pronto, cofre_trancado
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        for rota, corpo, ns in (
            ("/v1/transportes/cte", cte(), NS_CTE),
            ("/v1/transportes/cte-os", cteos_comum.pedido(), NS_CTE),
            ("/v1/transportes/mdfe", schemas.TestMDFeIn().base(), NS_MDFE),
        ):
            resposta = await cliente.post(rota, json=corpo, headers=cab)
            assert resposta.status_code == 200, (rota, resposta.text)
            assert _grupo(resposta.content, ns) == ESPERADO, rota
            assert CSRT.encode() not in resposta.content

    async def test_geracao_sem_configuracao_nao_leva_o_grupo(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        for rota, corpo, ns in (
            ("/v1/transportes/cte", cte(), NS_CTE),
            ("/v1/transportes/cte-os", cteos_comum.pedido(), NS_CTE),
            ("/v1/transportes/mdfe", schemas.TestMDFeIn().base(), NS_MDFE),
        ):
            resposta = await cliente.post(rota, json=corpo, headers=cab)
            assert resposta.status_code == 200, (rota, resposta.text)
            assert _grupo(resposta.content, ns) is None, rota

    @pytest.mark.usefixtures("endpoints", "cofre_trancado")
    async def test_cte_transmitido_leva_o_grupo_no_xml_enviado(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        enviados: list[bytes] = []

        async def captura(*, url, corpo, timeout_s):
            assert url == URL_NORMAL
            enviados.append(corpo)
            return ret_cte(CHAVE_CTE)

        transporte_falso["impl"] = captura
        resposta = await cliente.post("/v1/transportes/cte/emitir", json=cte(), headers=cab)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        (enviado,) = enviados
        xml = _cte_enviado(enviado)
        assert _grupo(xml, NS_CTE) == ESPERADO
        assert (await _documento(sessao_db, CHAVE_CTE)).xml_assinado.encode() == xml

    @pytest.mark.usefixtures("endpoints", "endpoint_mdfe", "cofre_trancado")
    async def test_contingencia_offline_dos_tres_leva_o_grupo(
        self, cliente, tenant_pronto, transporte_falso, sessao_db
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)

        async def nao_transmite(**_):
            raise AssertionError("off-line não transmite")

        transporte_falso["impl"] = nao_transmite
        for rota, corpo, chave, ns in (
            ("/v1/transportes/cte/emitir", pedido_offline(), CHAVE_OFFLINE, NS_CTE),
            ("/v1/transportes/cte-os/emitir", pedido_offline_os(), CHAVE_OFFLINE_OS, NS_CTE),
            ("/v1/transportes/mdfe/emitir", pedido_mdfe_offline(), CHAVE_MDFE_OFFLINE, NS_MDFE),
        ):
            resposta = await cliente.post(rota, json=corpo, headers=cab)
            assert resposta.status_code == 200, (rota, resposta.text)
            assert resposta.json()["contingencia"]["status"] == "pendente", rota
            xml = (await _documento(sessao_db, chave)).xml_assinado
            assert _grupo(xml, ns) == ESPERADO, rota


class TestNfceGerar:
    async def test_online_leva_o_grupo_com_o_hash_da_propria_chave(
        self, cliente, tenant_pronto
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        resposta = await cliente.post("/v1/nfce/gerar", json=nfce_online(), headers=cab)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert CSRT not in resposta.text
        validar_xsd(corpo["xml"].encode())
        assert _grupo(corpo["xml"], NS_NFE) == [
            *ESPERADO,
            ("idCSRT", "01"),
            ("hashCSRT", hash_csrt(CSRT, corpo["chave"])),
        ]

    async def test_offline_contingencia_leva_o_grupo(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        await _configurar(cliente, cab)
        resposta = await cliente.post("/v1/nfce/gerar", json=nfce_offline(), headers=cab)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["contingencia"]["status"] == "pendente"
        validar_xsd(corpo["xml"].encode())
        grupo = _grupo(corpo["xml"], NS_NFE)
        assert grupo is not None and grupo[-1] == ("hashCSRT", hash_csrt(CSRT, corpo["chave"]))

    @pytest.mark.parametrize("pedido", [nfce_online, nfce_offline])
    async def test_sem_configuracao_nao_leva_o_grupo(self, cliente, tenant_pronto, pedido) -> None:
        resposta = await cliente.post(
            "/v1/nfce/gerar", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 201, resposta.text
        assert _grupo(resposta.json()["xml"], NS_NFE) is None


@pytest.mark.parametrize("modelo", ["cte", "cteos", "cte-simplificado", "mdfe"])
async def test_contrato_v2_dos_transportes_leva_o_grupo(cliente, tenant_pronto, modelo) -> None:
    """O v2 emite pelo mesmo fluxo da v1: o `infRespTec` do tenant vai no documento autorizado."""
    from tests.contrato_v2_transportes_comum import autorizado

    cab = tenant_pronto["cabecalho"]
    await _configurar(cliente, cab)
    doc = await autorizado(cliente, tenant_pronto, modelo, ambiente="simulacao")
    xml = await cliente.get(f"/v2/{modelo}/documentos/{doc['referencia']}/xml", headers=cab)
    grupo = next(etree.fromstring(xml.content).iter("{*}infRespTec"), None)
    assert grupo is not None and grupo.findtext("{*}CNPJ") == DADOS["cnpj"]
