"""Evento lido pela consulta: só vale com a identidade que a resposta direta do evento tem de ter.

A consulta da situação (MOC, Visão Geral, §4.3.2) devolve os `procEvento*`. O cancelamento só marca o documento quando
o pedido **e** o retorno são desta chave, deste tipo, desta sequência e deste ambiente, com registro vinculado (135) e
protocolo de 16 dígitos (`app.dfe_servicos.servico.prova_listada`, o único leitor). Senão nada é gravado e nada muda,
qualquer que seja o caminho da consulta: v1, reconsulta do v2 ou nota que veio da contingência.
"""

from __future__ import annotations

import pytest
from app.db.models.invoice import FiscalDocument, NfeEvento
from lxml import etree
from sqlalchemy import delete, select

from tests.dfe_servicos_comum import DOCUMENTOS, IDS, Doc
from tests.idempotencia_comum import com_chave
from tests.test_dfe_servicos_idempotencia import OFFLINE
from tests.test_dfe_servicos_prova import JUSTIFICATIVA, OUTRA_CHAVE, _sefaz, _unico

pytestmark = pytest.mark.parametrize("doc", DOCUMENTOS, ids=IDS)

#: parte do `procEvento*` adulterada -> (texto, troca).
ADULTERACOES = {
    "pedido-de-outra-chave": ("pedido", "{ch}>{chave}<", "{ch}>{outra}<"),
    "pedido-de-outro-tipo": ("pedido", "<tpEvento>110111<", "<tpEvento>110300<"),
    "pedido-de-outra-sequencia": ("pedido", "<nSeqEvento>1<", "<nSeqEvento>2<"),
    "pedido-de-outro-ambiente": ("pedido", "<tpAmb>2<", "<tpAmb>1<"),
    "retorno-de-outra-chave": ("retorno", "{ch}>{chave}<", "{ch}>{outra}<"),
    "retorno-de-outro-tipo": ("retorno", "<tpEvento>110111<", "<tpEvento>110300<"),
    "retorno-de-outra-sequencia": ("retorno", "<nSeqEvento>1<", "<nSeqEvento>2<"),
    "retorno-de-outro-ambiente": ("retorno", "<tpAmb>2<", "<tpAmb>1<"),
    "retorno-sem-vinculo": ("retorno", "<cStat>135<", "<cStat>136<"),
    "retorno-rejeitado": ("retorno", "<cStat>135<", "<cStat>573<"),
    "protocolo-ausente": ("retorno", "<nProt>{prot}</nProt>", ""),
    "protocolo-curto": ("retorno", "<nProt>{prot}<", "<nProt>{curto}<"),
}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def _adulterar(doc: Doc, proc: str, chave: str, nome: str) -> str:
    parte, velho, novo = ADULTERACOES[nome]
    prot = doc.comum.PROTOCOLO_EVENTO
    campos = {
        "ch": doc.perfil.ch,
        "chave": chave,
        "outra": OUTRA_CHAVE,
        "prot": prot,
        "curto": prot[:15],
    }
    pedido, marca, retorno = proc.partition(f"<{doc.perfil.ret_evento}")
    velho, novo = velho.format(**campos), novo.format(**campos)
    alvo = pedido if parte == "pedido" else retorno
    assert velho in alvo, (nome, alvo)
    alvo = alvo.replace(velho, novo)
    return alvo + marca + retorno if parte == "pedido" else pedido + marca + alvo


async def _nota(cliente, tenant, transporte_falso, doc: Doc, caminho: str) -> tuple[str, str]:
    """Emite pelo caminho e devolve a chave e a rota da consulta dele."""
    doc.autorizador(transporte_falso, recepcao=doc.autoriza)
    if caminho == "v2":
        corpo = doc.pedido_v2(ambiente="homologacao")
        rota = f"/v2/{doc.slug}/documentos"
        emitida = await cliente.post(
            rota, json=corpo, headers=com_chave(tenant["cabecalho"], corpo["referencia"])
        )
        assert emitida.json()["estado"] == "autorizado", emitida.text
        return emitida.json()["chave"], f"{rota}/{corpo['referencia']}/reconsultar"
    extra = OFFLINE if caminho == "contingencia" else {}
    emitida = await cliente.post(
        f"/v1/{doc.slug}/emitir",
        json={**doc.corpo_v1(), "dhEmi": "2026-12-11T10:00:00-03:00", **extra},
        headers=com_chave(tenant["cabecalho"]),
    )
    chave = emitida.json()["chave"]
    if caminho == "contingencia":
        transmitida = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )
        assert transmitida.status_code == 200, transmitida.text
    return chave, f"/v1/{doc.slug}/{chave}/consultar"


