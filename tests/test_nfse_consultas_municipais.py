"""Consultas de leitura ao município: prestadas, tomadas e faixa (`GET /v1/nfse/municipal/...`).

`ConsultarNfseServicoPrestado`, `ConsultarNfseServicoTomado` e `ConsultarNfsePorFaixa` (manual ABRASF 2.04,
7.2.8 a 7.2.10), pela rota real, com Postgres e o transporte falso no leiaute oficial. Só leem.
"""

from __future__ import annotations

import pytest
from app.certificates.service import CertificadoAmbiguo
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import TenantCertificate
from app.nfse import consulta_municipal
from app.nfse.abrasf204.esquema import NS_NFSE, validar
from app.nfse.abrasf204.soap import Operacao
from app.nfse.servico import ConfiguracaoFiscalAmbigua
from sqlalchemy import func, select, update

from tests.apoio_abrasf204 import (
    CNPJ_PRESTADOR,
    envelope_soap,
    lista_erros,
    lista_servicos,
    resposta,
)
from tests.apoio_emissao_municipal import (
    cabecalho,
    configurar_municipal,
    criar_tenant,
    dados_do_envio,
    enviar_certificado,
)
from tests.test_fase2_certificado import SENHA, gerar_pfx

pytest_plugins = ["tests.apoio_fixtures_municipal"]

N = f"{{{NS_NFSE}}}"
BASE = "/v1/nfse/municipal"


@pytest.fixture(autouse=True)
def _rede_sem_trava_estrita(rede_sem_trava):
    """A consulta só lê: nada fica travado enquanto a autoridade não responde (vigia sempre no modo estrito)."""
    yield
    assert rede_sem_trava.avisos == {}


def _get(cliente, tenant, caminho, **parametros):
    parametros = {"ambiente": "homologacao", **parametros}
    return cliente.get(f"{BASE}/{caminho}", params=parametros, headers=cabecalho(tenant))


