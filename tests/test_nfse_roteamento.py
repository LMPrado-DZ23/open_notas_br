"""Decisão de rota da NFS-e (§77).

Antes: `aderente_emissor_nacional` era gravado e **nunca consultado**. O sistema sempre tentava o
Emissor Nacional, e a rota errada só aparecia como rejeição `E0312` depois de gerar, assinar e
transmitir.

Estes testes cobrem cada ramo do módulo, com a fonte citada no próprio código:

- obrigação nacional do Simples a partir da competência 2026-11 (FAQ NFS-e v1.2/v1.3, consultada em
  2026-11-27);
- município não aderente com parâmetro **confirmado** → bloqueio com pendência;
- parâmetro **não confirmado** → aviso fora de produção, bloqueio em produção;
- **exceção do MEI** (regra E0039 do Anexo I v1.02, aba "RN DPS_NFS-e 1.02", linha 178, e FAQ NFS-e v1.5,
  assunto 5.7): o MEI emite pelo nacional com o município parametrizado ou não. O regime é o atual do
  cadastro, que não guarda o da competência;
- **grupo 99 sem MEI nem ME/EPP não tem exceção**: a E0039 não a traz, e a dispensa de convênio do grupo 99 (E0037,
  E0038 e E0016) é cadastro do Sistema Nacional, conferido pela SEFIN.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.db.models.enums import AmbienteFiscal
from app.nfse.errors import mensagem_oficial, orientacao
from app.nfse.regime import Regime
from app.nfse.roteamento import DecisaoRota, decidir_rota
from app.nfse.servico import rota_da_configuracao


def _decidir(**over):
    base = {
        "aderente_emissor_nacional": False,
        "aderente_confirmado": True,
        "simples_nacional": False,
        "optante_mei": False,
        "competencia": "2026-11",
        "ambiente": "homologacao",
    }
    base.update(over)
    return decidir_rota(**base)


class TestObrigacaoNacional:
    def test_simples_a_partir_de_2026_11_passa_mesmo_sem_aderencia(self) -> None:
        decisao = _decidir(simples_nacional=True, competencia="2026-11")

        assert decisao.permitido is True
        assert decisao.rota == "nacional"
        assert decisao.confirmado is True
        assert "2026-11" in decisao.motivo

    def test_simples_antes_de_2026_11_nao_e_reclassificado(self) -> None:
        """Nota de competência anterior não ganha obrigação retroativa."""
        decisao = _decidir(simples_nacional=True, competencia="2026-10")

        assert decisao.permitido is False
        assert decisao.rota == "municipal"
        assert decisao.pendencia

    @pytest.mark.parametrize("competencia", ["2026-11", "2026-10", None])
    @pytest.mark.parametrize("ambiente", ["homologacao", "producao"])
    @pytest.mark.parametrize("confirmado", [True, False])
    def test_mei_emite_pelo_nacional_sem_parametrizacao_do_municipio(
        self, competencia: str | None, ambiente: str, confirmado: bool
    ) -> None:
        """E0039, exceção 1: "o emitente da DPS for MEI (opSimpNac = 2) na data de competência da NFS-e"."""
        decisao = _decidir(
            simples_nacional=True,
            optante_mei=True,
            aderente_emissor_nacional=False,
            aderente_confirmado=confirmado,
            competencia=competencia,
            ambiente=ambiente,
        )

        assert decisao.permitido is True
        assert decisao.rota == "nacional"
        assert decisao.confirmado is True, "a exceção vem do Anexo I, não do parâmetro municipal"
        assert "E0039" in decisao.motivo
        assert decisao.pendencia is None

    @pytest.mark.parametrize("codigo", ["E0016", "E0037", "E0038"])
    def test_convenio_fica_com_a_sefin_e_o_catalogo_diz_a_excecao_do_99(self, codigo: str) -> None:
        """E0016, E0037 e E0038 (linhas 165, 176 e 177) dispensam MEI e ME/EPP só nos códigos 99.02 a 99.05."""
        assert mensagem_oficial(codigo)
        dica = orientacao(codigo)
        assert dica is not None and "99.02.01" in dica and "MEI" in dica

    @pytest.mark.parametrize("c_trib_nac", ["010701", "990101", "990201", "990301", "990501"])
    @pytest.mark.parametrize(("mei", "rota"), [(False, "municipal"), (True, "nacional")])
    def test_codigo_do_servico_nao_muda_a_rota(self, c_trib_nac: str, mei: bool, rota: str) -> None:
        """A E0039 não tem exceção para o grupo 99: a rota da configuração só muda com o regime."""
        config = SimpleNamespace(
            aderente_emissor_nacional=False,
            aderente_confirmado_em=datetime(2026, 12, 1, tzinfo=UTC),
            simples_nacional=False,
            optante_mei=mei,
            codigo_tributacao_nacional=c_trib_nac,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        decisao = rota_da_configuracao(config, "2026-12", Regime(mei, mei))  # type: ignore[arg-type]
        assert decisao.rota == rota

    def test_regime_usado_e_o_da_competencia_e_nao_o_do_cadastro(self) -> None:
        """E0039: o MEI de hoje que não era optante na competência não tem a exceção do MEI naquela nota."""
        config = SimpleNamespace(
            aderente_emissor_nacional=False,
            aderente_confirmado_em=datetime(2026, 12, 1, tzinfo=UTC),
            simples_nacional=True,
            optante_mei=True,
            ambiente=AmbienteFiscal.HOMOLOGACAO,
        )

        antiga = rota_da_configuracao(config, "2024-01", Regime(False, False))  # type: ignore[arg-type]
        assert antiga.rota == "municipal"
        assert rota_da_configuracao(config, "2026-12", Regime(True, True)).rota == "nacional"  # type: ignore[arg-type]

    def test_competencia_ausente_nao_vira_obrigacao(self) -> None:
        decisao = _decidir(simples_nacional=True, competencia=None)

        assert decisao.permitido is False


class TestAderencia:
    def test_municipio_aderente_permite(self) -> None:
        decisao = _decidir(aderente_emissor_nacional=True)

        assert decisao.permitido is True
        assert decisao.confirmado is True

    def test_municipio_nao_aderente_bloqueia_com_pendencia(self) -> None:
        decisao = _decidir(aderente_emissor_nacional=False)

        assert decisao.permitido is False
        assert decisao.rota == "municipal"
        assert decisao.pendencia and "municipal" in decisao.pendencia


class TestParametroNaoConfirmado:
    def test_producao_exige_confirmacao(self) -> None:
        decisao = _decidir(aderente_confirmado=False, ambiente="producao")

        assert decisao.permitido is False
        assert decisao.rota == "indefinida"
        assert decisao.pendencia and "aderente_confirmado_em" in decisao.pendencia

    def test_homologacao_avisa_e_segue(self) -> None:
        """Fora de produção, não confirmar não pode impedir teste — mas não é prova de rota."""
        decisao = _decidir(aderente_confirmado=False, ambiente="homologacao")

        assert decisao.permitido is True
        assert decisao.confirmado is False
        assert "não confirmado" in decisao.motivo


class TestContrato:
    def test_decisao_e_imutavel(self) -> None:
        decisao = _decidir(aderente_emissor_nacional=True)

        assert isinstance(decisao, DecisaoRota)
        with pytest.raises((AttributeError, TypeError)):
            decisao.permitido = False  # type: ignore[misc]

    def test_bloqueio_sempre_traz_proximo_passo(self) -> None:
        for decisao in (
            _decidir(aderente_emissor_nacional=False),
            _decidir(aderente_confirmado=False, ambiente="producao"),
            _decidir(simples_nacional=True, competencia="2026-10"),
        ):
            assert decisao.permitido is False
            assert decisao.pendencia, "bloqueio sem pendência obriga o operador a adivinhar"


class TestPreflightNaRota:
    """O bloqueio acontece **na rota real**, antes de assinar e transmitir (§77).

    O teste unitário prova a decisão; este prova que a emissão para. Sem ele, o módulo poderia ficar
    correto e desconectado — exatamente o defeito que §59 documenta em outros módulos.
    """

    async def _preparar(self, cliente, sessao_db, slug: str, **config_extra):
        from app.db.models.tenant import Tenant, TenantFiscalConfig
        from sqlalchemy import select

        from tests.test_fase2_certificado import SENHA, gerar_pfx

        criado = await cliente.post("/v1/tenants", json={"slug": slug, "nome": f"{slug} LTDA"})
        tenant = criado.json()
        cabecalho = {"X-API-Key": tenant["api_key"]}
        payload = {
            "municipio_ibge": "5200258",
            "uf": "GO",
            "regime_inicio": "2020-01-01",
            "ambiente": "homologacao",
            "codigo_tributacao_nacional": "010701",
            "serie_dps": "1",
            "aliquota_iss": 0.05,
            "simples_nacional": False,
            "regime_tributario": 3,
        }
        payload.update(config_extra)
        await cliente.put("/v1/me/config-fiscal", json=payload, headers=cabecalho)
        await cliente.post(
            "/v1/me/certificados",
            files={"arquivo": ("c.pfx", gerar_pfx(), "application/x-pkcs12")},
            data={"senha": SENHA.decode(), "apelido": "a1"},
            headers=cabecalho,
        )

        # Força o parâmetro "confirmado em fonte oficial" — é o que faz o bloqueio valer.
        registro = (await sessao_db.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one()
        config_reg = (
            await sessao_db.execute(
                select(TenantFiscalConfig).where(TenantFiscalConfig.tenant_id == registro.id)
            )
        ).scalar_one()
        if config_extra.get("confirmar", True):
            from datetime import UTC, datetime

            config_reg.aderente_confirmado_em = datetime.now(UTC)
            config_reg.aderente_fonte = "teste"
        await sessao_db.commit()
        return tenant

    async def test_mei_em_municipio_nao_aderente_emite_pelo_nacional(
        self, cliente, sessao_db
    ) -> None:
        """E0039, exceção 1: o parâmetro confirmado "não aderente" não barra o MEI."""
        tenant = await self._preparar(
            cliente, sessao_db, "rota-mei", simples_nacional=True, optante_mei=True
        )

        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "rota-mei-0001",
                "valor": "10.00",
                "descricao": "Servico",
                "competencia": "2026-10",
                "data_competencia": "2026-10-30",
            },
            headers={"X-API-Key": tenant["api_key"]},
        )

        assert resposta.status_code == 201, resposta.text

    async def test_municipio_nao_aderente_bloqueia_emissao(self, cliente, sessao_db) -> None:
        tenant = await self._preparar(cliente, sessao_db, "rota-bloq")

        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "rota-0001",
                "valor": "10.00",
                "descricao": "Servico",
                "competencia": "2026-10",
                "data_competencia": "2026-10-30",
            },
            headers={"X-API-Key": tenant["api_key"]},
        )

        # Não aderente vai para a rota municipal ABRASF 2.04; sem o município no registro, recusa com
        # código estável e a pendência — nunca cai no nacional.
        assert resposta.status_code == 422, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "NFSE_MUNICIPIO_SEM_REGISTRO"
        assert "municipios_nfse" in corpo["detail"]
        assert corpo["pendencia"]

    async def test_simples_em_2026_11_passa(self, cliente, sessao_db) -> None:
        tenant = await self._preparar(cliente, sessao_db, "rota-simples", simples_nacional=True)

        resposta = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "rota-0002",
                "valor": "10.00",
                "descricao": "Servico",
                "competencia": "2026-11",
                "data_competencia": "2026-11-28",
            },
            headers={"X-API-Key": tenant["api_key"]},
        )

        assert resposta.status_code == 201, resposta.text

    async def test_bloqueio_de_um_tenant_nao_afeta_outro(self, cliente, sessao_db) -> None:
        bloqueado = await self._preparar(cliente, sessao_db, "rota-x")
        liberado = await self._preparar(cliente, sessao_db, "rota-y", simples_nacional=True)

        negado = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "rota-0003",
                "valor": "10.00",
                "descricao": "Servico",
                "competencia": "2026-10",
                "data_competencia": "2026-10-30",
            },
            headers={"X-API-Key": bloqueado["api_key"]},
        )
        aceito = await cliente.post(
            "/v1/emissoes",
            json={
                "idempotency_key": "rota-0004",
                "valor": "10.00",
                "descricao": "Servico",
                "competencia": "2026-11",
                "data_competencia": "2026-11-28",
            },
            headers={"X-API-Key": liberado["api_key"]},
        )

        assert negado.status_code == 422
        assert aceito.status_code == 201, aceito.text
