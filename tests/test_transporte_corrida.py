"""Reprodução: duas transmissões simultâneas da mesma chave (CT-e/MDF-e).

Com o pré-check do patch 05, o replay **sequencial** devolve o documento existente. Mas duas chamadas
simultâneas passam as duas pelo `select`, **as duas transmitem** e a segunda morre no
`uq_fiscal_documents_tenant_chave` — depois de uma chamada real ao autorizador.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from app.api.v1 import transportes_transmissao as tt
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker

from tests.trava_controlada import ate, controlar_trava

CHAVE = "35261211222333000181570010000000011000000019"


@dataclass(frozen=True)
class DadosMinimos:
    """O que o fluxo lê do documento: o grupo do responsável técnico, preenchido antes de assinar."""

    responsavel_tecnico: object | None = None


@pytest.fixture
async def tenant_transporte(sessao_db) -> Tenant:
    tenant = Tenant(
        slug=f"transp-{uuid.uuid4().hex[:8]}",
        nome="Transporte LTDA",
        api_key_prefix="tran",
        api_key_hash="9" * 16,
    )
    tenant.api_key_escopos = ("leitura", "emissao", "transmissao")
    sessao_db.add(tenant)
    await sessao_db.commit()
    return tenant


async def test_duas_transmissoes_simultaneas(tenant_transporte, monkeypatch) -> None:
    transmissoes: list[str] = []
    na_rede, liberar = asyncio.Event(), asyncio.Event()
    # Sem relógio: a segunda espera a trava sem prazo, e a ordem é imposta por eventos, não por sleep.
    trava = controlar_trava(monkeypatch)

    class CertificadoFalso:
        cnpj = "11222333000181"

    async def ativo(*_a, **_k):
        return object()

    async def aberto(*_a, **_k):
        return CertificadoFalso()

    async def url(*_a, **_k):
        return "https://exemplo.invalido/ws"

    async def executar(_registro, _chave, chamada, **_k):
        return await chamada()

    async def transmitir(_assinado, _url):
        transmissoes.append("sefaz")
        if len(transmissoes) == 1:
            na_rede.set()
            await liberar.wait()
        return SimpleNamespace(elemento=b"<ret/>")

    def interpretar(_elemento):
        return SimpleNamespace(
            autorizada=True,
            em_processamento=False,
            cstat="100",
            motivo="Autorizado",
            protocolo="135260000000004",
            chave=CHAVE,
            # O protocolo só prova a chave e o tpAmb enviados (A5): homologação é tpAmb 2.
            protocolo_xml=b"<protCTe><infProt><tpAmb>2</tpAmb></infProt></protCTe>",
        )

    monkeypatch.setattr(tt.certificados, "ativo", ativo)
    monkeypatch.setattr(tt.certificados, "abrir_para_uso", aberto)
    monkeypatch.setattr(tt, "_url_do_servico", url)
    monkeypatch.setattr(tt, "executar", executar)

    fabrica = obter_sessionmaker()

    async def emitir(sessao) -> str:
        try:
            await tt._fluxo(
                db=sessao,
                tenant=tenant_transporte,
                transporte=object(),
                perfil=tt.PERFIL_CTE,
                chave=CHAVE,
                cnpj_emitente="11222333000181",
                numero=1,
                serie=1,
                uf="SP",
                ambiente=AmbienteFiscal.HOMOLOGACAO,
                assinar=lambda _d, _c: b"<cte/>",
                para_dominio=DadosMinimos(),
                transmitir=transmitir,
                interpretar=interpretar,
                montar_proc=lambda _r, _a: b"<cteProc/>",
                validar_proc=lambda *a, **k: None,
            )
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return type(exc).__name__

    async with fabrica() as a, fabrica() as b:
        tarefa_a = asyncio.create_task(emitir(a))
        await ate(na_rede, tarefa_a)
        tarefa_b = asyncio.create_task(emitir(b))
        await trava.ate_ficar_ocupada(tarefa_b)
        liberar.set()
        resultados = [await tarefa_a, await tarefa_b]

    assert resultados == ["ok", "ok"], f"transmissões simultâneas: {resultados}"
    assert len(transmissoes) == 1, f"chamadas ao autorizador: {len(transmissoes)} (esperado 1)"
