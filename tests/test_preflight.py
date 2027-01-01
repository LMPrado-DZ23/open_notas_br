"""Preflight e onboarding por UF e município (V7 §10.3, ADR 0016).

`GET /v2/preflight` diz, para a empresa e o documento pretendidos, o que falta: certificado, CSC, credenciamento,
cadastro municipal, série e ambiente. Prova, pela rota real e PostgreSQL real:

1. as UFs com confirmação oficial pendente (RJ, SE, RR, AL, AP, PA e PB) aparecem pendentes, nunca prontas;
2. cada pré-requisito que o motor enxerga troca de `falta` para `ok` quando é cumprido (certificado, CSC, CSRT,
   configuração fiscal, credencial municipal), e o que ele não enxerga vai como `acao_externa`, com a fonte;
3. a rota é só leitura: não reserva número.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.cadastro import credenciamento, municipios
from app.core.config import Settings, get_settings
from app.core.ufs import siglas
from app.db.models.consumidor import Empresa, Estabelecimento
from app.db.models.credencial_municipal import CredencialMunicipalTenant
from app.db.models.municipio import MunicipioNFSe, ProvedorNFSe
from app.db.models.tenant import TenantCertificate, TenantFiscalConfig
from app.nfe import numeracao
from app.nfse import emissao_municipal
from sqlalchemy import select, update

from tests.apoio_abrasf204 import URL_FICTICIA
from tests.apoio_emissao_municipal import EXTRA_MUNICIPAL
from tests.consumidor_comum import CORPO_NFSE, preparar_emissao_nfse
from tests.nfe_comum import habilitar_producao, tenant_com_escopo

CNPJ = "11222333000181"
PENDENTES = ("RJ", "SE", "RR", "AL", "AP", "PA", "PB")
GOIANIA, FORTALEZA, SEM_PAR = "5208707", "2304400", "5203500"
CSC = {"uf": "GO", "ambiente": "homologacao", "id_token": "1", "csc": "A" * 16}
RT = {"cnpj": CNPJ, "contato": "Contato", "email": "rt@exemplo.invalid", "fone": "62999990000"}


async def _preflight(cliente, cab: dict, **params) -> dict:
    resposta = await cliente.get("/v2/preflight", params={"cnpj": CNPJ, **params}, headers=cab)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


async def _empresa(sessao_db, tenant_id: str, raiz: str = CNPJ[:8]) -> None:
    """Empresa (CNPJ raiz) do tenant: é o que torna o CNPJ emitente dele antes de existir certificado."""
    sessao_db.add(Empresa(tenant_id=uuid.UUID(tenant_id), cnpj_raiz=raiz, nome="Empresa"))
    await sessao_db.commit()


def _itens(saida: dict) -> dict[str, dict]:
    return {item["item"]: item for item in saida["itens"]}


def _situacao(saida: dict, item: str) -> str:
    return _itens(saida)[item]["situacao"]


# ------------------------------------------------------------------------------- dados versionados


class TestDadosVersionados:
    def test_toda_uf_tem_um_tipo_de_credenciamento_e_as_pendentes_sao_as_da_fonte(self) -> None:
        tipos = {uf: credenciamento.credenciamento_nfe(uf)[0] for uf in siglas()}
        assert len(tipos) == 27
        pendentes = {uf for uf, tipo in tipos.items() if tipo == "pendente_confirmacao_oficial"}
        assert pendentes == set(PENDENTES)
        assert credenciamento.credenciamento_nfe("sc")[1], "SC leva a nota da fonte"

    def test_uf_desconhecida_nao_tem_tipo(self) -> None:
        with pytest.raises(credenciamento.UfSemRoteiro):
            credenciamento.credenciamento_nfe("XX")

    def test_csrt_so_e_exigido_no_pr_e_no_modelo_55(self) -> None:
        assert credenciamento.csrt_exigido("pr", "55")
        assert credenciamento.csrt_exigido("PR", "65") is None
        assert credenciamento.csrt_exigido("GO", "55") is None

    def test_municipio_por_ibge_casa_sem_acento_e_nao_adivinha(self, monkeypatch) -> None:
        monkeypatch.setattr(municipios, "_equivalencias", dict)
        assert municipios.por_ibge(GOIANIA).nome == "GOIANIA"
        assert municipios.por_ibge(SEM_PAR) is None, "grafia divergente na planilha: sem par seguro"
        assert municipios.por_ibge("0000000") is None


# ------------------------------------------------------------------------------- NF-e e NFC-e


class TestUf:
    async def test_nfe_em_go_com_a1_fica_pronta(self, cliente, tenant_pronto, sessao_db) -> None:
        saida = await _preflight(
            cliente, tenant_pronto["cabecalho"], modelo="nfe", ambiente="homologacao", uf="go"
        )
        assert saida["pronto"] is True and saida["uf"] == "GO"
        itens = _itens(saida)
        assert [i["item"] for i in saida["itens"]] == [
            "ambiente",
            "certificado",
            "credenciamento",
            "csc",
            "responsavel_tecnico",
            "serie",
        ]
        assert itens["certificado"]["situacao"] == "ok"
        assert itens["credenciamento"]["situacao"] == "acao_externa"
        assert itens["credenciamento"]["fonte"].endswith("CREDENCIAMENTO-UF-E-MUNICIPIOS.md")
        assert itens["csc"]["situacao"] == "nao_se_aplica"
        assert itens["responsavel_tecnico"]["situacao"] == "opcional"
        assert "próximo número 1" in itens["serie"]["detalhe"]
        tenant_id = uuid.UUID(tenant_pronto["tenant"]["id"])
        assert (
            await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2", modelo=55)
            == 1
        ), "preflight não reserva"

    @pytest.mark.parametrize("uf", PENDENTES)
    @pytest.mark.parametrize("modelo", ["nfe", "nfce"])
    async def test_uf_com_confirmacao_oficial_pendente_nao_aparece_pronta(
        self, cliente, tenant_pronto, uf, modelo
    ) -> None:
        saida = await _preflight(
            cliente, tenant_pronto["cabecalho"], modelo=modelo, ambiente="simulacao", uf=uf
        )
        item = _itens(saida)["credenciamento"]
        assert item["situacao"] == "pendente_confirmacao_oficial" and item["bloqueia"] is True
        assert saida["pronto"] is False

    async def test_uf_confirmada_nao_e_pendente(self, cliente, tenant_pronto) -> None:
        saida = await _preflight(
            cliente, tenant_pronto["cabecalho"], modelo="nfe", ambiente="simulacao", uf="SC"
        )
        assert _situacao(saida, "credenciamento") == "acao_externa"
        assert "RICMS/SC" in _itens(saida)["credenciamento"]["detalhe"]

    async def test_nfce_de_sc_depende_da_software_house(self, cliente, tenant_pronto) -> None:
        saida = await _preflight(
            cliente, tenant_pronto["cabecalho"], modelo="nfce", ambiente="simulacao", uf="SC"
        )
        item = _itens(saida)["credenciamento"]
        assert item["situacao"] == "falta" and "D25" in item["detalhe"]

    async def test_csc_nao_se_aplica_ao_qrcode_v3(self, cliente, tenant_pronto) -> None:
        """O v3 (padrão) não usa CSC: sem CSC gravado, o item não falta e a NFC-e está pronta."""
        cab = tenant_pronto["cabecalho"]
        saida = await _preflight(cliente, cab, modelo="nfce", ambiente="homologacao", uf="GO")
        assert _situacao(saida, "csc") == "nao_se_aplica"
        assert "v3" in _itens(saida)["csc"]["detalhe"]
        explicito = await _preflight(
            cliente, cab, modelo="nfce", ambiente="homologacao", uf="GO", versao_qrcode="3"
        )
        assert _situacao(explicito, "csc") == "nao_se_aplica"

    async def test_csc_da_nfce_falta_ate_ser_gravado(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]
        antes = await _preflight(
            cliente, cab, modelo="nfce", ambiente="homologacao", uf="GO", versao_qrcode="2"
        )
        assert (
            _itens(antes)["csc"]["situacao"] == "falta"
            and _itens(antes)["csc"]["dependencia"] == "CSC"
        )
        assert antes["pronto"] is False
        assert (
            await cliente.put("/v2/nfce/credenciais/csc", json=CSC, headers=cab)
        ).status_code == 200
        depois = await _preflight(
            cliente, cab, modelo="nfce", ambiente="homologacao", uf="GO", versao_qrcode="2"
        )
        assert _situacao(depois, "csc") == "ok" and depois["pronto"] is True
        simulado = await _preflight(
            cliente, cab, modelo="nfce", ambiente="simulacao", uf="GO", versao_qrcode="2"
        )
        assert _situacao(simulado, "csc") == "nao_se_aplica"

    async def test_pr_exige_o_grupo_e_o_csrt_na_nfe(self, cliente, tenant_pronto) -> None:
        cab = tenant_pronto["cabecalho"]

        async def responsavel(modelo: str = "nfe") -> dict:
            saida = await _preflight(cliente, cab, modelo=modelo, ambiente="simulacao", uf="PR")
            return _itens(saida)["responsavel_tecnico"]

        assert (await responsavel())["situacao"] == "falta"
        await cliente.put("/v1/me/responsavel-tecnico", json=RT, headers=cab)
        sem_csrt = await responsavel()
        assert sem_csrt["situacao"] == "falta" and sem_csrt["dependencia"] == "CSRT"
        assert (await responsavel("nfce"))["situacao"] == "ok", "no PR o CSRT é só do modelo 55"
        await cliente.put(
            "/v1/me/responsavel-tecnico/csrt",
            json={"uf": "PR", "id_csrt": "01", "csrt": "B" * 20},
            headers=cab,
        )
        pronto = await responsavel()
        assert pronto["situacao"] == "ok" and "com CSRT" in pronto["detalhe"]

    async def test_certificado_ausente_vencido_e_de_outra_raiz(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        sem = await tenant_com_escopo(cliente)
        await _empresa(sessao_db, sem["tenant"]["id"])
        ausente = await _preflight(
            cliente, sem["cabecalho"], modelo="nfe", ambiente="simulacao", uf="GO"
        )
        assert _situacao(ausente, "certificado") == "falta" and ausente["pronto"] is False

        cab = tenant_pronto["cabecalho"]
        await _empresa(sessao_db, tenant_pronto["tenant"]["id"], raiz="11444777")
        outra_raiz = await cliente.get(
            "/v2/preflight",
            params={"cnpj": "11444777000161", "modelo": "nfe", "ambiente": "simulacao", "uf": "GO"},
            headers=cab,
        )
        assert "regra 213" in _itens(outra_raiz.json())["certificado"]["detalhe"]

        await sessao_db.execute(
            update(TenantCertificate).values(valido_ate=datetime.now(UTC) - timedelta(days=1))
        )
        await sessao_db.commit()
        vencido = await _preflight(cliente, cab, modelo="nfe", ambiente="simulacao", uf="GO")
        assert "venceu" in _itens(vencido)["certificado"]["detalhe"]

    async def test_producao_e_simulacao_desligada_bloqueiam(
        self, cliente, tenant_pronto, app_teste
    ) -> None:
        cab = tenant_pronto["cabecalho"]
        producao = await _preflight(cliente, cab, modelo="nfe", ambiente="producao", uf="GO")
        item = _itens(producao)["ambiente"]
        assert item["situacao"] == "falta" and item["dependencia"] == "AUTORIZACAO_DO_DONO"
        app_teste.dependency_overrides[get_settings] = lambda: Settings(
            environment="test", simulacao_fiscal_habilitada=False, nfse_adapter="mock"
        )
        sem_simulacao = await _preflight(cliente, cab, modelo="nfe", ambiente="simulacao", uf="GO")
        assert _situacao(sem_simulacao, "ambiente") == "falta"

    @pytest.mark.parametrize(
        "params",
        [
            {"cnpj": "11222333000180", "modelo": "nfe", "ambiente": "simulacao", "uf": "GO"},
            {"cnpj": CNPJ, "modelo": "nfe", "ambiente": "simulacao"},
            {"cnpj": CNPJ, "modelo": "nfce", "ambiente": "simulacao", "uf": "XX"},
            {"cnpj": CNPJ, "modelo": "nfse", "ambiente": "homologacao"},
            {"cnpj": CNPJ, "modelo": "nfse", "ambiente": "homologacao", "municipio": "0000000"},
            {
                "cnpj": CNPJ,
                "modelo": "nfse",
                "ambiente": "homologacao",
                "municipio": GOIANIA,
                "uf": "SP",
            },
        ],
    )
    async def test_pedido_incoerente_e_422(self, cliente, tenant_pronto, params) -> None:
        resposta = await cliente.get(
            "/v2/preflight", params=params, headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"


class TestEmitente:
    async def test_cnpj_com_mascara_vira_a_forma_canonica_e_fora_da_forma_e_422(
        self, cliente, tenant_pronto
    ) -> None:
        """Máscara e minúscula na entrada viram a forma canônica (NT 2025.001: CNPJ é `[0-9A-Z]{12}[0-9]{2}`);
        o que não tem a forma do CNPJ continua 422."""
        parametros = {"modelo": "nfe", "ambiente": "simulacao", "uf": "GO"}
        mascarado = await cliente.get(
            "/v2/preflight",
            params={"cnpj": "11.222.333/0001-81", **parametros},
            headers=tenant_pronto["cabecalho"],
        )
        assert mascarado.status_code == 200, mascarado.text
        assert mascarado.json()["cnpj"] == "11222333000181"
        for invalido in ("11.222.333/0001-8", "1122233300018A"):
            resposta = await cliente.get(
                "/v2/preflight",
                params={"cnpj": invalido, **parametros},
                headers=tenant_pronto["cabecalho"],
            )
            assert resposta.status_code == 422, invalido

    async def test_cnpj_de_outro_tenant_e_igual_a_cnpj_de_ninguem(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        outro = await tenant_com_escopo(cliente)
        await _empresa(sessao_db, outro["tenant"]["id"], raiz="11444777")
        respostas = [
            await cliente.get(
                "/v2/preflight",
                params={"cnpj": cnpj, "modelo": "nfe", "ambiente": "simulacao", "uf": "GO"},
                headers=tenant_pronto["cabecalho"],
            )
            for cnpj in ("11444777000161", "34028316000103")
        ]
        assert [r.status_code for r in respostas] == [422, 422]
        assert respostas[0].json()["detail"] == respostas[1].json()["detail"]

    async def test_cnpj_do_certificado_gravado_com_pontuacao_e_normalizado(
        self, cliente, tenant_pronto, sessao_db
    ) -> None:
        await sessao_db.execute(update(TenantCertificate).values(cnpj="11.222.333/0001-81"))
        await sessao_db.commit()
        saida = await _preflight(
            cliente, tenant_pronto["cabecalho"], modelo="nfe", ambiente="simulacao", uf="GO"
        )
        assert _situacao(saida, "certificado") == "ok"

    async def test_estabelecimento_e_configuracao_fiscal_tambem_identificam_o_emitente(
        self, cliente, sessao_db
    ) -> None:
        dados = await tenant_com_escopo(cliente)
        cab, tenant_id = dados["cabecalho"], dados["tenant"]["id"]
        filial = "11222333000262"
        sem = await cliente.get(
            "/v2/preflight",
            params={"cnpj": filial, "modelo": "nfe", "ambiente": "simulacao", "uf": "GO"},
            headers=cab,
        )
        assert sem.status_code == 422
        await _empresa(sessao_db, tenant_id)
        empresa = await sessao_db.scalar(select(Empresa.id))
        sessao_db.add(
            Estabelecimento(tenant_id=uuid.UUID(tenant_id), empresa_id=empresa, cnpj=filial)
        )
        await sessao_db.commit()
        await _preflight(cliente, cab, modelo="nfe", ambiente="simulacao", uf="GO", cnpj=filial)
        prestador = "11444777000161"
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": GOIANIA,
                "simples_nacional": False,
                "regime_tributario": 3,
                "cnpj_prestador": prestador,
            },
            headers=cab,
        )
        await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=GOIANIA, cnpj=prestador
        )


# ------------------------------------------------------------------------------- NFS-e por município


class TestMunicipio:
    async def test_nfse_falta_configuracao_ate_cadastrar_o_municipio(
        self, cliente, sessao_db
    ) -> None:
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _empresa(sessao_db, dados["tenant"]["id"])
        antes = await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=GOIANIA
        )
        assert antes["uf"] == "GO" and antes["municipio"] == GOIANIA
        assert [i["item"] for i in antes["itens"]] == [
            "ambiente",
            "certificado",
            "credenciamento",
            "cadastro_municipal",
            "serie",
        ]
        assert _situacao(antes, "credenciamento") == "ok"
        assert _situacao(antes, "cadastro_municipal") == "falta"
        assert _situacao(antes, "serie") == "falta"

        await preparar_emissao_nfse(cliente, cab)
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": GOIANIA,
                "uf": "GO",
                "simples_nacional": False,
                "regime_tributario": 3,
                "serie_dps": "7",
            },
            headers=cab,
        )
        depois = await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=GOIANIA
        )
        assert _situacao(depois, "cadastro_municipal") == "ok"
        assert "série da DPS 7" in _itens(depois)["serie"]["detalhe"]
        assert depois["pronto"] is True

    async def test_municipio_sem_emissor_nacional_e_sem_par_na_planilha(
        self, cliente, tenant_pronto, monkeypatch
    ) -> None:
        monkeypatch.setattr(municipios, "_equivalencias", dict)
        cab = tenant_pronto["cabecalho"]
        fortaleza = await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=FORTALEZA
        )
        assert _situacao(fortaleza, "credenciamento") == "acao_externa"
        sem_par = await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=SEM_PAR
        )
        item = _itens(sem_par)["credenciamento"]
        assert item["situacao"] == "pendente_confirmacao_oficial" and sem_par["pronto"] is False

    async def test_rota_municipal_exige_registro_homologado_e_mecanismo_de_credencial(
        self, cliente, sessao_db, monkeypatch
    ) -> None:
        """Credencial cadastrada não basta: sem mecanismo de envio a emissão recusa, e o preflight diz o mesmo."""
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        tenant_id = uuid.UUID(dados["tenant"]["id"])
        await _empresa(sessao_db, dados["tenant"]["id"])
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": FORTALEZA,
                "uf": "CE",
                "simples_nacional": False,
                "regime_inicio": "2020-01-01",
                "regime_tributario": 3,
            },
            headers=cab,
        )
        await sessao_db.execute(
            update(TenantFiscalConfig).values(
                aderente_confirmado_em=datetime.now(UTC), extra=EXTRA_MUNICIPAL
            )
        )
        await sessao_db.commit()

        async def cadastro() -> dict:
            saida = await _preflight(
                cliente, cab, modelo="nfse", ambiente="homologacao", municipio=FORTALEZA
            )
            return _itens(saida)["cadastro_municipal"]

        sem_registro = await cadastro()
        assert (
            sem_registro["situacao"] == "falta" and sem_registro["codigo"] == "MUNICIPIO_SEM_DRIVER"
        )
        sessao_db.add(
            MunicipioNFSe(
                codigo_ibge=FORTALEZA,
                nome="Fortaleza",
                uf="CE",
                provedor=ProvedorNFSe.ABRASF_2_04,
                homologado=True,
                exige_credencial_municipal=True,
                url_homologacao=URL_FICTICIA,
                fonte_url="https://exemplo.invalid/fonte",
            )
        )
        await sessao_db.commit()
        sessao_db.add(CredencialMunicipalTenant(tenant_id=tenant_id, codigo_ibge=FORTALEZA))
        await sessao_db.commit()

        sem_mecanismo = await cadastro()
        assert sem_mecanismo["situacao"] == "falta" and sem_mecanismo["bloqueia"] is True
        assert sem_mecanismo["dependencia"] == "CREDENCIAL_MUNICIPAL"
        assert "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO" in sem_mecanismo["detalhe"]
        # A emissão, com a mesma configuração, recusa pelo mesmo código (antes do certificado e do número).
        emissao = await cliente.post(
            "/v1/emissoes",
            json={**CORPO_NFSE, "municipio_ibge": FORTALEZA},
            headers={**cab, "Idempotency-Key": f"preflight-{uuid.uuid4().hex[:8]}"},
        )
        assert emissao.json()["codigo"] == "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO", emissao.text

        # Quando o transporte souber enviar a credencial, vale a credencial ativa do tenant.
        monkeypatch.setattr(emissao_municipal, "CREDENCIAL_SUPORTADA", True)
        assert (await cadastro())["situacao"] == "ok"
        await sessao_db.execute(update(CredencialMunicipalTenant).values(ativa=False))
        await sessao_db.commit()
        sem_credencial = await cadastro()
        assert sem_credencial["situacao"] == "falta"
        assert sem_credencial["dependencia"] == "CREDENCIAL_MUNICIPAL"

        # Município que não exige credencial fica pronto sem ela.
        monkeypatch.setattr(emissao_municipal, "CREDENCIAL_SUPORTADA", False)
        await sessao_db.execute(update(MunicipioNFSe).values(exige_credencial_municipal=False))
        await sessao_db.commit()
        assert (await cadastro())["situacao"] == "ok"

        # Declaração do RPS que a configuração não traz: a emissão recusa por ela, e o preflight diz o mesmo.
        sem_incidencia = {k: v for k, v in EXTRA_MUNICIPAL.items() if k != "municipio_incidencia"}
        await sessao_db.execute(update(TenantFiscalConfig).values(extra=sem_incidencia))
        await sessao_db.commit()
        falta = await cadastro()
        assert (falta["situacao"], falta["codigo"]) == ("falta", "PEDIDO_INVALIDO")
        assert "`municipio_incidencia`" in falta["detalhe"]

    @pytest.mark.parametrize("municipal", [False, True])
    async def test_producao_da_nfse_segue_a_trava_da_emissao(
        self, cliente, sessao_db, municipal: bool
    ) -> None:
        """Dizia "não tem habilitação por tenant" até para quem a tinha, no modelo da rota que a emissão usa."""
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _empresa(sessao_db, dados["tenant"]["id"])

        async def ambiente() -> dict[str, Any]:
            corpo = await _preflight(
                cliente, cab, modelo="nfse", ambiente="producao", municipio=GOIANIA
            )
            return _itens(corpo)["ambiente"]

        sem_config = await ambiente()
        assert sem_config["situacao"] == "falta" and "config-fiscal" in sem_config["detalhe"]

        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": GOIANIA,
                "ambiente": "producao",
                "simples_nacional": False,
                "regime_tributario": 3,
            },
            headers=cab,
        )
        await sessao_db.execute(
            update(TenantFiscalConfig)
            .where(TenantFiscalConfig.tenant_id == uuid.UUID(dados["tenant"]["id"]))
            .values(
                aderente_emissor_nacional=not municipal, aderente_confirmado_em=datetime.now(UTC)
            )
        )
        await sessao_db.commit()
        slugs = ["nfse-nacional", "nfse-municipal"]
        certo, outro = reversed(slugs) if municipal else slugs
        await habilitar_producao(sessao_db, dados["tenant"]["id"], outro)
        recusa = await ambiente()
        assert recusa["situacao"] == "falta" and certo in recusa["detalhe"]
        assert recusa["dependencia"] == "AUTORIZACAO_DO_DONO"

        await habilitar_producao(sessao_db, dados["tenant"]["id"], certo)
        assert (await ambiente())["situacao"] == "ok"

    async def test_producao_sem_parametro_confirmado_e_simulacao_da_nfse(
        self, cliente, sessao_db
    ) -> None:
        dados = await tenant_com_escopo(cliente)
        cab = dados["cabecalho"]
        await _empresa(sessao_db, dados["tenant"]["id"])
        await cliente.put(
            "/v1/me/config-fiscal",
            json={
                "municipio_ibge": GOIANIA,
                "ambiente": "producao",
                "simples_nacional": False,
                "regime_tributario": 3,
            },
            headers=cab,
        )
        # Habilitado, e mesmo assim sem rota: o parâmetro municipal não foi confirmado.
        await habilitar_producao(
            sessao_db, dados["tenant"]["id"], "nfse-nacional", "nfse-municipal"
        )
        producao = await _preflight(
            cliente, cab, modelo="nfse", ambiente="producao", municipio=GOIANIA
        )
        ambiente = _itens(producao)["ambiente"]
        assert ambiente["situacao"] == "falta" and "aderente_confirmado_em" in ambiente["detalhe"]
        assert producao["pronto"] is False
        cadastro = _itens(producao)["cadastro_municipal"]
        assert cadastro["situacao"] == "falta" and "aderente_confirmado_em" in cadastro["detalhe"]
        simulacao = await _preflight(
            cliente, cab, modelo="nfse", ambiente="simulacao", municipio=GOIANIA
        )
        assert _situacao(simulacao, "ambiente") == "falta" and simulacao["pronto"] is False


async def test_onb_071_preflight_da_nfse_usa_a_configuracao_da_filial(cliente, sessao_db) -> None:
    """Duas filiais no município: a série é a do CNPJ conferido; sem uma dele, a que não diz o prestador."""
    dados = await tenant_com_escopo(cliente)
    cab = dados["cabecalho"]
    await _empresa(sessao_db, dados["tenant"]["id"])
    filial, terceira = "11222333000262", "11222333000343"
    for prestador, proximo in ((None, 7), (CNPJ, 20), (filial, 30)):
        sessao_db.add(
            TenantFiscalConfig(
                tenant_id=uuid.UUID(dados["tenant"]["id"]),
                municipio_ibge=GOIANIA,
                cnpj_prestador=prestador,
                proximo_numero_dps=proximo,
            )
        )
        await sessao_db.commit()
    for cnpj, proximo in ((CNPJ, 20), (filial, 30), (terceira, 7)):
        saida = await _preflight(
            cliente, cab, modelo="nfse", ambiente="homologacao", municipio=GOIANIA, cnpj=cnpj
        )
        assert f"próximo número {proximo}" in _itens(saida)["serie"]["detalhe"]
