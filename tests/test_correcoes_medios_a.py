"""Regressões de revisão em regras e mensagens de vários documentos: cada teste reprova o defeito que o originou.

O que cabe numa família maior está no arquivo dela: corpos de entrada (`test_entrada_inventario.py`), chave do circuito
(`test_circuito_consulta_status.py`) e trava das consultas (`test_consulta_producao.py`).
"""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from app.api.v2 import documentos as v2_documentos
from app.api.v2 import nf3e as v2_nf3e
from app.api.v2 import transportes as v2_transportes
from app.bpe import ErroBPe, autorizacao, evento
from app.bpe import xsd as bpe_xsd
from app.bpe.variante import COMUM, TA, TM
from app.contingencia import desfecho, nfce_epec
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.erro_seguro import falha_do_xsd
from app.cte import autorizacao as cte_autorizacao
from app.danfe.nfe import extrair_nfe, gerar_danfe_simplificado
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.ops import WebhookDelivery
from app.db.session import obter_sessionmaker
from app.dfe_servicos import leiaute as leiaute_dfe
from app.dfe_servicos import v2 as v2_dfe
from app.nf3e import consulta as consulta_nf3e
from app.nf3e.servico import em_contingencia
from app.nfe import qrcode_uf, reconciliacao
from app.nfe import validacao as nfe_validacao
from app.nfe.base import digito_verificador
from app.nfe.reforma import TributoReforma
from app.rtc.nfe import ContextoNfe
from lxml import etree
from sqlalchemy import select, update

from tests import bpe_comum, nf3e_comum
from tests.apoio_origem import ORIGEM
from tests.construir import nfe
from tests.test_nfce_consulta import (
    CHAVE_NFCE,
    TransporteResposta,
    documento_nfce,
    resposta_situacao,
)

HOJE = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


# ------------------------------------------------------------------------------- NF3e: consulta da situação


@pytest.mark.parametrize(
    ("conteudo", "ilegiveis"),
    [
        ('<procEventoNF3e xmlns="urn:outra" versao="1.00"/>', 1),
        ("<qualquer/>", 1),
        ('<procEventoNF3e versao="1.00"/>', 1),
        ("<!-- só comentário --><qualquer/>", 1),
    ],
)
def test_nf3e_evento_listado_que_nao_se_le_nao_e_ausente(conteudo, ilegiveis) -> None:
    """M590: outro namespace dentro do invólucro não contava, e a reconsulta liberava o reenvio do evento."""
    chave = "4326121122233300018166001000000001101234567" + "0"
    retorno = nf3e_comum.ret_cons_sit(
        chave, eventos=f'<procEventoNF3e versao="1.00">{conteudo}</procEventoNF3e>', soap=False
    )
    situacao = consulta_nf3e.interpretar(etree.fromstring(retorno))
    assert (situacao.ilegiveis, situacao.eventos) == (ilegiveis, ())
    assert situacao.pode_listar("110111", 1) is True


def test_nf3e_sem_evento_listado_e_ausente() -> None:
    retorno = nf3e_comum.ret_cons_sit("4" * 44, com_protocolo=False, soap=False)
    assert consulta_nf3e.interpretar(etree.fromstring(retorno)).pode_listar("110111", 1) is False


@pytest.mark.parametrize(
    ("codigo", "tp_emis", "esperado"),
    [
        (None, "2", True),
        ("217", "2", True),
        ("228", "2", False),
        ("SEM_CONF", "2", False),
        ("217", "1", False),
    ],
)
def test_nf3e_offline_que_nao_consta_continua_em_contingencia(codigo, tp_emis, esperado) -> None:
    """M467: a consulta antes da transmissão grava 217, e a nota passava a `nao_autorizado`."""
    documento = FiscalDocument(chave="4" * 34 + tp_emis + "4" * 9, codigo_status=codigo)
    assert em_contingencia(documento) is esperado


# ------------------------------------------------------------------------------- CT-e e MDF-e: reconsulta do evento


def _ret_com(proc: str) -> etree._Element:
    return etree.fromstring(
        f'<retConsSitCTe xmlns="http://www.portalfiscal.inf.br/cte">{proc}</retConsSitCTe>'
    )