class TestPrestadas:
    async def test_lista_as_notas_do_proprio_prestador(
        self, cliente, prestador, transporte
    ) -> None:
        resposta_http = await _get(
            cliente,
            prestador,
            "prestadas",
            numero_nfse=2026000001,
            pagina=2,
            tomador_documento="123.456.789-09",
        )

        assert resposta_http.status_code == 200, resposta_http.text
        corpo = resposta_http.json()
        assert corpo["pagina"] == 1
        assert corpo["mensagens"] == []
        assert corpo["notas"] == [
            {
                "numero": "2026000001",
                "codigo_verificacao": "AB12CD34",
                "data_emissao": "2026-12-10T14:30:00",
                "cancelada": False,
                "prestador": CNPJ_PRESTADOR,
                "rps_numero": 1,
                "rps_serie": "A1",
            }
        ]
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfseServicoPrestado"
        dados = dados_do_envio(envio["corpo"], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO)
        validar(dados, elemento="ConsultarNfseServicoPrestadoEnvio")
        assert dados.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert dados.findtext(f"{N}NumeroNfse") == "2026000001"
        assert dados.findtext(f"{N}Pagina") == "2"
        assert dados.findtext(f"{N}Tomador/{N}CpfCnpj/{N}Cpf") == "12345678909"

    async def test_periodo_de_emissao_e_de_competencia(
        self, cliente, prestador, transporte
    ) -> None:
        emissao = await _get(
            cliente, prestador, "prestadas", emissao_de="2026-12-01", emissao_ate="2026-12-10"
        )
        competencia = await _get(
            cliente,
            prestador,
            "prestadas",
            competencia_de="2026-11-01",
            competencia_ate="2026-11-30",
            intermediario_documento="11222333000181",
        )

        assert (emissao.status_code, competencia.status_code) == (200, 200)
        primeiro = dados_do_envio(
            transporte.envios[0]["corpo"], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO
        )
        segundo = dados_do_envio(
            transporte.envios[1]["corpo"], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO
        )
        assert primeiro.findtext(f"{N}PeriodoEmissao/{N}DataFinal") == "2026-12-10"
        assert segundo.findtext(f"{N}PeriodoCompetencia/{N}DataInicial") == "2026-11-01"
        assert segundo.findtext(f"{N}Intermediario/{N}CpfCnpj/{N}Cnpj") == "11222333000181"

    @pytest.mark.parametrize(
        ("parametros", "trecho"),
        [
            ({}, "exatamente um filtro"),
            (
                {"numero_nfse": 1, "emissao_de": "2026-12-01", "emissao_ate": "2026-12-02"},
                "exatamente um filtro",
            ),
            ({"emissao_de": "2026-12-01"}, "emissao_de` e `emissao_ate"),
            ({"competencia_ate": "2026-12-01"}, "competencia_de` e `competencia_ate"),
            ({"numero_nfse": 1, "tomador_documento": "123"}, "3 caracteres"),
            ({"numero_nfse": 1, "intermediario_documento": "123"}, "3 caracteres"),
        ],
        ids=[
            "sem-filtro",
            "dois-filtros",
            "periodo-incompleto",
            "competencia-incompleta",
            "tomador",
            "intermediario",
        ],
    )
    async def test_pedido_invalido_nao_sai(
        self, cliente, prestador, transporte, parametros, trecho
    ) -> None:
        resposta_http = await _get(cliente, prestador, "prestadas", **parametros)

        assert resposta_http.status_code == 422, resposta_http.text
        assert trecho in str(resposta_http.json()["detail"])
        assert transporte.envios == []

    async def test_o_municipio_sem_nota_responde_com_as_mensagens(
        self, cliente, prestador, transporte
    ) -> None:
        transporte.respostas["ConsultarNfseServicoPrestado"] = [
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO,
                resposta("ConsultarNfseServicoPrestadoResposta", lista_erros("E92")),
            )
        ]

        resposta_http = await _get(cliente, prestador, "prestadas", numero_nfse=9)

        assert resposta_http.status_code == 200
        corpo = resposta_http.json()
        assert corpo["notas"] == [] and corpo["pagina"] is None
        assert corpo["mensagens"][0]["codigo"] == "E92"

    async def test_falha_do_municipio_e_502_e_nao_vira_lista_vazia(
        self, cliente, prestador, transporte
    ) -> None:
        from app.nfse.abrasf204.driver import ErroTransporteAbrasf

        transporte.respostas["ConsultarNfseServicoPrestado"] = [ErroTransporteAbrasf("caiu")]

        resposta_http = await _get(cliente, prestador, "prestadas", numero_nfse=1)

        assert resposta_http.status_code == 502
        assert "caiu" in resposta_http.json()["detail"]

    async def test_nota_de_outro_prestador_no_retorno_nao_e_entregue(
        self, cliente, prestador, transporte
    ) -> None:
        de_outro = lista_servicos("ConsultarNfseServicoPrestadoResposta", 1).replace(
            CNPJ_PRESTADOR, "99888777000166"
        )
        transporte.respostas["ConsultarNfseServicoPrestado"] = [
            envelope_soap(Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO, de_outro)
        ]

        resposta_http = await _get(cliente, prestador, "prestadas", numero_nfse=1)

        assert resposta_http.status_code == 502
        assert "não corresponde" in resposta_http.json()["detail"]


