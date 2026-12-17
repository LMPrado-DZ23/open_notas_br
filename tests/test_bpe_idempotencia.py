"""`Idempotency-Key` obrigatória na emissão do BP-e, do BP-e TM e do BP-e TA (`/v1/<rota>/emitir`).

Mesma mecânica da NF-e (`app/api/v1/nfe_emissao.py`): a chave tem de vir (8 a 120 caracteres, senão 422 antes do número,
do certificado e da rede), a fatura da chave é por tenant, e a trava da chave vale até o commit que grava o bilhete
"em voo", antes da rede. Mesma chave e mesmo corpo: o mesmo bilhete, uma linha, um envio; mesma chave com outro corpo:
`IDEMPOTENCIA_CONFLITO`; mesma chave com o envio de outra requisição no ar: `IDEMPOTENCIA_EM_ANDAMENTO`; depois de uma
queda (`SEM_CONF`), a repetição manda consultar e não reenvia.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from sqlalchemy import func, select, update

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_bpe_rotas_v1 import _autorizador, _pedido
from tests.test_bpe_variantes_rotas_v1 import _ret

VARIANTES = pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
ROTA = {"bpe": "/v1/bpe", "tm": "/v1/bpe-tm", "ta": "/v1/bpe-ta"}
CONTINGENCIA = {"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    await c.cadastrar_endpoints(sessao_db)
    await v.cadastrar_endpoints_variantes(sessao_db)
    return dados


def _corpo(var: str, **extra) -> dict:
    return _pedido(**extra) if var == "bpe" else v.pedido(var, **extra)


async def _emitir(cliente, tenant, var: str, chave: str | None, **extra):
    cabecalho = dict(tenant["cabecalho"])
    if chave is not None:
        cabecalho["Idempotency-Key"] = chave
    return await cliente.post(f"{ROTA[var]}/emitir", json=_corpo(var, **extra), headers=cabecalho)


def _chave() -> str:
    return f"idem-{uuid.uuid4().hex}"


async def _contagens(sessao_db) -> tuple[int, int, int, int]:
    sessao_db.expire_all()
    return (
        await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)),
        await sessao_db.scalar(select(func.count()).select_from(Invoice)),
        len((await sessao_db.scalars(c.numeracao_bpe())).all()),
        await sessao_db.scalar(select(func.count()).select_from(DocumentoContingencia)),
    )


def _autoriza(transporte_falso, enviados: list | None = None) -> None:
    _autorizador(transporte_falso, recepcao=lambda corpo: _ret(corpo), enviados=enviados)


@VARIANTES
@pytest.mark.parametrize("invalida", [None, "curta"])
async def test_sem_a_chave_ou_curta_demais_recusa_antes_de_numero_certificado_e_rede(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var, invalida
) -> None:
    from app.bpe import servico

    abertos: list[str] = []
    original = servico.certificado_do_emitente

    async def espia(*args, **kwargs):
        abertos.append("certificado")
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "certificado_do_emitente", espia)
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    antes = await _contagens(sessao_db)

    resposta = await _emitir(cliente, tenant, var, invalida)

    assert resposta.status_code == 422, resposta.text
    assert enviados == [] and abertos == []
    assert await _contagens(sessao_db) == antes


async def test_chave_longa_demais_e_recusada(cliente, tenant, transporte_falso) -> None:
    _autoriza(transporte_falso)
    resposta = await _emitir(cliente, tenant, "bpe", "x" * 121)
    assert resposta.status_code == 422


@VARIANTES
async def test_mesma_chave_e_mesmo_corpo_e_o_mesmo_bilhete_um_envio(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()

    primeira = await _emitir(cliente, tenant, var, chave)
    segunda = await _emitir(cliente, tenant, var, chave)

    assert primeira.status_code == 200 and primeira.json()["autorizado"] is True, primeira.text
    assert primeira.json()["ja_existia"] is False
    assert segunda.status_code == 200 and segunda.json()["ja_existia"] is True
    assert segunda.json()["chave"] == primeira.json()["chave"]
    assert segunda.json()["autorizado"] is True and segunda.json()["protocolo"]
    assert len(enviados) == 1
    assert await _contagens(sessao_db) == (1, 1, 1, 0)


@VARIANTES
async def test_chaves_diferentes_sao_bilhetes_diferentes(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    _autoriza(transporte_falso)
    a = await _emitir(cliente, tenant, var, _chave())
    b = await _emitir(cliente, tenant, var, _chave())
    assert a.json()["chave"] != b.json()["chave"]
    assert (await _contagens(sessao_db))[:2] == (2, 2)


@VARIANTES
async def test_mesma_chave_com_outro_corpo_e_conflito_sem_enviar(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    assert (await _emitir(cliente, tenant, var, chave)).status_code == 200

    outro = await _emitir(cliente, tenant, var, chave, serie=2)

    assert outro.status_code == 409 and outro.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    # A mensagem do conflito é fixa: não expõe chave de acesso, número nem valor do bilhete já emitido.
    assert "hash_guardado" not in outro.json() and "chave" not in outro.json()["detail"].lower()
    assert len(enviados) == 1 and (await _contagens(sessao_db))[:2] == (1, 1)


async def test_a_mesma_chave_em_outra_variante_ou_outro_documento_e_conflito(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    _autoriza(transporte_falso)
    chave = _chave()
    assert (await _emitir(cliente, tenant, "bpe", chave)).status_code == 200
    em_tm = await _emitir(cliente, tenant, "tm", chave)
    assert em_tm.status_code == 409 and em_tm.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"

    # A chave também é da NF-e e da NFS-e: fatura de outro documento com a chave, sem bilhete, é conflito.
    alheia = _chave()
    sessao_db.add(
        Invoice(
            tenant_id=uuid.UUID(tenant["id"]),
            idempotency_key=alheia,
            tipo_documento=TipoDocumento.NFE,
            valor_servico="0",
            descricao_servico="NF-e",
        )
    )
    await sessao_db.commit()
    nao_e_do_bpe = await _emitir(cliente, tenant, "bpe", alheia)
    assert nao_e_do_bpe.status_code == 409
    assert nao_e_do_bpe.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"


async def test_a_chave_e_por_tenant(cliente, tenant, transporte_falso, sessao_db) -> None:
    _autoriza(transporte_falso)
    outro = await c.tenant_bpe(cliente, sessao_db)
    chave = _chave()
    a = await _emitir(cliente, tenant, "bpe", chave)
    b = await cliente.post(
        "/v1/bpe/emitir",
        json=_corpo("bpe"),
        headers={**outro["cabecalho"], "Idempotency-Key": chave},
    )
    assert a.status_code == 200 and b.status_code == 200 and b.json()["ja_existia"] is False
    assert a.json()["chave"] != b.json()["chave"]


@VARIANTES
async def test_duas_requisicoes_simultaneas_enviam_uma_vez(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    corpos: list[bytes] = []
    iniciou = asyncio.Event()
    liberar = asyncio.Event()

    async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        corpos.append(corpo)
        iniciou.set()
        await liberar.wait()
        return _ret(corpo)

    transporte_falso["impl"] = responder
    chave = _chave()
    primeira = asyncio.create_task(_emitir(cliente, tenant, var, chave))
    await iniciou.wait()
    # A trava da chave cai no commit "em voo": a segunda chega com a primeira na rede e é recusada sem enviar.
    segunda = await _emitir(cliente, tenant, var, chave)
    assert segunda.status_code == 409 and segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert len(corpos) == 1
    liberar.set()
    final = await primeira

    assert final.status_code == 200 and final.json()["autorizado"] is True
    terceira = await _emitir(cliente, tenant, var, chave)
    assert (
        terceira.json()["ja_existia"] is True and terceira.json()["chave"] == final.json()["chave"]
    )
    assert len(corpos) == 1 and (await _contagens(sessao_db))[:2] == (1, 1)


@VARIANTES
async def test_repeticao_depois_da_queda_manda_consultar_e_nao_reenvia(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    corpos: list[bytes] = []

    async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        corpos.append(corpo)
        raise TimeoutError("o processo caiu")

    transporte_falso["impl"] = cai
    chave = _chave()
    caiu = await _emitir(cliente, tenant, var, chave)
    assert caiu.status_code == 504 and caiu.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    sessao_db.expire_all()
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    assert documento.codigo_status == "SEM_CONF"
    chave_do_bilhete = documento.chave

    repetida = await _emitir(cliente, tenant, var, chave)

    assert repetida.status_code == 504 and repetida.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
    assert "consultar" in repetida.json()["proxima_acao"]
    assert chave_do_bilhete in repetida.json()["proxima_acao"]
    assert len(corpos) == 1 and (await _contagens(sessao_db))[:2] == (1, 1)

    # A consulta resolve (o autorizador tinha recebido): a repetição passa a devolver o autorizado.
    _autorizador(
        transporte_falso,
        consulta=lambda corpo: c.ret_cons_sit(chave_do_bilhete),
    )
    consultada = await cliente.post(
        f"{ROTA[var]}/{chave_do_bilhete}/consultar", headers=tenant["cabecalho"]
    )
    assert consultada.status_code == 200
    ja = await _emitir(cliente, tenant, var, chave)
    assert ja.status_code == 200 and ja.json()["ja_existia"] is True
    assert len(corpos) == 1


async def test_envio_em_voo_que_passou_do_prazo_manda_consultar(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch
) -> None:
    """O processo caiu depois do commit e antes da resposta: o "em voo" vence com a reserva e a repetição manda
    consultar, em vez de responder "em andamento" para sempre."""
    from datetime import timedelta

    from app.api.v1 import bpe

    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    assert (await _emitir(cliente, tenant, "bpe", chave)).status_code == 200
    sessao_db.expire_all()
    documento = (await sessao_db.scalars(select(FiscalDocument))).one()
    # Volta o bilhete ao "em voo" de uma tentativa antiga, sem prova.
    documento.xml_autorizado = None
    documento.protocolo = None
    documento.codigo_status = "SEM_CONF"
    documento.mensagem_status = "transmissão em andamento: aguardando o autorizador"
    await sessao_db.commit()

    em_andamento = await _emitir(cliente, tenant, "bpe", chave)
    assert em_andamento.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"

    monkeypatch.setattr(bpe, "RESERVA_DA_EMISSAO", timedelta(seconds=-1))
    vencida = await _emitir(cliente, tenant, "bpe", chave)
    assert vencida.status_code == 504 and "consultar" in vencida.json()["proxima_acao"]
    assert len(enviados) == 1


@VARIANTES
async def test_rejeicao_repetida_devolve_a_rejeicao_gravada_sem_reenviar(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    enviados: list[dict] = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="220", com_protocolo=False),
        enviados=enviados,
    )
    chave = _chave()
    primeira = await _emitir(cliente, tenant, var, chave)
    segunda = await _emitir(cliente, tenant, var, chave)

    assert primeira.json()["autorizado"] is False and primeira.json()["cstat"] == "220"
    assert segunda.status_code == 200 and segunda.json()["ja_existia"] is True
    assert segunda.json()["cstat"] == "220" and segunda.json()["autorizado"] is False
    assert len(enviados) == 1


@VARIANTES
async def test_circuito_aberto_nao_gasta_a_chave_e_a_repeticao_envia_o_mesmo_bilhete(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var
) -> None:
    from app.bpe import servico
    from app.core.circuit import CircuitoAberto

    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    executar = servico.executar

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    monkeypatch.setattr(servico, "executar", aberto)
    fechado = await _emitir(cliente, tenant, var, chave)
    assert fechado.status_code == 504 and enviados == []
    sessao_db.expire_all()
    gravado = (await sessao_db.scalars(select(FiscalDocument))).one()
    numero, chave_do_bilhete = gravado.numero, gravado.chave
    assert gravado.codigo_status is None

    monkeypatch.setattr(servico, "executar", executar)
    repetida = await _emitir(cliente, tenant, var, chave)

    assert repetida.status_code == 200 and repetida.json()["autorizado"] is True, repetida.text
    assert repetida.json()["chave"] == chave_do_bilhete and repetida.json()["numero"] == int(numero)
    assert len(enviados) == 1 and (await _contagens(sessao_db))[:3] == (1, 1, 1)


@VARIANTES
async def test_reenvio_do_que_nunca_saiu_confere_a_producao_de_novo(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var
) -> None:
    """A habilitação foi retirada entre a primeira tentativa (circuito aberto) e a repetição: nada sai."""
    from app.bpe import servico
    from app.core.circuit import CircuitoAberto

    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    executar = servico.executar

    async def aberto(*args, **kwargs):
        raise CircuitoAberto(30)

    monkeypatch.setattr(servico, "executar", aberto)
    assert (await _emitir(cliente, tenant, var, chave)).status_code == 504
    await sessao_db.execute(update(FiscalDocument).values(ambiente="producao"))
    await sessao_db.commit()
    monkeypatch.setattr(servico, "executar", executar)

    repetida = await _emitir(cliente, tenant, var, chave)

    assert repetida.status_code == 403, repetida.text
    assert repetida.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert enviados == []
    sessao_db.expire_all()
    assert (await sessao_db.scalars(select(FiscalDocument))).one().codigo_status is None


@VARIANTES
async def test_contingencia_off_line_repetida_devolve_o_mesmo_bilhete_pendente(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    primeira = await _emitir(cliente, tenant, var, chave, contingencia=CONTINGENCIA)
    segunda = await _emitir(cliente, tenant, var, chave, contingencia=CONTINGENCIA)

    assert primeira.status_code == 200 and primeira.json()["tp_emis"] == "2"
    assert (
        segunda.json()["ja_existia"] is True and segunda.json()["chave"] == primeira.json()["chave"]
    )
    assert (
        segunda.json()["proxima_acao"]
        == f"POST /v1/contingencia/{primeira.json()['chave']}/transmitir"
    )
    assert enviados == [] and await _contagens(sessao_db) == (1, 1, 1, 1)


@VARIANTES
async def test_o_que_falha_antes_do_commit_nao_gasta_a_chave(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    """Leiaute recusado não grava fatura nem consome número: a mesma chave serve para o pedido corrigido."""
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    ruim = _corpo(var)
    ruim["emitente"]["CNPJ"] = "11111111111111"
    recusado = await cliente.post(
        f"{ROTA[var]}/emitir", json=ruim, headers={**tenant["cabecalho"], "Idempotency-Key": chave}
    )
    assert recusado.status_code == 422 and recusado.json()["codigo"] == "REGRA_LEIAUTE"
    assert await _contagens(sessao_db) == (0, 0, 0, 0)

    corrigido = await _emitir(cliente, tenant, var, chave)
    assert corrigido.status_code == 200 and corrigido.json()["ja_existia"] is False


@VARIANTES
async def test_producao_nao_habilitada_recusa_antes_da_fatura(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    _autoriza(transporte_falso)
    antes = await _contagens(sessao_db)
    recusada = await _emitir(cliente, tenant, var, _chave(), ambiente="producao")
    assert recusada.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert await _contagens(sessao_db) == antes


@VARIANTES
async def test_duplicidade_204_repetida_manda_consultar_e_nao_reenvia(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    """204 não é rejeição do bilhete (ele pode existir no autorizador): a repetição manda consultar."""
    enviados: list[dict] = []
    _autorizador(
        transporte_falso,
        recepcao=lambda corpo: _ret(corpo, cstat="204", com_protocolo=False),
        enviados=enviados,
    )
    chave = _chave()
    await _emitir(cliente, tenant, var, chave)
    repetida = await _emitir(cliente, tenant, var, chave)
    assert repetida.status_code == 504 and "consultar" in repetida.json()["proxima_acao"]
    assert len(enviados) == 1


async def test_fatura_da_chave_sem_o_bilhete_nao_e_repeticao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    """Fatura com o hash do pedido e sem bilhete (apagado por fora) não é repetição que se possa devolver, e a chave
    também não pode ser reusada em silêncio: é conflito."""
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    assert (await _emitir(cliente, tenant, "bpe", chave)).status_code == 200
    sessao_db.expire_all()
    for documento in (await sessao_db.scalars(select(FiscalDocument))).all():
        await sessao_db.delete(documento)
    await sessao_db.commit()

    resposta = await _emitir(cliente, tenant, "bpe", chave)

    assert resposta.status_code == 409 and resposta.json()["codigo"] == "IDEMPOTENCIA_CONFLITO"
    assert len(enviados) == 1


@VARIANTES
async def test_a_trava_da_chave_vale_ate_o_commit_do_bilhete_em_voo(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var
) -> None:
    """A primeira requisição pára depois de gravar a fatura e antes do commit: a segunda, com a mesma chave, espera a
    trava e é recusada em andamento, sem numerar nem enviar. Sem a trava, as duas gravariam a fatura."""
    from app.bpe import servico
    from app.core import idempotencia

    monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.3)
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    dentro = asyncio.Event()
    liberar = asyncio.Event()
    original = servico.url_servico
    chamadas = {"n": 0}

    async def url_que_espera(*args, **kwargs):
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            dentro.set()
            await liberar.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "url_servico", url_que_espera)
    chave = _chave()
    primeira = asyncio.create_task(_emitir(cliente, tenant, var, chave))
    await dentro.wait()
    segunda = await _emitir(cliente, tenant, var, chave)
    assert segunda.status_code == 409 and segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
    assert chamadas["n"] == 1 and enviados == []
    liberar.set()
    assert (await primeira).status_code == 200
    assert len(enviados) == 1 and (await _contagens(sessao_db))[:2] == (1, 1)


async def test_a_varredura_de_emissoes_presas_da_nfse_nao_olha_a_fatura_do_bpe(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch
) -> None:
    """A fatura do BP-e (`Idempotency-Key`) nasce `PROCESSANDO`: sem o filtro por tipo ela ocuparia o limite da varredura
    da NFS-e, que só sabe consultar DPS."""
    from datetime import UTC, datetime

    from app.core.config import get_settings
    from app.nfse import servico as servico_nfse
    from app.nfse.adapter import SefinMockAdapter
    from sqlalchemy import update

    _autoriza(transporte_falso)
    assert (await _emitir(cliente, tenant, "bpe", _chave())).status_code == 200
    await sessao_db.execute(update(Invoice).values(updated_at=datetime(2000, 1, 1, tzinfo=UTC)))
    await sessao_db.commit()
    tentadas: list[object] = []

    async def registra(*_a, invoice_id, **_k):
        tentadas.append(invoice_id)

    monkeypatch.setattr(servico_nfse, "reconciliar_emissao", registra)
    concluidas = await servico_nfse.reconciliar_pendentes(
        sessao_db, adapter=SefinMockAdapter("2"), settings=get_settings(), idade_min=0
    )

    assert concluidas == [] and tentadas == []


@VARIANTES
async def test_a_mesma_venda_refeita_em_contingencia_devolve_o_bilhete_gravado(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    """O modo de emissão (`contingencia`) sai da impressão do corpo, como na NF-e, na NF3e e na NFCom: a mesma chave
    e a mesma venda, agora pedida como off-line, é a repetição do bilhete já autorizado e não gera outro número."""
    enviados: list[dict] = []
    _autoriza(transporte_falso, enviados)
    chave = _chave()
    primeira = await _emitir(cliente, tenant, var, chave)
    assert primeira.status_code == 200 and primeira.json()["autorizado"] is True

    em_contingencia = await _emitir(cliente, tenant, var, chave, contingencia=CONTINGENCIA)

    assert em_contingencia.status_code == 200, em_contingencia.text
    assert (
        em_contingencia.json()["ja_existia"] is True
        and em_contingencia.json()["autorizado"] is True
    )
    assert em_contingencia.json()["chave"] == primeira.json()["chave"]
    assert len(enviados) == 1 and await _contagens(sessao_db) == (1, 1, 1, 0)

    # E o caminho inverso: a venda feita off-line e refeita como normal devolve o bilhete pendente, sem transmitir.
    outra = _chave()
    offline = await _emitir(cliente, tenant, var, outra, contingencia=CONTINGENCIA)
    refeita = await _emitir(cliente, tenant, var, outra)
    assert (
        refeita.json()["ja_existia"] is True and refeita.json()["chave"] == offline.json()["chave"]
    )
    assert refeita.json()["tp_emis"] == "2" and len(enviados) == 1