def _proc_cte(tipo: str, sequencia: str) -> str:
    return (
        '<procEventoCTe versao="4.00"><eventoCTe><infEvento>'
        f"<tpEvento>{tipo}</tpEvento><nSeqEvento>{sequencia}</nSeqEvento>"
        "</infEvento></eventoCTe></procEventoCTe>"
    )


@pytest.mark.parametrize(
    ("listado", "esperado"),
    [
        ("", False),
        (_proc_cte("110111", "1"), True),
        (_proc_cte("110111", "001"), True),
        (_proc_cte("110110", "1"), False),
        (_proc_cte("110111", "2"), False),
        (f"<procEventoCTe>{_proc_cte('110111', '1')}</procEventoCTe>", True),
        (f"<procEventoCTe>{_proc_cte('110110', '1')}</procEventoCTe>", False),
        ("<procEventoCTe><qualquer/></procEventoCTe>", True),
        (_proc_cte("110111", ""), True),
        (_proc_cte("", "1"), True),
    ],
)
def test_transporte_evento_listado_sem_prova_nao_e_ausente(listado, esperado) -> None:
    """Irmão do M590: o `procEventoCTe` que não prova liberava a mesma `idempotencia` para novo envio."""
    doc = SimpleNamespace(leiaute=v2_transportes._CTE)
    gravado = SimpleNamespace(tipo_evento="110111", sequencia=1)
    assert v2_transportes._pode_listar(doc, _ret_com(listado), gravado) is esperado


# ------------------------------------------------------------------------------- EPEC da NFC-e


async def _linha_de_epec(sessao_db, tenant_id, **campos) -> None:
    chave = "3526121122233300018165001000000001400000001" + "0"
    documento = FiscalDocument(
        tenant_id=tenant_id, chave=chave, numero="1", serie="1", tipo_documento="nfce"
    )
    sessao_db.add(documento)
    await sessao_db.flush()
    sessao_db.add(
        DocumentoContingencia(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            modelo="65",
            chave=chave,
            tp_emis="4",
            uf="SP",
            ambiente="2",
            autorizador="SP",
            emitido_em=HOJE - timedelta(days=3),
            prazo_transmissao=HOJE - timedelta(days=1),
            **campos,
        )
    )
    await sessao_db.commit()


@pytest.mark.parametrize(
    ("campos", "bloqueia"),
    [
        ({"epec_cstat": "485"}, True),
        ({"epec_cstat": "136", "epec_protocolo": "1" * 15}, True),
        ({"epec_cstat": "136"}, False),
        ({}, False),
        ({"epec_cstat": "485", "status": "autorizada"}, False),
    ],
)
async def test_epec_que_a_sefaz_diz_ter_sem_protocolo_tambem_bloqueia(
    sessao_db, tenant_id, campos, bloqueia
) -> None:
    """M143: o 485 deixa a linha sem protocolo, e o pedido novo gastava número antes da rejeição 142."""
    await _linha_de_epec(sessao_db, tenant_id, **campos)
    conferir = nfce_epec.exigir_sem_epec_vencido(
        sessao_db, tenant_id=tenant_id, cnpj="11222333000181", agora=HOJE
    )
    if not bloqueia:
        await conferir
        return
    with pytest.raises(ErroDeCliente) as recusa:
        await conferir
    assert recusa.value.codigo is CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO


# ------------------------------------------------------------------------------- QR Code da NFC-e


@pytest.mark.parametrize("uf", ["GO", "SP", "AM", "MA"])
@pytest.mark.parametrize("url", ["https://[::1", "https://host]"])
def test_url_de_qrcode_malformada_e_recusa(uf, url) -> None:
    """M420: o `ValueError` do `urlsplit` virava 500."""
    with pytest.raises(qrcode_uf.QrCodeRecusado):
        qrcode_uf.resolver(
            uf=uf,
            tp_amb="1",
            versao="3",
            url_qrcode=url,
            url_consulta=None,
            tp_emis="1",
            pessoa_fisica=False,
            hoje=date(2026, 12, 15),
        )


