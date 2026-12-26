"""Grupos do documento MDF-e fora do modal: tipo de emitente, documentos vinculados, seguro e produto predominante.

O que se prova:

- `tipo_emitente` (`ide/tpEmit`) vem do pedido e é obrigatório; os três tipos geram XML aceito pelo XSD oficial do
  documento e do modal (carregado pelo próprio teste, `tests/verificacao_xmldsig.erros_xsd`), com `tpTransp`,
  `infPercurso`, `infCTe`, `seg`, `prodPred` e os totalizadores `qCTe`/`qNFe` na ordem da `xs:sequence`;
- cada regra do MOC MDF-e 3.00b (Anexo I) e das NT 2024.001, 2025.001 e 2026.001 aplicada em
  `app.mdfe.documento` tem um caso que a viola, e a recusa cita a regra e o código de rejeição;
- as regras que o MOC condiciona ao tipo de emitente não valem fora da condição (carga própria sem `tpTransp` não
  cai em seguro, produto, CIOT, pagamento nem RNTRC interestadual);
- pela rota (`POST /v1/transportes/mdfe` e `/mdfe/emitir`, PostgreSQL real, transporte falso): MDF-e de
  prestador aceito, regra violada é 422 `REGRA_LEIAUTE` sem gravar nem transmitir, e pedido sem `tipo_emitente` é
  422 na entrada.

Fontes: `src/notasbr/schemas/mdfe-3.00/mdfeTiposBasico_v3.00.xsd`; MOC MDF-e 3.00b Anexo I, item 2.2
(`sources/oficiais/insumos-2026-12-03/mdfe/manuais/MOC-MDFe-Anexo-I-Leiaute-e-Regras-Validao-v3.00b.pdf`); NT
2024.001 v1.02, 2025.001 v1.03 e 2026.001 v1.00 (`.../mdfe/notas-tecnicas/`). Nada sai da máquina.
"""

from __future__ import annotations

import base64
import gzip
from copy import deepcopy
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.db.models.invoice import FiscalDocument
from app.mdfe import ErroMDFe, documento
from app.mdfe.gerador import gerar, gerar_assinado
from app.mdfe.schemas import LocalLotacaoIn, MDFeIn, ProdutoPredominanteIn, SeguroIn
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import func, select

from tests.mdfe_comum import (
    CHAVES_CTE,
    CNPJ_TERCEIRO,
    CPF_PAGADOR,
    CPF_PROPRIETARIO,
    documento_prestador,
    lotacao,
    modal_completo,
    modal_minimo,
    produto_predominante,
    proprietario_da_tracao,
    seguro_completo,
)
from tests.test_mdfe_transmissao import CHAVE, endpoint_mdfe, payload, ret_mdfe  # noqa: F401
from tests.test_transporte_schemas import CHAVE_DOC, CHAVE_DOC_2, TestMDFeIn
from tests.verificacao_xmldsig import erros_xsd

NS = "{http://www.portalfiscal.inf.br/mdfe}"
XSD_MDFE = "mdfe-3.00/mdfe_v3.00.xsd"
XSD_MODAL = "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd"
ROTA_GERAR = "/v1/transportes/mdfe"
ROTA_EMITIR = "/v1/transportes/mdfe/emitir"
MOC = "MOC MDF-e 3.00b, Anexo I, regra"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def pedido(**extra: Any) -> dict[str, Any]:
    """Pedido de prestador (`tipo_emitente` 1) aceito; `extra` troca campos de `MDFeIn`."""
    return {**TestMDFeIn().base(), **documento_prestador(), **extra}


def _dominio(dados_in: dict[str, Any]):
    return MDFeIn(**dados_in).para_dominio(ambiente="2")


def _recusa(dados_in: dict[str, Any]) -> ErroMDFe:
    with pytest.raises(ErroMDFe) as erro:
        gerar(_dominio(dados_in))
    assert str(erro.value).startswith("rejeição ")
    return erro.value


def _filhos(elemento: etree._Element) -> list[str]:
    return [etree.QName(filho).localname for filho in elemento]


def _inf(xml: bytes) -> etree._Element:
    inf = etree.fromstring(xml).find(f"{NS}infMDFe")
    assert inf is not None
    return inf


