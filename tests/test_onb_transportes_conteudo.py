"""ONB-141/142/151/160/170/171/172/173/174 pelo `/v2`: o conteúdo e os eventos do transporte provados pela rota.

PostgreSQL real e autorizador falso que guarda o que recebeu. As regras do carregamento posterior são do MOC MDF-e 3.00b,
Anexo I (F21 a F27), e as da prestação parcial, da NT MDF-e 2024.002 v1.01.
"""

from __future__ import annotations

from typing import Any

import pytest
from app.api.v1 import transportes_mdfe_nao_encerrados
from app.api.v2.transportes import EventoTransporteV2In
from app.contrato_v2.pedido import hash_canonico
from app.core import resiliencia
from app.core.schemas import raiz_schemas
from app.cte.evento import NS_CTE, _cabecalho_evento
from app.db.models.contrato_v2 import DocumentoV2, EventoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from lxml import etree

from notasbr.chave import montar_chave
from tests.contrato_v2_tags_comum import CNPJ, ano_futuro, chave, chave_impossivel, com
from tests.contrato_v2_transportes_comum import (
    MODELOS,
    RECEPCAO_SVC,
    contar,
    emitir,
    ler,
    linha,
    na_svc,
    pedido,
    pedir,
    preparar,
    referencia,
)
from tests.mdfe_consultas_comum import autorizador_falso, catalogo_mdfe, envelope
from tests.nfe_comum import tenant_com_escopo
from tests.test_contrato_v2_tags_rotas import (
    _confere_com_o_pedido,
    _prestador,
    _simplificado_com_totais,
    _xml,
    novo,
)
from tests.test_cte_eventos_prestacao_rotas import COMPROVANTE, GTV, MULTIMODAL
from tests.test_mdfe_evento_rotas import PAGAMENTO
from tests.test_mdfe_nao_encerrados import CHAVE_1, LOCALIZADOS, NENHUM
from tests.test_onb_150_cteos_grupos import valores

__all__ = ["autorizador_falso", "catalogo_mdfe"]

GOIANIA = "5208707"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


async def _emitido(cliente, tenant, modelo: str, corpo: dict[str, Any]) -> dict[str, Any]:
    resposta = await emitir(cliente, tenant, modelo, corpo)
    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["estado"] == "autorizado", resposta.text
    return dict(resposta.json())


async def _evento(cliente, tenant, modelo: str, ref: str, tipo: str, codigo: str, dados: dict):
    """Registra o evento e devolve o `detEvento` do XML com prova que a rota serve."""
    feito = await pedir(cliente, tenant, modelo, ref, tipo, dados, idem=f"evento-{codigo}")
    assert feito.status_code == 201, feito.text
    corpo = feito.json()
    assert (corpo["estado"], corpo["prova_evento"]["tpEvento"]) == ("registrado", codigo)
    xml = await ler(cliente, tenant, f"/v2/{modelo}/documentos/{ref}/eventos/{tipo}/1/xml")
    assert xml.status_code == 200, xml.text
    return next(etree.fromstring(xml.content).iter("{*}detEvento"))


# ------------------------------------------------------------------ carregamento posterior (ONB-170)


def posterior() -> dict[str, Any]:
    """O corpo do cliente DZ23 para o carregamento posterior: interno, carga própria, município de descarga sem nota."""
    corpo = com(novo("mdfe"), "documento.ide.indCarregaPosterior", "1")
    corpo["documento"]["ide"]["UFFim"] = "GO"
    corpo["documento"]["infDoc"] = {"infMunDescarga": [{"cMunDescarga": GOIANIA}]}
    del corpo["documento"]["tot"]["qNFe"]
    return corpo