@pytest.mark.parametrize("uf", list(qrcode_uf.registry()))
def test_url_de_qrcode_malformada_e_recusa_em_toda_uf(uf) -> None:
    for tp_amb in ("1", "2"):
        with pytest.raises(qrcode_uf.QrCodeRecusado):
            qrcode_uf._url_qrcode(qrcode_uf.regra(uf), tp_amb, "https://[::1", date(2026, 12, 15))


# ------------------------------------------------------------------------------- documento cancelado


async def test_reconciliar_documento_cancelado_nao_repete_o_motivo_da_autorizacao(
    sessao_db, tenant_id
) -> None:
    """M184: o retorno antecipado dizia "autorizado" ao lado de `cancelada`."""
    documento_id = (await documento_nfce(sessao_db, tenant_id)).id

    class CanceladoDuranteAConsulta(TransporteResposta):
        async def enviar(self, **campos: object) -> bytes:
            async with obter_sessionmaker()() as outra:
                await outra.execute(
                    update(FiscalDocument)
                    .where(FiscalDocument.id == documento_id)
                    .values(
                        xml_autorizado="<nfeProc/>",
                        protocolo="1" * 15,
                        codigo_status="100",
                        mensagem_status="Autorizado o uso",
                        cancelado_em=HOJE,
                    )
                )
                await outra.commit()
            return await super().enviar(**campos)

    resultado = await reconciliacao.reconciliar(
        sessao_db,
        tenant_id=tenant_id,
        chave=CHAVE_NFCE,
        transporte=CanceladoDuranteAConsulta(resposta_situacao(cstat="100")),
        url="https://homologacao.sefaz.invalida/nfce/consulta",
        modelo_esperado="65",
        ambiente="2",
        origem=ORIGEM,
    )

    assert (resultado.cancelada, resultado.autorizada) == (True, False)
    assert resultado.motivo == "documento cancelado"


# ------------------------------------------------------------------------------- DANFE da NF-e


@pytest.mark.parametrize(
    ("trocar", "rotulo", "valor"),
    [
        (None, "CNPJ", "11.222.333/0001-81"),
        (("11222333000181", "11144477735"), "CPF", "111.444.777-35"),
    ],
)
def test_danfe_rotula_o_documento_do_emitente(trocar, rotulo, valor) -> None:
    """M191: o emitente produtor rural saía com o CPF rotulado como CNPJ."""
    from io import BytesIO

    from pypdf import PdfReader

    xml = nfe()
    if trocar:
        antigo, novo = trocar
        assert f"<emit><CNPJ>{antigo}</CNPJ>".encode() in xml
        xml = xml.replace(
            f"<emit><CNPJ>{antigo}</CNPJ>".encode(), f"<emit><CPF>{novo}</CPF>".encode()
        )
    dados = extrair_nfe(xml)
    assert (dados.emitente_rotulo, dados.emitente_cnpj) == (rotulo, valor)
    texto = "\n".join(
        p.extract_text() for p in PdfReader(BytesIO(gerar_danfe_simplificado(dados))).pages
    )
    linhas = texto.splitlines()
    antes = linhas[linhas.index(valor) - 1] if valor in linhas else texto.split(valor)[0]
    assert antes.rstrip().endswith(rotulo)


# ------------------------------------------------------------------------------- IBS/CBS


def _chave_de(aamm: str) -> str:
    return f"52{aamm}" + "1" * 38


@pytest.mark.parametrize(
    ("fin_nfe", "chaves", "esperado"),
    [
        ("2", (_chave_de("2612"),), True),
        ("4", (_chave_de("2612"),), True),
        ("4", (_chave_de("2701"),), False),
        ("2", (_chave_de("2701"), _chave_de("2611")), True),
        ("2", (), False),
        ("1", (_chave_de("2612"),), False),
    ],
)
def test_excecao_monofasica_pede_nota_anterior_a_2027(fin_nfe, chaves, esperado) -> None:
    """M538: a exceção da UB95a-20 e da UB100-10 valia para qualquer complementar ou devolução."""
    contexto = ContextoNfe(
        modelo="55",
        crt="3",
        fin_nfe=fin_nfe,
        emissao=date(2027, 3, 1),
        homologacao=False,
        cmun_emit="5208707",
        cmun_dest="5208707",
        chaves_referenciadas=chaves,
    )
    assert contexto.de_nota_anterior_a_2027 is esperado


