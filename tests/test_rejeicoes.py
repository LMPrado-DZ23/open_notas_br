"""Catálogo de rejeições do autorizador (V7 §10.5): código, causa, ação e se repetir adianta.

O que se prova:

- cada código vem de um PDF oficial versionado em `sources/`, com o SHA-256 conferido contra o arquivo e contra
  `sources/manifest.yaml`; reextrair os PDFs reproduz `data/rejeicoes.json` byte a byte;
- códigos conhecidos têm a mensagem literal do Anexo I (o catálogo não parafraseia o autorizador);
- a orientação do motor segue regra fixa por código e por fonte: `656` espera na NF-e e é divergência de chave no
  MDF-e;
- código que a fonte não traz não existe: a rota devolve 404 e a resposta de recusa vem sem `orientacao`;
- `GET /v1/rejeicoes` e `GET /v1/rejeicoes/{modelo}/{codigo}` exigem credencial, filtram e paginam.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml
from app.contrato_v2 import prova
from app.core import rejeicoes
from lxml import etree
from scripts import extrair_rejeicoes

from tests.nfe_comum import tenant_com_escopo

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture
async def cabecalho(cliente):
    return (await tenant_com_escopo(cliente))["cabecalho"]


class TestFontes:
    def test_cada_pdf_confere_com_o_arquivo_e_com_o_manifesto(self) -> None:
        manifesto = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        por_arquivo = {f["arquivo"]: f for f in manifesto["fontes"] if "arquivo" in f}
        fontes = rejeicoes.fontes()
        assert {f["id"] for f in fontes} == {
            "nfe",
            "cte",
            "mdfe",
            "bpe",
            "nfcom",
            "nfag",
            "nfgas",
            "dce",
            "nfse",
        }
        for fonte in fontes:
            for arquivo in (
                fonte,
                *fonte.get("complementos", ()),
                *fonte.get("notas", ()),
                *filter(None, [fonte.get("geral")]),
            ):
                conteudo = (RAIZ / arquivo["arquivo"]).read_bytes()
                assert hashlib.sha256(conteudo).hexdigest() == arquivo["sha256"]
                assert por_arquivo[arquivo["arquivo"]]["sha256"] == arquivo["sha256"]
        dce = next(f for f in fontes if f["id"] == "dce")
        assert [Path(c["arquivo"]).name for c in dce["complementos"]] == [
            "Manual-DC-e-Viso-Geral.pdf",
            "NT2024.001-v1.40-Alterao-de-Leiaute-e-Correes.pdf",
        ]

    def test_reextrair_os_pdfs_reproduz_o_arquivo_versionado(self) -> None:
        versionado = json.loads(extrair_rejeicoes.SAIDA.read_text(encoding="utf-8"))
        assert extrair_rejeicoes.montar() == versionado

    def test_check_aponta_arquivo_defasado(self, tmp_path, monkeypatch, capsys) -> None:
        monkeypatch.setattr(extrair_rejeicoes, "SAIDA", tmp_path / "rejeicoes.json")
        monkeypatch.setattr(extrair_rejeicoes, "montar", lambda: {"rejeicoes": []})
        assert extrair_rejeicoes.principal(["--check"]) == 1
        assert "defasado" in capsys.readouterr().err
        assert extrair_rejeicoes.principal([]) == 0
        assert extrair_rejeicoes.principal(["--check"]) == 0

    @pytest.mark.parametrize(
        ("modelo", "codigo", "mensagem"),
        [
            ("55", "204", "Duplicidade de NF-e [nRec:999999999999999]"),
            ("65", "204", "Duplicidade de NF-e [nRec:999999999999999]"),
            ("55", "215", "Falha no schema XML"),
            ("57", "539", "Duplicidade de CTe, com diferença na Chave de Acesso"),
            ("67", "204", "Duplicidade de CTe"),
            ("58", "204", "Duplicidade de MDFe"),
            ("58", "247", "Sigla da UF do Emitente diverge da UF autorizadora"),
            # BP-e (MOC 1.00b §8.2), lido pela posição: sem ela, 218 e 215 saíam trocadas (pdftotext).
            ("63", "215", "Falha no schema XML"),
            ("63", "218", "BP-e já está cancelado na base de dados da SEFAZ."),
            ("63", "224", "BP-e já está substituído na base de dados da SEFAZ."),
            (
                "63",
                "458",
                "UF e Município de início e fim da viagem do BP-e substituto devem ser iguais aos "
                "informados no BP-e substituído",
            ),
            ("63", "539", "Duplicidade de BP-e, com diferença na Chave de Acesso"),
            ("62", "204", "Duplicidade de NFCom"),
            ("62", "203", "Emissor não habilitado para emissão da NFCom"),
            ("76", "204", "Duplicidade de NFGas"),
            ("76", "435", "Valor do item difere do calculado"),
            ("nfse-nacional", "E1200", "Certificado de Transmissão Inválido"),
            (
                "nfse-nacional",
                "E1260",
                "O prazo de aceitação da versão do leiaute do DF-e expirou.",
            ),
        ],
    )
    def test_mensagem_e_a_literal_do_anexo(self, modelo, codigo, mensagem) -> None:
        achada = rejeicoes.buscar(modelo, codigo)
        assert achada is not None
        assert achada.mensagem == mensagem

    def test_regra_e_condicao_do_cte_e_do_mdfe_vem_do_anexo(self) -> None:
        achada = rejeicoes.buscar("58", "247")
        assert achada is not None
        assert achada.regra == "F02"
        assert achada.causa.startswith("Sigla da UF do Emitente difere da UF da chave de acesso")
        nfe = rejeicoes.buscar("55", "215")
        assert nfe is not None
        assert (nfe.regra, nfe.causa) == (None, nfe.mensagem)

    def test_variantes_do_mesmo_codigo_ficam_registradas(self) -> None:
        achada = rejeicoes.buscar("55", "640")
        assert achada is not None
        assert achada.variantes == ("ID do Pedido de Prorrogação inválido",)

    def test_codigo_ou_modelo_fora_da_fonte_nao_existe(self) -> None:
        assert rejeicoes.buscar("55", "000") is None
        assert rejeicoes.buscar("57", "999") is None
        assert rejeicoes.buscar("64", "204") is None
        assert rejeicoes.listar(modelo="64") == []
        assert rejeicoes.fonte_do_modelo("64") is None
        # A DC-e (99) tem fonte; o 204 da NF-e não existe nela.
        assert rejeicoes.fonte_do_modelo("99") == "dce" and rejeicoes.buscar("99", "204") is None


class TestRegras:
    def test_reunir_guarda_todas_as_regras_de_um_codigo_sem_repetir_o_par(self) -> None:
        def item(regra, condicao, mensagem="Msg"):
            return {
                "codigo": "204",
                "tipo": "rejeicao",
                "mensagem": mensagem,
                "regra": regra,
                "condicao": condicao,
            }

        (unico,) = extrair_rejeicoes._reunir(
            [
                item("G1", "condição um"),
                item("H2", "condição dois", "Outra"),
                item("G1", "condição um"),
                item("I3", "condição um"),
                item(None, None),
            ]
        )
        assert (unico["regra"], unico["condicao"]) == ("G1", "condição um")
        assert unico["regras"] == [
            {"regra": "G1", "condicao": "condição um"},
            {"regra": "H2", "condicao": "condição dois"},
            {"regra": "I3", "condicao": "condição um"},
        ]
        assert unico["variantes"] == ["Outra"]

    def test_primeira_ocorrencia_sem_regra_nao_deixa_o_campo_primario_vazio(self) -> None:
        def item(regra, condicao):
            return {
                "codigo": "226",
                "tipo": "rejeicao",
                "mensagem": "Msg",
                "regra": regra,
                "condicao": condicao,
            }

        (unico,) = extrair_rejeicoes._reunir(
            [item(None, None), item("J02a", "primeira condição"), item("K01", "segunda condição")]
        )
        assert (unico["regra"], unico["condicao"]) == ("J02a", "primeira condição")
        assert [r["regra"] for r in unico["regras"]] == ["J02a", "K01"]
        (sem_regra,) = extrair_rejeicoes._reunir([item(None, None)])
        assert (sem_regra["regra"], sem_regra["condicao"], sem_regra["regras"]) == (None, None, [])
        # Ocorrência sem regra não apaga o que a primeira já trazia.
        (solta,) = extrair_rejeicoes._reunir([item(None, "condição solta"), item(None, None)])
        assert (solta["regra"], solta["condicao"], solta["regras"]) == (None, "condição solta", [])

    def test_no_arquivo_gerado_nenhum_codigo_com_regras_tem_o_campo_primario_vazio(self) -> None:
        dados = json.loads(extrair_rejeicoes.SAIDA.read_text(encoding="utf-8"))
        vazios = [
            (r["fonte"], r["codigo"])
            for r in dados["rejeicoes"]
            if r["regras"] and (r["regra"] is None or r["condicao"] is None)
        ]
        assert vazios == []
        for r in dados["rejeicoes"]:
            if r["regras"]:
                assert {"regra": r["regra"], "condicao": r["condicao"]} == r["regras"][0]

    def test_o_mesmo_codigo_em_fontes_diferentes_e_registro_diferente(self) -> None:
        dados = json.loads(extrair_rejeicoes.SAIDA.read_text(encoding="utf-8"))
        chaves = [(r["fonte"], r["codigo"]) for r in dados["rejeicoes"]]
        assert len(chaves) == len(set(chaves))
        por_fonte = {r["fonte"]: r["mensagem"] for r in dados["rejeicoes"] if r["codigo"] == "204"}
        assert set(por_fonte) == {"nfe", "cte", "mdfe", "bpe", "nfcom", "nfag", "nfgas"}
        assert len(set(por_fonte.values())) == 7

    def test_codigo_com_regras_diferentes_nao_perde_nenhuma(self) -> None:
        dados = json.loads(extrair_rejeicoes.SAIDA.read_text(encoding="utf-8"))
        varias = [r for r in dados["rejeicoes"] if len({x["condicao"] for x in r["regras"]}) > 1]
        assert varias, "o Anexo tem código apontado por regras de condições diferentes"
        for registro in varias:
            modelo = next(
                f["modelos"][0] for f in rejeicoes.fontes() if f["id"] == registro["fonte"]
            )
            achada = rejeicoes.buscar(modelo, registro["codigo"])
            assert achada is not None
            assert len(achada.regras) == len(registro["regras"]) > 1

    def test_celula_da_planilha_trata_inline_e_numero_e_recusa_tipo_desconhecido(self) -> None:
        def celula(tipo: str, interno: str):
            ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
            atributo = f' t="{tipo}"' if tipo else ""
            return etree.fromstring(f'<c xmlns="{ns}" r="A1"{atributo}>{interno}</c>')

        textos = ["compartilhado"]
        valor = extrair_rejeicoes._valor_da_celula
        assert valor(celula("s", "<v>0</v>"), textos) == "compartilhado"
        assert valor(celula("inlineStr", "<is><t>a</t><r><t>b</t></r></is>"), textos) == "ab"
        assert valor(celula("", "<v>7</v>"), textos) == "7"
        assert valor(celula("str", "<v>x</v>"), textos) == "x"
        assert valor(celula("n", ""), textos) is None
        with pytest.raises(ValueError, match="tipo 'e'"):
            valor(celula("e", "<v>#N/A</v>"), textos)
        with pytest.raises(ValueError, match="tipo 'inlineStr' que o extrator não trata"):
            valor(celula("inlineStr", ""), textos)

    def test_extrator_le_xml_com_o_parser_endurecido_do_projeto(self) -> None:
        assert extrair_rejeicoes.PARSER_SEGURO is prova.PARSER_SEGURO


class TestOrientacao:
    def test_so_duplicidade_manda_consultar_em_qualquer_fonte(self) -> None:
        consultar = [r for r in rejeicoes.listar() if r.classe is rejeicoes.CONSULTAR]
        assert {(r.fonte, r.codigo) for r in consultar} == {
            (fonte, codigo)
            for fonte in ("nfe", "cte", "mdfe", "bpe", "nfcom", "nfag", "nfgas")
            for codigo in ("204", "539")
        } | {("dce", "451"), ("dce", "452"), ("dce", "453")}
        # 453 da DC-e não diz "Duplicidade": é a mesma DC-e já cancelada na base (Anexo I, B06-30).
        assert all(
            "Duplicidade" in r.mensagem for r in consultar if (r.fonte, r.codigo) != ("dce", "453")
        )

    @pytest.mark.parametrize(
        ("modelo", "codigo", "classe", "retentavel"),
        [
            ("55", "108", "ESPERAR", True),
            ("55", "109", "ESPERAR", True),
            ("55", "656", "ESPERAR", True),
            ("55", "105", "PROCESSANDO", True),
            ("55", "103", "PROCESSANDO", True),
            ("55", "204", "CONSULTAR_SITUACAO", False),
            ("57", "539", "CONSULTAR_SITUACAO", False),
            ("58", "204", "CONSULTAR_SITUACAO", False),
            ("62", "539", "CONSULTAR_SITUACAO", False),
            ("62", "203", "CORRIGIR_PEDIDO", False),
            ("62", "999", None, None),
            ("55", "302", "DENEGADO", False),
            ("55", "110", "DENEGADO", False),
            ("55", "999", "NAO_CATALOGADO", False),
            ("55", "100", "RESULTADO", False),
            ("55", "135", "RESULTADO", False),
            ("55", "215", "CORRIGIR_PEDIDO", False),
            ("58", "656", "CORRIGIR_PEDIDO", False),
            ("nfse-nacional", "E1200", "CORRIGIR_PEDIDO", False),
            ("57", "999", None, None),
            # CT-e: serviço paralisado e SVC desabilitada (NT CT-e 2024.002 v1.05, p. 9 e 10).
            ("57", "108", "ESPERAR", True),
            ("67", "109", "ESPERAR", True),
            ("57", "114", "ESPERAR", True),
            ("67", "678", "ESPERAR", True),
            ("58", "108", "ESPERAR", True),
            ("58", "678", "ESPERAR", True),
            ("58", "114", None, None),
            ("58", "215", "CORRIGIR_PEDIDO", False),
            # DC-e (ADR 0030): duplicidade e serviço paralisado pelo manual; o resto, corrigir.
            ("99", "452", "CONSULTAR_SITUACAO", False),
            ("99", "453", "CONSULTAR_SITUACAO", False),
            ("99", "108", "ESPERAR", True),
            ("99", "812", "CORRIGIR_PEDIDO", False),
            ("99", "573", "CORRIGIR_PEDIDO", False),
        ],
    )
    def test_classe_por_codigo_e_por_fonte(self, modelo, codigo, classe, retentavel) -> None:
        achada = rejeicoes.buscar(modelo, codigo)
        if classe is None:
            assert achada is None
            return
        assert achada is not None
        assert (achada.classe.nome, achada.retentavel) == (classe, retentavel)
        assert achada.acao.strip()

    def test_so_nfe_cte_e_dce_tem_espera_e_a_mensagem_justifica(self) -> None:
        esperam: dict[str, set[str]] = {}
        for r in rejeicoes.listar():
            if r.classe.nome == "ESPERAR":
                esperam.setdefault(r.fonte, set()).add(r.codigo)
        # A DC-e e o transporte têm os seus 108/109; o 114 (SVC desabilitada) é só do CT-e. O consumo indevido é 656 na
        # NF-e e 678 no transporte.
        assert esperam == {
            "nfe": rejeicoes.ESPERA_NFE,
            **rejeicoes.ESPERA_TRANSPORTE,
            "dce": rejeicoes.ESPERA_DCE,
        }
        assert "desabilitada" in rejeicoes.buscar("57", "114").mensagem  # type: ignore[union-attr]
        assert "Paralisado" in rejeicoes.buscar("55", "108").mensagem  # type: ignore[union-attr]
        assert "Consumo indevido" in rejeicoes.buscar("55", "656").mensagem  # type: ignore[union-attr]

    def test_todo_item_tem_mensagem_causa_e_acao(self) -> None:
        itens = rejeicoes.listar()
        assert len(itens) > 900
        for item in itens:
            assert item.mensagem.strip() and item.causa.strip() and item.acao.strip(), item
            assert item.tipo in {"rejeicao", "resultado", "denegacao"}
            assert item.modelos

    def test_com_orientacao_acrescenta_so_quando_a_fonte_traz_o_codigo(self) -> None:
        conhecida = rejeicoes.com_orientacao("55", {"cStat": "204", "xMotivo": "Duplicidade"})
        assert conhecida is not None
        assert conhecida["xMotivo"] == "Duplicidade"
        assert conhecida["orientacao"]["classe"] == "CONSULTAR_SITUACAO"
        assert conhecida["orientacao"]["retentavel"] is False
        assert conhecida["orientacao"]["fonte"] == "nfe"
        desconhecida = {"cStat": "000", "xMotivo": "inventado"}
        assert rejeicoes.com_orientacao("55", desconhecida) == desconhecida
        assert rejeicoes.com_orientacao(None, {"cStat": "204"}) == {"cStat": "204"}
        assert rejeicoes.com_orientacao("55", None) is None
        assert rejeicoes.orientacao_de("55", None) is None


class TestRotas:
    async def test_sem_credencial_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/rejeicoes")).status_code == 401
        assert (await cliente.get("/v1/rejeicoes/55/204")).status_code == 401

    async def test_detalhe_traz_causa_acao_retentavel_e_fonte(self, cliente, cabecalho) -> None:
        resposta = await cliente.get("/v1/rejeicoes/57/539", headers=cabecalho)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["codigo"] == "539"
        assert corpo["modelos"] == ["57", "67"]
        assert corpo["mensagem"] == "Duplicidade de CTe, com diferença na Chave de Acesso"
        assert corpo["retentavel"] is False
        assert corpo["classe"] == "CONSULTAR_SITUACAO"
        assert corpo["regra"] and corpo["causa"] != corpo["mensagem"]
        fonte = corpo["fonte"]
        assert fonte["arquivo"].endswith("CTe-Anexo-I-Leiaute-RV.pdf")
        assert len(fonte["sha256"]) == 64

    async def test_nfse_nacional_vem_da_planilha_oficial_do_anexo_i(
        self, cliente, cabecalho
    ) -> None:
        resposta = await cliente.get("/v1/rejeicoes/nfse-nacional/E1260", headers=cabecalho)
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["mensagem"] == "O prazo de aceitação da versão do leiaute do DF-e expirou."
        assert corpo["regra"] == "RN DPS_NFS-e 1.01 #2" and corpo["retentavel"] is False
        assert corpo["fonte"]["arquivo"].endswith("anexo-i-dps-nfse-prodrest-v1.01-20261124.xlsx")
        assert corpo["modelos"] == ["nfse-nacional"]

    async def test_codigo_fora_da_fonte_e_404_e_modelo_sem_tabela_e_422(
        self, cliente, cabecalho
    ) -> None:
        ausente = await cliente.get("/v1/rejeicoes/57/999", headers=cabecalho)
        assert ausente.status_code == 404
        assert ausente.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"
        sem_tabela = await cliente.get("/v1/rejeicoes/64/204", headers=cabecalho)
        assert sem_tabela.status_code == 422
        assert sem_tabela.json()["codigo"] == "PEDIDO_INVALIDO"
        lista = await cliente.get("/v1/rejeicoes?modelo=64", headers=cabecalho)
        assert lista.status_code == 422

    async def test_lista_filtra_por_modelo_tipo_e_retentabilidade(self, cliente, cabecalho) -> None:
        mdfe = (await cliente.get("/v1/rejeicoes?modelo=58&limite=500", headers=cabecalho)).json()
        assert mdfe["total"] == len(mdfe["itens"]) == len(rejeicoes.listar(modelo="58"))
        assert {i["fonte"]["id"] for i in mdfe["itens"]} == {"mdfe"}
        espera = (
            await cliente.get("/v1/rejeicoes?retentavel=true&limite=500", headers=cabecalho)
        ).json()
        assert {i["codigo"] for i in espera["itens"]} == {
            "103",
            "105",
            "108",
            "109",
            "114",
            "656",
            "678",
        }
        assert all(i["retentavel"] for i in espera["itens"])
        resultados = (
            await cliente.get("/v1/rejeicoes?modelo=65&tipo=resultado", headers=cabecalho)
        ).json()
        assert resultados["total"] > 0
        assert {i["tipo"] for i in resultados["itens"]} == {"resultado"}

    async def test_pagina_sem_repetir_item(self, cliente, cabecalho) -> None:
        primeira = (await cliente.get("/v1/rejeicoes?limite=5", headers=cabecalho)).json()
        segunda = (
            await cliente.get("/v1/rejeicoes?limite=5&deslocamento=5", headers=cabecalho)
        ).json()
        assert primeira["total"] == segunda["total"] == len(rejeicoes.listar())
        chaves = [(i["fonte"]["id"], i["codigo"]) for i in (*primeira["itens"], *segunda["itens"])]
        assert len(chaves) == len(set(chaves)) == 10


def test_schemas_novos_nao_renomeiam_os_publicados_por_colisao() -> None:
    """Dois modelos com o mesmo nome fazem o FastAPI prefixar ambos com o módulo: o contrato `/v1` mudaria."""
    from app.main import criar_app

    esquemas = criar_app().openapi()["components"]["schemas"]
    colididos = [
        n
        for n in esquemas
        if n.startswith(("app__api__v1__rejeicoes", "app__api__v1__capacidades"))
    ]
    assert "FonteOut" in esquemas and not colididos, colididos


class TestTabelaDoBpe:
    """MOC BP-e 1.00b, Visão Geral, §8.2: tabela lida pela posição na página, com contagem e amostra conferidas."""

    ARQUIVO = RAIZ / "sources/oficiais/insumos-2026-12-03/bpe/manuais/MOC-BPe-VisaoGeral-v1.00b.pdf"

    def test_contagem_confere_com_o_layout_e_cada_codigo_aparece_uma_vez(self) -> None:
        itens = extrair_rejeicoes.extrair_tabela_bpe(self.ARQUIVO)
        codigos = [item["codigo"] for item in itens]
        assert len(itens) == extrair_rejeicoes.contar_tabela_bpe(self.ARQUIVO) == 182
        assert len(set(codigos)) == len(codigos) and codigos == sorted(codigos)
        resultados = [i["codigo"] for i in itens if i["tipo"] == "resultado"]
        assert resultados == [
            "100", "101", "102", "107", "108", "109", "134", "135", "136", "137", "138", "150"
        ]  # fmt: skip

    def test_mensagem_de_duas_linhas_e_complemento_fora(self) -> None:
        por_codigo = {
            i["codigo"]: i["mensagem"] for i in extrair_rejeicoes.extrair_tabela_bpe(self.ARQUIVO)
        }
        assert por_codigo["460"] == (
            "Passageiro do BP-e substituto deve ser igual ao informado no BP-e substituído para "
            "operação de remarcação"
        )
        assert por_codigo["204"] == "Duplicidade de BP-e"
        assert por_codigo["205"] == "Emitente em situação irregular perante o Fisco"

    def test_classes_do_bpe(self) -> None:
        assert rejeicoes.buscar("63", "100").classe.nome == "RESULTADO"
        assert rejeicoes.buscar("63", "204").classe.nome == "CONSULTAR_SITUACAO"
        assert rejeicoes.buscar("63", "999").classe.nome == "NAO_CATALOGADO"
        assert rejeicoes.buscar("63", "215").classe.nome == "CORRIGIR_PEDIDO"

    def test_pdf_sem_o_fim_da_secao_e_recusado(self, monkeypatch) -> None:
        monkeypatch.setattr(extrair_rejeicoes, "_FIM_BPE", __import__("re").compile("^nunca$"))
        with pytest.raises(ValueError, match=r"8\.3"):
            extrair_rejeicoes.extrair_tabela_bpe(self.ARQUIVO)

    def test_contagem_divergente_derruba_a_extracao(self, monkeypatch) -> None:
        monkeypatch.setattr(extrair_rejeicoes, "contar_tabela_bpe", lambda arquivo: 0)
        with pytest.raises(ValueError, match="não confere"):
            extrair_rejeicoes.montar()
