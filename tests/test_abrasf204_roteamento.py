"""Roteamento: decisão nacional/municipal + registro `municipios_nfse` -> emissor. Contra Postgres real.

Municípios fictícios (`99999xx`, URL `.test`). `municipios_nfse` não é truncada entre testes, então
cada cenário usa código próprio e o registro é criado ou atualizado de forma idempotente.
"""

from __future__ import annotations

import logging
import uuid

import pytest
from app.core.crypto import Cofre
from app.db.models.municipio import EncodingXML, MunicipioNFSe, ProvedorNFSe
from app.db.models.tenant import Tenant
from app.nfse import credenciais
from app.nfse.abrasf204.driver import DriverAbrasf204
from app.nfse.abrasf204.roteamento import (
    CodigoRotaMunicipal,
    ErroRotaMunicipal,
    resolver_emissor,
)
from app.nfse.abrasf204.soap import Operacao
from app.nfse.roteamento import decidir_rota
from sqlalchemy import select

from tests.apoio_abrasf204 import (
    FONTE_FICTICIA,
    URL_FICTICIA,
    TransporteFalso,
    comp_nfse,
    envelope_soap,
    resposta,
    rps_exemplo,
)

URL_PRODUCAO = "https://nfse-producao.municipio-ficticio.test/ws"
SENHA_WS = "senha-ws-do-cofre"
USUARIO_WS = "usuario-ws-do-cofre"

NACIONAL = decidir_rota(
    aderente_emissor_nacional=True,
    aderente_confirmado=True,
    simples_nacional=False,
    optante_mei=False,
    competencia="2026-10",
    ambiente="producao",
)
MUNICIPAL = decidir_rota(
    aderente_emissor_nacional=False,
    aderente_confirmado=True,
    simples_nacional=False,
    optante_mei=False,
    competencia="2026-10",
    ambiente="producao",
)
INDEFINIDA = decidir_rota(
    aderente_emissor_nacional=False,
    aderente_confirmado=False,
    simples_nacional=False,
    optante_mei=False,
    competencia="2026-10",
    ambiente="producao",
)


@pytest.fixture
def cofre() -> Cofre:
    return Cofre(chave=b"k" * 32)


@pytest.fixture
async def tenant(sessao_db) -> Tenant:
    slug = f"abrasf-{uuid.uuid4().hex[:8]}"
    registro = Tenant(
        slug=slug, nome="Tenant ABRASF", api_key_prefix=slug[:8], api_key_hash="hash-abrasf-0000"
    )
    sessao_db.add(registro)
    await sessao_db.flush()
    return registro


async def registrar(sessao, codigo: str, **campos) -> MunicipioNFSe:
    """Cria ou atualiza o registro fictício (idempotente entre testes)."""
    valores = {
        "nome": "Municipio Ficticio",
        "uf": "GO",
        "provedor": ProvedorNFSe.ABRASF_2_04,
        "versao_layout": None,
        "url_homologacao": URL_FICTICIA,
        "url_producao": URL_PRODUCAO,
        "encoding": EncodingXML.UTF8,
        "exige_credencial_municipal": False,
        "assina_rps": True,
        "assina_lote": True,
        "fonte_url": FONTE_FICTICIA,
    }
    valores.update(campos)
    municipio = (
        await sessao.execute(select(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == codigo))
    ).scalar_one_or_none()
    if municipio is None:
        municipio = MunicipioNFSe(codigo_ibge=codigo)
        sessao.add(municipio)
    for nome, valor in valores.items():
        setattr(municipio, nome, valor)
    await sessao.flush()
    return municipio


async def _resolver(
    sessao, tenant, cofre, codigo, *, decisao=MUNICIPAL, ambiente="homologacao", **extra
):
    return await resolver_emissor(
        sessao,
        decisao=decisao,
        tenant_id=tenant.id,
        codigo_ibge=codigo,
        ambiente=ambiente,
        transporte=extra.pop("transporte", TransporteFalso(b"")),
        cofre=cofre,
        **extra,
    )