@pytest.mark.parametrize("referencia", ["refNFe", "refNFeSig"])
def test_pedido_leva_a_chave_referenciada_a_excecao_monofasica(referencia) -> None:
    from app.contrato_v2.pedido import PedidoV2In, converter

    from tests import nfe_conteudo_comum as conteudo

    def pedido(chave: str) -> PedidoV2In:
        corpo = conteudo.monofasico()
        corpo.update(finNFe="2", dhEmi="2027-03-01T10:00:00-03:00", NFref=[{referencia: chave}])
        return PedidoV2In.model_validate(corpo)

    de_2026 = conteudo.chave(conteudo.EMITENTE["cnpj"], 6)
    base = de_2026[:2] + "2701" + de_2026[6:43]
    de_2027 = base + digito_verificador(base)
    converter(pedido(de_2026), modelo_codigo="55")
    with pytest.raises(ErroDeCliente) as recusa:
        converter(pedido(de_2027), modelo_codigo="55")
    detalhes = str(recusa.value.extras["detalhes"])
    assert "UB95a-20" in detalhes and "UB100-10" in detalhes


@pytest.mark.parametrize(
    ("base", "aliquota", "valor"),
    [
        ("1.00", "0.5", "0.00"),
        ("3.00", "0.5", "0.02"),
        ("5.00", "0.5", "0.02"),
        ("100.00", "0.9", "0.90"),
    ],
)
def test_ibs_cbs_do_item_arredonda_o_empate_para_o_par(base, aliquota, valor) -> None:
    """M543: o motor subia o meio centavo que o contrato v2 confere para o par (ABNT NBR 5891)."""
    item = TributoReforma(
        cst="000",
        c_class_trib="000001",
        base=Decimal(base),
        p_ibs_uf=Decimal(aliquota),
        p_ibs_mun=Decimal(aliquota),
        p_cbs=Decimal(aliquota),
    )
    assert item.valor_cbs == item.valor_ibs_uf == item.valor_ibs_mun == Decimal(valor)
    assert item.valor_ibs == 2 * Decimal(valor)


# ------------------------------------------------------------------------------- BP-e


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [(0, "0"), ("0", "0"), (1, "1"), (999, "999")],
)
def test_poltrona_zero_vale_como_numero_e_como_texto(valor, esperado) -> None:
    """M092: `0 or ""` descartava a poltrona 0."""
    campos = evento.POR_TIPO["alteracao_poltrona"].campos
    assert campos is not None and campos({"poltrona": valor}) == [("poltrona", esperado)]


@pytest.mark.parametrize("valor", [None, "", "01", 1000, -1, False])
def test_poltrona_fora_do_leiaute_e_recusada(valor) -> None:
    campos = evento.POR_TIPO["alteracao_poltrona"].campos
    assert campos is not None
    with pytest.raises(ErroBPe, match="0 a 999"):
        campos({"poltrona": valor})


def test_prot_bpe_sem_infprot_nao_e_protocolo() -> None:
    """M093: o `assert` virava 500 depois da transmissão."""
    retorno = etree.fromstring(
        f'<retBPe xmlns="{bpe_comum.NS}"><cStat>100</cStat><xMotivo>ok</xMotivo><protBPe/></retBPe>'
    )
    resultado = autorizacao.interpretar_retorno(retorno)
    assert (resultado.cstat, resultado.motivo, resultado.protocolo_xml) == ("100", "ok", None)
    assert resultado.autorizada is False


