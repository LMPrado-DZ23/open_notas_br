"""Rotas do CT-e OS: `POST /v1/transportes/cte-os` (gera e assina) e `/cte-os/emitir` (transmite).

O que se prova, e por quê:

- a geração reserva o número pela numeração transacional (tenant + série + **modelo 67**), compõe a chave e
  devolve XML assinado que passa no XSD oficial; recusa de regra devolve o número;
- números concorrentes não se repetem e não compartilham sequência com o CT-e 57;
- a emissão sem endpoint de `CTeRecepcaoOSV4` cadastrado recusa com erro estável **antes** de qualquer chamada;
- com endpoint (substituído no teste, já que a tabela oficial ainda não aceita modelo 67) e transporte falso:
  autorização grava `cteOSProc` validado, rejeição grava o motivo, `cStat 100` sem protocolo não vira
  autorizado, queda grava `SEM_CONF`, replay devolve a prova sem retransmitir.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
from uuid import UUID

import pytest
from app.cteos import validar
from app.cteos.autorizacao import validar_proc
from lxml import etree
from sqlalchemy import select

from notasbr.chave import ChaveAcesso
from tests.cteos_comum import CHAVE, NS, pedido, ret_cteos
from tests.nfe_comum import habilitar_producao
from tests.ordem_das_travas_comum import gravador
from tests.test_fase2_certificado import SENHA, gerar_pfx

__all__ = ["gravador"]

URL_FALSA = "https://autorizador.invalido/ws/CTeRecepcaoOSV4"


async def _documento(chave: str):
    from app.db.models.invoice import FiscalDocument
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as sessao:
        return await sessao.scalar(select(FiscalDocument).where(FiscalDocument.chave == chave))


@pytest.fixture
async def ambiente_emissao(cliente, sessao_db):
    """Tenant com A1 ativo no cofre (mesmo CNPJ do emitente do pedido)."""
    from app.certificates import service as certificados

    criado = await cliente.post("/v1/tenants", json={"slug": "cteos-a", "nome": "CTe OS A"})
    assert criado.status_code == 201, criado.text
    corpo = criado.json()
    await certificados.registrar(
        sessao_db, UUID(corpo["id"]), apelido="a1", pfx=gerar_pfx(), senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {"cabecalho": {"X-API-Key": corpo["api_key"]}, "tenant_id": corpo["id"]}


def _sem_identidade(**extra) -> dict:
    dados = pedido(**extra)
    dados.pop("numero")
    dados.pop("chave")
    return dados


def _chave_do_xml(xml: bytes) -> ChaveAcesso:
    identificador = etree.fromstring(xml).find(f"{{{NS}}}infCte").get("Id")
    return ChaveAcesso.parse(identificador.removeprefix("CTe"))


class TestGeracao:
    async def test_devolve_xml_assinado_valido_e_persiste(self, cliente, ambiente_emissao) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte-os", json=pedido(), headers=ambiente_emissao["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        assert resposta.headers["content-type"].startswith("application/xml")
        validar(resposta.content)
        raiz = etree.fromstring(resposta.content)
        assert raiz.tag == f"{{{NS}}}CTeOS"
        assert raiz.findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}tpAmb") == "2"

        documento = await _documento(CHAVE)
        assert documento is not None
        assert documento.tipo_documento.value == "cteos"
        assert documento.xml_assinado == resposta.content.decode("utf-8")
        assert documento.protocolo is None
        assert str(documento.tenant_id) == ambiente_emissao["tenant_id"]

    async def test_reserva_numero_e_compoe_chave_modelo_67(self, cliente, ambiente_emissao) -> None:
        primeira = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )
        segunda = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )

        assert primeira.status_code == 200, primeira.text
        assert segunda.status_code == 200, segunda.text
        chaves = [_chave_do_xml(primeira.content), _chave_do_xml(segunda.content)]
        assert [chave.modelo for chave in chaves] == ["67", "67"]
        assert [chave.numero_int for chave in chaves] == [1, 2]
        assert chaves[0].c_uf == "52"
        assert chaves[0].cnpj == "11222333000181"

    async def test_numero_omitido_e_extraido_da_chave(self, cliente, ambiente_emissao) -> None:
        dados = pedido()
        dados.pop("numero")
        resposta = await cliente.post(
            "/v1/transportes/cte-os", json=dados, headers=ambiente_emissao["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text

    async def test_numero_fora_da_sequencia_recusa_sem_consumir(
        self, cliente, ambiente_emissao
    ) -> None:
        from tests.cteos_comum import chave_os

        fora = await cliente.post(
            "/v1/transportes/cte-os",
            json=pedido(numero=2, chave=chave_os(numero=2)),
            headers=ambiente_emissao["cabecalho"],
        )
        assert fora.status_code == 409, fora.text

        seguinte = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )
        assert seguinte.status_code == 200, seguinte.text
        assert _chave_do_xml(seguinte.content).numero_int == 1

    async def test_regra_recusada_e_422_e_devolve_o_numero(self, cliente, ambiente_emissao) -> None:
        recusada = await cliente.post(
            "/v1/transportes/cte-os",
            json=_sem_identidade(valor_receber="1000.01"),
            headers=ambiente_emissao["cabecalho"],
        )
        assert recusada.status_code == 422, recusada.text
        assert "531" in recusada.json()["detail"]

        seguinte = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )
        assert seguinte.status_code == 200, seguinte.text
        assert _chave_do_xml(seguinte.content).numero_int == 1

    async def test_emitente_diferente_do_certificado_recusa_sem_consumir_numero(
        self, cliente, ambiente_emissao
    ) -> None:
        """O A1 do tenant não pode assinar CT-e OS de outro CNPJ (mesma guarda do fluxo de emissão)."""
        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker

        outro = {**pedido()["emitente"], "cnpj": "11444777000161"}
        recusada = await cliente.post(
            "/v1/transportes/cte-os",
            json=_sem_identidade(emitente=outro),
            headers=ambiente_emissao["cabecalho"],
        )
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "certificado ativo não pertence ao CNPJ do emitente" in recusada.json()["detail"]

        async with obter_sessionmaker()() as sessao:
            assert await sessao.scalar(select(FiscalDocument.id)) is None

        seguinte = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )
        assert seguinte.status_code == 200, seguinte.text
        assert _chave_do_xml(seguinte.content).numero_int == 1

    async def test_numeracao_concorrente_sem_duplicidade(self, cliente, ambiente_emissao) -> None:
        respostas = await asyncio.gather(
            *(
                cliente.post(
                    "/v1/transportes/cte-os",
                    json=_sem_identidade(),
                    headers=ambiente_emissao["cabecalho"],
                )
                for _ in range(5)
            )
        )
        assert all(resposta.status_code == 200 for resposta in respostas), [
            resposta.text for resposta in respostas
        ]
        numeros = sorted(_chave_do_xml(resposta.content).numero_int for resposta in respostas)
        assert numeros == [1, 2, 3, 4, 5]

    async def test_sequencia_do_modelo_67_e_separada_do_cte_57(
        self, cliente, ambiente_emissao
    ) -> None:
        from tests.test_transporte_schemas import cte

        cte_57 = cte(data_emissao="2026-11-26T12:00:00")
        cte_57.pop("numero")
        cte_57.pop("chave")
        normal = await cliente.post(
            "/v1/transportes/cte", json=cte_57, headers=ambiente_emissao["cabecalho"]
        )
        assert normal.status_code == 200, normal.text

        resposta = await cliente.post(
            "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert _chave_do_xml(resposta.content).numero_int == 1

    async def test_sem_certificado_e_422(self, cliente) -> None:
        criado = await cliente.post("/v1/tenants", json={"slug": "cteos-sem", "nome": "Sem A1"})
        assert criado.status_code == 201, criado.text
        resposta = await cliente.post(
            "/v1/transportes/cte-os",
            json=pedido(),
            headers={"X-API-Key": criado.json()["api_key"]},
        )
        assert resposta.status_code == 422, resposta.text
        assert "certificado A1 ativo" in resposta.json()["detail"]

    async def test_payload_invalido_e_422(self, cliente, ambiente_emissao) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte-os",
            json=pedido(data_emissao="2026-11-26T12:00:00"),
            headers=ambiente_emissao["cabecalho"],
        )
        assert resposta.status_code == 422

    async def test_sem_chave_de_api_e_401(self, cliente) -> None:
        resposta = await cliente.post("/v1/transportes/cte-os", json=pedido())
        assert resposta.status_code == 401


@pytest.fixture
def endpoint_falso(monkeypatch):
    """Substitui a consulta à tabela oficial: ela ainda não aceita linha de modelo 67 (CHECK do banco)."""
    from app.api.v1 import transportes_transmissao
    from app.db.models.webservice_sefaz import ServicoSefaz

    consultas: list[dict[str, object]] = []

    async def url(_db, *, perfil, uf, ambiente):
        consultas.append({"modelo": perfil.modelo, "servico": perfil.servico, "uf": uf})
        assert perfil.modelo == "67"
        assert perfil.servico is ServicoSefaz.CTE_RECEPCAO_OS
        return URL_FALSA

    monkeypatch.setattr(transportes_transmissao, "_url_do_servico", url)
    return consultas


def _capturar(transporte_falso, resposta: bytes) -> list[bytes]:
    """Guarda o CT-e OS que iria para o autorizador (descompactado do `cteDadosMsg`)."""
    enviados: list[bytes] = []

    async def impl(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
        assert url == URL_FALSA
        dados = etree.fromstring(corpo).find(".//{*}cteDadosMsg")
        enviados.append(gzip.decompress(base64.b64decode(dados.text)))
        return resposta

    transporte_falso["impl"] = impl
    return enviados


class TestEmissao:
    async def test_sem_endpoint_cadastrado_e_501_antes_de_transmitir(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        enviados = _capturar(transporte_falso, ret_cteos())
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert "CT-e OS" in resposta.json()["detail"] and "GO" in resposta.json()["detail"]
        assert enviados == []

    async def test_autorizado_grava_proc_validado(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        enviados = _capturar(transporte_falso, ret_cteos())
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )

        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is True
        assert corpo["cstat"] == "100"
        assert corpo["protocolo"] == "152260000000001"
        assert corpo["chave"] == CHAVE
        assert endpoint_falso == [
            {"modelo": "67", "servico": endpoint_falso[0]["servico"], "uf": "GO"}
        ]

        assert len(enviados) == 1
        validar(enviados[0])
        documento = await _documento(CHAVE)
        assert documento.tipo_documento.value == "cteos"
        assert documento.codigo_status == "100"
        assert documento.protocolo == "152260000000001"
        assert documento.xml_assinado == enviados[0].decode("utf-8")
        proc = documento.xml_autorizado.encode("utf-8")
        validar_proc(proc)
        assert etree.fromstring(proc).tag == f"{{{NS}}}cteOSProc"

    async def test_producao_vai_com_tpamb_1(
        self, cliente, sessao_db, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        await habilitar_producao(sessao_db, tenant_pronto["tenant"]["id"], "cteos")
        # O protocolo de produção vem com tpAmb 1: o de outro ambiente não prova o documento (A5).
        producao = ret_cteos().replace(b"<tpAmb>2</tpAmb>", b"<tpAmb>1</tpAmb>")
        enviados = _capturar(transporte_falso, producao)
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir",
            json={**pedido(), "ambiente": "producao"},
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 200, resposta.text
        tp_amb = etree.fromstring(enviados[0]).findtext(f"{{{NS}}}infCte/{{{NS}}}ide/{{{NS}}}tpAmb")
        assert tp_amb == "1"

    async def test_rejeicao_persiste_motivo_e_nao_autoriza(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        _capturar(
            transporte_falso,
            ret_cteos("539", com_protocolo=False, motivo="Rejeicao: Duplicidade de CT-e"),
        )
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["autorizado"] is False
        assert corpo["cstat"] == "539"
        assert corpo["motivo"] == "Rejeicao: Duplicidade de CT-e"

        documento = await _documento(CHAVE)
        assert documento.codigo_status == "539"
        assert documento.protocolo is None
        assert documento.xml_autorizado is None

    async def test_cstat_100_sem_protocolo_nao_marca_autorizado(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        _capturar(transporte_falso, ret_cteos(com_protocolo=False))
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        assert "sem protocolo de CT-e OS" in resposta.json()["detail"]

    async def test_replay_devolve_a_prova_sem_retransmitir(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        enviados = _capturar(transporte_falso, ret_cteos())
        primeira = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        segunda = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert primeira.status_code == 200, primeira.text
        assert segunda.status_code == 200, segunda.text
        assert segunda.json()["protocolo"] == primeira.json()["protocolo"]
        assert len(enviados) == 1

    async def test_queda_grava_sem_confirmacao(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        async def cai(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            raise TimeoutError("sem resposta")

        transporte_falso["impl"] = cai
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        assert "consulte a chave" in resposta.json()["detail"]
        documento = await _documento(CHAVE)
        assert documento.codigo_status == "SEM_CONF"
        assert documento.tipo_documento.value == "cteos"

    async def test_regra_local_recusada_e_pedido_invalido(
        self, cliente, tenant_pronto, transporte_falso, endpoint_falso
    ) -> None:
        enviados = _capturar(transporte_falso, ret_cteos())
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir",
            json=pedido(tomador=None),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "757" in resposta.json()["detail"]
        assert enviados == []

    async def test_sem_certificado_e_422(self, cliente, sessao_db, endpoint_falso) -> None:
        from tests.nfe_comum import tenant_com_escopo

        sem_certificado = await tenant_com_escopo(cliente)
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir", json=pedido(), headers=sem_certificado["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_identidade_e_obrigatoria_na_emissao(
        self, cliente, tenant_pronto, transporte_falso
    ) -> None:
        resposta = await cliente.post(
            "/v1/transportes/cte-os/emitir",
            json=_sem_identidade(),
            headers=tenant_pronto["cabecalho"],
        )
        assert resposta.status_code == 422


async def test_a_emissao_trava_o_contador_na_ordem(cliente, ambiente_emissao, gravador) -> None:
    resposta = await cliente.post(
        "/v1/transportes/cte-os", json=_sem_identidade(), headers=ambiente_emissao["cabecalho"]
    )
    assert resposta.status_code == 200, resposta.text
    gravador.conferir_o_contador()
