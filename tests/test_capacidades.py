"""Capability API por documento, UF e ambiente (V7 §10.4).

O que se prova:

- a resposta de cada modelo é a matriz de capacidades (`scripts/matriz.py`), célula a célula e na mesma ordem: a
  rota não tem lista própria, e divergência da matriz reprova o teste;
- `estado` separa o que o motor oferece (`implementado`), o que espera de fora (`dependencia_externa`, com a
  dependência nomeada) e o que o autorizador dispensa (`nao_aplicavel`, com a fonte);
- `data/capacidades.json` é regenerável da matriz e o `--check` reprova arquivo defasado;
- com `uf` e `ambiente`, `servicos_registrados` vem do registro de serviços e `credenciamento` do roteiro da UF;
- modelo, UF e ambiente fora do catálogo são 422; sem credencial é 401.
"""

from __future__ import annotations

import json
from enum import StrEnum

import pytest
from app import capacidades
from app.db.models.webservice_sefaz import ServicoSefaz, WebserviceSefaz
from scripts import gerar_capacidades
from scripts.gerar_capacidades import DOCUMENTOS
from scripts.matriz import CELULAS

from tests.nfe_comum import tenant_com_escopo

#: Reimplementação independente da regra de estado: a rota não pode ser a sua própria oráculo.
_ESPERADO = {
    ("NOT_APPLICABLE", "NONE"): "nao_aplicavel",
    ("IMPLEMENTED", "NONE"): "implementado",
    ("IMPLEMENTED", "CERTIFICADO_A1"): "implementado",
    ("IN_PROGRESS", "NONE"): "em_andamento",
    ("IMPLEMENTATION_PENDING", "NONE"): "em_andamento",
    ("NOT_STARTED", "NONE"): "nao_iniciado",
    ("NOT_STARTED", "CREDENCIAMENTO"): "dependencia_externa",
    ("IMPLEMENTATION_PENDING", "CREDENCIAMENTO"): "dependencia_externa",
}


@pytest.fixture
async def cabecalho(cliente):
    return (await tenant_com_escopo(cliente))["cabecalho"]


def _estado_esperado(implementacao: str, dependencia: str) -> str:
    if implementacao == "NOT_APPLICABLE":
        return "nao_aplicavel"
    if implementacao == "IMPLEMENTED":
        return "implementado"
    if dependencia != "NONE":
        return "dependencia_externa"
    return "nao_iniciado" if implementacao == "NOT_STARTED" else "em_andamento"


class TestEstado:
    @pytest.mark.parametrize(("par", "estado"), list(_ESPERADO.items()))
    def test_estado_por_implementacao_e_dependencia(self, par, estado) -> None:
        assert capacidades.estado_de(*par) == estado == _estado_esperado(*par)


class TestMatriz:
    @pytest.mark.parametrize("modelo", list(DOCUMENTOS))
    async def test_resposta_e_a_matriz_celula_a_celula(self, cliente, cabecalho, modelo) -> None:
        resposta = await cliente.get(f"/v1/capacidades?modelo={modelo}", headers=cabecalho)
        assert resposta.status_code == 200, resposta.text
        (documento,) = resposta.json()["documentos"]
        esperadas = [c for c in CELULAS if c.documento == DOCUMENTOS[modelo]]
        assert documento["nome"] == DOCUMENTOS[modelo]
        assert len(documento["operacoes"]) == len(esperadas) > 0
        for operacao, celula in zip(documento["operacoes"], esperadas, strict=True):
            assert operacao["capacidade"] == celula.capacidade
            assert operacao["escopo"] == {k: v for k, v in vars(celula.escopo).items() if v}
            assert operacao["implementacao"] == str(celula.implementacao)
            assert operacao["validacao"] == str(celula.validacao)
            assert operacao["dependencia"] == str(celula.dependencia)
            assert operacao["evidencia"] == celula.evidencia
            assert operacao["fonte"] == celula.fonte
            assert operacao["nota"] == celula.nota
            assert operacao["estado"] == _estado_esperado(
                str(celula.implementacao), str(celula.dependencia)
            )
        assert sum(documento["resumo"].values()) == len(esperadas)

    async def test_sem_modelo_devolve_todos_os_documentos(self, cliente, cabecalho) -> None:
        corpo = (await cliente.get("/v1/capacidades", headers=cabecalho)).json()
        assert [d["modelo"] for d in corpo["documentos"]] == list(DOCUMENTOS)
        arquivo = json.loads(gerar_capacidades.SAIDA.read_text(encoding="utf-8"))
        assert corpo["fonte"] == arquivo["fonte"] == capacidades.fonte()
        assert corpo["uf"] is None and corpo["ambiente"] is None

    async def test_os_tres_estados_da_missao_aparecem_com_dependencia_e_fonte(
        self, cliente, cabecalho
    ) -> None:
        corpo = (await cliente.get("/v1/capacidades", headers=cabecalho)).json()
        operacoes = [o for d in corpo["documentos"] for o in d["operacoes"]]
        por_estado = {
            estado: [o for o in operacoes if o["estado"] == estado]
            for estado in capacidades.ESTADOS
        }
        assert por_estado["implementado"]
        assert por_estado["dependencia_externa"]
        assert all(o["dependencia"] != "NONE" for o in por_estado["dependencia_externa"])
        assert por_estado["nao_aplicavel"]
        assert all(o["fonte"] for o in por_estado["nao_aplicavel"]), "N/A sem fonte"


