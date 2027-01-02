"""Contagem mensal de documentos (`/v1/me/uso/documentos` e `/v1/consumidor/uso/documentos`) e data da recusa da NFS-e.

Toda linha é gravada com data própria: nada aqui depende do mês em que o teste roda.
"""

from __future__ import annotations

import base64
import itertools
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from app.api.v1 import uso_documentos as rotas
from app.core.cursor import codificar
from app.db.models.consumidor import VinculoConsumidor
from app.db.models.contrato_v2 import DocumentoV2
from app.db.models.documento_recebido import DocumentoRecebido
from app.db.models.enums import AmbienteFiscal, StatusFatura, StatusTenant, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice, InvoiceEvent
from app.db.models.tenant import Tenant
from sqlalchemy import select, update

from tests.consumidor_comum import criar_consumidor, criar_tenant, ligar_admin, vincular

MARCO = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
ABRIL = datetime(2026, 4, 10, 12, 0, tzinfo=UTC)
PRODUCAO = AmbienteFiscal.PRODUCAO
_serie = itertools.count(1)


def _chave() -> str:
    return f"{next(_serie):044d}"


@pytest.fixture
async def dono(cliente, app_teste):
    ligar_admin(app_teste)
    yield await criar_consumidor(cliente)
    app_teste.dependency_overrides.clear()


@pytest.fixture
async def empresa(cliente, dono):
    return await criar_tenant(cliente, dono)


def _documento(tenant: dict, **campos: Any) -> FiscalDocument:
    """Documento autorizado de março; cada teste troca o que lhe interessa."""
    dados: dict[str, Any] = {
        "id": uuid.uuid4(),
        "tenant_id": uuid.UUID(tenant["id"]),
        "tipo_documento": TipoDocumento.NFE,
        "ambiente": PRODUCAO,
        "chave": _chave(),
        "protocolo": "135260000000001",
        "xml_autorizado": "<x/>",
        "emitido_em": MARCO,
        "created_at": MARCO,
    }
    return FiscalDocument(**{**dados, **campos})


def _sem_prova(tenant: dict, codigo: str | None, **campos: Any) -> FiscalDocument:
    return _documento(tenant, codigo_status=codigo, protocolo=None, xml_autorizado=None, **campos)


def _fatura(tenant: dict, status: StatusFatura, **campos: Any) -> Invoice:
    dados: dict[str, Any] = {
        "id": uuid.uuid4(),
        "tenant_id": uuid.UUID(tenant["id"]),
        "idempotency_key": uuid.uuid4().hex,
        "status": status,
        "tipo_documento": TipoDocumento.NFSE,
        "ambiente": PRODUCAO,
        "valor_servico": "1",
        "descricao_servico": "servico",
        "created_at": MARCO,
    }
    return Invoice(**{**dados, **campos})


def _recusa(fatura: Invoice, quando: datetime) -> InvoiceEvent:
    return InvoiceEvent(
        tenant_id=fatura.tenant_id, invoice_id=fatura.id, tipo="rejeitada", created_at=quando
    )


def _registro(
    tenant: dict, modelo: str, *, ambiente: str = "simulacao", **campos: Any
) -> DocumentoV2:
    dados: dict[str, Any] = {
        "tenant_id": uuid.UUID(tenant["id"]),
        "modelo": modelo,
        "referencia": uuid.uuid4().hex,
        "hash_pedido": "0" * 64,
        "ambiente": ambiente,
        "estado": "autorizado",
        "calculo": {},
        "sequencia_aviso": 0,
    }
    return DocumentoV2(**{**dados, **campos})


def _recebido(tenant: dict, **campos: Any) -> DocumentoRecebido:
    dados: dict[str, Any] = {
        "tenant_id": uuid.UUID(tenant["id"]),
        "modelo": "nfe",
        "direcao": "recebido",
        "cnpj": "11222333000181",
        "ambiente": "1",
        "chave": _chave(),
        "nsu": f"{next(_serie):015d}",
        "tipo": "resumo",
        "situacao": "autorizada",
        "xml_resumo": "<r/>",
        "emissao": MARCO,
    }
    return DocumentoRecebido(**{**dados, **campos})


