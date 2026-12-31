"""ONB-001: a página de integração do v2 é gerada do código e o `--check` pega divergência."""

from __future__ import annotations

import json

from app.api.v2.documentos import EventoNfeV2In
from app.contrato_v2.ator_interessado import DadosAtorInteressadoIn
from app.contrato_v2.econf import DadosCancelamentoConciliacaoIn, DadosConciliacaoIn
from app.contrato_v2.entrega import DadosComprovanteEntregaIn, DadosInsucessoEntregaIn
from app.contrato_v2.eventos_proprios import EXEMPLOS
from app.contrato_v2.exemplos_situacoes import SITUACOES
from app.contrato_v2.prorrogacao import DadosProrrogacaoIn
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


def test_exemplos_dos_eventos_sao_aceitos_pela_rota():
    texto = gerador.montar()
    for exemplo, tipo in (
        (gerador.EXEMPLO_CONCILIACAO, DadosConciliacaoIn),
        (gerador.EXEMPLO_CANCELAMENTO, DadosCancelamentoConciliacaoIn),
        (gerador.EXEMPLO_INSUCESSO, DadosInsucessoEntregaIn),
        (gerador.EXEMPLO_ATOR, DadosAtorInteressadoIn),
        (gerador.EXEMPLO_COMPROVANTE, DadosComprovanteEntregaIn),
        (gerador.EXEMPLO_PRORROGACAO, DadosProrrogacaoIn),
    ):
        assert exemplo in texto
        assert isinstance(EventoNfeV2In.model_validate_json(exemplo).dados, tipo)


def test_o_guia_diz_que_o_136_e_registro():
    texto = gerador.montar()
    assert "`135` ou `136`, e nos dois o evento está registrado" in texto
    assert "**Não envie de novo**" in texto


def test_o_exemplo_do_guia_e_o_do_openapi():
    guia = [
        gerador.EXEMPLO_CONCILIACAO,
        gerador.EXEMPLO_INSUCESSO,
        gerador.EXEMPLO_ATOR,
        gerador.EXEMPLO_COMPROVANTE,
        gerador.EXEMPLO_PRORROGACAO,
    ]
    assert [json.loads(exemplo) for exemplo in guia] == EXEMPLOS
    assert EventoNfeV2In.model_json_schema()["examples"] == EXEMPLOS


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


def test_o_guia_publica_o_mesmo_pedido_que_o_teste_emite():
    texto = gerador.montar()
    for situacao in SITUACOES:
        assert f"### {situacao.titulo}" in texto
        assert json.dumps(situacao.pedido, ensure_ascii=False, indent=2) in texto
