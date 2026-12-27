"""`pode_ter_sido_processada` em todo problema do `/v2`: `false` só com prova de que a referência nunca chegou.

O `false` autoriza o cliente a repetir o pedido, então cada teste de `true` daqui é uma situação em que o `false`
poderia virar documento em dobro. PostgreSQL de verdade: as provas de concorrência usam outra conexão com a transação
aberta, como faria outro processo do serviço.
"""

from __future__ import annotations

import asyncio
import re
import uuid

import pytest
from app.api.v2 import documentos
from app.certificates.cofre import ErroCertificado
from app.certificates.service import CertificadoAmbiguo
from app.consumidores.cota import LimiteDoConsumidor
from app.contrato_v2 import processamento
from app.contrato_v2.modelos import ModeloV2
from app.contrato_v2.processamento import CAMPO, Alvo, alvo_do_caminho
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.circuit import CircuitoAberto
from app.core.crypto import ErroDeCriptografia
from app.core.idempotencia import identificador, travar
from app.core.ratelimit import ResultadoLimite
from app.db.models.contrato_v2 import (
    DocumentoV2,
    EventoV2,
    InutilizacaoV2,
    ReferenciaV2Removida,
)
from app.db.models.documento_recebido import (
    DocumentoRecebido,
    EventoRecebido,
    PedidoEventoRecebido,
)
from app.db.models.enums import AmbienteFiscal, StatusLote
from app.db.models.invoice import Invoice, NfeManifestacao
from app.db.models.nfse_lote_municipal import NfseLoteMunicipal, StatusLoteMunicipal
from app.db.models.ops import BatchJob
from app.db.models.vendas import Venda
from app.db.session import obter_sessionmaker
from app.nfse.abrasf204.roteamento import CodigoRotaMunicipal, ErroRotaMunicipal
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text

from tests.contrato_v2_comum import cabecalho, pedido, referencia
from tests.nfe_comum import tenant_com_escopo

MODELOS = [str(modelo) for modelo in ModeloV2]
UUID_VAZIO = str(uuid.UUID(int=0))


def _tenant_id(tenant: dict) -> uuid.UUID:
    return uuid.UUID(str(tenant["tenant"]["id"]))


def _registro(
    tenant: dict, ref: str, modelo: str = "nfe", ambiente: str = "producao"
) -> DocumentoV2:
    return DocumentoV2(
        tenant_id=_tenant_id(tenant),
        modelo=modelo,
        referencia=ref,
        hash_pedido="0" * 64,
        ambiente=ambiente,
        estado="situacao_incerta",
        calculo={},
    )


async def _gravar(*linhas) -> None:
    async with obter_sessionmaker()() as sessao:
        sessao.add_all(linhas)
        await sessao.commit()


#: Leituras que só alguns modelos têm.
SO_DESTE_MODELO = {
    "bpe-ta": ("/protocolo", "/xml-assinado"),
    **dict.fromkeys(("nfcom", "nfag", "nfgas"), ("/eventos-fisco",)),
}


async def _pergunta(cliente, tenant: dict, ref: str, modelo: str = "nfe") -> tuple[int, object]:
    resposta = await cliente.get(f"/v2/{modelo}/documentos/{ref}", headers=tenant["cabecalho"])
    assert resposta.headers["content-type"] == "application/problem+json", resposta.text
    return resposta.status_code, resposta.json()[CAMPO]


# ------------------------------------------------------------------ a referência nunca chegou


@pytest.mark.parametrize("modelo", MODELOS)
async def test_referencia_nunca_enviada_e_false_em_todas_as_rotas_do_documento(
    cliente, tenant_pronto, modelo
) -> None:
    """Caso 20-a, e o 20-c nos modelos sem motor."""
    base = f"/v2/{modelo}/documentos/{referencia()}"
    cab = tenant_pronto["cabecalho"]
    respostas = [
        await cliente.get(base + sufixo, headers=cab)
        for sufixo in (
            "",
            "/xml",
            "/pdf",
            "/eventos",
            *SO_DESTE_MODELO.get(modelo, ()),
        )
    ]
    respostas.append(await cliente.post(f"{base}/reconsultar", headers=cab))
    for resposta in respostas:
        assert resposta.status_code in (404, 409, 501), resposta.text
        assert resposta.json()[CAMPO] is False, resposta.text


async def test_consultar_nao_reserva_nem_deixa_rastro(cliente, tenant_pronto) -> None:
    """Consulta repetida continua `false`, e a referência consultada emite normalmente depois."""
    corpo = pedido()
    for _ in range(2):
        assert await _pergunta(cliente, tenant_pronto, corpo["referencia"]) == (404, False)
    emitida = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert emitida.status_code == 201, emitida.text


