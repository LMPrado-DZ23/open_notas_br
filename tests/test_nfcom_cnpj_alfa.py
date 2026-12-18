"""CNPJ com letras na NFCom: recusado antes da implantação em cada ambiente, aceito do pedido ao cancelamento depois.

Fontes: NT Conjunta DF-e 2025.001 v1.00 (p. 4: abrange a NFCom; cronograma: homologação 06/04/2026, produção
06/07/2026) e NT NFCom 2026.001 v1.01 (p. 6 e 8: "validação CNPJ Alfanumérico" do recebedor). São as notas que a
NT NFCom 2025.001 RTC v1.14a, §15, mandava esperar (`tests/test_nfcom_fontes.py` confere as frases nos PDF).
"""

from __future__ import annotations

import base64
from datetime import datetime

import pytest
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.numeracao import NumeracaoIdentidade
from app.dfe_servicos import v1
from app.nfcom.pedido import DocumentoNFComIn, EmitenteNFComIn, conferir
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from lxml import etree
from sqlalchemy import select

from notasbr.chave import calcular_dv, chave_valida, cnpj_da_chave
from tests import nfcom_comum as c
from tests.dfe_servicos_comum import DOCUMENTOS
from tests.idempotencia_comum import com_chave
from tests.test_cnpj_alfa_fluxos import (
    DESTINATARIO,
    DESTINATARIO_NA_ENTRADA,
    EMITENTE,
    EMITENTE_NA_ENTRADA,
)
from tests.test_dfe_servicos_idempotencia import OFFLINE, _producao
from tests.test_dfe_servicos_vinculacao import PGTO, _retorno
from tests.test_fase2_certificado import CNPJ, SENHA, gerar_pfx
from tests.verificacao_xmldsig import certificado_der, erros_xsd

NFCOM = next(doc for doc in DOCUMENTOS if doc.slug == "nfcom")
NS = f"{{{c.NS}}}"
TP_AMB = {"homologacao": "2", "producao": "1", "simulacao": "2"}
#: Último dia sem letras e primeiro dia com elas, por ambiente (NT Conjunta 2025.001, cronograma).
VESPERA = {"homologacao": "2026-04-05", "producao": "2026-07-05"}
IMPLANTACAO = {"homologacao": "2026-04-06", "producao": "2026-07-06"}
JUSTIFICATIVA = "erro de faturamento do periodo"


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def _corpo(*, emitente: str = EMITENTE_NA_ENTRADA, dest: str | None = DESTINATARIO_NA_ENTRADA):
    corpo = NFCOM.corpo_v1(CNPJ=emitente)
    if dest is not None:
        corpo["documento"]["dest"].pop("CPF", None)
        corpo["documento"]["dest"]["CNPJ"] = dest
    return corpo


def _meia_noite_e_um(dia: str) -> str:
    """Dia de Brasília escrito em UTC: 03h01Z ainda é (ou já é) o dia `dia` no fuso da regra."""
    return f"{dia}T03:01:00+00:00"


def _onze_da_noite(dia: str) -> str:
    """23h59 de Brasília: em UTC já é o dia seguinte, mas o que vale é a data de Brasília."""
    return f"{dia}T23:59:00-03:00"


async def _tenant(cliente, sessao_db, ambiente: str = "homologacao") -> dict:
    escopos = ("leitura", "emissao", "producao")
    tenant = await c.tenant_nfcom(cliente, sessao_db, escopos=escopos)
    pfx = gerar_pfx(cnpj=EMITENTE)
    enviado = await cliente.post(
        "/v1/me/certificados",
        files={"arquivo": ("c.pfx", pfx, "application/x-pkcs12")},
        data={"senha": SENHA.decode(), "apelido": "a1-alfa"},
        headers=tenant["cabecalho"],
    )
    assert enviado.status_code in (200, 201), enviado.text
    await c.cadastrar_endpoints(sessao_db, ambiente=TP_AMB[ambiente])
    if ambiente == "producao":
        await _producao(sessao_db, tenant, ["nfcom"])
    return {**tenant, "cert_der": certificado_der(pfx, SENHA.decode())}


def _autorizador(transporte_falso, tp_amb: str) -> list[str]:
    enviados: list[str] = []
    NFCOM.autorizador(
        transporte_falso,
        enviados=enviados,
        recepcao=lambda corpo: NFCOM.ret_autorizacao(c.chave_do_envio(corpo), tp_amb=tp_amb),
        evento=lambda corpo: _retorno(NFCOM, corpo, tp_amb=tp_amb),
    )
    return enviados


