"""Rotas v1 da NF3e (modelo 66) com PostgreSQL real e autorizador dublê: nada sai da máquina.

Prova, pela rota HTTP: numeração transacional por tenant + CNPJ + série + ambiente (sem duplicidade sob
concorrência, número devolvido na recusa local), geração validada no XSD oficial, assinatura conferida, envio
compactado ao `NF3eRecepcaoSinc`, `nf3eProc` validado só com protocolo, desfechos sem resposta (gravado como
`SEM_CONF`, reconsultável), recusa de envelope, resposta fora do leiaute e circuito aberto (nada gravado),
produção desligada por padrão, isolamento entre tenants, reconsulta e cancelamento (110111).
"""

from __future__ import annotations

import asyncio
import base64
import gzip
from uuid import UUID

import pytest
from app.api.v1 import nfe_emissao
from app.core.resiliencia import registro_padrao
from app.nf3e import SCHEMA_PROC, ler_xml, validar, validar_no_schema
from app.nf3e.autorizacao import chave_valida
from app.nfe.transporte import ErroSefazDefinitivo
from lxml import etree
from sqlalchemy import select, update

from tests.nf3e_comum import (
    NS,
    PROTOCOLO,
    AutorizadorFalso,
    com_chave,
    endpoints,
    pedido,
    ret_cons_sit,
    ret_evento,
    ret_nf3e,
)
from tests.ordem_das_travas_comum import gravador
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.verificacao_xmldsig import (
    AssinaturaInvalida,
    adulterar_um_byte,
    certificado_der,
    verificar_assinatura,
)

__all__ = ["gravador"]

NS_DSIG = "http://www.w3.org/2000/09/xmldsig#"
JUSTIFICATIVA = "Cancelamento por erro na leitura do medidor"


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    registro_padrao.resetar()
    yield
    registro_padrao.resetar()


async def _tenant(
    cliente, sessao_db, slug: str, *, escopos: tuple[str, ...] = ("leitura", "emissao")
) -> dict:
    from app.certificates import service as certificados

    criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": slug})
    assert criado.status_code == 201, criado.text
    corpo = criado.json()
    rotacao = await cliente.post(
        "/v1/me/rotacionar-chave",
        json={"escopos": list(escopos)},
        headers={"X-API-Key": corpo["api_key"]},
    )
    assert rotacao.status_code == 200, rotacao.text
    pfx = gerar_pfx()
    await certificados.registrar(
        sessao_db, UUID(corpo["id"]), apelido="a1", pfx=pfx, senha=SENHA.decode()
    )
    await sessao_db.commit()
    return {
        "cabecalho": {"X-API-Key": rotacao.json()["api_key"]},
        "tenant_id": UUID(corpo["id"]),
        "cert_der": certificado_der(pfx, SENHA.decode()),
    }


@pytest.fixture(autouse=True)
async def _endpoints(sessao_db):
    sessao_db.add_all(endpoints())
    await sessao_db.commit()


@pytest.fixture
async def emissor(cliente, sessao_db):
    return await _tenant(cliente, sessao_db, "nf3e-a")


@pytest.fixture
def autorizador(app_teste):
    falso = AutorizadorFalso(
        recepcao=lambda chave: ret_nf3e(chave),
        consulta=lambda chave: ret_cons_sit(chave),
        evento=lambda chave: ret_evento(chave),
    )
    app_teste.dependency_overrides[nfe_emissao.obter_transporte] = lambda: falso
    return falso


async def _documentos():
    from app.db.models.invoice import FiscalDocument
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(FiscalDocument).order_by(FiscalDocument.numero))).all()


async def _emitir(cliente, emissor, **extra):
    return await cliente.post(
        "/v1/nf3e/emitir", json=pedido(**extra), headers=com_chave(emissor["cabecalho"])
    )


def _outra(chave: str) -> str:
    """Outra chave no mesmo padrão (muda só a última posição)."""
    return chave[:-1] + ("1" if chave[-1] != "1" else "2")


def _protocolo_de(alvo: str, retorno: bytes, chave: str) -> bytes:
    """Retorno com o protocolo de outra nota: outra chave ou outro ambiente (`tpAmb` 1)."""
    if alvo == "outra_chave":
        return retorno.replace(
            f"<chNF3e>{chave}</chNF3e>".encode(), f"<chNF3e>{_outra(chave)}</chNF3e>".encode()
        )
    return retorno.replace(b"<infProt><tpAmb>2", b"<infProt><tpAmb>1")


def test_rotas_da_nf3e_nao_sao_capturadas_por_outra(app_teste) -> None:
    """Para cada caminho e método de `/v1/nf3e`, o primeiro roteador do app que casa é o da própria NF3e."""
    from app.api.v1 import nf3e as nf3e_v1
    from starlette.routing import Match

    chave = "43261211222333000181660010000000011123456710"
    rotas = nf3e_v1.router.routes
    assert len(rotas) == 6
    for rota in rotas:
        for metodo in rota.methods:
            escopo = {
                "type": "http",
                "path": "/v1" + rota.path.replace("{chave}", chave),
                "root_path": "",
                "method": metodo,
            }
            primeira = next(r for r in app_teste.routes if r.matches(escopo)[0] == Match.FULL)
            assert getattr(primeira, "original_router", None) is nf3e_v1.router, (metodo, rota.path)