async def test_duas_consultas_ao_mesmo_tempo_nao_se_estranham(cliente, tenant_pronto) -> None:
    ref = referencia()
    async with obter_sessionmaker()() as outra:
        await outra.execute(
            text("select pg_try_advisory_xact_lock_shared(:c)"),
            {"c": identificador(_tenant_id(tenant_pronto), f"v2:nfe:{ref}")},
        )
        assert await _pergunta(cliente, tenant_pronto, ref) == (404, False)


# ------------------------------------------------------------------ chegou, em qualquer ambiente


@pytest.mark.parametrize("ambiente", ["simulacao", "homologacao", "producao"])
async def test_registro_em_qualquer_ambiente_e_true_so_naquela_conta_e_modelo(
    cliente, tenant_pronto, monkeypatch, ambiente
) -> None:
    ref = referencia()
    await _gravar(_registro(tenant_pronto, ref, ambiente=ambiente))
    outro = await tenant_com_escopo(cliente)
    xml = await cliente.get(f"/v2/nfe/documentos/{ref}/xml", headers=tenant_pronto["cabecalho"])
    assert xml.status_code >= 400 and xml.json()[CAMPO] is True
    assert await _pergunta(cliente, tenant_pronto, ref, "nfce") == (404, False)
    assert await _pergunta(cliente, outro, ref) == (404, False)


async def test_registro_gravado_entre_a_leitura_da_rota_e_a_resposta(
    cliente, tenant_pronto, monkeypatch
) -> None:
    """A rota não achou, o pedido foi confirmado por outro processo, e só então o problema é montado."""
    ref = referencia()
    original = documentos.registro_obrigatorio

    async def atrasado(*args, **kwargs):
        try:
            return await original(*args, **kwargs)
        except ErroDeCliente:
            await _gravar(_registro(tenant_pronto, ref))
            raise

    monkeypatch.setattr(documentos, "registro_obrigatorio", atrasado)
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)


@pytest.mark.parametrize("desfecho", ["commit", "rollback"])
async def test_pedido_em_transacao_aberta_em_outro_processo(
    cliente, tenant_pronto, desfecho
) -> None:
    """Gravado e não confirmado: ninguém de fora enxerga a linha, e quem denuncia é a trava da emissão."""
    ref = referencia()
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2:nfe:{ref}")
        assert await _pergunta(cliente, tenant_pronto, ref) == (404, True), "só a trava"
        outra.add(_registro(tenant_pronto, ref))
        await outra.flush()
        assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)
        await getattr(outra, desfecho)()
    resposta = await cliente.get(
        f"/v2/nfe/documentos/{ref}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert resposta.json()[CAMPO] is (desfecho == "commit"), resposta.text


async def test_confirmacao_entre_a_trava_e_a_leitura(cliente, tenant_pronto, monkeypatch) -> None:
    """As travas vêm antes da leitura: o que foi confirmado até soltarem a trava é sempre visto."""
    ref = referencia()
    original = processamento._livres

    async def confirma_antes(*args):
        await _gravar(_registro(tenant_pronto, ref))
        return await original(*args)

    monkeypatch.setattr(processamento, "_livres", confirma_antes)
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)


async def test_registro_apagado_continua_dizendo_que_chegou(cliente, tenant_pronto) -> None:
    ref = referencia()
    for _ in range(2):  # apagada, recriada e apagada de novo: o gatilho não tropeça
        await _gravar(_registro(tenant_pronto, ref))
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(delete(DocumentoV2).where(DocumentoV2.referencia == ref))
            await sessao.commit()
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)
    assert await _pergunta(cliente, tenant_pronto, ref, "nfce") == (404, False)
    async with obter_sessionmaker()() as sessao:
        linha = (await sessao.scalars(select(ReferenciaV2Removida))).one()
        assert (linha.tenant_id, linha.modelo, linha.referencia) == (
            _tenant_id(tenant_pronto),
            "nfe",
            ref,
        )


@pytest.mark.parametrize("prefixo", ["", "venda:", "v2:nfe:"])
async def test_fatura_com_a_mesma_chave_e_true(cliente, tenant_pronto, prefixo) -> None:
    ref = referencia()
    await _gravar(
        Invoice(
            tenant_id=_tenant_id(tenant_pronto),
            idempotency_key=f"{prefixo}{ref}",
            valor_servico=1,
            descricao_servico="Serviço",
        )
    )
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)