async def _gravar(sessao, *linhas: Any) -> None:
    """Na ordem dada, uma a uma: as chaves estrangeiras não têm relação declarada no ORM para ordenar."""
    for linha in linhas:
        sessao.add(linha)
        await sessao.flush()
    await sessao.commit()


def _tuplas(itens: list[dict]) -> dict[tuple[str, str, str, str, str], int]:
    return {
        (i["mes"], i["modelo"], i["direcao"], i["ambiente"], i["estado"]): i["total"] for i in itens
    }


async def _contar(cliente, tenant: dict, de: str = "2026-03", ate: str = "2026-03") -> dict:
    resposta = await cliente.get(
        "/v1/me/uso/documentos", params={"de": de, "ate": ate}, headers=tenant["cab"]
    )
    assert resposta.status_code == 200, resposta.text
    corpo = resposta.json()
    assert (corpo["de"], corpo["ate"], corpo["fuso"]) == (de, ate, "America/Sao_Paulo")
    return _tuplas(corpo["itens"])


async def test_cada_modelo_emitido_e_recebido(cliente, sessao_db, empresa) -> None:
    emitidos = [_documento(empresa, tipo_documento=tipo) for tipo in TipoDocumento]
    recebidos = [_recebido(empresa, modelo=m) for m in ("nfe", "cte", "mdfe", "nfse")]
    await _gravar(sessao_db, *emitidos, *recebidos)
    esperado = {("2026-03", t.value, "emitida", "producao", "autorizada"): 1 for t in TipoDocumento}
    for modelo in ("nfe", "cte", "mdfe", "nfse"):
        esperado[("2026-03", modelo, "recebida", "producao", "autorizada")] = 1
    assert await _contar(cliente, empresa) == esperado


SEM_PROVA = (
    (None, "pendente"),
    ("NAO_CONSTA", "erro"),
    ("217", "erro"),
    ("SEM_CONF", "em_duvida"),
    ("FAULT", "em_duvida"),
    ("AUTORIZADA", "em_duvida"),
    ("100", "em_duvida"),
    ("103", "em_duvida"),
    ("105", "em_duvida"),
    ("204", "em_duvida"),
    ("539", "em_duvida"),
    ("OUTRO", "em_duvida"),
    ("225", "rejeitada"),
    ("999", "rejeitada"),
    ("CANCELADA", "cancelada"),
    ("101", "cancelada"),
    # Inutilização de numeração não é cancelamento.
    ("102", "rejeitada"),
    ("110", "denegada"),
    ("302", "denegada"),
)


@pytest.mark.parametrize(("codigo", "estado"), SEM_PROVA)
async def test_cada_estado_pelo_codigo_gravado(cliente, sessao_db, empresa, codigo, estado) -> None:
    await _gravar(sessao_db, _sem_prova(empresa, codigo))
    assert await _contar(cliente, empresa) == {("2026-03", "nfe", "emitida", "producao", estado): 1}


@pytest.mark.parametrize(
    ("campos", "estado"),
    [
        ({"codigo_status": "100"}, "autorizada"),
        ({"codigo_status": "AUTORIZADA", "xml_autorizado": None}, "autorizada"),
        ({"cancelado_em": ABRIL}, "cancelada"),
        ({"codigo_status": "110"}, "denegada"),
        # O transporte não tem denegação, e o protocolo sem XML pode ser o da rejeição.
        ({"tipo_documento": TipoDocumento.CTE, "codigo_status": "302"}, "autorizada"),
        (
            {"tipo_documento": TipoDocumento.CTE, "codigo_status": "302", "xml_autorizado": None},
            "rejeitada",
        ),
    ],
)
async def test_estado_com_prova(cliente, sessao_db, empresa, campos, estado) -> None:
    documento = _documento(empresa, **campos)
    modelo = documento.tipo_documento.value
    await _gravar(sessao_db, documento)
    assert await _contar(cliente, empresa) == {
        ("2026-03", modelo, "emitida", "producao", estado): 1
    }


