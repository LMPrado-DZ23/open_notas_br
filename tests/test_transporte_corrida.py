"""Reprodução: duas transmissões simultâneas da mesma chave (CT-e/MDF-e).

Com o pré-check do patch 05, o replay **sequencial** devolve o documento existente. Mas duas chamadas
simultâneas passam as duas pelo `select`, **as duas transmitem** e a segunda morre no
`uq_fiscal_documents_tenant_chave` — depois de uma chamada real ao autorizador.

Desde o CT-e Simplificado (2026-12-15) a trava não atravessa a rede: a primeira grava a reserva ("em voo") e solta a
trava no commit, antes de chamar o autorizador. A segunda, enquanto a primeira está na rede, **não espera** a trava:
acha a reserva e responde 409 `IDEMPOTENCIA_EM_ANDAMENTO` sem enviar; repetida depois, devolve a prova.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

import pytest
from app.api.v1 import transportes_transmissao as tt
from app.core.cota_emissao import EmissaoCota
from app.db.models.enums import AmbienteFiscal
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker

from tests.trava_controlada import ate, controlar_trava

CHAVE = "35261211222333000181570010000000011000000019"


@dataclass(frozen=True)
class DadosMinimos:
    """O que o fluxo lê do documento: o RNTRC (informado: não vai ao cofre) e o grupo do responsável técnico."""

    rntrc: str = "12345678"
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
                assinar=lambda _d, _c: (
                    b"<cte><ide><dhEmi>2026-12-16T10:00:00-03:00</dhEmi></ide></cte>"
                ),
                para_dominio=DadosMinimos(),
                transmitir=transmitir,
                interpretar=interpretar,
                montar_proc=lambda _r, _a: b"<cteProc/>",
                validar_proc=lambda *a, **k: None,
                cota=EmissaoCota.padrao(),
            )
            return "ok"
        except Exception as exc:
            await sessao.rollback()
            return getattr(getattr(exc, "codigo", None), "value", type(exc).__name__)

    async with fabrica() as a, fabrica() as b, fabrica() as c:
        tarefa_a = asyncio.create_task(emitir(a))
        await ate(na_rede, tarefa_a)
        # A primeira está na rede e a trava está livre: a segunda não espera, responde sem transmitir.
        segunda = await emitir(b)
        assert trava.tentativas_ocupadas == 0, (
            "a trava ficou presa durante a chamada ao autorizador"
        )
        liberar.set()
        primeira = await tarefa_a
        terceira = await emitir(c)

    assert [primeira, segunda, terceira] == ["ok", "IDEMPOTENCIA_EM_ANDAMENTO", "ok"]
    assert len(transmissoes) == 1, f"chamadas ao autorizador: {len(transmissoes)} (esperado 1)"