@pytest.mark.parametrize(
    ("status", "esperado"),
    [
        (StatusLote.PENDENTE, True),
        (StatusLote.PROCESSANDO, True),
        (StatusLote.CONCLUIDO, False),
    ],
)
async def test_referencia_reservada_por_lote(cliente, tenant_pronto, status, esperado) -> None:
    """A linha do lote ainda não virou fatura; no lote encerrado, quem responde é a fatura dela."""
    ref = referencia()
    linhas = [{"linha": 1, "idempotency_key": "outra"}, {"linha": 2, "idempotency_key": ref}]
    await _gravar(BatchJob(tenant_id=_tenant_id(tenant_pronto), status=status, relatorio=linhas))
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, esperado)


async def test_venda_registrada_e_true_no_documento_e_na_venda(cliente, tenant_pronto) -> None:
    ref = referencia()
    cab = tenant_pronto["cabecalho"]
    pagamento = f"/v2/vendas/{ref}/pagamento-confirmado"
    assert (await cliente.post(pagamento, headers=cab)).json()[CAMPO] is False
    assert (await cliente.get(f"/v2/vendas/{ref}", headers=cab)).json()[CAMPO] is False
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2:venda:{ref}")
        assert (await cliente.get(f"/v2/vendas/{ref}", headers=cab)).json()[CAMPO] is True
        assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)
    await _gravar(
        Venda(
            tenant_id=_tenant_id(tenant_pronto),
            referencia=ref,
            hash_pedido="0" * 64,
            estado="aguardando_gatilho",
            corpo={},
        )
    )
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)


# ------------------------------------------------------------------ pedido atrasado e repetição


async def test_pedido_atrasado_e_repeticao_viram_um_documento_so(
    cliente, tenant_pronto, monkeypatch
) -> None:
    """O primeiro pedido chegou ao serviço e ainda não pegou a trava: a consulta diz `false`, o cliente repete com a
    mesma referência, e os dois se encontram na trava. Um documento, um número."""
    corpo = pedido()
    cab = cabecalho(tenant_pronto["cabecalho"], corpo)
    chegou, segue = asyncio.Event(), asyncio.Event()
    chamadas = 0

    async def primeira_espera(*args):
        nonlocal chamadas
        chamadas += 1
        if chamadas == 1:
            chegou.set()
            await segue.wait()
        await travar(*args)

    monkeypatch.setattr(documentos, "travar", primeira_espera)
    atrasado = asyncio.create_task(cliente.post("/v2/nfe/documentos", json=corpo, headers=cab))
    await chegou.wait()
    assert await _pergunta(cliente, tenant_pronto, corpo["referencia"]) == (404, False)
    repetido = await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)
    segue.set()
    primeiro = await atrasado
    assert sorted((primeiro.status_code, repetido.status_code)) == [200, 201]
    assert primeiro.json()["chave"] == repetido.json()["chave"]
    async with obter_sessionmaker()() as sessao:
        assert await sessao.scalar(select(func.count()).select_from(DocumentoV2)) == 1


async def test_consultas_em_paralelo_com_a_emissao_nunca_dizem_false_depois_do_registro(
    cliente, tenant_pronto
) -> None:
    """Dez consultas disputando com a emissão: depois que uma vê o documento, nenhuma volta a dizer `false`."""
    corpo = pedido()
    rota = f"/v2/nfe/documentos/{corpo['referencia']}"
    emissao = asyncio.create_task(
        cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
        )
    )
    vistos = []
    for _ in range(10):
        resposta = await cliente.get(rota, headers=tenant_pronto["cabecalho"])
        vistos.append(resposta.json()[CAMPO] if resposta.status_code == 404 else True)
    assert (await emissao).status_code == 201
    assert vistos == sorted(vistos)


async def test_emissao_sem_resposta_e_true_na_hora_e_na_consulta_seguinte(
    cliente, tenant_pronto, transporte_falso
) -> None:
    """Caso 20-b."""

    async def cai(*, url, corpo, timeout_s):
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    corpo = pedido(ambiente="homologacao")
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 504 and resposta.json()["codigo"] == "AUTORIZADOR_TIMEOUT"
    assert resposta.json()[CAMPO] is True
    xml = await cliente.get(
        f"/v2/nfe/documentos/{corpo['referencia']}/xml", headers=tenant_pronto["cabecalho"]
    )
    assert xml.status_code == 409 and xml.json()[CAMPO] is True


# ------------------------------------------------------------------ recusa da própria emissão