async def test_onb_170_carregamento_posterior_autoriza_sem_documento_e_recebe_a_inclusao(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = posterior()
    doc = await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    _confere_com_o_pedido(inf, "mdfe", corpo)
    assert inf.findtext("{*}ide/{*}indCarregaPosterior") == "1"
    assert inf.find("{*}tot/{*}qNFe") is None and not list(inf.iter("{*}infNFe"))
    pdf = await ler(cliente, tenant_pronto, f"/v2/mdfe/documentos/{doc['referencia']}/pdf")
    assert pdf.status_code == 200, pdf.text

    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "mdfe",
        doc["referencia"],
        "inclusao_dfe",
        "110115",
        {
            "municipio_carregamento_ibge": GOIANIA,
            "municipio_carregamento": "GOIANIA",
            "documentos": [
                {
                    "municipio_descarga_ibge": GOIANIA,
                    "municipio_descarga": "GOIANIA",
                    "chave_nfe": chave("55", 3),
                }
            ],
        },
    )
    assert [e.text for e in detalhe.iter("{*}chNFe")] == [chave("55", 3)]


@pytest.mark.parametrize(
    ("trocas", "rejeicao"),
    [
        ({"documento.infDoc.infMunDescarga.0.cMunDescarga": "5201405"}, "703"),
        (
            {
                "documento.infDoc.infMunDescarga": [
                    {"cMunDescarga": GOIANIA},
                    {"cMunDescarga": "5201405"},
                ]
            },
            "703",
        ),
        (
            {
                "documento.ide.infMunCarrega": [{"cMunCarrega": GOIANIA}] * 2,
                "documento.infDoc.infMunDescarga": [{"cMunDescarga": GOIANIA}] * 2,
            },
            "703",
        ),
        ({"documento.ide.UFFim": "DF"}, "704"),
        ({"documento.ide.UFIni": "EX", "documento.ide.UFFim": "EX"}, "704"),
        ({"documento.ide.tpEmit": "1"}, "707"),
        ({"documento.infDoc.infMunDescarga.0.infNFe": [{"chNFe": chave("55", 3)}]}, "706"),
    ],
)
async def test_onb_170_regras_do_carregamento_posterior(
    trocas, rejeicao, cliente, tenant_pronto, sefaz
) -> None:
    corpo = posterior()
    for caminho, valor in trocas.items():
        corpo = com(corpo, caminho, valor)
    if rejeicao == "706":
        corpo["documento"]["tot"]["qNFe"] = 1
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
    assert f"rejeição {rejeicao}" in resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


