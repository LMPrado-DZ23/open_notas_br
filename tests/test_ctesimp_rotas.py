"""Rotas do CT-e Simplificado, com PostgreSQL real e transporte SOAP falso (nenhuma chamada de rede).

O que se prova, pela rota HTTP:

- `POST /v1/transportes/cte-simplificado` gera e assina no XSD oficial, grava como CT-e (modelo 57) e reserva o número
  na **mesma** sequência do CT-e; recusa de regra ou de leiaute devolve o número;
- `POST /v1/transportes/cte-simplificado/emitir` vai ao `CTeRecepcaoSimpV4` da tabela, grava o `cteSimpProc` validado
  só com o protocolo da mesma chave e ambiente, rejeição grava o motivo, queda grava `SEM_CONF`, repetição não
  retransmite, duas requisições iguais ao mesmo tempo transmitem uma vez, e nada fica travado durante a rede;
- produção sem o modelo `cte` habilitado é recusada antes de certificado, número, linha e rede;
- SVC (só `tpCTe` 5, SVC em operação) e off-line com a transmissão posterior pelo serviço do simplificado;
- consulta, cancelamento e comprovante de entrega do CT-e servem ao simplificado; outro tenant não enxerga;
- o DACTE do simplificado sai da rota de representação, com o conteúdo do XML.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import uuid
from datetime import datetime
from io import BytesIO

import pytest
from app.api.v1 import transportes_consulta
from app.core.resiliencia import registro_padrao
from app.cte.autorizacao import validar_proc
from app.ctesimp import validar
from app.danfe.comum import chave_em_blocos
from app.db.models.contingencia import DocumentoContingencia
from app.db.models.invoice import FiscalDocument, NfeEvento
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from app.db.session import obter_sessionmaker
from lxml import etree
from pypdf import PdfReader
from sqlalchemy import func, select, text

from notasbr.chave import ChaveAcesso
from tests.cte_comum import chave_cte, chave_nfe
from tests.ctesimp_comum import CHAVE, NOME_HOMOLOGACAO, NS, pedido
from tests.nfe_comum import habilitar_producao, tenant_com_escopo
from tests.ordem_das_travas_comum import gravador
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_transporte_schemas import cte as pedido_cte

__all__ = ["gravador"]

FONTE = "https://dfe-portal.svrs.rs.gov.br/cte/Servicos"
URL_RECEPCAO = "https://cte-homologacao.svrs.invalido/ws/CTeRecepcaoSimpV4"
URL_CONSULTA = "https://cte-homologacao.svrs.invalido/ws/CTeConsultaV4"
URL_EVENTO = "https://cte-homologacao.svrs.invalido/ws/CTeRecepcaoEventoV4"
URL_SVC_STATUS = "https://svsp.invalido/ws/CTeStatusServicoV4"
URL_SVC_RECEPCAO = "https://svsp.invalido/ws/CTeRecepcaoSimpV4"
PROTOCOLO = "152260000000001"
ROTA = "/v1/transportes/cte-simplificado"
EMITIR = f"{ROTA}/emitir"


def _envelope(retorno: str, *, resultado: str, servico: str) -> bytes:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f'<{resultado} xmlns="http://www.portalfiscal.inf.br/cte/wsdl/{servico}">{retorno}</{resultado}>'
        "</soap:Body></soap:Envelope>"
    ).encode()


def _prot(chave: str, cstat: str, *, tp_amb: str = "2") -> str:
    return (
        f'<protCTe versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        f"<chCTe>{chave}</chCTe><dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
        f"<nProt>{PROTOCOLO}</nProt><digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal>"
        f"<cStat>{cstat}</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
    )


def ret_simp(
    cstat: str = "100",
    *,
    chave: str = CHAVE,
    com_protocolo: bool = True,
    motivo: str = "Autorizado o uso do CT-e",
    tp_amb: str = "2",
) -> bytes:
    """`retCTeSimp` 4.00 (`retCTeSimp_v4.00.xsd`) no envelope da recepção do simplificado."""
    prot = _prot(chave, cstat, tp_amb=tp_amb) if com_protocolo else ""
    retorno = (
        f'<retCTeSimp xmlns="{NS}" versao="4.00"><tpAmb>{tp_amb}</tpAmb><cUF>52</cUF>'
        f"<verAplic>SVRS-TESTE</verAplic><cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>{prot}</retCTeSimp>"
    )
    return _envelope(retorno, resultado="cteRecepcaoSimpResult", servico="CTeRecepcaoSimpV4")


def ret_cons_sit(chave: str = CHAVE) -> bytes:
    retorno = (
        f'<retConsSitCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVRS-TESTE</verAplic>'
        f"<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo><cUF>52</cUF>{_prot(chave, '100')}"
        "</retConsSitCTe>"
    )
    return _envelope(retorno, resultado="cteConsultaCTResult", servico="CTeConsultaV4")


def ret_status(cstat: str) -> bytes:
    retorno = (
        f'<retConsStatServCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><verAplic>SVSP</verAplic>'
        f"<cStat>{cstat}</cStat><xMotivo>status</xMotivo><cUF>52</cUF>"
        "<dhRecbto>2026-11-26T12:00:00-03:00</dhRecbto></retConsStatServCTe>"
    )
    return _envelope(retorno, resultado="cteStatusServicoCTResult", servico="CTeStatusServicoV4")


def ret_evento(chave: str = CHAVE, cstat: str = "135", tipo: str = "110111") -> bytes:
    retorno = (
        f'<retEventoCTe xmlns="{NS}" versao="4.00"><infEvento><tpAmb>2</tpAmb>'
        "<verAplic>SVRS</verAplic><cOrgao>52</cOrgao>"
        f"<cStat>{cstat}</cStat><xMotivo>Evento registrado</xMotivo><chCTe>{chave}</chCTe>"
        f"<tpEvento>{tipo}</tpEvento><xEvento>Evento CT-e</xEvento><nSeqEvento>1</nSeqEvento>"
        "<dhRegEvento>2026-12-03T10:00:00-03:00</dhRegEvento><nProt>135260000000002</nProt>"
        "</infEvento></retEventoCTe>"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        f"{retorno}</soap:Body></soap:Envelope>"
    ).encode()


def _idem(cabecalho: dict[str, str]) -> dict[str, str]:
    """`Idempotency-Key` é obrigatória nas duas rotas do Simplificado: uma chave nova por chamada, como quem repete a
    chamada com a MESMA chave de acesso (a identidade do documento) e sem querer a deduplicação da chave."""
    return {**cabecalho, "Idempotency-Key": f"idem-{uuid.uuid4().hex}"}


def _sem_identidade(**extra) -> dict:
    dados = pedido(**extra)
    dados.pop("numero")
    dados.pop("chave")
    return dados


def _chave_do_xml(xml: bytes) -> ChaveAcesso:
    return ChaveAcesso.parse(
        etree.fromstring(xml).find(f"{{{NS}}}infCte").get("Id").removeprefix("CTe")
    )


async def _documento(chave: str = CHAVE) -> FiscalDocument | None:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))


async def _contar(modelo=FiscalDocument) -> int:
    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(func.count()).select_from(modelo))


@pytest.fixture(autouse=True)
def circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


@pytest.fixture
async def endpoints(sessao_db) -> None:
    """Linhas da tabela no formato do catálogo oficial: GO (SVRS) e a SVC-SP (SVSP)."""
    linhas = [
        (ServicoSefaz.CTE_RECEPCAO_SIMP, URL_RECEPCAO, "GO", "SVRS"),
        (ServicoSefaz.CTE_CONSULTA_PROTOCOLO, URL_CONSULTA, "GO", "SVRS"),
        (ServicoSefaz.CTE_RECEPCAO_EVENTO, URL_EVENTO, "GO", "SVRS"),
        (ServicoSefaz.CTE_STATUS, URL_SVC_STATUS, "SP", "SVSP"),
        (ServicoSefaz.CTE_RECEPCAO_SIMP, URL_SVC_RECEPCAO, "SP", "SVSP"),
    ]
    for servico, url, uf, autorizador in linhas:
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf=uf,
                ambiente="2",
                servico=servico,
                url=url,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url=FONTE,
                autorizador=autorizador,
            )
        )
    await sessao_db.commit()


class Roteador:
    """Transporte falso por URL: guarda o que iria para a rede (descompactado na recepção) e responde o combinado."""

    def __init__(self) -> None:
        self.enviados: list[tuple[str, bytes]] = []
        self.respostas: dict[str, object] = {}

    async def __call__(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        dados = etree.fromstring(corpo).find(".//{*}cteDadosMsg")
        if url in (URL_RECEPCAO, URL_SVC_RECEPCAO):
            corpo = gzip.decompress(base64.b64decode(dados.text))
        self.enviados.append((url, corpo))
        resposta = self.respostas[url]
        if callable(resposta):
            return await resposta()
        if isinstance(resposta, BaseException):
            raise resposta
        return resposta

    def para(self, url: str) -> list[bytes]:
        return [corpo for destino, corpo in self.enviados if destino == url]


@pytest.fixture
def roteador(transporte_falso) -> Roteador:
    rota = Roteador()
    rota.respostas[URL_RECEPCAO] = ret_simp()
    transporte_falso["impl"] = rota
    return rota


@pytest.fixture
def consulta_falsa(app_teste):
    estado: dict = {"resposta": ret_cons_sit(), "enviados": []}

    class Duble:
        async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
            estado["enviados"].append(url)
            return estado["resposta"]

    app_teste.dependency_overrides[transportes_consulta.obter_transporte_consulta] = Duble
    yield estado
    app_teste.dependency_overrides.pop(transportes_consulta.obter_transporte_consulta, None)


async def _emitir(cliente, tenant_pronto, **extra):
    return await cliente.post(
        EMITIR, json=pedido(**extra), headers=_idem(tenant_pronto["cabecalho"])
    )


# --------------------------------------------------------------------------------------------- geração


class TestGeracao:
    async def test_gera_assina_e_grava_como_cte(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            ROTA, json=pedido(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        validar(resposta.content)
        assert etree.fromstring(resposta.content).tag == f"{{{NS}}}CTeSimp"
        documento = await _documento()
        assert documento.tipo_documento.value == "cte"
        assert documento.xml_assinado == resposta.content.decode("utf-8")
        assert documento.protocolo is None

    async def test_numero_e_da_sequencia_do_cte_57(self, cliente, tenant_pronto) -> None:
        normal = pedido_cte(data_emissao="2026-11-26T12:00:00")
        normal.pop("numero")
        normal.pop("chave")
        primeira = await cliente.post(
            "/v1/transportes/cte", json=normal, headers=_idem(tenant_pronto["cabecalho"])
        )
        assert primeira.status_code == 200, primeira.text
        segunda = await cliente.post(
            ROTA, json=_sem_identidade(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert segunda.status_code == 200, segunda.text
        chave = _chave_do_xml(segunda.content)
        assert (chave.modelo, chave.numero_int) == ("57", 2)

    async def test_recusa_de_regra_devolve_o_numero(self, cliente, tenant_pronto) -> None:
        recusada = await cliente.post(
            ROTA, json=_sem_identidade(cfop="6932"), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert recusada.status_code == 422, recusada.text
        assert "rejeição 954" in recusada.json()["detail"]
        seguinte = await cliente.post(
            ROTA, json=_sem_identidade(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert _chave_do_xml(seguinte.content).numero_int == 1

    async def test_responsavel_tecnico_do_tenant_vai_no_xml(self, cliente, tenant_pronto) -> None:
        gravado = await cliente.put(
            "/v1/me/responsavel-tecnico",
            json={
                "cnpj": "11222333000181",
                "contato": "CONTATO TESTE",
                "email": "contato@exemplo.invalido",
                "fone": "6232221111",
            },
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert gravado.status_code == 200, gravado.text
        resposta = await cliente.post(
            ROTA, json=pedido(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert resposta.status_code == 200, resposta.text
        raiz = etree.fromstring(resposta.content)
        assert (
            raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}infRespTec/{{{NS}}}xContato") == "CONTATO TESTE"
        )

    async def test_fora_do_leiaute_e_regra_leiaute_sem_gravar(
        self, cliente, tenant_pronto, monkeypatch
    ) -> None:
        from app.api.v1 import transportes_ctesimp
        from app.ctesimp import ErroCTeSimp

        def recusar(_dados, _certificado):
            raise ErroCTeSimp("leiaute do CT-e Simplificado: campo X (linha 1)")

        monkeypatch.setattr(transportes_ctesimp, "gerar_assinado", recusar)
        resposta = await cliente.post(
            ROTA, json=pedido(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "cteSimp_v4.00.xsd" in resposta.json()["detalhes"][0]["regra"]
        assert await _contar() == 0

    async def test_campo_de_ctes_normal_e_recusado(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            ROTA, json=pedido(remetente={"nome": "X"}), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert resposta.status_code == 422

    async def test_tipo_5_na_rota_do_cte_aponta_a_rota_nova(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte",
            json=pedido_cte(tipo_cte="5", data_emissao="2026-11-26T12:00:00"),
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert resposta.status_code == 422
        assert "/v1/transportes/cte-simplificado" in resposta.text


# --------------------------------------------------------------------------------------------- emissão


class TestEmissao:
    async def test_autorizado_grava_cte_simp_proc(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert (corpo["autorizado"], corpo["cstat"], corpo["protocolo"]) == (True, "100", PROTOCOLO)
        (enviado,) = roteador.para(URL_RECEPCAO)
        validar(enviado)
        documento = await _documento()
        assert documento.tipo_documento.value == "cte"
        assert documento.xml_assinado == enviado.decode("utf-8")
        proc = documento.xml_autorizado.encode("utf-8")
        validar_proc(proc)
        assert etree.fromstring(proc).tag == f"{{{NS}}}cteSimpProc"
        assert documento.mensagem_status == "Autorizado o uso do CT-e"

    async def test_envelope_e_o_do_cte_recepcao_simp(
        self, cliente, tenant_pronto, endpoints, transporte_falso
    ) -> None:
        capturado: list[bytes] = []

        async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            capturado.append(corpo)
            return ret_simp()

        transporte_falso["impl"] = impl
        assert (await _emitir(cliente, tenant_pronto)).status_code == 200
        envelope = etree.fromstring(capturado[0])
        assert (
            envelope.find(
                ".//{http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoSimpV4}cteDadosMsg"
            )
            is not None
        )

    async def test_rejeicao_grava_o_motivo(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        roteador.respostas[URL_RECEPCAO] = ret_simp(
            "938", com_protocolo=False, motivo="Rejeicao: razao social"
        )
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is False
        documento = await _documento()
        assert (documento.codigo_status, documento.protocolo) == ("938", None)

    @pytest.mark.parametrize(
        "retorno",
        [
            ret_simp(com_protocolo=False),
            ret_simp(chave=chave_cte(numero=9)),
            ret_simp(tp_amb="1"),
        ],
        ids=["sem protocolo", "outra chave", "outro ambiente"],
    )
    async def test_autorizacao_sem_prova_da_chave_nao_autoriza(
        self, cliente, tenant_pronto, endpoints, roteador, retorno
    ) -> None:
        roteador.respostas[URL_RECEPCAO] = retorno
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 504, resposta.text
        assert "sem protocolo de CT-e Simplificado desta chave" in resposta.json()["detail"]
        documento = await _documento()
        assert (documento.codigo_status, documento.xml_autorizado) == ("SEM_CONF", None)

    async def test_queda_grava_sem_conf_e_repeticao_nao_retransmite(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        roteador.respostas[URL_RECEPCAO] = ErroTransporte("timeout simulado")
        primeira = await _emitir(cliente, tenant_pronto)
        assert primeira.status_code == 504, primeira.text
        documento = await _documento()
        assert documento.codigo_status == "SEM_CONF" and documento.xml_assinado
        segunda = await _emitir(cliente, tenant_pronto)
        assert segunda.status_code == 504
        assert "consulte a chave" in segunda.json()["proxima_acao"]
        assert len(roteador.para(URL_RECEPCAO)) == 1

    async def test_repeticao_devolve_a_prova(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        primeira = await _emitir(cliente, tenant_pronto)
        segunda = await _emitir(cliente, tenant_pronto)
        assert primeira.json() == {**segunda.json(), "em_processamento": False}
        assert segunda.json()["protocolo"] == PROTOCOLO
        assert len(roteador.para(URL_RECEPCAO)) == 1

    async def test_soap_fault_grava_sem_confirmacao(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        from app.nfe.transporte import ErroSefazDefinitivo

        roteador.respostas[URL_RECEPCAO] = ErroSefazDefinitivo("soap:Sender")
        resposta = await _emitir(cliente, tenant_pronto)
        # O Fault não prova que o CT-e Simplificado não foi recebido: fica gravado sem confirmação, como a queda.
        assert resposta.status_code == 504
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert await _contar() == 1

    async def test_circuito_aberto_nao_grava(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        roteador.respostas[URL_RECEPCAO] = ErroTransporte("queda")
        for numero in range(1, 8):
            await _emitir(cliente, tenant_pronto, numero=numero, chave=chave_cte(numero=numero))
        enviados = len(roteador.para(URL_RECEPCAO))
        resposta = await _emitir(cliente, tenant_pronto, numero=50, chave=chave_cte(numero=50))
        assert resposta.status_code == 504 and "circuito aberto" in resposta.json()["detail"]
        assert len(roteador.para(URL_RECEPCAO)) == enviados
        assert await _documento(chave_cte(numero=50)) is None

    async def test_sem_endpoint_e_501_antes_da_rede(self, cliente, tenant_pronto, roteador) -> None:
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 501
        assert "CT-e Simplificado" in resposta.json()["detail"]
        assert roteador.enviados == [] and await _contar() == 0

    async def test_regra_local_e_pedido_invalido_sem_gravar(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        resposta = await _emitir(cliente, tenant_pronto, cfop="6932")
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert roteador.enviados == [] and await _contar() == 0

    async def test_producao_sem_habilitacao_recusa_antes_de_tudo(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        resposta = await _emitir(cliente, tenant_pronto, ambiente="producao")
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert roteador.enviados == [] and await _contar() == 0

    async def test_producao_habilitada_vai_com_tpamb_1(
        self, cliente, sessao_db, tenant_pronto, endpoints, roteador
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "cte")
        sessao_db.add(
            WebserviceSefaz(
                modelo="57",
                uf="GO",
                ambiente="1",
                servico=ServicoSefaz.CTE_RECEPCAO_SIMP,
                url=URL_RECEPCAO,
                versao_layout="4.00",
                versao_soap="1.2",
                fonte_url=FONTE,
                autorizador="SVRS",
            )
        )
        await sessao_db.commit()
        roteador.respostas[URL_RECEPCAO] = ret_simp(tp_amb="1")
        tomador = {**pedido()["tomador"], "nome": "TOMADOR DE PRODUCAO"}
        resposta = await _emitir(cliente, tenant_pronto, ambiente="producao", tomador=tomador)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        (enviado,) = roteador.para(URL_RECEPCAO)
        assert (
            etree.fromstring(enviado).findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}tpAmb") == "1"
        )


class TestConcorrencia:
    async def test_duas_requisicoes_iguais_transmitem_uma_vez(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        na_rede, liberar = asyncio.Event(), asyncio.Event()

        async def lenta() -> bytes:
            na_rede.set()
            await liberar.wait()
            return ret_simp()

        roteador.respostas[URL_RECEPCAO] = lenta
        primeira = asyncio.create_task(_emitir(cliente, tenant_pronto))
        await asyncio.wait_for(na_rede.wait(), 30)
        # A primeira está na rede e a trava está livre: a segunda responde sem esperar e sem enviar.
        segunda = await _emitir(cliente, tenant_pronto)
        assert segunda.status_code == 409, segunda.text
        assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        liberar.set()
        assert (await primeira).status_code == 200
        terceira = await _emitir(cliente, tenant_pronto)
        assert terceira.json()["autorizado"] is True
        assert len(roteador.para(URL_RECEPCAO)) == 1

    async def test_reserva_vencida_vira_sem_conf(
        self, cliente, sessao_db, tenant_pronto, endpoints, roteador
    ) -> None:
        """Processo que caiu no meio: a reserva vence (3 min) e a repetição manda consultar, sem reenviar."""
        na_rede = asyncio.Event()

        async def nunca() -> bytes:
            na_rede.set()
            await asyncio.Event().wait()
            raise AssertionError

        roteador.respostas[URL_RECEPCAO] = nunca
        presa = asyncio.create_task(_emitir(cliente, tenant_pronto))
        await asyncio.wait_for(na_rede.wait(), 30)
        await sessao_db.execute(
            text("update fiscal_documents set updated_at = now() - interval '4 minutes'")
        )
        await sessao_db.commit()
        repetida = await _emitir(cliente, tenant_pronto)
        presa.cancel()
        assert repetida.status_code == 504
        assert "SEM_CONF" in repetida.json()["detail"]
        assert len(roteador.para(URL_RECEPCAO)) == 1

    @pytest.mark.parametrize("desfecho", ["resposta", "queda"])
    async def test_prova_gravada_pela_consulta_durante_a_rede_vale(
        self, cliente, tenant_pronto, endpoints, roteador, consulta_falsa, desfecho
    ) -> None:
        """A consulta por chave grava o `cteSimpProc` enquanto a emissão aguarda: a emissão não o sobrescreve."""
        from app.nfe.transporte import ErroTransporte

        async def consultar_no_meio() -> bytes:
            consulta = await cliente.get(
                "/v1/transportes/consulta",
                params={"documento": "cte", "chave": CHAVE, "uf": "GO", "ambiente": "2"},
                headers=_idem(tenant_pronto["cabecalho"]),
            )
            assert consulta.json()["autorizada"] is True, consulta.text
            if desfecho == "queda":
                raise ErroTransporte("caiu depois da consulta")
            return ret_simp("539", com_protocolo=False, motivo="Rejeicao: duplicidade")

        roteador.respostas[URL_RECEPCAO] = consultar_no_meio
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["autorizado"], resposta.json()["protocolo"]) == (True, PROTOCOLO)
        documento = await _documento()
        validar_proc(documento.xml_autorizado.encode())


# --------------------------------------------------------------------------------------------- contingência


class TestContingencia:
    async def test_svc_em_operacao_autoriza_e_registra_a_linha(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        chave = chave_cte(tp_emis="8")
        roteador.respostas[URL_SVC_STATUS] = ret_status("113")
        roteador.respostas[URL_SVC_RECEPCAO] = ret_simp(chave=chave)
        resposta = await _emitir(cliente, tenant_pronto, chave=chave, tipo_emissao="8")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        assert resposta.json()["contingencia"]["autorizador"] == "SVC-SP"
        assert len(roteador.para(URL_SVC_RECEPCAO)) == 1
        async with obter_sessionmaker()() as sessao:
            linha = await sessao.scalar(select(DocumentoContingencia))
            documento = await sessao.scalar(select(FiscalDocument))
        assert linha is not None and linha.fiscal_document_id == documento.id
        assert (linha.chave, linha.modelo, linha.tp_emis, linha.uf, linha.ambiente) == (
            chave,
            "57",
            "8",
            "GO",
            "2",
        )
        assert (linha.autorizador, linha.status, linha.tentativas) == ("SVC-SP", "autorizada", 1)
        assert linha.ultimo_cstat == "100"

    async def test_svc_fora_de_operacao_nao_grava(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        roteador.respostas[URL_SVC_STATUS] = ret_status("114")
        resposta = await _emitir(
            cliente, tenant_pronto, chave=chave_cte(tp_emis="8"), tipo_emissao="8"
        )
        assert resposta.status_code == 502
        assert roteador.para(URL_SVC_RECEPCAO) == []
        assert await _contar() == 0 and await _contar(DocumentoContingencia) == 0

    async def test_svc_queda_grava_sem_conf_na_linha(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        roteador.respostas[URL_SVC_STATUS] = ret_status("113")
        roteador.respostas[URL_SVC_RECEPCAO] = ErroTransporte("queda na SVC")
        resposta = await _emitir(
            cliente, tenant_pronto, chave=chave_cte(tp_emis="8"), tipo_emissao="8"
        )
        assert resposta.status_code == 504
        async with obter_sessionmaker()() as sessao:
            linha = await sessao.scalar(select(DocumentoContingencia))
        assert linha.status == "sem_confirmacao"

    async def test_substituicao_na_svc_e_940(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        resposta = await _emitir(
            cliente,
            tenant_pronto,
            chave=chave_cte(tp_emis="8"),
            tipo_emissao="8",
            tipo_cte="6",
            substituicao={"chave": chave_cte(numero=9)},
        )
        assert resposta.status_code == 422 and "rejeição 940" in resposta.json()["detail"]

    async def test_offline_e_transmissao_posterior_pelo_servico_do_simplificado(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        chave = chave_cte(tp_emis="2")
        roteador.respostas[URL_RECEPCAO] = ret_simp(chave=chave)
        emitida = await _emitir(
            cliente,
            tenant_pronto,
            chave=chave,
            tipo_emissao="2",
            contingencia={
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
            },
        )
        assert emitida.status_code == 200, emitida.text
        assert emitida.json()["contingencia"]["status"] == "pendente"
        assert roteador.enviados == []
        impresso = await cliente.get(
            f"/v1/contingencia/{chave}/representacao", headers=_idem(tenant_pronto["cabecalho"])
        )
        assert impresso.status_code == 200, impresso.text
        assert "de Transporte Eletrônico Simplificado" in _texto_pdf(impresso.content)
        transmitida = await cliente.post(
            f"/v1/contingencia/{chave}/transmitir", headers=_idem(tenant_pronto["cabecalho"])
        )
        assert transmitida.status_code == 200, transmitida.text
        assert transmitida.json()["autorizado"] is True
        assert len(roteador.para(URL_RECEPCAO)) == 1
        documento = await _documento(chave)
        assert etree.fromstring(documento.xml_autorizado.encode()).tag == f"{{{NS}}}cteSimpProc"


# --------------------------------------------------------------------------------------------- depois da emissão


class TestDepoisDaEmissao:
    async def test_consulta_reconcilia_sem_conf_com_cte_simp_proc(
        self, cliente, tenant_pronto, endpoints, roteador, consulta_falsa
    ) -> None:
        from app.nfe.transporte import ErroTransporte

        roteador.respostas[URL_RECEPCAO] = ErroTransporte("queda")
        assert (await _emitir(cliente, tenant_pronto)).status_code == 504
        consulta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": "cte", "chave": CHAVE, "uf": "GO", "ambiente": "2"},
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert consulta.status_code == 200, consulta.text
        assert consulta.json()["autorizada"] is True
        documento = await _documento()
        assert etree.fromstring(documento.xml_autorizado.encode()).tag == f"{{{NS}}}cteSimpProc"

    async def test_cancelamento_pela_rota_do_cte(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        assert (await _emitir(cliente, tenant_pronto)).status_code == 200
        roteador.respostas[URL_EVENTO] = ret_evento()
        resposta = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": "CANCELAMENTO POR ERRO DE DIGITACAO"},
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["aceito"] is True
        assert await _contar(NfeEvento) == 1

    async def test_comprovante_le_as_nfe_das_entregas(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        assert (await _emitir(cliente, tenant_pronto)).status_code == 200
        base = {
            "data_hora": "2026-11-27T10:00:00-03:00",
            "documento_recebedor": "12345678900",
            "nome_recebedor": "RECEBEDOR",
            "imagem_base64": base64.b64encode(b"imagem").decode(),
            "data_hora_hash": "2026-11-27T10:00:00-03:00",
        }
        sem_nfe = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/comprovante-entrega",
            json=base,
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert sem_nfe.status_code == 409 and "rejeição 865" in sem_nfe.json()["detail"]
        outra = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/comprovante-entrega",
            json={**base, "chaves_nfe": [chave_nfe(9)]},
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert outra.status_code == 409 and "rejeição 864" in outra.json()["detail"]
        assert roteador.para(URL_EVENTO) == []

    async def test_outro_tenant_nao_transmite_nem_grava_sobre_a_chave(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        """Contingência (transmitir e impresso), comprovante e insucesso de outro tenant: 404, nada enviado."""
        chave = chave_cte(tp_emis="2")
        emitida = await _emitir(
            cliente,
            tenant_pronto,
            chave=chave,
            tipo_emissao="2",
            contingencia={
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
            },
        )
        assert emitida.status_code == 200, emitida.text
        cabecalho = (await tenant_com_escopo(cliente))["cabecalho"]
        antes = (await _contar(), await _contar(NfeEvento), await _contar(DocumentoContingencia))
        entrega = {
            "data_hora": "2026-11-27T10:00:00-03:00",
            "documento_recebedor": "12345678900",
            "nome_recebedor": "RECEBEDOR",
            "imagem_base64": base64.b64encode(b"imagem").decode(),
            "data_hora_hash": "2026-11-27T10:00:00-03:00",
            "chaves_nfe": [chave_nfe(1)],
        }
        insucesso = {"data_hora_tentativa": "2026-11-27T10:00:00-03:00", "motivo": "1"}
        for metodo, caminho, corpo in (
            ("POST", f"/v1/contingencia/{chave}/transmitir", None),
            ("GET", f"/v1/contingencia/{chave}/representacao", None),
            ("POST", f"/v1/transportes/cte/{chave}/comprovante-entrega", entrega),
            ("POST", f"/v1/transportes/cte/{chave}/insucesso-entrega", insucesso),
        ):
            resposta = await cliente.request(metodo, caminho, json=corpo, headers=cabecalho)
            assert resposta.status_code == 404, (caminho, resposta.text)
        assert roteador.enviados == []
        depois = (await _contar(), await _contar(NfeEvento), await _contar(DocumentoContingencia))
        assert depois == antes

    async def test_outro_tenant_nao_enxerga(
        self, cliente, tenant_pronto, endpoints, roteador, consulta_falsa
    ) -> None:
        assert (await _emitir(cliente, tenant_pronto)).status_code == 200
        outro = await tenant_com_escopo(cliente)
        cabecalho = outro["cabecalho"]
        consulta = await cliente.get(
            "/v1/transportes/consulta",
            params={"documento": "cte", "chave": CHAVE, "uf": "GO", "ambiente": "2"},
            headers=cabecalho,
        )
        assert consulta.status_code == 404
        cancelamento = await cliente.post(
            f"/v1/transportes/cte/{CHAVE}/cancelar",
            json={"justificativa": "CANCELAMENTO POR ERRO DE DIGITACAO"},
            headers=cabecalho,
        )
        assert cancelamento.status_code == 404
        assert roteador.para(URL_EVENTO) == []


def _texto_pdf(pdf: bytes) -> str:
    return "\n".join(pagina.extract_text() or "" for pagina in PdfReader(BytesIO(pdf)).pages)


class TestDacte:
    async def test_dacte_do_simplificado_pela_rota_de_representacao(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        assert (await _emitir(cliente, tenant_pronto)).status_code == 200
        documento = await _documento()
        resposta = await cliente.post(
            "/v1/representacoes",
            params={"formato": "dacte"},
            files={"arquivo": ("proc.xml", documento.xml_autorizado.encode(), "application/xml")},
            headers=_idem(tenant_pronto["cabecalho"]),
        )
        assert resposta.status_code == 200, resposta.text
        texto = _texto_pdf(resposta.content)
        for esperado in (
            "de Transporte Eletrônico Simplificado",
            "5-Simplificado",
            "ENTREGA 1",
            "ENTREGA 2",
            chave_em_blocos(chave_nfe(1)),
            chave_em_blocos(chave_nfe(2)),
            NOME_HOMOLOGACAO,
            "5300108 - BRASILIA",
            PROTOCOLO,
            "TOTAL DA CBS",
            "0,90",
            "RNTRC DA EMPRESA",
            " ".join(CHAVE[i : i + 4] for i in range(0, 44, 4)),
        ):
            assert esperado in texto, esperado
        # O protocolo sai do `protCTe` do `cteSimpProc` gravado: nenhum obrigatório falta no rodapé.
        assert "Campos não encontrados" not in texto


# --------------------------------------------------------------------------------------------- tpCTe 6 pela rota


class TestSubstituicaoPelaRota:
    @pytest.mark.parametrize(
        ("extra", "regra"),
        [
            ({"chave": chave_cte(tp_emis="8"), "tipo_emissao": "8"}, "940"),
            (
                {
                    "chave": chave_cte(tp_emis="2"),
                    "tipo_emissao": "2",
                    "contingencia": {
                        "dh_cont": "2026-11-26T11:00:00-03:00",
                        "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
                    },
                },
                "503",
            ),
            ({"substituicao": None}, "505"),
        ],
    )
    async def test_emitir_recusa_antes_de_numero_e_rede(
        self, cliente, tenant_pronto, endpoints, roteador, extra, regra
    ) -> None:
        corpo = {"tipo_cte": "6", "substituicao": {"chave": chave_cte(numero=9)}, **extra}
        resposta = await _emitir(cliente, tenant_pronto, **corpo)
        assert resposta.status_code == 422, resposta.text
        assert f"rejeição {regra}" in resposta.json()["detail"]
        assert roteador.enviados == []
        assert (await _contar(), await _contar(DocumentoContingencia)) == (0, 0)

    async def test_gerar_sem_substituicao_nao_consome_numero(self, cliente, tenant_pronto) -> None:
        recusada = await cliente.post(
            ROTA, json=_sem_identidade(tipo_cte="6"), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert recusada.status_code == 422 and "rejeição 505" in recusada.json()["detail"]
        seguinte = await cliente.post(
            ROTA, json=_sem_identidade(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert _chave_do_xml(seguinte.content).numero_int == 1


# --------------------------------------------------------------------------------------------- gerado e depois emitido


async def _gerar(cliente, cabecalho) -> bytes:
    resposta = await cliente.post(ROTA, json=pedido(), headers=_idem(cabecalho))
    assert resposta.status_code == 200, resposta.text
    return resposta.content


class TestGeradoDepoisEmitido:
    """O documento só gerado (`POST /cte-simplificado`) vira a reserva da emissão da mesma chave."""

    async def test_emitir_o_gerado_autoriza_na_mesma_linha_sem_novo_numero(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        await _gerar(cliente, tenant_pronto["cabecalho"])
        resposta = await _emitir(cliente, tenant_pronto)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["autorizado"] is True
        assert await _contar() == 1
        documento = await _documento()
        assert (documento.codigo_status, documento.numero) == ("100", "1")
        (enviado,) = roteador.para(URL_RECEPCAO)
        assert documento.xml_assinado == enviado.decode()
        # A data gravada é a do XML que saiu, não a da geração: a exportação filtra o período por ela.
        assert documento.emitido_em == datetime.fromisoformat("2026-11-26T12:00:00-03:00")
        seguinte = await cliente.post(
            ROTA, json=_sem_identidade(), headers=_idem(tenant_pronto["cabecalho"])
        )
        assert _chave_do_xml(seguinte.content).numero_int == 2

    async def test_producao_sem_habilitacao_continua_recusada(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        gerado = await _gerar(cliente, tenant_pronto["cabecalho"])
        resposta = await _emitir(cliente, tenant_pronto, ambiente="producao")
        assert resposta.status_code == 403
        documento = await _documento()
        assert (documento.codigo_status, documento.xml_assinado) == (None, gerado.decode())
        assert documento.ambiente.value == "homologacao"
        assert roteador.enviados == []

    async def test_nada_enviado_devolve_a_linha_ao_estado_de_gerada(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:

        gerado = await _gerar(cliente, tenant_pronto["cabecalho"])
        antes = await _documento()
        from app.core.circuit import CircuitoAberto

        roteador.respostas[URL_RECEPCAO] = CircuitoAberto(30)
        assert (await _emitir(cliente, tenant_pronto)).status_code == 504
        documento = await _documento()
        assert (
            documento.codigo_status,
            documento.mensagem_status,
            documento.xml_assinado,
            documento.emitido_em,
        ) == (None, None, gerado.decode(), antes.emitido_em)
        roteador.respostas[URL_RECEPCAO] = ret_simp()
        assert (await _emitir(cliente, tenant_pronto)).json()["autorizado"] is True
        assert await _contar() == 1

    async def test_duas_emissoes_simultaneas_do_gerado_enviam_uma_vez(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        await _gerar(cliente, tenant_pronto["cabecalho"])
        na_rede, liberar = asyncio.Event(), asyncio.Event()

        async def lenta() -> bytes:
            na_rede.set()
            await liberar.wait()
            return ret_simp()

        roteador.respostas[URL_RECEPCAO] = lenta
        primeira = asyncio.create_task(_emitir(cliente, tenant_pronto))
        await asyncio.wait_for(na_rede.wait(), 30)
        segunda = await _emitir(cliente, tenant_pronto)
        liberar.set()
        assert (await primeira).status_code == 200
        assert segunda.status_code == 409
        assert len(roteador.para(URL_RECEPCAO)) == 1 and await _contar() == 1

    async def test_gerado_de_outro_tenant_nao_e_tocado(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        gerado = await _gerar(cliente, tenant_pronto["cabecalho"])
        outro = await tenant_com_escopo(cliente)
        enviado = await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=_idem(outro["cabecalho"]),
        )
        assert enviado.status_code in (200, 201), enviado.text
        resposta = await cliente.post(EMITIR, json=pedido(), headers=_idem(outro["cabecalho"]))
        assert resposta.status_code == 200, resposta.text
        async with obter_sessionmaker()() as sessao:
            linhas = (await sessao.scalars(select(FiscalDocument))).all()
        assert len(linhas) == 2
        do_primeiro = next(d for d in linhas if str(d.tenant_id) == tenant_pronto["tenant"]["id"])
        assert (do_primeiro.codigo_status, do_primeiro.xml_assinado) == (None, gerado.decode())

    async def test_repetir_o_offline_devolve_o_pendente(
        self, cliente, tenant_pronto, endpoints, roteador
    ) -> None:
        """Documento off-line (sem `cStat`, com linha de contingência) não é "só gerado": a repetição devolve o
        pendente, sem regravar nem abrir segunda linha."""
        corpo = {
            "chave": chave_cte(tp_emis="2"),
            "tipo_emissao": "2",
            "contingencia": {
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
            },
        }
        primeira = await _emitir(cliente, tenant_pronto, **corpo)
        assert primeira.status_code == 200, primeira.text
        antes = await _documento(corpo["chave"])
        repetida = await _emitir(cliente, tenant_pronto, **corpo)
        assert repetida.status_code == 200, repetida.text
        assert repetida.json()["contingencia"]["status"] == "pendente"
        depois = await _documento(corpo["chave"])
        assert (depois.xml_assinado, depois.updated_at) == (antes.xml_assinado, antes.updated_at)
        assert (await _contar(), await _contar(DocumentoContingencia)) == (1, 1)
        assert roteador.enviados == []

    async def test_offline_sobre_linha_gerada_nao_cria_segunda(
        self, cliente, sessao_db, tenant_pronto, endpoints, roteador
    ) -> None:
        import uuid

        from app.db.models.enums import AmbienteFiscal, TipoDocumento

        chave = chave_cte(tp_emis="2")
        sessao_db.add(
            FiscalDocument(
                tenant_id=uuid.UUID(tenant_pronto["tenant"]["id"]),
                tipo_documento=TipoDocumento.CTE,
                ambiente=AmbienteFiscal.HOMOLOGACAO,
                chave=chave,
                numero="1",
                serie="1",
                xml_assinado="<CTeSimp/>",
            )
        )
        await sessao_db.commit()
        resposta = await _emitir(
            cliente,
            tenant_pronto,
            chave=chave,
            tipo_emissao="2",
            contingencia={
                "dh_cont": "2026-11-26T11:00:00-03:00",
                "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
            },
        )
        assert resposta.status_code == 200, resposta.text
        assert (await _contar(), await _contar(DocumentoContingencia)) == (1, 1)
        assert (await _documento(chave)).xml_assinado.startswith("<?xml")


RET_CTE = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
    '<cteRecepcaoResult xmlns="http://www.portalfiscal.inf.br/cte/wsdl/CTeRecepcaoSincV4">'
    f'<retCTe xmlns="{NS}" versao="4.00"><tpAmb>2</tpAmb><cUF>52</cUF><verAplic>SVRS-TESTE</verAplic>'
    "<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo>{prot}</retCTe>"
    "</cteRecepcaoResult></soap:Body></soap:Envelope>"
)


async def test_cte_normal_gerado_e_depois_emitido(
    cliente, sessao_db, tenant_pronto, endpoints, roteador
) -> None:
    """A mesma correção vale para o CT-e 57 (o fluxo é o comum): a linha gerada vira a reserva."""
    url = "https://cte-homologacao.svrs.invalido/ws/CTeRecepcaoSincV4"
    sessao_db.add(
        WebserviceSefaz(
            modelo="57",
            uf="GO",
            ambiente="2",
            servico=ServicoSefaz.CTE_RECEPCAO_SINC,
            url=url,
            versao_layout="4.00",
            versao_soap="1.2",
            fonte_url=FONTE,
            autorizador="SVRS",
        )
    )
    await sessao_db.commit()
    normal = pedido_cte(data_emissao="2026-11-26T12:00:00")
    gerado = await cliente.post(
        "/v1/transportes/cte", json=normal, headers=_idem(tenant_pronto["cabecalho"])
    )
    assert gerado.status_code == 200, gerado.text
    chave = normal["chave"]
    roteador.respostas[url] = RET_CTE.replace("{prot}", _prot(chave, "100")).encode()
    resposta = await cliente.post(
        "/v1/transportes/cte/emitir", json=normal, headers=_idem(tenant_pronto["cabecalho"])
    )
    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["autorizado"] is True
    assert await _contar() == 1


async def test_offline_com_idempotency_key_prende_o_documento_a_chave(
    cliente, tenant_pronto, endpoints, roteador, sessao_db
) -> None:
    from tests.test_transportes_idempotencia import conferir_idempotencia_offline

    corpo = pedido(
        chave=chave_cte(tp_emis="2"),
        tipo_emissao="2",
        contingencia={
            "dh_cont": "2026-11-26T11:00:00-03:00",
            "justificativa": "AUTORIZADOR FORA DO AR NO MOMENTO",
        },
    )
    await conferir_idempotencia_offline(cliente, tenant_pronto, sessao_db, EMITIR, corpo)
    assert roteador.enviados == []


async def test_a_emissao_trava_o_contador_na_ordem(cliente, tenant_pronto, gravador) -> None:
    resposta = await cliente.post(
        ROTA, json=_sem_identidade(), headers=_idem(tenant_pronto["cabecalho"])
    )
    assert resposta.status_code == 200, resposta.text
    gravador.conferir_o_contador()
