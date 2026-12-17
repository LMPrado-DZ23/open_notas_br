"""NFCom de substituição (`finNFCom` 3) e de ajuste (`finNFCom` 4): grupo `gSub`, referência do ajuste por item
(`chNFComAnt`/`nItemAnt`), regras G43 a G66 do Anexo I que se conferem sem o autorizador, L07 (524) no cancelamento,
DANFE-COM com a referência, /v1 e /v2, idempotência e repetição (ADR 0019).

As regras que dependem de o autorizador conhecer a nota anterior (G48 a G52, G54 a G56, G60 a G63, G66 e o tpFat
da anterior na G65) não são conferidas aqui, e o teste `test_regras_do_autorizador_nao_sao_conferidas_aqui` fixa isso.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import pytest
from app.core.catalogo_erros import ErroDeCliente
from app.danfe import gerar
from app.db.models.contrato_v2 import EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.nfcom import xsd
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from lxml import etree
from pydantic import ValidationError
from sqlalchemy import select

from notasbr.chave import calcular_dv
from tests import nfcom_comum as c
from tests.golden_pdf import colapsar, texto_normalizado
from tests.idempotencia_comum import com_chave
from tests.test_nfcom_v2 import _emitir as emitir_v2
from tests.test_nfcom_v2 import pedido as pedido_v2

EM_2026 = datetime(2026, 12, 15, 13, 0, tzinfo=UTC)
NS = f"{{{c.NS}}}"
JUSTIFICATIVA = "erro de faturamento do periodo"


def _chave(
    *,
    cnpj: str = c.emitente()["CNPJ"],
    aamm: str = "2611",
    mod: str = "62",
    numero: str = "000000007",
    tp_emis: str = "1",
    uf: str = "43",
    dv: str | None = None,
) -> str:
    base = f"{uf}{aamm}{cnpj}{mod}001{numero}{tp_emis}01234567"
    return base + (dv or calcular_dv(base))


CHAVE_ORIGINAL = _chave()
OUTRO_CNPJ = "11444777000161"


def _substituicao(**grupo: Any) -> dict[str, Any]:
    documento = c.documento()
    documento["ide"]["finNFCom"] = "3"
    documento["gSub"] = {"chNFCom": CHAVE_ORIGINAL, "motSub": "01", **grupo}
    return documento


def _ajuste(**extra: Any) -> dict[str, Any]:
    documento = c.documento()
    documento["ide"]["finNFCom"] = "4"
    documento["det"][0].update({"chNFComAnt": CHAVE_ORIGINAL, "nItemAnt": "1"})
    del documento["gFat"]  # G80: o ajuste não leva fatura
    documento.update(extra)
    return documento


def _conferir(documento: dict[str, Any], *, momento: datetime = EM_2026):
    return conferir(
        EmitenteNFComIn.model_validate(c.emitente()),
        DocumentoNFComIn.model_validate(documento),
        dh_emissao=momento,
        ambiente="homologacao",
    )


def _regras(documento: dict[str, Any]) -> list[str]:
    with pytest.raises(ErroDeCliente) as erro:
        _conferir(documento)
    assert erro.value.codigo == "REGRA_LEIAUTE", erro.value.extras["detalhes"]
    return [d["regra"] for d in erro.value.extras["detalhes"]]


# ------------------------------------------------------------------------------------------ pedido


class TestPedido:
    def test_substituicao_por_chave_e_ajuste_passam(self) -> None:
        assert _conferir(_substituicao()).vNF == 10000
        assert _conferir(_ajuste()).vNF == 10000

    def test_substituicao_de_nf_em_papel_passa(self) -> None:
        documento = _substituicao(
            chNFCom=None,
            gNF={
                "CNPJ": c.emitente()["CNPJ"],
                "mod": "21",
                "serie": "001",
                "nNF": "123",
                "CompetEmis": "202201",
                "hash115": "A" * 32,
            },
        )
        del documento["gSub"]["chNFCom"]
        assert _conferir(documento).vNF == 10000

    def test_g43_substituicao_exige_o_grupo(self) -> None:
        documento = _substituicao()
        del documento["gSub"]
        assert _regras(documento) == ["G43 (rejeição 411)"]

    @pytest.mark.parametrize("fin", ["0", "4"])
    def test_g44_outra_finalidade_nao_leva_o_grupo(self, fin: str) -> None:
        documento = _ajuste() if fin == "4" else c.documento()
        documento["ide"]["finNFCom"] = fin
        documento["gSub"] = {"chNFCom": CHAVE_ORIGINAL, "motSub": "01"}
        assert "G44 (rejeição 412)" in _regras(documento)

    def test_g46_nf_em_papel_de_outro_cnpj(self) -> None:
        documento = _substituicao()
        del documento["gSub"]["chNFCom"]
        documento["gSub"]["gNF"] = {
            "CNPJ": OUTRO_CNPJ,
            "mod": "22",
            "serie": "001",
            "nNF": "9",
            "CompetEmis": "202201",
        }
        assert _regras(documento) == ["G46 (rejeição 496)"]

    @pytest.mark.parametrize(
        ("variacao", "motivo"),
        [
            ({"cnpj": "00000000000000"}, "CNPJ zerado ou inválido"),
            ({"cnpj": "11222333000182"}, "CNPJ zerado ou inválido"),
            ({"aamm": "2011"}, "ano anterior a 2021 ou posterior ao atual"),
            ({"aamm": "2701"}, "ano anterior a 2021 ou posterior ao atual"),
            ({"aamm": "2613"}, "mês inválido"),
            ({"mod": "55"}, "modelo diferente de 62"),
            ({"numero": "000000000"}, "número zerado"),
            ({"tp_emis": "5"}, "tipo de emissão inválido"),
            ({"uf": "99"}, "UF inválida"),
            ({"dv": "0"}, "dígito verificador inválido"),
        ],
        ids=lambda v: str(v),
    )
    def test_g47_e_g59_motivo_da_chave_invalida(self, variacao: dict, motivo: str) -> None:
        # O DV só é recalculado quando o caso não é o do próprio DV.
        chave = _chave(**variacao)
        if "dv" not in variacao and calcular_dv(chave[:43]) != chave[43]:
            pytest.fail("chave de teste com DV errado por engano")
        if variacao.get("dv") == "0" and chave[43] == calcular_dv(chave[:43]):
            chave = chave[:43] + str((int(chave[43]) + 1) % 10)
        esperado = f"[Motivo: {motivo}]"

        substituicao = _regras(_substituicao(chNFCom=chave))
        assert substituicao == [f"G47 (rejeição 414) {esperado}"]
        ajuste = _ajuste()
        ajuste["det"][0]["chNFComAnt"] = chave
        assert _regras(ajuste) == [f"G59 (rejeição 242) {esperado}"]

    def test_g53_e_g64_cnpj_da_chave_diferente_do_emitente(self) -> None:
        chave = _chave(cnpj=OUTRO_CNPJ)
        assert _regras(_substituicao(chNFCom=chave))[0].startswith("G53 (rejeição 221)")
        ajuste = _ajuste()
        ajuste["det"][0]["chNFComAnt"] = chave
        assert _regras(ajuste)[0].startswith("G64 (rejeição 255)")

    def test_g45_so_recusa_o_mes_que_termina_antes_dos_5_anos(self) -> None:
        # 15/12/2026 - 5 anos = 15/12/2021: novembro/2021 termina antes (recusa); dezembro/2021 ainda tem dias dentro.
        assert "G45" in _regras(_substituicao(chNFCom=_chave(aamm="2111")))[0]
        assert _conferir(_substituicao(chNFCom=_chave(aamm="2112"))).vNF == 10000
        papel = {"CNPJ": c.emitente()["CNPJ"], "mod": "21", "serie": "001", "nNF": "1"}
        recente = _substituicao()
        del recente["gSub"]["chNFCom"]
        recente["gSub"]["gNF"] = {**papel, "CompetEmis": "202112"}
        assert _conferir(recente).vNF == 10000
        antiga = copy.deepcopy(recente)
        antiga["gSub"]["gNF"]["CompetEmis"] = "202111"
        assert _regras(antiga)[0].startswith("G45 (rejeição 413)")

    def test_g45_em_29_de_fevereiro(self) -> None:
        # Hoje em 29/02/2028: o limite é 28/02/2023 (5 anos antes não existe 29/02).
        momento = datetime(2028, 2, 29, 13, 0, tzinfo=UTC)
        with pytest.raises(ErroDeCliente):
            _conferir(_substituicao(chNFCom=_chave(aamm="2301")), momento=momento)
        assert _conferir(_substituicao(chNFCom=_chave(aamm="2302")), momento=momento).vNF == 10000

    def test_dezembro_fecha_o_ano_no_calculo_do_fim_do_mes(self) -> None:
        # CompetEmis 202112 em 01/01/2027: o limite é 01/01/2022 e dezembro/2021 termina antes (recusa).
        documento = _substituicao(chNFCom=_chave(aamm="2112"))
        assert "G45" in _regras_em(documento, datetime(2027, 1, 1, 13, 0, tzinfo=UTC))[0]

    def test_g58_ajuste_exige_chave_e_item_em_todos_os_itens(self) -> None:
        sem_item = _ajuste()
        del sem_item["det"][0]["nItemAnt"]
        sem_chave = _ajuste()
        del sem_chave["det"][0]["chNFComAnt"]
        assert _regras(sem_item) == ["G58 (rejeição 238)"]
        assert _regras(sem_chave) == ["G58 (rejeição 238)"]

    def test_g80_ajuste_nao_leva_fatura_e_g78_nao_se_aplica_a_ele(self) -> None:
        com_fatura = _ajuste(gFat=c.documento()["gFat"])
        assert _regras(com_fatura) == ["G80 (rejeição 273)"]
        # A NFCom normal sem fatura continua recusada pela G78.
        normal = c.documento()
        del normal["gFat"]
        assert _regras(normal) == ["G78 (rejeição 270)"]

    def test_g65_ajuste_so_com_faturamento_normal_do_xsd(self) -> None:
        """G65 diz `tpFat=1` para o faturamento normal, mas no XSD o normal é 0 (1 é centralizado): vale o XSD. Os
        demais tipos de faturamento ainda são recusados por capacidade (409), então o ajuste só sai com tpFat 0."""
        documento = _ajuste()
        documento["ide"]["tpFat"] = "1"
        with pytest.raises(ErroDeCliente) as erro:
            _conferir(documento)
        assert erro.value.codigo == "CAPACIDADE_INDISPONIVEL"

    def test_regras_do_autorizador_nao_sao_conferidas_aqui(self) -> None:
        """Chave bem formada de NFCom que não existe, cancelada, de outro destinatário ou de outro tipo: o motor
        não a conhece (G48 a G52, G54, G55, G60 a G63, G66); quem decide é o autorizador."""
        assert _conferir(_substituicao(chNFCom=_chave(numero="000000099"))).vNF == 10000

    @pytest.mark.parametrize(
        "documento",
        [
            {"gSub": {"chNFCom": CHAVE_ORIGINAL, "gNF": {}, "motSub": "01"}},
            {"gSub": {"motSub": "01"}},
            {"gSub": {"chNFCom": CHAVE_ORIGINAL, "motSub": "07"}},
            {"gSub": {"chNFCom": CHAVE_ORIGINAL[:-1], "motSub": "01"}},
            {"ide": {"finNFCom": "1"}},
        ],
        ids=["chave-e-gnf", "sem-origem", "motivo-07", "chave-curta", "finalidade-1"],
    )
    def test_esquema_recusa_o_que_o_xsd_recusa(self, documento: dict) -> None:
        base = _substituicao()
        for campo, valor in documento.items():
            if isinstance(valor, dict) and isinstance(base.get(campo), dict):
                base[campo] = {**base[campo], **valor} if campo == "ide" else valor
            else:
                base[campo] = valor
        with pytest.raises(ValidationError):
            DocumentoNFComIn.model_validate(base)

    @pytest.mark.parametrize(
        "papel",
        [
            {"mod": "23"},
            {"serie": "01"},
            {"nNF": "1234567890"},
            {"CompetEmis": "202113"},
            {"hash115": "curto"},
            {"CNPJ": "123"},
        ],
    )
    def test_esquema_da_nf_em_papel(self, papel: dict) -> None:
        base = {
            "CNPJ": c.emitente()["CNPJ"],
            "mod": "21",
            "serie": "001",
            "nNF": "1",
            "CompetEmis": "202112",
        }
        documento = _substituicao()
        del documento["gSub"]["chNFCom"]
        documento["gSub"]["gNF"] = {**base, **papel}
        with pytest.raises(ValidationError):
            DocumentoNFComIn.model_validate(documento)


def _regras_em(documento: dict[str, Any], momento: datetime) -> list[str]:
    with pytest.raises(ErroDeCliente) as erro:
        _conferir(documento, momento=momento)
    return [d["regra"] for d in erro.value.extras["detalhes"]]


# --------------------------------------------------------------------------------------- rotas


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    return dados


def _autoriza(transporte_falso, enviados: list[bytes] | None = None) -> None:
    async def responder(*, url, corpo, timeout_s):
        if enviados is not None:
            enviados.append(corpo)
        if b"eventoNFCom" in corpo:
            return c.ret_evento(CHAVE_DA_NOTA[0])
        if b"consSitNFCom" in corpo:
            return c.ret_cons_sit(CHAVE_DA_NOTA[0])
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = responder


CHAVE_DA_NOTA: list[str] = [""]


async def _emitir_v1(cliente, tenant, documento: dict[str, Any]):
    return await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": documento},
        headers=com_chave(tenant["cabecalho"]),
    )


async def _xml_gravado() -> etree._Element:
    async with obter_sessionmaker()() as sessao:
        documento = (await sessao.scalars(select(FiscalDocument))).one()
    return etree.fromstring(documento.xml_assinado.encode())


class TestV1:
    async def test_substituicao_por_chave_sai_no_xsd_com_o_grupo_na_ordem(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autoriza(transporte_falso)
        emitida = await _emitir_v1(cliente, tenant, _substituicao())

        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["autorizado"] is True
        raiz = await _xml_gravado()
        xsd.validar(etree.tostring(raiz), "nfcom_v1.00.xsd")
        inf = raiz.find(f"{NS}infNFCom")
        assert [etree.QName(filho).localname for filho in inf][3:6] == [
            "assinante",
            "gSub",
            "det",
        ]
        assert inf.findtext(f"{NS}ide/{NS}finNFCom") == "3"
        assert inf.findtext(f"{NS}gSub/{NS}chNFCom") == CHAVE_ORIGINAL
        assert inf.findtext(f"{NS}gSub/{NS}motSub") == "01"

    async def test_substituicao_de_nf_em_papel_com_hash(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autoriza(transporte_falso)
        documento = _substituicao()
        del documento["gSub"]["chNFCom"]
        documento["gSub"]["gNF"] = {
            "CNPJ": c.emitente()["CNPJ"],
            "mod": "22",
            "serie": "A01",
            "nNF": "55",
            "CompetEmis": "202201",
            "hash115": "B" * 32,
        }
        documento["gSub"]["motSub"] = "06"

        emitida = await _emitir_v1(cliente, tenant, documento)

        assert emitida.status_code == 200, emitida.text
        grupo = (await _xml_gravado()).find(f".//{NS}gSub")
        assert [etree.QName(filho).localname for filho in grupo] == ["gNF", "motSub"]
        assert [etree.QName(filho).localname for filho in grupo[0]] == [
            "CNPJ",
            "mod",
            "serie",
            "nNF",
            "CompetEmis",
            "hash115",
        ]
        assert grupo.findtext(f"{NS}motSub") == "06"

    async def test_ajuste_leva_a_referencia_em_cada_item_e_nenhuma_fatura(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autoriza(transporte_falso)
        documento = _ajuste()
        segundo = copy.deepcopy(documento["det"][0])
        segundo["nItemAnt"] = "2"
        documento["det"].append(segundo)
        documento["total"].update({"vProd_cents": 20000, "vNF_cents": 20000})
        documento["total"]["ICMSTot"].update({"vBC_cents": 20000, "vICMS_cents": 3600})
        documento["total"].update({"vCOFINS_cents": 600, "vPIS_cents": 130})

        emitida = await _emitir_v1(cliente, tenant, documento)

        assert emitida.status_code == 200, emitida.text
        raiz = await _xml_gravado()
        itens = raiz.findall(f".//{NS}det")
        assert [(d.get("chNFComAnt"), d.get("nItemAnt")) for d in itens] == [
            (CHAVE_ORIGINAL, "1"),
            (CHAVE_ORIGINAL, "2"),
        ]
        assert raiz.find(f".//{NS}gFat") is None

    async def test_pedido_que_quebra_a_regra_e_422_sem_consumir_numero(
        self, cliente, tenant, transporte_falso
    ) -> None:
        enviados: list[bytes] = []
        _autoriza(transporte_falso, enviados)
        documento = _substituicao()
        del documento["gSub"]

        recusada = await _emitir_v1(cliente, tenant, documento)

        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "REGRA_LEIAUTE"
        assert "G43" in recusada.text
        assert enviados == []

    async def test_cancelar_nfcom_de_substituicao_e_recusado_sem_ir_a_rede_l07(
        self, cliente, tenant, transporte_falso
    ) -> None:
        enviados: list[bytes] = []
        _autoriza(transporte_falso, enviados)
        chave = (await _emitir_v1(cliente, tenant, _substituicao())).json()["chave"]
        CHAVE_DA_NOTA[0] = chave
        enviados.clear()

        recusado = await cliente.post(
            f"/v1/nfcom/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )

        assert recusado.status_code == 409, recusado.text
        assert recusado.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
        assert "L07" in recusado.json()["detail"]
        assert enviados == []
        async with obter_sessionmaker()() as sessao:
            assert (await sessao.scalars(select(NfeEvento))).all() == []
            assert (await sessao.scalars(select(FiscalDocument))).one().cancelado_em is None

    async def test_ajuste_pode_ser_cancelado(self, cliente, tenant, transporte_falso) -> None:
        _autoriza(transporte_falso)
        chave = (await _emitir_v1(cliente, tenant, _ajuste())).json()["chave"]
        CHAVE_DA_NOTA[0] = chave

        cancelada = await cliente.post(
            f"/v1/nfcom/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=tenant["cabecalho"],
        )

        assert cancelada.status_code == 200, cancelada.text
        assert cancelada.json()["comprovado"] is True

    async def test_rejeicao_queda_e_repeticao_pela_consulta(
        self, cliente, tenant, transporte_falso
    ) -> None:
        async def rejeita(*, url, corpo, timeout_s):
            return c.ret_nfcom(c.chave_do_envio(corpo), cstat="280", com_protocolo=False)

        transporte_falso["impl"] = rejeita
        rejeitada = await _emitir_v1(cliente, tenant, _substituicao())
        assert rejeitada.status_code == 200, rejeitada.text
        assert (rejeitada.json()["autorizado"], rejeitada.json()["cstat"]) == (False, "280")

        async def cai(*, url, corpo, timeout_s):
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        sem_resposta = await _emitir_v1(cliente, tenant, _substituicao())
        assert sem_resposta.status_code == 504, sem_resposta.text
        async with obter_sessionmaker()() as sessao:
            ultima = (
                await sessao.scalars(select(FiscalDocument).order_by(FiscalDocument.created_at))
            ).all()[-1]
        chave = ultima.chave
        assert chave is not None
        CHAVE_DA_NOTA[0] = chave
        _autoriza(transporte_falso)

        consultada = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])

        assert consultada.json()["autorizado"] is True
        repetida = await cliente.post(f"/v1/nfcom/{chave}/consultar", headers=tenant["cabecalho"])
        assert repetida.json()["protocolo"] == c.PROTOCOLO

    async def test_danfecom_traz_a_referencia(self, cliente, tenant, transporte_falso) -> None:
        _autoriza(transporte_falso)
        chave = (await _emitir_v1(cliente, tenant, _substituicao(motSub="03"))).json()["chave"]

        pdf = await cliente.get(f"/v1/nfcom/{chave}/danfecom", headers=tenant["cabecalho"])

        assert pdf.status_code == 200, pdf.text
        texto = colapsar(texto_normalizado(pdf.content))
        assert "REFERÊNCIA A OUTRO DOCUMENTO" in texto
        assert "NFCOM SUBSTITUÍDA" in texto
        assert " ".join(CHAVE_ORIGINAL[i : i + 4] for i in range(0, 44, 4)) in texto
        assert "03 - Decisão Judicial" in texto

    async def test_outro_tenant_nao_ve_a_nota(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autoriza(transporte_falso)
        chave = (await _emitir_v1(cliente, tenant, _substituicao())).json()["chave"]
        outro = await c.tenant_nfcom(cliente, sessao_db)

        visto = await cliente.get(f"/v1/nfcom/{chave}", headers=outro["cabecalho"])
        cancelada = await cliente.post(
            f"/v1/nfcom/{chave}/cancelar",
            json={"justificativa": JUSTIFICATIVA},
            headers=outro["cabecalho"],
        )

        assert visto.status_code == 404 and cancelada.status_code == 404


def _danfe_do_xml(documento: dict[str, Any]) -> tuple[bytes, Any]:
    from app.danfe.nfcom import extrair_danfecom
    from app.nfcom import gerador

    emit = EmitenteNFComIn.model_validate(c.emitente())
    doc = DocumentoNFComIn.model_validate(documento)
    totais = conferir(emit, doc, dh_emissao=EM_2026, ambiente="homologacao")
    identificacao = gerador.Identificacao(
        serie=1, numero=5, cnf="1234567", ambiente="2", dh_emissao=EM_2026
    )
    _, nfcom = gerador.gerar(emit, doc, identificacao, totais, cuf="43")
    xml = etree.tostring(nfcom)
    return xml, extrair_danfecom(xml)


class TestDanfeCom:
    def test_nf_em_papel_ajuste_e_motivo_desconhecido(self) -> None:
        documento = _substituicao()
        del documento["gSub"]["chNFCom"]
        documento["gSub"]["gNF"] = {
            "CNPJ": c.emitente()["CNPJ"],
            "mod": "21",
            "serie": "001",
            "nNF": "77",
            "CompetEmis": "202201",
        }
        _, dados = _danfe_do_xml(documento)
        assert dados.referencias[0][0] == "NF EM PAPEL SUBSTITUÍDA"
        assert "modelo 21 série 001 nº 77 competência 202201" in dados.referencias[0][1]
        assert dados.referencias[1] == ("MOTIVO DA SUBSTITUIÇÃO", "01 - Erro de Preço")

        xml, dados = _danfe_do_xml(_ajuste())
        assert dados.referencias == [
            (
                "ITEM 1 - NFCOM ANTERIOR",
                " ".join(CHAVE_ORIGINAL[i : i + 4] for i in range(0, 44, 4)) + " item 1",
            )
        ]
        texto = colapsar(texto_normalizado(gerar("nfcom", xml, formato="danfecom")))
        assert "ITEM 1 - NFCOM ANTERIOR" in texto

        sem_item = xml.replace(b' nItemAnt="1"', b"")
        assert _danfe_do_xml_referencias(sem_item)[0][1].endswith("item -")
        outro_motivo = _danfe_do_xml_referencias(
            etree.tostring(
                _trocar(
                    _danfe_do_xml(_substituicao())[0], "<motSub>01</motSub>", "<motSub>99</motSub>"
                )
            )
        )
        assert outro_motivo[-1] == ("MOTIVO DA SUBSTITUIÇÃO", "99 - 99")

    def test_nota_normal_nao_tem_o_quadro(self) -> None:
        xml, dados = _danfe_do_xml(c.documento())
        assert dados.referencias == []
        assert "REFERÊNCIA A OUTRO DOCUMENTO" not in texto_normalizado(
            gerar("nfcom", xml, formato="danfecom")
        )


def _trocar(xml: bytes, antigo: str, novo: str) -> etree._Element:
    texto = xml.decode().replace(antigo, novo)
    assert texto != xml.decode()
    return etree.fromstring(texto.encode())


def _danfe_do_xml_referencias(xml: bytes) -> list[tuple[str, str]]:
    from app.danfe.nfcom import extrair_danfecom

    return extrair_danfecom(xml).referencias


# ---------------------------------------------------------------------------------------- v2


def _corpo_v2(documento: dict[str, Any], **extra: Any) -> dict[str, Any]:
    corpo = pedido_v2(ambiente="homologacao", **extra)
    corpo["documento"] = documento
    return corpo


class TestV2:
    async def test_substituicao_idempotencia_e_conflito(
        self, cliente, tenant, transporte_falso
    ) -> None:
        enviados: list[bytes] = []
        _autoriza(transporte_falso, enviados)
        corpo = _corpo_v2(_substituicao())

        primeira = await emitir_v2(cliente, tenant, corpo)
        assert primeira.status_code == 201, primeira.text
        assert primeira.json()["estado"] == "autorizado"
        envios = len(enviados)

        repetida = await emitir_v2(cliente, tenant, corpo)
        assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
        assert repetida.json()["chave"] == primeira.json()["chave"]
        assert len(enviados) == envios, "repetição não retransmite"

        outro_corpo = copy.deepcopy(corpo)
        outro_corpo["documento"]["gSub"]["motSub"] = "02"
        conflito = await emitir_v2(cliente, tenant, outro_corpo)
        assert conflito.status_code == 409, conflito.text
        assert conflito.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    async def test_regra_do_anexo_e_422_e_o_ajuste_sai(
        self, cliente, tenant, transporte_falso
    ) -> None:
        _autoriza(transporte_falso)
        sem_grupo = _substituicao()
        del sem_grupo["gSub"]
        recusada = await emitir_v2(cliente, tenant, _corpo_v2(sem_grupo))
        assert recusada.status_code == 422 and "G43" in recusada.text

        ajuste = await emitir_v2(cliente, tenant, _corpo_v2(_ajuste()))
        assert ajuste.status_code == 201, ajuste.text
        assert ajuste.json()["estado"] == "autorizado"

    async def test_simulacao_autoriza_substituicao(self, cliente, tenant) -> None:
        corpo = pedido_v2()
        corpo["documento"] = _substituicao()
        resposta = await emitir_v2(cliente, tenant, corpo)
        assert resposta.json()["estado"] == "autorizado", resposta.text

    async def test_cancelamento_da_substituicao_e_409_e_nao_deixa_evento_incerto(
        self, cliente, tenant, transporte_falso
    ) -> None:
        enviados: list[bytes] = []
        _autoriza(transporte_falso, enviados)
        corpo = _corpo_v2(_substituicao())
        emitida = await emitir_v2(cliente, tenant, corpo)
        CHAVE_DA_NOTA[0] = emitida.json()["chave"]
        enviados.clear()
        rota = f"/v2/nfcom/documentos/{corpo['referencia']}/eventos"
        pedido_evento = {
            "tipo": "cancelamento",
            "idempotencia": "a" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        }

        recusado = await cliente.post(rota, json=pedido_evento, headers=tenant["cabecalho"])
        repetido = await cliente.post(rota, json=pedido_evento, headers=tenant["cabecalho"])

        for resposta in (recusado, repetido):
            assert resposta.status_code == 409, resposta.text
            assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
            assert "L07" in resposta.json()["detail"]
        assert enviados == []
        async with obter_sessionmaker()() as sessao:
            assert (await sessao.scalars(select(EventoV2))).all() == []
        linha = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}", headers=tenant["cabecalho"]
        )
        assert linha.json()["estado"] == "autorizado"

    async def test_outro_tenant_nao_ve_a_substituicao(
        self, cliente, tenant, transporte_falso, sessao_db
    ) -> None:
        _autoriza(transporte_falso)
        corpo = _corpo_v2(_substituicao())
        await emitir_v2(cliente, tenant, corpo)
        outro = await c.tenant_nfcom(cliente, sessao_db)

        visto = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}", headers=outro["cabecalho"]
        )
        pdf = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}/pdf", headers=outro["cabecalho"]
        )

        assert visto.status_code == 404 and pdf.status_code == 404

    async def test_pdf_v2_traz_a_referencia(self, cliente, tenant, transporte_falso) -> None:
        _autoriza(transporte_falso)
        corpo = _corpo_v2(_ajuste())
        await emitir_v2(cliente, tenant, corpo)

        pdf = await cliente.get(
            f"/v2/nfcom/documentos/{corpo['referencia']}/pdf", headers=tenant["cabecalho"]
        )

        assert pdf.status_code == 200, pdf.text
        assert "ITEM 1 - NFCOM ANTERIOR" in colapsar(texto_normalizado(pdf.content))