async def _nada_gravado(sessao_db) -> None:
    for tabela in (FiscalDocument, NumeracaoIdentidade, DocumentoV2):
        assert list(await sessao_db.scalars(select(tabela))) == [], tabela.__tablename__


# ---------------------------------------------------------------------------------------- a regra


@pytest.mark.parametrize("parte", ["emitente", "dest"])
@pytest.mark.parametrize(
    ("ambiente", "momento", "aceito"),
    [
        ("homologacao", _onze_da_noite("2026-04-05"), False),
        ("homologacao", _meia_noite_e_um("2026-04-06"), True),
        ("simulacao", _onze_da_noite("2026-04-05"), False),
        ("simulacao", _meia_noite_e_um("2026-04-06"), True),
        ("producao", _onze_da_noite("2026-07-05"), False),
        ("producao", _meia_noite_e_um("2026-07-06"), True),
    ],
)
def test_so_vale_a_partir_da_implantacao_no_ambiente(parte, ambiente, momento, aceito) -> None:
    corpo = (
        _corpo(dest=None) if parte == "emitente" else _corpo(emitente=CNPJ)
    )  # uma ponta com letras de cada vez
    emitente = EmitenteNFComIn.model_validate(corpo["emitente"])
    documento = DocumentoNFComIn.model_validate(corpo["documento"])
    quando = datetime.fromisoformat(momento).astimezone(v1.FUSO_BRASILIA)

    if aceito:
        assert conferir(emitente, documento, dh_emissao=quando, ambiente=ambiente).vNF == 10000
        return
    with pytest.raises(ErroDeCliente) as recusa:
        conferir(emitente, documento, dh_emissao=quando, ambiente=ambiente)
    assert recusa.value.codigo is CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO
    assert "NFCom" in str(recusa.value.detalhe)


@pytest.mark.parametrize("ambiente", ["homologacao", "producao"])
def test_cnpj_so_com_digitos_nao_tem_data(ambiente) -> None:
    corpo = _corpo(emitente=CNPJ, dest=None)
    totais = conferir(
        EmitenteNFComIn.model_validate(corpo["emitente"]),
        DocumentoNFComIn.model_validate(corpo["documento"]),
        dh_emissao=datetime.fromisoformat("2026-01-15T10:00:00-03:00"),
        ambiente=ambiente,
    )
    assert totais.vNF == 10000


# ---------------------------------------------------------------------------------------- as rotas


