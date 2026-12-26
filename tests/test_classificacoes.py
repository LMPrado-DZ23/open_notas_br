"""Testes do catálogo de classificação tributária (cClassTrib).

O teste central é o do versionamento: o mesmo código tem descrição diferente em
anos diferentes no catálogo oficial. Se o produto deduplicasse por código,
validaria nota de 2026 contra a classificação de 2027 — erro silencioso.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from app.tax import classificacoes


class TestCarregamento:
    def test_catalogo_nao_esta_vazio(self) -> None:
        assert len(classificacoes.todas()) > 100

    def test_metadados_declaram_a_fonte(self) -> None:
        meta = classificacoes.metadados()
        assert "calculadora" in (meta["fonte"] or "").lower()
        assert meta["total"] == len(classificacoes.todas())
        assert meta["codigos_distintos"] is not None
        assert meta["codigos_distintos"] < meta["total"]

    def test_codigos_tem_seis_digitos(self) -> None:
        assert all(len(c.codigo) == 6 and c.codigo.isdigit() for c in classificacoes.todas())

    def test_todas_tem_descricao(self) -> None:
        assert all(c.descricao.strip() for c in classificacoes.todas())


class TestVersionamento:
    def test_codigo_reutilizado_entre_versoes(self) -> None:
        # O SQL oficial tem 000001 em 2026 e em 2027, com descrições diferentes.
        ocorrencias = [c for c in classificacoes.todas() if c.codigo == "000001"]
        assert len(ocorrencias) >= 2
        descricoes = {c.descricao for c in ocorrencias}
        assert len(descricoes) >= 2, "o código deve reaparecer com descrição distinta"

    def test_busca_por_ano_respeita_vigencia(self) -> None:
        de_2026 = classificacoes.buscar("000001", quando=date(2026, 6, 1))
        de_2027 = classificacoes.buscar("000001", quando=date(2027, 6, 1))

        assert de_2026 is not None and de_2027 is not None
        assert de_2026.descricao != de_2027.descricao
        assert de_2026.inicio_vigencia < de_2027.inicio_vigencia

        # `vigente_em` é só o intervalo declarado; a substituição por versão mais
        # nova é resolvida em `vigentes_em`. Em 2027, o código deve vir da versão
        # de 2027, e não da de 2026.
        vigentes_2027 = {c.codigo: c for c in classificacoes.vigentes_em(date(2027, 6, 1))}
        assert vigentes_2027["000001"].descricao == de_2027.descricao
        assert vigentes_2027["000001"].descricao != de_2026.descricao

    def test_sem_ano_devolve_a_mais_recente(self) -> None:
        sem_ano = classificacoes.buscar("000001")
        com_ano = classificacoes.buscar("000001", quando=date(2027, 6, 1))
        assert sem_ano is not None and com_ano is not None
        assert sem_ano.inicio_vigencia == com_ano.inicio_vigencia

    def test_vigentes_em_2026_nao_incluem_2027(self) -> None:
        vigentes = classificacoes.vigentes_em(date(2026, 6, 1))
        assert vigentes
        assert all(c.inicio_vigencia <= "2026-06-01" for c in vigentes)

    def test_vigencia_com_fim(self) -> None:
        encerradas = [c for c in classificacoes.todas() if c.fim_vigencia]
        if encerradas:
            amostra = encerradas[0]
            assert not amostra.vigente_em(date(2100, 1, 1))

    def test_uma_versao_por_codigo_na_data(self) -> None:
        vigentes = classificacoes.vigentes_em(date(2026, 6, 1))
        codigos = [c.codigo for c in vigentes]
        assert len(codigos) == len(set(codigos)), "não pode haver duas versões do mesmo código"


class TestBusca:
    def test_busca_por_codigo(self) -> None:
        achada = classificacoes.buscar("000001")
        assert achada is not None
        assert achada.codigo == "000001"

    def test_codigo_inexistente(self) -> None:
        assert classificacoes.buscar("999999") is None

    def test_pesquisa_por_texto(self) -> None:
        achadas = classificacoes.pesquisar("tributadas integralmente", limite=10)
        assert achadas
        assert any("integralmente" in c.descricao.lower() for c in achadas)

    def test_pesquisa_vazia_lista_o_catalogo(self) -> None:
        assert len(classificacoes.pesquisar("", limite=5)) == 5

    def test_limite_e_respeitado(self) -> None:
        assert len(classificacoes.pesquisar("", limite=3)) == 3


#: Estado final da calculadora 1.7.3 (commit 0d4b073, B0001 + V0002..V0074), medido em 2026-12-11
#: reaplicando todas as migrações em SQLite. Antes o catálogo vinha só do B0001: 168/155.
PROCEDENCIA_ESPERADA = {
    "repositorio": "https://github.com/ReceitaFederal/calculadora-rtc-regime-regular",
    "commit": "0d4b073da96db8d015e50736d1552bbc7623224e",
    "versao": "1.7.3",
    "ultima_migracao": "V0074__ajustes_vigencia_cindop.sql",
    "migracoes_aplicadas": 73,
}

#: Códigos que as migrações excluíram (000011) ou renumeraram (os demais).
REMOVIDOS = ("000011", "200450", "220004", "510002", "810002", "810003", "810004")

#: Amostra dos 39 códigos que só existem depois das migrações.
NOVOS = ("200050", "221002", "400002", "410037", "515001", "550029", "620007", "811001", "820009")


class TestCatalogoAtualizado:
    """O JSON precisa refletir o banco depois das migrações, não o arquivo-base."""

    def test_procedencia_registrada(self) -> None:
        bruto = json.loads(classificacoes.CAMINHO_DADOS.read_text(encoding="utf-8"))
        procedencia = bruto["procedencia"]
        assert {k: procedencia[k] for k in PROCEDENCIA_ESPERADA} == PROCEDENCIA_ESPERADA

    def test_metadados_batem_com_o_conteudo(self) -> None:
        bruto = json.loads(classificacoes.CAMINHO_DADOS.read_text(encoding="utf-8"))
        linhas = bruto["classificacoes"]
        assert bruto["total"] == len(linhas)
        assert bruto["codigos_distintos"] == len({r["codigo"] for r in linhas})

    def test_nao_ha_duas_versoes_com_mesmo_codigo_e_inicio(self) -> None:
        # `_versao_na_data` escolhe por início de vigência; empate não teria ordem.
        chaves = [(c.codigo, c.inicio_vigencia) for c in classificacoes.todas()]
        assert len(chaves) == len(set(chaves))

    def test_totais_do_estado_final(self) -> None:
        meta = classificacoes.metadados()
        assert (meta["total"], meta["codigos_distintos"]) == (202, 187)

    @pytest.mark.parametrize("codigo", REMOVIDOS)
    def test_codigo_removido_nao_vale_em_data_nenhuma(self, codigo: str) -> None:
        assert classificacoes.buscar(codigo) is None
        for quando in (date(2026, 6, 1), date(2027, 6, 1)):
            assert classificacoes.buscar(codigo, quando=quando) is None
            assert codigo not in {c.codigo for c in classificacoes.vigentes_em(quando)}

    @pytest.mark.parametrize("codigo", NOVOS)
    def test_codigo_novo_esta_no_catalogo(self, codigo: str) -> None:
        assert classificacoes.buscar(codigo, quando=date(2026, 6, 1)) is not None

    @pytest.mark.parametrize("codigo", ["220001", "220002", "220003"])
    def test_codigo_encerrado_nao_vale_depois_do_fim(self, codigo: str) -> None:
        # Vigência oficial 2026-01-01 a 2026-01-01: vale só no primeiro dia. Fonte: V0036 da
        # calculadora (`SET CLTR_FIM_VIGENCIA = '2026-01-01' WHERE CLTR_ID IN (64, 65, 66)`) e a
        # tabela SVRS (`DthFimVig` 2026-01-01T00:00:00). O fim é inclusivo: a própria calculadora
        # consulta `:data BETWEEN CLTR_INICIO_VIGENCIA AND COALESCE(CLTR_FIM_VIGENCIA, :data)`
        # (ClassificacaoTributariaRepository), e BETWEEN inclui as duas pontas.
        assert classificacoes.buscar(codigo, quando=date(2026, 1, 1)) is not None
        assert classificacoes.buscar(codigo, quando=date(2026, 1, 2)) is None
        assert codigo not in {c.codigo for c in classificacoes.vigentes_em(date(2026, 6, 1))}


#: Tabela cClassTrib do portal DF-e da SVRS, coletada em 2026-12-03 (sha256 em
#: `sources/manifest.yaml`, id `F-INS-tabelas-e-informes-cclasstrib-cst-ibs-cbs-svrs`).
TABELA_SVRS = (
    Path(__file__).resolve().parents[1]
    / "sources/oficiais/insumos-2026-12-03/tabelas-e-informes/tabelas/cClassTrib-CST-IBS-CBS-svrs.json"
)


@pytest.fixture(scope="module")
def svrs() -> dict[str, str]:
    """Código -> data-fim (AAAA-MM-DD ou vazio) na tabela da SVRS."""
    dados = json.loads(TABELA_SVRS.read_text(encoding="utf-8"))
    return {
        item["CodClassTrib"]: (item.get("DthFimVig") or "")[:10]
        for cst in dados
        for item in cst["ClassificacoesTributarias"]
    }


class TestContraprovaSvrs:
    """Segunda fonte oficial, independente da calculadora: a tabela publicada pela SVRS.

    A calculadora tem códigos que a SVRS não lista (versões de 2027, por exemplo), então a
    conferência é de inclusão: todo código da SVRS precisa existir no catálogo, com a mesma
    data-fim. O catálogo lido só do B0001 falhava aqui em 39 códigos.
    """

    def test_todo_codigo_da_svrs_esta_no_catalogo(self, svrs: dict[str, str]) -> None:
        catalogo = {c.codigo for c in classificacoes.todas()}
        assert len(svrs) == 173
        assert sorted(set(svrs) - catalogo) == []

    def test_fim_de_vigencia_bate_com_a_svrs(self, svrs: dict[str, str]) -> None:
        encerrados = {codigo: fim for codigo, fim in svrs.items() if fim}
        assert encerrados == {
            c.codigo: c.fim_vigencia for c in classificacoes.todas() if c.fim_vigencia
        }


class TestCargaRecusaDuplicidade:
    def test_mesmo_codigo_e_inicio_duas_vezes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        linha = {"codigo": "000001", "inicio_vigencia": "2026-01-01"}
        arquivo = tmp_path / "catalogo.json"
        arquivo.write_text(
            json.dumps(
                {
                    "classificacoes": [
                        {**linha, "id": "1", "descricao": "uma"},
                        {**linha, "id": "2", "descricao": "outra"},
                    ]
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(classificacoes, "CAMINHO_DADOS", arquivo)
        classificacoes._carregar.cache_clear()
        try:
            with pytest.raises(classificacoes.CatalogoInvalido, match=r"000001.*2026-01-01"):
                classificacoes.todas()
        finally:
            classificacoes._carregar.cache_clear()


class TestSubstituicaoComFim:
    """Versão nova que substitui a antiga e depois é encerrada não ressuscita a antiga.

    No catálogo, a versão antiga não recebe data-fim quando a nova entra: a substituição é
    implícita. Se a nova for encerrada, filtrar só por intervalo devolveria a antiga, sem
    data-fim, como se ainda valesse — o código voltaria a ser aceito depois do fim.
    """

    @pytest.fixture
    def catalogo(self, monkeypatch: pytest.MonkeyPatch) -> None:
        antiga = classificacoes.Classificacao(
            id="1", codigo="123456", descricao="antiga", inicio_vigencia="2026-01-01"
        )
        nova = classificacoes.Classificacao(
            id="2",
            codigo="123456",
            descricao="nova",
            inicio_vigencia="2027-01-01",
            fim_vigencia="2027-06-30",
        )
        monkeypatch.setattr(classificacoes, "_carregar", lambda: (antiga, nova))

    @pytest.mark.usefixtures("catalogo")
    def test_buscar_depois_do_fim_da_versao_nova(self) -> None:
        assert classificacoes.buscar("123456", quando=date(2026, 6, 1)).descricao == "antiga"
        assert classificacoes.buscar("123456", quando=date(2027, 3, 1)).descricao == "nova"
        assert classificacoes.buscar("123456", quando=date(2027, 8, 1)) is None

    @pytest.mark.usefixtures("catalogo")
    def test_vigentes_em_depois_do_fim_da_versao_nova(self) -> None:
        assert classificacoes.vigentes_em(date(2027, 8, 1)) == ()
        assert [c.descricao for c in classificacoes.vigentes_em(date(2027, 3, 1))] == ["nova"]


class TestEndpoints:
    async def test_listar_classificacoes(self, cliente, tenant_autenticado) -> None:
        resposta = await cliente.get(
            "/v1/tax/classificacoes?limite=5", headers={"X-API-Key": tenant_autenticado}
        )
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert len(corpo) == 5
        assert {"codigo", "descricao"} <= set(corpo[0])

    async def test_filtrar_por_ano(self, cliente, tenant_autenticado) -> None:
        resposta = await cliente.get(
            "/v1/tax/classificacoes?ano=2026&busca=000001",
            headers={"X-API-Key": tenant_autenticado},
        )
        assert resposta.status_code == 200
        corpo = resposta.json()
        assert corpo
        assert all(item["inicio_vigencia"] <= "2026-12-31" for item in corpo)

    async def test_obter_por_codigo_com_ano(self, cliente, tenant_autenticado) -> None:
        resposta = await cliente.get(
            "/v1/tax/classificacoes/000001?ano=2027",
            headers={"X-API-Key": tenant_autenticado},
        )
        assert resposta.status_code == 200
        assert resposta.json()["codigo"] == "000001"

    async def test_catalogo_metadados(self, cliente, tenant_autenticado) -> None:
        resposta = await cliente.get(
            "/v1/tax/classificacoes/catalogo", headers={"X-API-Key": tenant_autenticado}
        )
        assert resposta.status_code == 200
        assert resposta.json()["total"] > 100

    async def test_codigo_inexistente_da_404(self, cliente, tenant_autenticado) -> None:
        resposta = await cliente.get(
            "/v1/tax/classificacoes/999999", headers={"X-API-Key": tenant_autenticado}
        )
        assert resposta.status_code == 404

    async def test_exige_credencial(self, cliente) -> None:
        assert (await cliente.get("/v1/tax/classificacoes")).status_code == 401

    @pytest.mark.parametrize("ano", [-1, 0, 10000, 99999])
    @pytest.mark.parametrize("rota", ["", "/000001"])
    async def test_ano_fora_do_calendario_e_422(
        self, cliente, tenant_autenticado, rota: str, ano: int
    ) -> None:
        resposta = await cliente.get(
            f"/v1/tax/classificacoes{rota}?ano={ano}", headers={"X-API-Key": tenant_autenticado}
        )
        assert resposta.status_code == 422, resposta.text


@pytest.fixture
async def tenant_autenticado(cliente) -> str:
    """API key de um tenant novo, para rotas que exigem credencial."""
    resposta = await cliente.post(
        "/v1/tenants", json={"slug": "catalogo-teste", "nome": "Catálogo Teste LTDA"}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()["api_key"]