async def test_recusa_antes_do_registro_e_false_e_depois_e_true(cliente, tenant_pronto) -> None:
    corpo = pedido()
    cab = cabecalho(tenant_pronto["cabecalho"], corpo)
    sem_itens = {**corpo, "itens": []}
    recusada = await cliente.post("/v2/nfe/documentos", json=sem_itens, headers=cab)
    assert recusada.status_code == 422 and recusada.json()[CAMPO] is False, recusada.text
    assert (await cliente.post("/v2/nfe/documentos", json=corpo, headers=cab)).status_code == 201
    depois = await cliente.post("/v2/nfe/documentos", json=sem_itens, headers=cab)
    assert depois.status_code == 422 and depois.json()[CAMPO] is True
    outro = await cliente.post(
        "/v2/nfe/documentos",
        json={**corpo, "calculo": {**corpo["calculo"], "id": str(uuid.uuid4())}},
        headers=cab,
    )
    assert outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO" and outro.json()[CAMPO] is True


async def test_cabecalho_divergente_confere_as_duas_chaves(cliente, tenant_pronto) -> None:
    nova, usada = pedido(), referencia()
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": usada}

    async def recusa():
        resposta = await cliente.post("/v2/nfe/documentos", json=nova, headers=cab)
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
        return resposta.json()[CAMPO]

    assert await recusa() is False
    await _gravar(_registro(tenant_pronto, usada))
    assert await recusa() is True


@pytest.mark.parametrize("bruto", [b"{", b"[]", b'"x"', b"", b"{}", b'{"referencia": 7}'])
async def test_pedido_que_nao_se_le_e_true(cliente, tenant_pronto, bruto) -> None:
    resposta = await cliente.post(
        "/v2/nfe/documentos",
        content=bruto,
        headers={**tenant_pronto["cabecalho"], "Content-Type": "application/json"},
    )
    assert resposta.status_code == 422 and resposta.json()[CAMPO] is True, resposta.text


async def test_em_andamento_e_true_mesmo_que_a_trava_ja_tenha_soltado(
    cliente, tenant_pronto, monkeypatch
) -> None:
    async def ocupada(sessao, tenant_id, chave):
        raise ErroDeCliente(CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO, chave=chave)

    monkeypatch.setattr(documentos, "travar", ocupada)
    corpo = pedido()
    resposta = await cliente.post(
        "/v2/nfe/documentos", json=corpo, headers=cabecalho(tenant_pronto["cabecalho"], corpo)
    )
    assert resposta.status_code == 409 and resposta.json()[CAMPO] is True


# ------------------------------------------------------------------ evento e inutilização


async def test_evento_responde_pela_idempotencia_dele(cliente, tenant_pronto) -> None:
    """O documento existe; a pergunta é se **este** evento já foi pedido."""
    registro, idem = _registro(tenant_pronto, referencia()), referencia()
    rota = f"/v2/nfe/documentos/{registro.referencia}/eventos"
    corpo = {"tipo": "nao_existe", "idempotencia": idem, "dados": {}}
    cab = tenant_pronto["cabecalho"]

    async def pedir() -> object:
        resposta = await cliente.post(rota, json=corpo, headers=cab)
        assert resposta.status_code == 422, resposta.text
        return resposta.json()[CAMPO]

    assert await pedir() is False, "nem o documento chegou"
    await _gravar(registro)
    assert await pedir() is False, "o documento chegou, o evento não"
    reconsulta = await cliente.post(f"{rota}/{idem}/reconsultar", headers=cab)
    assert reconsulta.status_code == 404 and reconsulta.json()[CAMPO] is False
    sem_chave = await cliente.post(rota, json={"tipo": "cancelamento"}, headers=cab)
    assert sem_chave.status_code == 422 and sem_chave.json()[CAMPO] is True

    documento_id = registro.id
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2ev:{documento_id}:{idem}")
        assert await pedir() is True, "evento em andamento noutro processo"
    await _gravar(
        EventoV2(
            tenant_id=_tenant_id(tenant_pronto),
            documento_id=documento_id,
            tipo="cancelamento",
            idempotencia=idem,
            hash_pedido="0" * 64,
            estado="situacao_incerta",
        )
    )
    assert await pedir() is True


async def test_inutilizacao_responde_pela_referencia_dela(cliente, tenant_pronto) -> None:
    ref = referencia()
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": ref}

    async def pedir() -> object:
        resposta = await cliente.post(
            "/v2/nfe/inutilizacoes", json={"referencia": ref}, headers=cab
        )
        assert resposta.status_code == 422, resposta.text
        return resposta.json()[CAMPO]

    assert await pedir() is False
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2inut:nfe:{ref}")
        assert await pedir() is True
    await _gravar(
        InutilizacaoV2(
            tenant_id=_tenant_id(tenant_pronto),
            modelo="nfe",
            referencia=ref,
            hash_pedido="0" * 64,
            ambiente="producao",
            estado="situacao_incerta",
        )
    )
    assert await pedir() is True


