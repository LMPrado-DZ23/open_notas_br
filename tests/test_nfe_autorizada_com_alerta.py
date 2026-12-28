"""`cStat` 120, "Autorizado o uso da NF-e, com alerta" (NT 2026.002 v1.11, §2, pp. 4 a 6), pela rota, com PostgreSQL real e
o autorizador dublê: é autorização como o 100 e o 150, na NF-e e na NFC-e, e os alertas do `protNFe` (até 5) chegam ao
cliente sem mudar a decisão.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Sequence

import pytest
from app.api.v2 import documentos
from app.contingencia import servico as contingencia
from app.contrato_v2 import numeracao, simulador
from app.core.resiliencia import registro_padrao
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument
from app.db.session import obter_sessionmaker
from lxml import etree
from sqlalchemy import func, select, update

from tests.contingencia_v2_comum import (
    NS,
    NS_DSIG,
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cancelamento,
    chave_de,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    epec,
    prot_nfe,
    recusa,
    rota,
)
from tests.contrato_v2_comum import _envelope, pedido, pedido_nfce, situacao
from tests.golden_pdf import colapsar, texto_normalizado
from tests.nfe_comum import tenant_com_escopo

ALERTA_172 = "Alerta: Situação do CNPJ destinatário inabilitado no momento da autorização"
CINCO = tuple((str(170 + n), f"Alerta do teste {n}") for n in range(5))


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def sefaz(tenant_pronto, transporte_falso, sessao_db) -> Autoridade:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    return autoridade


def _grupos(alertas: Sequence[tuple[str | None, str]]) -> str:
    return "".join(
        (f"<cMsg>{codigo}</cMsg>" if codigo else "") + f"<xMsg>{texto}</xMsg>"
        for codigo, texto in alertas
    )


def protocolo_120(
    chave: str,
    digest: str,
    alertas: Sequence[tuple[str | None, str]] = (),
    *,
    cstat: str = "120",
    nprot: str = "152260000000001",
) -> str:
    return (
        prot_nfe(chave, digest, nprot=nprot)
        .replace("<cStat>100</cStat>", f"<cStat>{cstat}</cStat>")
        .replace("Autorizado o uso da NF-e", "Autorizado o uso da NF-e, com alerta")
        .replace("</infProt>", f"{_grupos(alertas)}</infProt>")
    )


def _digest(corpo: bytes) -> str:
    return etree.fromstring(corpo).findtext(f".//{{{NS_DSIG}}}DigestValue") or ""


def autoriza(
    alertas: Sequence[tuple[str | None, str]] = (), *, chave: str | None = None, **extra: str
) -> Callable[[bytes], bytes]:
    def responder(corpo: bytes) -> bytes:
        prot = protocolo_120(chave or chave_de(corpo), _digest(corpo), alertas, **extra)
        return _envelope(
            f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<cStat>104</cStat><xMotivo>Lote processado</xMotivo><cUF>52</cUF>{prot}</retEnviNFe>"
        )

    return responder


def consulta_120(
    sefaz: Autoridade, alertas: Sequence[tuple[str | None, str]] = (), **extra: str
) -> None:
    """A consulta de quem recebeu a nota: `retConsSitNFe` 120 com o `protNFe` e os alertas dele."""

    def responder(corpo: bytes) -> bytes:
        chave = chave_de(corpo)
        if chave not in sefaz.recebidas:
            return situacao(chave, cstat="217")
        prot = protocolo_120(chave, _digest(sefaz.recebidas[chave]), alertas, **extra)
        return situacao(chave, cstat="120", protocolo=prot)

    sefaz.consulta = responder


def _prova(dados: dict) -> str | None:
    """O `nProt` da prova: sem ele não há autorização a mostrar."""
    return dados["prova"] and dados["prova"]["nProt"]


def _corpo(modelo: str, **extra) -> dict:
    montar = pedido if modelo == "nfe" else pedido_nfce
    return montar(ambiente="homologacao", **extra)


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
@pytest.mark.parametrize(
    "alertas", [(), (("172", ALERTA_172),), CINCO], ids=["zero", "um", "cinco"]
)
async def test_autorizada_com_alerta_e_autorizada_e_os_alertas_chegam_ao_cliente(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, alertas
) -> None:
    """120 (NT 2026.002 v1.11, §2.1, p. 4): autorizada, com a prova e os alertas na emissão, na repetição e na leitura."""
    await com_webhook(cliente, tenant_pronto)
    sefaz.envio = autoriza(alertas)
    corpo = _corpo(modelo)

    emitida = await emitir(cliente, tenant_pronto, modelo, corpo)

    assert emitida.status_code == 201, emitida.text
    dados = emitida.json()
    assert (dados["estado"], dados["prova"]["cStat"]) == ("autorizado", "120")
    assert dados["prova"]["nProt"] == "152260000000001" and dados["rejeicao"] is None
    esperados = [(f"ALERTA_SEFAZ_{codigo}", texto) for codigo, texto in alertas]
    assert [(a["codigo"], a["mensagem"]) for a in dados["avisos"]] == esperados
    assert {(a["tag"], a["item"], a["obrigatorio_desde"]) for a in dados["avisos"]} == (
        {("protNFe/infProt/xMsg", None, None)} if alertas else set()
    )

    repetida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert repetida.status_code == 200 and repetida.json()["ja_existia"] is True
    assert repetida.json()["avisos"] == dados["avisos"]
    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    assert [(a["codigo"], a["mensagem"]) for a in lida["avisos"]] == esperados
    assert sefaz.quantas("envio") == 1
    assert await avisos(sessao_db, corpo["referencia"]) == [
        ("documento.estado_alterado", "autorizado")
    ]


# ------------------------------------------------------------- sem a prova: incerta, nunca autorizada nem rejeitada


def _lote_com(infprot: str) -> Callable[[bytes], bytes]:
    def responder(corpo: bytes) -> bytes:
        return _envelope(
            f'<retEnviNFe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS</verAplic>'
            f"<cStat>104</cStat><xMotivo>Lote processado</xMotivo><cUF>52</cUF>{infprot}</retEnviNFe>"
        )

    return responder


OUTRA_CHAVE = "52260111222333000181650010000009991000009990"
SEM_PROVA = {
    "120-sem-protocolo": lambda: autoriza((("172", ALERTA_172),), nprot=""),
    "120-de-outra-chave": lambda: autoriza(chave=OUTRA_CHAVE),
    "100-sem-protocolo": lambda: autoriza(cstat="100", nprot=""),
    "150-sem-protocolo": lambda: autoriza(cstat="150", nprot=""),
    "104-sem-o-da-nota": lambda: _lote_com(""),
}


@pytest.mark.parametrize("caso", SEM_PROVA)
@pytest.mark.parametrize(
    ("modelo", "tp_emis"), [("nfce", "1"), ("nfe", "1"), ("nfe", "7")], ids=["nfce", "nfe", "svc"]
)
async def test_autorizacao_sem_prova_fica_incerta_e_a_consulta_a_resolve(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, caso
) -> None:
    montar = SEM_PROVA[caso]()

    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return montar(corpo)

    sefaz.envio = recebe
    corpo = _corpo(modelo) if tp_emis == "1" else corpo_em_contingencia(modelo, tp_emis)

    incerta = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()

    assert (incerta["estado"], _prova(incerta)) == ("situacao_incerta", None)
    if tp_emis == "7":
        assert incerta["contingencia"]["situacao"] == "sem_confirmacao"
    # A venda não ganha outra nota, nem a mesma referência transmite de novo.
    outra = _corpo(modelo, substitui_referencia=corpo["referencia"])
    barrada = await emitir(cliente, tenant_pronto, modelo, outra)
    assert (barrada.status_code, barrada.json()["codigo"]) == (409, "TENTATIVA_ANTERIOR_NAO_FINAL")
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).json()[
        "estado"
    ] == "situacao_incerta"
    assert sefaz.quantas("envio") == 1

    consulta_120(sefaz, CINCO)
    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/reconsultar")).json()
    assert (lida["estado"], lida["prova"]["cStat"]) == ("autorizado", "120")
    assert [a["mensagem"] for a in lida["avisos"]] == [texto for _, texto in CINCO]
    assert sefaz.quantas("envio") == 1


def divergente(caso: str, cstat: str) -> Callable[[bytes], bytes]:
    """Autorização cujo `infProt` não é o da nota enviada: `digVal` de outro XML, outro ambiente ou nenhum."""
    padrao, troca = {
        "digval": (rb"<digVal>[^<]+</digVal>", b"<digVal>" + b"A" * 27 + b"=</digVal>"),
        "ambiente": (rb"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>"),
        "sem-ambiente": (rb"<tpAmb>2</tpAmb>", b""),
    }[caso]

    def responder(corpo: bytes) -> bytes:
        lote, inf = autoriza(cstat=cstat)(corpo).split(b"<infProt", 1)
        trocado, vezes = re.subn(padrao, troca, inf, count=1)
        assert vezes == 1
        return lote + b"<infProt" + trocado

    return responder


DIVERGENTES = [
    pytest.param(caso, cstat, id=f"{caso}-{cstat}")
    for caso in ("digval", "ambiente", "sem-ambiente")
    for cstat in ("100", "120", "150")
]


@pytest.mark.parametrize(("caso", "cstat"), DIVERGENTES)
@pytest.mark.parametrize(
    ("modelo", "tp_emis"), [("nfce", "1"), ("nfe", "1"), ("nfe", "7"), ("nfce", "9"), ("nfe", "4")]
)
async def test_protocolo_que_nao_e_o_da_nota_enviada_nao_autoriza_nem_rejeita(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis, caso, cstat
) -> None:
    """A resposta síncrona passa pela mesma conferência da consulta (`conferir_protocolo`)."""

    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return divergente(caso, cstat)(corpo)

    sefaz.envio = recebe
    corpo = _corpo(modelo) if tp_emis == "1" else corpo_em_contingencia(modelo, tp_emis)
    ref = corpo["referencia"]
    lida = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()
    if tp_emis in ("4", "9"):
        await rota(cliente, tenant_pronto, modelo, ref, "/regularizar")
        lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()

    esperado = "em_contingencia" if tp_emis in ("4", "9") else "situacao_incerta"
    assert (lida["estado"], _prova(lida)) == (esperado, None)
    if tp_emis != "1":
        assert lida["contingencia"]["situacao"] == "sem_confirmacao"
    documento = await sessao_db.scalar(select(FiscalDocument))
    assert (documento.protocolo, documento.xml_autorizado) == (None, None)

    consulta_120(sefaz)
    certa = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert (certa["estado"], certa["prova"]["cStat"]) == ("autorizado", "120")
    assert sefaz.quantas("envio") == 1


async def test_fora_de_prazo_com_alerta_no_150_tambem_e_autorizada(
    cliente, tenant_pronto, sefaz
) -> None:
    """A NT manda responder 120 fora de prazo e com alerta (p. 5); o 150 que trouxer o grupo vale do mesmo jeito."""
    sefaz.envio = autoriza((("172", ALERTA_172),), cstat="150")
    dados = (await emitir(cliente, tenant_pronto, "nfce", _corpo("nfce"))).json()
    assert (dados["estado"], dados["prova"]["cStat"]) == ("autorizado", "150")
    assert [a["codigo"] for a in dados["avisos"]] == ["ALERTA_SEFAZ_172"]


# ------------------------------------------------------------------------------------- o texto da SEFAZ é dado


async def test_alerta_sem_codigo_longo_ou_a_mais_nao_muda_a_decisao(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """`cMsg` é opcional (PR14, p. 6), o texto tem até 255 e são até 5 (p. 5): o que passa disso é cortado, a nota vale, e
    nada do texto vai à auditoria."""
    segredo = "TEXTO-DO-ALERTA"
    sefaz.envio = autoriza(
        (
            (None, f"{segredo} sem codigo"),
            ("12345", "codigo fora do leiaute"),
            ("7", "x" * 300),
            ("8", "  duas \n linhas  "),
            ("9", "Rejeicao &lt;b&gt;"),
            ("10", "sexto"),
        )
    )
    corpo = _corpo("nfce")
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo)
    dados = resposta.json()
    assert (resposta.status_code, dados["estado"]) == (201, "autorizado")
    assert [(a["codigo"], a["mensagem"]) for a in dados["avisos"]] == [
        ("ALERTA_SEFAZ", f"{segredo} sem codigo"),
        ("ALERTA_SEFAZ", "codigo fora do leiaute"),
        ("ALERTA_SEFAZ_7", "x" * 255),
        ("ALERTA_SEFAZ_8", "duas linhas"),
        ("ALERTA_SEFAZ_9", "Rejeicao <b>"),
    ]
    # O XML autorizado guarda o `protNFe` como veio.
    xml = await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/xml")
    assert b"<xMsg>sexto</xMsg>" in xml.content and b"x" * 300 in xml.content
    eventos = (await sessao_db.scalars(select(AuditoriaEvento))).all()
    assert eventos and all(segredo not in json.dumps(e.detalhe or {}) for e in eventos)


async def test_rejeicao_com_alertas_continua_rejeicao_e_mostra_os_alertas(
    cliente, tenant_pronto, sefaz
) -> None:
    """A rejeição devolve também os alertas achados até ela (p. 5)."""
    rejeita = recusa("999", "Rejeicao: erro nao catalogado")
    sefaz.envio = lambda corpo: rejeita(corpo).replace(
        b"</infProt>", _grupos((("172", ALERTA_172),)).encode() + b"</infProt>"
    )
    corpo = _corpo("nfce")
    dados = (await emitir(cliente, tenant_pronto, "nfce", corpo)).json()
    assert (dados["estado"], _prova(dados)) == ("rejeitado", None)
    assert dados["rejeicao"]["cStat"] == "999" and "alertas" not in dados["rejeicao"]
    assert [(a["codigo"], a["mensagem"]) for a in dados["avisos"]] == [
        ("ALERTA_SEFAZ_172", ALERTA_172)
    ]
    lida = (await rota(cliente, tenant_pronto, "nfce", corpo["referencia"])).json()
    assert lida["rejeicao"] == dados["rejeicao"]
    assert [a["mensagem"] for a in lida["avisos"]] == [ALERTA_172]
    # Rejeitada de verdade: a substituta sai com o mesmo número, e é ela a autorizada.
    sefaz.envio = autoriza()
    nova = await emitir(
        cliente, tenant_pronto, "nfce", _corpo("nfce", substitui_referencia=corpo["referencia"])
    )
    assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", dados["numero"])
    assert nova.json()["avisos"] == []


async def test_sem_alerta_nada_muda_na_resposta_nem_no_hash(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    corpo = _corpo("nfce")
    dados = (await emitir(cliente, tenant_pronto, "nfce", corpo)).json()
    assert (dados["prova"]["cStat"], dados["avisos"]) == ("100", [])
    sefaz.envio = recusa("999")
    outro = _corpo("nfce")
    rejeitada = (await emitir(cliente, tenant_pronto, "nfce", outro)).json()
    assert rejeitada["avisos"] == []
    guardada = await sessao_db.scalar(
        select(DocumentoV2.rejeicao).where(DocumentoV2.referencia == outro["referencia"])
    )
    assert guardada == {"cStat": "999", "xMotivo": "Rejeicao do teste"}


# ----------------------------------------------------------------------------------- queda, corrida e isolamento


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_resposta_perdida_a_reconsulta_traz_a_autorizada_com_alerta(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    """O XSD da consulta não tem o grupo dos alertas (`leiauteConsSitNFe_v4.00.xsd`), e a resposta real o traz (NT
    2026.002 v1.11, §2.3, p. 5): ela não pode ser recusada."""
    sefaz.envio = sefaz.recebe_e_cai
    corpo = _corpo(modelo)
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).status_code == 504
    consulta_120(sefaz, (("172", ALERTA_172),))
    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/reconsultar")).json()
    assert (lida["estado"], lida["prova"]["cStat"]) == ("autorizado", "120")
    assert [a["codigo"] for a in lida["avisos"]] == ["ALERTA_SEFAZ_172"]


async def test_queda_entre_a_resposta_e_a_gravacao_nao_perde_a_autorizada(
    cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    def recebe(corpo: bytes) -> bytes:
        sefaz.recebidas[chave_de(corpo)] = corpo
        return autoriza(CINCO)(corpo)

    sefaz.envio = recebe
    original = documentos.fechado_por_outra_requisicao

    async def cai(*_args, **_kwargs):
        raise RuntimeError("o processo caiu antes de gravar")

    monkeypatch.setattr(documentos, "fechado_por_outra_requisicao", cai)
    corpo = _corpo("nfce")
    with pytest.raises(RuntimeError, match="caiu antes de gravar"):
        await emitir(cliente, tenant_pronto, "nfce", corpo)
    monkeypatch.setattr(documentos, "fechado_por_outra_requisicao", original)

    consulta_120(sefaz, CINCO)
    lida = await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/reconsultar")
    assert lida.json()["estado"] == "autorizado", lida.text
    assert len(lida.json()["avisos"]) == 5
    assert (await emitir(cliente, tenant_pronto, "nfce", corpo)).json()["estado"] == "autorizado"
    assert sefaz.quantas("envio") == 1


async def test_duas_requisicoes_simultaneas_dao_uma_nota_e_os_mesmos_alertas(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    sefaz.envio = autoriza((("172", ALERTA_172),))
    corpo = _corpo("nfce")
    respostas = await asyncio.gather(
        *(emitir(cliente, tenant_pronto, "nfce", corpo) for _ in range(2))
    )
    assert {r.status_code for r in respostas} <= {200, 201, 409}
    assert 201 in {r.status_code for r in respostas}
    assert sefaz.quantas("envio") == 1
    assert await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)) == 1
    final = (await emitir(cliente, tenant_pronto, "nfce", corpo)).json()
    assert [a["mensagem"] for a in final["avisos"]] == [ALERTA_172]


async def test_outra_empresa_nao_ve_a_nota_nem_os_alertas(cliente, tenant_pronto, sefaz) -> None:
    sefaz.envio = autoriza((("172", ALERTA_172),))
    corpo = _corpo("nfce")
    assert (await emitir(cliente, tenant_pronto, "nfce", corpo)).status_code == 201
    outro_tenant = await tenant_com_escopo(cliente)
    for sufixo in ("", "/reconsultar"):
        alheia = await rota(cliente, outro_tenant, "nfce", corpo["referencia"], sufixo)
        assert alheia.status_code == 404 and "Alerta" not in alheia.text


# ------------------------------------------------------------------------------ contingência e eventos da autorizada


@pytest.mark.parametrize(
    ("modelo", "tp_emis"), [("nfce", "9"), ("nfe", "4")], ids=["offline", "epec"]
)
async def test_transmitida_depois_fica_autorizada_com_os_alertas(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis
) -> None:
    sefaz.evento = epec()
    corpo = corpo_em_contingencia(modelo, tp_emis)
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).json()[
        "estado"
    ] == "em_contingencia"
    sefaz.envio = autoriza((("172", ALERTA_172),))
    await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/regularizar")
    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    assert (lida["estado"], lida["prova"]["cStat"]) == ("autorizado", "120")
    assert lida["contingencia"]["situacao"] == "autorizada"
    assert [a["codigo"] for a in lida["avisos"]] == ["ALERTA_SEFAZ_172"]


async def test_offline_com_120_sem_prova_espera_a_consulta(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    corpo = corpo_em_contingencia("nfce", "9")
    await emitir(cliente, tenant_pronto, "nfce", corpo)

    def recebe(enviado: bytes) -> bytes:
        sefaz.recebidas[chave_de(enviado)] = enviado
        return autoriza(nprot="")(enviado)

    sefaz.envio = recebe
    incerta = (
        await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/regularizar")
    ).json()
    assert incerta["estado"] == "em_contingencia"
    assert incerta["contingencia"]["situacao"] == "sem_confirmacao"
    consulta_120(sefaz)
    lida = (await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/reconsultar")).json()
    assert (lida["estado"], lida["prova"]["cStat"]) == ("autorizado", "120")
    assert sefaz.quantas("envio") == 1


async def test_offline_rejeitada_com_alertas_os_mostra(cliente, tenant_pronto, sefaz) -> None:
    corpo = corpo_em_contingencia("nfce", "9")
    await emitir(cliente, tenant_pronto, "nfce", corpo)
    rejeita = recusa("999")
    sefaz.envio = lambda enviado: rejeita(enviado).replace(
        b"</infProt>", _grupos((("172", ALERTA_172),)).encode() + b"</infProt>"
    )
    await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/regularizar")
    lida = (await rota(cliente, tenant_pronto, "nfce", corpo["referencia"])).json()
    assert (lida["estado"], lida["rejeicao"]["cStat"]) == ("rejeitado", "999")
    assert "alertas" not in lida["rejeicao"]
    assert [a["codigo"] for a in lida["avisos"]] == ["ALERTA_SEFAZ_172"]


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_autorizada_com_alerta_tem_danfe_e_aceita_eventos(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    sefaz.envio = autoriza((("172", ALERTA_172),))
    corpo = _corpo(modelo)
    chave = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()["chave"]
    danfe = await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/pdf")
    assert danfe.status_code == 200, danfe.text
    impresso = colapsar(texto_normalizado(danfe.content))
    assert "152260000000001" in impresso and "cStat 120" not in impresso
    # O manual do DANFE NFC-e v6.0 (item 3.1.8) reserva a área fiscal ao `xMsg`; no DANFE da NF-e o quadro é do Fisco.
    assert (ALERTA_172 in impresso) is (modelo == "nfce")
    sefaz.evento = cancelamento
    if modelo == "nfe":  # a NFC-e não tem carta de correção
        carta = await rota(
            cliente,
            tenant_pronto,
            modelo,
            corpo["referencia"],
            "/eventos",
            json={
                "tipo": "carta_correcao",
                "idempotencia": "corrigir-0001",
                "dados": {"correcao": "corrige a descricao do volume transportado"},
            },
        )
        assert carta.json()["estado"] == "registrado", carta.text
    cancelada = await rota(
        cliente,
        tenant_pronto,
        modelo,
        corpo["referencia"],
        "/eventos",
        json={
            "tipo": "cancelamento",
            "idempotencia": "cancelar-0001",
            "dados": {"justificativa": "venda desfeita pelo cliente"},
        },
    )
    assert cancelada.json()["estado"] == "registrado", cancelada.text
    lida = (await rota(cliente, tenant_pronto, modelo, corpo["referencia"])).json()
    assert (lida["estado"], lida["chave"]) == ("cancelado", chave)


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_incerta_nao_imprime_como_autorizada(cliente, tenant_pronto, sefaz, modelo) -> None:
    """120 com os alertas e sem o protocolo: a nota pode valer, e o impresso não a dá por autorizada."""
    sefaz.envio = autoriza((("172", ALERTA_172),), nprot="")
    corpo = _corpo(modelo)
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).json()[
        "estado"
    ] == "situacao_incerta"
    pdf = await rota(cliente, tenant_pronto, modelo, corpo["referencia"], "/pdf")
    assert pdf.status_code == 200, pdf.text
    impresso = colapsar(texto_normalizado(pdf.content)).upper()
    assert "SEM PROTOCOLO" in impresso
    assert ALERTA_172.upper() not in impresso


# ------------------------------------------------------- o documento que o defeito deixou `rejeitado`, sem reemitir


async def _legado(cliente, tenant, sefaz, sessao_db, modelo: str, corpo: dict) -> dict:
    """O que a versão anterior gravava com o 120: registro, documento, fatura e linha rejeitados, sem prova."""

    def recebe(enviado: bytes) -> bytes:
        sefaz.recebidas[chave_de(enviado)] = enviado
        return recusa("999")(enviado)

    sefaz.envio = recebe
    rejeitada = (await emitir(cliente, tenant, modelo, corpo)).json()
    if rejeitada["estado"] == "em_contingencia":
        await rota(cliente, tenant, modelo, corpo["referencia"], "/regularizar")
        rejeitada = (await rota(cliente, tenant, modelo, corpo["referencia"])).json()
    assert rejeitada["estado"] == "rejeitado", rejeitada
    motivo = {"cStat": "120", "xMotivo": "Autorizado o uso da NF-e, com alerta"}
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(rejeicao=motivo))
        await outra.execute(
            update(FiscalDocument)
            .where(FiscalDocument.codigo_status == "999")
            .values(codigo_status="120")
        )
        await outra.execute(update(DocumentoContingencia).values(ultimo_cstat="120"))
        await outra.commit()
    sefaz.envio = autoriza()
    return rejeitada


CENARIOS_DO_LEGADO = [
    pytest.param("nfce", "1", id="nfce"),
    pytest.param("nfe", "1", id="nfe"),
    pytest.param("nfe", "7", id="svc"),
    pytest.param("nfce", "9", id="offline"),
]


@pytest.mark.parametrize(("modelo", "tp_emis"), CENARIOS_DO_LEGADO)
async def test_rejeitada_com_120_se_conserta_pela_reconsulta_sem_reemitir(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, tp_emis
) -> None:
    corpo = _corpo(modelo) if tp_emis == "1" else corpo_em_contingencia(modelo, tp_emis)
    await com_webhook(cliente, tenant_pronto)
    antes = await _legado(cliente, tenant_pronto, sefaz, sessao_db, modelo, corpo)
    ref, envios = corpo["referencia"], sefaz.quantas("envio")
    esperado = "em_contingencia" if tp_emis == "9" else "situacao_incerta"

    lida = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    assert (lida["estado"], lida["numero"], lida["chave"]) == (
        "situacao_incerta",
        antes["numero"],
        antes["chave"],
    )
    if tp_emis != "1":
        assert lida["contingencia"]["situacao"] == "sem_confirmacao"
    # A repetição não transmite, e a venda não ganha outra nota nem reaproveita o número.
    repetida = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert (repetida.status_code, repetida.json()["estado"]) == (200, "situacao_incerta")
    outra = _corpo(modelo, substitui_referencia=ref)
    barrada = await emitir(cliente, tenant_pronto, modelo, outra)
    assert (barrada.status_code, barrada.json()["codigo"]) == (409, "TENTATIVA_ANTERIOR_NAO_FINAL")
    assert "a referência anterior está em situacao_incerta" in barrada.text
    async with obter_sessionmaker()() as outra_sessao:
        gravado = await outra_sessao.scalar(
            select(DocumentoV2).where(DocumentoV2.referencia == ref)
        )
        assert await numeracao.documentos_descartados_da_cadeia(outra_sessao, gravado) == ()
    pendentes = (await cliente.get("/v2/pendentes", headers=tenant_pronto["cabecalho"])).json()
    vistos = {(i["origem"], i["chave"], i["estado"]) for i in pendentes["itens"]}
    esperados = {("documento_v2", antes["chave"], "situacao_incerta")}
    if tp_emis != "1":
        esperados.add(("contingencia", antes["chave"], "sem_confirmacao"))
    assert vistos == esperados

    # Sem resposta, a consulta não decide nada.
    def cai(_corpo: bytes) -> bytes:
        raise TimeoutError("sem resposta")

    sefaz.consulta = cai
    assert (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).status_code == 504
    ainda = (await rota(cliente, tenant_pronto, modelo, ref)).json()
    assert ainda["estado"] in (esperado, "situacao_incerta")

    consulta_120(sefaz, (("172", ALERTA_172),))
    registro_padrao.resetar()
    corrigida = (await rota(cliente, tenant_pronto, modelo, ref, "/reconsultar")).json()
    assert (corrigida["estado"], corrigida["prova"]["cStat"]) == ("autorizado", "120")
    assert (corrigida["numero"], corrigida["chave"]) == (antes["numero"], antes["chave"])
    assert corrigida["rejeicao"] is None
    assert [a["codigo"] for a in corrigida["avisos"]] == ["ALERTA_SEFAZ_172"]
    assert (await emitir(cliente, tenant_pronto, modelo, corpo)).json()["estado"] == "autorizado"
    assert sefaz.quantas("envio") == envios
    estados = [
        estado
        for tipo, estado in await avisos(sessao_db, ref)
        if tipo == "documento.estado_alterado"
    ]
    assert estados[-3:] == ["rejeitado", esperado, "autorizado"]
    # A numeração segue do próximo.
    seguinte = (await emitir(cliente, tenant_pronto, modelo, _corpo(modelo))).json()
    assert (seguinte["estado"], seguinte["numero"]) == ("autorizado", antes["numero"] + 1)


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_a_primeira_da_venda_rejeitada_com_120_barra_a_terceira(
    cliente, tenant_pronto, sefaz, sessao_db, modelo
) -> None:
    """A tentativa que está na ponta foi rejeitada de verdade; quem pode valer na SEFAZ é a primeira da venda."""
    primeira = _corpo(modelo)
    await _legado(cliente, tenant_pronto, sefaz, sessao_db, modelo, primeira)
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(rejeicao={"cStat": "999", "xMotivo": "x"}))
        await outra.commit()
    sefaz.envio = recusa("999")
    segunda = _corpo(modelo, substitui_referencia=primeira["referencia"], natOp="OUTRA")
    recusada = (await emitir(cliente, tenant_pronto, modelo, segunda)).json()
    assert recusada["estado"] == "rejeitado", recusada
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == primeira["referencia"])
            .values(rejeicao={"cStat": "120", "xMotivo": "Autorizado o uso da NF-e, com alerta"})
        )
        await outra.commit()
    sefaz.envio, envios = autoriza(), sefaz.quantas("envio")

    terceira = _corpo(modelo, substitui_referencia=segunda["referencia"])
    barrada = await emitir(cliente, tenant_pronto, modelo, terceira)

    assert (barrada.status_code, barrada.json()["codigo"]) == (409, "TENTATIVA_ANTERIOR_NAO_FINAL")
    assert barrada.json()["referencia"] == primeira["referencia"]
    assert "está em situacao_incerta" in barrada.text
    assert sefaz.quantas("envio") == envios


@pytest.mark.parametrize(
    ("valores", "volta"),
    [
        ({"ultimo_cstat": "120"}, True),
        ({"ultimo_cstat": "999"}, False),
        ({"ultimo_cstat": "120", "modelo": "57"}, False),
        ({"ultimo_cstat": "120", "status": "autorizada"}, False),
    ],
    ids=["nfce-120", "nfce-999", "cte-120", "ja-autorizada"],
)
async def test_so_a_linha_rejeitada_com_autorizacao_da_nfe_volta_a_consulta(
    cliente, tenant_pronto, sefaz, valores, volta
) -> None:
    await emitir(cliente, tenant_pronto, "nfce", corpo_em_contingencia("nfce", "9"))
    async with obter_sessionmaker()() as sessao:
        await sessao.execute(
            update(DocumentoContingencia).values({"status": "rejeitada", **valores})
        )
        achadas = await sessao.scalar(
            select(func.count())
            .select_from(DocumentoContingencia)
            .where(contingencia.rejeitada_sem_veredito())
        )
    assert achadas == int(volta)


async def test_rejeitada_com_120_que_nao_consta_termina_sem_nota_e_libera_o_numero(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    corpo = _corpo("nfce")
    antes = await _legado(cliente, tenant_pronto, sefaz, sessao_db, "nfce", corpo)
    sefaz.recebidas.clear()
    lida = (await rota(cliente, tenant_pronto, "nfce", corpo["referencia"], "/reconsultar")).json()
    assert (lida["estado"], lida["rejeicao"]["cStat"]) == ("erro_envio", "217")
    nova = await emitir(
        cliente, tenant_pronto, "nfce", _corpo("nfce", substitui_referencia=corpo["referencia"])
    )
    assert (nova.json()["estado"], nova.json()["numero"]) == ("autorizado", antes["numero"])


@pytest.mark.parametrize("quem", ["cedente", "herdeira"])
async def test_rejeitada_com_120_que_ja_cedeu_a_chave_volta_a_ser_a_nota_da_venda(
    cliente, tenant_pronto, sefaz, sessao_db, quem
) -> None:
    """Na versão anterior a venda pôde ser reemitida: a substituta herdou a chave e recebeu 204. A autorizada é a primeira,
    e é a ela que a reconsulta, de qualquer das duas, devolve a chave."""
    a = _corpo("nfce")
    primeira = await _legado(cliente, tenant_pronto, sefaz, sessao_db, "nfce", a)
    b = _corpo("nfce", substitui_referencia=a["referencia"], natOp="OUTRA NATUREZA")
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(rejeicao={"cStat": "999", "xMotivo": "x"}))
        await outra.commit()
    sefaz.envio = recusa("204", "Duplicidade de NF-e")
    segunda = (await emitir(cliente, tenant_pronto, "nfce", b)).json()
    assert (segunda["estado"], segunda["chave"]) == ("situacao_incerta", primeira["chave"])
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == a["referencia"])
            .values(rejeicao={"cStat": "120", "xMotivo": "Autorizado o uso da NF-e, com alerta"})
        )
        await outra.commit()

    consulta_120(sefaz, (("172", ALERTA_172),))
    alvo = a if quem == "cedente" else b
    resposta = await rota(cliente, tenant_pronto, "nfce", alvo["referencia"], "/reconsultar")
    assert resposta.status_code == 200, resposta.text
    lida_a = (await rota(cliente, tenant_pronto, "nfce", a["referencia"])).json()
    lida_b = (await rota(cliente, tenant_pronto, "nfce", b["referencia"])).json()
    assert (lida_a["estado"], lida_a["chave"], lida_a["prova"]["cStat"]) == (
        "autorizado",
        primeira["chave"],
        "120",
    )
    assert (lida_b["estado"], lida_b["chave"]) == ("rejeitado", None)
    trilha = await sessao_db.scalars(
        select(AuditoriaEvento).where(AuditoriaEvento.acao == "v2.nfce.reconsultar")
    )
    assert {(e.resultado, e.detalhe["cstat"]) for e in trilha} == {
        ("autorizado", "120"),
        ("rejeitado", "204"),
    }


@pytest.mark.parametrize("desfecho", ["a-substituta-tem-a-nota", "nao-consta", "sem-veredito"])
async def test_rejeitada_com_120_que_cedeu_a_chave_termina_sem_nota_quando_a_chave_nao_e_dela(
    cliente, tenant_pronto, sefaz, sessao_db, desfecho
) -> None:
    a = _corpo("nfce")
    await _legado(cliente, tenant_pronto, sefaz, sessao_db, "nfce", a)
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(rejeicao={"cStat": "999", "xMotivo": "x"}))
        await outra.commit()
    sefaz.recebidas.clear()
    com_nota = desfecho == "a-substituta-tem-a-nota"
    sefaz.envio = autoriza() if com_nota else recusa("225")
    b = _corpo("nfce", substitui_referencia=a["referencia"], natOp="OUTRA NATUREZA")
    segunda = (await emitir(cliente, tenant_pronto, "nfce", b)).json()
    assert segunda["estado"] == ("autorizado" if com_nota else "rejeitado")
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            update(DocumentoV2)
            .where(DocumentoV2.referencia == a["referencia"])
            .values(rejeicao={"cStat": "120", "xMotivo": "Autorizado o uso da NF-e, com alerta"})
        )
        await outra.commit()
    if desfecho == "sem-veredito":
        sefaz.consulta = lambda corpo: situacao(chave_de(corpo), cstat="656")

    lida = (await rota(cliente, tenant_pronto, "nfce", a["referencia"], "/reconsultar")).json()

    if desfecho == "sem-veredito":
        assert lida["estado"] == "situacao_incerta"
        return
    assert (lida["estado"], lida["rejeicao"]["cStat"]) == ("erro_envio", "217")
    assert b["referencia"] in lida["rejeicao"]["xMotivo"]


# --------------------------------------------------------------------------------------------------- simulador


@pytest.mark.parametrize("modelo", ["nfce", "nfe"])
async def test_simulador_responde_120_com_alertas(cliente, tenant_pronto, modelo) -> None:
    montar = pedido if modelo == "nfe" else pedido_nfce
    corpo = montar(cenario_simulacao="autorizar_com_alerta")
    dados = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()
    assert (dados["estado"], dados["prova"]["cStat"]) == ("autorizado", "120")
    assert [a["codigo"] for a in dados["avisos"]] == ["ALERTA_SEFAZ_172", "ALERTA_SEFAZ"]
    assert all("SIMULACAO" in a["mensagem"] for a in dados["avisos"])
    assert simulador.CENARIOS["autorizar_com_alerta"][0] == "120"
