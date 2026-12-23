"""Modal rodoviário do MDF-e: XML na ordem do XSD, regras do MOC conferíveis localmente e escolhas da borda.

Cada regra do MOC MDF-e 3.00b (Anexo I) aplicada em `app.mdfe.rodoviario.conferir` tem aqui um caso que a viola,
partindo do pedido completo de `tests/mdfe_comum.py` (que passa em todas), e a recusa cita a regra e a rejeição.
O XML do pedido completo é conferido no XSD oficial do modal pelo próprio validador de produção (`app.mdfe.validar`,
chamado por `gerar_assinado`) e, de novo, pelo carregador independente dos testes.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
from typing import Any

import pytest
from app.certificates.cofre import CertificadoA1
from app.mdfe import ErroMDFe, validar
from app.mdfe.gerador import gerar, gerar_assinado
from app.mdfe.schemas import (
    CiotIn,
    ContratanteIn,
    DispositivoValePedagioIn,
    MDFeIn,
    ModalRodoviarioIn,
    PagamentoIn,
    ProprietarioIn,
)
from lxml import etree
from pydantic import ValidationError

from tests.mdfe_comum import (
    CNPJ_EMITENTE,
    CNPJ_TERCEIRO,
    CPF_CONDUTOR,
    CPF_PAGADOR,
    documento_prestador,
    modal_completo,
    modal_minimo,
    proprietario_da_tracao,
)
from tests.test_mdfe_gerador import dados
from tests.test_transporte_schemas import TestMDFeIn
from tests.verificacao_xmldsig import erros_xsd

NS = "{http://www.portalfiscal.inf.br/mdfe}"
XSD_MODAL = "mdfe-3.00/mdfeModalRodoviario_v3.00.xsd"


@pytest.fixture(scope="module")
def certificado() -> CertificadoA1:
    from tests.test_fase2_certificado import SENHA, gerar_pfx

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


def _dados(modal: dict[str, Any], *, prestador: bool = True, **extra: Any):
    """MDF-e com o `modal`. Por padrão de prestador (`tpEmit` 1): é a condição das regras de pagamento (F52 a F63)
    e do RNTRC interestadual (F108). Com proprietário do veículo de tração, o `tpTransp` que F18/F19 pedem."""
    if prestador:
        prestador_in = MDFeIn(
            **{**TestMDFeIn().base(), **documento_prestador(modal_rodoviario=modal)}
        )
        extra = {
            "tipo_emitente": "1",
            "descargas": tuple(d.para_dominio() for d in prestador_in.descargas),
            "seguros": tuple(s.para_dominio() for s in prestador_in.seguros),
            "produto_predominante": prestador_in.produto_predominante.para_dominio(),
            **extra,
        }
        proprietario = modal["veiculo_tracao"].get("proprietario")
        if proprietario:
            extra.setdefault("tipo_transportador", "2" if proprietario.get("cpf") else "1")
    return dados(modal_rodoviario=ModalRodoviarioIn(**modal).para_dominio(), **extra)


def _rodo(xml: bytes) -> etree._Element:
    rodo = etree.fromstring(xml).find(f".//{NS}infModal/{NS}rodo")
    assert rodo is not None
    return rodo


class TestXmlDoModal:
    def test_pedido_completo_sai_na_ordem_do_xsd_e_valido(self, certificado) -> None:
        rodo = _rodo(gerar_assinado(_dados(modal_completo()), certificado))
        assert erros_xsd(rodo, XSD_MODAL) == []
        antt = rodo.find(f"{NS}infANTT")
        assert antt is not None
        assert [etree.QName(f).localname for f in antt] == [
            "RNTRC",
            "infCIOT",
            "infCIOT",
            "valePed",
            "infContratante",
            "infContratante",
            "infContratante",
            "infPag",
            "infPag",
            "infPag",
        ]
        prazo = antt.find(f"{NS}infPag")
        assert prazo is not None
        assert [etree.QName(f).localname for f in prazo] == [
            "xNome",
            "CNPJ",
            "Comp",
            "Comp",
            "vContrato",
            "indAltoDesemp",
            "indPag",
            "vAdiant",
            "indAntecipaAdiant",
            "infPrazo",
            "infPrazo",
            "tpAntecip",
            "infBanc",
        ]
        assert prazo.findtext(f"{NS}infPrazo/{NS}nParcela") == "001"
        bancos = [
            etree.QName(p.find(f"{NS}infBanc")[0]).localname for p in antt.iterfind(f"{NS}infPag")
        ]
        assert bancos == ["codBanco", "CNPJIPEF", "PIX"]
        tracao = rodo.find(f"{NS}veicTracao")
        assert tracao is not None
        assert [etree.QName(f).localname for f in tracao] == [
            "cInt",
            "placa",
            "RENAVAM",
            "tara",
            "capKG",
            "capM3",
            "condutor",
            "condutor",
            "tpRod",
            "tpCar",
            "UF",
        ]
        reboque = rodo.find(f"{NS}veicReboque/{NS}prop")
        assert reboque is not None
        assert [etree.QName(f).localname for f in reboque] == [
            "CPF",
            "RNTRC",
            "xNome",
            "IE",
            "UF",
            "tpProp",
        ]

    def test_veiculo_de_terceiro_com_o_emitente_como_unico_contratante(self, certificado) -> None:
        """F64 e F65 cumpridas: proprietário diferente do emitente, contratante único igual ao emitente."""
        modal = modal_completo()
        modal["veiculo_tracao"]["proprietario"] = proprietario_da_tracao()
        modal["antt"]["contratantes"] = [{"cnpj": CNPJ_EMITENTE}]
        rodo = _rodo(gerar_assinado(_dados(modal), certificado))
        assert erros_xsd(rodo, XSD_MODAL) == []
        assert rodo.findtext(f"{NS}veicTracao/{NS}prop/{NS}CNPJ") == CNPJ_TERCEIRO

    def test_viagem_com_exterior_dispensa_a_placa_nacional(self, certificado) -> None:
        """F89 só vale quando nem o carregamento nem a descarga são no exterior (`EX`)."""
        modal = modal_minimo()
        modal["veiculo_tracao"]["placa"] = "AB1234"
        modal["antt"] = {"rntrc": "12345678"}
        rodo = _rodo(gerar_assinado(_dados(modal, prestador=False, uf_fim="EX"), certificado))
        assert rodo.findtext(f"{NS}veicTracao/{NS}placa") == "AB1234"


def _mudar(caminho: str, valor: Any) -> Callable[[dict[str, Any]], None]:
    """Troca `valor` em `caminho` (chaves e índices separados por `.`) do modal."""

    def aplicar(modal: dict[str, Any]) -> None:
        *partes, ultima = caminho.split(".")
        alvo: Any = modal
        for parte in partes:
            alvo = alvo[int(parte)] if parte.isdigit() else alvo[parte]
        if ultima.isdigit():
            alvo[int(ultima)] = valor
        else:
            alvo[ultima] = valor

    return aplicar


def _sem_antt(modal: dict[str, Any]) -> None:
    del modal["antt"]


def _proprietario_da_tracao(modal: dict[str, Any]) -> None:
    modal["veiculo_tracao"]["proprietario"] = proprietario_da_tracao()


def _proprietario_sem_antt(modal: dict[str, Any]) -> None:
    _proprietario_da_tracao(modal)
    _sem_antt(modal)


def _contratante_repetido(modal: dict[str, Any]) -> None:
    modal["antt"]["contratantes"].append({"cnpj": CNPJ_TERCEIRO})


def _estrangeiro_repetido(modal: dict[str, Any]) -> None:
    modal["antt"]["contratantes"].append({"id_estrangeiro": "EXT-001"})


def _condutor_repetido(modal: dict[str, Any]) -> None:
    modal["veiculo_tracao"]["condutores"][1]["cpf"] = CPF_CONDUTOR


def _a_vista_com_parcelas(modal: dict[str, Any]) -> None:
    pagamento = modal["antt"]["pagamentos"][0]
    pagamento["forma_pagamento"] = "0"
    pagamento["valor_adiantamento"] = None


def _a_vista_com_adiantamento(modal: dict[str, Any]) -> None:
    pagamento = modal["antt"]["pagamentos"][0]
    pagamento["forma_pagamento"] = "0"
    pagamento["parcelas"] = []


def _parcelas_fora_de_ordem(modal: dict[str, Any]) -> None:
    parcelas = modal["antt"]["pagamentos"][0]["parcelas"]
    parcelas[1]["vencimento"] = "2026-12-05"


#: (descrição, mudança no pedido completo, UF de fim, regra citada).
CASOS_DE_REGRA: list[tuple[str, Callable[[dict[str, Any]], None], str, str]] = [
    ("placa-fora-do-formato-nacional", _mudar("veiculo_tracao.placa", "AB1234"), "GO", "F89"),
    ("placa-do-reboque-fora-do-formato", _mudar("reboques.1.placa", "ABCD123"), "GO", "F89"),
    (
        "cpf-do-condutor-invalido",
        _mudar("veiculo_tracao.condutores.0.cpf", "12345678900"),
        "GO",
        "F100",
    ),
    ("condutor-repetido", _condutor_repetido, "GO", "F99"),
    (
        "proprietario-da-tracao-invalido",
        _mudar(
            "veiculo_tracao.proprietario", {**proprietario_da_tracao(), "cnpj": "11222333000100"}
        ),
        "GO",
        "F103",
    ),
    (
        "proprietario-do-reboque-invalido",
        _mudar("reboques.0.proprietario.cpf", "11111111111"),
        "GO",
        "F104",
    ),
    (
        "proprietario-igual-ao-emitente",
        _mudar("veiculo_tracao.proprietario", {**proprietario_da_tracao(), "cnpj": CNPJ_EMITENTE}),
        "GO",
        "F64",
    ),
    ("proprietario-com-varios-contratantes", _proprietario_da_tracao, "GO", "F65"),
    ("proprietario-sem-contratante", _proprietario_sem_antt, "GO", "F65"),
    ("interestadual-sem-antt", _sem_antt, "MT", "F108"),
    ("interestadual-sem-rntrc", _mudar("antt.rntrc", None), "MT", "F108"),
    ("ciot-com-cpf-invalido", _mudar("antt.ciots.1.cpf", "24681357900"), "GO", "F101"),
    (
        "vale-pedagio-sem-categoria",
        _mudar("antt.vale_pedagio.categoria_combinacao", None),
        "GO",
        "F95",
    ),
    (
        "fornecedor-do-vale-pedagio-invalido",
        _mudar("antt.vale_pedagio.dispositivos.0.cnpj_fornecedor", "22333444000100"),
        "GO",
        "F96",
    ),
    (
        "pagador-do-vale-pedagio-invalido",
        _mudar("antt.vale_pedagio.dispositivos.1.cpf_pagador", "24681357900"),
        "GO",
        "F98",
    ),
    ("contratante-invalido", _mudar("antt.contratantes.0.cnpj", "11444777000100"), "GO", "F102"),
    ("contratante-repetido", _contratante_repetido, "GO", "F66"),
    ("estrangeiro-repetido", _estrangeiro_repetido, "GO", "F66"),
    ("pagador-do-frete-invalido", _mudar("antt.pagamentos.1.cpf", "24681357900"), "GO", "F56"),
    ("ipef-invalido", _mudar("antt.pagamentos.1.cnpj_ipef", "33444555000100"), "GO", "F57"),
    (
        "componentes-diferentes-do-contrato",
        _mudar("antt.pagamentos.0.valor_contrato", "1000.02"),
        "GO",
        "F58",
    ),
    ("a-vista-com-parcelas", _a_vista_com_parcelas, "GO", "F53"),
    ("a-vista-com-adiantamento", _a_vista_com_adiantamento, "GO", "F63"),
    ("a-prazo-sem-parcelas", _mudar("antt.pagamentos.0.parcelas", []), "GO", "F52"),
    ("parcela-fora-de-sequencia", _mudar("antt.pagamentos.0.parcelas.0.numero", 2), "GO", "F59"),
    (
        "parcela-antes-da-emissao",
        _mudar("antt.pagamentos.0.parcelas.0.vencimento", "2026-11-25"),
        "GO",
        "F60",
    ),
    ("parcela-antes-da-anterior", _parcelas_fora_de_ordem, "GO", "F61"),
    (
        "parcelas-diferentes-do-contrato",
        _mudar("antt.pagamentos.0.valor_adiantamento", "199.98"),
        "GO",
        "F62",
    ),
]


@pytest.mark.parametrize(
    ("mudanca", "uf_fim", "regra"),
    [caso[1:] for caso in CASOS_DE_REGRA],
    ids=[caso[0] for caso in CASOS_DE_REGRA],
)
def test_regra_do_moc_recusa_antes_de_montar(
    mudanca: Callable[[dict[str, Any]], None], uf_fim: str, regra: str
) -> None:
    modal = modal_completo()
    mudanca(modal)
    with pytest.raises(ErroMDFe) as erro:
        gerar(_dados(modal, uf_fim=uf_fim))
    assert erro.value.regra.startswith(f"MOC MDF-e 3.00b, Anexo I, regra {regra} ")
    assert str(erro.value).startswith("rejeição ")


def test_somas_toleram_um_centavo() -> None:
    """F58 e F62: o autorizador aceita R$ 0,01 a mais ou a menos."""
    modal = modal_completo()
    pagamento = modal["antt"]["pagamentos"][0]
    # Componentes (1000.00) e parcelas mais adiantamento (1000.00) diferem do contrato em um centavo.
    pagamento["valor_contrato"] = "1000.01"
    # Em memória o gerador cria as tags sem namespace (o `xmlns` sai na serialização): relê o XML.
    rodo = _rodo(etree.tostring(gerar(_dados(modal))))
    assert erros_xsd(rodo, XSD_MODAL) == []


class TestValidadorDoModal:
    """`app.mdfe.validar` aplica o XSD do modal: o `mdfe_v3.00.xsd` sozinho aceitaria tudo isto."""

    def _assinado(self, certificado) -> etree._Element:
        return etree.fromstring(
            gerar_assinado(_dados(modal_minimo(), prestador=False), certificado)
        )

    def test_versao_do_modal_diferente_recusa(self, certificado) -> None:
        raiz = self._assinado(certificado)
        # O XSD do documento aceita 3.00 a 3.99 em `versaoModal`; só o modal 3.00 está versionado aqui.
        raiz.find(f".//{NS}infModal").set("versaoModal", "3.01")
        with pytest.raises(ErroMDFe, match="versão do modal"):
            validar(etree.tostring(raiz))

    def test_outro_modal_recusa(self, certificado) -> None:
        raiz = self._assinado(certificado)
        inf_modal = raiz.find(f".//{NS}infModal")
        inf_modal.replace(inf_modal[0], etree.Element(f"{NS}aereo"))
        with pytest.raises(ErroMDFe, match="modal não suportado"):
            validar(etree.tostring(raiz))

    def test_rodo_vazio_recusa_pelo_xsd_do_modal(self, certificado) -> None:
        raiz = self._assinado(certificado)
        rodo = raiz.find(f".//{NS}rodo")
        for filho in list(rodo):
            rodo.remove(filho)
        with pytest.raises(ErroMDFe, match="leiaute do modal rodoviário do MDF-e") as erro:
            validar(etree.tostring(raiz))
        assert "veicTracao" in str(erro.value)


class TestEscolhasDaBorda:
    """Escolhas `xs:choice` do XSD do modal que o Pydantic recusa antes do gerador."""

    @pytest.mark.parametrize(
        ("modelo", "dados_in", "mensagem"),
        [
            (
                ProprietarioIn,
                {**proprietario_da_tracao(), "cpf": CPF_PAGADOR},
                "exatamente um de cpf, cnpj",
            ),
            (ProprietarioIn, {**proprietario_da_tracao(), "uf": None}, "IE e UF"),
            (CiotIn, {"codigo": "123456789012"}, "exatamente um de cpf, cnpj"),
            (
                DispositivoValePedagioIn,
                {
                    "cnpj_fornecedor": CNPJ_TERCEIRO,
                    "cnpj_pagador": CNPJ_TERCEIRO,
                    "cpf_pagador": CPF_PAGADOR,
                    "valor": "1.00",
                },
                "não os dois",
            ),
            (
                ContratanteIn,
                {"nome": "SEM DOCUMENTO"},
                "exatamente um de cpf, cnpj, id_estrangeiro",
            ),
            (
                PagamentoIn,
                {
                    **deepcopy(modal_completo()["antt"]["pagamentos"][1]),
                    "pix": "chave@exemplo.invalid",
                },
                "exatamente um de banco, cnpj_ipef, pix",
            ),
        ],
        ids=[
            "proprietario-com-cpf-e-cnpj",
            "proprietario-com-ie-sem-uf",
            "ciot-sem-responsavel",
            "vale-pedagio-com-dois-pagadores",
            "contratante-sem-documento",
            "pagamento-com-dois-meios",
        ],
    )
    def test_escolha_violada_recusa(self, modelo, dados_in: dict, mensagem: str) -> None:
        with pytest.raises(ValidationError, match=mensagem):
            modelo(**dados_in)


def test_data_de_emissao_da_regra_e_a_do_mdfe() -> None:
    """F60 compara com a data de emissão do próprio MDF-e (o `dhEmi`), não com o relógio."""
    modal = modal_completo()
    modal["antt"]["pagamentos"][0]["parcelas"][0]["vencimento"] = "2026-12-01"
    with pytest.raises(ErroMDFe, match="736"):
        gerar(_dados(modal, data_emissao=datetime(2026, 12, 2, 8, 0)))


# ------------------------------------------------------------------ o que o pacote 1.04 mudou no XSD (ONB-091)


@pytest.mark.parametrize(("proc_emi", "aceito"), [("0", True), ("4", True), ("3", False)])
def test_onb_091_xsd_aceita_a_emissao_por_paa_no_procemi(certificado, proc_emi, aceito) -> None:
    """`TProcEmi`: 4 é a emissão por Provedor de Assinatura e Autorização; o pacote 1.03 só aceitava 0."""
    mdfe = etree.fromstring(gerar_assinado(_dados(modal_completo()), certificado))
    mdfe.find(f".//{NS}ide/{NS}procEmi").text = proc_emi
    erros = [e for e in erros_xsd(mdfe, "mdfe-3.00/mdfe_v3.00.xsd") if "procEmi" in e]
    assert (erros == []) is aceito


def test_onb_091_xsd_do_modal_recusa_cnpj_vazio_do_contratante(certificado) -> None:
    """`infContratante/CNPJ` passou de `TCnpjOpc`, que aceitava vazio, para `TCnpj`."""
    rodo = _rodo(gerar_assinado(_dados(modal_completo()), certificado))
    assert erros_xsd(rodo, XSD_MODAL) == []
    cnpj = rodo.find(f".//{NS}infContratante/{NS}CNPJ")
    assert cnpj is not None
    cnpj.text = ""
    assert any("CNPJ" in erro for erro in erros_xsd(rodo, XSD_MODAL))
