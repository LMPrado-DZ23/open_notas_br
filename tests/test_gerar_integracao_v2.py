"""ONB-001: a página de integração do v2 é gerada do código e o `--check` pega divergência."""

from __future__ import annotations

import json

from app.api.v2.documentos import EventoNfeV2In
from app.contrato_v2.econf import EXEMPLO, DadosCancelamentoConciliacaoIn, DadosConciliacaoIn
from scripts import gerar_integracao_v2 as gerador


def test_pagina_versionada_confere_com_o_codigo(capsys):
    assert gerador.main(["--check"]) == 0


def test_pagina_cobre_rotas_corpos_erros_estados_e_avisos():
    texto = gerador.montar()
    for trecho in (
        "| `POST` | `/v2/{modelo}/documentos` |",
        "| `GET` | `/v2/{modelo}/documentos/{referencia}/pdf` |",
        "| `POST` | `/v2/{modelo}/inutilizacoes` |",
        "### `PedidoV2NumeradoIn`",
        "| `NUMERO_EM_USO` | 409 |",
        "`situacao_incerta`",
        "`nao_registrado`",
        "`certificado.vencendo`",
        "`servico.degradado`",
    ):
        assert trecho in texto, trecho


def test_exemplos_da_conciliacao_sao_aceitos_pela_rota():
    texto = gerador.montar()
    for exemplo, tipo in (
        (gerador.EXEMPLO_CONCILIACAO, DadosConciliacaoIn),
        (gerador.EXEMPLO_CANCELAMENTO, DadosCancelamentoConciliacaoIn),
    ):
        assert exemplo in texto
        assert isinstance(EventoNfeV2In.model_validate_json(exemplo).dados, tipo)


def test_o_exemplo_do_guia_e_o_do_openapi():
    assert json.loads(gerador.EXEMPLO_CONCILIACAO) == EXEMPLO
    assert EventoNfeV2In.model_json_schema()["examples"] == [EXEMPLO]


def test_check_falha_com_a_pagina_defasada(tmp_path, monkeypatch, capsys):
    defasada = tmp_path / "contrato-v2.md"
    defasada.write_text("# escrita à mão\n", encoding="utf-8")
    monkeypatch.setattr(gerador, "DESTINO", defasada)
    assert gerador.main(["--check"]) == 1
    assert gerador.main(["--apply"]) == 0
    assert gerador.main(["--check"]) == 0
    monkeypatch.setattr(gerador, "DESTINO", tmp_path / "ausente.md")
    assert gerador.main(["--check"]) == 1
    assert gerador.main([]) == 0
    assert "# Contrato v2" in capsys.readouterr().out