@pytest.mark.parametrize(
    ("status", "estado"),
    [
        (StatusFatura.PENDENTE, "pendente"),
        (StatusFatura.PROCESSANDO, "em_duvida"),
        (StatusFatura.REJEITADA, "rejeitada"),
        (StatusFatura.ERRO, "erro"),
        (StatusFatura.CANCELADA, "cancelada"),
        (StatusFatura.AUTORIZADA, "em_duvida"),
    ],
)
async def test_nfse_sem_documento_conta_pela_fatura(
    cliente, sessao_db, empresa, status, estado
) -> None:
    await _gravar(sessao_db, _fatura(empresa, status))
    assert await _contar(cliente, empresa) == {
        ("2026-03", "nfse", "emitida", "producao", estado): 1
    }


async def test_nada_conta_em_dobro(cliente, sessao_db, empresa) -> None:
    # NFS-e autorizada: fatura e documento. NF-e: documento e registro do v2. Fatura de outro modelo sem documento: nada.
    nfse = _fatura(empresa, StatusFatura.AUTORIZADA)
    nfe = _documento(empresa)
    await _gravar(
        sessao_db,
        nfse,
        _documento(empresa, tipo_documento=TipoDocumento.NFSE, invoice_id=nfse.id),
        nfe,
        _registro(empresa, "nfe", ambiente="producao", fiscal_document_id=nfe.id),
        _registro(empresa, "nfe", ambiente="producao", fiscal_document_id=nfe.id),
        _fatura(empresa, StatusFatura.PENDENTE, tipo_documento=TipoDocumento.NFE),
        # A mesma nota nossa volta pela distribuição: conta só como emitida.
        _recebido(empresa, chave=nfe.chave),
    )
    assert await _contar(cliente, empresa) == {
        ("2026-03", "nfse", "emitida", "producao", "autorizada"): 1,
        ("2026-03", "nfe", "emitida", "producao", "autorizada"): 1,
    }


async def test_recebida_por_dois_cnpj_conta_uma_vez_com_o_estado_mais_grave(
    cliente, sessao_db, empresa
) -> None:
    cancelada, denegada = _chave(), _chave()
    await _gravar(
        sessao_db,
        _recebido(empresa, chave=cancelada),
        _recebido(empresa, chave=cancelada, cnpj="11222333000262", situacao="cancelada"),
        _recebido(empresa, chave=denegada),
        _recebido(empresa, chave=denegada, cnpj="11222333000262", situacao="denegada"),
        _recebido(empresa, ambiente="2"),
    )
    assert await _contar(cliente, empresa) == {
        ("2026-03", "nfe", "recebida", "producao", "cancelada"): 1,
        ("2026-03", "nfe", "recebida", "producao", "denegada"): 1,
        ("2026-03", "nfe", "recebida", "homologacao", "autorizada"): 1,
    }


async def test_simulacao_separada_de_homologacao_e_producao(cliente, sessao_db, empresa) -> None:
    simulada = _documento(empresa, ambiente=AmbienteFiscal.HOMOLOGACAO)
    registro_nfse = _registro(empresa, "nfse-nacional")
    registro_autorizada = _registro(empresa, "nfse-municipal")
    homologada = _documento(empresa, ambiente=AmbienteFiscal.HOMOLOGACAO)
    autorizada = _fatura(
        empresa,
        StatusFatura.AUTORIZADA,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
        idempotency_key=f"v2:nfse-municipal:{registro_autorizada.referencia}",
    )
    await _gravar(
        sessao_db,
        simulada,
        # Dois registros de simulação do mesmo documento não o contam duas vezes.
        _registro(empresa, "nfe", fiscal_document_id=simulada.id),
        _registro(empresa, "nfe", fiscal_document_id=simulada.id),
        # O registro do `/v2` em homologação não é simulação.
        homologada,
        _registro(empresa, "nfe", ambiente="homologacao", fiscal_document_id=homologada.id),
        _documento(empresa),
        registro_nfse,
        _fatura(
            empresa,
            StatusFatura.REJEITADA,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            idempotency_key=f"v2:nfse-nacional:{registro_nfse.referencia}",
        ),
        registro_autorizada,
        autorizada,
        _documento(
            empresa,
            tipo_documento=TipoDocumento.NFSE,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            invoice_id=autorizada.id,
        ),
    )
    assert await _contar(cliente, empresa) == {
        ("2026-03", "nfe", "emitida", "simulacao", "autorizada"): 1,
        ("2026-03", "nfe", "emitida", "homologacao", "autorizada"): 1,
        ("2026-03", "nfe", "emitida", "producao", "autorizada"): 1,
        ("2026-03", "nfse", "emitida", "simulacao", "rejeitada"): 1,
        ("2026-03", "nfse", "emitida", "simulacao", "autorizada"): 1,
    }