@pytest.mark.parametrize(
    ("variante", "tipo", "fonte"),
    [
        (COMUM, "inventado", "MOC BP-e 1.00b §3.6"),
        (TM, "inventado", "NT BP-e 2020.002 v1.01 §3, regra I20a"),
        (TM, "nao_embarque", "NT BP-e 2020.002 v1.01 §3, regra I20a (rejeição 703)"),
        (TA, "inventado", "NT BP-e TA 2025.002 v2.00 §2.6"),
        (TA, "excesso_bagagem", "NT BP-e TA 2025.002 v2.00 §2.6: o 110117"),
    ],
)
async def test_evento_inexistente_cita_a_fonte_da_variante(
    cliente, tenant_pronto, variante, tipo, fonte
) -> None:
    """M349: o TM e o TA citavam o MOC do BP-e normal."""
    resposta = await cliente.post(
        f"/v2/{variante.slug}/documentos/ref-0001/eventos",
        json={"tipo": tipo, "idempotencia": "evento-0001", "dados": {}},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.json()["codigo"] == "EVENTO_INEXISTENTE_NO_MODELO", resposta.text
    assert fonte in resposta.json()["detail"]


@pytest.mark.parametrize(
    ("raiz", "rota"), [("BPe", "bpe"), ("BPeTM", "bpe-tm"), ("BPeTA", "bpe-ta")]
)
def test_consulta_da_contingencia_aponta_a_rota_da_variante(raiz, rota) -> None:
    linha = DocumentoContingencia(modelo="63", chave="4" * 44, uf="RS", ambiente="2")
    documento = FiscalDocument(xml_assinado=f'<{raiz} xmlns="{bpe_comum.NS}"/>')
    assert desfecho.como_consultar(linha, documento) == f"POST /v1/{rota}/{'4' * 44}/consultar"


def test_como_consultar_sempre_recebe_o_documento() -> None:
    """M449: sem o documento a variante do BP-e se perdia; agora a chamada sem ele não passa no mypy."""
    parametro = inspect.signature(desfecho.como_consultar).parameters["documento"]
    assert parametro.default is inspect.Parameter.empty


# ------------------------------------------------------------------------------- prova gravada sem o grupo esperado


@pytest.mark.parametrize(
    "prova",
    [
        lambda: v2_documentos._prova_evento("<procEventoNFe/>"),
        lambda: v2_nf3e._prova_evento("<procEventoNF3e/>"),
        lambda: v2_transportes._prova_evento(
            SimpleNamespace(leiaute=v2_transportes._CTE), "<procEventoCTe/>"
        ),
    ],
)
def test_evento_gravado_sem_infevento_nao_derruba_a_listagem(prova) -> None:
    """M014: uma linha legada com o `procEvento*` incompleto dava 500 na lista inteira."""
    assert set(prova().model_dump().values()) == {None}


def test_autorizado_gravado_sem_infprot_sai_sem_prova() -> None:
    from app.nfcom.perfil import PERFIL

    assert set(v2_dfe.extrair_prova(PERFIL, "<nfcomProc/>").values()) == {None}


# ------------------------------------------------------------------------------- mensagem do XSD

_XSD = etree.XMLSchema(
    etree.fromstring(
        b"""<xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema">
<xs:simpleType name="Nome"><xs:restriction base="xs:string"><xs:maxLength value="20"/>
<xs:pattern value="[A-Z]+"/></xs:restriction></xs:simpleType>
<xs:simpleType name="Uf"><xs:restriction base="xs:string"><xs:enumeration value="GO"/></xs:restriction></xs:simpleType>
<xs:simpleType name="Quantia"><xs:restriction base="xs:decimal"><xs:totalDigits value="3"/>
<xs:maxInclusive value="500"/></xs:restriction></xs:simpleType>
<xs:element name="a"><xs:complexType><xs:sequence>
<xs:element name="nome" type="Nome" minOccurs="0"/><xs:element name="uf" type="Uf" minOccurs="0"/>
<xs:element name="v" type="Quantia" minOccurs="0"/><xs:element name="fixo" type="xs:string" fixed="1" minOccurs="0"/>
</xs:sequence><xs:attribute name="Id" type="xs:ID"/></xs:complexType>
<xs:unique name="u"><xs:selector xpath="*"/><xs:field xpath="."/></xs:unique></xs:element></xs:schema>"""
    )
)


@pytest.mark.parametrize(
    ("xml", "campo", "regra", "segredos"),
    [
        ("<a><nome>Maria da Silva</nome></a>", "nome", "pattern", ("Maria", "Silva")),
        ("<a><nome>Jo'ao' is not x</nome></a>", "nome", "pattern", ("Jo", "ao'")),
        (f"<a><nome>{'A' * 21}</nome></a>", "nome", "maxLength", ("AAA",)),
        ("<a><uf>segredo</uf></a>", "uf", "enumeration", ("segredo",)),
        ("<a><v>987654</v></a>", "v", "", ("987654",)),
        ("<a><v>501</v></a>", "v", "maxInclusive", ("501",)),
        ("<a><fixo>segredo</fixo></a>", "fixo", "", ("segredo",)),
        ("<a Id='1 2 3'/>", "Id", "atomic type", ("1 2 3",)),
        ("<a><nome>GO</nome><uf>GO</uf></a>", "uf", "fora do leiaute", ("['GO']",)),
        ("<a><outro/></a>", "outro", "not expected", ()),
        ("<a>texto solto</a>", "a", "Character content", ("texto solto",)),
        ("<a x='segredo'/>", "x", "not allowed", ("segredo",)),
        ("<b>segredo</b>", "b", "No matching global", ("segredo",)),
    ],
)
def test_falha_do_xsd_diz_o_campo_e_a_regra_sem_o_valor(xml, campo, regra, segredos) -> None:
    """M180: a mensagem do libxml2 cita o valor recusado, e ela ia na resposta e no log."""
    assert not _XSD.validate(etree.fromstring(xml))
    mensagens = [falha_do_xsd(erro) for erro in _XSD.error_log]
    assert any(f"'{campo}'" in m and regra in m for m in mensagens), mensagens
    assert not [m for m in mensagens for s in segredos if s in m]
    assert all(m.endswith("(linha 1)") for m in mensagens)


def test_mensagem_de_molde_desconhecido_sai_so_com_o_elemento() -> None:
    erro = SimpleNamespace(message="Element 'x': algo novo 'segredo'.", line=3)
    assert falha_do_xsd(erro) == "Element 'x': fora do leiaute (linha 3)"
    assert falha_do_xsd(SimpleNamespace(message="segredo", line=3)) == "fora do leiaute (linha 3)"


def test_recusa_do_xsd_do_bpe_nao_cita_o_valor() -> None:
    with pytest.raises(ErroBPe) as recusa:
        bpe_xsd.validar(
            f'<evCancBPe xmlns="{bpe_comum.NS}"><descEvento>segredo</descEvento><nProt>123456789012345</nProt><xJust>justificativa do teste</xJust></evCancBPe>'.encode(),
            "evCancBPe_v1.00.xsd",
        )
    assert "descEvento" in str(recusa.value) and "segredo" not in str(recusa.value)


@pytest.mark.parametrize(
    "validar",
    [
        lambda: cte_autorizacao.validar_proc(
            b'<cteProc xmlns="http://www.portalfiscal.inf.br/cte" versao="segredo"/>'
        ),
        lambda: nfe_validacao.validar_xsd(
            b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"><infNFe versao="segredo" Id="x"/></NFe>'
        ),
    ],
)
def test_recusa_do_xsd_do_cte_e_da_nfe_nao_cita_o_valor(validar) -> None:
    with pytest.raises(nfe_validacao.ErroValidacaoNFe) as recusa:
        validar()
    assert "Element" in str(recusa.value) and "segredo" not in str(recusa.value)


def test_nenhuma_mensagem_crua_do_xsd_sai_do_app() -> None:
    """Quem lê `error_log` passa por `falha_do_xsd`; as exceções são nomeadas."""
    import ast
    from pathlib import Path

    raiz = Path(__file__).resolve().parents[1] / "app"
    excecoes = {
        # Sai o caminho do elemento, sem a mensagem.
        "dce/xsd.py",
        # Só os nomes dos campos são extraídos do log.
        "nfse/eventos_tipos.py",
        # Só a tag e a faceta são extraídas da mensagem.
        "nfse/pedido_v2.py",
    }
    achados = set()
    for arquivo in raiz.rglob("*.py"):
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        limpos = {
            id(no)
            for chamada in ast.walk(arvore)
            if isinstance(chamada, ast.Call)
            and isinstance(chamada.func, ast.Name)
            and chamada.func.id == "falha_do_xsd"
            for no in ast.walk(chamada)
        }
        texto = any(
            isinstance(no, ast.FormattedValue)
            and any(
                isinstance(filho, ast.Attribute) and filho.attr in ("error_log", "last_error")
                for filho in ast.walk(no)
            )
            and not any(id(filho) in limpos for filho in ast.walk(no))
            for no in ast.walk(arvore)
        )
        le_o_log = any(
            isinstance(no, ast.Attribute) and no.attr == "error_log" for no in ast.walk(arvore)
        )
        if texto or (le_o_log and not limpos):
            achados.add(arquivo.relative_to(raiz).as_posix())
    assert achados == excecoes


# ------------------------------------------------------------------------------- nomes públicos


def test_leiaute_do_nucleo_exporta_o_que_os_documentos_usam() -> None:
    """M390."""
    publicos = {
        nome
        for nome, objeto in vars(leiaute_dfe).items()
        if not nome.startswith("_")
        and (inspect.isfunction(objeto) or inspect.isclass(objeto))
        and objeto.__module__ == leiaute_dfe.__name__
    }
    assert publicos | {"MEIOS_DE_PAGAMENTO"} <= set(leiaute_dfe.__all__)


# ------------------------------------------------------------------------------- pela API


async def test_nfce_retomada_limpa_o_erro_da_fatura(
    cliente, tenant_pronto, sessao_db, transporte_falso
) -> None:
    """M513: a nota saía autorizada com "circuito do autorizador aberto" na fatura."""
    from app.core.resiliencia import chave_sefaz, registro_padrao

    from tests.test_idempotencia_corpo_v1 import ROTAS, _cab, _preparar

    caminho, corpo, _ = ROTAS["nfce"]
    await _preparar("nfce", sessao_db, transporte_falso)
    circuito = registro_padrao.obter(chave_sefaz("GO", "autorizacao", ambiente="2", modelo="65"))
    for _ in range(circuito.limite_falhas):
        circuito.registrar_falha()
    assert (
        await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    ).status_code == 504
    sessao_db.expire_all()
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    assert fatura.status is StatusFatura.ERRO and "circuito" in (fatura.erro or "")

    circuito.resetar()
    na_rede: list[tuple[StatusFatura, str | None]] = []
    autorizar = transporte_falso["impl"]

    async def espiar(**campos):
        async with obter_sessionmaker()() as outra:
            vista = (await outra.scalars(select(Invoice))).one()
            na_rede.append((vista.status, vista.erro))
        return await autorizar(**campos)

    transporte_falso["impl"] = espiar
    feita = await cliente.post(caminho, json=corpo(), headers=_cab(tenant_pronto))
    assert feita.status_code == 201 and feita.json()["autorizada"] is True, feita.text
    assert na_rede == [(StatusFatura.PENDENTE, None)]
    sessao_db.expire_all()
    fatura = (await sessao_db.scalars(select(Invoice))).one()
    assert (fatura.status, fatura.erro) == (StatusFatura.AUTORIZADA, None)


@pytest.mark.parametrize(("cstat", "avisos"), [("135", 1), ("134", 0), ("136", 0)])
async def test_cancelamento_registrado_sem_efeito_nao_avisa_mudanca_de_estado(
    cliente, sessao_db, transporte_falso, cstat, avisos
) -> None:
    """M432: 134 e 136 registram o evento sem cancelar, e mesmo assim saía `documento.estado_alterado`."""
    from tests import nfcom_comum as c
    from tests.test_nfcom_v2 import TestEventos, _autorizador

    tenant = await c.tenant_nfcom(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await cliente.post(
        "/v1/me/webhook",
        json={"url": "https://erp.example.com/webhook"},
        headers=tenant["cabecalho"],
    )
    _autorizador(transporte_falso, lambda corpo: c.ret_nfcom(c.chave_do_envio(corpo)))
    corpo = await TestEventos()._autorizada(cliente, tenant, ambiente="homologacao")
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    chave = (await cliente.get(rota, headers=tenant["cabecalho"])).json()["chave"]
    _autorizador(transporte_falso, lambda _pedido: c.ret_evento(chave, cstat=cstat))

    async def contar(tipo: str) -> int:
        linhas = await sessao_db.scalars(
            select(WebhookDelivery).where(WebhookDelivery.tipo_evento == tipo)
        )
        return len(linhas.all())

    antes = await contar("documento.estado_alterado")
    feito = await TestEventos()._evento(cliente, tenant, corpo["referencia"])
    assert feito.json()["estado"] == "registrado", feito.text
    assert await contar("evento.registrado") == 1
    assert await contar("documento.estado_alterado") - antes == avisos
