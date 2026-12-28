"""Modais do CT-e 4.00 além do rodoviário: aéreo, aquaviário, ferroviário, dutoviário e multimodal.

Cada modal sai do pedido (`aereo`, `aquaviario`, `ferroviario`, `dutoviario`, `multimodal`), é montado em
`infCTeNorm/infModal` na ordem do XSD do modal e passa nos dois XSD (o do documento e o do modal, rejeição 580).
As recusas locais citam a regra do Anexo I e o código da rejeição (`app.cte.modais`).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.cte import ErroCTe, validar
from app.cte import modais as m
from app.cte.gerador import gerar, gerar_assinado
from app.cte.schemas import CTeIn
from app.danfe.cte import extrair_dacte
from lxml import etree
from pydantic import ValidationError

from tests.cte_comum import CNPJ_DESTINATARIO, NS, chave_cte, chave_nfe, pedido, pessoa

AEREO: dict[str, Any] = {
    "data_prevista": "2026-12-01",
    "dimensao": "100X100X100",
    "manuseio": ["01", "99"],
    "classe_tarifa": "G",
    "valor_tarifa": "12.50",
    "codigo_tarifa": "123",
    "minuta": "123456789",
    "oca": "12345678901",
    "perigosos": [{"numero_onu": "1203", "volumes": "2", "quantidade": "10.5", "unidade": "3"}],
}
AQUAVIARIO: dict[str, Any] = {
    "valor_prestacao": "100.00",
    "afrmm": "10.00",
    "navio": "NAVIO TESTE",
    "direcao": "N",
    "irin": "ABC123",
    "balsas": ["BALSA 1", "BALSA 2"],
    "viagem": "12",
    "tipo_navegacao": "1",
}
FERROVIA = {
    "cnpj": "11444777000161",
    "nome": "FERROVIA B",
    "codigo_interno": "FB",
    "ie": "123456789",
    "endereco": {
        "logradouro": "RUA F",
        "numero": "1",
        "complemento": "SALA 2",
        "bairro": "CENTRO",
        "municipio_ibge": "5208707",
        "municipio": "GOIANIA",
        "cep": "74000000",
        "uf": "GO",
    },
}
FERROVIARIO: dict[str, Any] = {
    "tipo_trafego": "1",
    "fluxo": "FLX1",
    "trafego_mutuo": {
        "responsavel_faturamento": "1",
        "ferrovia_emitente": "1",
        "valor_frete": "50.00",
        "ferrovias": [FERROVIA],
    },
}
DUTOVIARIO: dict[str, Any] = {
    "data_inicio": "2026-11-01",
    "data_fim": "2026-11-30",
    "valor_tarifa": "1.500000",
    "data_referencia_pagamento": "2026-12-05",
    "classificacao": "1",
    "tipo_contratacao": "0",
    "ponto_entrada": "PE01",
    "ponto_saida": "PS01",
    "contrato": "CT-2026",
}
MULTIMODAL: dict[str, Any] = {
    "cotm": "COTM123",
    "negociavel": True,
    "seguro": {
        "seguradora": "SEGURADORA TESTE",
        "cnpj_seguradora": "11222333000181",
        "apolice": "AP1",
        "averbacao": "AV1",
    },
}
MODAIS = {
    "02": ("aereo", "aereo", AEREO),
    "03": ("aquav", "aquaviario", AQUAVIARIO),
    "04": ("ferrov", "ferroviario", FERROVIARIO),
    "05": ("duto", "dutoviario", DUTOVIARIO),
    "06": ("multimodal", "multimodal", MULTIMODAL),
}
IDS = {
    "02": "aereo",
    "03": "aquaviario",
    "04": "ferroviario",
    "05": "dutoviario",
    "06": "multimodal",
}


def papeis() -> dict[str, Any]:
    """Expedidor e recebedor, exigidos no redespacho intermediário e no serviço vinculado (474 e 475)."""
    return {
        "expedidor": pessoa("EXPEDIDOR"),
        "recebedor": pessoa("RECEBEDOR", cnpj=CNPJ_DESTINATARIO),
    }


def do_modal(codigo: str, **extra: Any) -> dict[str, Any]:
    _tag, campo, corpo = MODAIS[codigo]
    return pedido(modal=codigo, rntrc=None, **{campo: corpo}, **extra)


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _dominio(corpo: dict[str, Any]):
    return CTeIn(**corpo).para_dominio(ambiente="2")


def _modal_xml(xml: bytes, tag: str) -> etree._Element:
    raiz = etree.fromstring(xml)
    grupo = raiz.find(f".//{{{NS}}}infCTeNorm/{{{NS}}}infModal/{{{NS}}}{tag}")
    assert grupo is not None, tag
    return grupo


def _t(grupo: etree._Element, caminho: str) -> str | None:
    return grupo.findtext("/".join(f"{{{NS}}}{parte}" for parte in caminho.split("/")))


def _rejeita(padrao: str, corpo: dict[str, Any] | None = None, **troca: Any) -> None:
    dados = _dominio(corpo) if corpo is not None else None
    assert dados is not None
    with pytest.raises(ValueError, match=padrao):
        gerar(replace(dados, **troca))


class TestMontagem:
    @pytest.mark.parametrize("codigo", sorted(MODAIS), ids=IDS.get)
    def test_passa_nos_dois_xsd_e_leva_o_modal_no_ide(self, certificado, codigo: str) -> None:
        tag, _campo, _corpo = MODAIS[codigo]
        xml = gerar_assinado(_dominio(do_modal(codigo)), certificado)

        validar(xml)  # documento e XSD do modal
        raiz = etree.fromstring(xml)
        assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}modal") == codigo
        inf_modal = raiz.find(f".//{{{NS}}}infModal")
        assert inf_modal is not None and inf_modal.get("versaoModal") == "4.00"
        assert [etree.QName(filho).localname for filho in inf_modal] == [tag]
        assert raiz.find(f".//{{{NS}}}rodo") is None

    def test_aereo_campos_na_ordem_do_xsd(self, certificado) -> None:
        grupo = _modal_xml(gerar_assinado(_dominio(do_modal("02")), certificado), "aereo")

        assert [etree.QName(f).localname for f in grupo] == [
            "nMinu",
            "nOCA",
            "dPrevAereo",
            "natCarga",
            "tarifa",
            "peri",
        ]
        assert _t(grupo, "nMinu") == "123456789" and _t(grupo, "nOCA") == "12345678901"
        assert _t(grupo, "dPrevAereo") == "2026-12-01"
        assert _t(grupo, "natCarga/xDime") == "100X100X100"
        assert [e.text for e in grupo.iterfind(f"{{{NS}}}natCarga/{{{NS}}}cInfManu")] == [
            "01",
            "99",
        ]
        assert (_t(grupo, "tarifa/CL"), _t(grupo, "tarifa/cTar"), _t(grupo, "tarifa/vTar")) == (
            "G",
            "123",
            "12.50",
        )
        assert (_t(grupo, "peri/nONU"), _t(grupo, "peri/qTotEmb")) == ("1203", "2")
        assert (_t(grupo, "peri/infTotAP/qTotProd"), _t(grupo, "peri/infTotAP/uniAP")) == (
            "10.5000",
            "3",
        )

    def test_aereo_so_com_o_obrigatorio(self, certificado) -> None:
        minimo = {"data_prevista": "2026-12-01", "classe_tarifa": "M", "valor_tarifa": "1.00"}
        corpo = pedido(modal="02", rntrc=None, aereo=minimo)
        grupo = _modal_xml(gerar_assinado(_dominio(corpo), certificado), "aereo")
        assert [etree.QName(f).localname for f in grupo] == ["dPrevAereo", "natCarga", "tarifa"]

    def test_aquaviario_campos_e_containers(self, certificado) -> None:
        containers = [
            {
                "numero": "ABCU1234567",
                "lacres": ["L1", "L2"],
                "nfes": [{"chave": chave_nfe(1), "unidade_rateada": "1.5"}],
            },
            {
                "numero": "ABCU7654321",
                "notas": [{"serie": "1", "numero": "99", "unidade_rateada": "2.125"}],
            },
            {"numero": "ABCU0000001"},
            {"numero": "ABCU0000002", "nfes": [{"chave": chave_nfe(2)}]},
        ]
        corpo = pedido(
            modal="03",
            rntrc=None,
            tipo_servico="4",
            chaves_documentos=[],
            chaves_multimodal=[chave_cte(numero=2)],
            aquaviario={**AQUAVIARIO, "containers": containers},
            **papeis(),
        )
        grupo = _modal_xml(gerar_assinado(_dominio(corpo), certificado), "aquav")

        assert [etree.QName(f).localname for f in grupo][:5] == [
            "vPrest",
            "vAFRMM",
            "xNavio",
            "balsa",
            "balsa",
        ]
        assert (_t(grupo, "vPrest"), _t(grupo, "vAFRMM"), _t(grupo, "xNavio")) == (
            "100.00",
            "10.00",
            "NAVIO TESTE",
        )
        assert (_t(grupo, "nViag"), _t(grupo, "direc"), _t(grupo, "irin"), _t(grupo, "tpNav")) == (
            "12",
            "N",
            "ABC123",
            "1",
        )
        primeiro, segundo, terceiro, quarto = grupo.iterfind(f"{{{NS}}}detCont")
        assert [e.text for e in primeiro.iterfind(f"{{{NS}}}lacre/{{{NS}}}nLacre")] == ["L1", "L2"]
        assert _t(primeiro, "infDoc/infNFe/chave") == chave_nfe(1)
        assert _t(primeiro, "infDoc/infNFe/unidRat") == "1.50"
        assert (_t(segundo, "infDoc/infNF/serie"), _t(segundo, "infDoc/infNF/unidRat")) == (
            "1",
            "2.125",
        )
        assert terceiro.find(f"{{{NS}}}infDoc") is None
        assert quarto.find(f"{{{NS}}}infDoc/{{{NS}}}infNFe/{{{NS}}}unidRat") is None

    def test_ferroviario_trafego_mutuo(self, certificado) -> None:
        grupo = _modal_xml(gerar_assinado(_dominio(do_modal("04")), certificado), "ferrov")

        assert [etree.QName(f).localname for f in grupo] == ["tpTraf", "trafMut", "fluxo"]
        assert (_t(grupo, "tpTraf"), _t(grupo, "fluxo")) == ("1", "FLX1")
        assert (
            _t(grupo, "trafMut/respFat"),
            _t(grupo, "trafMut/ferrEmi"),
            _t(grupo, "trafMut/vFrete"),
        ) == (
            "1",
            "1",
            "50.00",
        )
        env = grupo.find(f"{{{NS}}}trafMut/{{{NS}}}ferroEnv")
        assert (_t(env, "CNPJ"), _t(env, "cInt"), _t(env, "IE"), _t(env, "xNome")) == (
            "11444777000161",
            "FB",
            "123456789",
            "FERROVIA B",
        )
        assert [etree.QName(f).localname for f in env.find(f"{{{NS}}}enderFerro")] == [
            "xLgr",
            "nro",
            "xCpl",
            "xBairro",
            "cMun",
            "xMun",
            "CEP",
            "UF",
        ]

    def test_ferroviario_sem_trafego_mutuo(self, certificado) -> None:
        corpo = pedido(modal="04", rntrc=None, ferroviario={"tipo_trafego": "0", "fluxo": "F1"})
        grupo = _modal_xml(gerar_assinado(_dominio(corpo), certificado), "ferrov")
        assert grupo.find(f"{{{NS}}}trafMut") is None

    def test_dutoviario_sem_valor_da_carga_e_com_todos_os_campos(self, certificado) -> None:
        carga = {**pedido()["carga"], "valor": None}
        corpo = {**do_modal("05"), "carga": carga}
        grupo = _modal_xml(gerar_assinado(_dominio(corpo), certificado), "duto")

        assert [etree.QName(f).localname for f in grupo] == [
            "vTar",
            "dIni",
            "dFim",
            "dRefPgto",
            "classDuto",
            "tpContratacao",
            "codPontoEntrada",
            "codPontoSaida",
            "nContrato",
        ]
        assert _t(grupo, "vTar") == "1.500000" and _t(grupo, "dRefPgto") == "2026-12-05"

    def test_dutoviario_minimo(self, certificado) -> None:
        corpo = pedido(
            modal="05",
            rntrc=None,
            dutoviario={"data_inicio": "2026-11-01", "data_fim": "2026-11-30"},
        )
        grupo = _modal_xml(gerar_assinado(_dominio(corpo), certificado), "duto")
        assert [etree.QName(f).localname for f in grupo] == ["dIni", "dFim"]

    def test_multimodal_com_e_sem_seguro(self, certificado) -> None:
        grupo = _modal_xml(gerar_assinado(_dominio(do_modal("06")), certificado), "multimodal")
        assert [etree.QName(f).localname for f in grupo] == ["COTM", "indNegociavel", "seg"]
        assert (
            _t(grupo, "indNegociavel"),
            _t(grupo, "seg/infSeg/xSeg"),
            _t(grupo, "seg/nApol"),
        ) == (
            "1",
            "SEGURADORA TESTE",
            "AP1",
        )
        sem = pedido(modal="06", rntrc=None, multimodal={"cotm": "C1", "negociavel": False})
        grupo = _modal_xml(gerar_assinado(_dominio(sem), certificado), "multimodal")
        assert (_t(grupo, "indNegociavel"), grupo.find(f"{{{NS}}}seg")) == ("0", None)
        sem_cnpj = pedido(
            modal="06",
            rntrc=None,
            multimodal={
                "cotm": "C1",
                "negociavel": False,
                "seguro": {**MULTIMODAL["seguro"], "cnpj_seguradora": None},
            },
        )
        assert _modal_xml(gerar_assinado(_dominio(sem_cnpj), certificado), "multimodal") is not None


class TestXsdDoModal:
    """O XSD do modal recusa o que o domínio deixa passar (rejeição 580)."""

    @pytest.mark.parametrize(
        ("codigo", "dado"),
        [
            ("02", m.Aereo(date(2026, 12, 1), None, (), "X", Decimal("1"))),
            ("03", m.Aquaviario(Decimal("1"), Decimal("1"), "N", "Q", "IRIN")),
            ("04", m.Ferroviario("9", "F")),
            ("05", m.Dutoviario(date(2026, 1, 1), date(2026, 1, 2), classificacao="9")),
            ("06", m.Multimodal("", True)),
        ],
        ids=IDS.get,
    )
    def test_valor_fora_do_dominio_do_xsd(self, certificado, codigo: str, dado: m.Modal) -> None:
        base = _dominio(do_modal(codigo))
        with pytest.raises(ErroCTe, match="leiaute do modal"):
            gerar_assinado(replace(base, modal_dados=dado), certificado)

    def test_modal_desconhecido_no_xml(self, certificado) -> None:
        raiz = etree.fromstring(gerar_assinado(_dominio(do_modal("02")), certificado))
        inf_modal = raiz.find(f".//{{{NS}}}infModal")
        inf_modal.replace(inf_modal[0], etree.Element(f"{{{NS}}}rodoOS"))
        with pytest.raises(ErroCTe, match="modal não suportado"):
            validar(etree.tostring(raiz))


class TestGrupoDoModal:
    def test_modal_sem_o_seu_grupo(self) -> None:
        dados = _dominio(pedido(modal="02", rntrc=None))
        with pytest.raises(ValueError, match="exige o grupo aereo"):
            gerar(dados)

    def test_grupo_de_outro_modal_no_dominio(self) -> None:
        dados = replace(_dominio(do_modal("02")), modal="03")
        with pytest.raises(ValueError, match="não são do modal 03"):
            gerar(dados)

    def test_rntrc_so_no_rodoviario(self) -> None:
        with pytest.raises(ValueError, match="rntrc é do modal rodoviário"):
            gerar(_dominio(pedido(modal="02", rntrc="12345678", aereo=AEREO)))

    def test_rodoviario_nao_leva_grupo_de_outro_modal(self) -> None:
        dados = replace(_dominio(pedido()), modal_dados=m.Multimodal("C", False))
        with pytest.raises(ValueError, match="retire modal_dados"):
            gerar(dados)

    def test_borda_recusa_grupo_que_nao_e_do_modal(self) -> None:
        with pytest.raises(ValidationError, match="informe só o grupo do próprio modal"):
            CTeIn(**pedido(aereo=AEREO))
        with pytest.raises(ValidationError, match="informe só o grupo do próprio modal"):
            CTeIn(**do_modal("02", multimodal=MULTIMODAL))

    def test_modal_fora_de_01_a_06(self) -> None:
        with pytest.raises(ValidationError):
            CTeIn(**pedido(modal="07"))

    def test_complementar_nao_leva_grupo_de_modal(self) -> None:
        dados = replace(
            _dominio(
                pedido(
                    tipo_cte="1",
                    carga=None,
                    rntrc=None,
                    chaves_documentos=[],
                    chaves_complementadas=[chave_cte(numero=5)],
                )
            ),
            modal_dados=m.Multimodal("C", False),
        )
        with pytest.raises(ValueError, match=r"retire .*modal_dados"):
            gerar(dados)


class TestRegrasDoAnexoI:
    def test_vcarga_e_obrigatorio_fora_do_dutoviario(self) -> None:
        carga = {**pedido()["carga"], "valor": None}
        for codigo in ("02", "03", "04", "06"):
            with pytest.raises(ValueError, match="rejeição 581"):
                gerar(_dominio({**do_modal(codigo), "carga": carga}))

    @pytest.mark.parametrize("servico", ["3", "4"])
    def test_526_container_obrigatorio_no_redespacho_intermediario_e_vinculado(
        self, servico: str
    ) -> None:
        vinculo = {"chaves_multimodal": [chave_cte(numero=2)]} if servico == "4" else {}
        corpo = pedido(
            modal="03",
            rntrc=None,
            tipo_servico=servico,
            chaves_documentos=[],
            aquaviario=AQUAVIARIO,
            **papeis(),
            **vinculo,
        )
        with pytest.raises(ValueError, match="rejeição 526"):
            gerar(_dominio(corpo))

    def test_526_container_so_nesses_servicos(self) -> None:
        corpo = do_modal("03")
        corpo["aquaviario"] = {**AQUAVIARIO, "containers": [{"numero": "ABCU1234567"}]}
        with pytest.raises(ValueError, match=r"rejeição 526.*somente"):
            gerar(_dominio(corpo))

    def test_container_com_nf_e_nfe_juntas_ou_nfe_repetida(self) -> None:
        base = _dominio(do_modal("03"))
        nota = m.NotaDoContainer("1", "9")
        nfe = m.NFeDoContainer(chave_nfe(1))
        for container, padrao in (
            (m.Container("C1", notas=(nota,), nfes=(nfe,)), "NF em papel ou NF-e"),
            (m.Container("C1", nfes=(nfe, nfe)), "NF-e repetida"),
        ):
            dado = replace(base.modal_dados, containers=(container,))
            with pytest.raises(ValueError, match=padrao):
                m.validar(dado, tipo_servico="3")

    def test_582_trafego_mutuo_exige_o_grupo(self) -> None:
        corpo = pedido(modal="04", rntrc=None, ferroviario={"tipo_trafego": "1", "fluxo": "F1"})
        with pytest.raises(ValueError, match="rejeição 582"):
            gerar(_dominio(corpo))

    def test_583_faturamento_na_origem_exige_ferrovia_de_origem(self) -> None:
        mutuo = {**FERROVIARIO["trafego_mutuo"], "ferrovia_emitente": "2"}
        corpo = pedido(modal="04", rntrc=None, ferroviario={**FERROVIARIO, "trafego_mutuo": mutuo})
        with pytest.raises(ValueError, match="rejeição 583"):
            gerar(_dominio(corpo))

    def test_584_e_842_faturamento_no_destino_referencia_o_cte_de_origem(self, certificado) -> None:
        def com(chave: str | None) -> dict[str, Any]:
            mutuo = {
                **FERROVIARIO["trafego_mutuo"],
                "responsavel_faturamento": "2",
                "ferrovia_emitente": "2",
                "chave_cte_origem": chave,
            }
            return pedido(
                modal="04", rntrc=None, ferroviario={**FERROVIARIO, "trafego_mutuo": mutuo}
            )

        with pytest.raises(ValueError, match="rejeição 584"):
            gerar(_dominio(com(None)))
        with pytest.raises(ValueError, match="rejeição 842"):
            gerar(_dominio(com(chave_nfe(1))))  # modelo 55
        with pytest.raises(ValueError, match="rejeição 842"):
            gerar(_dominio(com("1" * 44)))  # dígito verificador
        validar(gerar_assinado(_dominio(com(chave_cte(numero=7))), certificado))

    def test_842_vale_tambem_quando_a_chave_vem_com_faturamento_na_origem(self) -> None:
        mutuo = {**FERROVIARIO["trafego_mutuo"], "chave_cte_origem": chave_nfe(1)}
        corpo = pedido(modal="04", rntrc=None, ferroviario={**FERROVIARIO, "trafego_mutuo": mutuo})
        with pytest.raises(ValueError, match="rejeição 842"):
            gerar(_dominio(corpo))


class TestRotas:
    """Pela rota HTTP real: o modal sai no XML assinado e a recusa é 422 antes de gastar número."""

    @pytest.mark.parametrize("codigo", sorted(MODAIS), ids=IDS.get)
    async def test_gerar_devolve_xml_com_o_modal(self, cliente, tenant_pronto, codigo: str) -> None:
        tag, _campo, _corpo = MODAIS[codigo]
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=do_modal(codigo, numero=None, chave=None),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 200, resposta.text
        validar(resposta.content)
        assert _modal_xml(resposta.content, tag) is not None

    @pytest.mark.parametrize(
        ("troca", "trecho"),
        [
            ({"modal": "02", "rntrc": None}, "exige o grupo aereo"),
            (
                {"modal": "02", "rntrc": None, "aereo": AEREO, "multimodal": MULTIMODAL},
                "informe só o grupo",
            ),
            ({"modal": "02", "aereo": AEREO}, "rntrc é do modal rodoviário"),
            (
                {"modal": "04", "rntrc": None, "ferroviario": {"tipo_trafego": "1", "fluxo": "F"}},
                "rejeição 582",
            ),
            (
                {"modal": "03", "rntrc": None, "aquaviario": {**AQUAVIARIO, "direcao": "X"}},
                "direcao",
            ),
        ],
        ids=["sem-grupo", "dois-grupos", "rntrc-no-aereo", "582", "direcao"],
    )
    async def test_pedido_invalido_e_422_e_nao_gasta_numero(
        self, cliente, tenant_pronto, troca: dict[str, Any], trecho: str
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        resposta = await cliente.post(
            "/v1/transportes/cte", json=pedido(numero=None, chave=None, **troca), headers=cab
        )
        assert resposta.status_code == 422, resposta.text
        assert trecho in resposta.text
        # O número voltou com o rollback: o primeiro pedido válido sai com o número 1.
        valido = await cliente.post(
            "/v1/transportes/cte", json=pedido(numero=1, chave=None), headers=cab
        )
        assert valido.status_code == 200, valido.text


class TestDacte:
    @pytest.mark.parametrize("codigo", sorted(MODAIS), ids=IDS.get)
    def test_extrai_os_dados_do_modal(self, certificado, codigo: str) -> None:
        xml = gerar_assinado(_dominio(do_modal(codigo)), certificado)
        proc = (
            b'<cteProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">'
            + xml.split(b"?>", 1)[1]
            + b"</cteProc>"
        )
        dados = extrair_dacte(proc)

        assert (
            dados.modal_titulo.startswith("INFORMAÇÕES ESPECÍFICAS DO MODAL")
            or dados.modal_titulo == "INFORMAÇÕES ESPECÍFICAS DO MODAL MULTIMODAL"
        )
        assert dados.modal_detalhes
        assert dados.rntrc == ""

    def test_aquaviario_com_containers_e_lacres(self, certificado) -> None:
        corpo = pedido(
            modal="03",
            rntrc=None,
            tipo_servico="4",
            chaves_documentos=[],
            chaves_multimodal=[chave_cte(numero=2)],
            aquaviario={
                **AQUAVIARIO,
                "containers": [
                    {"numero": "ABCU1234567", "lacres": ["L1", "L2"]},
                    {"numero": "ABCU7654321"},
                ],
            },
            **papeis(),
        )
        xml = gerar_assinado(_dominio(corpo), certificado)
        proc = (
            b'<cteProc xmlns="http://www.portalfiscal.inf.br/cte" versao="4.00">'
            + xml.split(b"?>", 1)[1]
            + b"</cteProc>"
        )
        detalhes = dict(extrair_dacte(proc).modal_detalhes)

        assert detalhes["CONTAINERS"] == "ABCU1234567 lacres L1, L2; ABCU7654321"