#: Meia-noite de Brasília é 03:00 UTC.
VIRADAS = [
    (datetime(2026, 4, 1, 2, 59, 59, tzinfo=UTC), "2026-03"),
    (datetime(2026, 4, 1, 3, 0, 0, tzinfo=UTC), "2026-04"),
    (datetime(2027, 1, 1, 2, 59, 59, tzinfo=UTC), "2026-12"),
    (datetime(2027, 1, 1, 3, 0, 0, tzinfo=UTC), "2027-01"),
]


@pytest.mark.parametrize(("instante", "mes"), VIRADAS)
async def test_virada_de_mes_a_meia_noite_de_brasilia(
    cliente, sessao_db, empresa, instante, mes
) -> None:
    await _gravar(
        sessao_db,
        _documento(empresa, emitido_em=instante, created_at=instante),
        _documento(
            empresa, tipo_documento=TipoDocumento.NFCE, emitido_em=None, created_at=instante
        ),
        _recebido(empresa, emissao=instante),
        _recebido(empresa, modelo="cte", emissao=None, created_at=instante),
        _fatura(empresa, StatusFatura.ERRO, created_at=instante),
        _fatura(empresa, StatusFatura.REJEITADA, created_at=instante),
    )
    esperado = {
        (mes, "nfe", "emitida", "producao", "autorizada"): 1,
        (mes, "nfce", "emitida", "producao", "autorizada"): 1,
        (mes, "nfe", "recebida", "producao", "autorizada"): 1,
        (mes, "cte", "recebida", "producao", "autorizada"): 1,
        (mes, "nfse", "emitida", "producao", "erro"): 1,
        (mes, "nfse", "emitida", "producao", "rejeitada"): 1,
    }
    assert await _contar(cliente, empresa, mes, mes) == esperado
    ano, numero = map(int, mes.split("-"))
    vizinho = (
        f"{ano}-{numero - 1:02d}" if numero == 4 or numero == 12 else f"{ano}-{numero + 1:02d}"
    )
    assert await _contar(cliente, empresa, vizinho, vizinho) == {}


@pytest.mark.parametrize(
    ("emitido_em", "criado_em", "fatura_em"),
    [
        # O envio síncrono de NF-e regravou `emitido_em` com a hora da autorização.
        (ABRIL, MARCO, None),
        # Emitido antes de gravado (contingência, importação): vale a emissão.
        (MARCO, ABRIL, None),
        # A NFS-e ganha documento só na autorização: vale o pedido.
        (ABRIL, ABRIL, MARCO),
        (None, MARCO, None),
    ],
)
async def test_o_mes_e_o_da_emissao_nao_o_da_autorizacao(
    cliente, sessao_db, empresa, emitido_em, criado_em, fatura_em
) -> None:
    campos: dict[str, Any] = {"emitido_em": emitido_em, "created_at": criado_em}
    if fatura_em is not None:
        fatura = _fatura(empresa, StatusFatura.AUTORIZADA, created_at=fatura_em)
        campos |= {"tipo_documento": TipoDocumento.NFSE, "invoice_id": fatura.id}
        await _gravar(sessao_db, fatura)
    await _gravar(sessao_db, _documento(empresa, **campos))
    assert [chave[0] for chave in await _contar(cliente, empresa, "2026-03", "2026-04")] == [
        "2026-03"
    ]


async def test_varios_meses_numa_resposta(cliente, sessao_db, empresa) -> None:
    await _gravar(
        sessao_db, _documento(empresa), _documento(empresa, emitido_em=ABRIL, created_at=ABRIL)
    )
    assert await _contar(cliente, empresa, "2026-03", "2026-04") == {
        ("2026-03", "nfe", "emitida", "producao", "autorizada"): 1,
        ("2026-04", "nfe", "emitida", "producao", "autorizada"): 1,
    }