@pytest.mark.parametrize("ambiente", ["homologacao", "producao"])
async def test_v1_recusa_na_vespera_sem_gastar_numero_e_fecha_o_ciclo_na_implantacao(
    cliente, sessao_db, transporte_falso, ambiente
) -> None:
    tp_amb = TP_AMB[ambiente]
    tenant = await _tenant(cliente, sessao_db, ambiente)
    cabecalho = tenant["cabecalho"]
    enviados = _autorizador(transporte_falso, tp_amb)
    if ambiente == "homologacao":  # a rota que só gera e assina não tem produção
        gerada = await cliente.post(
            "/v1/nfcom",
            json={**_corpo(), "dhEmi": f"{VESPERA[ambiente]}T10:00:00-03:00"},
            headers=cabecalho,
        )
        assert gerada.status_code == 422, gerada.text
        assert gerada.json().get("codigo") == "CNPJ_ALFANUMERICO_NAO_ACEITO", gerada.text

    async def emitir(dia: str, chave: str, **extra):
        return await cliente.post(
            "/v1/nfcom/emitir",
            json={**_corpo(), "dhEmi": f"{dia}T10:00:00-03:00", "ambiente": ambiente, **extra},
            headers=com_chave(cabecalho, chave),
        )

    cedo = {
        "emitir": await emitir(VESPERA[ambiente], "cedo-normal"),
        "offline": await emitir(
            VESPERA[ambiente],
            "cedo-offline",
            tipo_emissao="2",
            contingencia={
                "dh_cont": f"{VESPERA[ambiente]}T09:30:00-03:00",
                "justificativa": "queda do link com o autorizador",
            },
        ),
    }
    for caminho, resposta in cedo.items():
        assert resposta.status_code == 422, (caminho, resposta.text)
        assert resposta.json().get("codigo") == "CNPJ_ALFANUMERICO_NAO_ACEITO", (
            caminho,
            resposta.text,
        )
    assert enviados == []
    await _nada_gravado(sessao_db)

    emitida = await emitir(IMPLANTACAO[ambiente], "na-implantacao")
    assert emitida.status_code == 200 and emitida.json()["autorizado"] is True, emitida.text
    chave = emitida.json()["chave"]
    assert (cnpj_da_chave(chave), chave_valida(chave)) == (EMITENTE, True)
    assert emitida.json()["numero"] == 1
    gravada = (await sessao_db.scalars(select(FiscalDocument))).one()
    xml = etree.fromstring(gravada.xml_assinado.encode())
    assert erros_xsd(gravada.xml_assinado.encode(), "nfcom-1.00/nfcom_v1.00.xsd") == []
    assert xml.findtext(f".//{NS}emit/{NS}CNPJ") == EMITENTE
    assert xml.findtext(f".//{NS}dest/{NS}CNPJ") == DESTINATARIO
    qr = xml.findtext(f".//{NS}qrCodNFCom")
    assert qr is not None and qr.endswith(f"?chNFCom={chave}&tpAmb={tp_amb}")
    pdf = await cliente.get(f"/v1/nfcom/{chave}/danfecom", headers=cabecalho)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF"), pdf.text

    vinculada = await cliente.post(
        f"/v1/nfcom/{chave}/vincular-pagamento",
        json={"pgto": {**PGTO, "CNPJReceb": DESTINATARIO_NA_ENTRADA}},
        headers=cabecalho,
    )
    assert vinculada.status_code == 200 and vinculada.json()["comprovado"] is True, vinculada.text
    cancelada = await cliente.post(
        f"/v1/nfcom/{chave}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cabecalho
    )
    assert cancelada.status_code == 200 and cancelada.json()["comprovado"] is True, cancelada.text
    assert enviados == ["recepcao", "evento", "evento"]
    eventos = {e.tipo_evento: e for e in await sessao_db.scalars(select(NfeEvento))}
    assert sorted(eventos) == ["110111", "110300"]
    for registro in eventos.values():
        assert erros_xsd(registro.xml_evento.encode(), "nfcom-1.00/eventoNFCom_v1.00.xsd") == []
        evento = etree.fromstring(registro.xml_evento.encode())
        assert evento.findtext(f".//{NS}infEvento/{NS}CNPJ") == EMITENTE
        assert evento.findtext(f".//{NS}chNFCom") == chave
    recebedor = etree.fromstring(eventos["110300"].xml_evento.encode())
    assert recebedor.findtext(f".//{NS}CNPJReceb") == DESTINATARIO


async def test_v2_recusa_na_vespera_e_fecha_o_ciclo_na_implantacao(
    cliente, sessao_db, transporte_falso
) -> None:
    """Só homologação: o v2 ainda não transmite em produção (ONB-106)."""
    ambiente = "homologacao"
    tenant = await _tenant(cliente, sessao_db)
    enviados = _autorizador(transporte_falso, TP_AMB[ambiente])

    async def emitir(dia: str):
        corpo = NFCOM.pedido_v2(
            ambiente=ambiente, dhEmi=f"{dia}T10:00:00-03:00", emitente=_corpo()["emitente"]
        )
        corpo["documento"] = _corpo()["documento"]
        resposta = await cliente.post(
            "/v2/nfcom/documentos",
            json=corpo,
            headers=com_chave(tenant["cabecalho"], corpo["referencia"]),
        )
        return f"/v2/nfcom/documentos/{corpo['referencia']}", resposta

    _, cedo = await emitir(VESPERA[ambiente])
    assert cedo.status_code == 422, cedo.text
    assert cedo.json()["codigo"] == "CNPJ_ALFANUMERICO_NAO_ACEITO"
    assert enviados == []
    await _nada_gravado(sessao_db)

    rota, emitida = await emitir(IMPLANTACAO[ambiente])
    assert emitida.json()["estado"] == "autorizado", emitida.text
    assert cnpj_da_chave(emitida.json()["chave"]) == EMITENTE
    cancelada = await cliente.post(
        f"{rota}/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "c" * 32,
            "dados": {"justificativa": JUSTIFICATIVA},
        },
        headers=tenant["cabecalho"],
    )
    assert cancelada.status_code in (200, 201), cancelada.text
    lida = await cliente.get(rota, headers=tenant["cabecalho"])
    assert lida.json()["estado"] == "cancelado", lida.text