async def _erro(sessao, tenant, cofre, codigo, **extra) -> ErroRotaMunicipal:
    with pytest.raises(ErroRotaMunicipal) as info:
        await _resolver(sessao, tenant, cofre, codigo, **extra)
    return info.value


class TestNacional:
    async def test_aderente_vai_para_o_nacional(self, sessao_db, tenant, cofre) -> None:
        emissor = await _resolver(sessao_db, tenant, cofre, "9999910", decisao=NACIONAL)
        assert emissor.rota == "nacional"
        assert emissor.driver is None

    async def test_aderente_continua_nacional_mesmo_com_registro_abrasf(
        self, sessao_db, tenant, cofre
    ) -> None:
        await registrar(sessao_db, "9999911")
        emissor = await _resolver(sessao_db, tenant, cofre, "9999911", decisao=NACIONAL)
        assert emissor.rota == "nacional"

    async def test_rota_indefinida_tem_codigo_estavel(self, sessao_db, tenant, cofre) -> None:
        erro = await _erro(sessao_db, tenant, cofre, "9999912", decisao=INDEFINIDA)
        assert erro.codigo is CodigoRotaMunicipal.ROTA_INDEFINIDA
        assert erro.pendencia == INDEFINIDA.pendencia
        assert str(erro).startswith("[NFSE_ROTA_INDEFINIDA]")