def _aceito_nos_dois_xsd(xml: bytes) -> etree._Element:
    raiz = etree.fromstring(xml)
    assert erros_xsd(raiz, XSD_MDFE) == []
    rodo = raiz.find(f".//{NS}infModal/{NS}rodo")
    assert rodo is not None
    assert erros_xsd(rodo, XSD_MODAL) == []
    inf = raiz.find(f"{NS}infMDFe")
    assert inf is not None
    return inf


# --------------------------------------------------------------------------------------------- XML aceito


class TestTresTiposDeEmitente:
    def test_prestador_com_ct_e_seguro_e_produto(self, certificado) -> None:
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(pedido()), certificado))
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "1"
        assert inf.find(f"{NS}ide/{NS}tpTransp") is None
        assert [
            c.text for c in inf.iterfind(f"{NS}infDoc/{NS}infMunDescarga/{NS}infCTe/{NS}chCTe")
        ] == list(CHAVES_CTE)
        assert inf.find(f".//{NS}infNFe") is None
        # `seg` e `prodPred` entre `infDoc` e `tot`, na ordem do XSD.
        assert _filhos(inf) == ["ide", "emit", "infModal", "infDoc", "seg", "prodPred", "tot"]
        seg = inf.find(f"{NS}seg")
        assert _filhos(seg) == ["infResp", "infSeg", "nApol", "nAver", "nAver"]
        assert seg.findtext(f"{NS}infResp/{NS}respSeg") == "1"
        assert seg.findtext(f"{NS}infSeg/{NS}xSeg") == "SEGURADORA DE TESTE"
        assert _filhos(inf.find(f"{NS}prodPred")) == ["tpCarga", "xProd", "cEAN", "NCM"]
        # F51: `qCTe` conta os CT-e; sem NF-e, `qNFe` não sai.
        assert _filhos(inf.find(f"{NS}tot")) == ["qCTe", "vCarga", "cUnid", "qCarga"]
        assert inf.findtext(f"{NS}tot/{NS}qCTe") == "2"

    def test_carga_propria_com_nf_e_sem_os_grupos_de_prestador(self, certificado) -> None:
        """`tpEmit` 2 sem `tpTransp`: seguro, produto, CIOT e contratante não são exigidos."""
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(TestMDFeIn().base()), certificado))
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "2"
        assert _filhos(inf) == ["ide", "emit", "infModal", "infDoc", "tot"]
        assert _filhos(inf.find(f"{NS}tot")) == ["qNFe", "vCarga", "cUnid", "qCarga"]
        assert inf.findtext(f"{NS}tot/{NS}qNFe") == "1"

    def test_globalizado_com_nf_e_em_operacao_interna(self, certificado) -> None:
        dados_in = pedido(
            tipo_emitente="3",
            descargas=[
                {
                    "codigo_ibge": "5208707",
                    "nome": "GOIANIA",
                    "chaves_nfe": [CHAVE_DOC, CHAVE_DOC_2],
                }
            ],
        )
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(dados_in), certificado))
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "3"
        assert inf.findtext(f"{NS}tot/{NS}qNFe") == "2"
        assert inf.find(f"{NS}seg") is not None

    def test_ct_e_antes_de_nf_e_no_municipio_e_os_dois_totais(self, monkeypatch) -> None:
        """Ordem do XSD em `infMunDescarga` (`infCTe` antes de `infNFe`) e F51 nos dois totais.

        Combinação que F14/F15 proíbem para 1 e 2: conferida aqui no domínio, montando sem as regras.
        """
        from dataclasses import replace

        from app.mdfe import gerador

        dados_dominio = _dominio(TestMDFeIn().base())
        misto = replace(dados_dominio.descargas[0], chaves_cte=(CHAVES_CTE[0],))
        monkeypatch.setattr(gerador, "_conferir_documento", lambda _dados: None)
        # Em memória as tags saem sem namespace (o `xmlns` vem na serialização): relê o XML.
        inf = _inf(etree.tostring(gerar(replace(dados_dominio, descargas=(misto,)))))
        municipio = inf.find(f"{NS}infDoc/{NS}infMunDescarga")
        assert _filhos(municipio) == ["cMunDescarga", "xMunDescarga", "infCTe", "infNFe"]
        assert _filhos(inf.find(f"{NS}tot")) == ["qCTe", "qNFe", "vCarga", "cUnid", "qCarga"]

    def test_tipo_de_transportador_e_percurso(self, certificado) -> None:
        """`tpTransp` logo depois de `tpEmit`; `infPercurso` depois de `infMunCarrega`, na ordem da viagem."""
        modal = modal_completo()
        modal["veiculo_tracao"]["proprietario"] = {
            **proprietario_da_tracao(),
            "cnpj": None,
            "cpf": CPF_PROPRIETARIO,
        }
        modal["antt"]["contratantes"] = [{"cnpj": TestMDFeIn().base()["emitente"]["cnpj"]}]
        dados_in = pedido(
            tipo_transportador="2",
            modal_rodoviario=modal,
            uf_fim="SP",
            ufs_percurso=["MG"],
        )
        ide = _aceito_nos_dois_xsd(gerar_assinado(_dominio(dados_in), certificado)).find(f"{NS}ide")
        assert _filhos(ide)[:4] == ["cUF", "tpAmb", "tpEmit", "tpTransp"]
        assert ide.findtext(f"{NS}tpTransp") == "2"
        assert _filhos(ide)[-2:] == ["infMunCarrega", "infPercurso"]
        assert ide.findtext(f"{NS}infPercurso/{NS}UFPer") == "MG"

    def test_produto_so_com_tipo_e_descricao(self, certificado) -> None:
        """Fora da carga lotação, `cEAN` e `NCM` são opcionais no XSD: sem eles o grupo sai com os dois obrigatórios."""
        dados_in = pedido(
            produto_predominante={"tipo_carga": "12", "descricao": "GAS PRESSURIZADO"}
        )
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(dados_in), certificado))
        assert _filhos(inf.find(f"{NS}prodPred")) == ["tpCarga", "xProd"]
        assert inf.findtext(f"{NS}prodPred/{NS}tpCarga") == "12"

    def test_carga_lotacao_com_um_so_documento(self, certificado) -> None:
        """F55, F55a e F55b cumpridas: lotação (CEP e coordenadas), NCM e pagamento."""
        dados_in = pedido(
            descargas=[
                {"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_cte": [CHAVES_CTE[0]]}
            ],
            produto_predominante=produto_predominante(lotacao=lotacao()),
        )
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(dados_in), certificado))
        lotacao_xml = inf.find(f"{NS}prodPred/{NS}infLotacao")
        assert _filhos(lotacao_xml) == ["infLocalCarrega", "infLocalDescarrega"]
        assert lotacao_xml.findtext(f"{NS}infLocalCarrega/{NS}CEP") == "74000000"
        assert _filhos(lotacao_xml.find(f"{NS}infLocalDescarrega")) == ["latitude", "longitude"]

    def test_seguro_do_contratante_com_cpf_e_carga_propria_com_seguro_parcial(
        self, certificado
    ) -> None:
        """`respSeg` 2 com CPF (F93 cumprida); no carga própria o XSD basta: seguradora sem CNPJ sai vazia."""
        dados_in = pedido(seguros=[seguro_completo(responsavel="2", cpf_responsavel=CPF_PAGADOR)])
        seg = _aceito_nos_dois_xsd(gerar_assinado(_dominio(dados_in), certificado)).find(f"{NS}seg")
        assert seg.findtext(f"{NS}infResp/{NS}CPF") == CPF_PAGADOR

        propria = {
            **TestMDFeIn().base(),
            "seguros": [
                {
                    "responsavel": "2",
                    "cnpj_responsavel": CNPJ_TERCEIRO,
                    "seguradora": {"nome": "SEG"},
                },
                {"responsavel": "1"},
            ],
        }
        inf = _aceito_nos_dois_xsd(gerar_assinado(_dominio(propria), certificado))
        primeiro, segundo = inf.findall(f"{NS}seg")
        assert primeiro.findtext(f"{NS}infResp/{NS}CNPJ") == CNPJ_TERCEIRO
        # `TCnpjOpc` aceita vazio: o elemento sai, sem texto.
        assert primeiro.find(f"{NS}infSeg/{NS}CNPJ") is not None
        assert not primeiro.findtext(f"{NS}infSeg/{NS}CNPJ")
        assert _filhos(segundo) == ["infResp"]