class TestArquivoGerado:
    def test_enums_da_matriz_sao_strenum_e_o_arquivo_traz_o_valor(self) -> None:
        for celula in CELULAS:
            for campo in (celula.implementacao, celula.validacao, celula.dependencia):
                assert isinstance(campo, StrEnum) and str(campo) == campo.value

    def test_arquivo_versionado_e_a_matriz(self) -> None:
        versionado = json.loads(gerar_capacidades.SAIDA.read_text(encoding="utf-8"))
        assert gerar_capacidades.montar() == versionado
        assert gerar_capacidades.principal(["--check"]) == 0

    def test_check_reprova_arquivo_defasado_ou_ausente(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.setattr(gerar_capacidades, "SAIDA", tmp_path / "capacidades.json")
        assert gerar_capacidades.principal(["--check"]) == 1
        assert "defasado" in capsys.readouterr().err
        assert gerar_capacidades.principal([]) == 0
        assert gerar_capacidades.principal(["--check"]) == 0
        (tmp_path / "capacidades.json").write_text("{}", encoding="utf-8")
        assert gerar_capacidades.principal(["--check"]) == 1

    def test_celula_nova_na_matriz_faz_o_check_reprovar(self, monkeypatch) -> None:
        monkeypatch.setattr(gerar_capacidades, "CELULAS", CELULAS[1:])
        assert gerar_capacidades.principal(["--check"]) == 1


class TestRecorte:
    async def _semear(self, sessao_db) -> None:
        for servico in (ServicoSefaz.NFE_AUTORIZACAO, ServicoSefaz.NFE_STATUS):
            sessao_db.add(
                WebserviceSefaz(
                    uf="GO",
                    modelo="55",
                    ambiente="2",
                    servico=servico,
                    url="https://homologacao.sefaz.invalida/nfe/ws",
                    versao_soap="1.2",
                    fonte_url="https://www.nfe.fazenda.gov.br/portal/",
                )
            )
        await sessao_db.commit()

    async def test_servicos_registrados_por_modelo_uf_e_ambiente(
        self, cliente, cabecalho, sessao_db
    ) -> None:
        await self._semear(sessao_db)

        async def consulta(modelo: str, uf: str, ambiente: str) -> dict:
            resposta = await cliente.get(
                f"/v1/capacidades?modelo={modelo}&uf={uf}&ambiente={ambiente}", headers=cabecalho
            )
            assert resposta.status_code == 200, resposta.text
            return resposta.json()["documentos"][0]

        assert (await consulta("55", "GO", "homologacao"))["servicos_registrados"] == [
            "NFeAutorizacao",
            "NFeStatusServico",
        ]
        assert (await consulta("55", "go", "producao"))["servicos_registrados"] == []
        assert (await consulta("65", "GO", "homologacao"))["servicos_registrados"] == []
        assert (await consulta("55", "SP", "homologacao"))["servicos_registrados"] == []
        assert (await consulta("nfse-nacional", "GO", "homologacao"))[
            "servicos_registrados"
        ] is None

    async def test_nfcom_e_documento_de_sefaz_com_os_servicos_do_catalogo(
        self, cliente, cabecalho, sessao_db
    ) -> None:
        from tests.nfcom_comum import cadastrar_endpoints

        await cadastrar_endpoints(sessao_db)
        resposta = await cliente.get(
            "/v1/capacidades?modelo=62&uf=RS&ambiente=homologacao", headers=cabecalho
        )

        assert resposta.status_code == 200, resposta.text
        documento = resposta.json()["documentos"][0]
        assert documento["nome"] == "NFCom (62)"
        assert documento["servicos_registrados"] == [
            "NFComConsulta",
            "NFComRecepcao",
            "NFComRecepcaoEvento",
            "NFComStatusServico",
        ]
        assert documento["credenciamento"] is None, "o roteiro de credenciamento não cobre a NFCom"
        por_capacidade = {o["capacidade"]: o["estado"] for o in documento["operacoes"]}
        assert por_capacidade["inutilização"] == "nao_aplicavel"
        assert por_capacidade["transmissão"] == "implementado"
        assert por_capacidade["contingência"] == "implementado"

    async def test_nf3e_e_documento_de_sefaz_com_servicos_registrados(
        self, cliente, cabecalho, sessao_db
    ) -> None:
        """A NF3e (66) tem endpoints em `webservices_sefaz`: o recorte por UF e ambiente vale para ela."""
        for servico in (ServicoSefaz.NF3E_RECEPCAO_SINC, ServicoSefaz.NF3E_CONSULTA):
            sessao_db.add(
                WebserviceSefaz(
                    uf="MG",
                    modelo="66",
                    ambiente="2",
                    servico=servico,
                    url="https://homologacao.sefaz.invalida/nf3e/ws",
                    versao_soap="1.2",
                    fonte_url="https://dfe-portal.svrs.rs.gov.br/NF3E/Servicos",
                )
            )
        await sessao_db.commit()
        resposta = await cliente.get(
            "/v1/capacidades?modelo=66&uf=MG&ambiente=homologacao", headers=cabecalho
        )
        assert resposta.status_code == 200, resposta.text
        (documento,) = resposta.json()["documentos"]
        assert documento["nome"] == "NF3e (66)"
        assert documento["servicos_registrados"] == ["NF3eConsulta", "NF3eRecepcaoSinc"]
        assert documento["credenciamento"] is None, "sem roteiro de credenciamento da NF3e na fonte"

    async def test_sem_uf_ou_sem_ambiente_nao_ha_recorte(
        self, cliente, cabecalho, sessao_db
    ) -> None:
        await self._semear(sessao_db)
        so_uf = (await cliente.get("/v1/capacidades?modelo=55&uf=GO", headers=cabecalho)).json()
        assert so_uf["documentos"][0]["servicos_registrados"] is None
        assert so_uf["documentos"][0]["credenciamento"]["status"] == "CONFERIDO"
        sem_uf = (await cliente.get("/v1/capacidades?modelo=55", headers=cabecalho)).json()
        assert sem_uf["documentos"][0]["credenciamento"] is None

    async def test_credenciamento_da_uf_por_modelo(self, cliente, cabecalho) -> None:
        corpo = (await cliente.get("/v1/capacidades?uf=PR", headers=cabecalho)).json()
        por_modelo = {d["modelo"]: d["credenciamento"] for d in corpo["documentos"]}
        assert por_modelo["55"] == {"status": "A_CONFIRMAR", "conferido": False}
        assert por_modelo["58"] is None, "PR não tem roteiro para MDF-e na fonte"
        assert por_modelo["67"] is None and por_modelo["nfse-nacional"] is None

    @pytest.mark.parametrize(
        "consulta",
        ["modelo=99", "uf=ZZ", "uf=G", "ambiente=teste"],
    )
    async def test_filtro_fora_do_catalogo_e_422(self, cliente, cabecalho, consulta) -> None:
        resposta = await cliente.get(f"/v1/capacidades?{consulta}", headers=cabecalho)
        assert resposta.status_code == 422

    async def test_modelo_e_uf_invalidos_usam_o_codigo_do_catalogo(
        self, cliente, cabecalho
    ) -> None:
        for consulta in ("modelo=99", "uf=ZZ"):
            resposta = await cliente.get(f"/v1/capacidades?{consulta}", headers=cabecalho)
            assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_sem_credencial_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/capacidades")).status_code == 401