class TestEmissao:
    async def test_autorizada_grava_nf3eproc_validado_e_assinado(
        self, cliente, emissor, autorizador
    ) -> None:
        resposta = await _emitir(cliente, emissor)

        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert corpo["situacao"] == "autorizado" and corpo["autorizado"] is True
        assert corpo["protocolo"] == PROTOCOLO and corpo["cstat"] == "100"
        assert (
            corpo["numero"] == "1" and corpo["serie"] == "1" and corpo["ambiente"] == "homologacao"
        )
        chave = corpo["chave"]
        assert chave_valida(chave) and chave[:2] == "43" and chave[20:22] == "66"
        assert (
            chave[6:20] == "11222333000181"
            and chave[22:25] == "001"
            and chave[25:34] == "000000001"
        )

        (documento,) = await _documentos()
        validar(documento.xml_assinado.encode())
        validar_no_schema(
            ler_xml(documento.xml_autorizado.encode()), SCHEMA_PROC, rotulo="nf3eProc"
        )
        # Assinatura conferida sem signxml (C14N + RSA-SHA1 com a chave pública do A1 de TESTE do tenant).
        alvo = verificar_assinatura(documento.xml_assinado.encode(), emissor["cert_der"])
        assert alvo.get("Id") == f"NF3e{chave}"
        with pytest.raises(AssinaturaInvalida):
            verificar_assinatura(
                adulterar_um_byte(documento.xml_assinado.encode(), b"<xNome>"), emissor["cert_der"]
            )
        raiz = ler_xml(documento.xml_assinado.encode())
        referencia = raiz.find(f".//{{{NS_DSIG}}}Reference")
        assert referencia is not None and referencia.get("URI") == f"#NF3e{chave}"
        assert raiz.findtext(f".//{{{NS}}}ide/{{{NS}}}tpAmb") == "2"
        assert raiz.findtext(f".//{{{NS}}}total/{{{NS}}}vNF") == "120.00"
        assert raiz.findtext(f".//{{{NS}}}total/{{{NS}}}vTotDFe") == "120.00"
        qrcode = raiz.findtext(f".//{{{NS}}}qrCodNF3e")
        assert qrcode == f"https://dfe-portal.svrs.rs.gov.br/nf3e/qrCode?chNF3e={chave}&tpAmb=2"

        # O envio foi o compactado do NF3eRecepcaoSinc, com a NF3e assinada que ficou gravada.
        (servico, envio), *_ = autorizador.chamadas
        assert servico == "recepcao"
        dados = next(
            e for e in etree.fromstring(envio).iter() if etree.QName(e).localname == "nf3eDadosMsg"
        )
        assert gzip.decompress(base64.b64decode(dados.text)) == documento.xml_assinado.encode()

    async def test_rejeitada_grava_o_motivo_sem_prova(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", motivo="Rejeicao: Data de Emissao muito atrasada", com_protocolo=False
        )
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["situacao"], corpo["cstat"], corpo["autorizado"]) == (
            "nao_autorizado",
            "228",
            False,
        )
        (documento,) = await _documentos()
        assert documento.xml_autorizado is None and documento.protocolo is None

    async def test_autorizacao_sem_protocolo_fica_sem_confirmacao(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave, protocolo=None)
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["situacao"], corpo["cstat"], corpo["autorizado"]) == (
            "sem_confirmacao",
            None,
            False,
        )
        assert "sem protocolo" in corpo["motivo"]

    async def test_queda_depois_do_envio_grava_sem_confirmacao(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("sem resposta")
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["codigo"] == "AUTORIZADOR_INACESSIVEL"
        (documento,) = await _documentos()
        assert documento.codigo_status == "SEM_CONF" and documento.xml_assinado
        assert f"/v1/nf3e/{documento.chave}/consultar" in resposta.json()["proxima_acao"]
        assert resposta.json()["chave"] == documento.chave

    async def test_resposta_fora_do_leiaute_e_incerta(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(chave).replace(
            b"<cUF>43</cUF>", b"<cUF>99</cUF>"
        )
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        (documento,) = await _documentos()
        assert documento.codigo_status == "SEM_CONF"

    async def test_proc_fora_do_leiaute_nao_vira_autorizado(
        self, cliente, emissor, autorizador
    ) -> None:
        # O retNF3e passa no XSD (nProt com 15 posições não: o TProt pede 16) — o protocolo é recusado.
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, protocolo="143260000000001"
        )
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        (documento,) = await _documentos()
        assert documento.xml_autorizado is None

    @pytest.mark.parametrize("alvo", ["outra_chave", "outro_ambiente"])
    async def test_protocolo_de_outra_nota_nao_vira_autorizada(
        self, cliente, emissor, autorizador, alvo
    ) -> None:
        """O XSD não liga o `protNF3e` à nota: a chave e o `tpAmb` do protocolo são conferidos antes do proc."""
        autorizador.respostas["recepcao"] = lambda chave: _protocolo_de(
            alvo, ret_nf3e(chave), chave
        )
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        assert "protocolo de outra NF3e" in resposta.json()["detail"]
        (documento,) = await _documentos()
        assert (documento.codigo_status, documento.protocolo, documento.xml_autorizado) == (
            "SEM_CONF",
            None,
            None,
        )

    @pytest.mark.parametrize(
        ("icms", "campo"),
        [
            ({"CST": "40", "vBC_cents": 12000, "pICMS_ppm": 170000, "vICMS_cents": 2040}, "vICMS"),
            ({"CST": "41", "vFCP_cents": 0, "pFCP_ppm": 0, "vBC_cents": 0}, "vFCP"),
            (
                {
                    "CST": "00",
                    "vBC_cents": 12000,
                    "pICMS_ppm": 170000,
                    "vICMS_cents": 2040,
                    "vICMSDeson_cents": 10,
                },
                "vICMSDeson",
            ),
        ],
    )
    async def test_icms_com_campo_que_o_grupo_do_cst_nao_tem_e_recusado(
        self, cliente, emissor, autorizador, icms, campo
    ) -> None:
        resposta = await _emitir(cliente, emissor, itens=[{**pedido()["itens"][0], "ICMS": icms}])
        assert resposta.status_code == 422, resposta.text
        assert campo in resposta.text and f"CST {icms['CST']}" in resposta.text
        assert await _documentos() == [] and autorizador.chamadas == []

    async def test_icms40_so_com_os_campos_do_grupo_e_aceito(
        self, cliente, emissor, autorizador
    ) -> None:
        icms = {"CST": "40", "vICMSDeson_cents": 0, "cBenef": "RS123456"}
        dados = pedido()
        dados["itens"][0]["ICMS"] = icms
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 201, resposta.text

    async def test_consulta_com_soap_fault_e_502(self, cliente, emissor, autorizador) -> None:
        """SOAP Fault na consulta da v1: ela só lê; 502 e repetir é seguro (antes, 500)."""
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = ErroSefazDefinitivo("soap:Receiver")
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert (resposta.status_code, resposta.json()["codigo"]) == (502, "AUTORIZADOR_RECUSOU")

    async def test_fault_soap_fica_sem_confirmacao(self, cliente, emissor, autorizador) -> None:
        """O SOAP Fault não prova que a NF3e não foi recebida: sem confirmação, e a consulta da chave decide."""
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        (documento,) = await _documentos()
        assert documento.codigo_status == "SEM_CONF"
        situacao = await cliente.get(f"/v1/nf3e/{documento.chave}", headers=emissor["cabecalho"])
        assert situacao.json()["situacao"] == "sem_confirmacao"

    async def test_circuito_aberto_nao_grava_nem_consome_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.core.resiliencia import chave_sefaz

        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-autorizacao", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 504, resposta.text
        assert resposta.json()["pode_ter_sido_processada"] is False
        assert await _documentos() == [] and autorizador.chamadas == []
        registro_padrao.resetar()
        seguinte = await _emitir(cliente, emissor)
        assert seguinte.json()["numero"] == "1"

    async def test_sem_endpoint_e_501_antes_de_chamar(self, cliente, emissor, autorizador) -> None:
        dados = pedido()
        dados["emit"]["enderEmit"]["UF"] = "MT"
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 501, resposta.text
        assert resposta.json()["codigo"] == "TRANSMISSAO_NAO_DISPONIVEL"
        assert autorizador.chamadas == []

    async def test_uf_sem_qrcode_publicado_e_regra_de_leiaute(
        self, cliente, emissor, autorizador, sessao_db
    ) -> None:
        sessao_db.add_all(endpoints(uf="PR"))
        await sessao_db.commit()
        dados = pedido()
        dados["emit"]["enderEmit"]["UF"] = "PR"
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert "QR Code" in resposta.json()["detail"]
        assert await _documentos() == []

    async def test_conferencia_recusa_e_devolve_o_numero(
        self, cliente, emissor, autorizador
    ) -> None:
        recusada = await _emitir(cliente, emissor, vNF_cents=12001)
        assert recusada.status_code == 422, recusada.text
        assert recusada.json()["codigo"] == "TOTAL_DIVERGENTE"
        assert recusada.json()["detalhes"][0]["diferenca"] == 1
        seguinte = await _emitir(cliente, emissor)
        assert seguinte.json()["numero"] == "1"

    async def test_certificado_de_outro_cnpj_base_e_recusado(
        self, cliente, emissor, autorizador
    ) -> None:
        dados = pedido()
        dados["emit"]["CNPJ"] = "11444777000161"
        resposta = await cliente.post(
            "/v1/nf3e/emitir", json=dados, headers=com_chave(emissor["cabecalho"])
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_CNPJ_BASE_DIVERGENTE"

    async def test_sem_certificado_e_422(self, cliente, autorizador) -> None:
        criado = await cliente.post("/v1/tenants", json={"slug": "nf3e-sem", "nome": "sem"})
        rotacao = await cliente.post(
            "/v1/me/rotacionar-chave",
            json={"escopos": ["leitura", "emissao"]},
            headers={"X-API-Key": criado.json()["api_key"]},
        )
        resposta = await cliente.post(
            "/v1/nf3e/emitir",
            json=pedido(),
            headers=com_chave({"X-API-Key": rotacao.json()["api_key"]}),
        )
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_chave_sem_escopo_declarado_nao_transmite(self, cliente, autorizador) -> None:
        criado = await cliente.post("/v1/tenants", json={"slug": "nf3e-legado", "nome": "legado"})
        resposta = await cliente.post(
            "/v1/nf3e/emitir",
            json=pedido(),
            headers=com_chave({"X-API-Key": criado.json()["api_key"]}),
        )
        assert resposta.status_code == 403
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


class TestNumeracao:
    async def test_concorrente_sem_duplicidade(self, cliente, emissor, autorizador) -> None:
        respostas = await asyncio.gather(*(_emitir(cliente, emissor) for _ in range(5)))
        assert all(r.status_code == 201 for r in respostas), [r.text for r in respostas]
        assert sorted(int(r.json()["numero"]) for r in respostas) == [1, 2, 3, 4, 5]

    async def test_por_cnpj_serie_e_ambiente(self, cliente, sessao_db, autorizador) -> None:
        from app.db.models.tenant import Tenant

        emissor = await _tenant(
            cliente, sessao_db, "nf3e-num", escopos=("leitura", "emissao", "producao")
        )
        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == emissor["tenant_id"])
            .values(producao_modelos=["nf3e"])
        )
        sessao_db.add_all(endpoints(ambiente="1"))
        await sessao_db.commit()
        # Rejeitadas: o número é consumido do mesmo jeito, e o protocolo (do ambiente 2) não entra em jogo.
        autorizador.respostas["recepcao"] = lambda chave: ret_nf3e(
            chave, "228", com_protocolo=False
        )
        numeros = [
            (await _emitir(cliente, emissor, **extra)).json()["numero"]
            for extra in ({}, {}, {"serie": 2}, {"ambiente": "producao"}, {})
        ]
        assert numeros == ["1", "2", "1", "1", "3"]

    async def test_outro_tenant_tem_sequencia_propria(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        outro = await _tenant(cliente, sessao_db, "nf3e-b")
        assert (await _emitir(cliente, emissor)).json()["numero"] == "1"
        assert (await _emitir(cliente, outro)).json()["numero"] == "1"

    async def _contador(self, sessao_db, emissor, proximo: int | None = None) -> int:
        from app.db.models.numeracao import NumeracaoIdentidade
        from app.db.session import obter_sessionmaker

        if proximo is not None:
            sessao_db.add(
                NumeracaoIdentidade(
                    tenant_id=emissor["tenant_id"],
                    cnpj_emitente="11222333000181",
                    modelo=66,
                    serie=1,
                    ambiente="2",
                    proximo_numero=proximo,
                )
            )
            await sessao_db.commit()
        async with obter_sessionmaker()() as sessao:
            return await sessao.scalar(select(NumeracaoIdentidade.proximo_numero))

    async def test_serie_esgotada_e_recusada_antes_de_gravar(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        from app.dfe_servicos.numeracao import NUMERO_MAXIMO

        await self._contador(sessao_db, emissor, NUMERO_MAXIMO + 1)
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"
        assert "use outra série" in resposta.json()["detail"]
        assert await _documentos() == [] and autorizador.chamadas == []
        assert await self._contador(sessao_db, emissor) == NUMERO_MAXIMO + 1

    async def test_ultimo_numero_do_leiaute_ainda_sai(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        from app.dfe_servicos.numeracao import NUMERO_MAXIMO

        await self._contador(sessao_db, emissor, NUMERO_MAXIMO)
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["numero"] == str(NUMERO_MAXIMO)

    async def test_tp_amb_fora_do_leiaute_e_erro_de_dominio(self, sessao_db, emissor) -> None:
        from app.dfe_servicos import numeracao

        with pytest.raises(ValueError, match="tpAmb"):
            await numeracao.reservar(
                sessao_db,
                emissor["tenant_id"],
                modelo="66",
                cnpj="11222333000181",
                serie=1,
                ambiente="3",
            )


class TestProducao:
    async def test_desligada_por_padrao(self, cliente, emissor, autorizador) -> None:
        resposta = await _emitir(cliente, emissor, ambiente="producao")
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "AMBIENTE_PRODUCAO_NAO_HABILITADO"
        assert autorizador.chamadas == []

    async def test_habilitada_sem_escopo_producao(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        from app.db.models.tenant import Tenant

        await sessao_db.execute(
            update(Tenant)
            .where(Tenant.id == emissor["tenant_id"])
            .values(producao_modelos=["nf3e"])
        )
        await sessao_db.commit()
        resposta = await _emitir(cliente, emissor, ambiente="producao")
        assert resposta.status_code == 403, resposta.text
        assert resposta.json()["codigo"] == "ESCOPO_INSUFICIENTE"


async def _autorizada(cliente, emissor) -> str:
    resposta = await _emitir(cliente, emissor)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["chave"]


class TestLeitura:
    async def test_situacao_xml_e_pdf(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        situacao = await cliente.get(f"/v1/nf3e/{chave}", headers=emissor["cabecalho"])
        assert situacao.status_code == 200 and situacao.json()["situacao"] == "autorizado"
        xml = await cliente.get(f"/v1/nf3e/{chave}/xml", headers=emissor["cabecalho"])
        assert xml.headers["content-type"].startswith("application/xml")
        assert etree.QName(ler_xml(xml.content)).localname == "nf3eProc"
        pdf = await cliente.get(f"/v1/nf3e/{chave}/pdf", headers=emissor["cabecalho"])
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

    async def test_outro_tenant_nao_le(self, cliente, sessao_db, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        outro = await _tenant(cliente, sessao_db, "nf3e-intruso")
        for rota in ("", "/xml", "/pdf"):
            resposta = await cliente.get(f"/v1/nf3e/{chave}{rota}", headers=outro["cabecalho"])
            assert resposta.status_code == 404, rota
            assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_pdf_de_xml_que_nao_e_nf3e_e_recusado(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        from app.db.models.invoice import FiscalDocument

        chave = await _autorizada(cliente, emissor)
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(xml_autorizado="<outro/>")
        )
        await sessao_db.commit()
        resposta = await cliente.get(f"/v1/nf3e/{chave}/pdf", headers=emissor["cabecalho"])
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"

    async def test_pdf_com_dado_ausente_e_erro_do_catalogo(
        self, cliente, sessao_db, emissor, autorizador
    ) -> None:
        """XML guardado sem um dado que o DANF3E imprime (aqui o vNF): 409 do catálogo, nunca 500."""
        from app.db.models.invoice import FiscalDocument

        chave = await _autorizada(cliente, emissor)
        (documento,) = await _documentos()
        await sessao_db.execute(
            update(FiscalDocument)
            .where(FiscalDocument.chave == chave)
            .values(xml_autorizado=documento.xml_autorizado.replace("<vNF>120.00</vNF>", "", 1))
        )
        await sessao_db.commit()
        resposta = await cliente.get(f"/v1/nf3e/{chave}/pdf", headers=emissor["cabecalho"])
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "REPRESENTACAO_BLOQUEADA"
        assert "vNF" in resposta.json()["detail"]


class TestConsulta:
    async def test_sem_confirmacao_reconciliada_vira_autorizada(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["situacao"] == "autorizado"
        (documento,) = await _documentos()
        validar_no_schema(
            ler_xml(documento.xml_autorizado.encode()), SCHEMA_PROC, rotulo="nf3eProc"
        )
        (_, consulta) = autorizador.chamadas[-1]
        assert b"<xServ>CONSULTAR</xServ>" in consulta

    async def test_nao_consta_fica_nao_autorizada(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        autorizador.respostas["consulta"] = lambda chave: ret_cons_sit(
            chave, "217", motivo="Rejeicao: NF3e nao consta", com_protocolo=False
        )
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.json()["situacao"] == "nao_autorizado"
        assert resposta.json()["cstat"] == "217"

    async def test_autorizada_nao_e_trocada(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        (antes,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "217", com_protocolo=False)
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.json()["situacao"] == "autorizado"
        (depois,) = await _documentos()
        assert depois.xml_autorizado == antes.xml_autorizado

    @pytest.mark.parametrize("alvo", ["outra_chave", "outro_ambiente", "involucro_vazio"])
    async def test_resposta_invalida_nao_grava_e_nao_e_incerta(
        self, cliente, emissor, autorizador, alvo
    ) -> None:
        """Protocolo de outra chave ou de outro ambiente, ou `procEventoNF3e` vazio (o XSD pede um elemento):
        nada é gravado, e a consulta (leitura) pode ser repetida — não é "pode ter sido processada"."""
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        if alvo == "involucro_vazio":
            vazio = '<procEventoNF3e versao="1.00"></procEventoNF3e>'
            autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, eventos=vazio)
        else:
            autorizador.respostas["consulta"] = lambda c: _protocolo_de(alvo, ret_cons_sit(c), c)
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 504, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "AUTORIZADOR_INACESSIVEL" and "nada gravado" in corpo["detail"]
        # A nota segue sem confirmação: pode estar no autorizador (revisão fault4, R2).
        assert corpo["pode_ter_sido_processada"] is True
        (documento,) = await _documentos()
        assert (documento.xml_autorizado, documento.codigo_status) == (None, "SEM_CONF")

    async def test_queda_na_consulta_e_504(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["consulta"] = ConnectionError("caiu")
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.status_code == 504


async def _eventos():
    from app.db.models.invoice import NfeEvento
    from app.db.session import obter_sessionmaker

    async with obter_sessionmaker()() as sessao:
        return (await sessao.scalars(select(NfeEvento))).all()


def _proc_evento(evento_xml: str, chave: str) -> str:
    """`procEventoNF3e` como o `retConsSitNF3e` o declara: invólucro com um `xs:any`, aqui o `TProcEvento`."""
    evento = evento_xml.split("?>", 1)[-1]
    retorno = ret_evento(chave, soap=False).decode()
    proc = f'<procEventoNF3e versao="1.00">{evento}{retorno}</procEventoNF3e>'
    return f'<procEventoNF3e versao="1.00">{proc}</procEventoNF3e>'


class TestCancelamento:
    async def _cancelar(self, cliente, emissor, chave, justificativa=JUSTIFICATIVA):
        return await cliente.post(
            f"/v1/nf3e/{chave}/cancelar",
            json={"justificativa": justificativa},
            headers=emissor["cabecalho"],
        )

    async def test_registrado_grava_proc_validado_e_cancela(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.nf3e import SCHEMA_EVENTO, SCHEMA_PROC_EVENTO

        chave = await _autorizada(cliente, emissor)
        resposta = await self._cancelar(cliente, emissor, chave)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["situacao"] == "cancelado" and corpo["cancelado_em"]
        assert (corpo["cstat"], corpo["motivo"]) == (
            "100",
            "Evento registrado e vinculado a NF3e",
        )
        (evento,) = corpo["eventos"]
        assert evento == {
            "tipo_evento": "110111",
            "sequencia": 1,
            "cstat": "135",
            "motivo": "Evento registrado e vinculado a NF3e",
            "protocolo": "1432600000000099",
            "registrado": True,
        }
        (gravado,) = await _eventos()
        validar_no_schema(ler_xml(gravado.proc_evento.encode()), SCHEMA_PROC_EVENTO, rotulo="proc")
        enviado = ler_xml(gravado.xml_evento.encode())
        validar_no_schema(enviado, SCHEMA_EVENTO, rotulo="eventoNF3e")
        assert verificar_assinatura(gravado.xml_evento.encode(), emissor["cert_der"]).get("Id") == (
            f"ID110111{chave}01"
        )
        inf = enviado.find(f"{{{NS}}}infEvento")
        assert inf.get("Id") == f"ID110111{chave}01"
        assert inf.findtext(f".//{{{NS}}}nProt") == PROTOCOLO
        assert inf.findtext(f".//{{{NS}}}xJust") == JUSTIFICATIVA
        assert inf.findtext(f"{{{NS}}}CNPJ") == "11222333000181"
        # Fonte única de fuso (Brasília), nunca o fuso do processo.
        assert inf.findtext(f"{{{NS}}}dhEvento").endswith("-03:00")

        repetido = await self._cancelar(cliente, emissor, chave)
        assert repetido.status_code == 200
        assert autorizador.servicos().count("evento") == 1, "registrado não retransmite"

    async def test_duplicidade_fica_sem_prova_ate_a_consulta(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(
            c, "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None
        )
        resposta = await self._cancelar(cliente, emissor, chave)
        assert resposta.json()["situacao"] == "autorizado"
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.proc_evento) == ("631", None)

        proc = _proc_evento(gravado.xml_evento, chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=proc)
        consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert consultada.status_code == 200, consultada.text
        assert consultada.json()["situacao"] == "cancelado"
        assert consultada.json()["cstat"] == "100"
        (gravado,) = await _eventos()
        assert gravado.cstat == "135" and gravado.proc_evento is not None

    @pytest.mark.parametrize(
        ("variante", "situacao"),
        [
            ("proc", "cancelado"),
            ("comentario", "cancelado"),
            # 101 sem o evento com prova: a autoridade diz que a nota não está viva, então não é autorizada.
            ("outro_tipo", "sem_confirmacao"),
            ("recusado", "sem_confirmacao"),
        ],
    )
    async def test_consulta_traz_cancelamento_feito_fora_daqui(
        self, cliente, emissor, autorizador, variante, situacao
    ) -> None:
        """NF3e sem confirmação já autorizada **e** cancelada: a consulta grava as duas provas. Evento de outro
        tipo, evento rejeitado e conteúdo que não é `TProcEvento` não viram cancelamento."""
        from datetime import datetime

        from app.certificates.cofre import CertificadoA1
        from app.nf3e import evento as evento_nf3e

        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        assinado = evento_nf3e.montar_cancelamento(
            chave=documento.chave,
            tp_amb="2",
            protocolo=PROTOCOLO,
            justificativa=JUSTIFICATIVA,
            dh_evento=datetime.now().astimezone(),
            certificado=CertificadoA1.de_pfx(gerar_pfx(), SENHA),
        )
        proc = _proc_evento(assinado.decode(), documento.chave)
        eventos = {
            "proc": '<procEventoNF3e versao="1.00"><qualquer/></procEventoNF3e>' + proc,
            # O `TProcEvento` é achado pelo nome, não pela posição: comentário antes dele não o esconde.
            "comentario": proc.replace(
                '<procEventoNF3e versao="1.00">', '<procEventoNF3e versao="1.00"><!-- x -->', 1
            ),
            "outro_tipo": proc.replace(
                "<tpEvento>110111</tpEvento>", "<tpEvento>110300</tpEvento>", 1
            ),
            "recusado": proc.replace("<cStat>135</cStat>", "<cStat>220</cStat>"),
        }[variante]
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=eventos)
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["situacao"] == situacao
        assert resposta.json()["autorizado"] is True

    async def test_rejeitado_permite_nova_tentativa(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(
            c, "220", motivo="Rejeicao: prazo de cancelamento", protocolo=None
        )
        primeira = await self._cancelar(cliente, emissor, chave)
        assert primeira.json()["eventos"][0]["cstat"] == "220"
        assert primeira.json()["situacao"] == "autorizado"
        autorizador.respostas["evento"] = lambda c: ret_evento(c)
        segunda = await self._cancelar(cliente, emissor, chave)
        assert segunda.json()["situacao"] == "cancelado"
        assert len(await _eventos()) == 1

    async def test_recusa_da_repeticao_nao_encerra_e_a_consulta_prova_a_primeira(
        self, cliente, emissor, autorizador
    ) -> None:
        """Sem resposta (registrado lá); a repetição recebe 108, que não diz se o primeiro foi registrado: 504 com
        `desfecho_pendente`, e a linha guarda o XML do primeiro. A seguinte ouve 631, e a consulta prova o primeiro."""
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504
        (primeiro,) = await _eventos()
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "108", protocolo=None)
        duvida = await self._cancelar(cliente, emissor, chave)
        assert duvida.status_code == 504, duvida.text
        assert (duvida.json()["desfecho_pendente"], duvida.json()["cstat"]) == (True, "108")
        (linha,) = await _eventos()
        assert (linha.cstat, linha.xml_evento) == (None, primeiro.xml_evento)
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "631", protocolo=None)
        await self._cancelar(cliente, emissor, chave)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            chave, eventos=_proc_evento(primeiro.xml_evento, chave)
        )
        consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert consultada.json()["situacao"] == "cancelado", consultada.text
        assert len(await _eventos()) == 1

    async def test_v1_a_consulta_solta_o_cancelamento_que_nao_chegou(
        self, cliente, emissor, autorizador
    ) -> None:
        """O cancelamento caiu e não chegou; a repetição só recebe recusa. A consulta que mostra a NF3e autorizada e
        sem o evento, fora da janela, solta a tentativa, e o pedido seguinte sai de novo."""
        from datetime import UTC, datetime, timedelta

        from app.db.models.invoice import NfeEvento
        from app.db.session import obter_sessionmaker
        from sqlalchemy import update

        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("não chegou")
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "290", protocolo=None)
        assert (await self._cancelar(cliente, emissor, chave)).json()["desfecho_pendente"] is True
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(chave)
        consultar = f"/v1/nf3e/{chave}/consultar"
        assert (await cliente.post(consultar, headers=emissor["cabecalho"])).status_code == 200
        assert len(await _eventos()) == 1, "dentro da janela, fica"
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeEvento).values(
                    created_at=datetime.now(UTC) - timedelta(days=1),
                    ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
                )
            )
            await sessao.commit()
        assert (await cliente.post(consultar, headers=emissor["cabecalho"])).status_code == 200
        assert await _eventos() == []
        autorizador.respostas["evento"] = lambda c: ret_evento(c)
        assert (await self._cancelar(cliente, emissor, chave)).json()["situacao"] == "cancelado"

    async def test_631_conta_como_duvida_e_a_recusa_seguinte_nao_encerra(
        self, cliente, emissor, autorizador
    ) -> None:
        """O 631 diz que um cancelamento já está lá, sem a prova: a recusa da repetição não o desmente (504 com
        `desfecho_pendente`), e a linha guarda o XML do primeiro."""
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "631", protocolo=None)
        await self._cancelar(cliente, emissor, chave)
        (primeiro,) = await _eventos()
        assert primeiro.cstat == "631"
        autorizador.respostas["evento"] = lambda c: ret_evento(c, "108", protocolo=None)
        duvida = await self._cancelar(cliente, emissor, chave)
        assert duvida.status_code == 504 and duvida.json()["desfecho_pendente"] is True, duvida.text
        (linha,) = await _eventos()
        assert linha.xml_evento == primeiro.xml_evento

    async def test_a_consulta_que_solta_a_intencao_tem_a_trava_do_evento(
        self, cliente, emissor, autorizador, monkeypatch
    ) -> None:
        """A consulta da v1 que apaga a intenção ausente segura a trava do evento, a mesma de quem cancela: o cancelamento
        que relê a linha não a vê sumir no meio (antes, `IntegrityError` cru). A trava é conferida de outra conexão."""
        from datetime import UTC, datetime, timedelta

        from app.api.v2 import documentos
        from app.core.idempotencia import identificador
        from app.db.models.invoice import NfeEvento
        from app.db.session import obter_sessionmaker
        from sqlalchemy import text, update

        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("não chegou")
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504
        async with obter_sessionmaker()() as sessao:
            await sessao.execute(
                update(NfeEvento).values(
                    created_at=datetime.now(UTC) - timedelta(days=1),
                    ultimo_envio_em=datetime.now(UTC) - timedelta(days=1),
                )
            )
            await sessao.commit()
        livre: list[bool] = []
        original = documentos.descartar_ausentes_da_consulta

        async def conferido(*args, **kwargs):
            async with obter_sessionmaker()() as outra:
                obtida = await outra.scalar(
                    text("select pg_try_advisory_xact_lock(:chave)"),
                    {"chave": identificador(emissor["tenant_id"], f"evento:nf3e:{chave}:110111")},
                )
                await outra.rollback()
            livre.append(bool(obtida))
            return await original(*args, **kwargs)

        monkeypatch.setattr(documentos, "descartar_ausentes_da_consulta", conferido)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(chave)
        assert (
            await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        ).status_code == 200
        assert livre == [False]
        assert await _eventos() == []

    async def test_queda_deixa_pendente_e_repete(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = TimeoutError("caiu")
        resposta = await self._cancelar(cliente, emissor, chave)
        assert resposta.status_code == 504, resposta.text
        (gravado,) = await _eventos()
        assert gravado.cstat is None and gravado.xml_evento
        autorizador.respostas["evento"] = lambda c: ret_evento(c)
        assert (await self._cancelar(cliente, emissor, chave)).json()["situacao"] == "cancelado"

    async def test_retorno_fora_do_leiaute_e_504(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["evento"] = lambda c: ret_evento(c).replace(
            b"<cOrgao>43</cOrgao>", b"<cOrgao>99</cOrgao>"
        )
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504

    async def test_protocolo_do_evento_fora_do_leiaute_e_504(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        # retEventoNF3e sem assinatura e com nProt válido, mas o evento gravado é alterado: o proc sai inválido.
        autorizador.respostas["evento"] = lambda c: ret_evento(c).replace(
            b"<xEvento>Evento da NF3e</xEvento>", b"<xEvento>Can</xEvento>"
        )
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504

    async def test_consulta_que_lista_o_cancelamento_ja_gravado_nao_o_troca(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        await self._cancelar(cliente, emissor, chave)
        (antes,) = await _eventos()
        proc = _proc_evento(antes.xml_evento, chave).replace(
            "Evento registrado e vinculado a NF3e", "Outro texto do autorizador"
        )
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c, "101", eventos=proc)
        consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert consultada.json()["situacao"] == "cancelado"
        (depois,) = await _eventos()
        assert (depois.proc_evento, depois.motivo) == (antes.proc_evento, antes.motivo)

    async def test_sem_autorizacao_nao_cancela(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        resposta = await self._cancelar(cliente, emissor, documento.chave)
        assert resposta.status_code == 409
        assert resposta.json()["codigo"] == "EVENTO_NAO_PERMITIDO_NO_ESTADO"

    async def test_substituicao_nao_pode_ser_cancelada(self, cliente, emissor, autorizador) -> None:
        anterior = await _autorizada(cliente, emissor)
        substituta = await _emitir(
            cliente, emissor, finNF3e="2", gSub={"chNF3e": anterior, "motSub": "01"}
        )
        assert substituta.status_code == 201, substituta.text
        resposta = await self._cancelar(cliente, emissor, substituta.json()["chave"])
        assert resposta.status_code == 409
        assert "L08 (505)" in resposta.json()["detail"]
        assert autorizador.servicos().count("evento") == 0

    async def test_justificativa_fora_do_leiaute_nao_grava_nem_envia(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        resposta = await self._cancelar(cliente, emissor, chave, JUSTIFICATIVA + " ")
        assert resposta.status_code == 422, resposta.text
        assert resposta.json()["codigo"] == "REGRA_LEIAUTE"
        assert await _eventos() == [] and autorizador.servicos().count("evento") == 0

    async def test_circuito_aberto_nao_envia(self, cliente, emissor, autorizador) -> None:
        from app.core.resiliencia import chave_sefaz

        chave = await _autorizada(cliente, emissor)
        circuito = registro_padrao.obter(
            chave_sefaz("RS", "nf3e-evento", ambiente="2", modelo="66")
        )
        for _ in range(10):
            circuito.registrar_falha()
        resposta = await self._cancelar(cliente, emissor, chave)
        assert resposta.status_code == 504
        assert resposta.json()["pode_ter_sido_processada"] is False
        assert autorizador.servicos().count("evento") == 0

    async def test_circuito_aberto_nao_apaga_a_linha_que_outra_tentativa_tomou(
        self, cliente, emissor, autorizador, monkeypatch
    ) -> None:
        """A linha nasceu nesta tentativa, mas, no meio da rede, a reserva venceu e outra tentativa a tomou, enviou e ficou
        sem resposta. O circuito aberto desta não a apaga: só a linha que ainda é desta tentativa sai (`transmitir`).
        Antes, o bloco próprio da NF3e apagava a linha de qualquer reserva solta."""
        from app.core.circuit import CircuitoAberto
        from app.db.models.invoice import NfeEvento
        from app.db.session import obter_sessionmaker
        from app.nf3e import servico as servico_nf3e
        from sqlalchemy import update

        chave = await _autorizada(cliente, emissor)

        async def aberto(*args, **kwargs):
            async with obter_sessionmaker()() as outra:
                await outra.execute(update(NfeEvento).values(reservado_ate=None))
                await outra.commit()
            raise CircuitoAberto(30)

        monkeypatch.setattr(servico_nf3e, "executar", aberto)
        assert (await self._cancelar(cliente, emissor, chave)).status_code == 504
        (linha,) = await _eventos()
        assert linha.cstat is None and linha.xml_evento

    async def test_justificativa_curta_e_422(self, cliente, emissor, autorizador) -> None:
        chave = await _autorizada(cliente, emissor)
        assert (await self._cancelar(cliente, emissor, chave, "curta")).status_code == 422

    async def test_pedidos_simultaneos_transmitem_uma_vez(
        self, cliente, emissor, autorizador
    ) -> None:
        """A reserva gravada antes da rede faz o segundo pedido responder 409 em vez de transmitir."""
        chave = await _autorizada(cliente, emissor)
        enviar = autorizador.enviar

        async def lento(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            if b"NF3eRecepcaoEvento" in corpo:
                await asyncio.sleep(0.3)
            return await enviar(url=url, corpo=corpo, timeout_s=timeout_s)

        autorizador.enviar = lento
        respostas = await asyncio.gather(
            *(self._cancelar(cliente, emissor, chave) for _ in range(3))
        )
        assert {r.status_code for r in respostas} <= {200, 409}, [r.text for r in respostas]
        assert any(r.status_code == 200 and r.json()["situacao"] == "cancelado" for r in respostas)
        assert autorizador.servicos().count("evento") == 1
        assert [(e.sequencia, e.cstat) for e in await _eventos()] == [(1, "135")]

    async def test_trava_ocupada_nao_grava_intencao_nem_transmite(
        self, cliente, emissor, autorizador, monkeypatch
    ) -> None:
        """Outro pedido de cancelamento da mesma NF3e segura a trava (grava a intenção dele): este não grava a
        própria intenção nem transmite; responde 409 quando o prazo da trava passa."""
        from app.core import idempotencia
        from app.db.session import obter_sessionmaker
        from sqlalchemy import text

        chave = await _autorizada(cliente, emissor)
        monkeypatch.setattr(idempotencia, "ESPERA_MAXIMA_S", 0.5)
        alvo = idempotencia.identificador(emissor["tenant_id"], f"evento:nf3e:{chave}:110111")
        async with obter_sessionmaker()() as outro_pedido:
            await outro_pedido.execute(text("select pg_advisory_xact_lock(:alvo)"), {"alvo": alvo})
            resposta = await self._cancelar(cliente, emissor, chave)
            await outro_pedido.rollback()
        assert resposta.status_code == 409, resposta.text
        assert resposta.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
        assert await _eventos() == [] and autorizador.servicos().count("evento") == 0

    async def test_segundo_pedido_durante_a_rede_recebe_409_sem_transmitir(
        self, cliente, emissor, autorizador
    ) -> None:
        """A intenção fica reservada antes da rede e a trava não atravessa a chamada: o segundo pedido não espera,
        acha a reserva vigente e responde 409 sem enviar; depois do desfecho, a repetição devolve o cancelamento."""
        from app.core.idempotencia import identificador
        from app.db.session import obter_sessionmaker
        from sqlalchemy import text

        chave = await _autorizada(cliente, emissor)
        vistos: list[int] = []

        async def rede_com_outro_pedido(c: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                alvo = identificador(emissor["tenant_id"], f"evento:nf3e:{c}:110111")
                livre = await sessao.scalar(
                    text("select pg_try_advisory_xact_lock(:alvo)"), {"alvo": alvo}
                )
                assert livre is True, "a trava do evento ficou presa durante a rede"
                await sessao.rollback()
            segunda = await self._cancelar(cliente, emissor, c)
            vistos.append(segunda.status_code)
            assert segunda.json()["codigo"] == "IDEMPOTENCIA_EM_ANDAMENTO"
            return ret_evento(c)

        autorizador.respostas["evento"] = rede_com_outro_pedido
        primeira = await self._cancelar(cliente, emissor, chave)
        assert primeira.status_code == 200, primeira.text
        assert vistos == [409]
        assert autorizador.servicos().count("evento") == 1
        terceira = await self._cancelar(cliente, emissor, chave)
        assert terceira.json()["situacao"] == "cancelado"
        assert autorizador.servicos().count("evento") == 1


class TestRespostaAtrasada:
    """Defeitos 1, 2 e 3 da revisão: o que a rede devolve depois de outra requisição gravar o desfecho não o
    desfaz; protocolo de rejeição não é prova; nota cancelada não aparece como autorizada; `cstat` é código da
    autoridade, nunca rótulo interno."""

    @pytest.mark.parametrize(
        "atrasada", ["rejeicao", "autorizacao", "fault", "sem_resposta", "fora"]
    )
    async def test_emissao_atrasada_nao_desfaz_autorizacao_nem_cancelamento(
        self, cliente, emissor, autorizador, atrasada
    ) -> None:
        cabecalho = emissor["cabecalho"]

        async def rede_lenta(chave: str) -> bytes:
            # Commit feito antes do envio: outra requisição consulta (autorizada) e cancela no meio.
            consultada = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=cabecalho)
            assert consultada.json()["situacao"] == "autorizado", consultada.text
            cancelada = await cliente.post(
                f"/v1/nf3e/{chave}/cancelar",
                json={"justificativa": JUSTIFICATIVA},
                headers=cabecalho,
            )
            assert cancelada.json()["situacao"] == "cancelado", cancelada.text
            if atrasada == "fault":
                raise ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
            if atrasada == "sem_resposta":
                raise TimeoutError("caiu")
            if atrasada == "fora":
                return ret_nf3e(chave).replace(b"<cUF>43</cUF>", b"<cUF>99</cUF>")
            if atrasada == "rejeicao":
                return ret_nf3e(chave, "228", motivo="Rejeicao: atrasada", com_protocolo=False)
            return ret_nf3e(chave)

        autorizador.respostas["recepcao"] = rede_lenta
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 201, resposta.text
        corpo = resposta.json()
        assert (corpo["situacao"], corpo["cstat"]) == ("cancelado", "100")
        (documento,) = await _documentos()
        assert documento.codigo_status == "CANCELADA" and documento.cancelado_em is not None
        assert documento.xml_autorizado and documento.protocolo == PROTOCOLO

    async def test_documento_apagado_durante_o_envio(self, cliente, emissor, autorizador) -> None:
        from app.db.models.invoice import FiscalDocument
        from app.db.session import obter_sessionmaker
        from sqlalchemy import delete

        async def apaga(chave: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                await sessao.execute(delete(FiscalDocument).where(FiscalDocument.chave == chave))
                await sessao.commit()
            return ret_nf3e(chave)

        autorizador.respostas["recepcao"] = apaga
        resposta = await _emitir(cliente, emissor)
        assert resposta.status_code == 404, resposta.text
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        assert await _documentos() == []

    async def test_consulta_atrasada_nao_troca_a_autorizacao_gravada(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        chave, cabecalho = documento.chave, emissor["cabecalho"]

        async def nao_consta_atrasado(c: str) -> bytes:
            autorizador.respostas["consulta"] = lambda c2: ret_cons_sit(c2)
            outra = await cliente.post(f"/v1/nf3e/{c}/consultar", headers=cabecalho)
            assert outra.json()["situacao"] == "autorizado", outra.text
            return ret_cons_sit(c, "217", motivo="NF3e nao consta", com_protocolo=False)

        autorizador.respostas["consulta"] = nao_consta_atrasado
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=cabecalho)
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["situacao"], resposta.json()["cstat"]) == ("autorizado", "100")
        (documento,) = await _documentos()
        assert (documento.codigo_status, documento.protocolo) == ("100", PROTOCOLO)

    async def test_protocolo_de_rejeicao_na_consulta_nao_e_prova(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(c).replace(
            b"<cStat>100</cStat><xMotivo>Autorizado o uso da NF3e</xMotivo></infProt>",
            b"<cStat>228</cStat><xMotivo>Rejeicao: Data de Emissao muito atrasada</xMotivo></infProt>",
        )
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["situacao"], resposta.json()["autorizado"]) == (
            "sem_confirmacao",
            False,
        )
        (documento,) = await _documentos()
        assert (documento.xml_autorizado, documento.protocolo) == (None, None)

    async def test_cancelada_na_autoridade_sem_o_evento_nao_aparece_autorizada(
        self, cliente, emissor, autorizador
    ) -> None:
        autorizador.respostas["recepcao"] = TimeoutError("caiu")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "101", motivo="Cancelamento de NF3e homologado"
        )
        resposta = await cliente.post(
            f"/v1/nf3e/{documento.chave}/consultar", headers=emissor["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["situacao"], resposta.json()["cstat"]) == (
            "sem_confirmacao",
            "101",
        )

    async def test_cstat_nunca_e_rotulo_interno(self, cliente, emissor, autorizador) -> None:
        autorizador.respostas["recepcao"] = ErroSefazDefinitivo("SOAP Fault: soap:Receiver")
        await _emitir(cliente, emissor)
        (documento,) = await _documentos()
        assert documento.codigo_status == "SEM_CONF"
        situacao = await cliente.get(f"/v1/nf3e/{documento.chave}", headers=emissor["cabecalho"])
        assert situacao.json()["cstat"] is None

    async def test_evento_atrasado_nao_troca_o_registro_trazido_pela_consulta(
        self, cliente, emissor, autorizador
    ) -> None:
        from app.db.models.invoice import NfeEvento
        from app.db.session import obter_sessionmaker

        chave = await _autorizada(cliente, emissor)
        cabecalho = emissor["cabecalho"]

        async def duplicidade_atrasada(c: str) -> bytes:
            async with obter_sessionmaker()() as sessao:
                intencao = await sessao.scalar(select(NfeEvento.xml_evento))
            proc = _proc_evento(intencao, c)
            autorizador.respostas["consulta"] = lambda c2: ret_cons_sit(c2, "101", eventos=proc)
            consultada = await cliente.post(f"/v1/nf3e/{c}/consultar", headers=cabecalho)
            assert consultada.json()["situacao"] == "cancelado", consultada.text
            return ret_evento(c, "631", motivo="Rejeicao: Duplicidade de evento", protocolo=None)

        autorizador.respostas["evento"] = duplicidade_atrasada
        resposta = await cliente.post(
            f"/v1/nf3e/{chave}/cancelar", json={"justificativa": JUSTIFICATIVA}, headers=cabecalho
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["situacao"] == "cancelado"
        (gravado,) = await _eventos()
        assert (gravado.cstat, gravado.protocolo_evento) == ("135", "1432600000000099")
        assert gravado.proc_evento is not None

    async def test_autorizada_que_a_consulta_diz_cancelada_sem_o_evento_deixa_de_ser_autorizada(
        self, cliente, emissor, autorizador
    ) -> None:
        chave = await _autorizada(cliente, emissor)
        autorizador.respostas["consulta"] = lambda c: ret_cons_sit(
            c, "101", motivo="Cancelamento de NF3e homologado"
        )
        resposta = await cliente.post(f"/v1/nf3e/{chave}/consultar", headers=emissor["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        assert (resposta.json()["situacao"], resposta.json()["cstat"]) == (
            "sem_confirmacao",
            "101",
        )
        (documento,) = await _documentos()
        assert documento.protocolo == PROTOCOLO, "a prova da autorização fica gravada"


async def test_a_emissao_trava_o_contador_na_ordem(cliente, emissor, autorizador, gravador) -> None:
    assert (await _emitir(cliente, emissor)).status_code == 201
    gravador.conferir_o_contador()
