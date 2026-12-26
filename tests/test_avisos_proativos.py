"""ML-4: avisos proativos — prazo de contingência próximo, lacuna de numeração, serviço degradado em todos os
motores e as métricas de estado. PostgreSQL real; o relógio entra por parâmetro."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.consumidores import contexto
from app.core.resiliencia import executar, registro_padrao
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.contrato_v2 import DocumentoV2, InutilizacaoV2
from app.db.models.enums import TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeInutilizacao
from app.db.models.numeracao import NumeracaoNFe
from app.db.models.ops import WebhookDelivery
from app.db.models.tenant import Tenant, TenantCertificate
from app.db.session import obter_sessionmaker
from app.webhooks import avisos, proativos
from app.worker import main as worker
from sqlalchemy import select

from tests import contrato_v2_transportes_comum as transportes
from tests.contingencia_v2_comum import (
    cadastrar_endpoints,
    com_webhook,
    corpo_em_contingencia,
    emitir,
)
from tests.test_contingencia_nfce import endpoints_nfce

__all__ = ["endpoints_nfce"]

AGORA = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)
PROXIMO = "contingencia.prazo_proximo"
LACUNA = "numeracao.lacuna"
DEGRADADO = "servico.degradado"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture(autouse=True)
def _sessao_do_worker(monkeypatch):
    monkeypatch.setattr("app.db.session.obter_sessionmaker_worker", obter_sessionmaker)


async def _tenant(sessao_db, *, webhook: bool = True) -> Tenant:
    tenant = Tenant(
        slug=f"proativo-{uuid.uuid4().hex[:10]}",
        nome="Tenant proativo",
        api_key_hash=uuid.uuid4().hex,
        api_key_prefix=uuid.uuid4().hex[:8],
        webhook_url="https://erp.example.com/hook" if webhook else None,
    )
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def _documento(
    sessao_db,
    tenant: Tenant,
    *,
    numero: int | None = None,
    serie: int = 1,
    tipo: TipoDocumento = TipoDocumento.NFE,
    criado_em: datetime = AGORA - timedelta(days=3),
    protocolo: str | None = None,
    codigo_status: str | None = None,
    v2: str | None = None,
    consumidor_id: uuid.UUID | None = None,
) -> FiscalDocument:
    documento = FiscalDocument(
        tenant_id=tenant.id,
        tipo_documento=tipo,
        chave=uuid.uuid4().int.__str__()[:44].ljust(44, "0"),
        numero=None if numero is None else str(numero),
        serie=str(serie),
        protocolo=protocolo,
        codigo_status=codigo_status,
        created_at=criado_em,
    )
    sessao_db.add(documento)
    await sessao_db.flush()
    if v2 is not None:
        sessao_db.add(
            DocumentoV2(
                tenant_id=tenant.id,
                consumidor_id=consumidor_id,
                modelo="nfe",
                referencia=uuid.uuid4().hex,
                hash_pedido="0" * 64,
                ambiente=v2,
                estado="em_contingencia",
                fiscal_document_id=documento.id,
                calculo={},
            )
        )
    await sessao_db.commit()
    return documento


async def _contingencia(
    sessao_db,
    tenant: Tenant,
    *,
    prazo: datetime | None,
    status: str = "pendente",
    modelo: str = "65",
    v2: str | None = None,
    protocolo: str | None = None,
    consumidor_id: uuid.UUID | None = None,
) -> DocumentoContingencia:
    documento = await _documento(
        sessao_db, tenant, v2=v2, protocolo=protocolo, consumidor_id=consumidor_id
    )
    linha = DocumentoContingencia(
        tenant_id=tenant.id,
        fiscal_document_id=documento.id,
        modelo=modelo,
        chave=documento.chave,
        tp_emis="9" if modelo == "65" else "2",
        uf="GO",
        ambiente="2",
        autorizador="normal",
        status=status,
        emitido_em=AGORA - timedelta(hours=20),
        prazo_transmissao=prazo,
        dh_cont=AGORA - timedelta(hours=20),
        justificativa="SEFAZ de origem fora do ar",
    )
    sessao_db.add(linha)
    await sessao_db.commit()
    return linha


async def _avisos(sessao_db, tipo: str, tenant: Tenant | None = None) -> list[WebhookDelivery]:
    consulta = select(WebhookDelivery).where(WebhookDelivery.tipo_evento == tipo)
    if tenant is not None:
        consulta = consulta.where(WebhookDelivery.tenant_id == tenant.id)
    consulta = consulta.execution_options(populate_existing=True)
    return list((await sessao_db.scalars(consulta.order_by(WebhookDelivery.created_at))).all())


# ------------------------------------------------------------------ contingencia.prazo_proximo


async def _prazo(agora: datetime = AGORA) -> int:
    async with obter_sessionmaker()() as sessao:
        return await proativos.avisar_prazos_proximos(sessao, agora=agora)


@pytest.mark.parametrize(
    ("falta", "avisa"),
    [
        (timedelta(hours=6, seconds=1), False),
        (timedelta(hours=6), True),
        (timedelta(0), True),
        (timedelta(seconds=-1), False),
    ],
)
async def test_prazo_proximo_nos_limites_do_relogio(sessao_db, falta, avisa) -> None:
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, prazo=AGORA + falta)
    assert await _prazo() == int(avisa)
    assert len(await _avisos(sessao_db, PROXIMO)) == int(avisa)


async def test_prazo_proximo_um_aviso_por_chave_com_o_documento_do_v1(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=2))
    prazo = linha.prazo_transmissao
    assert await _prazo() == 1
    assert await _prazo(AGORA + timedelta(minutes=15)) == 0
    [aviso] = await _avisos(sessao_db, PROXIMO)
    assert aviso.payload == {
        "chave": linha.chave,
        "modelo": "65",
        "prazo_transmissao": prazo.isoformat(),
        "prazo_regra": aviso.payload["prazo_regra"],
    }
    assert aviso.payload["prazo_regra"]
    assert aviso.consumidor_id is None


@pytest.mark.parametrize(
    "extra",
    [
        {"status": "autorizada"},
        {"status": "rejeitada"},
        {"prazo": None},
        {"v2": "simulacao"},
        {"protocolo": "152270000000001"},
    ],
    ids=["autorizada", "rejeitada", "sem-prazo", "simulada", "documento-ja-autorizado"],
)
async def test_prazo_proximo_nao_avisa(sessao_db, extra) -> None:
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, **{"prazo": AGORA + timedelta(hours=1), **extra})
    assert await _prazo() == 0
    assert await _avisos(sessao_db, PROXIMO) == []


async def test_prazo_proximo_nao_avisa_a_substituida(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    linha = await _contingencia(
        sessao_db, tenant, prazo=AGORA + timedelta(hours=1), v2="homologacao"
    )
    anterior = await sessao_db.scalar(
        select(DocumentoV2).where(DocumentoV2.fiscal_document_id == linha.fiscal_document_id)
    )
    sessao_db.add(
        DocumentoV2(
            tenant_id=tenant.id,
            modelo="nfe",
            referencia=uuid.uuid4().hex,
            substitui_referencia=anterior.referencia,
            hash_pedido="0" * 64,
            ambiente="homologacao",
            estado="autorizado",
            calculo={},
        )
    )
    await sessao_db.commit()
    assert await _prazo() == 0


async def test_prazo_proximo_em_paralelo_da_um_so_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    for _ in range(3):
        await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    await asyncio.gather(_prazo(), _prazo())
    assert len(await _avisos(sessao_db, PROXIMO)) == 3


async def test_queda_antes_do_commit_nao_perde_nem_duplica(sessao_db, monkeypatch) -> None:
    """A marca de "já avisado" é a própria entrega: ou as duas coisas vão ao banco, ou nenhuma."""
    tenant = await _tenant(sessao_db)
    await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    async with obter_sessionmaker()() as sessao:

        async def cai() -> None:
            raise ConnectionError("o worker morreu antes do commit")

        monkeypatch.setattr(sessao, "commit", cai)
        with pytest.raises(ConnectionError):
            await proativos.avisar_prazos_proximos(sessao, agora=AGORA)
    assert await _avisos(sessao_db, PROXIMO) == []
    assert await _prazo() == 1
    assert await _prazo() == 0
    assert len(await _avisos(sessao_db, PROXIMO)) == 1


async def test_tenant_sem_webhook_recebe_o_aviso_quando_configurar(sessao_db) -> None:
    tenant = await _tenant(sessao_db, webhook=False)
    await _contingencia(sessao_db, tenant, prazo=AGORA + timedelta(hours=1))
    assert await _prazo() == 0
    tenant.webhook_url = "https://erp.example.com/hook"
    await sessao_db.commit()
    assert await _prazo() == 1


async def test_prazo_proximo_fica_no_tenant_dono(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    linha = await _contingencia(sessao_db, um, prazo=AGORA + timedelta(hours=1))
    await _contingencia(sessao_db, outro, prazo=AGORA + timedelta(days=2))
    assert await _prazo() == 1
    assert [a.payload["chave"] for a in await _avisos(sessao_db, PROXIMO, um)] == [linha.chave]
    assert await _avisos(sessao_db, PROXIMO, outro) == []


async def test_prazo_proximo_de_documento_emitido_pela_rota(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await cadastrar_endpoints(sessao_db)
    await com_webhook(cliente, tenant_pronto)
    resposta = await emitir(cliente, tenant_pronto, "nfce", corpo_em_contingencia("nfce", "9"))
    assert resposta.status_code == 201, resposta.text
    linha = await sessao_db.scalar(select(DocumentoContingencia))
    agora = linha.prazo_transmissao - timedelta(hours=1)
    assert await worker.avisar_prazos_de_contingencia({"agora": agora}) == {"enfileirados": 1}
    [aviso] = await _avisos(sessao_db, PROXIMO)
    assert aviso.payload["chave"] == resposta.json()["chave"]
    nomes = {getattr(c.coroutine, "__name__", "") for c in worker.WorkerSettings.cron_jobs}
    assert {"avisar_prazos_de_contingencia", "avisar_lacunas_de_numeracao"} <= nomes


# ------------------------------------------------------------------ numeracao.lacuna


async def _lacunas(agora: datetime = AGORA) -> tuple[int, int]:
    """(avisos enfileirados, faixas abertas)."""
    async with obter_sessionmaker()() as sessao:
        return await proativos.avisar_lacunas(sessao, agora=agora)


async def _serie(sessao_db, tenant: Tenant, *, serie: int = 1, modelo: int = 55) -> None:
    sessao_db.add(
        NumeracaoNFe(tenant_id=tenant.id, serie=serie, modelo=modelo, proximo_numero=100_000)
    )
    await sessao_db.commit()


async def _autorizada(sessao_db, tenant: Tenant, numero: int, **extra) -> FiscalDocument:
    return await _documento(sessao_db, tenant, numero=numero, protocolo="152270000000001", **extra)


async def _faixas_avisadas(sessao_db, tenant: Tenant | None = None) -> list[tuple[int, int]]:
    return sorted(
        (a.payload["inicio"], a.payload["fim"]) for a in await _avisos(sessao_db, LACUNA, tenant)
    )


async def test_lacuna_avisa_uma_vez_por_faixa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _documento(sessao_db, tenant, numero=3, codigo_status="225")  # rejeitada: não ocupa
    await _autorizada(sessao_db, tenant, 5)
    assert await _lacunas() == (1, 1)
    assert await _lacunas(AGORA + timedelta(days=1)) == (0, 1)
    [aviso] = await _avisos(sessao_db, LACUNA)
    assert aviso.payload == {
        "modelo": "55",
        "serie": 1,
        "inicio": 2,
        "fim": 4,
        "inutilizacao_disponivel": True,
        "orientacao": proativos.ORIENTACAO_COM_INUTILIZACAO,
        "ocorrido_em": AGORA.isoformat(timespec="seconds"),
    }
    assert aviso.consumidor_id is None


async def test_lacuna_em_paralelo_da_um_so_aviso(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3)
    await asyncio.gather(_lacunas(), _lacunas())
    assert await _faixas_avisadas(sessao_db) == [(2, 2)]


async def test_serie_migrada_conta_do_primeiro_numero_conhecido(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 5000, criado_em=AGORA - timedelta(days=5))
    await _autorizada(sessao_db, tenant, 5001, criado_em=AGORA - timedelta(days=4))
    assert await _lacunas() == (0, 0)
    # Regularização posterior de um número antigo não transforma o passado da migração em lacuna.
    await _autorizada(sessao_db, tenant, 100, criado_em=AGORA - timedelta(days=2))
    assert await _lacunas() == (0, 0)
    assert await _avisos(sessao_db, LACUNA) == []


@pytest.mark.parametrize(
    ("idade", "avisa"), [(timedelta(hours=24), False), (timedelta(hours=24, seconds=1), True)]
)
async def test_lacuna_so_com_mais_de_24_horas(sessao_db, idade, avisa) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3, criado_em=AGORA - idade)
    await _autorizada(sessao_db, tenant, 9, criado_em=AGORA - timedelta(minutes=1))
    assert await _lacunas() == ((1, 1) if avisa else (0, 0))


@pytest.mark.parametrize(
    "extra",
    [
        {"codigo_status": None},
        {"codigo_status": "SEM_CONF"},
        {"codigo_status": "110"},
        {"codigo_status": "218"},
        {"codigo_status": "225", "v2": "simulacao"},
    ],
    ids=["sem-veredito", "sem-confirmacao", "denegada", "numero-preso", "simulada"],
)
async def test_numero_ocupado_nao_e_lacuna(sessao_db, extra) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _documento(sessao_db, tenant, numero=2, **extra)
    await _autorizada(sessao_db, tenant, 3)
    assert await _lacunas() == (0, 0)


async def test_serie_so_de_simulacao_nao_avisa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1, v2="simulacao")
    await _autorizada(sessao_db, tenant, 7, v2="simulacao")
    assert await _lacunas() == (0, 0)


async def _inutilizada(
    sessao_db, tenant: Tenant, inicio: int, fim: int, *, cstat: str = "102", v2: str | None = None
) -> None:
    linha = NfeInutilizacao(
        tenant_id=tenant.id,
        cuf="52",
        ano="27",
        cnpj="11222333000181",
        modelo="55",
        serie="1",
        numero_inicial=str(inicio),
        numero_final=str(fim),
        justificativa="falha no sistema do emissor",
        cstat=cstat,
        created_at=AGORA - timedelta(days=2),
    )
    sessao_db.add(linha)
    await sessao_db.flush()
    if v2 is not None:
        sessao_db.add(
            InutilizacaoV2(
                tenant_id=tenant.id,
                modelo="nfe",
                referencia=uuid.uuid4().hex,
                hash_pedido="0" * 64,
                ambiente=v2,
                estado="homologada",
                nfe_inutilizacao_id=linha.id,
            )
        )
    await sessao_db.commit()


async def test_faixa_inutilizada_sai_da_lacuna_e_o_resto_nao_repete(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 10)
    assert await _lacunas() == (1, 1)
    await _inutilizada(sessao_db, tenant, 2, 4)
    # O que sobrou (5 a 9) já foi avisado dentro de 2 a 9.
    assert await _lacunas() == (0, 1)
    await _inutilizada(sessao_db, tenant, 5, 9)
    assert await _lacunas() == (0, 0)


async def test_inutilizacao_recusada_nao_ocupa(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _inutilizada(sessao_db, tenant, 2, 2, cstat="241")
    await _autorizada(sessao_db, tenant, 3)
    assert await _lacunas() == (1, 1)


async def test_modelo_sem_inutilizacao_nao_a_sugere(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    await _serie(sessao_db, tenant, serie=2, modelo=57)
    await _autorizada(sessao_db, tenant, 1, serie=2, tipo=TipoDocumento.CTE)
    await _autorizada(sessao_db, tenant, 3, serie=2, tipo=TipoDocumento.CTE)
    assert await _lacunas() == (1, 1)
    [aviso] = await _avisos(sessao_db, LACUNA)
    assert aviso.payload["modelo"] == "57" and aviso.payload["inutilizacao_disponivel"] is False
    assert aviso.payload["orientacao"] == proativos.ORIENTACAO_SEM_INUTILIZACAO
    assert "inutilize" not in aviso.payload["orientacao"]


async def test_lacuna_fica_no_tenant_dono_e_sem_webhook_so_conta(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db, webhook=False)
    for tenant, ultimo in ((um, 3), (outro, 5)):
        await _serie(sessao_db, tenant)
        await _autorizada(sessao_db, tenant, 1)
        await _autorizada(sessao_db, tenant, ultimo)
    assert await _lacunas() == (1, 2)
    assert await _faixas_avisadas(sessao_db, um) == [(2, 2)]
    assert await _faixas_avisadas(sessao_db, outro) == []


# ------------------------------------------------------------------ servico.degradado


def _quase_aberto(chave: str) -> None:
    circuito = registro_padrao.obter(chave)
    for _ in range(circuito.limite_falhas - 1):
        circuito.registrar_falha()


async def _falha(chave: str) -> None:
    async def cai() -> None:
        raise TimeoutError

    with pytest.raises(TimeoutError):
        await executar(registro_padrao, chave, cai)


async def test_consulta_de_status_que_abre_o_circuito_avisa(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    await com_webhook(cliente, tenant_pronto)

    async def cai(**_extra: object) -> bytes:
        raise TimeoutError("sem resposta")

    transporte_falso["impl"] = cai
    chave = "sefaz:GO:homologacao:55:status"
    _quase_aberto(chave)
    await cliente.get(
        "/v2/nfe/status-servico",
        params={"uf": "GO", "ambiente": "homologacao"},
        headers=tenant_pronto["cabecalho"],
    )
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert aviso.payload["servico"] == chave and aviso.payload["estado"] == "degradado"
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]


@pytest.mark.parametrize("modelo", ["mdfe", "cte"])
async def test_onb_060_servico_degradado_na_emissao_dos_outros_motores(
    modelo, cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    sefaz = await transportes.preparar(sessao_db, transporte_falso)
    await com_webhook(cliente, tenant_pronto)
    sefaz.cai = True
    codigo = transportes.CODIGO[modelo]
    chave = f"sefaz:GO:homologacao:{codigo}:{modelo}"
    _quase_aberto(chave)
    corpo = transportes.pedido(modelo)
    resposta = await transportes.emitir(cliente, tenant_pronto, modelo, corpo)
    assert resposta.status_code == 504, resposta.text
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert aviso.payload["estado"] == "degradado" and f":{codigo}:" in aviso.payload["servico"]


async def test_servico_degradado_nao_repete_na_janela_e_volta_na_seguinte(sessao_db) -> None:
    tenant = await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:58:autorizacao"

    async def avisar(agora: datetime, depois: str = "aberto") -> None:
        async with obter_sessionmaker()() as sessao:
            await avisos.avisar_circuito(
                sessao,
                tenant,
                chave_circuito=chave,
                antes="meio_aberto",
                depois=depois,
                agora=agora,
            )
            await sessao.commit()

    await avisar(AGORA)
    await avisar(AGORA + timedelta(minutes=14, seconds=59))
    assert len(await _avisos(sessao_db, DEGRADADO)) == 1
    await avisar(AGORA, depois="fechado")
    await avisar(AGORA + timedelta(minutes=15))
    assert [a.payload["estado"] for a in await _avisos(sessao_db, DEGRADADO)] == [
        "degradado",
        "normalizado",
        "degradado",
    ]


async def test_circuito_sem_tenant_no_contexto_nao_avisa(sessao_db) -> None:
    await _tenant(sessao_db)
    _quase_aberto("sefaz:GO:homologacao:57:autorizacao")
    await _falha("sefaz:GO:homologacao:57:autorizacao")
    assert await _avisos(sessao_db, DEGRADADO) == []


async def test_circuito_avisa_so_o_tenant_da_chamada_e_o_outro_motor(sessao_db) -> None:
    um, outro = await _tenant(sessao_db), await _tenant(sessao_db)
    chave = "municipio:5200258:homologacao:emitir"
    _quase_aberto(chave)
    with contexto.usando(None, um.id):
        await _falha(chave)
    assert [a.payload["servico"] for a in await _avisos(sessao_db, DEGRADADO, um)] == [chave]
    assert await _avisos(sessao_db, DEGRADADO, outro) == []


async def test_falha_ao_avisar_nao_troca_o_erro_da_chamada(sessao_db, monkeypatch) -> None:
    tenant = await _tenant(sessao_db)

    async def quebra(*_args: object, **_extra: object) -> None:
        raise RuntimeError("banco fora")

    monkeypatch.setattr(avisos, "avisar_circuito", quebra)
    chave = "sefaz:GO:homologacao:62:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, tenant.id):
        await _falha(chave)
    assert str(registro_padrao.obter(chave).estado) == "aberto"


async def test_worker_de_contingencia_avisa_o_dono(
    cliente, tenant_pronto, transporte_falso, sessao_db
) -> None:
    from tests.contingencia_v2_comum import Autoridade, cai, epec, rodar_worker

    await cadastrar_endpoints(sessao_db)
    autoridade = Autoridade()
    autoridade.evento = epec()
    transporte_falso["impl"] = autoridade
    await com_webhook(cliente, tenant_pronto)
    resposta = await emitir(cliente, tenant_pronto, "nfe", corpo_em_contingencia("nfe", "5"))
    assert resposta.status_code == 201, resposta.text
    autoridade.envio = cai
    _quase_aberto("sefaz:GO:homologacao:55:autorizacao")
    await rodar_worker(autoridade)
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]


async def test_avisos_proativos_nao_vao_ao_consumidor_vinculado(sessao_db) -> None:
    from app.db.models.consumidor import Consumidor, VinculoConsumidor

    tenant = await _tenant(sessao_db)
    vinculado = Consumidor(
        slug=f"vinc-{uuid.uuid4().hex[:8]}",
        nome="Parceiro",
        webhook_url="https://parceiro.example.com/hook",
    )
    sessao_db.add(vinculado)
    await sessao_db.flush()
    sessao_db.add(
        VinculoConsumidor(
            tenant_id=tenant.id,
            consumidor_id=vinculado.id,
            escopos=["leitura"],
            autorizado_por="dono",
        )
    )
    await sessao_db.commit()
    await _contingencia(
        sessao_db,
        tenant,
        prazo=AGORA + timedelta(hours=1),
        v2="homologacao",
        consumidor_id=vinculado.id,
    )
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1)
    await _autorizada(sessao_db, tenant, 3)
    chave = "sefaz:GO:homologacao:66:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(vinculado.id, tenant.id):
        await _falha(chave)
    assert await _prazo() == 1
    assert (await _lacunas())[0] == 1
    for tipo in (PROXIMO, LACUNA, DEGRADADO):
        assert [a.consumidor_id for a in await _avisos(sessao_db, tipo)] == [None], tipo


# ------------------------------------------------------------------ métricas


async def test_metricas_de_estado_sem_identificacao_de_cliente(
    cliente, tenant_pronto, sessao_db
) -> None:
    tenant = await _tenant(sessao_db)
    agora = datetime.now(UTC)
    linha = await _contingencia(sessao_db, tenant, prazo=agora + timedelta(days=1))
    await _contingencia(sessao_db, tenant, prazo=agora, status="sem_confirmacao", modelo="57")
    await _contingencia(sessao_db, tenant, prazo=agora, v2="simulacao")
    await _contingencia(sessao_db, tenant, prazo=agora, status="autorizada")
    certificado = await sessao_db.scalar(select(TenantCertificate))
    certificado.valido_ate = agora + timedelta(days=10)
    await sessao_db.commit()
    await _serie(sessao_db, tenant)
    await _autorizada(sessao_db, tenant, 1, criado_em=agora - timedelta(days=3))
    await _autorizada(sessao_db, tenant, 3, criado_em=agora - timedelta(days=3))
    assert await worker.avisar_lacunas_de_numeracao({}) == {"enfileirados": 1, "abertas": 1}

    texto = (await cliente.get("/metrics")).text

    for amostra in (
        'opennotas_certificados_vencendo{limiar="30"} 0',
        'opennotas_certificados_vencendo{limiar="15"} 1',
        'opennotas_certificados_vencendo{limiar="7"} 0',
        'opennotas_certificados_vencendo{limiar="1"} 0',
        'opennotas_contingencia_pendentes{modelo="65",situacao="pendente"} 1',
        'opennotas_contingencia_pendentes{modelo="57",situacao="sem_confirmacao"} 1',
        "opennotas_numeracao_lacunas 1",
    ):
        assert amostra in texto.splitlines(), amostra
    for segredo in (
        str(tenant.id),
        tenant.slug,
        linha.chave,
        tenant_pronto["tenant"]["id"],
        str(certificado.id),
    ):
        assert segredo not in texto


async def test_lacunas_sem_contagem_do_worker_nao_viram_zero(cliente) -> None:
    from app.core.redis import obter_redis

    await obter_redis().delete(proativos.CHAVE_LACUNAS)
    texto = (await cliente.get("/metrics")).text
    assert "# TYPE opennotas_numeracao_lacunas gauge" in texto
    assert not [linha for linha in texto.splitlines() if linha.startswith("opennotas_numeracao")]


async def test_metricas_seguem_respondendo_quando_a_contagem_falha(cliente, monkeypatch) -> None:
    from app.core.redis import obter_redis

    async def quebra(*_args: object, **_extra: object) -> None:
        raise RuntimeError("banco fora")

    monkeypatch.setattr(proativos, "contar_estado", quebra)
    await obter_redis().set(proativos.CHAVE_LACUNAS, "ilegivel")
    resposta = await cliente.get("/metrics")
    assert resposta.status_code == 200
    assert not [
        linha
        for linha in resposta.text.splitlines()
        if linha.startswith(("opennotas_certificados", "opennotas_contingencia", "opennotas_numer"))
    ]
    await obter_redis().delete(proativos.CHAVE_LACUNAS)


async def test_circuito_de_tenant_que_nao_existe_mais_nao_avisa(sessao_db) -> None:
    await _tenant(sessao_db)
    chave = "sefaz:GO:homologacao:67:autorizacao"
    _quase_aberto(chave)
    with contexto.usando(None, uuid.uuid4()):
        await _falha(chave)
    assert await _avisos(sessao_db, DEGRADADO) == []


async def test_worker_da_nfce_off_line_avisa_o_dono(
    cliente, tenant_pronto, endpoints_nfce, sessao_db
) -> None:
    from tests.test_nfce_regularizacao_worker import Sefaz, _agora, _emitir, _rodar

    await com_webhook(cliente, tenant_pronto)
    falhas = registro_padrao.obter("sonda").limite_falhas
    chaves = await _emitir(cliente, tenant_pronto["cabecalho"], falhas)
    sefaz = Sefaz()
    sefaz.modo = "cair"
    await _rodar(sefaz, await _agora(chaves[-1]))
    [aviso] = await _avisos(sessao_db, DEGRADADO)
    assert str(aviso.tenant_id) == tenant_pronto["tenant"]["id"]
