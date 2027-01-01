"""NFS-e nacional e municipal com a mesma cara, para os testes da venda: as autoridades são falsas, nada sai da máquina."""

from __future__ import annotations

from typing import Any

import pytest
from app.api.v1 import emissoes
from app.db.models.enums import StatusFatura, TipoDocumento
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant
from app.db.session import obter_sessionmaker
from app.nfse import servico
from app.nfse.abrasf204.driver import ErroTransporteAbrasf
from app.nfse.errors import ErroSefin, TipoErroFiscal
from sqlalchemy import select

from tests import test_contrato_v2_nfse_conteudo as nacional
from tests import test_nfse_municipal_v2 as municipal
from tests.apoio_abrasf204 import envelope_soap, retorno_substituicao
from tests.apoio_emissao_municipal import (
    NUMERO_NFSE,
    TransporteMunicipal,
    cancelamento_ok,
    consulta_sem_nota,
    dados_do_envio,
    gerar_ok,
    gerar_recusado,
    registrar_municipio,
)
from tests.contrato_v2_nfse_comum import corpo
from tests.test_contrato_v2_nfse import CANCELAR, _envelhecer, _rejeicao
from tests.test_integracoes import cabecalho as cabecalho_do_tenant


class Nacional:
    modelo = "nfse-nacional"

    def __init__(self, cliente, quem, sefin) -> None:
        self.cliente, self.quem, self.sefin = cliente, quem, sefin

    async def rejeitada(self, **extra: Any) -> str:
        self.sefin.falhar_emissao = _rejeicao()
        pedido = corpo(**extra)
        resposta = await nacional.emitir(self.cliente, self.quem, pedido)
        assert resposta.json().get("estado") == "rejeitado", resposta.text
        self.sefin.falhar_emissao = None
        referencia: str = pedido["referencia"]
        return referencia

    async def emitir(self, **extra: Any):
        pedido = corpo(**extra)
        return pedido["referencia"], await nacional.emitir(self.cliente, self.quem, pedido)

    async def substituir(self, original: str) -> str:
        nova = nacional.substituta(documento__valores__vServPrest__vServ_cents=9900)
        resposta = await nacional.substituir(self.cliente, self.quem, original, nova)
        assert resposta.json().get("estado") == "autorizado", resposta.text
        referencia: str = nova["referencia"]
        return referencia

    async def cancelar(self, referencia: str) -> None:
        resposta = await self.cliente.post(
            f"{nacional.BASE}/{referencia}/eventos",
            json={"tipo": "cancelamento", "idempotencia": "cancelar-0001", "dados": CANCELAR},
            headers=cabecalho_do_tenant(self.quem),
        )
        assert resposta.status_code in (200, 201), resposta.text

    async def ler(self, referencia: str) -> dict[str, Any]:
        lido: dict[str, Any] = (await nacional.ler(self.cliente, self.quem, referencia)).json()
        return lido

    def autoridade(self) -> dict[str, Any]:
        return {"adapter": self.sefin}

    def enviadas(self) -> int:
        return len(nacional.dps_enviadas(self.sefin))

    async def cair(self, **extra: Any) -> str:
        pedido = corpo(**extra)
        self.sefin.falhar_emissao = ErroSefin(TipoErroFiscal.AMBIGUO, "caiu")
        resposta = await nacional.emitir(self.cliente, self.quem, pedido)
        assert resposta.status_code == 504, resposta.text
        self.sefin.falhar_emissao = None
        referencia: str = pedido["referencia"]
        return referencia


def _rps_do_envio(corpo: bytes) -> int:
    dados = dados_do_envio(corpo, municipal.Operacao.GERAR_NFSE)
    numero = dados.findtext(f".//{municipal.N}IdentificacaoRps/{municipal.N}Numero")
    return int(numero)


def _numero_da_nota(rps: int) -> str:
    return f"2026{rps:06d}"