# --------------------------------------------------------------------------------------------- regras


def _sem_seguro(d: dict[str, Any]) -> None:
    d["seguros"] = []


def _sem_produto(d: dict[str, Any]) -> None:
    d["produto_predominante"] = None


def _seguro_sem(campo: str):
    def aplicar(d: dict[str, Any]) -> None:
        seguro = seguro_completo()
        if campo == "cnpj_seguradora":
            seguro["seguradora"] = {"nome": "SEGURADORA DE TESTE"}
        elif campo == "averbacoes":
            seguro["averbacoes"] = []
        else:
            seguro[campo] = None
        d["seguros"] = [seguro]

    return aplicar


def _seguro_do_contratante_sem_documento(d: dict[str, Any]) -> None:
    d["seguros"] = [seguro_completo(responsavel="2")]


def _um_documento(d: dict[str, Any]) -> None:
    d["descargas"] = [{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_cte": [CHAVES_CTE[0]]}]


def _lotacao_sem_ncm(d: dict[str, Any]) -> None:
    _um_documento(d)
    d["produto_predominante"] = produto_predominante(lotacao=lotacao(), ncm=None)


def _lotacao_sem_pagamento(d: dict[str, Any]) -> None:
    _um_documento(d)
    d["produto_predominante"] = produto_predominante(lotacao=lotacao())
    d["modal_rodoviario"]["antt"]["pagamentos"] = []


def _sem_ciot_pagador_nem_contratante(d: dict[str, Any]) -> None:
    antt = d["modal_rodoviario"]["antt"]
    antt["ciots"] = []
    antt["contratantes"] = []
    for dispositivo in antt["vale_pedagio"]["dispositivos"]:
        dispositivo.pop("cnpj_pagador", None)
        dispositivo.pop("cpf_pagador", None)


def _sem_ciot(d: dict[str, Any]) -> None:
    d["modal_rodoviario"]["antt"]["ciots"] = []


def _modal_minimo_com_rntrc(d: dict[str, Any]) -> None:
    d["modal_rodoviario"] = modal_minimo(antt={"rntrc": "12345678"})


def _sem_antt(d: dict[str, Any]) -> None:
    d["modal_rodoviario"] = modal_minimo()


def _prestador_com_nf_e(d: dict[str, Any]) -> None:
    d["descargas"] = [{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_nfe": [CHAVE_DOC]}]


def _carga_propria_com_ct_e(d: dict[str, Any]) -> None:
    d["tipo_emitente"] = "2"


def _globalizado_com_ct_e(d: dict[str, Any]) -> None:
    d["tipo_emitente"] = "3"


def _globalizado(uf_fim: str):
    def aplicar(d: dict[str, Any]) -> None:
        d["tipo_emitente"] = "3"
        _prestador_com_nf_e(d)
        d["uf_fim"] = uf_fim

    return aplicar


def _proprietario(documento_proprietario: dict[str, Any], tipo_transportador: str | None):
    def aplicar(d: dict[str, Any]) -> None:
        d["modal_rodoviario"]["veiculo_tracao"]["proprietario"] = {
            **proprietario_da_tracao(),
            "cnpj": None,
            **documento_proprietario,
        }
        d["modal_rodoviario"]["antt"]["contratantes"] = [{"cnpj": d["emitente"]["cnpj"]}]
        d["tipo_transportador"] = tipo_transportador

    return aplicar


def _transportador_sem_proprietario(d: dict[str, Any]) -> None:
    d["tipo_transportador"] = "1"


def _cavalo_sem_reboque(d: dict[str, Any]) -> None:
    d["modal_rodoviario"]["reboques"] = []


#: (descrição, mudança no pedido de prestador aceito, regra citada).
CASOS: list[tuple[str, Any, str]] = [
    ("prestador-com-nf-e", _prestador_com_nf_e, f"{MOC} F14 (rejeição 638)"),
    ("carga-propria-com-ct-e", _carga_propria_com_ct_e, f"{MOC} F15 (rejeição 639)"),
    ("globalizado-com-ct-e", _globalizado_com_ct_e, f"{MOC} F16 (rejeição 540)"),
    ("globalizado-interestadual", _globalizado("SP"), f"{MOC} F17 (rejeição 541)"),
    ("globalizado-com-exterior", _globalizado("EX"), f"{MOC} F17 (rejeição 541)"),
    (
        "proprietario-cpf-sem-tac",
        _proprietario({"cpf": CPF_PROPRIETARIO}, "1"),
        f"{MOC} F18 (rejeição 743)",
    ),
    (
        "proprietario-cpf-sem-tipo",
        _proprietario({"cpf": CPF_PROPRIETARIO}, None),
        f"{MOC} F18 (rejeição 743)",
    ),
    (
        "proprietario-cnpj-com-tac",
        _proprietario({"cnpj": CNPJ_TERCEIRO}, "2"),
        f"{MOC} F19 (rejeição 744)",
    ),
    (
        "proprietario-cnpj-sem-tipo",
        _proprietario({"cnpj": CNPJ_TERCEIRO}, None),
        f"{MOC} F19 (rejeição 744)",
    ),
    (
        "transportador-sem-proprietario",
        _transportador_sem_proprietario,
        f"{MOC} F20 (rejeição 745)",
    ),
    (
        "cavalo-mecanico-sem-reboque",
        _cavalo_sem_reboque,
        "NT MDF-e 2024.001 v1.02, regra F89c (rejeição 523)",
    ),
    ("sem-seguro", _sem_seguro, f"{MOC} F91 (rejeição 698)"),
    ("seguro-sem-seguradora", _seguro_sem("seguradora"), f"{MOC} F92 (rejeição 699)"),
    ("seguro-sem-cnpj-da-seguradora", _seguro_sem("cnpj_seguradora"), f"{MOC} F92 (rejeição 699)"),
    ("seguro-sem-apolice", _seguro_sem("apolice"), f"{MOC} F92 (rejeição 699)"),
    ("seguro-sem-averbacao", _seguro_sem("averbacoes"), f"{MOC} F92 (rejeição 699)"),
    (
        "seguro-do-contratante-sem-documento",
        _seguro_do_contratante_sem_documento,
        f"{MOC} F93 (rejeição 542)",
    ),
    ("sem-produto-predominante", _sem_produto, f"{MOC} F54 (rejeição 725)"),
    ("lotacao-sem-infLotacao", _um_documento, f"{MOC} F55 (rejeição 726)"),
    (
        "lotacao-sem-ncm",
        _lotacao_sem_ncm,
        "NT MDF-e 2025.001 v1.03, item 2, regra F55a (rejeição 301)",
    ),
    (
        "lotacao-sem-pagamento",
        _lotacao_sem_pagamento,
        "NT MDF-e 2025.001 v1.03, item 2, regra F55b (rejeição 302)",
    ),
    (
        "sem-ciot-pagador-nem-contratante",
        _sem_ciot_pagador_nem_contratante,
        f"{MOC} F94 (rejeição 578)",
    ),
    ("antt-so-com-rntrc", _modal_minimo_com_rntrc, f"{MOC} F94 (rejeição 578)"),
    ("sem-infANTT", _sem_antt, f"{MOC} F94 (rejeição 578)"),
    ("sem-ciot", _sem_ciot, "NT MDF-e 2026.001 v1.00, item 1, regra 684 (rejeição 684)"),
]


@pytest.mark.parametrize(("mudanca", "regra"), [c[1:] for c in CASOS], ids=[c[0] for c in CASOS])
def test_regra_recusa_antes_de_montar_citando_a_fonte(mudanca, regra: str) -> None:
    dados_in = deepcopy(pedido())
    mudanca(dados_in)
    assert _recusa(dados_in).regra == regra


class TestRegrasForaDaCondicao:
    """O que o MOC condiciona ao tipo de emitente não vale fora da condição."""

    def test_carga_propria_sem_tipo_de_transportador_nao_confere_pagamento(self) -> None:
        """F52 a F63 exigem "regras de prestador": `tpEmit` 2 sem `tpTransp` não cai nelas."""
        modal = modal_completo()
        modal["antt"]["pagamentos"][0]["valor_contrato"] = "1.00"  # violaria F58
        gerar(_dominio({**TestMDFeIn().base(), "modal_rodoviario": modal}))

    def test_carga_propria_com_tipo_de_transportador_confere_pagamento_ciot_e_produto(self) -> None:
        modal = modal_completo()
        modal["veiculo_tracao"]["proprietario"] = proprietario_da_tracao()
        modal["antt"]["contratantes"] = [{"cnpj": TestMDFeIn().base()["emitente"]["cnpj"]}]
        modal["antt"]["pagamentos"][0]["valor_contrato"] = "1.00"
        base = {
            **TestMDFeIn().base(),
            "modal_rodoviario": modal,
            "tipo_transportador": "1",
            # Duas NF-e: não é carga lotação (F55 fica para o caso de um DF-e só).
            "descargas": [
                {
                    "codigo_ibge": "5208707",
                    "nome": "GOIANIA",
                    "chaves_nfe": [CHAVE_DOC, CHAVE_DOC_2],
                }
            ],
        }
        assert _recusa(base).regra == f"{MOC} F58 (rejeição 746)"
        modal["antt"]["pagamentos"][0]["valor_contrato"] = "1000.00"
        assert _recusa(base).regra == f"{MOC} F54 (rejeição 725)"
        # Com produto, passa: seguro (F91) é só de `tpEmit` 1 e 3, mesmo com `tpTransp`.
        gerar(_dominio({**base, "produto_predominante": produto_predominante()}))

    def test_rntrc_interestadual_so_para_prestador_e_globalizado(self) -> None:
        """F108: "tipo de emitente for Prestador de Serviço de Transporte (tpEmit=1) ou globalizado (tpEmit=3)"."""
        gerar(_dominio({**TestMDFeIn().base(), "uf_fim": "SP"}))
        sem_rntrc = deepcopy(pedido(uf_fim="SP"))
        sem_rntrc["modal_rodoviario"]["antt"]["rntrc"] = None
        assert _recusa(sem_rntrc).regra == f"{MOC} F108 (rejeição 688)"

    def test_pagador_do_vale_pedagio_dispensa_o_contratante(self) -> None:
        """F94: com responsável pelo pagamento do vale-pedágio, o contratante não é exigido (o CIOT, sim: 684)."""
        dados_in = deepcopy(pedido())
        antt = dados_in["modal_rodoviario"]["antt"]
        antt["contratantes"] = []
        antt["ciots"] = []
        assert _recusa(dados_in).regra.startswith("NT MDF-e 2026.001")

    def test_vale_pedagio_sem_pagador_nao_conta_como_tomador(self) -> None:
        dados_in = deepcopy(pedido())
        antt = dados_in["modal_rodoviario"]["antt"]
        antt["contratantes"] = []
        antt["ciots"] = []
        antt["vale_pedagio"]["dispositivos"] = [antt["vale_pedagio"]["dispositivos"][2]]
        assert _recusa(dados_in).regra == f"{MOC} F94 (rejeição 578)"

    def test_antt_sem_vale_pedagio_conta_so_ciot_e_contratante(self) -> None:
        dados_in = deepcopy(pedido())
        del dados_in["modal_rodoviario"]["antt"]["vale_pedagio"]
        gerar(_dominio(dados_in))

    def test_contratante_e_ciot_bastam(self) -> None:
        """Sem vale-pedágio e só com o necessário: CIOT e um contratante."""
        dados_in = deepcopy(pedido())
        dados_in["modal_rodoviario"]["antt"] = {
            "rntrc": "12345678",
            "ciots": [{"cnpj": CNPJ_TERCEIRO}],
            "contratantes": [{"cnpj": CNPJ_TERCEIRO}],
        }
        gerar(_dominio(dados_in))


def test_regras_de_prestador_e_a_condicao_do_moc() -> None:
    assert documento.exige_regras_de_prestador("1", None)
    assert documento.exige_regras_de_prestador("3", None)
    assert documento.exige_regras_de_prestador("2", "1")
    assert not documento.exige_regras_de_prestador("2", None)


# --------------------------------------------------------------------------------------------- entrada


class TestEntrada:
    def test_tipo_de_emitente_e_obrigatorio(self) -> None:
        base = TestMDFeIn().base()
        del base["tipo_emitente"]
        with pytest.raises(ValidationError, match="tipo_emitente"):
            MDFeIn(**base)

    @pytest.mark.parametrize("valor", ["0", "4", 1])
    def test_tipo_de_emitente_fora_do_dominio(self, valor) -> None:
        with pytest.raises(ValidationError, match="tipo_emitente"):
            MDFeIn(**TestMDFeIn().base(tipo_emitente=valor))

    def test_descarga_sem_documento(self) -> None:
        with pytest.raises(ValidationError, match="F26"):
            MDFeIn(**TestMDFeIn().base(descargas=[{"codigo_ibge": "5208707", "nome": "GOIANIA"}]))

    def test_chave_de_ct_e_com_formato_errado(self) -> None:
        with pytest.raises(ValidationError, match="44 dígitos"):
            MDFeIn(
                **TestMDFeIn().base(
                    descargas=[{"codigo_ibge": "5208707", "nome": "GOIANIA", "chaves_cte": ["57"]}]
                )
            )

    def test_percurso_com_mais_de_25_ufs(self) -> None:
        with pytest.raises(ValidationError, match="ufs_percurso"):
            MDFeIn(**TestMDFeIn().base(ufs_percurso=["MG"] * 26))

    @pytest.mark.parametrize(
        ("modelo", "dados_in", "mensagem"),
        [
            (SeguroIn, {"responsavel": "3"}, "responsavel"),
            (
                SeguroIn,
                {
                    "responsavel": "2",
                    "cnpj_responsavel": CNPJ_TERCEIRO,
                    "cpf_responsavel": CPF_PAGADOR,
                },
                "não os dois",
            ),
            (SeguroIn, {"responsavel": "1", "seguradora": {"nome": "X" * 31}}, "nome"),
            (SeguroIn, {"responsavel": "1", "apolice": "X" * 21}, "apolice"),
            (SeguroIn, {"responsavel": "1", "averbacoes": ["X" * 41]}, "averbacoes"),
            (SeguroIn, {"responsavel": "1", "campo": "x"}, "campo"),
            (ProdutoPredominanteIn, produto_predominante(tipo_carga="13"), "tipo_carga"),
            (ProdutoPredominanteIn, produto_predominante(ncm="123"), "ncm"),
            (ProdutoPredominanteIn, produto_predominante(gtin="1234567"), "gtin"),
            (ProdutoPredominanteIn, produto_predominante(descricao="X" * 121), "descricao"),
            (LocalLotacaoIn, {}, "CEP ou latitude e longitude juntas"),
            (LocalLotacaoIn, {"latitude": "-16.686891"}, "juntas"),
            (LocalLotacaoIn, {"cep": "74000000", "latitude": "-16.686891"}, "não os dois"),
            (LocalLotacaoIn, {"cep": "7400000"}, "cep"),
            (LocalLotacaoIn, {"latitude": "-91.000000", "longitude": "0.000000"}, "latitude"),
            (LocalLotacaoIn, {"latitude": "0.000000", "longitude": "-181.000000"}, "longitude"),
        ],
        ids=[
            "seguro-responsavel-fora",
            "seguro-dois-documentos",
            "seguradora-nome-longo",
            "apolice-longa",
            "averbacao-longa",
            "seguro-campo-desconhecido",
            "tipo-de-carga-fora",
            "ncm-fora-do-padrao",
            "gtin-fora-do-padrao",
            "descricao-longa",
            "local-vazio",
            "local-so-latitude",
            "local-cep-e-coordenada",
            "cep-curto",
            "latitude-fora",
            "longitude-fora",
        ],
    )
    def test_formatos_e_escolhas_do_xsd(self, modelo, dados_in: dict, mensagem: str) -> None:
        with pytest.raises(ValidationError, match=mensagem):
            modelo(**dados_in)

    @pytest.mark.parametrize(
        "coordenadas",
        [("90.000000", "180.000000"), ("-90.000000", "-180.000000"), ("0.123456", "179.999999")],
    )
    def test_coordenadas_nos_limites_do_xsd(self, coordenadas) -> None:
        latitude, longitude = coordenadas
        assert (
            LocalLotacaoIn(latitude=latitude, longitude=longitude).para_dominio().latitude
            == latitude
        )


# --------------------------------------------------------------------------------------------- rotas


def _sem_identidade(dados_in: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in dados_in.items() if k not in ("numero", "chave")}


async def _documentos(sessao_db) -> int:
    sessao_db.expire_all()
    return await sessao_db.scalar(select(func.count()).select_from(FiscalDocument))


class TestRotas:
    async def test_geracao_de_prestador_aceita_e_grava(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        resposta = await cliente.post(
            ROTA_GERAR, json=_sem_identidade(pedido()), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        inf = _aceito_nos_dois_xsd(resposta.content)
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "1"
        assert inf.find(f"{NS}seg") is not None and inf.find(f"{NS}prodPred") is not None
        assert await _documentos(sessao_db) == 1

    @pytest.mark.parametrize("rota", [ROTA_GERAR, ROTA_EMITIR])
    async def test_regra_violada_e_422_sem_gravar_nem_transmitir(
        self,
        cliente,
        tenant_pronto,
        endpoint_mdfe,  # noqa: F811
        transporte_falso,
        sessao_db,
        rota: str,
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return ret_mdfe()

        transporte_falso["impl"] = capturar
        dados_in = pedido(seguros=[], chave=CHAVE)
        if rota == ROTA_GERAR:
            dados_in = _sem_identidade(dados_in)
        resposta = await cliente.post(rota, json=dados_in, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "REGRA_LEIAUTE"
        assert corpo["detalhes"][0]["regra"] == f"{MOC} F91 (rejeição 698)"
        assert "rejeição 698" in corpo["detail"]
        assert enviados == []
        assert await _documentos(sessao_db) == 0

    async def test_pedido_sem_tipo_de_emitente_e_422_na_entrada(
        self, cliente, tenant_pronto
    ) -> None:
        dados_in = _sem_identidade(TestMDFeIn().base())
        del dados_in["tipo_emitente"]
        resposta = await cliente.post(ROTA_GERAR, json=dados_in, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        assert any("tipo_emitente" in erro["loc"] for erro in resposta.json()["detail"])

    async def test_emissao_de_prestador_entrega_o_documento_completo_e_autoriza(
        self,
        cliente,
        tenant_pronto,
        endpoint_mdfe,  # noqa: F811
        transporte_falso,
        sessao_db,
    ) -> None:
        enviados: list[bytes] = []

        async def capturar(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            enviados.append(corpo)
            return ret_mdfe()

        transporte_falso["impl"] = capturar
        resposta = await cliente.post(
            ROTA_EMITIR, json=payload(**documento_prestador()), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        (corpo,) = enviados
        dados_msg = etree.fromstring(corpo).find(".//{*}mdfeDadosMsg")
        enviado = gzip.decompress(base64.b64decode(dados_msg.text))
        inf = _aceito_nos_dois_xsd(enviado)
        assert inf.findtext(f"{NS}ide/{NS}tpEmit") == "1"
        assert _filhos(inf) == ["ide", "emit", "infModal", "infDoc", "seg", "prodPred", "tot"]
        sessao_db.expire_all()
        gravado = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.chave == CHAVE)
        )
        assert gravado is not None and gravado.protocolo
        assert b"<seg>" in gravado.xml_autorizado.encode()


class TestChaveSoComDigitoAscii:
    """O padrão da chave é `[0-9]{44}`: `\\d` do pydantic aceitava dígito de outro alfabeto (ex.: U+0661)."""

    @pytest.mark.parametrize("rota", [ROTA_GERAR, ROTA_EMITIR])
    async def test_digito_de_outro_alfabeto_e_422_sem_gravar(
        self, cliente, tenant_pronto, sessao_db, rota: str
    ) -> None:
        chave = pedido()["chave"]
        resposta = await cliente.post(
            rota,
            json=pedido(chave=chave[:-1] + chr(0x0661)),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert [erro["loc"] for erro in resposta.json()["detail"]] == [["body", "chave"]]
        assert await _documentos(sessao_db) == 0