async def _evento_de_outro_meio(
    cliente, sessao_db, tenant, transporte_falso, doc: Doc, chave: str
) -> str:
    """Pedido de cancelamento assinado, como o autorizador o listaria, sem registro nenhum aqui."""
    _sefaz(transporte_falso, doc, chave, [], cstat="100")
    await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )
    assinado = (await _unico(NfeEvento)).xml_evento
    await sessao_db.execute(delete(NfeEvento))
    await sessao_db.commit()
    return doc.proc(assinado, chave)


@pytest.mark.parametrize("caminho", ["v1", "v2", "contingencia"])
async def test_evento_consultado_so_cancela_com_a_identidade_da_resposta_direta(
    cliente, sessao_db, transporte_falso, doc, caminho
) -> None:
    tenant = await doc.tenant(cliente, sessao_db)
    chave, rota = await _nota(cliente, tenant, transporte_falso, doc, caminho)
    proc = await _evento_de_outro_meio(cliente, sessao_db, tenant, transporte_falso, doc, chave)

    for nome in ADULTERACOES:
        falso = _adulterar(doc, proc, chave, nome)
        # Situação 100: a nota tem de continuar como estava, autorizada.
        _sefaz(transporte_falso, doc, chave, [], cstat="100", eventos=falso)
        resposta = await cliente.post(rota, headers=tenant["cabecalho"])
        assert resposta.status_code == 200, (nome, resposta.text)
        corpo = resposta.json()
        autorizada = corpo["estado"] == "autorizado" if caminho == "v2" else corpo["autorizado"]
        assert autorizada, (nome, resposta.text)
        documento = await _unico(FiscalDocument)
        assert documento.cancelado_em is None, nome
        sessao_db.expire_all()
        assert list(await sessao_db.scalars(select(NfeEvento))) == [], nome

    _sefaz(transporte_falso, doc, chave, [], cstat="101", eventos=proc)
    resposta = await cliente.post(rota, headers=tenant["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    assert (await _unico(FiscalDocument)).cancelado_em is not None
    gravado = await _unico(NfeEvento)
    assert (gravado.cstat, gravado.protocolo_evento) == ("135", doc.comum.PROTOCOLO_EVENTO)


def _no_involucro(doc: Doc, proc: str) -> str:
    """Como o XSD da consulta descreve: `procEvento*` com o processado dentro (`xs:any`)."""
    nome = doc.perfil.proc_evento
    return f'<{nome} versao="1.00">{proc}</{nome}>'


@pytest.mark.parametrize("involucro", [True, False], ids=["xsd", "direto"])
async def test_evento_valido_vale_depois_de_outros_com_o_mesmo_id_ou_fora_do_leiaute(
    cliente, sessao_db, transporte_falso, doc, involucro
) -> None:
    """Cada evento é lido à parte: nem o `Id` repetido, nem o que está fora do leiaute impede o que prova."""
    from app.dfe_servicos import xsd

    tenant = await doc.tenant(cliente, sessao_db)
    chave, rota = await _nota(cliente, tenant, transporte_falso, doc, "v1")
    proc = await _evento_de_outro_meio(cliente, sessao_db, tenant, transporte_falso, doc, chave)
    nome = doc.perfil.proc_evento
    forma = (lambda p: _no_involucro(doc, p)) if involucro else (lambda p: p)
    estranhos = [
        f'<{nome} versao="1.00"/>',
        forma(proc.replace("<nSeqEvento>1<", "<nSeqEvento>\u00b2<")),
        forma(proc.replace("<nSeqEvento>1<", f"<nSeqEvento>{'9' * 5000}<")),
        forma(_adulterar(doc, proc, chave, "protocolo-ausente")) + "texto solto",
    ]
    _sefaz(transporte_falso, doc, chave, [], cstat="100", eventos="".join(estranhos))
    so_estranhos = await cliente.post(rota, headers=tenant["cabecalho"])
    assert so_estranhos.status_code == 200, so_estranhos.text
    assert so_estranhos.json()["cancelado"] is False

    eventos = "".join([*estranhos, forma(proc)])
    if involucro:
        conforme = doc.comum.ret_cons_sit(chave, cstat="101", eventos=forma(proc))
        raiz = etree.fromstring(conforme).find(f".//{{{doc.ns}}}retConsSit{doc.perfil.radical}")
        xsd.validar(doc.perfil, etree.tostring(raiz), f"retConsSit{doc.perfil.radical}_v1.00.xsd")
    _sefaz(transporte_falso, doc, chave, [], cstat="101", eventos=eventos)
    resposta = await cliente.post(rota, headers=tenant["cabecalho"])

    assert resposta.status_code == 200 and resposta.json()["cancelado"] is True, resposta.text
    assert (await _unico(NfeEvento)).protocolo_evento == doc.comum.PROTOCOLO_EVENTO


async def test_v2_evento_listado_sem_prova_continua_incerto_e_nao_e_reenviado(
    cliente, sessao_db, transporte_falso, doc
) -> None:
    """Depois do 631, o evento que a consulta lista sem provar não encerra o pedido nem libera novo envio."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave, rota = await _nota(cliente, tenant, transporte_falso, doc, "v2")
    proc = await _evento_de_outro_meio(cliente, sessao_db, tenant, transporte_falso, doc, chave)
    falso = _adulterar(doc, proc, chave, "retorno-de-outra-chave")
    pedido = {
        "tipo": "cancelamento",
        "idempotencia": "c" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    enviados: list[str] = []
    _sefaz(transporte_falso, doc, chave, enviados, cstat="100", eventos=falso)

    async def pedir():
        return await cliente.post(
            rota.replace("/reconsultar", "/eventos"), json=pedido, headers=tenant["cabecalho"]
        )

    primeiro = await pedir()
    reconsulta = await cliente.post(rota, headers=tenant["cabecalho"])
    repetido = await pedir()

    assert primeiro.json()["estado"] == "situacao_incerta", primeiro.text
    assert reconsulta.json()["estado"] == "cancelamento_pendente", reconsulta.text
    assert repetido.json()["estado"] == "situacao_incerta", repetido.text
    assert enviados == ["evento", "consulta", "consulta", "consulta"], "nunca reenvia"
    _sefaz(transporte_falso, doc, chave, enviados, cstat="101", eventos=proc)
    assert (await pedir()).json()["estado"] == "registrado"
    assert enviados.count("evento") == 1


@pytest.mark.parametrize("onde", ["chave", "campo-fora-do-leiaute"])
async def test_recusa_da_resposta_direta_nao_repete_valor_recebido(
    cliente, sessao_db, transporte_falso, doc, onde
) -> None:
    """A chave embute o CNPJ: o que o autorizador mandou de outro documento não vai na mensagem ao cliente."""
    tenant = await doc.tenant(cliente, sessao_db)
    chave, _ = await _nota(cliente, tenant, transporte_falso, doc, "v1")
    alheio = OUTRA_CHAVE if onde == "chave" else "99888777000166"

    def responde(corpo: bytes) -> bytes:
        if onde == "chave":
            return doc.comum.ret_evento(OUTRA_CHAVE)
        texto = doc.comum.ret_evento(chave).decode()
        assert "<cOrgao>43</cOrgao>" in texto
        return texto.replace("<cOrgao>43<", f"<cOrgao>{alheio}<").encode()

    doc.autorizador(transporte_falso, evento=responde)
    resposta = await cliente.post(
        f"/v1/{doc.slug}/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 504, resposta.text
    assert alheio not in resposta.text
    assert (await _unico(FiscalDocument)).cancelado_em is None
