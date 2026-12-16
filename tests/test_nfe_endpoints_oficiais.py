"""Endereços dos web services da NF-e 4.00 pela fonte oficial: fonte, extração estrita, dado gerado e comparação.

O que se prova:

- os bytes das três páginas conferem com `ORIGEM.md` e com `sources/manifest.yaml`;
- a extração é estrita (cada desvio de formato aborta, citando onde) e determinística (`--check`);
- o autorizador de cada UF vem da seção da página, e as 27 UF têm exatamente um;
- `?wsdl` sai da URL e cada remoção fica registrada;
- **todos** os serviços da página oficial foram comparados com a carga do ACBr: a lista de divergências está
  travada aqui (hoje, nenhuma nos cinco serviços que o ACBr traz; o evento, que o ACBr não carrega por erro de
  chave no conversor, bate com a linha dele no INI), e o que a fonte não cobre é pendência nomeada;
- NFC-e (65) não herda o endereço do 55.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import ClassVar

import pytest
import yaml
from app.catalogo import UFS, validar_lote
from app.db.models.webservice_sefaz import ServicoSefaz
from scripts import converter_acbr_nfe as acbr
from scripts import extrair_webservices_nfe as nfe
from scripts.extrair_servicos_svrs import ErroExtracao

RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / nfe.PASTA
FONTES = (nfe.PORTAL_PRODUCAO, nfe.PORTAL_HOMOLOGACAO, nfe.PORTAL_SVRS, nfe.PORTAL_SVRS_NFCE)

#: UF com tabela própria na página da NFC-e: as únicas com fonte oficial do modelo 65.
UFS_NFCE_OFICIAIS = {"AM", "GO", "MS", "MT", "PR", "RS", "SP"}

#: O que a fonte oficial lida não entrega, com a dependência nomeada. Cada item é conferido abaixo.
PENDENCIAS = {
    "NFC-e (65) nas 20 UF sem tabela própria": (
        "relação UF -> autorizador da NFC-e (Portal da NFC-e / ENCAT): a página da SVRS da NFC-e não diz quais UF "
        "a SVRS atende; essas UF seguem com a linha de terceiro (ACBr)"
    ),
    "NfeConsultaCadastro": "serviço sem valor no enum ServicoSefaz: fica no dado extraído, sem linha de catálogo",
    "NFeRetAutorizacao na SVC": (
        "retorno do recibo na SVC (Anexo III §2.1.3.4 b) sem linha e sem rota: a emissão pela SVC é síncrona"
    ),
    "SVC do PI em homologação": (
        "data/contingencia_uf.json e `regras.conferir_svc` são o mapa de produção; em homologação o PI está na SVC-RS "
        "(página oficial). A linha de homologação do PI diz SVC-RS, e `tpEmis` 6 em homologação é recusado com 501"
    ),
}


def _dado() -> dict:
    return json.loads(nfe.DESTINO_SERVICOS.read_text(encoding="utf-8"))


def _todas_as_linhas() -> list[dict]:
    return json.loads(nfe.DESTINO_ENDPOINTS.read_text(encoding="utf-8"))


def _linhas(modelo: str = "55") -> list[dict]:
    """Linhas do autorizador normal (sem as da SVC, que têm serviço próprio)."""
    return [
        e for e in _todas_as_linhas() if e["modelo"] == modelo and not e["servico"].endswith("SVC")
    ]


def _linhas_svc() -> list[dict]:
    return [e for e in _todas_as_linhas() if e["servico"].endswith("SVC")]


def _chave(linha: dict) -> tuple[str, str, str, str]:
    return (linha["uf"], linha["modelo"], linha["ambiente"], linha["servico"])


def _texto(fonte: nfe.Fonte) -> str:
    return fonte.origem.read_bytes().decode("utf-8")


def _extrair(
    *,
    producao: str | None = None,
    homologacao: str | None = None,
    svrs: str | None = None,
    nfce: str | None = None,
):
    return nfe.extrair_de_bytes(
        (producao if producao is not None else _texto(nfe.PORTAL_PRODUCAO)).encode(),
        (homologacao if homologacao is not None else _texto(nfe.PORTAL_HOMOLOGACAO)).encode(),
        (svrs if svrs is not None else _texto(nfe.PORTAL_SVRS)).encode(),
        (nfce if nfce is not None else _texto(nfe.PORTAL_SVRS_NFCE)).encode(),
    )


class TestFonte:
    @pytest.mark.parametrize("fonte", FONTES, ids=lambda f: f.chave)
    def test_bytes_conferem_com_origem_e_manifesto(self, fonte: nfe.Fonte) -> None:
        dados = fonte.origem.read_bytes()
        assert hashlib.sha256(dados).hexdigest() == fonte.sha256
        origem = (PASTA / "ORIGEM.md").read_text(encoding="utf-8")
        linha = next(x for x in origem.splitlines() if fonte.arquivo in x)
        assert fonte.sha256 in linha and f"| {len(dados)} |" in linha and fonte.url_pagina in linha
        manifesto = yaml.safe_load((RAIZ / "sources" / "manifest.yaml").read_text(encoding="utf-8"))
        entrada = next(f for f in manifesto["fontes"] if f.get("sha256") == fonte.sha256)
        assert entrada["arquivo"] == f"{nfe.PASTA}/{fonte.arquivo}"
        assert entrada["bytes"] == len(dados)
        assert entrada["url_pagina"] == fonte.url_pagina

    def test_arquivos_nao_sofrem_conversao_de_fim_de_linha(self) -> None:
        atributos = (RAIZ / ".gitattributes").read_text(encoding="utf-8")
        assert "sources/oficiais/webservices-nfe-2026-12-15/*.html -text" in atributos
        assert "data/nfe_servicos_oficial.json -text" in atributos
        assert "data/endpoints_nfe_oficial.json -text" in atributos
        assert all(b"\r\n" in fonte.origem.read_bytes() for fonte in FONTES)

    def test_hash_divergente_aborta(self, tmp_path, monkeypatch) -> None:
        falsa = tmp_path / "pagina.html"
        falsa.write_bytes(b"<html/>")
        monkeypatch.setattr(
            nfe, "PORTAL_PRODUCAO", nfe.Fonte("x", "x", nfe.PORTAL_PRODUCAO.sha256, "https://x")
        )
        monkeypatch.setattr(nfe.Fonte, "origem", property(lambda self: falsa))
        with pytest.raises(ErroExtracao, match="sha256"):
            nfe.gerar()


def _gravar_em(monkeypatch, pasta: Path) -> None:
    """Destino dos JSON (e raiz dos nomes relativos) em pasta temporária; as páginas continuam as do repositório."""
    original = nfe.conferir_ou_gravar
    monkeypatch.setattr(
        nfe,
        "conferir_ou_gravar",
        lambda esperado, *, raiz, documento, checar: original(
            esperado, raiz=pasta, documento=documento, checar=checar
        ),
    )


class TestGerado:
    def test_json_em_disco_e_o_extraido(self, capsys) -> None:
        assert nfe.main(["--check"]) == 0
        assert "NF-e conferem" in capsys.readouterr().out

    def test_check_falha_quando_o_arquivo_diverge(self, tmp_path, monkeypatch, capsys) -> None:
        _gravar_em(monkeypatch, tmp_path)
        monkeypatch.setattr(nfe, "DESTINO_SERVICOS", tmp_path / "a.json")
        monkeypatch.setattr(nfe, "DESTINO_ENDPOINTS", tmp_path / "b.json")
        assert nfe.main(["--check"]) == 1
        assert "divergem" in capsys.readouterr().out

    def test_apply_grava_os_mesmos_bytes(self, tmp_path, monkeypatch) -> None:
        _gravar_em(monkeypatch, tmp_path)
        monkeypatch.setattr(nfe, "DESTINO_SERVICOS", tmp_path / "a.json")
        monkeypatch.setattr(nfe, "DESTINO_ENDPOINTS", tmp_path / "b.json")
        assert nfe.main(["--apply"]) == 0
        assert (tmp_path / "a.json").read_bytes() == (
            RAIZ / "data" / "nfe_servicos_oficial.json"
        ).read_bytes()
        assert (tmp_path / "b.json").read_bytes() == (
            RAIZ / "data" / "endpoints_nfe_oficial.json"
        ).read_bytes()

    def test_autorizador_de_cada_uf_vem_da_pagina(self) -> None:
        relacao = _dado()["uf_autorizador"]
        assert set(relacao) == set(UFS)
        proprios = {"AM", "BA", "GO", "MG", "MS", "MT", "PE", "PR", "RS", "SP"}
        assert {uf for uf, dono in relacao.items() if dono == uf} == proprios
        assert {uf for uf, dono in relacao.items() if dono == "SVAN"} == {"MA"}
        assert {uf for uf, dono in relacao.items() if dono == "SVRS"} == {
            "AC", "AL", "AP", "CE", "DF", "ES", "PA", "PB", "PI", "RJ", "RN", "RO", "RR", "SC", "SE", "TO",
        }  # fmt: skip

    def test_todas_as_tabelas_da_pagina_estao_no_dado_nos_dois_ambientes(self) -> None:
        dado = _dado()
        esperados = {
            "AM",
            "BA",
            "GO",
            "MG",
            "MS",
            "MT",
            "PE",
            "PR",
            "RS",
            "SP",
            "SVAN",
            "SVRS",
            "SVC-AN",
            "SVC-RS",
            "AN",
        }
        assert set(dado["autorizadores"]) == esperados
        for ambiente in ("1", "2"):
            for sigla in esperados:
                rotulos = {
                    s["servico"]
                    for s in dado["servicos"]
                    if s["autorizador"] == sigla
                    and s["ambiente"] == ambiente
                    and s["modelo"] == "55"
                }
                assert "RecepcaoEvento" in rotulos, (sigla, ambiente)
        assert {s["modelo"] for s in dado["servicos"]} == {"55", "65"}
        assert {s["servico"] for s in dado["servicos"] if s["autorizador"] == "AN"} == {
            "NFeDistribuicaoDFe",
            "RecepcaoEvento",
        }

    def test_svc_por_ambiente_particiona_as_27_uf(self) -> None:
        contingencia = _dado()["contingencia"]
        for ambiente in ("1", "2"):
            juntas = contingencia[ambiente]["SVC-AN"] + contingencia[ambiente]["SVC-RS"]
            assert sorted(juntas) == sorted(UFS)

    def test_url_publicada_com_wsdl_sai_e_fica_registrada(self) -> None:
        dado = _dado()
        assert not [s for s in dado["servicos"] if "wsdl" in s["url"].lower() or "?" in s["url"]]
        assert not [e for e in _todas_as_linhas() if "?" in e["url"]]
        registradas = {(a["autorizador"], a["ambiente"]) for a in dado["anomalias"]}
        assert {a for a, _ in registradas} == {"GO", "MT", "PR", "PE"}
        assert {a["tipo"] for a in dado["anomalias"]} == {"sufixo_wsdl_removido"}
        go = next(a for a in dado["anomalias"] if (a["autorizador"], a["ambiente"]) == ("GO", "1"))
        assert "RecepcaoEvento" in go["servicos"]
        pagina = _texto(nfe.PORTAL_PRODUCAO)
        assert "https://nfe.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4?wsdl" in pagina
        url_go = next(
            e["url"] for e in _linhas() if _chave(e) == ("GO", "55", "1", "NFeRecepcaoEvento")
        )
        assert url_go == "https://nfe.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4"

    def test_conferencia_com_a_svrs_so_aceita_consulta_cadastro_a_mais(self) -> None:
        conferencia = _dado()["conferencia_svrs"]
        assert len(conferencia["conferidos"]) == 24
        assert {s["servico"] for s in conferencia["so_no_portal_nacional"]} == {
            "NfeConsultaCadastro"
        }

    def test_o_dado_declara_que_ufs_da_nfce_nao_tem_fonte_oficial(self) -> None:
        nfce = _dado()["nfce"]
        assert set(nfce["uf_autorizador"]) == UFS_NFCE_OFICIAIS
        assert set(nfce["ufs_sem_fonte_oficial"]) == set(UFS) - UFS_NFCE_OFICIAIS
        assert "relação UF -> autorizador da NFC-e" in nfce["fonte_que_falta"]

    def test_linhas_de_catalogo_sao_27_uf_x_2_ambientes_x_6_servicos(self) -> None:
        linhas = _todas_as_linhas()
        assert len(linhas) == (27 + len(UFS_NFCE_OFICIAIS)) * 2 * 6 + 27 * 2 * 4
        validas, erros = validar_lote(linhas)
        assert erros == [] and len(validas) == len(linhas)
        assert {e["servico"] for e in linhas if not e["servico"].endswith("SVC")} == {
            "NFeInutilizacao", "NFeConsultaProtocolo", "NFeStatusServico",
            "NFeRecepcaoEvento", "NFeAutorizacao", "NFeRetAutorizacao",
        }  # fmt: skip
        assert {e["fonte_url"] for e in _linhas() if e["ambiente"] == "1"} == {
            nfe.PORTAL_PRODUCAO.url_pagina
        }
        assert {e["fonte_url"] for e in _linhas() if e["ambiente"] == "2"} == {
            nfe.PORTAL_HOMOLOGACAO.url_pagina
        }
        assert {e["versao_layout"] for e in linhas} == {"4.00"}

    def test_autorizador_da_linha_e_o_da_secao_nao_o_do_host(self) -> None:
        relacao = _dado()["uf_autorizador"]
        assert all(e["autorizador"] == relacao[e["uf"]] for e in _linhas())
        # RS tem tabela própria: a URL dele não é a da SVRS, e a linha diz RS.
        evento_rs = next(
            e for e in _linhas() if _chave(e) == ("RS", "55", "1", "NFeRecepcaoEvento")
        )
        assert evento_rs["autorizador"] == "RS" and "sefazrs" in evento_rs["url"]

    def test_producao_e_homologacao_nunca_se_trocam(self) -> None:
        por_ambiente = {
            a: {(e["uf"], e["servico"]): e["url"] for e in _linhas() if e["ambiente"] == a}
            for a in ("1", "2")
        }
        assert set(por_ambiente["1"]) == set(por_ambiente["2"])
        iguais = [k for k, url in por_ambiente["1"].items() if url == por_ambiente["2"][k]]
        assert iguais == [], "a mesma URL em produção e homologação"
        assert not {u for u in por_ambiente["1"].values()} & {u for u in por_ambiente["2"].values()}

    def test_evento_de_sete_uf_ancora_em_literais_da_pagina(self) -> None:
        esperado = {
            ("GO", "1"): "https://nfe.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4",
            ("GO", "2"): "https://homolog.sefaz.go.gov.br/nfe/services/NFeRecepcaoEvento4",
            ("AC", "1"): "https://nfe.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
            (
                "AC",
                "2",
            ): "https://nfe-homologacao.svrs.rs.gov.br/ws/recepcaoevento/recepcaoevento4.asmx",
            (
                "MA",
                "1",
            ): "https://www.sefazvirtual.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
            (
                "MA",
                "2",
            ): "https://hom.sefazvirtual.fazenda.gov.br/NFeRecepcaoEvento4/NFeRecepcaoEvento4.asmx",
            ("SP", "1"): "https://nfe.fazenda.sp.gov.br/ws/nferecepcaoevento4.asmx",
        }
        achado = {
            (e["uf"], e["ambiente"]): e["url"]
            for e in _linhas()
            if e["servico"] == "NFeRecepcaoEvento" and (e["uf"], e["ambiente"]) in esperado
        }
        assert achado == esperado


class TestAmbienteNacional:
    """`uf = AN` não é UF do catálogo: continua em `data/endpoints_an.json`, e tem de dizer o mesmo que a página."""

    def test_an_do_arquivo_de_registro_e_o_da_pagina(self) -> None:
        dado = _dado()
        pagina = {
            (s["ambiente"], s["servico_catalogo"] or s["servico"]): s["url"]
            for s in dado["servicos"]
            if s["autorizador"] == "AN"
        }
        registro = json.loads((RAIZ / "data" / "endpoints_an.json").read_text(encoding="utf-8"))
        do_registro = {
            (e["ambiente"], e["servico"]): e["url"]
            for e in registro
            if e["uf"] == "AN" and e["modelo"] == "55"
        }
        assert pagina == {
            ("1", "NFeDistribuicaoDFe"): do_registro[("1", "NFeDistribuicaoDFe")],
            ("1", "NFeRecepcaoEvento"): do_registro[("1", "NFeRecepcaoEvento")],
            ("2", "NFeDistribuicaoDFe"): do_registro[("2", "NFeDistribuicaoDFe")],
            ("2", "NFeRecepcaoEvento"): do_registro[("2", "NFeRecepcaoEvento")],
        }

    def test_divergencia_resolvida_host_de_homologacao_do_an(self) -> None:
        """O host informado pelo dono (`hom.nfe`) não é o da página oficial (`hom1.nfe`): vale a oficial."""
        registro = json.loads((RAIZ / "data" / "endpoints_an.json").read_text(encoding="utf-8"))
        hom = [
            e for e in registro if e["uf"] == "AN" and e["modelo"] == "55" and e["ambiente"] == "2"
        ]
        assert {e["url"].split("/")[2] for e in hom} == {"hom1.nfe.fazenda.gov.br"}
        assert {e["procedencia"] for e in hom} == {"oficial"}
        assert {e["fonte_sha256"] for e in hom} == {nfe.PORTAL_HOMOLOGACAO.sha256}


#: ACBr x página oficial, por chave (UF, modelo, ambiente, serviço) -> (ACBr, oficial). Vale a oficial. Vazio: nos
#: cinco serviços que o ACBr traz (270 linhas) e no evento do INI, as duas fontes dizem o mesmo.
DIVERGENCIAS_ACBR_X_OFICIAL: dict[tuple[str, str, str, str], tuple[str | None, str]] = {}


class TestComparacaoComOAcbr:
    def test_todos_os_servicos_da_pagina_oficial_contra_a_carga_do_acbr(self) -> None:
        gerado, _ = acbr.linhas_acbr()
        do_acbr = {_chave(e): e["url"] for e in gerado if e["modelo"] == "55"}
        oficial = {_chave(e): e["url"] for e in _linhas()}
        # 270 dos cinco serviços + 54 do evento (que o conversor passou a ler)
        assert len(do_acbr) == 324
        assert set(do_acbr) <= set(oficial), "o ACBr traz serviço que a página oficial não tem"
        divergencias = {
            chave: (do_acbr.get(chave), url)
            for chave, url in oficial.items()
            if chave in do_acbr and do_acbr[chave] != url
        }
        assert divergencias == DIVERGENCIAS_ACBR_X_OFICIAL

    def test_nfce_oficial_contra_o_acbr_so_diverge_em_am_homologacao(self) -> None:
        """NFC-e (65) das 7 UF da página: o ACBr diz `nfce-services-nac` no AM de homologação, a oficial `nfce-services`.

        Vale a oficial; o arquivo legado do sped-nfe (`endpoints_sefaz.json`) concorda com ela.
        """
        gerado, _ = acbr.linhas_acbr()
        do_acbr = {_chave(e): e["url"] for e in gerado if e["modelo"] == "65"}
        oficial = {_chave(e): e["url"] for e in _linhas("65")}
        assert len(oficial) == 7 * 2 * 6 and set(oficial) <= set(do_acbr)
        divergencias = {k: (do_acbr[k], u) for k, u in oficial.items() if do_acbr[k] != u}
        assert {(k[0], k[2]) for k in divergencias} == {("AM", "2")}
        assert len(divergencias) == 6
        assert all(
            a.replace("nfce-services-nac/", "nfce-services/") == o for a, o in divergencias.values()
        )
        legado = json.loads((RAIZ / "data" / "endpoints_sefaz.json").read_text(encoding="utf-8"))
        assert [
            e
            for e in legado
            if e["modelo"] == "65" and oficial.get(_chave(e), e["url"]) != e["url"]
        ] == []

    def test_nfce_oficial_nunca_herda_o_endereco_do_55(self) -> None:
        nfe55 = {(e["uf"], e["ambiente"], e["servico"]): e["url"] for e in _linhas("55")}
        iguais = {
            (e["uf"], e["ambiente"], e["servico"])
            for e in _linhas("65")
            if nfe55[(e["uf"], e["ambiente"], e["servico"])] == e["url"]
        }
        # só o GO publica o mesmo endereço nos dois modelos
        assert {uf for uf, _, _ in iguais} == {"GO"}
        assert len(iguais) == 12

    def test_o_acbr_carrega_evento_depois_de_corrigida_a_chave_do_conversor(self) -> None:
        """Origem do problema: `MAPA` grafava `recepcacevento_4.00`/`recepaoevento_4.00`; o INI diz `recepcaoevento_4.00`."""
        assert acbr.MAPA["recepcaoevento_4.00"] == "NFeRecepcaoEvento"
        assert "recepcacevento_4.00" not in acbr.MAPA and "recepaoevento_4.00" not in acbr.MAPA
        gerado, _ = acbr.linhas_acbr()
        assert {e["modelo"] for e in gerado if e["servico"] == "NFeRecepcaoEvento"} == {"55", "65"}

    def test_evento_do_ini_do_acbr_bate_com_a_pagina_oficial_na_nfe(self) -> None:
        secoes = acbr.ler_secoes(acbr.INI)
        oficial = {
            (e["uf"], e["ambiente"]): e["url"]
            for e in _linhas()
            if e["servico"] == "NFeRecepcaoEvento"
        }
        divergentes = {}
        for uf in UFS:
            for sufixo, ambiente in (("P", "1"), ("H", "2")):
                _, bloco = acbr.resolver(secoes, f"NFe_{uf}_{sufixo}")
                url = acbr.limpar(bloco["recepcaoevento_4.00"])
                if url != oficial[(uf, ambiente)]:
                    divergentes[(uf, ambiente)] = (url, oficial[(uf, ambiente)])
        assert divergentes == {}

    def test_endereco_de_nfce_nao_e_o_do_55(self) -> None:
        """Por que o 65 não herda o evento do 55: no INI do ACBr a NFC-e difere em quase todas as UF."""
        secoes = acbr.ler_secoes(acbr.INI)
        oficial = {
            (e["uf"], e["ambiente"]): e["url"]
            for e in _linhas()
            if e["servico"] == "NFeRecepcaoEvento"
        }
        iguais = set()
        for uf in UFS:
            for sufixo, ambiente in (("P", "1"), ("H", "2")):
                _, bloco = acbr.resolver(secoes, f"NFCe_{uf}_{sufixo}")
                if acbr.limpar(bloco["recepcaoevento_4.00"]) == oficial[(uf, ambiente)]:
                    iguais.add((uf, ambiente))
        assert iguais == {("GO", "1"), ("GO", "2")}

    def test_carga_do_acbr_so_tem_o_que_a_oficial_nao_cobre(self) -> None:
        terceiro = json.loads(
            (RAIZ / "data" / "endpoints_nfe_acbr.json").read_text(encoding="utf-8")
        )
        assert not [e for e in terceiro if e["modelo"] == "55"], "NF-e é da fonte oficial"
        nfce = [e for e in terceiro if e["modelo"] == "65"]
        assert {e["uf"] for e in nfce} == set(UFS) - UFS_NFCE_OFICIAIS
        eventos = [e for e in nfce if e["servico"] == "NFeRecepcaoEvento"]
        assert {e["uf"] for e in eventos} == set(UFS) - UFS_NFCE_OFICIAIS
        assert len(eventos) == 20 * 2
        # linha de terceiro diz que é de terceiro (como as demais do ACBr)
        assert {e["fonte_url"] for e in eventos} == {acbr.FONTE}

    def test_catalogo_combinado_nao_repete_chave(self) -> None:
        terceiro = json.loads(
            (RAIZ / "data" / "endpoints_nfe_acbr.json").read_text(encoding="utf-8")
        )
        todas = terceiro + _todas_as_linhas()
        assert len({_chave(e) for e in todas}) == len(todas)
        assert validar_lote(todas)[1] == []

    def test_arquivo_legado_do_sped_nfe_diz_o_mesmo_nos_cinco_servicos(self) -> None:
        legado = json.loads((RAIZ / "data" / "endpoints_sefaz.json").read_text(encoding="utf-8"))
        oficial = {_chave(e): e["url"] for e in _linhas()}
        assert [e for e in legado if e["modelo"] == "55" and oficial[_chave(e)] != e["url"]] == []

    def test_conversor_tira_do_acbr_so_o_que_a_oficial_cobre_por_chave(self) -> None:
        cobertas = acbr.chaves_com_nfe_oficial()
        assert cobertas == {_chave(e) for e in _todas_as_linhas()}
        linhas = [
            {"uf": "GO", "modelo": "55", "ambiente": "1", "servico": "NFeStatusServico"},
            {"uf": "GO", "modelo": "55", "ambiente": "1", "servico": "NFeDistribuicaoDFe"},
            {"uf": "GO", "modelo": "65", "ambiente": "1", "servico": "NFeStatusServico"},
            {"uf": "MG", "modelo": "65", "ambiente": "1", "servico": "NFeStatusServico"},
        ]
        assert [(e["uf"], e["servico"], e["modelo"]) for e in acbr.sem_linhas_oficiais(linhas)] == [
            ("GO", "NFeDistribuicaoDFe", "55"),
            ("MG", "NFeStatusServico", "65"),
        ]

    def test_sem_arquivo_oficial_nada_e_removido(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(acbr, "OFICIAL_NFE", tmp_path / "nao-existe.json")
        assert acbr.chaves_com_nfe_oficial() == frozenset()


class TestPendencias:
    def test_consulta_cadastro_nao_tem_servico_no_enum_e_nao_vira_linha(self) -> None:
        assert "NfeConsultaCadastro" not in {s.value for s in ServicoSefaz}
        assert "NFeConsultaCadastro" not in {s.value for s in ServicoSefaz}
        assert not [e for e in _todas_as_linhas() if "Cadastro" in e["servico"]]
        assert [s for s in _dado()["servicos"] if s["servico"] == "NfeConsultaCadastro"]
        assert "NfeConsultaCadastro" in PENDENCIAS

    def test_retorno_de_recibo_da_svc_e_pendencia_nomeada(self) -> None:
        assert not [
            e
            for e in _todas_as_linhas()
            if "RetAutorizacao" in e["servico"] and "SVC" in e["servico"]
        ]
        assert "NFeRetAutorizacao na SVC" in PENDENCIAS

    def test_mapa_de_contingencia_do_projeto_e_o_de_producao_e_so_o_pi_muda_em_homologacao(
        self,
    ) -> None:
        mapa = json.loads((RAIZ / "data" / "contingencia_uf.json").read_text(encoding="utf-8"))
        contingencia = _dado()["contingencia"]
        assert mapa["svc_an"] == contingencia["1"]["SVC-AN"]
        assert mapa["svc_rs"] == contingencia["1"]["SVC-RS"]
        assert set(contingencia["2"]["SVC-AN"]) ^ set(contingencia["1"]["SVC-AN"]) == {"PI"}
        assert "PI" in contingencia["2"]["SVC-RS"] and "PI" not in contingencia["1"]["SVC-RS"]
        assert "SVC do PI em homologação" in PENDENCIAS

    def test_nfce_so_tem_fonte_oficial_nas_ufs_com_tabela_propria(self) -> None:
        oficial = {e["uf"] for e in _linhas("65")}
        assert oficial == UFS_NFCE_OFICIAIS
        assert "NFC-e (65) nas 20 UF sem tabela própria" in PENDENCIAS


# --- falha fechada: cada desvio da página aborta e diz onde -----------------------------------------------------


def _sem_tabela(pagina: str, sigla: str) -> str:
    novo, n = re.subn(
        r'<a name="[^"]*"></a><table class="tabelaListagemDados"[^>]*><caption>[^<]*\('
        + re.escape(sigla)
        + r"\)[^<]*</caption>.*?</table>",
        "",
        pagina,
        count=1,
        flags=re.S,
    )
    assert n == 1, sigla
    return novo


def _sem_linha(pagina: str, rotulo: str, *, ultima: bool = False, n: int = 0) -> str:
    """Tira a `n`-ésima (ou a última) linha de tabela cujo primeiro texto é `rotulo`."""
    achados = list(re.finditer(r"<td[^>]*>\s*" + rotulo + r"\s*</td>", pagina))
    assert achados, rotulo
    celula = achados[-1] if ultima else achados[n]
    inicio = pagina.rindex("<tr", 0, celula.start())
    fim = pagina.index("</tr>", celula.end()) + len("</tr>")
    return pagina[:inicio] + pagina[fim:]


def _no_caption(pagina: str, de: str, para: str) -> str:
    """Troca texto só dentro de um `<caption>` (o nome do autorizador também aparece no índice da página)."""
    novo, n = re.subn(
        r"(<caption>\s*<strong>)" + re.escape(de), lambda m: m.group(1) + para, pagina, count=1
    )
    assert n == 1, de
    return novo


def _url_am(pagina: str, final: str = "NfeStatusServico4") -> str:
    """URL do serviço do AM tal como a página a publica (o host muda de produção para homologação)."""
    achado = re.search(r"https://[^<\s]*/services2/services/" + final, pagina)
    assert achado is not None
    return achado.group(0)


def _uma_vez(pagina: str, de: str, para: str) -> str:
    assert de in pagina, de
    return pagina.replace(de, para, 1)


PRODUCAO = lambda: _texto(nfe.PORTAL_PRODUCAO)  # noqa: E731
HOMOLOGACAO = lambda: _texto(nfe.PORTAL_HOMOLOGACAO)  # noqa: E731
SVRS = lambda: _texto(nfe.PORTAL_SVRS)  # noqa: E731

MUTACOES_DO_PORTAL = {
    "lista de UF ausente": (
        lambda p: _uma_vez(p, "ctl00_ContentPlaceHolder1_lblUsuariosSVAN", "outro_id"),
        "lista de UF svan",
    ),
    "UF repetida na lista": (
        lambda p: _uma_vez(p, 'lblUsuariosSVAN">MA<', 'lblUsuariosSVAN">MA, MA<'),
        "lista de UF inválida",
    ),
    "UF inexistente na lista": (
        lambda p: _uma_vez(p, 'lblUsuariosSVAN">MA<', 'lblUsuariosSVAN">XX<'),
        "lista de UF inválida",
    ),
    "UF com dois autorizadores": (
        lambda p: _uma_vez(p, 'lblUsuariosSVAN">MA<', 'lblUsuariosSVAN">AM<'),
        "UF AM com 2 autorizador",
    ),
    "UF sem autorizador": (
        lambda p: _uma_vez(p, "RR, SC, SE, TO</span>", "RR, SC, SE</span>"),
        "UF TO com 0 autorizador",
    ),
    "consulta cadastro fora da lista da SVRS": (
        lambda p: _uma_vez(p, "AC, ES, RN, PB, SC</span>", "ES, RN, PB, SC, MA</span>"),
        "consulta cadastro na SVRS fora da lista",
    ),
    "SVC não cobre toda UF": (
        lambda p: _uma_vez(p, ", PR</span>", "</span>"),
        "não cobrem cada UF",
    ),
    "nenhuma tabela": (
        lambda p: p.replace("tabelaListagemDados", "outra"),
        "nenhuma tabela de serviços",
    ),
    "tabela sem caption única": (
        lambda p: _uma_vez(p, "<caption>", "<caption></caption><caption>"),
        "sem caption única",
    ),
    "caption fora do formato": (
        lambda p: _uma_vez(p, "Sefaz Amazonas - (AM)", "Sefaz Amazonas AM"),
        "caption fora do formato",
    ),
    "sigla desconhecida": (
        lambda p: _uma_vez(p, "Sefaz Amazonas - (AM)", "Sefaz Amazonas - (XX)"),
        "sigla desconhecida",
    ),
    "autorizador repetido": (
        lambda p: _uma_vez(p, "Sefaz Bahia - (BA)", "Sefaz Bahia - (AM)"),
        "autorizador AM repetido",
    ),
    "linha com célula a menos": (
        lambda p: _uma_vez(p, '<td class="altura21">4.00</td>', ""),
        "linha com 2 célula",
    ),
    "serviço desconhecido": (
        lambda p: _uma_vez(p, ">NfeInutilizacao<", ">NfeOutroServico<"),
        "serviço desconhecido 'NfeOutroServico'",
    ),
    "versão diferente": (
        lambda p: _uma_vez(p, '<td class="altura21">4.00</td>', '<td class="altura21">4.01</td>'),
        "versão '4.01'",
    ),
    "serviço repetido": (
        lambda p: _uma_vez(p, ">NfeStatusServico<", ">NfeInutilizacao<"),
        "serviço NfeInutilizacao repetido",
    ),
    "URL fora de https": (
        lambda p: _uma_vez(p, _url_am(p), _url_am(p).replace("https", "http")),
        "fora de https",
    ),
    "URL com query que não é wsdl": (
        lambda p: _uma_vez(p, _url_am(p), _url_am(p) + "?x=1"),
        "URL inválida",
    ),
    "rótulo no caminho de outro serviço": (
        lambda p: _uma_vez(
            p, _url_am(p), _url_am(p).replace("NfeStatusServico4", "NfeInutilizacao4")
        ),
        "caminho da URL de NfeStatusServico é de outro serviço",
    ),
    "distribuição DF-e fora do AN": (
        lambda p: _uma_vez(
            p,
            "NfeRetAutorizacao4</td></tr>",
            "NfeRetAutorizacao4</td></tr>"
            "<tr><td>NFeDistribuicaoDFe</td><td>1.00</td><td>https://x.gov.br/NFeDistribuicaoDFe</td></tr>",
        ),
        "só existe no Ambiente Nacional",
    ),
    "AN sem a distribuição DF-e": (
        lambda p: _sem_linha(p, "NFeDistribuicaoDFe"),
        "só existe no Ambiente Nacional",
    ),
    "SVAN sem tabela": (lambda p: _sem_tabela(p, "SVAN"), "autorizador SVAN sem tabela"),
    "SVC-AN sem tabela": (lambda p: _sem_tabela(p, "SVC-AN"), "autorizador SVC-AN sem tabela"),
    "AN sem tabela": (lambda p: _sem_tabela(p, "AN"), "autorizador AN sem tabela"),
    "AN sem RecepcaoEvento": (
        lambda p: _sem_linha(p, "RecepcaoEvento", ultima=True),
        "AN sem RecepcaoEvento",
    ),
    "autorizador de UF sem um serviço do catálogo": (
        lambda p: _sem_linha(p, "NfeInutilizacao"),
        "autorizador AM sem ['NfeInutilizacao']",
    ),
}


class TestFalhaFechadaDoPortal:
    @pytest.mark.parametrize("nome", MUTACOES_DO_PORTAL)
    @pytest.mark.parametrize("ambiente", ["1", "2"])
    def test_desvio_aborta_citando_onde(self, nome: str, ambiente: str) -> None:
        mutar, mensagem = MUTACOES_DO_PORTAL[nome]
        antes = PRODUCAO() if ambiente == "1" else HOMOLOGACAO()
        depois = mutar(antes)
        assert depois != antes
        pagina = "producao" if ambiente == "1" else "homologacao"
        with pytest.raises(ErroExtracao, match=re.escape(mensagem)):
            _extrair(**{pagina: depois})

    def test_url_de_homologacao_no_lugar_da_de_producao_nao_passa_pelo_cruzamento(self) -> None:
        """Produção e homologação nunca se misturam: a SVRS publica as duas, e a de produção tem de coincidir."""
        producao = PRODUCAO()
        troca = _uma_vez(
            producao,
            _url_am(producao),
            "https://homnfe.sefaz.am.gov.br/services2/services/NfeStatusServico4",
        )
        with pytest.raises(ErroExtracao, match="AM/1: NfeStatusServico difere entre as páginas"):
            _extrair(producao=troca)


MUTACOES_DA_COMPARACAO = {
    "UF -> autorizador diferente entre os ambientes": (
        "homologacao",
        lambda p: _uma_vez(
            _uma_vez(
                _uma_vez(p, 'lblUsuariosSVAN">MA<', 'lblUsuariosSVAN">AC<'),
                "AC, AL, AP",
                "MA, AL, AP",
            ),
            "AC, ES, RN, PB, SC</span>",
            "ES, RN, PB, SC</span>",
        ),
        "UF -> autorizador diferente",
    ),
    "consulta cadastro difere entre os ambientes": (
        "homologacao",
        lambda p: _uma_vez(p, "AC, ES, RN, PB, SC</span>", "AC, ES, RN, PB</span>"),
        "consulta cadastro na SVRS diferem",
    ),
    "nome do autorizador difere entre os ambientes": (
        "homologacao",
        lambda p: _uma_vez(p, "Sefaz Amazonas - (AM)", "Sefaz do Amazonas - (AM)"),
        "autorizador AM com nome diferente",
    ),
}


class TestComparacaoEntreAmbientes:
    @pytest.mark.parametrize("nome", MUTACOES_DA_COMPARACAO)
    def test_desvio_aborta(self, nome: str) -> None:
        pagina, mutar, mensagem = MUTACOES_DA_COMPARACAO[nome]
        with pytest.raises(ErroExtracao, match=re.escape(mensagem)):
            _extrair(**{pagina: mutar(HOMOLOGACAO())})


MUTACOES_DA_SVRS = {
    "tabela sem caption única": (
        lambda s: _uma_vez(s, "<caption>", "<caption></caption><caption>"),
        "tabela sem caption única",
    ),
    "autorizador repetido": (
        lambda s: _no_caption(s, "SEFAZ Bahia (BA)", "SEFAZ Amazonas (AM)"),
        "repetido",
    ),
    "linha fora do formato": (
        lambda s: _uma_vez(s, "<td>4.00 </td>", ""),
        "linha fora do formato",
    ),
    "nenhuma tabela de serviço": (
        lambda s: s.replace("artigo__texto", "outro"),
        "nenhuma tabela de serviços",
    ),
    "autorizador sem par no portal nacional": (
        lambda s: _no_caption(s, "SEFAZ Bahia (BA)", "SEFAZ Zeta (ZZ)"),
        "autorizador ZZ sem par",
    ),
    "autorizador que a SVRS não publica": (
        lambda s: _no_caption(s, "SEFAZ Bahia (BA)", "Estatística de Bahia"),
        "autorizadores diferentes",
    ),
    "URL diferente da do portal nacional": (
        lambda s: _uma_vez(s, _url_am(s), _url_am(s) + "x"),
        "AM/1: NfeStatusServico difere",
    ),
    "serviço que o portal nacional tem e a SVRS não": (
        lambda s: _sem_linha(s, "NfeStatusServico"),
        "serviços diferentes entre as páginas",
    ),
}


class TestFalhaFechadaDaSvrs:
    @pytest.mark.parametrize("nome", MUTACOES_DA_SVRS)
    def test_desvio_aborta(self, nome: str) -> None:
        mutar, mensagem = MUTACOES_DA_SVRS[nome]
        antes = SVRS()
        depois = mutar(antes)
        assert depois != antes
        with pytest.raises(ErroExtracao, match=re.escape(mensagem)):
            _extrair(svrs=depois)

    def test_servico_so_na_svrs_aborta(self) -> None:
        sem_cadastro = _sem_linha(PRODUCAO(), "NfeConsultaCadastro", n=1)  # BA: a SVRS publica
        with pytest.raises(ErroExtracao, match="serviços diferentes entre as páginas"):
            _extrair(producao=sem_cadastro)

    def test_servico_repetido_na_svrs_aborta(self) -> None:
        repetido = _uma_vez(SVRS(), "<td>NfeStatusServico </td>", "<td>NfeInutilizacao </td>")
        with pytest.raises(ErroExtracao, match="repetido"):
            _extrair(svrs=repetido)


class TestNormalizarUrl:
    @pytest.mark.parametrize("url", ["https://a.gov.br/s?wsdl", "https://a.gov.br/s?WSDL"])
    def test_tira_wsdl_e_diz_que_tirou(self, url: str) -> None:
        assert nfe.normalizar_url(url, "teste") == ("https://a.gov.br/s", True)

    def test_sem_wsdl_nao_mexe(self) -> None:
        assert nfe.normalizar_url("https://a.gov.br/s.asmx", "teste") == (
            "https://a.gov.br/s.asmx",
            False,
        )

    @pytest.mark.parametrize(
        "url",
        ["http://a.gov.br/s", "https://a.gov.br/s?x=1", "https://a.gov.br/s#f", "https://a b"],
    )
    def test_o_resto_aborta(self, url: str) -> None:
        with pytest.raises(ErroExtracao, match="teste"):
            nfe.normalizar_url(url, "teste")


NFCE = lambda: _texto(nfe.PORTAL_SVRS_NFCE)  # noqa: E731

MUTACOES_DA_NFCE = {
    "nenhuma tabela de serviço": (
        lambda n: n.replace("artigo__texto", "outro"),
        "página da NFC-e: nenhuma tabela de serviços",
    ),
    "autorizador fora do esperado": (
        lambda n: _no_caption(n, "SEFAZ S&#227;o Paulo (SP)", "SEFAZ Bahia (BA)"),
        "página da NFC-e: autorizadores diferentes dos esperados",
    ),
    "autorizador sem um serviço do catálogo": (
        lambda n: _sem_linha(n, "RecepcaoEvento"),
        "página da NFC-e: AM/1 sem ['RecepcaoEvento']",
    ),
    "serviço desconhecido": (
        lambda n: _uma_vez(n, "<td>NFeInutilizacao </td>", "<td>NFeOutro </td>"),
        "serviço desconhecido 'NFeOutro'",
    ),
    "versão diferente": (
        lambda n: _uma_vez(n, "<td>4.00 </td>", "<td>4.01 </td>"),
        "versão '4.01'",
    ),
    "URL fora de https": (
        lambda n: _uma_vez(n, "https://nfce.sefaz.am.gov.br", "http://nfce.sefaz.am.gov.br"),
        "fora de https",
    ),
    "rótulo no caminho de outro serviço": (
        lambda n: _uma_vez(
            n, "nfce-services/services/NfeStatusServico4", "nfce-services/services/NfeInutilizacao4"
        ),
        "caminho da URL de NFeStatusServico é de outro serviço",
    ),
    "linha fora do formato": (
        lambda n: _uma_vez(n, "<td>4.00 </td>", ""),
        "linha fora do formato",
    ),
}


class TestFalhaFechadaDaNfce:
    @pytest.mark.parametrize("nome", MUTACOES_DA_NFCE)
    def test_desvio_aborta(self, nome: str) -> None:
        mutar, mensagem = MUTACOES_DA_NFCE[nome]
        antes = NFCE()
        depois = mutar(antes)
        assert depois != antes
        with pytest.raises(ErroExtracao, match=re.escape(mensagem)):
            _extrair(nfce=depois)

    def test_hash_da_pagina_da_nfce_confere(self) -> None:
        assert hashlib.sha256(nfe.PORTAL_SVRS_NFCE.origem.read_bytes()).hexdigest() == (
            nfe.PORTAL_SVRS_NFCE.sha256
        )


class TestNfceOficial:
    def test_so_as_sete_ufs_com_tabela_propria_tem_linha_oficial(self) -> None:
        dado = _dado()
        assert set(dado["nfce"]["uf_autorizador"]) == UFS_NFCE_OFICIAIS
        assert {e["uf"] for e in _linhas("65")} == UFS_NFCE_OFICIAIS
        assert all(e["autorizador"] == e["uf"] for e in _linhas("65"))
        assert {e["fonte_url"] for e in _linhas("65")} == {nfe.PORTAL_SVRS_NFCE.url_pagina}

    def test_uf_com_autorizador_proprio_na_nfe_mas_fora_da_pagina_nao_herda_a_svrs(self) -> None:
        sem_fonte = set(_dado()["nfce"]["ufs_sem_fonte_oficial"])
        assert {"MG", "BA", "PE", "MA"} <= sem_fonte
        assert not [e for e in _linhas("65") if e["uf"] in sem_fonte]
        # a SVRS da NFC-e está no dado (autorizador), mas sem UF ligada a ela
        assert "SVRS" not in _dado()["nfce"]["uf_autorizador"].values()
        svrs_nfce = [
            s for s in _dado()["servicos"] if s["modelo"] == "65" and s["autorizador"] == "SVRS"
        ]
        assert {s["servico"] for s in svrs_nfce} >= {"RecepcaoEvento", "NFeAutorizacao"}

    def test_cada_uf_sem_fonte_oficial_tem_linha_de_terceiro_ou_pendencia(self) -> None:
        terceiro = json.loads(
            (RAIZ / "data" / "endpoints_nfe_acbr.json").read_text(encoding="utf-8")
        )
        com_terceiro = {e["uf"] for e in terceiro if e["modelo"] == "65"}
        assert com_terceiro == set(_dado()["nfce"]["ufs_sem_fonte_oficial"])
        assert "NFC-e (65) nas 20 UF sem tabela própria" in PENDENCIAS

    def test_evento_e_demais_servicos_da_nfce_vem_da_oficial_onde_ela_cobre(self) -> None:
        servicos = {e["servico"] for e in _linhas("65")}
        assert servicos == {
            "NFeAutorizacao", "NFeRetAutorizacao", "NFeInutilizacao",
            "NFeConsultaProtocolo", "NFeStatusServico", "NFeRecepcaoEvento",
        }  # fmt: skip
        evento_sp = next(
            e for e in _linhas("65") if _chave(e) == ("SP", "65", "2", "NFeRecepcaoEvento")
        )
        assert (
            evento_sp["url"]
            == "https://homologacao.nfce.fazenda.sp.gov.br/ws/NFeRecepcaoEvento4.asmx"
        )


class TestSvcDaNfe:
    """Linhas da SVC-AN e da SVC-RS por UF (MOC 7.0 Anexo III §2.1.3.4), das tabelas SVC-AN/SVC-RS das páginas oficiais."""

    SERVICOS: ClassVar[set[str]] = {
        "NFeAutorizacaoSVC",
        "NFeConsultaProtocoloSVC",
        "NFeRecepcaoEventoSVC",
        "NFeStatusServicoSVC",
    }

    def test_quatro_servicos_por_uf_e_ambiente_sem_inutilizacao_nem_cce(self) -> None:
        linhas = _linhas_svc()
        assert len(linhas) == 27 * 2 * 4
        assert {e["servico"] for e in linhas} == self.SERVICOS
        assert {e["modelo"] for e in linhas} == {"55"}
        assert len({_chave(e) for e in linhas}) == len(linhas)
        assert {(e["uf"], e["ambiente"]) for e in linhas} == {
            (uf, a) for uf in UFS for a in ("1", "2")
        }

    def test_a_uf_vai_para_a_svc_da_lista_do_ambiente_da_pagina(self) -> None:
        contingencia = _dado()["contingencia"]
        for e in _linhas_svc():
            assert e["uf"] in contingencia[e["ambiente"]][e["autorizador"]], e
            assert e["autorizador"] in {"SVC-AN", "SVC-RS"}

    def test_producao_confere_com_o_mapa_do_projeto(self) -> None:
        mapa = json.loads((RAIZ / "data" / "contingencia_uf.json").read_text(encoding="utf-8"))
        em_producao = {e["uf"]: e["autorizador"] for e in _linhas_svc() if e["ambiente"] == "1"}
        assert em_producao == {
            **{uf: "SVC-AN" for uf in mapa["svc_an"]},
            **{uf: "SVC-RS" for uf in mapa["svc_rs"]},
        }

    def test_pi_muda_de_svc_em_homologacao_e_a_linha_diz_qual(self) -> None:
        pi = {
            (e["ambiente"], e["servico"]): e["autorizador"]
            for e in _linhas_svc()
            if e["uf"] == "PI"
        }
        assert {a for (amb, _), a in pi.items() if amb == "1"} == {"SVC-AN"}
        assert {a for (amb, _), a in pi.items() if amb == "2"} == {"SVC-RS"}

    def test_url_e_a_da_tabela_da_svc_na_pagina_nao_a_da_uf(self) -> None:
        tabela = {
            (s["autorizador"], s["ambiente"], s["servico"]): s["url"]
            for s in _dado()["servicos"]
            if s["modelo"] == "55" and s["autorizador"] in {"SVC-AN", "SVC-RS"}
        }
        rotulo = {
            "NFeAutorizacaoSVC": "NFeAutorizacao",
            "NFeConsultaProtocoloSVC": "NfeConsultaProtocolo",
            "NFeRecepcaoEventoSVC": "RecepcaoEvento",
            "NFeStatusServicoSVC": "NfeStatusServico",
        }
        for e in _linhas_svc():
            assert e["url"] == tabela[(e["autorizador"], e["ambiente"], rotulo[e["servico"]])]
        go_hom = next(
            e for e in _linhas_svc() if _chave(e) == ("GO", "55", "2", "NFeAutorizacaoSVC")
        )
        assert go_hom["autorizador"] == "SVC-RS"
        assert (
            go_hom["url"]
            == "https://nfe-homologacao.svrs.rs.gov.br/ws/NfeAutorizacao/NFeAutorizacao4.asmx"
        )
        ac_prod = next(
            e for e in _linhas_svc() if _chave(e) == ("AC", "55", "1", "NFeConsultaProtocoloSVC")
        )
        assert (
            ac_prod["url"]
            == "https://www.sefazvirtual.fazenda.gov.br/NFeConsultaProtocolo4/NFeConsultaProtocolo4.asmx"
        )

    def test_svc_nao_tem_linha_de_inutilizacao_nem_de_cce(self) -> None:
        assert not [e for e in _linhas_svc() if "Inutilizacao" in e["servico"]]

    @pytest.mark.parametrize(("posicao", "svc"), [(-2, "SVC-AN"), (-1, "SVC-RS")])
    def test_tabela_da_svc_sem_servico_do_catalogo_aborta_citando_a_svc(
        self, posicao: int, svc: str
    ) -> None:
        """Ordem das tabelas na página: ..., SVAN, SVRS, SVC-AN, SVC-RS, AN (o AN não tem a consulta)."""
        pagina = PRODUCAO()
        celula = list(re.finditer(r"<td[^>]*>\s*NfeConsultaProtocolo\s*</td>", pagina))[posicao]
        inicio = pagina.rindex("<tr", 0, celula.start())
        fim = pagina.index("</tr>", celula.end()) + len("</tr>")
        with pytest.raises(ErroExtracao, match=re.escape(f"{svc} sem ['NfeConsultaProtocolo']")):
            _extrair(producao=pagina[:inicio] + pagina[fim:])