class Municipal:
    """O município numera a nota pelo RPS que recebeu."""

    modelo = "nfse-municipal"

    def __init__(self, cliente, quem, transporte) -> None:
        self.cliente, self.quem, self.transporte = cliente, quem, transporte
        self.autorizar()

    def autorizar(self) -> None:
        def nota(corpo: bytes) -> bytes:
            rps = _rps_do_envio(corpo)
            return gerar_ok(_numero_da_nota(rps), rps=rps)

        self.transporte.respostas["GerarNfse"] = [nota]

    async def _rps_de(self, referencia: str) -> int:
        return int((await self.ler(referencia))["rps"]["numero"])

    async def rejeitada(self, **extra: Any) -> str:
        self.transporte.respostas["GerarNfse"] = [gerar_recusado("E10")]
        referencia, resposta = await self.emitir(**extra)
        assert resposta.json().get("estado") == "rejeitado", resposta.text
        self.autorizar()
        return str(referencia)

    async def emitir(self, **extra: Any):
        pedido = municipal.corpo(**extra)
        return pedido["referencia"], await municipal.emitir(self.cliente, self.quem, pedido)

    async def substituir(self, original: str) -> str:
        nova = municipal.substituta()
        antigo = await self._rps_de(original)
        self.transporte.respostas["SubstituirNfse"] = [
            envelope_soap(
                municipal.Operacao.SUBSTITUIR_NFSE,
                retorno_substituicao(
                    substituida=_numero_da_nota(antigo),
                    rps_substituida=antigo,
                    substituidora=_numero_da_nota(antigo + 1),
                    rps_substituta=antigo + 1,
                ),
            )
        ]
        resposta = await municipal.emitir(
            self.cliente, self.quem, nova, f"{municipal.BASE}/{original}/substituicao"
        )
        assert resposta.json().get("estado") == "autorizado", resposta.text
        referencia: str = nova["referencia"]
        return referencia

    async def cancelar(self, referencia: str) -> None:
        numero = _numero_da_nota(await self._rps_de(referencia))
        self.transporte.respostas["CancelarNfse"] = [
            cancelamento_ok().replace(NUMERO_NFSE.encode(), numero.encode())
        ]
        resposta = await municipal.pedir(self.cliente, self.quem, referencia)
        assert resposta.status_code in (200, 201), resposta.text

    async def ler(self, referencia: str) -> dict[str, Any]:
        lido: dict[str, Any] = (await municipal.ler(self.cliente, self.quem, referencia)).json()
        return lido

    def autoridade(self) -> dict[str, Any]:
        return {"transporte_municipal": self.transporte}

    def enviadas(self) -> int:
        return self.transporte.operacoes().count("GerarNfse")

    async def cair(self, **extra: Any) -> str:
        self.transporte.respostas["GerarNfse"] = [ErroTransporteAbrasf("caiu")]
        self.transporte.respostas["ConsultarNfsePorRps"] = [municipal._nao_existe()]
        referencia, resposta = await self.emitir(**extra)
        assert resposta.status_code == 504, resposta.text
        self.autorizar()
        return str(referencia)


normal, sefin, tenant = nacional.normal, nacional.sefin, nacional.tenant


@pytest.fixture
def cena_nacional(cliente, normal, sefin) -> Nacional:
    return Nacional(cliente, normal, sefin)


@pytest.fixture
async def cena_municipal(cliente, sessao_db, app_teste) -> Municipal:
    transporte = TransporteMunicipal(ConsultarNfsePorRps=consulta_sem_nota())
    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = lambda: transporte
    quem = await municipal._tenant(cliente, sessao_db)
    await registrar_municipio(sessao_db)
    return Municipal(cliente, quem, transporte)


@pytest.fixture(params=["nacional", "municipal"])
def nfse(request) -> Any:
    return request.getfixturevalue(f"cena_{request.param}")


async def autorizada(cena: Any, **extra: Any) -> str:
    referencia, resposta = await cena.emitir(**extra)
    assert resposta.json().get("estado") == "autorizado", resposta.text
    return str(referencia)


async def provar(modelo: str, referencia: str) -> None:
    """A nota da tentativa rejeitada aparece depois, gravada por outra rota."""
    async with obter_sessionmaker()() as outra:
        fatura = await outra.scalar(
            select(Invoice).where(Invoice.idempotency_key == f"v2:{modelo}:{referencia}")
        )
        assert fatura is not None
        outra.add(
            FiscalDocument(
                tenant_id=fatura.tenant_id,
                invoice_id=fatura.id,
                tipo_documento=TipoDocumento.NFSE,
                ambiente=fatura.ambiente,
                chave="7" * 50,
                xml_autorizado="<prova/>",
            )
        )
        await outra.commit()


async def fatura_de(modelo: str, referencia: str) -> Invoice:
    async with obter_sessionmaker()() as outra:
        fatura = await outra.scalar(
            select(Invoice).where(Invoice.idempotency_key == f"v2:{modelo}:{referencia}")
        )
    assert fatura is not None
    return fatura


async def pelo_servico(cena: Any, referencia: str) -> FiscalDocument:
    """A fatura mandada de novo pelo serviço da v1, sem passar pelo `/v2` (a repetição da chave, a linha do lote, a
    integração): é ele que transmite a NFS-e nas duas rotas."""
    fatura = await fatura_de(cena.modelo, referencia)
    async with obter_sessionmaker()() as sessao:
        tenant = await sessao.get_one(Tenant, fatura.tenant_id)
        documento = await servico.emitir(
            sessao, tenant, await sessao.get_one(Invoice, fatura.id), **cena.autoridade()
        )
        await sessao.commit()
        return documento


async def sem_resposta(cena: Any, **extra: Any) -> str:
    """O envio cai antes de a autoridade receber, e a tentativa já venceu."""
    referencia = await cena.cair(**extra)
    await _envelhecer()
    assert (await fatura_de(cena.modelo, referencia)).status is StatusFatura.PROCESSANDO
    return str(referencia)


__all__ = [
    "Municipal",
    "Nacional",
    "autorizada",
    "cena_municipal",
    "cena_nacional",
    "fatura_de",
    "nfse",
    "normal",
    "pelo_servico",
    "provar",
    "sefin",
    "sem_resposta",
    "tenant",
]