async def test_substituicao_responde_pela_nota_nova(cliente, tenant_pronto) -> None:
    """A substituída existe sempre; o que o cliente quer saber é da referência que ele acabou de mandar."""
    antiga, nova = referencia(), referencia()
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": nova}
    for modelo in ("nfse-nacional", "nfse-municipal"):
        await _gravar(_registro(tenant_pronto, antiga, modelo=modelo))
        rota = f"/v2/{modelo}/documentos/{antiga}/substituicao"
        recusada = await cliente.post(rota, json={"referencia": nova}, headers=cab)
        assert recusada.status_code == 422 and recusada.json()[CAMPO] is False, recusada.text
        await _gravar(_registro(tenant_pronto, nova, modelo=modelo))
        depois = await cliente.post(rota, json={"referencia": nova}, headers=cab)
        assert depois.json()[CAMPO] is True
        sem_chave = await cliente.post(rota, json={}, headers=tenant_pronto["cabecalho"])
        assert sem_chave.json()[CAMPO] is True


async def test_lote_municipal_responde_pela_referencia_dele(cliente, tenant_pronto) -> None:
    ref = referencia()
    cab = {**tenant_pronto["cabecalho"], "Idempotency-Key": ref}
    outro = await tenant_com_escopo(cliente)
    base = "/v2/nfse-municipal/lotes"

    async def respostas(cabecalhos: dict) -> list[tuple[int, object]]:
        feitas = [
            await cliente.post(base, json={"referencia": ref}, headers=cabecalhos),
            await cliente.get(f"{base}/{ref}", headers=cabecalhos),
            await cliente.post(f"{base}/{ref}/reconsultar", headers=cabecalhos),
        ]
        return [(r.status_code, r.json()[CAMPO]) for r in feitas]

    assert await respostas(cab) == [(422, False), (404, False), (404, False)]
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2:nfse-municipal:lote:{ref}")
        assert await respostas(cab) == [(422, True), (404, True), (404, True)]
    await _gravar(
        NfseLoteMunicipal(
            tenant_id=_tenant_id(tenant_pronto),
            idempotency_key=f"v2:nfse-municipal:lote:{ref}",
            codigo_ibge="3550308",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            numero_lote=1,
            status=next(iter(StatusLoteMunicipal)),
            itens=[],
            prestador={},
            payload={"hash_pedido": "0" * 64},
        )
    )
    recusado = await cliente.post(base, json={"referencia": ref}, headers=cab)
    assert recusado.status_code == 422 and recusado.json()[CAMPO] is True
    alheio = {**outro["cabecalho"], "Idempotency-Key": ref}
    assert [campo for _, campo in await respostas(alheio)] == [False, False, False]


def _recebido(tenant: dict, chave: str, modelo: str) -> DocumentoRecebido:
    return DocumentoRecebido(
        tenant_id=_tenant_id(tenant),
        modelo=modelo,
        direcao="recebido",
        cnpj="12345678000195",
        tipo_interessado="CNPJ",
        ambiente="2",
        chave=chave,
        nsu="000000000000001",
        tipo="completo",
        situacao="autorizada",
        xml_completo="<doc/>",
    )


async def test_evento_do_tomador_responde_pela_idempotencia_dele(cliente, tenant_pronto) -> None:
    chave, idem = "35" + "1" * 42, referencia()
    rota = f"/v2/recebidos/{chave}/eventos"
    cab = tenant_pronto["cabecalho"]

    async def campo(metodo: str, caminho: str, corpo: dict | None = None, de=cab) -> object:
        resposta = await cliente.request(metodo, caminho, json=corpo, headers=de)
        assert resposta.status_code >= 400, resposta.text
        return resposta.json()[CAMPO]

    pedido_ruim = {"tipo": "nao_existe", "idempotencia": idem}
    assert await campo("POST", rota, pedido_ruim) is False, "nem o documento chegou"
    linha = _recebido(tenant_pronto, chave, "cte")
    await _gravar(linha)
    assert await campo("POST", rota, pedido_ruim) is False
    assert await campo("POST", f"{rota}/{idem}/reconsultar") is False
    assert await campo("POST", rota, {}) is True, "sem a chave do evento não há prova"
    assert await campo("GET", f"{rota}/desacordo/1/xml") is True
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), f"v2rec:{linha.id}:{idem}")
        assert await campo("POST", rota, pedido_ruim) is True, "em andamento noutro processo"
    evento = EventoRecebido(
        tenant_id=linha.tenant_id, documento_recebido_id=linha.id, tipo_evento="610110", sequencia=1
    )
    await _gravar(evento)
    await _gravar(
        PedidoEventoRecebido(
            tenant_id=linha.tenant_id,
            documento_recebido_id=linha.id,
            tipo="desacordo",
            idempotencia=idem,
            hash_pedido="0" * 64,
            detalhe="",
            estado="situacao_incerta",
            evento_id=evento.id,
        )
    )
    assert await campo("POST", rota, pedido_ruim) is True
    assert await campo("POST", rota, {**pedido_ruim, "idempotencia": referencia()}) is False
    outro = await tenant_com_escopo(cliente)
    assert await campo("POST", rota, pedido_ruim, outro["cabecalho"]) is False


