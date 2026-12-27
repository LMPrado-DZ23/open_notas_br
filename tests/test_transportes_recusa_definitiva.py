"""Recusa definitiva do autorizador (SOAP Fault) nas rotas `/v1/transportes` do CT-e.

Rota HTTP real, PostgreSQL real e transporte SOAP falso. Um SOAP Fault é o autorizador respondendo e
recusando o pedido no envelope (`ErroSefazDefinitivo`): repetir daria a mesma recusa. Ele sai como 502
`AUTORIZADOR_RECUSOU` (`retryable = false`), e a falha de transporte continua 504 `AUTORIZADOR_INACESSIVEL`
(retentável):

- **consulta por chave** (`GET /v1/transportes/consulta`), rota comum: CT-e, CT-e OS e MDF-e;
- **emissão** do CT-e (`/cte/emitir`) e do CT-e OS (`/cte-os/emitir`): Fault não grava nada (não é `SEM_CONF`,
  o desfecho é conhecido), queda grava `SEM_CONF`;
- os **eventos** do CT-e e do CT-e OS têm o mesmo teste em `test_cte_evento_rotas.py` e
  `test_cteos_eventos.py`.
"""

from __future__ import annotations

import pytest
from app.api.v1 import transportes_consulta
from app.core.resiliencia import registro_padrao
from app.db.models.invoice import FiscalDocument
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from sqlalchemy import select

from notasbr.chave import montar_chave
from tests import cteos_comum
from tests.test_transporte_schemas import cte

FAULT = (
    b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    b"<soap:Fault><soap:Code><soap:Value>soap:Sender</soap:Value></soap:Code>"
    b'<soap:Reason><soap:Text xml:lang="pt">pedido recusado</soap:Text></soap:Reason>'
    b"</soap:Fault></soap:Body></soap:Envelope>"
)
URL = "https://autorizador.invalido/ws"
#: Dígitos fora do ASCII que `\\d` aceitava (escritos por código para não esconder o caractere).
DIGITO_ARABE = chr(0x0661)  # ARABIC-INDIC DIGIT ONE


def _chave(modelo: str) -> str:
    return montar_chave(
        c_uf="52",
        aamm="2611",
        cnpj="11222333000181",
        modelo=modelo,
        serie="1",
        numero="1",
        tp_emis="1",
        c_nf="12345678",
    )


#: documento da consulta → (modelo da tabela, serviço de consulta, chave do modelo)
CONSULTAS = {
    "cte": ("57", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, _chave("57")),
    "cteos": ("67", ServicoSefaz.CTE_CONSULTA_PROTOCOLO, _chave("67")),
    "mdfe": ("58", ServicoSefaz.MDFE_CONSULTA_PROTOCOLO, _chave("58")),
}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


def _linha(modelo: str, servico: ServicoSefaz) -> WebserviceSefaz:
    return WebserviceSefaz(
        modelo=modelo,
        uf="GO",
        ambiente="2",
        servico=servico,
        url=f"{URL}/{modelo}/{servico.value}",
        versao_layout="4.00" if modelo != "58" else "3.00",
        versao_soap="1.2",
        fonte_url="https://dfe-portal.svrs.rs.gov.br",
        autorizador="SVRS",
    )


@pytest.fixture
def consulta_falsa(app_teste):
    estado: dict = {"resposta": FAULT, "enviados": 0}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"] += 1
            resposta = estado["resposta"]
            if isinstance(resposta, BaseException):
                raise resposta
            return resposta

    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = Duble
    yield estado
    app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)


class TestConsulta:
    @pytest.mark.parametrize("documento", sorted(CONSULTAS))
    async def test_soap_fault_na_consulta_e_502_que_se_pode_repetir(
        self, cliente, tenant_pronto, sessao_db, consulta_falsa, documento: str
    ) -> None:
        modelo, servico, chave = CONSULTAS[documento]
        sessao_db.add(_linha(modelo, servico))
        await sessao_db.commit()

        resposta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": documento, "chave": chave, "uf": "GO", "ambiente": "2"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 502, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "AUTORIZADOR_RECUSOU"
        # A consulta só lê: repetir é seguro, e o Fault dela não prova nada sobre a nota.
        assert corpo["retryable"] is True and corpo["pode_ter_sido_processada"] is True
        assert "SOAP Fault" in corpo["detail"]
        # Só o código do Fault: o texto dele pode repetir o pedido (docs/DECISOES.md, 19/12).
        assert corpo["motivo"] == "SOAP Fault soap:Sender"
        assert "pedido recusado" not in str(corpo)
        assert consulta_falsa["enviados"] == 1

    @pytest.mark.parametrize("documento", sorted(CONSULTAS))
    async def test_queda_continua_504_retentavel(
        self, cliente, tenant_pronto, sessao_db, consulta_falsa, documento: str
    ) -> None:
        modelo, servico, chave = CONSULTAS[documento]
        sessao_db.add(_linha(modelo, servico))
        await sessao_db.commit()
        consulta_falsa["resposta"] = TimeoutError("sem resposta")

        resposta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": documento, "chave": chave, "uf": "GO", "ambiente": "2"},
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True

    @pytest.mark.parametrize("documento", sorted(CONSULTAS))
    async def test_chave_com_digito_de_outro_alfabeto_e_422(
        self, cliente, tenant_pronto, consulta_falsa, documento: str
    ) -> None:
        """`\\d` aceitava dígitos Unicode (ex.: U+0661); o padrão é `[0-9]{44}`."""
        chave = CONSULTAS[documento][2]
        resposta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": documento, "chave": chave[:-1] + DIGITO_ARABE, "uf": "GO"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert consulta_falsa["enviados"] == 0


async def _gravados(sessao_db) -> list[FiscalDocument]:
    sessao_db.expire_all()
    return list((await sessao_db.execute(select(FiscalDocument))).scalars().all())


class TestEmissao:
    async def test_cte_soap_fault_fica_sem_confirmacao(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        sessao_db.add(_linha("57", ServicoSefaz.CTE_RECEPCAO_SINC))
        await sessao_db.commit()
        transporte_falso["resposta"] = FAULT

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir", json=cte(), headers=tenant_pronto["cabecalho"]
        )

        # O Fault não prova que o CT-e não foi recebido: gravado sem confirmação, 504, e a consulta decide.
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        assert len(await _gravados(sessao_db)) == 1

    async def test_cte_queda_continua_504_e_grava_sem_conf(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        sessao_db.add(_linha("57", ServicoSefaz.CTE_RECEPCAO_SINC))
        await sessao_db.commit()

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise ErroTransporte("timeout")

        transporte_falso["impl"] = cai

        resposta = await cliente.post(
            "/v1/transportes/cte/emitir", json=cte(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert [d.codigo_status for d in await _gravados(sessao_db)] == ["SEM_CONF"]

    async def test_cte_os_soap_fault_fica_sem_confirmacao(
        self, cliente, tenant_pronto, sessao_db, transporte_falso
    ) -> None:
        for linha in cteos_comum.endpoints_cteos():
            sessao_db.add(linha)
        await sessao_db.commit()
        transporte_falso["resposta"] = FAULT

        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir",
            json=cteos_comum.pedido(),
            headers=tenant_pronto["cabecalho"],
        )

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert len(await _gravados(sessao_db)) == 1

    async def test_cte_chave_com_digito_de_outro_alfabeto_e_422(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        chave = cte()["chave"]
        resposta = await cliente.post(
            "/v1/transportes/cte/emitir",
            json=cte(chave=chave[:-1] + DIGITO_ARABE),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