async def test_onb_170_sem_o_indicador_o_municipio_sem_documento_continua_recusado(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(posterior(), "documento.ide.indCarregaPosterior", ...)
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422 and "F26" in resposta.text
    # A recusa é a da entrada, que diz a posição do município; o gerador repete a regra para quem o chama direto.
    assert "descargas[1]" in resposta.text
    assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


# ------------------------------------------------------------------ prestação parcial (ONB-173)

PARCIAL = "documento.infDoc.infMunDescarga.0.infCTe.1"


def _nfe(aamm: str, numero: int = 4) -> str:
    return montar_chave(
        c_uf="52", aamm=aamm, cnpj=CNPJ, modelo="55", serie="1", numero=str(numero), tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip


async def test_onb_173_prestacao_parcial_de_cte_simplificado_vai_ao_xml_e_nao_conta_como_nfe(
    cliente, tenant_pronto, sefaz
) -> None:
    # Junho é o sexto mês antes de dezembro: ainda aceito (525 é "anterior a 6 meses").
    corpo = com(_prestador(), f"{PARCIAL}.infNFePrestParcial.0.chNFe", _nfe("2606"))
    await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    inf = await _xml(cliente, tenant_pronto, "mdfe", corpo["referencia"])
    _confere_com_o_pedido(inf, "mdfe", corpo)
    primeiro, segundo = inf.iter("{*}infCTe")
    assert [etree.QName(e).localname for e in primeiro] == ["chCTe"]
    assert [etree.QName(e).localname for e in segundo] == [
        "chCTe",
        "indPrestacaoParcial",
        "infNFePrestParcial",
        "infNFePrestParcial",
    ]
    assert (inf.findtext("{*}tot/{*}qCTe"), inf.findtext("{*}tot/{*}qNFe")) == ("2", None)


@pytest.mark.parametrize(
    ("campo", "valor", "trecho"),
    [
        ("infNFePrestParcial.0.chNFe", _nfe("2605"), "rejeição 525"),
        ("infNFePrestParcial.0.chNFe", chave("55", 5), "rejeição 526"),
        ("infNFePrestParcial.0.chNFe", chave("57", 5), "rejeição 527"),
        ("infNFePrestParcial.0.chNFe", chave("55", 4)[:-1] + "x", None),
        ("infNFePrestParcial", ..., "vão juntos"),
        ("indPrestacaoParcial", ..., "vão juntos"),
    ],
)
async def test_onb_173_regras_da_prestacao_parcial(
    campo, valor, trecho, cliente, tenant_pronto, sefaz
) -> None:
    if trecho is None:
        dv = int(chave("55", 4)[-1])
        valor, trecho = f"{chave('55', 4)[:-1]}{(dv + 1) % 10}", "rejeição 527"
    resposta = await emitir(
        cliente, tenant_pronto, "mdfe", com(_prestador(), f"{PARCIAL}.{campo}", valor)
    )
    assert resposta.status_code == 422 and trecho in resposta.text, resposta.text
    assert sefaz.envios["documento"] == 0 and await contar(DocumentoV2) == 0


# ------------------------------------------------------------------ CT-e e NF-e relacionados (ONB-170)


def _cte(aamm: str, modelo: str = "57") -> str:
    return montar_chave(
        c_uf="52", aamm=aamm, cnpj=CNPJ, modelo=modelo, serie="1", numero="1", tp_emis="1",
        c_nf="12345678",
    )  # fmt: skip


VINCULADO = {
    "cte": (_prestador, "documento.infDoc.infMunDescarga.0.infCTe.0.chCTe", "57"),
    "nfe": (lambda: novo("mdfe"), "documento.infDoc.infMunDescarga.0.infNFe.0.chNFe", "55"),
}


@pytest.mark.parametrize(
    ("documento", "aamm", "modelo", "rejeicao"),
    [
        ("cte", "2606", None, None),
        ("cte", "2605", None, "518"),
        ("cte", "2611", "67", "601"),
        ("cte", "ano que vem", None, "601"),
        ("cte", "2613", None, "601"),
        ("nfe", "2606", None, None),
        ("nfe", "2605", None, "519"),
        ("nfe", "2611", "65", "604"),
    ],
)
async def test_onb_170_173_chave_relacionada_valida_e_de_ate_seis_meses(
    documento, aamm, modelo, rejeicao, cliente, tenant_pronto, sefaz
) -> None:
    """MOC MDF-e F30 e F37; NT MDF-e 2024.001, F30a e F37a. Emissão em dezembro de 2026."""
    montar, caminho, padrao = VINCULADO[documento]
    # Ano futuro pelo relógio: ano fixo vira o corrente na virada.
    aamm = ano_futuro() if aamm == "ano que vem" else aamm
    corpo = com(montar(), caminho, _cte(aamm, modelo or padrao))
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    if rejeicao is None:
        assert resposta.status_code == 201, resposta.text
        return
    assert resposta.status_code == 422 and f"rejeição {rejeicao}" in resposta.text, resposta.text
    assert resposta.json()["codigo"] == "REGRA_LEIAUTE" and sefaz.envios["documento"] == 0


@pytest.mark.parametrize("defeito", ["uf", "cnpj", "numero", "tp_emis"])
@pytest.mark.parametrize("documento", VINCULADO)
async def test_onb_170_173_chave_relacionada_impossivel(
    documento, defeito, cliente, tenant_pronto, sefaz
) -> None:
    """MOC MDF-e, F30 e F37: "CNPJ/CPF zerado [...] Número zerado, Tipo de emissão inválido, UF inválida"."""
    montar, caminho, modelo = VINCULADO[documento]
    corpo = com(montar(), caminho, chave_impossivel(defeito, modelo))
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    rejeicao = {"cte": "601", "nfe": "604"}[documento]
    assert resposta.status_code == 422 and f"rejeição {rejeicao}" in resposta.text, resposta.text


@pytest.mark.parametrize(("documento", "rejeicao"), [("cte", "668"), ("nfe", "669")])
async def test_onb_170_173_chave_repetida_no_mdfe_interestadual_ou_no_municipio(
    documento, rejeicao, cliente, tenant_pronto, sefaz
) -> None:
    """F28 e F29: na interestadual conta o MDF-e inteiro; na interna, só o município de descarregamento."""
    montar, caminho, _ = VINCULADO[documento]
    corpo = montar()
    municipio = corpo["documento"]["infDoc"]["infMunDescarga"][0]
    lista = caminho.split(".")[4]
    municipio[lista] = [municipio[lista][0]]
    outro = {**municipio, "cMunDescarga": "5201405"}
    outro.pop("xMunDescarga", None)
    corpo["documento"]["infDoc"]["infMunDescarga"].append(outro)
    corpo["documento"]["tot"] |= {"qCTe" if documento == "cte" else "qNFe": 2}
    interestadual = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert interestadual.status_code == 422, interestadual.text
    assert f"rejeição {rejeicao}" in interestadual.text
    interna = com(corpo, "documento.ide.UFFim", "GO")
    interna["documento"]["ide"].pop("infPercurso", None)
    interna["documento"]["infDoc"]["infMunDescarga"][0] |= {"cMunDescarga": GOIANIA}
    interna["documento"]["infDoc"]["infMunDescarga"][0].pop("xMunDescarga", None)
    assert (await emitir(cliente, tenant_pronto, "mdfe", interna)).status_code == 201
    no_mesmo = com(interna, "referencia", referencia())
    descargas = no_mesmo["documento"]["infDoc"]["infMunDescarga"]
    descargas[0][lista] = descargas[0][lista] * 2
    no_mesmo["documento"]["tot"] |= {"qCTe" if documento == "cte" else "qNFe": 3}
    recusada = await emitir(cliente, tenant_pronto, "mdfe", no_mesmo)
    assert recusada.status_code == 422 and f"rejeição {rejeicao}" in recusada.text


async def test_onb_173_mesmo_cte_em_chaves_cte_e_em_conhecimentos_e_repetido(
    cliente, tenant_pronto, sefaz
) -> None:
    """O corpo obsoleto e a v1 têm os dois caminhos: a mesma chave neles é uma repetição só."""
    corpo = pedido("mdfe", tipo_emitente="1")
    corpo["descargas"][0] = {
        **corpo["descargas"][0],
        "chaves_nfe": [],
        "chaves_cte": [_cte("2611")],
        "conhecimentos": [{"chave": _cte("2611")}],
    }
    resposta = await emitir(cliente, tenant_pronto, "mdfe", corpo)
    assert resposta.status_code == 422 and "rejeição 668" in resposta.text, resposta.text


# ------------------------------------------------------------------ não encerrados (ONB-172)

NAO_ENCERRADOS = "/v2/mdfe/nao-encerrados"


async def test_onb_172_nao_encerrados_do_emitente_no_vocabulario_do_v2(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso
) -> None:
    autorizador_falso["respostas"] = [envelope(LOCALIZADOS), envelope(NENHUM)]
    parametros = {"uf": "GO", "ambiente": "homologacao"}
    achados = await cliente.get(
        NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
    )
    assert achados.status_code == 200, achados.text
    corpo = achados.json()
    assert (corpo["ambiente"], corpo["situacao"], corpo["cnpj"]) == (
        "homologacao",
        "localizados",
        CNPJ,
    )
    assert corpo["nao_encerrados"][0] == {"chave": CHAVE_1, "protocolo": "900000000000001"}
    (enviado,) = autorizador_falso["enviados"]
    assert b"<tpAmb>2</tpAmb>" in enviado["corpo"]
    nenhum = await cliente.get(
        NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
    )
    assert (nenhum.json()["situacao"], nenhum.json()["nao_encerrados"]) == ("nenhum", [])


async def test_onb_172_recusas_sem_ir_a_rede_e_simulacao(
    cliente, tenant_pronto, catalogo_mdfe, autorizador_falso, monkeypatch
) -> None:
    circuitos: list[str] = []

    async def espiao(registro, chave_do_circuito, chamada, **extra):
        circuitos.append(chave_do_circuito)
        return await resiliencia.executar(registro, chave_do_circuito, chamada, **extra)

    monkeypatch.setattr(transportes_mdfe_nao_encerrados, "executar", espiao)
    casos = (
        ({"uf": "GO", "ambiente": "producao"}, 403, "AMBIENTE_PRODUCAO_NAO_HABILITADO"),
        ({"uf": "XX", "ambiente": "homologacao"}, 422, None),
        ({"uf": "GO"}, 422, None),
        ({"uf": "GO", "ambiente": "2"}, 422, None),
        (
            {"uf": "GO", "ambiente": "homologacao", "cnpj": "11444777000161"},
            422,
            "CERTIFICADO_CNPJ_BASE_DIVERGENTE",
        ),
    )
    for parametros, status, codigo in casos:
        resposta = await cliente.get(
            NAO_ENCERRADOS, params=parametros, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == status, resposta.text
        assert codigo is None or resposta.json()["codigo"] == codigo
    simulada = await cliente.get(
        NAO_ENCERRADOS,
        params={"uf": "GO", "ambiente": "simulacao"},
        headers=tenant_pronto["cabecalho"],
    )
    assert simulada.status_code == 200, simulada.text
    assert (simulada.json()["ambiente"], simulada.json()["situacao"]) == ("simulacao", "nenhum")
    # Circuito próprio: a simulação não abre nem fecha o do autorizador real.
    assert circuitos == ["simulador:mdfe-nao-encerrados"]
    sem_certificado = await tenant_com_escopo(cliente)
    recusada = await cliente.get(
        NAO_ENCERRADOS,
        params={"uf": "GO", "ambiente": "homologacao"},
        headers=sem_certificado["cabecalho"],
    )
    assert recusada.status_code == 422 and recusada.json()["codigo"] == "CERTIFICADO_AUSENTE"
    assert autorizador_falso["enviados"] == []


# ------------------------------------------------------------------ eventos (ONB-142, 151, 160, 171)


PROTOCOLO_GTV = "135260000000123"


async def gtv_registrada(tenant_id: Any) -> Any:
    """Grava o 110170 como o motor o registrava antes da revogação: evento assinado no XSD e `procEventoCTe` provado."""
    documento = await linha(FiscalDocument)
    raiz, det = _cabecalho_evento(
        chave=documento.chave, tipo="110170", cnpj=CNPJ, n_seq=1, ambiente="2", dh_evento=None
    )
    dados = etree.SubElement(det, f"{{{NS_CTE}}}evGTV")

    def sub(pai: etree._Element, tag: str, texto: str | None = None) -> etree._Element:
        filho = etree.SubElement(pai, f"{{{NS_CTE}}}{tag}")
        filho.text = texto
        return filho

    sub(dados, "descEvento", "Informações da GTV")
    inf = sub(dados, "infGTV")
    for tag, texto in (("nDoc", "1001"), ("id", "AIDF1"), ("dEmi", "2026-11-26"), ("nDV", "7")):
        sub(inf, tag, texto)
    sub(inf, "qCarga", "3.0000")
    numerario, cheque = sub(inf, "infEspecie"), sub(inf, "infEspecie")
    sub(numerario, "tpEspecie", "1")
    sub(numerario, "vEspecie", "1000.00")
    sub(cheque, "tpEspecie", "2")
    for tag, doc, numero, uf, nome in (
        ("rem", "CNPJ", "11222333000181", "GO", "BANCO REMETENTE"),
        ("dest", "CPF", "11144477735", "DF", "LOJA DESTINO"),
    ):
        parte = sub(inf, tag)
        for campo, texto in ((doc, numero), ("UF", uf), ("xNome", nome)):
            sub(parte, campo, texto)
    detalhe = etree.XMLSchema(etree.parse(str(raiz_schemas() / "cte-4.00" / "evGTV_v4.00.xsd")))
    detalhe.assertValid(etree.fromstring(etree.tostring(dados)))
    evento = etree.tostring(raiz).decode()
    retorno = (
        f'<retEventoCTe xmlns="{NS_CTE}" versao="4.00"><infEvento><tpAmb>2</tpAmb><verAplic>T</verAplic>'
        f"<cOrgao>{documento.chave[:2]}</cOrgao><cStat>135</cStat><xMotivo>Evento registrado</xMotivo>"
        f"<chCTe>{documento.chave}</chCTe><tpEvento>110170</tpEvento><nSeqEvento>1</nSeqEvento>"
        f"<dhRegEvento>2023-05-10T10:00:00-03:00</dhRegEvento><nProt>{PROTOCOLO_GTV}</nProt>"
        "</infEvento></retEventoCTe>"
    )
    async with obter_sessionmaker()() as sessao:
        gravado = NfeEvento(
            tenant_id=tenant_id,
            fiscal_document_id=documento.id,
            tipo_evento="110170",
            sequencia=1,
            cstat="135",
            motivo="Evento registrado",
            protocolo_evento=PROTOCOLO_GTV,
            xml_evento=evento,
            proc_evento=f'<procEventoCTe xmlns="{NS_CTE}" versao="4.00">{evento}{retorno}</procEventoCTe>',
        )
        sessao.add(gravado)
        await sessao.commit()
        return gravado.id


async def test_onb_151_evento_da_gtv_e_recusado_como_revogado_e_o_ja_registrado_responde(
    cliente, tenant_pronto, sefaz
) -> None:
    """O 110170 foi revogado (NT CT-e 2023.001 §5). A repetição do que foi registrado antes não vira recusa."""
    doc = await _emitido(cliente, tenant_pronto, "cteos", valores())
    recusado = await pedir(cliente, tenant_pronto, "cteos", doc["referencia"], "gtv", GTV)
    assert recusado.status_code == 422, recusado.text
    assert recusado.json()["codigo"] == "EVENTO_REVOGADO"
    assert "NT CT-e 2023.001 v1.03 §5" in recusado.json()["detail"]
    assert sefaz.envios["evento"] == 0 and await contar(EventoV2) == 0

    registro = await linha(DocumentoV2)
    corpo = EventoTransporteV2In(tipo="gtv", idempotencia="evento-0001", dados=GTV)
    evento_id = await gtv_registrada(registro.tenant_id)
    async with obter_sessionmaker()() as sessao:
        sessao.add(
            EventoV2(
                tenant_id=registro.tenant_id,
                documento_id=registro.id,
                tipo="gtv",
                idempotencia="evento-0001",
                hash_pedido=hash_canonico(corpo.model_dump(mode="json")),
                estado="registrado",
                nfe_evento_id=evento_id,
            )
        )
        await sessao.commit()
    repetido = await pedir(cliente, tenant_pronto, "cteos", doc["referencia"], "gtv", GTV)
    assert repetido.status_code == 200 and repetido.json()["estado"] == "registrado"
    prova = repetido.json()["prova_evento"]
    assert (prova["tpEvento"], prova["nProt"]) == ("110170", PROTOCOLO_GTV)
    assert sefaz.envios["evento"] == 0
    capacidades = await cliente.get("/v2/capacidades", headers=tenant_pronto["cabecalho"])
    cteos = next(m for m in capacidades.json()["modelos"] if m["modelo"] == "cteos")
    assert {e["tipo"]: e["implementado"] for e in cteos["eventos"]}["gtv"] is False


async def test_onb_151_a_v1_devolve_a_gtv_registrada_e_so_ela(
    cliente, tenant_pronto, sefaz
) -> None:
    """A repetição do 110170 na v1 responde o gravado, como no `/v2`; qualquer outro pedido é `EVENTO_REVOGADO`."""
    doc = await _emitido(cliente, tenant_pronto, "cteos", valores())
    rota = f"/v1/transportes/cte-os/{doc['chave']}/gtv"

    async def pedir_v1(corpo: dict[str, Any], tenant: dict[str, Any] = tenant_pronto):
        return await cliente.post(rota, json=corpo, headers=tenant["cabecalho"])

    async def revogado(corpo: dict[str, Any], tenant: dict[str, Any] = tenant_pronto) -> None:
        resposta = await pedir_v1(corpo, tenant)
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "EVENTO_REVOGADO"

    await revogado(GTV)
    tenant_id = (await linha(DocumentoV2)).tenant_id
    evento_id = await gtv_registrada(tenant_id)
    for corpo in (GTV, {**GTV, "ambiente": "homologacao"}):
        repetido = await pedir_v1(corpo)
        assert repetido.status_code == 200, repetido.text
        assert repetido.json() == {
            "chave": doc["chave"],
            "tipo_evento": "110170",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado",
            "protocolo": PROTOCOLO_GTV,
            "aceito": True,
            "duplicado": True,
            "comprovado": True,
            "desfecho_pendente": False,
        }
    guia = GTV["guias"][0]
    await revogado({**GTV, "ambiente": "producao"})
    await revogado({"guias": [guia, guia]})
    for troca in (
        {"numero": "1002"},
        {"serie": "1"},
        {"quantidade": "3.00001"},
        {"especies": [{"tipo": "1", "valor": "1000.01"}, {"tipo": "2"}]},
        {"destinatario": {**guia["destinatario"], "uf": "GO"}},
    ):
        await revogado({"guias": [{**guia, **troca}]})
    outro = await tenant_com_escopo(cliente)
    await revogado(GTV, outro)
    # Tentativa sem desfecho não é registro.
    async with obter_sessionmaker()() as sessao:
        evento = await sessao.get(NfeEvento, evento_id)
        evento.cstat = None
        await sessao.commit()
    await revogado(GTV)
    assert sefaz.envios["evento"] == 0


async def test_onb_142_registro_do_multimodal_no_cte_multimodal(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = com(novo("cte"), "documento.ide.modal", "06")
    corpo["documento"]["infCTeNorm"]["infModal"] = {
        "versaoModal": "4.00",
        "multimodal": {"COTM": "COTM1", "indNegociavel": "0"},
    }
    doc = await _emitido(cliente, tenant_pronto, "cte", corpo)
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "cte",
        doc["referencia"],
        "registro_multimodal",
        "110160",
        MULTIMODAL,
    )
    assert detalhe.findtext(".//{*}xRegistro") == MULTIMODAL["registro"]


async def test_onb_160_entregas_no_xml_e_comprovante_da_nfe_de_uma_delas(
    cliente, tenant_pronto, sefaz
) -> None:
    corpo = _simplificado_com_totais()
    doc = await _emitido(cliente, tenant_pronto, "cte-simplificado", corpo)
    inf = await _xml(cliente, tenant_pronto, "cte-simplificado", doc["referencia"])
    _confere_com_o_pedido(inf, "cte-simplificado", corpo)
    entregas = list(inf.iter("{*}det"))
    assert [e.get("nItem") for e in entregas] == ["1", "2"]
    nfe = entregas[1].findtext("{*}infNFe/{*}chNFe")
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "cte-simplificado",
        doc["referencia"],
        "comprovante_entrega",
        "110180",
        {**COMPROVANTE, "data_hora": corpo["dhEmi"], "data_hora_hash": corpo["dhEmi"], "chaves_nfe": [nfe]},
    )  # fmt: skip
    assert [e.text for e in detalhe.iter("{*}chNFe")] == [nfe]


async def test_onb_171_pagamento_da_operacao_do_tac_agregado(cliente, tenant_pronto, sefaz) -> None:
    corpo = _prestador()
    rodo = corpo["documento"]["infModal"]["rodo"]
    rodo["veicTracao"]["prop"] = {
        "CPF": "98765432100",
        "RNTRC": "87654321",
        "xNome": "PROPRIETARIO",
        "IE": "ISENTO",
        "UF": "GO",
        "tpProp": "0",
    }
    corpo["documento"]["ide"]["tpTransp"] = "2"
    rodo["infANTT"]["infContratante"] = [{"CNPJ": CNPJ}]
    doc = await _emitido(cliente, tenant_pronto, "mdfe", corpo)
    detalhe = await _evento(
        cliente,
        tenant_pronto,
        "mdfe",
        doc["referencia"],
        "pagamento_operacao",
        "110116",
        PAGAMENTO,
    )
    assert detalhe.findtext(".//{*}qtdViagens") == "00003"


# ------------------------------------------------------------------ SVC (ONB-142)


@pytest.mark.parametrize("modelo", RECEPCAO_SVC)
@pytest.mark.parametrize("situacao", ["114", "113"])
async def test_onb_142_svc_em_operacao_autoriza_e_fora_dela_nada_sai(
    situacao, modelo, cliente, tenant_pronto, sefaz, sessao_db, transporte_falso
) -> None:
    urls = await na_svc(sessao_db, transporte_falso, sefaz, modelo, situacao)
    corpo = com(novo(modelo), "documento.ide.tpEmis", "8")
    resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
    metodos = [url.rpartition("/")[2] for url in urls]
    if situacao == "114":
        assert (resposta.status_code, resposta.json()["codigo"]) == (
            502,
            "AUTORIZADOR_RECUSOU",
        ), resposta.text
        assert metodos == ["CTeStatusServicoV4"] and sefaz.envios["documento"] == 0
        return
    assert resposta.status_code == 201, resposta.text
    doc = resposta.json()
    assert (doc["estado"], doc["chave"][34]) == ("autorizado", "8")
    assert metodos == ["CTeStatusServicoV4", RECEPCAO_SVC[modelo][2]]
    assert doc["contingencia"]["modalidade"] == "svc"
    inf = await _xml(cliente, tenant_pronto, modelo, corpo["referencia"])
    assert inf.findtext("{*}ide/{*}tpEmis") == "8"


# ------------------------------------------------------------------ idempotência (ONB-141, 174)


@pytest.mark.parametrize("modelo", MODELOS)
@pytest.mark.parametrize("vivo", ["processando", "situacao_incerta", "em_contingencia"])
async def test_onb_141_174_tentativa_viva_nao_e_substituida(
    vivo, modelo, cliente, tenant_pronto, sefaz
) -> None:
    extra: dict[str, Any] = {}
    if vivo == "situacao_incerta":
        sefaz.cai = True
    elif vivo == "processando":
        sefaz.cstat = "103"
    else:
        extra["tipo_emissao"] = "2"
        if modelo != "mdfe":
            extra["contingencia"] = {
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "Sem conexao com a internet",
            }
    primeiro = pedido(modelo, **extra)
    await emitir(cliente, tenant_pronto, modelo, primeiro)
    rota = f"/v2/{modelo}/documentos/{primeiro['referencia']}"
    assert (await ler(cliente, tenant_pronto, rota)).json()["estado"] == vivo
    sefaz.cai, sefaz.cstat = False, "100"
    enviados = sefaz.envios["documento"]
    recusada = await emitir(
        cliente,
        tenant_pronto,
        modelo,
        pedido(modelo, substitui_referencia=primeiro["referencia"]),
    )
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"
    assert sefaz.envios["documento"] == enviados and await contar(DocumentoV2) == 1


async def test_onb_174_evento_do_mdfe_com_outro_corpo_na_mesma_idempotencia_e_conflito(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await _emitido(cliente, tenant_pronto, "mdfe", novo("mdfe"))
    dados = {"nome": "CONDUTOR UM", "cpf": "12345678909"}
    for nome, status in (("CONDUTOR UM", 201), ("CONDUTOR UM", 200), ("CONDUTOR DOIS", 409)):
        resposta = await pedir(
            cliente,
            tenant_pronto,
            "mdfe",
            doc["referencia"],
            "inclusao_condutor",
            {**dados, "nome": nome},
        )
        assert resposta.status_code == status, resposta.text
    assert resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO" and sefaz.envios["evento"] == 1