async def test_manifestacao_responde_pela_chave_da_nota(cliente, tenant_pronto) -> None:
    chave = "35" + "2" * 42
    rota = f"/v2/recebidos/{chave}/manifestacao"

    async def campo(de: dict) -> object:
        resposta = await cliente.post(rota, json={"tipo": "nao_existe"}, headers=de["cabecalho"])
        assert resposta.status_code == 422, resposta.text
        return resposta.json()[CAMPO]

    assert await campo(tenant_pronto) is False
    async with obter_sessionmaker()() as outra:
        await travar(outra, _tenant_id(tenant_pronto), chave)
        assert await campo(tenant_pronto) is True
    await _gravar(
        NfeManifestacao(
            tenant_id=_tenant_id(tenant_pronto),
            chave=chave,
            ambiente="2",
            tipo_evento="210210",
            sequencia=1,
            xml_evento="<evento/>",
        )
    )
    assert await campo(tenant_pronto) is True
    assert await campo(await tenant_com_escopo(cliente)) is False


# ------------------------------------------------------------------ a própria prova falha


async def test_banco_fora_lento_ou_replica_e_true(cliente, tenant_pronto, monkeypatch) -> None:
    ref = referencia()

    def fora():
        raise ConnectionError("banco fora")

    async def replica(sessao):
        return True

    async def lento(sessao):
        await asyncio.Event().wait()

    for nome, troca in (
        ("obter_sessionmaker", fora),
        ("_e_replica", replica),
        ("_e_replica", lento),
    ):
        with monkeypatch.context() as trocado:
            trocado.setattr(processamento, "PRAZO_DA_PROVA_S", 0.2)
            trocado.setattr(processamento, nome, troca)
            assert await _pergunta(cliente, tenant_pronto, ref) == (404, True)
    assert await _pergunta(cliente, tenant_pronto, ref) == (404, False)


# ------------------------------------------------------------------ todos os tratadores e todas as rotas


def _limite(indisponivel: bool) -> ResultadoLimite:
    return ResultadoLimite(
        permitido=False, total=2, limite=1, restante=0, retry_after_s=1, indisponivel=indisponivel
    )


@pytest.mark.parametrize(
    ("falha", "status"),
    [
        (LimiteDoConsumidor(_limite(False), alcance="consumidor"), 429),
        (LimiteDoConsumidor(_limite(True), alcance="consumidor"), 503),
        (
            ErroRotaMunicipal(
                next(iter(CodigoRotaMunicipal)), motivo="sem emissor", pendencia="registrar"
            ),
            None,
        ),
        (CircuitoAberto(retry_after_s=3), 503),
        (CertificadoAmbiguo("dois ativos"), 409),
        (ErroCertificado("ilegível"), 422),
        (ErroCertificado("vencido", codigo="CERTIFICADO_VENCIDO"), None),
        (ErroDeCriptografia("outra chave"), 422),
    ],
    ids=lambda valor: type(valor).__name__,
)
async def test_todo_tratador_de_erro_declara(
    cliente, tenant_pronto, monkeypatch, falha, status
) -> None:
    async def levanta(*args, **kwargs):
        raise falha

    monkeypatch.setattr(documentos, "registro_obrigatorio", levanta)
    ref = referencia()
    codigo, campo = await _pergunta(cliente, tenant_pronto, ref)
    assert campo is False and codigo == (status or codigo)
    await _gravar(_registro(tenant_pronto, ref))
    assert (await _pergunta(cliente, tenant_pronto, ref))[1] is True


async def test_falha_interna_e_true_no_documento(
    app_teste, cliente, tenant_pronto, monkeypatch
) -> None:
    async def quebra(*args, **kwargs):
        raise RuntimeError("defeito")

    monkeypatch.setattr(documentos, "registro_obrigatorio", quebra)
    transporte = ASGITransport(app=app_teste, raise_app_exceptions=False)
    async with AsyncClient(transport=transporte, base_url="http://teste") as solto:
        assert await _pergunta(solto, tenant_pronto, referencia()) == (500, True)


