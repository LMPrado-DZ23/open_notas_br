"""Transporte do webservice ABRASF 2.04 com o A1 do tenant — contra servidor HTTPS local que **exige** mTLS.

O servidor é TLS de verdade (`CERT_REQUIRED`, AC gerada no teste, `tests/mtls_local.py`): o que ele guarda é o
que chegou pelo fio. Prova-se que `TransporteAbrasfDoTenant`:

(a) apresenta o certificado do tenant e manda a `soapAction` da operação no cabeçalho `SOAPAction` (SOAP 1.1,
    `text/xml`, como o WSDL 2.04 fixa), registrando o uso do A1;
(b) sem certificado ativo recusa com `CERTIFICADO_AUSENTE` e **nenhuma conexão** é aberta;
(c) recusa credencial de webservice sem conectar (o padrão 2.04 não define o mecanismo);
(d) traduz 5xx e falha de conexão em `ErroTransporteAbrasf`.

E, de ponta a ponta, `POST /v1/emissoes` com a dependência **real** de transporte: a única troca é o endereço
(o registro aponta para `.test`, o envio vai para `127.0.0.1`), porque a política de destino recusa loopback
no registro — de propósito.

Sem rede externa e sem prefeitura: tudo em `127.0.0.1`. Nenhum certificado real é lido.
"""

from __future__ import annotations

import uuid

import pytest
from app.api.deps import tenant_atual
from app.api.v1 import emissoes
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.resiliencia import registro_padrao
from app.db.models.certificado_uso import CertificadoUso
from app.db.session import get_session
from app.nfse.abrasf204.driver import CredencialWs, ErroTransporteAbrasf
from app.nfse.abrasf204.transporte import (
    OPERACAO_TRANSMISSAO_MUNICIPAL,
    TransporteAbrasfDoTenant,
)
from fastapi import Depends
from sqlalchemy import select

from tests.apoio_abrasf204 import URL_FICTICIA
from tests.apoio_emissao_municipal import (
    CHAVE,
    configurar_municipal,
    criar_tenant,
    emitir,
    enviar_certificado,
    gerar_ok,
    registrar_municipio,
)
from tests.mtls_local import SENHA, AcDeTeste, confiar_na_ac, iniciar

ACAO = "http://nfse.abrasf.org.br/GerarNfse"
_TENANT = Depends(tenant_atual)
_SESSAO = Depends(get_session)


@pytest.fixture(scope="module")
def ac() -> AcDeTeste:
    return AcDeTeste()


@pytest.fixture
def servidor(ac, tmp_path, monkeypatch):
    estado, servidor_http = iniciar(ac, tmp_path)
    confiar_na_ac(monkeypatch, ac)
    registro_padrao.resetar()
    yield estado
    servidor_http.shutdown()
    servidor_http.server_close()
    registro_padrao.resetar()


async def _tenant_com_a1(cliente, ac: AcDeTeste) -> tuple[dict, bytes]:
    tenant = await criar_tenant(cliente)
    pfx, der = ac.a1(apelido=f"abrasf-{uuid.uuid4().hex[:6]}")
    await enviar_certificado(cliente, tenant, pfx, SENHA)
    return tenant, der


async def _enviar(sessao, tenant: dict, url: str, credencial=None) -> bytes:
    return await TransporteAbrasfDoTenant(sessao, uuid.UUID(tenant["id"])).enviar(
        url=url, corpo=b"<envelope/>", acao_soap=ACAO, versao_soap="1.1", credencial=credencial
    )


class TestTransporteDoTenant:
    async def test_apresenta_o_a1_e_a_soap_action(self, cliente, sessao_db, servidor, ac) -> None:
        tenant, der = await _tenant_com_a1(cliente, ac)
        servidor.status_resposta = 200
        servidor.corpo_resposta = b"<resposta/>"

        recebido = await _enviar(sessao_db, tenant, servidor.url("abrasf/nfse.asmx"))

        assert recebido == b"<resposta/>"
        pedido = servidor.pedidos[0]
        assert pedido.certificado_cliente == der
        assert pedido.acao == ACAO
        assert pedido.cabecalhos["Content-Type"].startswith("text/xml")
        assert pedido.corpo == b"<envelope/>"
        usos = (await sessao_db.execute(select(CertificadoUso))).scalars().all()
        assert [(uso.operacao, uso.sucesso) for uso in usos] == [
            (OPERACAO_TRANSMISSAO_MUNICIPAL, True)
        ]

    async def test_sem_certificado_recusa_sem_conectar(self, cliente, sessao_db, servidor) -> None:
        tenant = await criar_tenant(cliente)

        with pytest.raises(ErroDeCliente) as erro:
            await _enviar(sessao_db, tenant, servidor.url("abrasf/nfse.asmx"))

        assert erro.value.codigo is CodigoErro.CERTIFICADO_AUSENTE
        assert servidor.conexoes == 0

    async def test_credencial_recusada_sem_conectar(self, cliente, sessao_db, servidor, ac) -> None:
        tenant, _ = await _tenant_com_a1(cliente, ac)

        with pytest.raises(ErroTransporteAbrasf, match=r"2\.04"):
            await _enviar(
                sessao_db,
                tenant,
                servidor.url("abrasf/nfse.asmx"),
                credencial=CredencialWs(usuario="u", senha="s"),
            )

        assert servidor.conexoes == 0

    async def test_5xx_vira_erro_de_transporte(self, cliente, sessao_db, servidor, ac) -> None:
        tenant, _ = await _tenant_com_a1(cliente, ac)
        servidor.status_resposta = 500

        with pytest.raises(ErroTransporteAbrasf, match="HTTP 500"):
            await _enviar(sessao_db, tenant, servidor.url("abrasf/nfse.asmx"))


class Redirecionado:
    """Transporte real do tenant com o endereço trocado para o servidor local; guarda a URL pedida."""

    def __init__(self, real: TransporteAbrasfDoTenant, local: str) -> None:
        self.real = real
        self.local = local
        self.urls: list[str] = []

    async def enviar(self, *, url: str, **campos) -> bytes:
        self.urls.append(url)
        return await self.real.enviar(url=self.local, **campos)


async def test_emissao_pela_rota_usa_o_mtls_do_tenant(
    cliente, sessao_db, servidor, ac, app_teste
) -> None:
    tenant, der = await _tenant_com_a1(cliente, ac)
    await configurar_municipal(cliente, sessao_db, tenant)
    await registrar_municipio(sessao_db)
    servidor.status_resposta = 200
    servidor.corpo_resposta = gerar_ok()
    redirecionados: list[Redirecionado] = []

    def transporte_real(dono=_TENANT, db=_SESSAO) -> Redirecionado:
        redirecionado = Redirecionado(
            emissoes.obter_transporte_municipal(dono, db),
            servidor.url("abrasf/nfse.asmx"),
        )
        redirecionados.append(redirecionado)
        return redirecionado

    app_teste.dependency_overrides[emissoes.obter_transporte_municipal] = transporte_real
    try:
        resposta = await emitir(cliente, tenant, "mtls-municipal-0001")
    finally:
        app_teste.dependency_overrides.pop(emissoes.obter_transporte_municipal, None)

    assert resposta.status_code == 201, resposta.text
    assert resposta.json()["chave"] == CHAVE
    assert redirecionados[0].urls == [URL_FICTICIA]
    assert len(servidor.pedidos) == 1
    assert servidor.pedidos[0].certificado_cliente == der
    assert servidor.pedidos[0].acao == ACAO
