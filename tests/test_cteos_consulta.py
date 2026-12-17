"""Consulta por chave do CT-e OS (`CTeConsultaV4`) pela rota comum `GET /v1/transportes/consulta`.

Rota HTTP real, PostgreSQL real e transporte SOAP falso. O que se prova:

- o pedido que sai é o `consSitCTe` 4.00 validado no XSD, para a URL do **modelo 67** na tabela;
- CT-e OS que caiu na emissão (`SEM_CONF`) é reconciliado pela consulta: com `protCTe`, vira autorizado e
  ganha o `cteOSProc` válido no `procCTeOS_v4.00.xsd`; sem, guarda o `cStat` da consulta;
- documento já autorizado não é degradado nem trocado por outro protocolo;
- protocolo de outra chave é recusado sem gravar; outro tenant e o CT-e 57 de mesma chave não se misturam;
- falha de transporte é 504 retentável; sem endpoint é 501 antes de qualquer chamada.

As respostas sintéticas passam no `retConsSitCTe_v4.00.xsd` antes do uso.
"""

from __future__ import annotations

import pytest
from app.api.v1 import transportes_consulta
from app.core.resiliencia import registro_padrao
from app.cte.consulta_situacao import SCHEMA_PEDIDO, montar_cons_sit_cte
from app.cteos import SCHEMA_PROC
from app.db.models.invoice import FiscalDocument
from lxml import etree
from sqlalchemy import select

from tests.cteos_comum import (
    CHAVE,
    NS,
    PROTOCOLO,
    URL_CONSULTA,
    endpoints_cteos,
    pedido,
    ret_cons_sit,
    ret_cteos,
)

NS_SERVICO = "http://www.portalfiscal.inf.br/cte/wsdl/CTeConsultaV4"
ROTA = "/v1/transportes/consulta"
SCHEMA_RETORNO = SCHEMA_PEDIDO.parent / "retConsSitCTe_v4.00.xsd"


def parametros(**extra) -> dict:
    return {"documento": "cteos", "chave": CHAVE, "uf": "GO", "ambiente": "2", **extra}


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    for linha in endpoints_cteos():
        sessao_db.add(linha)
    await sessao_db.commit()


@pytest.fixture
def consulta_falsa(app_teste):
    """Substitui o transporte mTLS da consulta: responde o combinado e guarda o que foi enviado."""
    estado: dict = {"resposta": ret_cons_sit(), "enviados": []}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"].append({"url": url, "corpo": corpo})
            resposta = estado["resposta"]
            if isinstance(resposta, BaseException):
                raise resposta
            return resposta

    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = Duble
    yield estado
    app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)


async def _emitir(cliente, cabecalho, transporte_falso, resposta) -> None:
    """Emite pela rota real; `resposta` decide o desfecho (autorizado, rejeitado ou queda)."""
    if isinstance(resposta, BaseException):

        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise resposta

        transporte_falso["impl"] = cai
    else:
        transporte_falso["resposta"] = resposta
    emitido = await cliente.post("/v1/transportes/cte-os/emitir", json=pedido(), headers=cabecalho)
    assert emitido.status_code in (200, 504), emitido.text
    transporte_falso["impl"] = None


async def _documento(sessao_db, *, tipo: str = "cteos") -> FiscalDocument:
    sessao_db.expire_all()
    return (
        await sessao_db.execute(
            select(FiscalDocument).where(
                FiscalDocument.chave == CHAVE, FiscalDocument.tipo_documento == tipo
            )
        )
    ).scalar_one()


def pedido_enviado(corpo: bytes) -> etree._Element:
    dados = etree.fromstring(corpo).find(f".//{{{NS_SERVICO}}}cteDadosMsg")
    assert dados is not None, "wrapper cteDadosMsg ausente ou em namespace errado"
    return etree.fromstring(etree.tostring(dados[0]))


@pytest.mark.parametrize(
    "resposta",
    [
        ret_cons_sit(soap=False),
        ret_cons_sit("217", com_protocolo=False, motivo="Rejeicao: CT-e nao consta", soap=False),
        ret_cons_sit("101", motivo="Cancelamento de CT-e homologado", soap=False),
    ],
)
def test_respostas_seguem_o_xsd(resposta: bytes) -> None:
    schema = etree.XMLSchema(etree.parse(str(SCHEMA_RETORNO)))
    assert schema.validate(etree.fromstring(resposta)), schema.error_log


def test_pedido_com_digito_de_outro_alfabeto_e_recusado_pelo_xsd() -> None:
    """`str.isdigit()` aceita '٣' (arábico-índico); a forma da chave (`TChDFe`) só aceita [0-9] e, no CNPJ, [A-Z].
    A função comum (`notasbr.chave.forma_chave`) recusa antes de montar o pedido."""
    with pytest.raises(ValueError, match="chave do CT-e: chave de acesso deve ter 44 dígitos"):
        montar_cons_sit_cte(chave="٣" * 44, ambiente="2")