@pytest.mark.parametrize(
    "params",
    [
        {"de": "2026-04", "ate": "2026-03"},
        {"de": "2025-03", "ate": "2026-03"},
        {"de": "2026-13"},
        {"ate": "2026-1"},
        {"de": "1999-01", "ate": "1999-01"},
    ],
)
async def test_periodo_invalido(cliente, empresa, params) -> None:
    resposta = await cliente.get("/v1/me/uso/documentos", params=params, headers=empresa["cab"])
    assert resposta.status_code == 422, resposta.text


async def test_sem_periodo_vale_o_mes_corrente_de_brasilia(
    cliente, sessao_db, empresa, monkeypatch
) -> None:
    monkeypatch.setattr(rotas, "hoje_em_brasilia", lambda: date(2026, 4, 30))
    await _gravar(
        sessao_db, _documento(empresa), _documento(empresa, emitido_em=ABRIL, created_at=ABRIL)
    )
    resposta = await cliente.get("/v1/me/uso/documentos", headers=empresa["cab"])
    assert (resposta.json()["de"], resposta.json()["ate"]) == ("2026-04", "2026-04")
    assert [i["mes"] for i in resposta.json()["itens"]] == ["2026-04"]
    # Doze meses é o teto.
    doze = await cliente.get(
        "/v1/me/uso/documentos", params={"de": "2025-05"}, headers=empresa["cab"]
    )
    assert doze.status_code == 200 and len(doze.json()["itens"]) == 2


async def _de_uma(cliente, cab: dict, tenant_id: str):
    return await cliente.get(
        f"/v1/consumidor/tenants/{tenant_id}/uso/documentos",
        params={"de": "2026-03", "ate": "2026-03"},
        headers=cab,
    )


def _total(resposta) -> int:
    assert resposta.status_code == 200, resposta.text
    return sum(i["total"] for i in resposta.json()["itens"])


async def _das_empresas(cliente, cab: dict, **params: Any):
    return await cliente.get(
        "/v1/consumidor/uso/documentos",
        params={"de": "2026-03", "ate": "2026-03", **params},
        headers=cab,
    )


def _por_empresa(resposta) -> dict[str, tuple[str, int]]:
    assert resposta.status_code == 200, resposta.text
    return {
        e["tenant_id"]: (e["relacao"], sum(i["total"] for i in e["itens"]))
        for e in resposta.json()["empresas"]
    }


async def test_isolamento_entre_empresas_e_consumidores(cliente, sessao_db, dono, empresa) -> None:
    outro = await criar_consumidor(cliente)
    alheia = await criar_tenant(cliente, outro)
    segunda = await criar_tenant(cliente, dono)
    nfse = _fatura(alheia, StatusFatura.ERRO)
    await _gravar(
        sessao_db,
        _documento(empresa),
        _documento(alheia),
        _documento(alheia),
        _recebido(alheia),
        nfse,
    )
    assert await _contar(cliente, segunda) == {}
    assert sum((await _contar(cliente, empresa)).values()) == 1
    assert _por_empresa(await _das_empresas(cliente, dono["cab"])) == {
        empresa["id"]: ("dono", 1),
        segunda["id"]: ("dono", 0),
    }
    assert _por_empresa(await _das_empresas(cliente, outro["cab"])) == {alheia["id"]: ("dono", 4)}
    de_outro = await _de_uma(cliente, dono["cab"], alheia["id"])
    inexistente = await _de_uma(cliente, dono["cab"], str(uuid.uuid4()))
    assert de_outro.status_code == inexistente.status_code == 404
    assert de_outro.json()["detail"] == inexistente.json()["detail"]
    assert set(de_outro.json()) == set(inexistente.json())
    assert _total(await _de_uma(cliente, dono["cab"], segunda["id"])) == 0
    assert _total(await _de_uma(cliente, dono["cab"], empresa["id"])) == 1
    assert _total(await _de_uma(cliente, outro["cab"], alheia["id"])) == 4


