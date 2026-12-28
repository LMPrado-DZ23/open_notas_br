"""O cancelamento achado por uma consulta: a trilha de auditoria, a nota sem resposta já cancelada e o evento alheio."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.contingencia import regularizacao_nfce
from app.contrato_v2.reconsulta import eventos_da_resposta
from app.core import resiliencia
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfe import reconciliacao, trilha_da_consulta
from lxml import etree
from sqlalchemy import func, select, update

from tests import test_contingencia_rede_livre as rede_livre
from tests import test_contrato_v2_reconsulta as r
from tests.contingencia_v2_comum import (
    Autoridade,
    avisos,
    cadastrar_endpoints,
    cai,
    com_webhook,
    corpo_em_contingencia,
    emitir,
    rodar_worker,
    rota,
)
from tests.contrato_v2_comum import pedido, prot_nfe, ret_evento, situacao
from tests.contrato_v2_transportes_comum import JUSTIFICATIVA, autorizado, ler, pedir
from tests.contrato_v2_transportes_comum import emitir as emitir_transporte
from tests.contrato_v2_transportes_comum import pedido as pedido_transporte
from tests.test_contingencia_cte import endpoints  # noqa: F401
from tests.test_impressos_consulta import (
    A_CONFIRMAR,
    TRANSPORTES,
    _consultar,
    _consultar_nota,
    _gravado,
    _nota,
    _pdf,
    sefaz,
)
from tests.test_impressos_sinal_da_consulta import (
    OUTRO_PROTOCOLO,
    PROTOCOLO,
    _confirmar,
    _consulta,
    _evento_nfe,
    _eventos,
    _fiscal,
    _lista,
    _marcada,
    _proc_transporte,
    _reconciliar,
    _sefaz_responde,
    _transporte_marcado,
)

__all__ = ["sefaz"]

#: O `nProt` de `prot_nfe`, e o do evento de `_evento_nfe`.
AUTORIZACAO, REGISTRO = "152260000000001", "152260000000003"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


async def _linhas() -> list[AuditoriaEvento]:
    async with obter_sessionmaker()() as sessao:
        return list(
            await sessao.scalars(
                select(AuditoriaEvento)
                .where(AuditoriaEvento.acao == trilha_da_consulta.ACAO)
                .order_by(AuditoriaEvento.seq)
            )
        )


async def _conferir_trilha(chave: str, rota_: str, ator: str | None = None) -> None:
    """Uma linha só, com quem perguntou, por onde e o protocolo da prova gravada."""
    (linha,) = await _linhas()
    # O encerramento do MDF-e também é 110112.
    (evento,) = [e for e in await _eventos() if e.protocolo_evento]
    async with obter_sessionmaker()() as sessao:
        tenant = (await sessao.scalars(select(Tenant))).one()
    assert (linha.ator, linha.tenant_id) == (ator or tenant.api_key_prefix, tenant.id)
    assert (linha.recurso_id, linha.resultado) == (chave, "cancelada")
    documento = await _gravado(chave)
    assert linha.detalhe == {
        "chave": chave,
        "modelo": documento.tipo_documento,
        "rota": rota_,
        "tipo_evento": evento.tipo_evento,
        "sequencia": "1",
        "cstat": "135",
        "protocolo": evento.protocolo_evento,
    }
    assert evento.protocolo_evento


def _cita(evento: str, protocolo: str) -> str:
    """O evento com o `nProt` da autorização que ele cancela, como o leiaute do 110111 e do 110112 manda."""
    citado = evento.replace("</descEvento>", f"</descEvento><nProt>{protocolo}</nProt>", 1)
    assert citado != evento
    return citado


# --------------------------------------------------------------------------- a trilha


@pytest.mark.parametrize("modelo", ["nfe", "nfce"])
@pytest.mark.parametrize("pela", ["situacao", "reconciliar"])
async def test_nota_cancelada_pela_consulta_deixa_linha_na_trilha(
    cliente, sessao_db, tenant_pronto, transporte_falso, modelo, pela
) -> None:
    chave, _ = await _marcada(cliente, sessao_db, tenant_pronto, transporte_falso, modelo)
    assert await _linhas() == []
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _cita(_evento_nfe(chave), PROTOCOLO)))
    if pela == "reconciliar":
        await _reconciliar(cliente, tenant_pronto, modelo, chave)
    for _ in range(2):  # a repetição não acha nada novo
        await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    await _conferir_trilha(chave, f"{modelo}.{pela}")


@pytest.mark.parametrize("modelo", TRANSPORTES)
@pytest.mark.parametrize("pela", ["consulta", "confirmar"])
async def test_transporte_cancelado_pela_consulta_deixa_linha_na_trilha(
    cliente, tenant_pronto, sefaz, modelo, pela
) -> None:
    chave, _ = await _transporte_marcado(cliente, tenant_pronto, sefaz, modelo)
    sefaz.troca_na_consulta = _lista("101", _proc_transporte(modelo, chave))
    if pela == "confirmar":
        await _confirmar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    for _ in range(2):
        await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    await _conferir_trilha(chave, f"transportes.{pela}")


async def test_so_o_cancelamento_vai_para_a_trilha_da_consulta(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "cte")
    sefaz.troca_na_consulta = _lista("102", _proc_transporte("cte", doc["chave"], "240140"))
    await _consultar(cliente, tenant_pronto, TRANSPORTES["cte"], doc["chave"])
    assert [e.tipo_evento for e in await _eventos()] == ["240140"] and await _linhas() == []


def _derrubar_a_trilha(monkeypatch) -> None:
    async def cai_a_trilha(*_: Any, **__: Any) -> None:
        raise RuntimeError("trilha fora")

    monkeypatch.setattr(trilha_da_consulta.auditoria, "registrar", cai_a_trilha)


async def test_sem_a_linha_da_trilha_o_cancelamento_da_nota_nao_e_gravado(
    cliente, sessao_db, tenant_pronto, transporte_falso, monkeypatch
) -> None:
    """A mesma transação: se a trilha não aceita a linha, a prova também não fica."""
    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    _sefaz_responde(transporte_falso, _consulta(chave, "101", _evento_nfe(chave)))
    _derrubar_a_trilha(monkeypatch)
    with pytest.raises(RuntimeError, match="trilha fora"):
        await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert await _eventos() == [] and (await _gravado(chave)).codigo_status == "100"


async def test_sem_a_linha_da_trilha_o_cancelamento_do_transporte_nao_e_gravado(
    cliente, tenant_pronto, sefaz, monkeypatch
) -> None:
    chave = (await autorizado(cliente, tenant_pronto, "cte"))["chave"]
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("cte", chave))
    _derrubar_a_trilha(monkeypatch)
    with pytest.raises(RuntimeError, match="trilha fora"):
        await _consultar(cliente, tenant_pronto, TRANSPORTES["cte"], chave)
    assert await _eventos() == [] and (await _gravado(chave)).cancelado_em is None


@pytest.mark.parametrize("pela", ["documento", "evento"])
async def test_reconsulta_do_v2_que_acha_o_cancelamento_deixa_linha_na_trilha(
    cliente, tenant_pronto, transporte_falso, sessao_db, pela
) -> None:
    await r._consulta_cadastrada(sessao_db)
    if pela == "documento":  # completa a prova que veio incompleta
        corpo, doc = await r._incerto_com_protocolo(cliente, tenant_pronto, transporte_falso)
        sufixo = "reconsultar"
    else:
        corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
        transporte_falso["impl"] = _sem_resposta
        dados = {"correcao": "Corrige o endereço de entrega da mercadoria"}
        await cliente.post(
            f"/v2/nfe/documentos/{corpo['referencia']}/eventos",
            json={"tipo": "carta_correcao", "idempotencia": "evento-cce-1", "dados": dados},
            headers=tenant_pronto["cabecalho"],
        )
        sufixo = "eventos/evento-cce-1/reconsultar"
    chave, autorizacao = doc["chave"], doc["prova"]["nProt"]
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave), nprot=autorizacao)
    evento = _cita(_evento_nfe(chave), autorizacao)
    _sefaz_responde(
        transporte_falso, situacao(chave, cstat="101", protocolo=protocolo, eventos=(evento,))
    )
    base = f"/v2/nfe/documentos/{corpo['referencia']}"
    resposta = await cliente.post(f"{base}/{sufixo}", headers=tenant_pronto["cabecalho"])
    assert resposta.status_code == 200, resposta.text
    await _conferir_trilha(
        chave, "v2.nfe.reconsultar" if pela == "documento" else "v2.nfe.evento.reconsultar"
    )


async def test_reconsulta_do_evento_de_transporte_deixa_linha_na_trilha(
    cliente, tenant_pronto, sefaz
) -> None:
    doc = await autorizado(cliente, tenant_pronto, "mdfe")
    sefaz.processa, sefaz.cai_no_evento = False, True
    dados = {"municipio_ibge": "5208707"}
    await pedir(cliente, tenant_pronto, "mdfe", doc["referencia"], "encerramento", dados)
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("mdfe", doc["chave"]))
    base = f"/v2/mdfe/documentos/{doc['referencia']}/eventos/evento-0001/reconsultar"
    await ler(cliente, tenant_pronto, base, "post")
    await _conferir_trilha(doc["chave"], "v2.mdfe.evento.reconsultar")


# --------------------------------------------------------------------------- sem resposta e já cancelada


async def _sem_resposta(**_: Any) -> bytes:
    raise TimeoutError("sem resposta")


async def _nota_sem_resposta(cliente, sessao_db, tenant, transporte_falso) -> tuple[str, str]:
    await r._consulta_cadastrada(sessao_db)
    await com_webhook(cliente, tenant)
    transporte_falso["impl"] = _sem_resposta
    corpo = pedido(ambiente="homologacao")
    await emitir(cliente, tenant, "nfe", corpo)
    chave = await sessao_db.scalar(select(FiscalDocument.chave))
    return chave, corpo["referencia"]


@pytest.mark.parametrize("cstat", ["101", "151", "155"])
@pytest.mark.parametrize("pela", ["v1", "v2"])
async def test_nota_sem_resposta_e_ja_cancelada_termina_cancelada_com_as_duas_provas(
    cliente, tenant_pronto, transporte_falso, sessao_db, pela, cstat
) -> None:
    chave, referencia = await _nota_sem_resposta(
        cliente, sessao_db, tenant_pronto, transporte_falso
    )
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave))
    evento = _cita(_evento_nfe(chave), AUTORIZACAO)
    _sefaz_responde(
        transporte_falso, situacao(chave, cstat=cstat, protocolo=protocolo, eventos=(evento,))
    )
    if pela == "v1":
        corpo = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
        assert (corpo["autorizada"], corpo["protocolo"]) == (False, AUTORIZACAO)
    else:
        await rota(cliente, tenant_pronto, "nfe", referencia, "/reconsultar")
    lido = (await rota(cliente, tenant_pronto, "nfe", referencia)).json()
    assert lido["estado"] == "cancelado", lido
    assert (lido["prova"]["cStat"], lido["prova"]["nProt"]) == ("100", AUTORIZACAO)
    documento = await _gravado(chave)
    assert (documento.codigo_status, documento.protocolo) == ("CANCELADA", AUTORIZACAO)
    assert "<nfeProc" in (documento.xml_autorizado or "")
    (gravado,) = await _eventos()
    assert (gravado.tipo_evento, gravado.protocolo_evento) == ("110111", REGISTRO)
    base = f"/v2/nfe/documentos/{referencia}"
    assert (await _pdf(cliente, tenant_pronto, f"{base}/pdf"))[0] == "CANCELADA"
    await _conferir_trilha(chave, "nfe.reconciliar" if pela == "v1" else "v2.nfe.reconsultar")
    # Um aviso de cada mudança, o último com o estado que vale.
    estados = [estado for _, estado in await avisos(sessao_db, referencia)]
    assert estados[-2:] == ["autorizado", "cancelado"] and estados.count("cancelado") == 1


def _sem_prova(caso: str, chave: str, digest: str) -> bytes:
    protocolo = prot_nfe(chave, digest)
    evento = _cita(_evento_nfe(chave), AUTORIZACAO)
    eventos: tuple[str, ...] = (evento,)
    if caso == "sem protocolo":
        protocolo = ""
    elif caso == "sem protocolo e evento que não cita":
        protocolo, eventos = "", (_evento_nfe(chave),)
    elif caso == "protocolo do cancelamento":
        protocolo = protocolo.replace("<cStat>100</cStat>", "<cStat>101</cStat>")
    elif caso == "outra assinatura":
        protocolo = prot_nfe(chave, "YWJjZGVmZ2hpamtsbW5vcHFyc3Q=")
    elif caso == "sem evento":
        eventos = ()
    elif caso == "evento de outra autorização":
        eventos = (_cita(_evento_nfe(chave), OUTRO_PROTOCOLO),)
    cstat = "999" if caso == "consulta que não diz cancelada" else "101"
    return situacao(chave, cstat=cstat, protocolo=protocolo, eventos=eventos)


@pytest.mark.parametrize(
    "caso",
    [
        "sem protocolo",
        "sem protocolo e evento que não cita",
        "protocolo do cancelamento",
        "outra assinatura",
        "sem evento",
        "evento de outra autorização",
        "consulta que não diz cancelada",
    ],
)
async def test_101_sem_as_duas_provas_deixa_a_nota_incerta_e_a_reconsulta_e_a_saida(
    cliente, tenant_pronto, transporte_falso, sessao_db, caso
) -> None:
    chave, referencia = await _nota_sem_resposta(
        cliente, sessao_db, tenant_pronto, transporte_falso
    )
    digest = await r._digest(sessao_db, chave)
    antes = await _gravado(chave)
    _sefaz_responde(transporte_falso, _sem_prova(caso, chave, digest))
    corpo = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
    assert (corpo["autorizada"], corpo["xml_autorizado"]) == (False, None)
    resposta = await rota(cliente, tenant_pronto, "nfe", referencia, "/reconsultar")
    assert (resposta.status_code, resposta.json()["estado"]) == (200, "situacao_incerta")
    documento = await _gravado(chave)
    assert (documento.codigo_status, documento.xml_autorizado) == (antes.codigo_status, None)
    assert await _eventos() == [] and await _linhas() == []

    _sefaz_responde(transporte_falso, _sem_prova("com tudo", chave, digest))
    resposta = await rota(cliente, tenant_pronto, "nfe", referencia, "/reconsultar")
    assert resposta.json()["estado"] == "cancelado", resposta.text


@pytest.mark.parametrize("pela", ["rota", "worker"])
async def test_nfce_da_contingencia_ja_cancelada_termina_cancelada(
    cliente, tenant_pronto, transporte_falso, sessao_db, pela
) -> None:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    corpo = corpo_em_contingencia("nfce", "9")
    chave = (await emitir(cliente, tenant_pronto, "nfce", corpo)).json()["chave"]
    digest = await r._digest(sessao_db, chave)

    class Transporte:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            return await autoridade(url=url, corpo=corpo, timeout_s=timeout_s)

    async def rodar(**extra: Any) -> dict[str, int]:
        async with obter_sessionmaker()() as sessao:
            return await regularizacao_nfce.processar_pendentes(
                sessao, transporte_de=lambda _s, _t: Transporte(), **extra
            )

    autoridade.envio = cai
    assert (await rodar())["sem_confirmacao"] == 1
    evento = _cita(_evento_nfe(chave), AUTORIZACAO)
    autoridade.consulta = lambda _corpo: situacao(
        chave, cstat="101", protocolo=prot_nfe(chave, digest), eventos=(evento,)
    )
    if pela == "rota":
        assert (await _reconciliar(cliente, tenant_pronto, "nfce", chave)).status_code == 200
        await _conferir_trilha(chave, "nfce.reconciliar")
    else:
        depois = datetime.now(UTC) + timedelta(hours=2)
        assert (await rodar(relogio=lambda: depois))["autorizadas"] == 1
        await _conferir_trilha(chave, "contingencia.regularizar", regularizacao_nfce.ATOR)
    lido = (await rota(cliente, tenant_pronto, "nfce", corpo["referencia"])).json()
    assert lido["estado"] == "cancelado" and autoridade.quantas("envio") == 1


@pytest.mark.parametrize("pela", ["v2", "worker"])
async def test_nfe_da_contingencia_ja_cancelada_deixa_a_origem_na_trilha(
    cliente, tenant_pronto, transporte_falso, sessao_db, pela
) -> None:
    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    transporte_falso["impl"] = autoridade
    corpo = corpo_em_contingencia("nfe", "5")
    chave = (await emitir(cliente, tenant_pronto, "nfe", corpo)).json()["chave"]
    digest = await r._digest(sessao_db, chave)
    autoridade.envio = cai
    await rodar_worker(autoridade)
    evento = _cita(_evento_nfe(chave), AUTORIZACAO)
    autoridade.consulta = lambda _corpo: situacao(
        chave, cstat="101", protocolo=prot_nfe(chave, digest), eventos=(evento,)
    )
    if pela == "v2":
        await rota(cliente, tenant_pronto, "nfe", corpo["referencia"], "/reconsultar")
        await _conferir_trilha(chave, "v2.nfe.reconsultar")
    else:
        depois = datetime.now(UTC) + timedelta(hours=2)
        await rodar_worker(autoridade, relogio=lambda: depois)
        await _conferir_trilha(chave, "contingencia.transmitir", "worker:regularizacao-v2")
    lido = (await rota(cliente, tenant_pronto, "nfe", corpo["referencia"])).json()
    assert lido["estado"] == "cancelado" and autoridade.quantas("envio") == 1


async def test_cte_da_contingencia_do_v1_ja_cancelado_deixa_a_origem_na_trilha(
    cliente,
    tenant_pronto,
    endpoints,  # noqa: F811
    transporte_falso,
) -> None:
    """Sem registro no `/v2`: só o documento e a trilha."""
    from tests.test_contingencia_cte import Roteador

    emissao, corpo, chave, _, (url_consulta, ret_consulta) = rede_livre.MODELOS["57"]
    await cliente.post(emissao, json=corpo(), headers=tenant_pronto["cabecalho"])

    async def cair(**_: Any) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cair
    await rede_livre._transmitir(cliente, tenant_pronto, chave)
    raiz = etree.fromstring(ret_consulta("100"))
    _lista("101", _proc_transporte("cte", chave))(
        next(no for no in raiz.iter() if "retConsSitCTe" in str(no.tag))
    )
    roteador = Roteador()
    roteador.respostas[url_consulta] = etree.tostring(raiz)
    transporte_falso["impl"] = roteador
    await rede_livre._transmitir(cliente, tenant_pronto, chave)
    await _conferir_trilha(chave, "contingencia.transmitir")


# --------------------------------------------------------------------------- evento que não é o desta nota


@pytest.mark.parametrize("com_protocolo", [True, False], ids=["com protNFe", "sem protNFe"])
async def test_cancelamento_que_cita_outra_autorizacao_nao_cancela(
    cliente, sessao_db, tenant_pronto, transporte_falso, com_protocolo
) -> None:
    chave, pdf = await _nota(sessao_db, tenant_pronto, "nfe")
    alheio = _cita(_evento_nfe(chave), OUTRO_PROTOCOLO)
    protocolo = PROTOCOLO if com_protocolo else None
    _sefaz_responde(transporte_falso, _consulta(chave, "101", alheio, protocolo=protocolo))
    await _consultar_nota(cliente, tenant_pronto, "nfe", chave)
    assert await _eventos() == [] and (await _gravado(chave)).codigo_status == "100"
    # Listado sem prova: a consulta diz encerrado, e a confirmação não tira a marca.
    assert (await _pdf(cliente, tenant_pronto, pdf))[0] == A_CONFIRMAR
    _sefaz_responde(transporte_falso, _consulta(chave, "100", alheio))
    corpo = (await _reconciliar(cliente, tenant_pronto, "nfe", chave)).json()
    assert (corpo["cstat"], corpo["autorizada"]) == ("101", False)


@pytest.mark.parametrize(("modelo", "cancela"), [("nfe", False), ("nfce", True)])
async def test_cancelamento_por_substituicao_so_vale_na_nfce(
    cliente, sessao_db, tenant_pronto, transporte_falso, modelo, cancela
) -> None:
    chave, pdf = await _nota(sessao_db, tenant_pronto, modelo)
    evento = _cita(_evento_nfe(chave, "110112"), PROTOCOLO)
    _sefaz_responde(transporte_falso, _consulta(chave, "101", evento))
    await _consultar_nota(cliente, tenant_pronto, modelo, chave)
    assert len(await _eventos()) == cancela
    marca = (await _pdf(cliente, tenant_pronto, pdf))[0]
    assert marca == ("CANCELADA" if cancela else A_CONFIRMAR)


@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_cancelamento_de_transporte_que_cita_outra_autorizacao_nao_cancela(
    cliente, tenant_pronto, sefaz, modelo
) -> None:
    doc = await autorizado(cliente, tenant_pronto, modelo)
    listar = _lista("101", _proc_transporte(modelo, doc["chave"]))

    def de_outra(raiz: etree._Element) -> None:
        listar(raiz)
        citado = next(no for no in raiz[-1].iter("{*}nProt") if "evCanc" in no.getparent().tag)
        citado.text = "9" * 14 + "1"

    sefaz.troca_na_consulta = de_outra
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], doc["chave"])
    assert await _eventos() == [] and (await _gravado(doc["chave"])).cancelado_em is None
    pdf = f"/v2/{modelo}/documentos/{doc['referencia']}/pdf"
    assert (await _pdf(cliente, tenant_pronto, pdf))[0] == A_CONFIRMAR


@pytest.mark.parametrize("listados", ["outra", "desta", "outra e desta"])
async def test_pedido_de_cancelamento_so_registra_com_o_evento_desta_autorizacao(
    cliente, tenant_pronto, transporte_falso, sessao_db, listados
) -> None:
    alheio = listados == "outra"
    await r._consulta_cadastrada(sessao_db)
    corpo, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    chave, referencia = doc["chave"], corpo["referencia"]
    evento, xml = await r._evento_incerto(cliente, tenant_pronto, transporte_falso, referencia)
    assert xml.count(AUTORIZACAO) == 1
    xmls = {"outra": xml.replace(AUTORIZACAO, OUTRO_PROTOCOLO), "desta": xml}
    protocolo = prot_nfe(chave, await r._digest(sessao_db, chave))
    listado = [xmls[qual] + ret_evento(chave, nprot=REGISTRO) for qual in listados.split(" e ")]
    if len(listado) == 2:  # o `Id` leva a sequência, e o XSD não aceita dois iguais
        listado[1] = (
            listado[1]
            .replace("<nSeqEvento>1<", "<nSeqEvento>2<")
            .replace(f'Id="ID110111{chave}01"', f'Id="ID110111{chave}02"')
        )
        assert listado[1].count("<nSeqEvento>2<") == 2 and f'{chave}02"' in listado[1]
    _sefaz_responde(
        transporte_falso, situacao(chave, cstat="101", protocolo=protocolo, eventos=tuple(listado))
    )
    resposta = await cliente.post(
        f"/v2/nfe/documentos/{referencia}/eventos/{evento['idempotencia']}/reconsultar",
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["estado"] == ("situacao_incerta" if alheio else "registrado")
    assert ((await _gravado(chave)).codigo_status == "CANCELADA") is not alheio


@pytest.mark.parametrize("alheio", [True, False], ids=["outra autorização", "a desta nota"])
async def test_duplicidade_do_cancelamento_so_vale_com_o_evento_desta_autorizacao(
    cliente, tenant_pronto, transporte_falso, sessao_db, alheio
) -> None:
    from tests.nfe_comum import retorno_evento

    await r._consulta_cadastrada(sessao_db)
    _, doc = await r._emitido(cliente, tenant_pronto, transporte_falso)
    chave = doc["chave"]
    evento = _cita(_evento_nfe(chave), OUTRO_PROTOCOLO if alheio else AUTORIZACAO)
    listado = _consulta(chave, "101", evento, protocolo=AUTORIZACAO)

    async def responder(*, corpo: bytes, **_: Any) -> bytes:
        if b"<consSitNFe" in corpo:
            return listado
        return retorno_evento(chave=chave, cstat="573", motivo="Duplicidade de evento")

    transporte_falso["impl"] = responder
    resposta = await cliente.post(
        f"/v1/nfe/{chave}/cancelar",
        json={"justificativa": JUSTIFICATIVA},
        headers=tenant_pronto["cabecalho"],
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["cancelamento_a_confirmar"] is alheio
    assert ((await _gravado(chave)).codigo_status == "CANCELADA") is not alheio


# --------------------------------------------------------------------------- o registro do /v2 do transporte


@pytest.mark.parametrize("cstat", ["100", "101"])
@pytest.mark.parametrize("modelo", TRANSPORTES)
async def test_autorizacao_e_cancelamento_juntos_na_v1_levam_o_registro_do_v2(
    cliente, tenant_pronto, sefaz, sessao_db, modelo, cstat
) -> None:
    outro = await autorizado(cliente, tenant_pronto, modelo)
    await com_webhook(cliente, tenant_pronto)
    sefaz.cai = True
    corpo = pedido_transporte(modelo)
    await emitir_transporte(cliente, tenant_pronto, modelo, corpo)
    (chave,) = set(sefaz.documentos) - {outro["chave"]}
    sefaz.troca_na_consulta = _lista(cstat, _proc_transporte(modelo, chave))
    await _consultar(cliente, tenant_pronto, TRANSPORTES[modelo], chave)
    async with obter_sessionmaker()() as sessao:
        registros = {r.referencia: r for r in await sessao.scalars(select(DocumentoV2))}
    registro = registros.pop(corpo["referencia"])
    assert (registro.estado, registro.rejeicao) == ("cancelado", None)
    assert [r.estado for r in registros.values()] == ["autorizado"]
    await _conferir_trilha(chave, "transportes.consulta")
    enviados = await avisos(sessao_db, corpo["referencia"])
    assert enviados[-1] == ("documento.estado_alterado", "cancelado")
    # A reconsulta do /v2 não avisa de novo.
    base = f"/v2/{modelo}/documentos/{corpo['referencia']}"
    assert (await ler(cliente, tenant_pronto, f"{base}/reconsultar", "post")).json()[
        "estado"
    ] == "cancelado"
    assert await avisos(sessao_db, corpo["referencia"]) == enviados


async def test_autorizacao_e_cancelamento_juntos_na_reconsulta_do_v2(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)
    sefaz.cai = True
    corpo = pedido_transporte("mdfe")
    await emitir_transporte(cliente, tenant_pronto, "mdfe", corpo)
    (chave,) = sefaz.documentos
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("mdfe", chave))
    base = f"/v2/mdfe/documentos/{corpo['referencia']}"
    resposta = await ler(cliente, tenant_pronto, f"{base}/reconsultar", "post")
    assert resposta.json()["estado"] == "cancelado", resposta.text
    await _conferir_trilha(chave, "v2.mdfe.reconsultar")
    estados = [estado for _, estado in await avisos(sessao_db, corpo["referencia"])]
    assert estados.count("cancelado") == 1


async def test_reconciliacao_sem_origem_tambem_deixa_linha(sessao_db, tenant_pronto) -> None:
    """Chamada de serviço que não diz quem perguntou."""
    from app.db.models.enums import AmbienteFiscal
    from app.nfe import evento_servico

    chave, _ = await _nota(sessao_db, tenant_pronto, "nfe")
    documento = await _gravado(chave)
    await evento_servico.registrar_consulta(
        sessao_db,
        tenant_id=documento.tenant_id,
        chave=chave,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        resposta=_fiscal(_consulta(chave, "101", _evento_nfe(chave))),
    )
    assert reconciliacao.foi_cancelada(await _gravado(chave))
    await _conferir_trilha(chave, "interna", "servico")


async def test_chave_so_de_leitura_grava_o_que_o_fisco_prova_e_aparece_na_trilha(
    cliente, tenant_pronto, sefaz, sessao_db
) -> None:
    """Decisão registrada: a consulta com chave de leitura grava o cancelamento provado; tirar a marca segue 403."""
    chave = (await autorizado(cliente, tenant_pronto, "cte"))["chave"]
    await sessao_db.execute(update(Tenant).values(api_key_escopos=["leitura"]))
    await sessao_db.commit()
    sefaz.troca_na_consulta = _lista("101", _proc_transporte("cte", chave))
    await _consultar(cliente, tenant_pronto, TRANSPORTES["cte"], chave)
    assert (await _gravado(chave)).cancelado_em is not None
    await _conferir_trilha(chave, "transportes.consulta")
    async with obter_sessionmaker()() as sessao:
        assert await sessao.scalar(select(func.count()).select_from(NfeEvento)) == 1


@pytest.mark.parametrize(
    ("tipo", "prova"), [("110111", False), ("110112", False), ("110110", True)]
)
def test_so_o_cancelamento_depende_da_autorizacao_citada(tipo, prova) -> None:
    chave = "35250111222333000181650010000001231123456782"
    resposta = _consulta(chave, "101", _cita(_evento_nfe(chave, tipo), OUTRO_PROTOCOLO))
    (evento,) = eventos_da_resposta(_fiscal(resposta), chave=chave, tp_amb="2")
    assert evento.com_prova and evento.prova_na_nota(PROTOCOLO) is prova
    assert evento.prova_na_nota(OUTRO_PROTOCOLO)