class TestConsulta:
    async def test_reconcilia_cte_os_sem_confirmacao(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        assert (await _documento(sessao_db)).codigo_status == "SEM_CONF"

        resposta = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert resposta.json() == {
            "documento": "cteos",
            "chave": CHAVE,
            "cstat": "100",
            "motivo": "Autorizado o uso do CT-e",
            "autorizada": True,
            "protocolo": PROTOCOLO,
        }
        # O que saiu: consSitCTe 4.00 válido, para a URL do modelo 67.
        [enviado] = consulta_falsa["enviados"]
        assert enviado["url"] == URL_CONSULTA
        consulta = pedido_enviado(enviado["corpo"])
        assert etree.XMLSchema(etree.parse(str(SCHEMA_PEDIDO))).validate(consulta)
        assert consulta.findtext(f"{{{NS}}}chCTe") == CHAVE
        assert consulta.findtext(f"{{{NS}}}tpAmb") == "2"

        documento = await _documento(sessao_db)
        assert documento.codigo_status == "AUTORIZADA"
        assert documento.protocolo == PROTOCOLO
        proc = etree.fromstring(documento.xml_autorizado.encode("utf-8"))  # type: ignore[union-attr]
        assert etree.XMLSchema(etree.parse(str(SCHEMA_PROC))).validate(proc)
        assert etree.QName(proc).localname == "cteOSProc"

    async def test_nao_consta_guarda_o_cstat_e_nao_autoriza(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        consulta_falsa["resposta"] = ret_cons_sit(
            "217", com_protocolo=False, motivo="Rejeicao: CT-e nao consta na base de dados"
        )

        resposta = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["autorizada"], resposta.json()["cstat"]) == (False, "217")
        documento = await _documento(sessao_db)
        assert documento.codigo_status == "217"
        assert documento.protocolo is None and documento.xml_autorizado is None

    async def test_autorizado_confirma_sem_degradar(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, ret_cteos())
        antes = (await _documento(sessao_db)).xml_autorizado

        confirmado = await cliente.get(
            ROTA, params=parametros(), headers=tenant_pronto["cabecalho"]
        )
        assert confirmado.status_code == 200, confirmado.text
        assert confirmado.json()["autorizada"] is True

        consulta_falsa["resposta"] = ret_cons_sit("217", com_protocolo=False)
        degradar = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])
        assert degradar.status_code == 422, degradar.text
        assert "degradado" in degradar.json()["detail"]

        consulta_falsa["resposta"] = ret_cons_sit(protocolo="152260000000777")
        outro = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])
        assert outro.status_code == 422, outro.text
        assert (await _documento(sessao_db)).xml_autorizado == antes

    async def test_protocolo_de_outra_chave_e_recusado_sem_gravar(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        consulta_falsa["resposta"] = ret_cons_sit(chave="52" + "1" * 42)

        resposta = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert (await _documento(sessao_db)).codigo_status == "SEM_CONF"

    async def test_outro_tenant_e_404_e_nao_toca_o_documento(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        from tests.nfe_comum import tenant_com_escopo

        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        outro = await tenant_com_escopo(cliente)

        resposta = await cliente.get(ROTA, params=parametros(), headers=outro["cabecalho"])

        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert (await _documento(sessao_db)).codigo_status == "SEM_CONF"

    async def test_consulta_de_cte_57_nao_le_o_cte_os(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        """`documento=cte` procura modelo 57: o CT-e OS de mesma chave não responde por ele."""
        from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz

        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="2",
                servico=ServicoSefaz.CTE_CONSULTA_PROTOCOLO,
                url="https://cte-homologacao.svrs.invalido/ws/CTeConsultaV4-57",
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url="https://dfe-portal.svrs.rs.gov.br/cte/Servicos",
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()

        resposta = await cliente.get(
            ROTA, params=parametros(documento="cte"), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 404, resposta.text
        assert (await _documento(sessao_db)).codigo_status == "SEM_CONF"

    async def test_queda_na_consulta_e_504_retentavel(
        self, cliente, tenant_pronto, transporte_falso, endpoints, consulta_falsa, sessao_db
    ) -> None:
        await _emitir(cliente, tenant_pronto["cabecalho"], transporte_falso, TimeoutError("queda"))
        consulta_falsa["resposta"] = TimeoutError("sem resposta")

        resposta = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])

        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert resposta.json()["retryable"] is True
        assert (await _documento(sessao_db)).codigo_status == "SEM_CONF"

    async def test_sem_endpoint_e_501_antes_de_chamar(
        self, cliente, tenant_pronto, consulta_falsa
    ) -> None:
        resposta = await cliente.get(ROTA, params=parametros(), headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "CTEOS" in resposta.json()["detail"]
        assert consulta_falsa["enviados"] == []

    async def test_chave_fora_do_tchdfe_e_422_sem_enviar(
        self, cliente, tenant_pronto, endpoints, consulta_falsa
    ) -> None:
        """Dígito de outro alfabeto ('٣') não chega a sair: o padrão da chave é `[0-9]{44}`.

        Antes o `\\d` do pydantic (Unicode) deixava passar e só o XSD do pedido recusava (422
        `PEDIDO_INVALIDO`, "consSitCTe fora do leiaute"); agora a validação da própria rota recusa.
        """
        resposta = await cliente.get(
            ROTA, params=parametros(chave="٣" * 44), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422, resposta.text
        assert [erro["loc"] for erro in resposta.json()["detail"]] == [["query", "chave"]]
        assert consulta_falsa["enviados"] == []