async def test_credencial_que_nao_diz_a_conta_e_true_e_escopo_curto_ainda_prova(
    cliente, tenant_pronto
) -> None:
    ref = referencia()
    for cab in ({}, {"X-API-Key": "nbk_falsa"}):
        resposta = await cliente.get(f"/v2/nfe/documentos/{ref}", headers=cab)
        assert resposta.status_code == 401 and resposta.json()[CAMPO] is True
    leitura = await cliente.post(
        "/v1/me/rotacionar-chave", json={"escopos": ["leitura"]}, headers=tenant_pronto["cabecalho"]
    )
    cab = {"X-API-Key": leitura.json()["api_key"]}
    corpo = pedido()
    for esperado in (False, True):
        resposta = await cliente.post(
            "/v2/nfe/documentos", json=corpo, headers=cabecalho(cab, corpo)
        )
        assert resposta.status_code == 403 and resposta.json()[CAMPO] is esperado
        await _gravar(_registro(tenant_pronto, corpo["referencia"])) if not esperado else None


async def test_corpo_recusado_antes_da_rota_declara(cliente, tenant_pronto) -> None:
    """O 413 e o 400 do tamanho saem antes da autenticação: com referência, `true`; sem ela, nada foi processado."""
    grande = b"x" * (1024 * 1024 + 1)
    cab = tenant_pronto["cabecalho"]
    for caminho, esperado in (
        ("/v2/nfe/documentos", True),
        ("/v2/nfse-municipal/lotes", True),
        (f"/v2/recebidos/{'3' * 44}/manifestacao", True),
        ("/v2/recebidos/sincronizar", False),
    ):
        recusas = [
            await cliente.post(caminho, content=grande, headers=cab),
            await cliente.post(caminho, content=b"{}", headers={**cab, "Content-Length": "x"}),
        ]
        assert [r.status_code for r in recusas] == [413, 400]
        assert [r.json()[CAMPO] for r in recusas] == [esperado, esperado], caminho
    fora = await cliente.post("/v1/emissoes", content=grande, headers=cab)
    assert fora.status_code == 413 and CAMPO not in fora.json()


def _rotas(app) -> list[tuple[str, str]]:
    return [
        (metodo.upper(), caminho)
        for caminho, item in app.openapi()["paths"].items()
        if caminho.startswith("/v2/")
        for metodo in item
    ]


@pytest.mark.parametrize("com_credencial", [False, True])
async def test_todo_problema_de_toda_rota_do_v2_traz_o_campo(
    app_teste, cliente, tenant_pronto, com_credencial
) -> None:
    """Varre o OpenAPI: rota nova que responda problema sem o campo derruba este teste."""
    rotas = _rotas(app_teste)
    assert len(rotas) > 40
    problemas = 0
    for metodo, molde in rotas:
        for modelo in ("nfe", "nfse-municipal"):
            caminho = molde.replace("{modelo}", modelo).replace("{entrega_id}", UUID_VAZIO)
            caminho = re.sub(r"\{(sequencia|serie)\}", "1", caminho)
            caminho = re.sub(r"\{[^}]+\}", referencia(), caminho)
            resposta = await cliente.request(
                metodo,
                caminho,
                json=None if metodo == "GET" else {},
                headers=tenant_pronto["cabecalho"] if com_credencial else {},
            )
            if resposta.status_code < 400:
                continue
            problemas += 1
            assert type(resposta.json().get(CAMPO)) is bool, f"{metodo} {caminho}: {resposta.text}"
    assert problemas > len(rotas)


async def test_fora_do_v2_nada_muda(cliente, tenant_pronto) -> None:
    for caminho in ("/v1/nfe/" + "1" * 44, "/nada", "/v2"):
        resposta = await cliente.get(caminho, headers=tenant_pronto["cabecalho"])
        assert resposta.status_code >= 400 and CAMPO not in resposta.json()


# ------------------------------------------------------------------ leitura do caminho

R = "a" * 32


