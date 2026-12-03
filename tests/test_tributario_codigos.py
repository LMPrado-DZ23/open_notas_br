"""Catálogo de códigos fiscais: o XSD manda, o teste cobra.

O que se prova:

- o JSON gerado é **idêntico** ao que o gerador produz agora (defasagem vira falha, não surpresa em produção);
- todo código citado existe na enumeração do XSD oficial **no grupo certo**;
- grupo errado é recusado — `CST 00` vale em `ICMS00` e em `IPITrib`, não em `PISNT`;
- o gerador falha em `--check` quando o arquivo muda, e isso é testado mexendo no arquivo de verdade.
"""

from __future__ import annotations

import json

import pytest
from app.core.schemas import raiz_schemas
from app.tributario import codigos, exigir, grupos, tags, total, valido
from app.tributario.codigos import CodigoInvalido
from scripts import gerar_codigos_fiscais as gerador


class TestFonte:
    def test_json_confere_com_o_xsd(self) -> None:
        """Se o leiaute mudar, o gate acusa aqui — não no cálculo, meses depois."""
        esperado = gerador.montar(raiz_schemas() / gerador.SCHEMA)
        atual = json.loads(gerador.DESTINO.read_text(encoding="utf-8"))
        assert atual == json.loads(json.dumps(esperado))

    def test_sha256_do_schema_registrado(self) -> None:
        bruto = json.loads(gerador.DESTINO.read_text(encoding="utf-8"))
        assert bruto["sha256_fonte"] == gerador._sha256(raiz_schemas() / gerador.SCHEMA)

    def test_check_do_gerador_passa(self) -> None:
        assert gerador.main(["--check"]) == 0

    def test_check_falha_quando_o_arquivo_muda(self, tmp_path, monkeypatch) -> None:
        """`--check` que nunca falha não serve para nada: o teste estraga o arquivo de propósito."""
        estragado = tmp_path / "codigos_fiscais.json"
        estragado.write_text('{"codigos": {}}', encoding="utf-8")
        monkeypatch.setattr(gerador, "DESTINO", estragado)
        assert gerador.main(["--check"]) == 1

    def test_check_falha_sem_arquivo(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(gerador, "DESTINO", tmp_path / "nao-existe.json")
        assert gerador.main(["--check"]) == 1

    def test_schema_ausente_retorna_2(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(gerador, "SCHEMA", "nfe-4.00/inexistente.xsd")
        assert gerador.main(["--check"]) == 2

    def test_apply_grava(self, tmp_path, monkeypatch) -> None:
        destino = tmp_path / "codigos.json"
        monkeypatch.setattr(gerador, "DESTINO", destino)
        assert gerador.main(["--apply"]) == 0
        assert json.loads(destino.read_text(encoding="utf-8"))["codigos"]


class TestCatalogo:
    def test_duas_tags(self) -> None:
        assert tags() == ("CSOSN", "CST")

    def test_total_de_codigos(self) -> None:
        # 110 entradas derivadas do XSD; número muda só quando o leiaute muda.
        assert total() == 110

    def test_grupos_de_icms(self) -> None:
        """CST aparece nos grupos de ICMS, PIS, COFINS e IPI — não nos do Simples (que usam CSOSN)."""
        esperados = {
            "ICMS00",
            "ICMS20",
            "ICMS40",
            "ICMS60",
            "ICMS90",
            "PISNT",
            "COFINSNT",
            "IPITrib",
        }
        assert esperados <= set(grupos("CST"))

    def test_icms40_aceita_tres_codigos(self) -> None:
        """Um grupo pode aceitar mais de um CST: `ICMS40` cobre 40, 41 e 50."""
        assert codigos("ICMS40") == ("40", "41", "50")

    def test_csosn_do_simples(self) -> None:
        assert "ICMSSN900" in grupos("CSOSN")
        assert "101" in codigos("ICMSSN101", "CSOSN")
        assert "900" in codigos("ICMSSN900", "CSOSN")

    def test_valor_valido(self) -> None:
        assert valido("ICMS00", "00") is True
        assert valido("PISNT", "04") is True

    def test_grupo_importa(self) -> None:
        """`00` existe em ICMS e em IPI, não em PISNT — validar só o valor daria falso positivo."""
        assert valido("ICMS00", "00") is True
        assert valido("PISNT", "00") is False

    def test_exigir_devolve_o_valor(self) -> None:
        assert exigir("ICMS00", "00") == "00"

    def test_exigir_recusa_com_lista_do_que_vale(self) -> None:
        with pytest.raises(CodigoInvalido, match="aceitos"):
            exigir("ICMS00", "99")

    def test_grupo_inexistente(self) -> None:
        with pytest.raises(CodigoInvalido, match="não existe"):
            codigos("NAOEXISTE")

    def test_tag_inexistente(self) -> None:
        with pytest.raises(CodigoInvalido, match="tag inexistente"):
            grupos("CFOP")