async def test_vinculado_so_ve_com_leitura_e_sem_delegacao(
    cliente, sessao_db, dono, empresa
) -> None:
    await _gravar(sessao_db, _documento(empresa))
    leitor = await criar_consumidor(cliente)
    emissor = await criar_consumidor(cliente)
    vinculo = await vincular(cliente, empresa, leitor, ["leitura"])
    await vincular(cliente, empresa, emissor, ["emissao"])
    assert _por_empresa(await _das_empresas(cliente, leitor["cab"])) == {
        empresa["id"]: ("vinculado", 1)
    }
    assert _por_empresa(await _das_empresas(cliente, emissor["cab"])) == {}
    assert (await _de_uma(cliente, emissor["cab"], empresa["id"])).status_code == 404
    assert _total(await _de_uma(cliente, leitor["cab"], empresa["id"])) == 1
    # A credencial do vínculo não chega a `/v1/me`.
    pela_chave = await cliente.get("/v1/me/uso/documentos", headers=vinculo["cab"])
    assert pela_chave.status_code == 403

    alvo = update(VinculoConsumidor).where(VinculoConsumidor.id == uuid.UUID(vinculo["id"]))
    await sessao_db.execute(
        alvo.values(escopos=["leitura", "exportacao"], delegacao={"documentos": ["nfe"]})
    )
    await sessao_db.commit()
    assert _por_empresa(await _das_empresas(cliente, leitor["cab"])) == {}
    await sessao_db.execute(alvo.values(delegacao=None, escopos=["leitura"], revogado_em=MARCO))
    await sessao_db.commit()
    assert _por_empresa(await _das_empresas(cliente, leitor["cab"])) == {}


async def test_cursor_com_empresa_de_outro_consumidor_e_como_o_de_inexistente(
    cliente, sessao_db, dono, empresa
) -> None:
    """O cursor diz a posição, não a empresa: com a de outro consumidor, a resposta é a de uma que não existe."""
    outro = await criar_consumidor(cliente)
    alheia = await criar_tenant(cliente, outro)
    minha = await criar_tenant(cliente, dono)
    await _gravar(sessao_db, _documento(alheia), _documento(minha))
    criada = await sessao_db.scalar(
        select(Tenant.created_at).where(Tenant.id == uuid.UUID(alheia["id"]))
    )

    de_alheia, de_nada = [
        await _das_empresas(cliente, dono["cab"], cursor=codificar(criada, identificador))
        for identificador in (uuid.UUID(alheia["id"]), uuid.uuid4())
    ]

    # `minha` foi criada depois da alheia: vem nas duas, e a de outro consumidor em nenhuma.
    assert _por_empresa(de_alheia) == {minha["id"]: ("dono", 1)}
    assert (de_alheia.status_code, de_alheia.content) == (de_nada.status_code, de_nada.content)
    assert alheia["id"] not in de_alheia.text


async def test_paginacao_por_empresa(cliente, dono, empresa) -> None:
    outras = [await criar_tenant(cliente, dono) for _ in range(2)]
    primeira = await _das_empresas(cliente, dono["cab"], limite=2)
    segunda = await _das_empresas(
        cliente, dono["cab"], limite=2, cursor=primeira.json()["proximo_cursor"]
    )
    assert segunda.json()["proximo_cursor"] is None
    assert [*_por_empresa(primeira), *_por_empresa(segunda)] == [
        t["id"] for t in (empresa, *outras)
    ]
    exata = await _das_empresas(cliente, dono["cab"], limite=3)
    assert exata.json()["proximo_cursor"] is None
    # Lixo e data sem fuso (que o banco não compararia) são recusa, nunca 500.
    sem_fuso = base64.urlsafe_b64encode(f"2026-01-01T00:00:00|{empresa['id']}".encode()).decode()
    for forjado in ("forjado", sem_fuso):
        ruim = await _das_empresas(cliente, dono["cab"], cursor=forjado)
        assert ruim.status_code == 422, ruim.text


async def test_vinculo_que_cai_entre_duas_paginas_nao_faz_pular_empresa(
    cliente, sessao_db, dono
) -> None:
    leitor = await criar_consumidor(cliente)
    tenants = [await criar_tenant(cliente, dono) for _ in range(4)]
    vinculos = [await vincular(cliente, t, leitor, ["leitura"]) for t in tenants]
    primeira = await _das_empresas(cliente, leitor["cab"], limite=2)
    assert list(_por_empresa(primeira)) == [t["id"] for t in tenants[:2]]
    await sessao_db.execute(
        update(VinculoConsumidor)
        .where(VinculoConsumidor.id == uuid.UUID(vinculos[0]["id"]))
        .values(revogado_em=MARCO)
    )
    await sessao_db.commit()
    segunda = await _das_empresas(
        cliente, leitor["cab"], limite=2, cursor=primeira.json()["proximo_cursor"]
    )
    assert list(_por_empresa(segunda)) == [t["id"] for t in tenants[2:]]