# ------------------------------------------------------------------ chave com letras fora da rota comum


async def test_offline_assina_a_chave_com_letras_no_qr_code(
    cliente, sessao_db, transporte_falso
) -> None:
    """MOC §9.2.2: `sign` é o RSA-SHA1 dos 44 caracteres da chave, letras incluídas."""
    tenant = await _tenant(cliente, sessao_db)
    enviados = _autorizador(transporte_falso, "2")
    resposta = await cliente.post(
        "/v1/nfcom/emitir",
        json={**_corpo(), "dhEmi": "2026-12-11T10:00:00-03:00", **OFFLINE},
        headers=com_chave(tenant["cabecalho"]),
    )
    assert resposta.status_code == 200 and resposta.json()["contingencia"], resposta.text
    chave = resposta.json()["chave"]
    assert (cnpj_da_chave(chave), enviados) == (EMITENTE, [])
    gravada = (await sessao_db.scalars(select(FiscalDocument))).one()
    qr = etree.fromstring(gravada.xml_assinado.encode()).findtext(f".//{NS}qrCodNFCom")
    url, sign = (qr or "").split("&sign=")
    assert url.endswith(f"?chNFCom={chave}&tpAmb=2")
    x509.load_der_x509_certificate(tenant["cert_der"]).public_key().verify(
        base64.b64decode(sign),
        chave.encode("ascii"),
        padding.PKCS1v15(),
        hashes.SHA1(),  # nosec B303 - o manual fixa RSA-SHA1
    )


def _chave_anterior(cnpj: str) -> str:
    base = f"432611{cnpj}62001000000007101234567"
    return base + calcular_dv(base)


@pytest.mark.parametrize("finalidade", ["3", "4"], ids=["substituicao", "ajuste"])
@pytest.mark.parametrize("do_mesmo", [True, False], ids=["mesmo-emitente", "outro-emitente"])
def test_chave_referenciada_com_letras(finalidade, do_mesmo) -> None:
    """G47/G53 (substituição) e G59/G64 (ajuste): a chave entra em minúscula e tem de ser do mesmo emitente."""
    corpo = _corpo()
    documento = corpo["documento"]
    documento["ide"]["finNFCom"] = finalidade
    chave = _chave_anterior(EMITENTE if do_mesmo else DESTINATARIO).lower()
    if finalidade == "3":
        documento["gSub"] = {"chNFCom": chave, "motSub": "01"}
    else:
        documento["det"][0].update({"chNFComAnt": chave, "nItemAnt": "1"})
        del documento["gFat"]

    def confere():
        return conferir(
            EmitenteNFComIn.model_validate(corpo["emitente"]),
            DocumentoNFComIn.model_validate(documento),
            dh_emissao=datetime.fromisoformat("2026-12-15T10:00:00-03:00"),
            ambiente="producao",
        )

    # A forma do leiaute (maiúscula) é a que vai ao XML.
    lido = DocumentoNFComIn.model_validate(documento)
    no_xml = lido.gSub.chNFCom if lido.gSub is not None else lido.det[0].chNFComAnt
    assert no_xml == chave.upper()
    if do_mesmo:
        assert confere().vNF == 10000
        return
    with pytest.raises(ErroDeCliente) as erro:
        confere()
    regra = {"3": "G53", "4": "G64"}[finalidade]
    assert [d["regra"][:3] for d in erro.value.extras["detalhes"]] == [regra]


def test_nota_em_papel_substituida_aceita_o_cnpj_com_letras() -> None:
    corpo = _corpo()
    corpo["documento"]["ide"]["finNFCom"] = "3"
    corpo["documento"]["gSub"] = {
        "motSub": "01",
        "gNF": {
            "CNPJ": EMITENTE_NA_ENTRADA,
            "mod": "21",
            "serie": "001",
            "nNF": "7",
            "CompetEmis": "202611",
        },
    }
    documento = DocumentoNFComIn.model_validate(corpo["documento"])
    assert documento.gSub is not None and documento.gSub.gNF is not None
    assert documento.gSub.gNF.CNPJ == EMITENTE
    conferir(
        EmitenteNFComIn.model_validate(corpo["emitente"]),
        documento,
        dh_emissao=datetime.fromisoformat("2026-12-15T10:00:00-03:00"),
        ambiente="producao",
    )
