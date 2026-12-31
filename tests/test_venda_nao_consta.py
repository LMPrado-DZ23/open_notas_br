"""`erro_envio` porque a consulta disse "não consta" (217) não é definitivo: o envio que chega depois desmente a resposta.

Nos transportes a reconsulta já perguntava de novo (`test_venda_transportes.py`). Aqui, os outros modelos com o mesmo
caminho: BP-e, DC-e, NF3e e o núcleo da NFCom, da NFAg e da NFGás. Sem a segunda pergunta, a venda ficaria com duas notas
válidas e nenhuma indicação disso. Autorizador falso; nada sai da máquina."""

from __future__ import annotations

from typing import Any

import pytest
from app.core import resiliencia
from app.db.models.contrato_v2 import DocumentoV2
from app.db.session import obter_sessionmaker
from sqlalchemy import update

from tests import bpe_comum, dce_comum, nf3e_comum
from tests.dfe_servicos_comum import DOCUMENTOS, Doc
from tests.idempotencia_comum import com_chave
from tests.test_bpe_v2 import pedido as pedido_bpe
from tests.test_nf3e_contrato_v2 import _corpo as pedido_nf3e
from tests.test_v2_contingencia_servicos import _pedido_dce
from tests.venda_comum import gravar_no_documento, registro_de

NUCLEO: dict[str, Doc] = {doc.slug: doc for doc in DOCUMENTOS}
MODELOS = ("bpe", "dce", "nf3e", *NUCLEO)


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


class Cena:
    """Um modelo cujo primeiro envio fica sem resposta; `situacao` é o que a consulta responde."""

    def __init__(self, cliente, tenant: dict[str, Any], modelo: str) -> None:
        self.cliente, self.tenant, self.modelo = cliente, tenant, modelo
        self.comum: Any = {
            "bpe": bpe_comum,
            "dce": dce_comum,
            "nf3e": nf3e_comum,
            **{slug: doc.comum for slug, doc in NUCLEO.items()},
        }[modelo]
        self.cair = True
        self.chave = ""
        self.consultas = 0
        self.situacao: dict[str, Any] = {"cstat": "217", "com_protocolo": False}

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        if b"consSit" in corpo:
            self.consultas += 1
            resposta: bytes = self.comum.ret_cons_sit(self.chave, **self.situacao)
            return resposta
        chave = (nf3e_comum.chave_enviada if self.modelo == "nf3e" else self.comum.chave_do_envio)(
            corpo
        )
        if self.cair:
            self.chave = chave
            raise TimeoutError("a resposta se perdeu")
        autorizada: bytes = getattr(self.comum, f"ret_{self.modelo}")(chave)
        return autorizada

    async def emitir(self, **extra: Any):
        if self.modelo in NUCLEO:
            corpo = NUCLEO[self.modelo].pedido_v2(ambiente="homologacao", **extra)
        else:
            montar: Any = {"bpe": pedido_bpe, "dce": _pedido_dce, "nf3e": pedido_nf3e}[self.modelo]
            corpo = montar(**{"ambiente": "homologacao", **extra})
        resposta = await self.cliente.post(
            f"/v2/{self.modelo}/documentos",
            json=corpo,
            headers=com_chave(self.tenant["cabecalho"], corpo["referencia"]),
        )
        return corpo["referencia"], resposta

    async def sem_resposta(self) -> str:
        referencia, resposta = await self.emitir()
        assert resposta.status_code == 504, resposta.text
        self.cair = False
        return str(referencia)

    async def reconsultar(self, referencia: str) -> dict[str, Any]:
        resposta = await self.cliente.post(
            f"/v2/{self.modelo}/documentos/{referencia}/reconsultar",
            headers=self.tenant["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        lido: dict[str, Any] = resposta.json()
        return lido


@pytest.fixture(params=MODELOS)
async def cena(request, cliente, sessao_db, transporte_falso, tenant_pronto) -> Cena:
    modelo = request.param
    if modelo in NUCLEO:
        tenant = await NUCLEO[modelo].tenant(cliente, sessao_db)
    elif modelo == "nf3e":
        tenant = tenant_pronto
        sessao_db.add_all(nf3e_comum.endpoints())
        await sessao_db.commit()
    else:
        comum: Any = {"bpe": bpe_comum, "dce": dce_comum}[modelo]
        tenant = await getattr(comum, f"tenant_{modelo}")(cliente, sessao_db)
        if modelo == "bpe":
            await comum.cadastrar_endpoints(sessao_db)
    feita = Cena(cliente, tenant, modelo)
    transporte_falso["impl"] = feita
    return feita


async def test_o_217_e_perguntado_de_novo_e_a_prova_aponta_a_outra_nota(cena) -> None:
    a = await cena.sem_resposta()
    primeira = await cena.reconsultar(a)
    assert (primeira["estado"], primeira["rejeicao"]["cStat"]) == ("erro_envio", "217")
    b, resposta = await cena.emitir(substitui_referencia=a)
    assert resposta.json()["estado"] == "autorizado", resposta.text

    repetida = await cena.reconsultar(a)
    assert cena.consultas == 2, "a segunda reconsulta pergunta ao autorizador"
    assert (repetida["estado"], repetida["rejeicao"]["cStat"]) == ("erro_envio", "217")
    assert repetida["sequencia_aviso"] == primeira["sequencia_aviso"], "nada mudou: sem aviso novo"

    cena.situacao = {"cstat": "100"}
    provada = await cena.reconsultar(a)
    assert (provada["estado"], provada["outra_nota_da_venda"]) == ("autorizado", b), provada


async def test_o_217_desmentido_sem_a_prova_volta_a_ser_duvida_e_barra(cena) -> None:
    a = await cena.sem_resposta()
    assert (await cena.reconsultar(a))["estado"] == "erro_envio"
    cena.situacao = {"cstat": "100", "com_protocolo": False}
    lida = await cena.reconsultar(a)
    assert (lida["estado"], lida["rejeicao"]) == ("situacao_incerta", None)
    _, recusada = await cena.emitir(substitui_referencia=a)
    # A própria anterior é a que barra: a recusa não repete a referência que o pedido já traz.
    assert recusada.status_code == 409, recusada.text
    assert recusada.json()["codigo"] == "TENTATIVA_ANTERIOR_NAO_FINAL"


async def test_erro_envio_do_que_nunca_saiu_nao_pergunta(cena) -> None:
    """Circuito aberto ou barrada pela venda: não há 217 gravado, e nada chegou ao autorizador."""
    a = await cena.sem_resposta()
    async with obter_sessionmaker()() as outra:
        await outra.execute(update(DocumentoV2).values(estado="erro_envio", rejeicao=None))
        await outra.commit()
    registro = await registro_de(a)
    assert registro is not None and registro.rejeicao is None
    if cena.modelo == "dce":
        # Na DC-e o documento sem confirmação também leva à consulta; o que nunca saiu não a tem.
        await gravar_no_documento(a, codigo_status=None)
    assert (await cena.reconsultar(a))["estado"] == "erro_envio"
    assert cena.consultas == 0