@pytest.mark.parametrize(
    ("metodo", "caminho", "esperado"),
    [
        ("POST", "/v2/nfe/documentos", Alvo("documento", ("nfe",), frozenset({"x"}))),
        ("GET", f"/v2/nfe/documentos/{R}", Alvo("documento", ("nfe",), frozenset({R}))),
        ("GET", f"/v2/nfe/documentos/{R}/", Alvo("documento", ("nfe",), frozenset({R}))),
        ("GET", f"/v2/nfe/documentos/{R}/eventos", Alvo("documento", ("nfe",), frozenset({R}))),
        (
            "POST",
            f"/v2/nfe/documentos/{R}/eventos",
            Alvo("evento", ("nfe",), frozenset({R}), frozenset({"x"})),
        ),
        (
            "POST",
            f"/v2/nfe/documentos/{R}/eventos/i1/reconsultar",
            Alvo("evento", ("nfe",), frozenset({R}), frozenset({"i1"})),
        ),
        ("POST", "/v2/nfe/inutilizacoes", Alvo("inutilizacao", ("nfe",), frozenset({"x"}))),
        (
            "POST",
            f"/v2/nfse-nacional/documentos/{R}/substituicao",
            Alvo("documento", ("nfse-nacional",), frozenset({"x"})),
        ),
        (
            "POST",
            f"/v2/nfe/documentos/{R}/regularizar",
            Alvo("documento", ("nfe",), frozenset({R})),
        ),
        (
            "POST",
            "/v2/nfse-municipal/lotes",
            Alvo("lote", ("nfse-municipal",), frozenset({"x"})),
        ),
        (
            "POST",
            f"/v2/nfse-municipal/lotes/{R}/reconsultar",
            Alvo("lote", ("nfse-municipal",), frozenset({R})),
        ),
        ("POST", f"/v2/recebidos/{R}/manifestacao", Alvo("manifestacao", (), frozenset({R}))),
        (
            "POST",
            f"/v2/recebidos/{R}/eventos",
            Alvo("evento_recebido", (), frozenset({R}), frozenset({"x"})),
        ),
        (
            "POST",
            f"/v2/recebidos/{R}/eventos/i1/reconsultar",
            Alvo("evento_recebido", (), frozenset({R}), frozenset({"i1"})),
        ),
        ("GET", f"/v2/recebidos/{R}/eventos", Alvo("evento_recebido", (), frozenset({R}))),
        ("GET", f"/v2/recebidos/{R}/xml", None),
        ("POST", "/v2/vendas", Alvo("venda", ("nfe", "nfce"), frozenset({"x"}))),
        ("GET", f"/v2/vendas/{R}", Alvo("venda", ("nfe", "nfce"), frozenset({R}))),
        ("GET", f"/v2/x/nfe/documentos/{R}", Alvo("documento", (), frozenset())),
        ("GET", "/v2/capacidades", None),
    ],
)
def test_o_caminho_diz_de_qual_referencia_se_fala(metodo, caminho, esperado) -> None:
    assert alvo_do_caminho(metodo, caminho, frozenset({"x"})) == esperado


async def test_modelo_ou_caminho_que_ninguem_conhece_nao_prova_nada(cliente, tenant_pronto) -> None:
    for modelo in ("NFE", "x/nfe"):
        assert (await _pergunta(cliente, tenant_pronto, referencia(), modelo))[1] is True


@pytest.mark.parametrize(
    ("metodo", "caminho", "status", "esperado"),
    [
        ("GET", "/v2/capacidades", 500, False),
        ("POST", "/v2/recebidos/sincronizar", 422, False),
        ("POST", "/v2/recebidos/sincronizar", 501, False),
        ("POST", "/v2/recebidos/sincronizar", 504, True),
        ("POST", "/v2/nfe/documentos", 429, True),
        ("GET", f"/v2/nfe/documentos/{R}", 429, True),
    ],
)
def test_sem_conta_ou_sem_referencia(metodo, caminho, status, esperado) -> None:
    corpo: dict[str, object] = {}
    processamento.declarar_sem_prova(metodo, caminho, corpo, status=status)
    assert corpo == {CAMPO: esperado}


async def test_rota_que_declarou_nao_e_corrigida_pela_prova(banco_limpo) -> None:
    """A rota viu a transmissão: nem a prova de ausência troca o `true` dela."""
    escopo = {"type": "http", "method": "GET", "path": f"/v2/nfe/documentos/{R}", "headers": []}
    pedido = Request({**escopo, "state": {"tenant_da_credencial": uuid.uuid4()}})
    sem_declarar: dict[str, object] = {}
    await processamento.declarar(pedido, sem_declarar, status=404)
    assert sem_declarar == {CAMPO: False}
    declarado: dict[str, object] = {CAMPO: True}
    await processamento.declarar(pedido, declarado, status=404)
    assert declarado == {CAMPO: True}


def test_o_que_a_rota_declarou_e_mantido_e_fora_do_v2_nao_entra() -> None:
    declarado: dict[str, object] = {CAMPO: False}
    processamento.declarar_sem_prova("POST", "/v2/nfe/documentos", declarado, status=500)
    assert declarado == {CAMPO: False}
    fora: dict[str, object] = {}
    processamento.declarar_sem_prova("POST", "/v1/emissoes", fora, status=500)
    assert fora == {}