async def test_empresa_suspensa_continua_para_o_dono(cliente, sessao_db, dono, empresa) -> None:
    leitor = await criar_consumidor(cliente)
    await vincular(cliente, empresa, leitor, ["leitura"])
    await _gravar(sessao_db, _documento(empresa))
    # Encerrar é suspender e revogar os vínculos, sem apagar a empresa nem os documentos.
    await sessao_db.execute(
        update(Tenant)
        .where(Tenant.id == uuid.UUID(empresa["id"]))
        .values(status=StatusTenant.SUSPENSO)
    )
    await sessao_db.execute(update(VinculoConsumidor).values(revogado_em=MARCO))
    await sessao_db.commit()
    assert _por_empresa(await _das_empresas(cliente, dono["cab"])) == {empresa["id"]: ("dono", 1)}
    assert _total(await _de_uma(cliente, dono["cab"], empresa["id"])) == 1
    assert _por_empresa(await _das_empresas(cliente, leitor["cab"])) == {}
    assert (await _de_uma(cliente, leitor["cab"], empresa["id"])).status_code == 404


async def test_ultimo_emitido_em_e_so_de_producao_autorizada_ou_cancelada(
    cliente, sessao_db, dono, empresa
) -> None:
    sem_producao = await criar_tenant(cliente, dono)
    nfse = _fatura(empresa, StatusFatura.AUTORIZADA, created_at=ABRIL)
    depois = datetime(2026, 5, 20, tzinfo=UTC)
    await _gravar(
        sessao_db,
        _documento(empresa),
        nfse,
        # Vale a data de emissão (o pedido, em abril), não a da autorização.
        _documento(
            empresa,
            tipo_documento=TipoDocumento.NFSE,
            invoice_id=nfse.id,
            cancelado_em=depois,
            emitido_em=depois,
            created_at=depois,
        ),
        _documento(empresa, ambiente=AmbienteFiscal.HOMOLOGACAO, emitido_em=depois),
        _sem_prova(empresa, "225", emitido_em=depois, created_at=depois),
        _recebido(empresa, emissao=depois),
        _documento(sem_producao, ambiente=AmbienteFiscal.HOMOLOGACAO),
    )
    resposta = await _das_empresas(cliente, dono["cab"])
    ultimas = {e["tenant_id"]: e["ultimo_emitido_em"] for e in resposta.json()["empresas"]}
    assert datetime.fromisoformat(ultimas[empresa["id"]]) == ABRIL
    assert ultimas[sem_producao["id"]] is None
    # Não depende do período pedido.
    pela_chave = await cliente.get(
        "/v1/me/uso/documentos", params={"de": "2020-01", "ate": "2020-01"}, headers=empresa["cab"]
    )
    assert datetime.fromisoformat(pela_chave.json()["ultimo_emitido_em"]) == ABRIL


async def test_credencial_sem_leitura_nao_conta(cliente, dono) -> None:
    so_cria = await criar_consumidor(cliente, escopos=["tenants"])
    assert (await _das_empresas(cliente, so_cria["cab"])).status_code == 403
    assert (await _de_uma(cliente, so_cria["cab"], str(uuid.uuid4()))).status_code == 403


async def test_data_da_recusa_na_listagem_e_na_consulta(cliente, sessao_db, empresa) -> None:
    recusada = _fatura(empresa, StatusFatura.REJEITADA)
    reenviada = _fatura(empresa, StatusFatura.PROCESSANDO)
    sem_trilha = _fatura(empresa, StatusFatura.REJEITADA)
    await _gravar(
        sessao_db,
        recusada,
        reenviada,
        sem_trilha,
        _recusa(recusada, MARCO),
        _recusa(recusada, ABRIL),
        _recusa(reenviada, MARCO),
    )
    lista = await cliente.get("/v1/emissoes", headers=empresa["cab"])
    datas = {n["invoice_id"]: n["recusada_em"] for n in lista.json()}
    assert datetime.fromisoformat(datas.pop(str(recusada.id))) == ABRIL
    assert datas == {str(reenviada.id): None, str(sem_trilha.id): None}
    uma = await cliente.get(f"/v1/emissoes/{recusada.id}", headers=empresa["cab"])
    assert datetime.fromisoformat(uma.json()["recusada_em"]) == ABRIL
    outra = await cliente.get(f"/v1/emissoes/{reenviada.id}", headers=empresa["cab"])
    assert outra.json()["recusada_em"] is None
    # A contagem é pela emissão: as três são de março, e a recusa de abril não leva a nota para lá.
    assert await _contar(cliente, empresa, "2026-03", "2026-04") == {
        ("2026-03", "nfse", "emitida", "producao", "em_duvida"): 1,
        ("2026-03", "nfse", "emitida", "producao", "rejeitada"): 2,
    }


