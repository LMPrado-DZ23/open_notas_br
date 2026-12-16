"""Trava de produção do BP-e, do BP-e TM e do BP-e TA (`app.core.transmissao.exigir_producao_habilitada`).

Cada rota que transmite recusa a produção **antes** do certificado, do número, da linha e da rede, e cada variante tem o
próprio modelo em `tenants.producao_modelos` (`bpe`, `bpe-tm`, `bpe-ta`): habilitar um não habilita os outros. O evento
usa o ambiente do documento gravado. A consulta em produção exige o escopo de emissão. O inventário das rotas está em
`tests/test_producao_trava.py`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.db.models.bpe import NumeracaoBPe
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.tenant import Tenant
from sqlalchemy import func, select

from tests import bpe_comum as c
from tests import bpe_variantes as v
from tests.test_fase2_certificado import CNPJ

VARIANTES = pytest.mark.parametrize("var", ["bpe", "tm", "ta"])
ROTA = {"bpe": "/v1/bpe", "tm": "/v1/bpe-tm", "ta": "/v1/bpe-ta"}
SLUG = {"bpe": "bpe", "tm": "bpe-tm", "ta": "bpe-ta"}
RAIZ = {"bpe": "BPe", "tm": "BPeTM", "ta": "BPeTA"}
ESCOPOS_COMPLETOS = ["leitura", "emissao", "eventos", "producao"]


@pytest.fixture(autouse=True)
def circuitos_limpos():
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def tenant(cliente, sessao_db, transporte_falso):
    dados = await c.tenant_bpe(cliente, sessao_db)
    for ambiente in ("1", "2"):
        await c.cadastrar_endpoints(sessao_db, ambiente=ambiente)
        await v.cadastrar_endpoints_variantes(sessao_db, ambiente=ambiente)
    registro = await sessao_db.get(Tenant, uuid.UUID(dados["id"]))
    registro.api_key_escopos = ESCOPOS_COMPLETOS
    await sessao_db.commit()
    return dados


def _pedido(var: str, **extra) -> dict:
    if var == "bpe":
        return {
            "serie": 1,
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
            **extra,
        }
    return v.pedido(var, **extra)


class _Espiao:
    """Transporte que só registra: a recusa tem de vir antes de qualquer chamada."""

    def __init__(self) -> None:
        self.chamadas: list[str] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.chamadas.append(url)
        raise AssertionError("a trava de produção deixou chegar à rede")


async def _nada_gravado(sessao_db) -> tuple[int, ...]:
    sessao_db.expire_all()
    return (
        await sessao_db.scalar(select(func.count()).select_from(FiscalDocument)),
        await sessao_db.scalar(select(func.count()).select_from(NfeEvento)),
        await sessao_db.scalar(select(func.count()).select_from(NumeracaoBPe)),
        await sessao_db.scalar(select(func.count()).select_from(DocumentoContingencia)),
    )


async def _habilitar(sessao_db, tenant, *modelos: str) -> None:
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    registro.producao_modelos = list(modelos) or None
    await sessao_db.commit()


@VARIANTES
async def test_emissao_em_producao_recusa_antes_de_certificado_numero_linha_e_rede(
    cliente, tenant, transporte_falso, sessao_db, monkeypatch, var
) -> None:
    from app.bpe import servico

    abertos: list[str] = []
    original = servico.certificado_do_emitente

    async def espia(*args, **kwargs):
        abertos.append("certificado")
        return await original(*args, **kwargs)

    monkeypatch.setattr(servico, "certificado_do_emitente", espia)
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    antes = await _nada_gravado(sessao_db)

    for contingencia in (
        None,
        {"dhCont": c.MOMENTO.isoformat(), "xJust": "falha de comunicacao com a sefaz"},
    ):
        corpo = _pedido(
            var, ambiente="producao", **({"contingencia": contingencia} if contingencia else {})
        )
        resposta = await cliente.post(
            f"{ROTA[var]}/emitir", json=corpo, headers={**tenant["cabecalho"], **c.idem()}
        )
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"

    assert espiao.chamadas == [] and abertos == []
    assert await _nada_gravado(sessao_db) == antes


@VARIANTES
async def test_o_modelo_de_uma_variante_nao_habilita_as_outras(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    outros = [SLUG[o] for o in SLUG if o != var]
    await _habilitar(sessao_db, tenant, *outros)
    resposta = await cliente.post(
        f"{ROTA[var]}/emitir",
        json=_pedido(var, ambiente="producao"),
        headers={**tenant["cabecalho"], **c.idem()},
    )
    assert resposta.status_code == 403
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert resposta.json()["modelo"] == SLUG[var]
    assert espiao.chamadas == []


@VARIANTES
async def test_producao_exige_o_escopo_de_producao_na_chave(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    await _habilitar(sessao_db, tenant, SLUG[var])
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    registro.api_key_escopos = ["leitura", "emissao", "eventos"]
    await sessao_db.commit()
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    resposta = await cliente.post(
        f"{ROTA[var]}/emitir",
        json=_pedido(var, ambiente="producao"),
        headers={**tenant["cabecalho"], **c.idem()},
    )
    assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE" and espiao.chamadas == []


@VARIANTES
async def test_com_modelo_e_escopo_a_emissao_de_producao_transmite(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizador
    from tests.test_bpe_variantes_rotas_v1 import _ret

    await _habilitar(sessao_db, tenant, SLUG[var])
    enviados: list[dict] = []
    _autorizador(
        transporte_falso, recepcao=lambda corpo: _ret(corpo, tp_amb="1"), enviados=enviados
    )
    resposta = await cliente.post(
        f"{ROTA[var]}/emitir",
        json=_pedido(var, ambiente="producao"),
        headers={**tenant["cabecalho"], **c.idem()},
    )
    assert resposta.status_code == 200 and resposta.json()["autorizado"] is True, resposta.text
    assert len(enviados) == 1


async def _documento_de_producao(sessao_db, tenant, var: str) -> str:
    """Documento autorizado gravado em produção, como a emissão o deixaria."""
    chave = c.PROTOCOLO and f"4326121122233300018163001000000001{abs(hash(var)) % 10**9:09d}"[:44]
    chave = (chave + "0" * 44)[:44]
    xml = f'<{RAIZ[var]} xmlns="{c.NS}"><infBPe><emit><CNPJ>{CNPJ}</CNPJ></emit></infBPe></{RAIZ[var]}>'
    sessao_db.add(
        FiscalDocument(
            tenant_id=uuid.UUID(tenant["id"]),
            tipo_documento=TipoDocumento.BPE,
            ambiente=AmbienteFiscal.PRODUCAO,
            chave=chave,
            numero="1",
            serie="1",
            codigo_status="100",
            protocolo=c.PROTOCOLO,
            xml_assinado=xml,
            xml_autorizado=f"<x>{c.PROTOCOLO}</x>",
        )
    )
    await sessao_db.commit()
    return chave


@VARIANTES
async def test_evento_de_documento_de_producao_recusa_antes_de_certificado_linha_e_rede(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    chave = await _documento_de_producao(sessao_db, tenant, var)
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    antes = await _nada_gravado(sessao_db)

    resposta = await cliente.post(
        f"{ROTA[var]}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": "passageiro desistiu da viagem"}},
        headers=tenant["cabecalho"],
    )

    assert resposta.status_code == 403, resposta.text
    assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    assert resposta.json()["modelo"] == SLUG[var]
    assert espiao.chamadas == [] and await _nada_gravado(sessao_db) == antes


@VARIANTES
async def test_evento_de_producao_com_modelo_habilitado_passa_da_trava(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizador

    chave = await _documento_de_producao(sessao_db, tenant, var)
    await _habilitar(sessao_db, tenant, SLUG[var])
    enviados: list[dict] = []
    _autorizador(
        transporte_falso,
        evento=lambda corpo: c.ret_evento(chave, tp_amb="1"),
        enviados=enviados,
    )
    resposta = await cliente.post(
        f"{ROTA[var]}/{chave}/eventos",
        json={"tipo": "cancelamento", "dados": {"justificativa": "passageiro desistiu da viagem"}},
        headers=tenant["cabecalho"],
    )
    # Passou da trava e chegou à rede (a URL de produção da variante): o desfecho é do autorizador falso.
    assert len(enviados) == 1, resposta.text


async def test_contingencia_de_producao_usa_o_modelo_da_variante(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    for var in ("bpe", "tm", "ta"):
        chave = await _documento_de_producao(sessao_db, tenant, var)
        documento = (
            await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
        ).scalar_one()
        documento.codigo_status = None
        documento.protocolo = None
        documento.xml_autorizado = None
        sessao_db.add(
            DocumentoContingencia(
                tenant_id=documento.tenant_id,
                fiscal_document_id=documento.id,
                modelo="63",
                chave=chave,
                tp_emis="2",
                uf="RS",
                ambiente="1",
                autorizador="normal",
                emitido_em=datetime.now(UTC) - timedelta(hours=1),
                status="pendente",
            )
        )
        await sessao_db.commit()
        espiao = _Espiao()
        transporte_falso["impl"] = espiao.enviar
        outros = [SLUG[o] for o in SLUG if o != var]
        await _habilitar(sessao_db, tenant, *outros)
        resposta = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=tenant["cabecalho"]
        )
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert resposta.json()["modelo"] == SLUG[var] and espiao.chamadas == []


async def test_consulta_em_producao_exige_o_escopo_de_emissao(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    from tests.test_bpe_rotas_v1 import _autorizador

    chave = await _documento_de_producao(sessao_db, tenant, "bpe")
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    registro.api_key_escopos = ["leitura"]
    await sessao_db.commit()
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar

    status = await cliente.get(
        "/v1/bpe/status", params={"uf": "RS", "ambiente": "producao"}, headers=tenant["cabecalho"]
    )
    assert (
        status.json()["codigo"] == "ESCOPO_INSUFICIENTE"
        and status.json()["escopo_exigido"] == "emissao"
    )
    consulta = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
    assert consulta.status_code == 403 and espiao.chamadas == []
    # Em homologação a consulta segue só com leitura (status é GET).
    _autorizador(transporte_falso, status=lambda corpo: c.ret_status())
    homologacao = await cliente.get(
        "/v1/bpe/status",
        params={"uf": "RS", "ambiente": "homologacao"},
        headers=tenant["cabecalho"],
    )
    assert homologacao.status_code == 200, homologacao.text
    # Com o escopo de emissão a consulta de produção segue.
    registro.api_key_escopos = ["leitura", "emissao"]
    await sessao_db.commit()
    _autorizador(
        transporte_falso, consulta=lambda corpo: c.ret_cons_sit(chave, tp_amb_protocolo="1")
    )
    liberada = await cliente.post(f"/v1/bpe/{chave}/consultar", headers=tenant["cabecalho"])
    assert liberada.status_code == 200, liberada.text


@VARIANTES
async def test_v2_recusa_producao_ate_a_homologacao_real_depois_da_habilitacao(
    cliente, tenant, sessao_db, var
) -> None:
    modelo = SLUG[var]
    corpo = {**v.pedido(var), "referencia": uuid.uuid4().hex, "ambiente": "producao"}
    if var == "bpe":
        corpo = {
            "referencia": uuid.uuid4().hex,
            "ambiente": "producao",
            "dhEmi": c.MOMENTO.isoformat(),
            "emitente": c.emitente(),
            "documento": c.documento(),
        }
    corpo["calculo"] = {
        "id": str(uuid.uuid4()),
        "motor": "fiscal-engine:v1",
        "arredondamento": "nbr5891-half-even-v1",
    }
    cabecalho = {**tenant["cabecalho"], "Idempotency-Key": corpo["referencia"]}
    rota = f"/v2/{modelo}/documentos"
    sem = await cliente.post(rota, json=corpo, headers=cabecalho)
    assert sem.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    await _habilitar(sessao_db, tenant, modelo)
    com = await cliente.post(rota, json=corpo, headers=cabecalho)
    assert com.json()["codigo"] == "CAPACIDADE_INDISPONIVEL"
    assert await _nada_gravado(sessao_db) == (0, 0, 0, 0)


@VARIANTES
async def test_chave_sem_escopo_declarado_nao_consulta_producao(
    cliente, tenant, transporte_falso, sessao_db, var
) -> None:
    """Chave anterior ao conceito de escopo (sem lista) não transmite nem consulta em produção; em homologação
    a consulta segue. É a trava que `exigir_escopo_de_consulta` acrescenta à do `deps` (que só olha a lista)."""

    chave = await _documento_de_producao(sessao_db, tenant, var)
    registro = await sessao_db.get(Tenant, uuid.UUID(tenant["id"]))
    registro.api_key_escopos = None
    await sessao_db.commit()
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    consulta = await cliente.post(f"{ROTA[var]}/{chave}/consultar", headers=tenant["cabecalho"])
    assert consulta.status_code == 403 and consulta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    assert espiao.chamadas == []


async def test_reconsulta_v2_em_producao_exige_escopo_declarado(
    cliente, tenant, transporte_falso, sessao_db
) -> None:
    from app.db.models.contrato_v2 import DocumentoV2

    chave = await _documento_de_producao(sessao_db, tenant, "bpe")
    documento = (
        await sessao_db.execute(select(FiscalDocument).where(FiscalDocument.chave == chave))
    ).scalar_one()
    referencia = uuid.uuid4().hex
    sessao_db.add(
        DocumentoV2(
            tenant_id=documento.tenant_id,
            modelo="bpe",
            referencia=referencia,
            hash_pedido="0" * 64,
            ambiente="producao",
            estado="situacao_incerta",
            fiscal_document_id=documento.id,
            calculo={},
            sequencia_aviso=0,
        )
    )
    registro = await sessao_db.get(Tenant, documento.tenant_id)
    registro.api_key_escopos = None
    await sessao_db.commit()
    espiao = _Espiao()
    transporte_falso["impl"] = espiao.enviar
    resposta = await cliente.post(
        f"/v2/bpe/documentos/{referencia}/reconsultar", headers=tenant["cabecalho"]
    )
    assert resposta.status_code == 403 and resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"
    assert espiao.chamadas == []
