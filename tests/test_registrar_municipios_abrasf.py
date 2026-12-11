"""Cadastro versionado de municípios ABRASF 2.04 (`data/nfse-municipios-abrasf.json`) e sua aplicação.

O arquivo versionado está vazio de propósito (nenhuma fonte confirma endpoint por ambiente); estes testes
provam as regras com entradas e fontes fictícias e a aplicação em `municipios_nfse` contra Postgres real.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app.db.models.municipio import MunicipioNFSe, ProvedorNFSe
from scripts import registrar_municipios_abrasf as registro
from sqlalchemy import delete, select

CODIGO = "1100015"  # Alta Floresta D'Oeste/RO, do catálogo IBGE versionado
FONTES = {
    "F-TESTE-HOMOLOG": "https://homologacao.prefeitura-ficticia.test/ws/nfse.asmx?WSDL",
    "F-TESTE-PRODUCAO": "https://nfse.prefeitura-ficticia.test/ws/nfse.asmx?WSDL",
}
IBGE = {CODIGO: {"codigo_ibge": CODIGO, "nome": "Alta Floresta D'Oeste", "uf": "RO"}}


def _entrada(**campos) -> dict:
    entrada = {
        "codigo_ibge": CODIGO,
        "provedor": "abrasf_2_04",
        "versao_layout": "2.04",
        "ambientes": {
            "homologacao": {
                "url": "https://homologacao.prefeitura-ficticia.test/ws/nfse.asmx",
                "fonte_id": "F-TESTE-HOMOLOG",
            },
            "producao": {
                "url": "https://nfse.prefeitura-ficticia.test/ws/nfse.asmx",
                "fonte_id": "F-TESTE-PRODUCAO",
            },
        },
    }
    entrada.update(campos)
    return entrada


def _validar(*entradas: dict):
    return registro.validar({"municipios": list(entradas)}, fontes=FONTES, ibge=IBGE)


class TestArquivoVersionado:
    def test_arquivo_do_repositorio_e_valido_e_vazio(self, capsys) -> None:
        assert registro.carregar() == []
        assert registro.main(["--check"]) == 0
        assert "municípios no cadastro ABRASF 2.04: 0" in capsys.readouterr().out

    def test_arquivo_invalido_nao_aplica(self, tmp_path: Path, capsys) -> None:
        arquivo = tmp_path / "cadastro.json"
        arquivo.write_text(json.dumps({"municipios": [_entrada(codigo_ibge="0000000")]}))
        assert registro.main(["--arquivo", str(arquivo)]) == 2
        assert "fora de data/ibge_municipios.json" in capsys.readouterr().out


class TestRegras:
    def test_entrada_valida(self) -> None:
        (item,) = _validar(_entrada(homologado=True, exige_credencial_municipal=True))
        assert item.codigo_ibge == CODIGO
        assert item.nome == "Alta Floresta D'Oeste"
        assert item.url_homologacao.startswith("https://homologacao.")
        assert item.url_producao.startswith("https://nfse.")
        assert item.fonte_url == FONTES["F-TESTE-PRODUCAO"]
        assert item.homologado is True
        assert item.exige_credencial_municipal is True
        assert (item.assina_rps, item.assina_lote) == (True, True)

    def test_so_homologacao_grava_a_fonte_de_homologacao(self) -> None:
        entrada = _entrada()
        del entrada["ambientes"]["producao"]
        (item,) = _validar(entrada)
        assert item.url_producao is None
        assert item.fonte_url == FONTES["F-TESTE-HOMOLOG"]

    def test_so_producao(self) -> None:
        entrada = _entrada()
        del entrada["ambientes"]["homologacao"]
        (item,) = _validar(entrada)
        assert item.url_homologacao is None

    @pytest.mark.parametrize(
        ("campos", "trecho"),
        [
            ({"provedor": "ginfes"}, "abrasf_2_04"),
            ({"versao_layout": "2.03"}, "abrasf_2_04"),
            ({"ambientes": {}}, "ao menos um"),
            ({"ambientes": {"teste": {}}}, "ao menos um"),
            (
                {
                    "ambientes": {
                        "producao": {"url": "http://x.test/ws", "fonte_id": "F-TESTE-PRODUCAO"}
                    }
                },
                "https",
            ),
            (
                {
                    "ambientes": {
                        "producao": {"url": "https://10.0.0.1/ws", "fonte_id": "F-TESTE-PRODUCAO"}
                    }
                },
                "recusada",
            ),
            (
                {
                    "ambientes": {
                        "producao": {
                            "url": "https://nfse.prefeitura-ficticia.test/ws",
                            "fonte_id": "F-X",
                        }
                    }
                },
                "sources/manifest.yaml",
            ),
            (
                {
                    "ambientes": {
                        "producao": {
                            "url": "https://outro-host.test/ws",
                            "fonte_id": "F-TESTE-PRODUCAO",
                        }
                    }
                },
                "host",
            ),
        ],
        ids=[
            "provedor",
            "versao",
            "sem_ambiente",
            "ambiente_desconhecido",
            "http",
            "host_interno",
            "fonte_fora_do_manifesto",
            "host_divergente",
        ],
    )
    def test_entrada_recusada(self, campos, trecho) -> None:
        with pytest.raises(registro.CadastroInvalido, match=trecho):
            _validar(_entrada(**campos))

    def test_municipio_repetido(self) -> None:
        with pytest.raises(registro.CadastroInvalido, match="repetido"):
            _validar(_entrada(), _entrada())

    def test_fontes_do_manifesto_real(self) -> None:
        fontes = registro._fontes(registro.MANIFESTO)
        assert fontes["F-GOIANIA-WSDL-ABRASF204"].startswith("https://nfse.issnetonline.com.br/")


class TestAplicacao:
    @pytest.fixture
    async def limpo(self, sessao_db):
        await sessao_db.execute(delete(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == CODIGO))
        await sessao_db.commit()
        yield sessao_db
        await sessao_db.execute(delete(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == CODIGO))
        await sessao_db.commit()

    async def _linha(self, sessao) -> MunicipioNFSe | None:
        sessao.expire_all()
        return (
            await sessao.execute(select(MunicipioNFSe).where(MunicipioNFSe.codigo_ibge == CODIGO))
        ).scalar_one_or_none()

    async def test_dry_run_nao_grava(self, limpo) -> None:
        resultado = await registro.aplicar(_validar(_entrada()), dry_run=True)
        assert resultado == {"inseridos": 1, "atualizados": 0}
        assert await self._linha(limpo) is None

    async def test_insere_e_atualiza_sem_desfazer_homologacao(self, limpo) -> None:
        assert await registro.aplicar(_validar(_entrada()), dry_run=False) == {
            "inseridos": 1,
            "atualizados": 0,
        }
        linha = await self._linha(limpo)
        assert linha.provedor is ProvedorNFSe.ABRASF_2_04
        assert linha.versao_layout == "2.04"
        assert linha.url_producao == "https://nfse.prefeitura-ficticia.test/ws/nfse.asmx"
        assert linha.homologado is False

        linha.homologado = True
        await limpo.commit()
        entrada = _entrada(assina_lote=False)
        del entrada["ambientes"]["producao"]
        assert await registro.aplicar(_validar(entrada), dry_run=False) == {
            "inseridos": 0,
            "atualizados": 1,
        }
        linha = await self._linha(limpo)
        assert linha.homologado is True, "o arquivo não desfaz emissão real"
        assert linha.url_producao is None
        assert linha.assina_lote is False


def test_main_aplica_o_arquivo(tmp_path: Path, monkeypatch, capsys) -> None:
    """`main` valida e entrega à aplicação; a aplicação em si é provada contra o banco acima."""
    arquivo = tmp_path / "cadastro.json"
    arquivo.write_text(json.dumps({"municipios": [_entrada()]}))
    monkeypatch.setattr(registro, "_fontes", lambda _manifesto: FONTES)
    chamadas: list[tuple[list, bool]] = []

    async def aplicar(registros, *, dry_run):
        chamadas.append((registros, dry_run))
        return {"inseridos": 1, "atualizados": 0}

    monkeypatch.setattr(registro, "aplicar", aplicar)

    assert registro.main(["--arquivo", str(arquivo), "--dry-run"]) == 0
    assert "(dry-run, nada gravado)" in capsys.readouterr().out
    assert registro.main(["--arquivo", str(arquivo)]) == 0
    assert "inseridos: 1 | atualizados: 0" in capsys.readouterr().out
    assert [(len(registros), dry_run) for registros, dry_run in chamadas] == [(1, True), (1, False)]