class TestRegistro:
    async def test_sem_registro_recebe_erro_estavel(self, sessao_db, tenant, cofre) -> None:
        erro = await _erro(sessao_db, tenant, cofre, "9999913")
        assert erro.codigo is CodigoRotaMunicipal.MUNICIPIO_SEM_REGISTRO
        assert erro.codigo.value == "NFSE_MUNICIPIO_SEM_REGISTRO"
        assert "9999913" in erro.motivo
        assert "municipios_nfse" in erro.motivo

    async def test_provedor_sem_driver(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999914", provedor=ProvedorNFSe.GINFES)
        erro = await _erro(sessao_db, tenant, cofre, "9999914")
        assert erro.codigo is CodigoRotaMunicipal.PROVEDOR_SEM_DRIVER
        assert "'ginfes'" in erro.motivo

    @pytest.mark.parametrize(
        ("campos", "ambiente", "trecho"),
        [
            ({"versao_layout": "2.03"}, "homologacao", "versao_layout"),
            ({"encoding": EncodingXML.ISO8859_1}, "homologacao", "UTF-8"),
            ({"url_homologacao": None}, "homologacao", "sem URL"),
            ({"url_producao": None}, "producao", "sem URL"),
        ],
        ids=["versao", "encoding", "sem_url_homologacao", "sem_url_producao"],
    )
    async def test_registro_incompleto(
        self, sessao_db, tenant, cofre, campos, ambiente, trecho
    ) -> None:
        await registrar(sessao_db, "9999915", **campos)
        erro = await _erro(sessao_db, tenant, cofre, "9999915", ambiente=ambiente)
        assert erro.codigo is CodigoRotaMunicipal.REGISTRO_INCOMPLETO
        assert trecho in erro.motivo

    async def test_versao_soap_invalida(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999916")
        erro = await _erro(sessao_db, tenant, cofre, "9999916", versao_soap="9.9")
        assert erro.codigo is CodigoRotaMunicipal.REGISTRO_INCOMPLETO
        assert "SOAP" in erro.motivo

    async def test_ambiente_escolhe_a_url_do_registro(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999917", versao_layout="2.04", assina_lote=False)
        homologacao = await _resolver(sessao_db, tenant, cofre, "9999917")
        producao = await _resolver(sessao_db, tenant, cofre, "9999917", ambiente="producao")
        assert homologacao.rota == producao.rota == "abrasf_2_04"
        assert isinstance(homologacao.driver, DriverAbrasf204)
        assert homologacao.driver._conf.url == URL_FICTICIA
        assert producao.driver._conf.url == URL_PRODUCAO
        assert homologacao.driver._conf.assina_lote is False
        assert FONTE_FICTICIA in homologacao.motivo

    async def test_driver_resolvido_emite_pelo_transporte_injetado(
        self, sessao_db, tenant, cofre
    ) -> None:
        from app.certificates.cofre import CertificadoA1

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        await registrar(sessao_db, "9999918")
        transporte = TransporteFalso(
            envelope_soap(
                Operacao.GERAR_NFSE,
                resposta("GerarNfseResposta", f"<ListaNfse>{comp_nfse()}</ListaNfse>"),
            )
        )
        emissor = await _resolver(
            sessao_db,
            tenant,
            cofre,
            "9999918",
            transporte=transporte,
            certificado=CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode()),
        )
        resultado = await emissor.driver.gerar_nfse(rps_exemplo())
        assert resultado.sucesso is True
        assert transporte.envios[0]["url"] == URL_FICTICIA
        assert transporte.envios[0]["credencial"] is None


class TestCredencial:
    async def test_exigida_e_ausente(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999920", exige_credencial_municipal=True)
        erro = await _erro(sessao_db, tenant, cofre, "9999920")
        assert erro.codigo is CodigoRotaMunicipal.CREDENCIAL_AUSENTE

    async def test_exigida_e_inativa(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999921", exige_credencial_municipal=True)
        await credenciais.salvar(
            sessao_db,
            cofre=cofre,
            tenant_id=tenant.id,
            codigo_ibge="9999921",
            usuario_ws=USUARIO_WS,
            senha_ws=SENHA_WS,
        )
        await credenciais.desativar(sessao_db, tenant_id=tenant.id, codigo_ibge="9999921")
        erro = await _erro(sessao_db, tenant, cofre, "9999921")
        assert erro.codigo is CodigoRotaMunicipal.CREDENCIAL_AUSENTE

    async def test_exigida_e_incompleta(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999922", exige_credencial_municipal=True)
        await credenciais.salvar(
            sessao_db,
            cofre=cofre,
            tenant_id=tenant.id,
            codigo_ibge="9999922",
            usuario_ws=USUARIO_WS,
        )
        erro = await _erro(sessao_db, tenant, cofre, "9999922")
        assert erro.codigo is CodigoRotaMunicipal.CREDENCIAL_AUSENTE
        assert USUARIO_WS not in str(erro)

    async def test_exigida_vem_do_cofre_e_nao_vaza(self, sessao_db, tenant, cofre, caplog) -> None:
        await registrar(sessao_db, "9999923", exige_credencial_municipal=True)
        await credenciais.salvar(
            sessao_db,
            cofre=cofre,
            tenant_id=tenant.id,
            codigo_ibge="9999923",
            inscricao_municipal="777",
            usuario_ws=USUARIO_WS,
            senha_ws=SENHA_WS,
        )
        transporte = TransporteFalso(
            envelope_soap(Operacao.GERAR_NFSE, resposta("GerarNfseResposta", ""))
        )
        with caplog.at_level(logging.DEBUG):
            emissor = await _resolver(sessao_db, tenant, cofre, "9999923", transporte=transporte)
            resultado = await emissor.driver.gerar_nfse(rps_exemplo())

        assert emissor.inscricao_municipal == "777"
        credencial = emissor.driver._credencial
        assert (credencial.usuario, credencial.senha) == (USUARIO_WS, SENHA_WS)
        assert SENHA_WS not in repr(emissor)
        assert resultado.sucesso is False, "sem certificado: recusa local, nada sai"
        textos = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records) + repr(
            resultado
        )
        assert SENHA_WS not in textos
        assert USUARIO_WS not in textos

    async def test_nao_exigida_devolve_so_a_inscricao(self, sessao_db, tenant, cofre) -> None:
        await registrar(sessao_db, "9999924")
        await credenciais.salvar(
            sessao_db,
            cofre=cofre,
            tenant_id=tenant.id,
            codigo_ibge="9999924",
            inscricao_municipal="888",
            usuario_ws=USUARIO_WS,
            senha_ws=SENHA_WS,
        )
        emissor = await _resolver(sessao_db, tenant, cofre, "9999924")
        assert emissor.inscricao_municipal == "888"
        assert emissor.driver._credencial is None