@pytest.mark.parametrize("autorizada", [False, True])
async def test_reenvio_depois_de_falha_conta_no_envio_da_ultima_emissao(
    cliente, sessao_db, empresa, autorizada
) -> None:
    """Pedido em janeiro, recusado; reenviado em março, com erro; reenviado em maio, e retomado em junho. A retomada
    não conta (é a mesma DPS): vale maio, tenha ou não autorizado."""
    janeiro, marco, maio, junho = (datetime(2026, mes, 15, 12, tzinfo=UTC) for mes in (1, 3, 5, 6))
    estado = StatusFatura.AUTORIZADA if autorizada else StatusFatura.PROCESSANDO
    fatura = _fatura(empresa, estado, created_at=janeiro)
    eventos = [
        InvoiceEvent(
            tenant_id=fatura.tenant_id,
            invoice_id=fatura.id,
            tipo=tipo,
            created_at=quando + timedelta(minutes=minuto),
        )
        for tipo, quando, minuto in (
            ("envio_iniciado", janeiro, 0),
            ("rejeitada", janeiro, 1),
            ("envio_iniciado", marco, 0),
            ("erro_sefin", marco, 1),
            ("envio_iniciado", maio, 0),
            ("timeout_ambiguo", maio, 1),
            ("envio_iniciado", junho, 0),
        )
    ]
    nota = [
        _documento(
            empresa,
            tipo_documento=TipoDocumento.NFSE,
            invoice_id=fatura.id,
            emitido_em=maio,
            created_at=junho,
        )
    ]
    # A falha de outra fatura, entre o envio de maio e a retomada, não vale para a primeira.
    outra = _fatura(empresa, StatusFatura.REJEITADA, created_at=datetime(2026, 4, 15, tzinfo=UTC))
    await _gravar(sessao_db, fatura, *eventos, *(nota if autorizada else []))
    await _gravar(sessao_db, outra, _recusa(outra, maio + timedelta(minutes=2)))

    esperado = ("2026-05", "nfse", "emitida", "producao")
    assert await _contar(cliente, empresa, "2026-01", "2026-06") == {
        (*esperado, "autorizada" if autorizada else "em_duvida"): 1,
        ("2026-04", "nfse", "emitida", "producao", "rejeitada"): 1,
    }


@pytest.mark.parametrize(
    ("envios", "mes"),
    [
        # No mesmo instante da falha o envio não veio depois dela: vale o pedido.
        ((3,), "2026-01"),
        # O primeiro depois da falha é o de maio, mesmo com outro empatado com ela.
        ((3, 5), "2026-05"),
    ],
)
async def test_envio_no_mesmo_instante_da_falha_nao_conta_como_depois_dela(
    cliente, sessao_db, empresa, envios, mes
) -> None:
    janeiro, marco = (datetime(2026, m, 15, 12, tzinfo=UTC) for m in (1, 3))
    fatura = _fatura(empresa, StatusFatura.ERRO, created_at=janeiro)
    eventos = [
        InvoiceEvent(
            tenant_id=fatura.tenant_id,
            invoice_id=fatura.id,
            tipo=tipo,
            created_at=quando,
        )
        for tipo, quando in (
            ("erro_sefin", marco),
            *(("envio_iniciado", datetime(2026, m, 15, 12, tzinfo=UTC)) for m in envios),
        )
    ]
    await _gravar(sessao_db, fatura, *eventos)

    assert await _contar(cliente, empresa, "2026-01", "2026-06") == {
        (mes, "nfse", "emitida", "producao", "erro"): 1
    }
