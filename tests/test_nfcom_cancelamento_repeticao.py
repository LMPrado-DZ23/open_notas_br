"""Cancelamento da NFCom repetido: o mesmo evento, a mesma justificativa e o 631 só com prova.

- depois de uma queda, o pedido repetido reenvia **o mesmo** evento assinado (mesmo `dhEvento`), como a docstring
  de `app.nfcom.servico.cancelar` promete;
- pedido com outra justificativa não recebe o resultado do anterior calado: é 409;
- 631 (duplicidade de evento) não prova que o cancelamento registrado é este: sem o `procEventoNFCom` da consulta,
  a NFCom não é marcada cancelada.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from app.core import servicos_soap
from app.db.models.auditoria import AuditoriaEvento
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.session import obter_sessionmaker
from app.dfe_servicos import servico as nucleo
from app.nfcom import evento
from app.nfe.soap import desenvelopar
from lxml import etree
from sqlalchemy import select

from tests import nfcom_comum as c
from tests.idempotencia_comum import com_chave

JUSTIFICATIVA = "erro de faturamento do periodo"
OUTRA = "faturamento emitido em duplicidade"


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


@pytest.fixture
def relogio_que_anda(monkeypatch):
    """Cada `datetime.now` do serviço anda um minuto: evento remontado teria outro `dhEvento`."""

    class Relogio(datetime):
        atual = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            cls.atual += timedelta(minutes=1)
            return cls.atual

    monkeypatch.setattr(nucleo, "datetime", Relogio)


async def _autorizada(cliente, tenant, transporte_falso) -> str:
    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    emitida = await cliente.post(
        "/v1/nfcom/emitir",
        json={"serie": 1, "emitente": c.emitente(), "documento": c.documento()},
        headers=com_chave(tenant["cabecalho"]),
    )
    return emitida.json()["chave"]


async def _cancelar(cliente, tenant, chave: str, justificativa: str = JUSTIFICATIVA):
    return await cliente.post(
        f"/v1/nfcom/{chave}/cancelar",
        json={"justificativa": justificativa},
        headers=tenant["cabecalho"],
    )


def _evento(corpo: bytes) -> bytes:
    evento = etree.fromstring(corpo).find(f".//{{{c.NS}}}eventoNFCom")
    assert evento is not None
    return etree.tostring(evento, method="c14n")


async def test_repeticao_depois_da_queda_reenvia_o_mesmo_evento_assinado(
    cliente, tenant, transporte_falso, relogio_que_anda
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(_evento(corpo))
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    assert (await _cancelar(cliente, tenant, chave)).status_code == 504

    async def registra(*, url, corpo, timeout_s):
        enviados.append(_evento(corpo))
        return c.ret_evento(chave)

    transporte_falso["impl"] = registra
    repetido = await _cancelar(cliente, tenant, chave)

    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["comprovado"] is True
    assert len(enviados) == 2 and enviados[0] == enviados[1]


async def test_outra_justificativa_nao_recebe_o_pendente_nem_o_registrado(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[bytes] = []

    async def cai(*, url, corpo, timeout_s):
        enviados.append(corpo)
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    assert (await _cancelar(cliente, tenant, chave)).status_code == 504

    pendente_outra = await _cancelar(cliente, tenant, chave, OUTRA)
    assert pendente_outra.status_code == 409, pendente_outra.text
    assert pendente_outra.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert len(enviados) == 1, "o pedido divergente não vai ao autorizador"

    async def registra(*, url, corpo, timeout_s):
        enviados.append(corpo)
        return c.ret_evento(chave)

    transporte_falso["impl"] = registra
    assert (await _cancelar(cliente, tenant, chave)).json()["comprovado"] is True

    registrado_outra = await _cancelar(cliente, tenant, chave, OUTRA)
    assert registrado_outra.status_code == 409, registrado_outra.text
    assert registrado_outra.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    mesma = await _cancelar(cliente, tenant, chave)
    assert mesma.status_code == 200 and mesma.json()["duplicado"] is True
    assert len(enviados) == 2


async def _unico(modelo):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo))).one()


async def _unico_onde(modelo, *condicoes):
    async with obter_sessionmaker()() as outra:
        return (await outra.scalars(select(modelo).where(*condicoes))).one()


async def _proc_vinculado(chave: str) -> str:
    """`procEventoNFCom` do cancelamento gravado aqui, registrado e vinculado (135), como a consulta o lista."""
    assinado = (await _unico(NfeEvento)).xml_evento.encode()
    retorno = desenvelopar(c.ret_evento(chave), servicos_soap.NFCOM_RECEPCAO_EVENTO)
    return evento.montar_proc(assinado, retorno).decode().split("?>", 1)[1]


def _sefaz(
    estado: dict, chave: str, enviados: list[str], *, eventos: str = "", situacao: str = ""
) -> None:
    async def responder(*, url, corpo, timeout_s):
        if b"consSitNFCom" in corpo:
            enviados.append("consulta")
            cstat = situacao or ("101" if eventos else "100")
            return c.ret_cons_sit(chave, cstat=cstat, eventos=eventos)
        enviados.append("evento")
        return c.ret_evento(chave, cstat="631", protocolo=None)

    estado["impl"] = responder


async def test_v1_631_sem_prova_nao_cancela_e_a_repeticao_so_consulta(
    cliente, tenant, transporte_falso
) -> None:
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados)

    duplicado = await _cancelar(cliente, tenant, chave)

    assert duplicado.status_code == 200, duplicado.text
    assert (duplicado.json()["aceito"], duplicado.json()["comprovado"]) == (False, False)
    assert duplicado.json()["duplicado"] is True and duplicado.json()["cstat"] == "631"
    situacao = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is False
    assert enviados == ["evento", "consulta"]
    trilha = await _unico_onde(AuditoriaEvento, AuditoriaEvento.acao == "nfcom.evento")
    assert (trilha.resultado, trilha.detalhe["aceito"]) == ("631", "False")

    _sefaz(transporte_falso, chave, enviados, eventos=await _proc_vinculado(chave))
    repetido = await _cancelar(cliente, tenant, chave)

    assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, True)
    assert repetido.json()["cstat"] == "135"
    assert enviados == ["evento", "consulta", "consulta"], "a repetição consulta, não reenvia"
    situacao = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is True


async def test_v2_631_sem_prova_deixa_o_evento_incerto_e_o_cancelamento_pendente(
    cliente, tenant, transporte_falso
) -> None:
    from tests.test_nfcom_v2 import _emitir as emitir_v2
    from tests.test_nfcom_v2 import pedido as pedido_v2

    async def autoriza(*, url, corpo, timeout_s):
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = autoriza
    corpo = pedido_v2(ambiente="homologacao")
    assert (await emitir_v2(cliente, tenant, corpo)).json()["estado"] == "autorizado"
    chave = (await _unico(FiscalDocument)).chave
    rota = f"/v2/nfcom/documentos/{corpo['referencia']}"
    pedido_evento = {
        "tipo": "cancelamento",
        "idempotencia": "d" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados)

    incerto = await cliente.post(f"{rota}/eventos", json=pedido_evento, headers=tenant["cabecalho"])

    assert incerto.json()["estado"] == "situacao_incerta", incerto.text
    assert (await _unico(DocumentoV2)).estado == "cancelamento_pendente"

    _sefaz(transporte_falso, chave, enviados, eventos=await _proc_vinculado(chave))
    registrado = await cliente.post(
        f"{rota}/eventos", json=pedido_evento, headers=tenant["cabecalho"]
    )

    assert registrado.json()["estado"] == "registrado", registrado.text
    assert registrado.json()["prova_evento"]["cStat"] == "135"
    assert (await _unico(DocumentoV2)).estado == "cancelado"
    assert enviados == ["evento", "consulta", "consulta"]


async def test_v1_631_com_a_prova_na_consulta_cancela_mesmo_sem_o_101(
    cliente, tenant, transporte_falso
) -> None:
    """A prova é o procEventoNFCom vinculado (135): a nota fica cancelada ainda que o cStat da situação não seja
    101 (a consulta pode listar o evento antes de a situação mudar)."""
    chave = await _autorizada(cliente, tenant, transporte_falso)
    enviados: list[str] = []
    _sefaz(transporte_falso, chave, enviados)
    assert (await _cancelar(cliente, tenant, chave)).json()["aceito"] is False

    _sefaz(transporte_falso, chave, enviados, eventos=await _proc_vinculado(chave), situacao="100")
    repetido = await _cancelar(cliente, tenant, chave)

    assert (repetido.json()["aceito"], repetido.json()["comprovado"]) == (True, True)
    situacao = await cliente.get(f"/v1/nfcom/{chave}", headers=tenant["cabecalho"])
    assert situacao.json()["cancelado"] is True


async def test_cancelada_pela_v1_e_pedida_de_novo_pela_v2_nao_quebra(
    cliente, tenant, transporte_falso
) -> None:
    """Mesmo desenho que deu 500 na NF3e: o serviço devolve o cancelamento já registrado sem commit, e a rota v2
    relê o evento. Aqui: cancela pela v1, pede pela v2 e repete o pedido v2."""
    from tests.test_nfcom_v2 import _emitir as emitir_v2
    from tests.test_nfcom_v2 import pedido as pedido_v2

    async def sefaz(*, url, corpo, timeout_s):
        if b"eventoNFCom" in corpo:
            return c.ret_evento((await _unico(FiscalDocument)).chave)
        return c.ret_nfcom(c.chave_do_envio(corpo))

    transporte_falso["impl"] = sefaz
    corpo = pedido_v2(ambiente="homologacao")
    assert (await emitir_v2(cliente, tenant, corpo)).json()["estado"] == "autorizado"
    chave = (await _unico(FiscalDocument)).chave
    assert (await _cancelar(cliente, tenant, chave)).json()["comprovado"] is True

    rota = f"/v2/nfcom/documentos/{corpo['referencia']}/eventos"
    pedido_evento = {
        "tipo": "cancelamento",
        "idempotencia": "f" * 32,
        "dados": {"justificativa": JUSTIFICATIVA},
    }
    primeiro = await cliente.post(rota, json=pedido_evento, headers=tenant["cabecalho"])
    repetido = await cliente.post(rota, json=pedido_evento, headers=tenant["cabecalho"])

    assert primeiro.status_code == 201, primeiro.text
    assert primeiro.json()["estado"] == "registrado"
    assert primeiro.json()["prova_evento"]["cStat"] == "135"
    assert repetido.status_code == 200, repetido.text
    assert repetido.json()["ja_existia"] is True
    assert (await _unico(DocumentoV2)).estado == "cancelado"
