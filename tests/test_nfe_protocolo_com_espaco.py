"""Espaço em branco nos campos do `infProt` não muda o desfecho da nota: `digVal` é `xs:base64Binary` (`DigestValueType`,
`xmldsig-core-schema_v1.01.xsd`), em que espaço e quebra de linha não têm significado. `tpAmb`, `chNFe`, `nProt` e `cStat`
são `xs:string` com `whiteSpace="preserve"` (`tiposBasico_v4.00.xsd`), que com espaço em volta o XSD recusa: o motor os lê e
confere sem ele. O `protNFe` é guardado como veio.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable

import pytest
from app.contrato_v2.prova import extrair_prova
from app.core.resiliencia import registro_padrao
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.nfe import veredito
from app.nfe.nfeproc_verificacao import NfeProcInvalido, inf_prot_de
from app.nfe.reconciliacao import cstat_da_prova, digest_assinado
from app.nfe.validacao import ErroValidacaoNFe
from lxml import etree
from sqlalchemy import select

from tests.contingencia_v2_comum import chave_de, corpo_em_contingencia, emitir, rota
from tests.contrato_v2_comum import situacao
from tests.test_contingencia_nfce import _offline
from tests.test_contingencia_nfe import CONTINGENCIA
from tests.test_nfe_autorizada_com_alerta import (
    NS,
    OUTRA_CHAVE,
    _corpo,
    _digest,
    _envelope,
    autoriza,
    protocolo_120,
    sefaz,
)
from tests.test_nfe_autorizada_com_alerta_v1 import _emitir, _endpoint_do_recibo, _reconciliar
from tests.test_v2_chave_cedida_contingencia import (
    EPEC,
    OFFLINE,
    _acionar,
    _conferir_devolvida,
    _reemitida,
    _worker,
)

__all__ = ["sefaz"]

VOLTA = "\r\n\t {} \n"
DIGVAL = {
    "digval-em-volta": lambda valor: VOLTA.format(valor),
    "digval-no-meio": lambda valor: f"{valor[:9]}\n{valor[9:20]} {valor[20:]}",
}
VAZIO = {"digval-vazio": lambda _valor: "", "digval-so-espaco": lambda _valor: "\n  "}
OUTROS = {f"{tag}-em-volta": VOLTA.format for tag in ("tpAmb", "chNFe", "nProt", "cStat")}
NA_CONSULTA = {**DIGVAL, **OUTROS}
NO_ENVIO = {**NA_CONSULTA, **VAZIO}
#: O espaço que não é do XML (U+00A0) não some: o valor não é base64.
INVALIDOS = {
    "digval-nao-base64": lambda _valor: "nao e base64!",
    "digval-nbsp": lambda valor: f"&#160;{valor}",
}
EMISSOES = [("nfce", "1"), ("nfe", "1"), ("nfe", "7"), ("nfce", "9"), ("nfe", "4")]


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def espacado(caso: str, prot: str) -> str:
    """O `protNFe` com o campo do caso trocado."""
    trocar: Callable[[str], str] = {**NO_ENVIO, **INVALIDOS}[caso]
    tag = "digVal" if caso.startswith("digval") else caso.removesuffix("-em-volta")
    inicio, inf = prot.split("<infProt", 1)
    trocado, vezes = re.subn(
        f"<{tag}>([^<]+)</{tag}>", lambda m: f"<{tag}>{trocar(m[1])}</{tag}>", inf, count=1
    )
    assert vezes == 1
    return f"{inicio}<infProt{trocado}"


def _recebe(sefaz, caso: str, cstat: str = "120") -> None:
    def responder(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return espacado(caso, autoriza(cstat=cstat)(corpo).decode()).encode()

    sefaz.envio = responder


def _consulta(sefaz, caso: str | None) -> None:
    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]))
        return situacao(chave, cstat="120", protocolo=espacado(caso, prot) if caso else prot)

    sefaz.consulta = responder


def recibo_do_lote(sefaz, trocar: Callable[[str], str]):
    """O autorizador que recebe a nota em lote (105) e a autoriza no recibo, com o `protNFe` que `trocar` devolve."""

    async def lote(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"<consReciNFe" not in corpo:
            sefaz.recebidas[chave_de(corpo)] = corpo
            return _envelope(
                f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cStat>105</cStat>'
                "<xMotivo>Lote em processamento</xMotivo><nRec>123456789012345</nRec></retEnviNFe>"
            )
        ((chave, enviado),) = sefaz.recebidas.items()
        return _envelope(
            f'<retConsReciNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            "<nRec>123456789012345</nRec><cStat>104</cStat><xMotivo>Lote processado</xMotivo>"
            "<cUF>52</cUF><dhRecbto>2026-12-02T10:00:00-03:00</dhRecbto>"
            f"{trocar(protocolo_120(chave, _digest(enviado)))}</retConsReciNFe>"
        )

    return lote


async def _emitida(cliente, tenant, modelo: str, tp_emis: str) -> str:
    corpo = _corpo(modelo) if tp_emis == "1" else corpo_em_contingencia(modelo, tp_emis)
    await emitir(cliente, tenant, modelo, corpo)
    return corpo["referencia"]


async def _conferir_prova(sefaz, dados: dict, *, com_digval: bool, cstat: str = "120") -> None:
    ((chave, enviado),) = sefaz.recebidas.items()
    assert dados["estado"] == "autorizado", dados
    assert dados["prova"]["digVal"] == (_digest(enviado) if com_digval else None)
    assert [dados["prova"][campo] for campo in ("chave", "nProt", "tpAmb", "cStat")] == [
        chave,
        "152260000000001",
        "2",
        cstat,
    ]


@pytest.mark.parametrize("caso", NO_ENVIO)
@pytest.mark.parametrize(("modelo", "tp_emis"), EMISSOES)
async def test_no_envio_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, caso
) -> None:
    cstat = "100" if tp_emis == "1" else "120"
    _recebe(sefaz, caso, cstat)
    ref = await _emitida(cliente, tenant_pronto, modelo, tp_emis)
    if tp_emis in ("4", "9"):
        await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    await _conferir_prova(sefaz, lida, com_digval=caso not in VAZIO, cstat=cstat)
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert documento.protocolo == "152260000000001"
    assert sefaz.quantas("envio") == 1
    # O XML autorizado guarda o `protNFe` como veio, com o espaço.
    ((chave, enviado),) = sefaz.recebidas.items()
    veio = etree.fromstring(
        espacado(caso, protocolo_120(chave, _digest(enviado), cstat=cstat))
        .replace("<protNFe", f'<protNFe xmlns="{NS}"', 1)
        .encode()
    )
    guardado = etree.fromstring(documento.xml_autorizado.encode())
    for tag in ("digVal", "tpAmb", "chNFe", "nProt", "cStat"):
        caminho = f"{{{NS}}}infProt/{{{NS}}}{tag}"
        assert guardado.findtext(f"{{{NS}}}protNFe/{caminho}") == veio.findtext(caminho)


@pytest.mark.parametrize("caso", NO_ENVIO)
@pytest.mark.parametrize(("modelo", "tp_emis"), [("nfce", "9"), ("nfe", "4")])
async def test_no_envio_do_worker_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, modelo, tp_emis, caso
) -> None:
    _recebe(sefaz, caso)
    ref = await _emitida(cliente, tenant_pronto, modelo, tp_emis)
    feito = await _worker(sefaz, modelo)
    assert feito["autorizadas"] == 1, feito
    lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    await _conferir_prova(sefaz, lida, com_digval=caso not in VAZIO)


@pytest.mark.parametrize("caso", NO_ENVIO)
@pytest.mark.parametrize("como", ["nfce-1", "nfe-1", "nfe-7", "nfce-9"])
async def test_v1_no_envio_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, como, caso
) -> None:
    _recebe(sefaz, caso)
    if como == "nfce-9":
        cabecalho = {**tenant_pronto["cabecalho"], "Idempotency-Key": "espaco-v1-0001"}
        emitida = await cliente.post("/v1/nfce/emitir", json=_offline(), headers=cabecalho)
        dados = (
            await cliente.post(
                f"/v1/contingencia/{emitida.json()['chave']}/transmitir",
                headers=tenant_pronto["cabecalho"],
            )
        ).json()
        assert dados["autorizado"] is True, dados
        return
    extra = {"tipo_emissao": "7", "contingencia": CONTINGENCIA} if como == "nfe-7" else {}
    dados = (await _emitir(cliente, tenant_pronto, como[:-2], **extra)).json()
    assert (dados["autorizada"], dados["cstat"], dados["protocolo"]) == (
        True,
        "120",
        "152260000000001",
    )


@pytest.mark.parametrize("caso", INVALIDOS)
@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_digval_que_nao_e_base64_continua_divergencia(
    cliente, tenant_pronto, sefaz, modelo, caso
) -> None:
    _recebe(sefaz, caso)
    ref = await _emitida(cliente, tenant_pronto, modelo, "1")
    lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    assert lida["estado"] == "situacao_incerta"


# --------------------------------------------------------------------------------------- consulta e recibo do lote


@pytest.mark.parametrize("caso", NA_CONSULTA)
@pytest.mark.parametrize(("modelo", "tp_emis"), EMISSOES)
async def test_na_consulta_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, modelo, tp_emis, caso
) -> None:
    sefaz.envio = sefaz.recebe_e_cai
    ref = await _emitida(cliente, tenant_pronto, modelo, tp_emis)
    if tp_emis in ("4", "9"):
        await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
    _consulta(sefaz, caso)
    lida = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    await _conferir_prova(sefaz, lida, com_digval=True)


@pytest.mark.parametrize("caso", VAZIO)
@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_na_consulta_o_digval_vazio_e_ausente_e_nada_e_decidido(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, caso
) -> None:
    sefaz.envio = sefaz.recebe_e_cai
    ref = await _emitida(cliente, tenant_pronto, modelo, "1")
    _consulta(sefaz, caso)
    await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")
    estado = select(DocumentoV2.estado).where(DocumentoV2.referencia == ref)
    assert await sessao_db.scalar(estado) == "situacao_incerta"
    assert await sessao_db.scalar(select(FiscalDocument.xml_autorizado)) is None
    _consulta(sefaz, None)
    lida = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert lida["estado"] == "autorizado"


@pytest.mark.parametrize("caso", NA_CONSULTA)
@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_v1_na_reconciliacao_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, modelo, caso
) -> None:
    def sem_prova(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return autoriza(nprot="")(corpo)

    sefaz.envio = sem_prova
    chave = (await _emitir(cliente, tenant_pronto, modelo)).json()["chave"]
    _consulta(sefaz, caso)
    certa = (await _reconciliar(cliente, tenant_pronto, modelo, chave)).json()
    assert (certa["autorizada"], certa["cstat"]) == (True, "120"), certa


async def test_v1_consulta_desta_chave_com_o_protocolo_de_outra_nao_decide(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = autoriza(nprot="")
    chave = (await _emitir(cliente, tenant_pronto, "nfe")).json()["chave"]
    de_outra = protocolo_120(OUTRA_CHAVE, "A" * 27 + "=")
    sefaz.consulta = lambda _corpo: situacao(chave, cstat="120", protocolo=de_outra)
    resposta = await _reconciliar(cliente, tenant_pronto, "nfe", chave)
    assert (resposta.status_code, resposta.json()["codigo"]) == (422, "PEDIDO_INVALIDO")
    assert "outra chave" in resposta.text
    assert await sessao_db.scalar(select(FiscalDocument.xml_autorizado)) is None


@pytest.mark.parametrize("caso", DIGVAL)
@pytest.mark.parametrize("cenario", [OFFLINE, EPEC], ids=["9", "4"])
@pytest.mark.parametrize("quem", ["reconsultar-b", "worker", "v1-reconciliar"])
async def test_a_dona_da_assinatura_e_achada_com_o_digval_espacado(
    cliente, tenant_pronto, sefaz, sessao_db, cenario, quem, caso
) -> None:
    modelo, tp_emis = cenario
    achados = await _reemitida(cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, tp_emis)
    _consulta(sefaz, caso)
    await _acionar(quem, cliente, tenant_pronto, sefaz, modelo, *achados)
    await _conferir_devolvida(cliente, tenant_pronto, sefaz, modelo, *achados)


@pytest.mark.parametrize("caso", NA_CONSULTA)
async def test_no_recibo_do_lote_o_espaco_nao_muda_a_autorizacao(
    cliente, tenant_pronto, sefaz, sessao_db, transporte_falso, caso
) -> None:
    await _endpoint_do_recibo(sessao_db)
    transporte_falso["impl"] = recibo_do_lote(sefaz, lambda prot: espacado(caso, prot))
    await _emitir(cliente, tenant_pronto, "nfe")
    recibo = await cliente.post(
        "/v1/nfe/recibos/123456789012345?uf=GO", headers=tenant_pronto["cabecalho"]
    )
    assert recibo.json()["documentos_atualizados"] == 1, recibo.text
    assert await sessao_db.scalar(select(FiscalDocument.protocolo)) == "152260000000001"


def test_o_digest_da_nota_e_o_cstat_gravado_saem_sem_espaco() -> None:
    """O `DigestValue` da assinatura tem o mesmo tipo do `digVal`: o espaço pode estar em qualquer dos dois."""
    xml = (
        '<NFe><Signature xmlns="http://www.w3.org/2000/09/xmldsig#"><SignedInfo><Reference>'
        "<DigestValue>\n AB\nC= </DigestValue></Reference></SignedInfo></Signature></NFe>"
    )
    assert (digest_assinado(xml), digest_assinado(None)) == ("ABC=", None)
    for cstat, esperado in (("\n 120 ", "120"), (" ", "")):
        proc = f"<nfeProc><infProt><cStat>{cstat}</cStat></infProt></nfeProc>"
        assert cstat_da_prova(FiscalDocument(xml_autorizado=proc)) == esperado


# ------------------------------------------------------------------------------ o campo é o filho direto e único


FORA_DE_LUGAR = [
    pytest.param(como, tag, id=f"{como}-{tag}")
    for como in (
        "aninhado",
        "repetido",
        "aninhado-a-mais",
        "errado-depois-de-comentario",
        "errado-em-elemento-filho",
        "vazio-e-outro-errado",
        "so-comentario",
        "outro-namespace",
    )
    for tag in ("digVal", "tpAmb", "chNFe", "nProt", "cStat")
] + [pytest.param("dois-infprot", "infProt", id="dois-infprot")]


#: Um valor que não é o da nota, com a forma do campo; no `nProt`, a forma é a única conferência.
ERRADO = {
    "digVal": "A" * 27 + "=",
    "tpAmb": "1",
    "chNFe": OUTRA_CHAVE,
    "nProt": " ",
    "cStat": "104",
}


def _fora_de_lugar(como: str, tag: str, prot: str) -> str:
    if como == "dois-infprot":
        inf = re.search(r"<infProt.*</infProt>", prot, re.DOTALL)
        assert inf
        return prot.replace(inf[0], inf[0] * 2)
    inicio, inf_prot = prot.split("<infProt", 1)
    campo = re.search(f"<{tag}>[^<]*</{tag}>", inf_prot)
    assert campo
    novo = {
        "aninhado": f"<outro>{campo[0]}</outro>",
        "repetido": campo[0] * 2,
        "aninhado-a-mais": f"{campo[0]}<outro>{campo[0]}</outro>",
        "errado-depois-de-comentario": f"<{tag}><!-- c -->{ERRADO[tag]}</{tag}>",
        "errado-em-elemento-filho": f"<{tag}><outro>{ERRADO[tag]}</outro></{tag}>",
        "vazio-e-outro-errado": f"<{tag}/><{tag}>{ERRADO[tag]}</{tag}>",
        "so-comentario": f"<{tag}><!-- {ERRADO[tag]} --></{tag}>",
        "outro-namespace": f'<{tag} xmlns="urn:outro">{ERRADO[tag]}</{tag}>',
    }[como]
    return f"{inicio}<infProt{inf_prot.replace(campo[0], novo, 1)}"


@pytest.mark.parametrize(("como", "tag"), FORA_DE_LUGAR)
@pytest.mark.parametrize(
    ("modelo", "onde"),
    [("nfce", "envio"), ("nfe", "envio"), ("nfce", "consulta"), ("nfe", "consulta")],
)
async def test_campo_aninhado_ou_repetido_nunca_autoriza_nem_rejeita(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, onde, como, tag
) -> None:
    def no_envio(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return _fora_de_lugar(como, tag, autoriza()(corpo).decode()).encode()

    def na_consulta(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]))
        return situacao(chave, cstat="120", protocolo=_fora_de_lugar(como, tag, prot))

    sefaz.envio = no_envio if onde == "envio" else sefaz.recebe_e_cai
    ref = await _emitida(cliente, tenant_pronto, modelo, "1")
    if onde == "consulta":
        sefaz.consulta = na_consulta
        (chave,) = sefaz.recebidas
        # O XSD da resposta a recusa; aqui importa só o que ficou gravado.
        with contextlib.suppress(ErroValidacaoNFe):
            await _reconciliar(cliente, tenant_pronto, modelo, chave)
    estado = select(DocumentoV2.estado).where(DocumentoV2.referencia == ref)
    assert await sessao_db.scalar(estado) == "situacao_incerta"
    assert await sessao_db.scalar(select(FiscalDocument.xml_autorizado)) is None


@pytest.mark.parametrize(
    ("miolo", "esperado"),
    [
        ("", None),
        ("<digVal/>", None),
        ("<digVal> A B= </digVal>", "AB="),
        ("<digVal>AB=</digVal><digVal>AB=</digVal>", ""),
        ("<digVal>AB=</digVal><x><digVal>AB=</digVal></x>", ""),
        ("<x><digVal>AB=</digVal></x>", ""),
        ("<digVal><!-- c -->AB=</digVal>", "AB="),
        ("<digVal>A<!-- c -->B=</digVal>", "AB="),
        ("<digVal><!-- c --></digVal>", ""),
        ("<digVal><?p AB=?></digVal>", ""),
        ('<digVal xmlns="urn:outro">AB=</digVal>', ""),
        ('<digVal xmlns="">AB=</digVal>', ""),
        ('<digVal>AB=</digVal><digVal xmlns="urn:outro">AB=</digVal>', ""),
        ("<digVal><x>AB=</x></digVal>", ""),
        ("<digVal>AB=<x/></digVal>", ""),
        ("<digVal/><digVal>AB=</digVal>", ""),
    ],
)
def test_leitura_do_campo_do_infprot(miolo, esperado) -> None:
    inf = etree.fromstring(f'<infProt xmlns="{NS}">{miolo}</infProt>')
    assert veredito.texto_do_protocolo(inf, "digVal") == esperado
    proc = f'<nfeProc xmlns="{NS}"><infProt>{miolo}</infProt></nfeProc>'
    assert extrair_prova(proc)["digVal"] == (esperado or None)


@pytest.mark.parametrize("troca", ["cstat-104", "sem-nprot"])
@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_na_consulta_o_infprot_que_nao_autoriza_nao_vale_pelo_cstat_de_fora(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, troca
) -> None:
    """O retorno diz 120, e o protocolo dentro dele, não: a mesma exigência do envio."""
    sefaz.envio = sefaz.recebe_e_cai
    ref = await _emitida(cliente, tenant_pronto, modelo, "1")

    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        prot = protocolo_120(
            chave,
            _digest(sefaz.recebidas[chave]),
            cstat="104" if troca == "cstat-104" else "120",
        )
        if troca == "sem-nprot":
            prot = re.sub("<nProt>[^<]+</nProt>", "", prot)
        return situacao(chave, cstat="120", protocolo=prot)

    sefaz.consulta = responder
    resposta = await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")
    assert (resposta.status_code, resposta.json()["codigo"]) == (504, "AUTORIZADOR_INACESSIVEL")
    assert await sessao_db.scalar(select(FiscalDocument.xml_autorizado)) is None


@pytest.mark.parametrize("comentario", ["15226<!-- c -->0000000001", "<!-- c -->152260000000001"])
async def test_na_consulta_o_nprot_cortado_por_comentario_e_gravado_inteiro(
    cliente, tenant_pronto, sefaz, sessao_db, comentario
) -> None:
    sefaz.envio = sefaz.recebe_e_cai
    ref = await _emitida(cliente, tenant_pronto, "nfce", "1")

    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]))
        prot = re.sub("<nProt>[^<]+</nProt>", f"<nProt>{comentario}</nProt>", prot)
        return situacao(chave, cstat="120", protocolo=prot)

    sefaz.consulta = responder
    lida = (await rota(cliente, tenant_pronto, "nfce", ref, "/reconsultar")).json()
    assert (lida["estado"], lida["prova"]["nProt"]) == ("autorizado", "152260000000001")
    assert await sessao_db.scalar(select(FiscalDocument.protocolo)) == "152260000000001"


@pytest.mark.parametrize("quantos", [0, 2])
def test_protocolo_sem_um_infprot_so_nao_e_lido(quantos) -> None:
    with pytest.raises(NfeProcInvalido, match="infProt"):
        inf_prot_de(f'<protNFe xmlns="{NS}">{"<infProt/>" * quantos}</protNFe>'.encode())