class TestTomadas:
    async def test_o_consulente_e_o_proprio_tenant_e_so_o_prestador_restringe(
        self, cliente, prestador, transporte
    ) -> None:
        resposta_http = await _get(
            cliente,
            prestador,
            "tomadas",
            competencia_de="2026-11-01",
            competencia_ate="2026-11-30",
            prestador_documento="11222333000181",
            # Não há `tomador`/`intermediario` livres nesta rota: o tomador é quem consulta.
            tomador_documento="99888777000166",
        )

        assert resposta_http.status_code == 200, resposta_http.text
        assert resposta_http.json()["notas"][0]["numero"] == "2026000001"
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfseServicoTomado"
        dados = dados_do_envio(envio["corpo"], Operacao.CONSULTAR_NFSE_SERVICO_TOMADO)
        validar(dados, elemento="ConsultarNfseServicoTomadoEnvio")
        assert dados.findtext(f"{N}Consulente/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert dados.find(f"{N}Prestador") is not None
        assert dados.find(f"{N}Tomador") is None and "99888777000166" not in str(envio["corpo"])

    async def test_documento_invalido_nao_sai(self, cliente, prestador, transporte) -> None:
        resposta_http = await _get(
            cliente, prestador, "tomadas", numero_nfse=1, prestador_documento="12"
        )
        assert resposta_http.status_code == 422
        assert transporte.envios == []

    async def test_nota_de_outro_consulente_no_retorno_nao_e_entregue(
        self, cliente, prestador, transporte
    ) -> None:
        # O município devolve a nota com OUTRO tomador (o CPF de exemplo): não é do tenant que consulta.
        transporte.respostas["ConsultarNfseServicoTomado"] = [
            envelope_soap(
                Operacao.CONSULTAR_NFSE_SERVICO_TOMADO,
                lista_servicos("ConsultarNfseServicoTomadoResposta", 1),
            )
        ]

        resposta_http = await _get(cliente, prestador, "tomadas", numero_nfse=1)

        assert resposta_http.status_code == 502
        assert "sem o consulente" in resposta_http.json()["detail"]


class TestFaixa:
    async def test_faixa_do_proprio_prestador(self, cliente, prestador, transporte) -> None:
        resposta_http = await _get(
            cliente, prestador, "faixa", numero_inicial=2026000001, numero_final=2026000009
        )

        assert resposta_http.status_code == 200, resposta_http.text
        envio = transporte.envios[0]
        assert envio["acao_soap"] == "http://nfse.abrasf.org.br/ConsultarNfsePorFaixa"
        dados = dados_do_envio(envio["corpo"], Operacao.CONSULTAR_NFSE_POR_FAIXA)
        validar(dados, elemento="ConsultarNfseFaixaEnvio")
        assert dados.findtext(f"{N}Faixa/{N}NumeroNfseFinal") == "2026000009"
        assert dados.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR

    async def test_faixa_invertida_e_periodo_invertido_nao_saem(
        self, cliente, prestador, transporte
    ) -> None:
        faixa = await _get(cliente, prestador, "faixa", numero_inicial=9, numero_final=2)
        periodo = await _get(
            cliente, prestador, "prestadas", emissao_de="2026-12-10", emissao_ate="2026-12-01"
        )

        assert (faixa.status_code, periodo.status_code) == (422, 422)
        assert "faixa invertida" in faixa.json()["detail"]
        assert "período invertido" in periodo.json()["detail"]
        assert transporte.envios == []

    async def test_faixa_fora_do_leiaute_e_422(self, cliente, prestador, transporte) -> None:
        resposta_http = await _get(
            cliente, prestador, "faixa", numero_inicial=1, numero_final=10**15
        )
        assert resposta_http.status_code == 422
        assert transporte.envios == []


class TestLeituraEIsolamento:
    async def test_so_le_e_so_deixa_o_uso_do_certificado(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        usos_antes = (await sessao_db.execute(select(func.count(CertificadoUso.id)))).scalar_one()

        for caminho, parametros in (
            ("prestadas", {"numero_nfse": 1}),
            ("tomadas", {"numero_nfse": 1}),
            ("faixa", {"numero_inicial": 1, "numero_final": 2}),
        ):
            assert (await _get(cliente, prestador, caminho, **parametros)).status_code == 200

        sessao_db.expire_all()
        assert (await sessao_db.execute(select(func.count(Invoice.id)))).scalar_one() == 0
        assert (await sessao_db.execute(select(func.count(FiscalDocument.id)))).scalar_one() == 0
        usos = (await sessao_db.execute(select(CertificadoUso.operacao))).scalars().all()
        assert len(usos) - usos_antes == 3
        assert usos.count("consulta_nfse_municipal") == 3

    async def test_o_prestador_do_pedido_e_sempre_o_do_certificado_do_tenant(
        self, cliente, prestador, transporte
    ) -> None:
        """Nenhum parâmetro troca o `Prestador`: o certificado de um tenant não lê notas de outro CNPJ."""
        resposta_http = await _get(
            cliente,
            prestador,
            "prestadas",
            numero_nfse=1,
            prestador="99888777000166",
            cnpj="99888777000166",
        )

        assert resposta_http.status_code == 200
        dados = dados_do_envio(
            transporte.envios[0]["corpo"], Operacao.CONSULTAR_NFSE_SERVICO_PRESTADO
        )
        assert dados.findtext(f"{N}Prestador/{N}CpfCnpj/{N}Cnpj") == CNPJ_PRESTADOR
        assert "99888777000166" not in transporte.envios[0]["corpo"].decode()

    async def test_sem_certificado_ativo(self, cliente, sessao_db, prestador, transporte) -> None:
        await sessao_db.execute(update(TenantCertificate).values(ativo=False))
        await sessao_db.commit()

        resposta_http = await _get(cliente, prestador, "faixa", numero_inicial=1, numero_final=2)

        assert resposta_http.status_code == 422
        assert "certificado" in resposta_http.json()["detail"]
        assert transporte.envios == []

    async def test_certificado_de_outro_cnpj_sem_procuracao_no_padrao(
        self, cliente, sessao_db, prestador, transporte
    ) -> None:
        from app.db.models.tenant import TenantFiscalConfig

        await sessao_db.execute(update(TenantFiscalConfig).values(cnpj_prestador="99888777000166"))
        await sessao_db.commit()

        resposta_http = await _get(cliente, prestador, "faixa", numero_inicial=1, numero_final=2)

        assert resposta_http.status_code == 409
        assert "MUNICIPAL_SEM_PROCURACAO" in resposta_http.json()["detail"]
        assert transporte.envios == []

    async def test_municipio_sem_registro(
        self, cliente, sessao_db, sem_nacional, transporte
    ) -> None:
        tenant = await criar_tenant(cliente)
        await configurar_municipal(cliente, sessao_db, tenant, codigo="9999962")
        await enviar_certificado(cliente, tenant, gerar_pfx(), SENHA)

        resposta_http = await _get(cliente, tenant, "faixa", numero_inicial=1, numero_final=2)

        assert resposta_http.status_code == 422
        assert resposta_http.json()["codigo"] == "NFSE_MUNICIPIO_SEM_REGISTRO"

    @pytest.mark.parametrize(
        ("erro", "status"),
        [
            (ConfiguracaoFiscalAmbigua("informe o município"), 422),
            (CertificadoAmbiguo("há mais de um certificado ativo"), 409),
        ],
        ids=["configuracao-ambigua", "certificado-ambiguo"],
    )
    async def test_estados_ambiguos_do_tenant(
        self, cliente, prestador, transporte, monkeypatch, erro, status
    ) -> None:
        async def levanta(*_args, **_kwargs):
            raise erro

        monkeypatch.setattr(consulta_municipal, "preparar", levanta)
        resposta_http = await _get(cliente, prestador, "faixa", numero_inicial=1, numero_final=2)
        assert resposta_http.status_code == status


async def test_ambiente_e_obrigatorio_e_nada_consulta_a_producao_por_omissao(
    cliente, prestador, transporte
) -> None:
    for caminho, parametros in (
        ("prestadas", {"numero_nfse": 1}),
        ("tomadas", {"numero_nfse": 1}),
        ("faixa", {"numero_inicial": 1, "numero_final": 2}),
    ):
        resposta_http = await cliente.get(
            f"{BASE}/{caminho}", params=parametros, headers=cabecalho(prestador)
        )
        assert resposta_http.status_code == 422
    assert transporte.envios == []
