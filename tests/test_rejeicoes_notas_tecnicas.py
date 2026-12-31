"""Rejeições criadas pelas notas técnicas do CT-e e do MDF-e no catálogo (`data/rejeicoes.json`).

O catálogo é gerado por `scripts/extrair_rejeicoes.py` e lido uma vez por processo (`app.core.rejeicoes`). Código fora dele
não é veredito: a resposta do autorizador deixa o documento em `situacao_incerta` e trava a nova tentativa. O que se prova:

- a varredura das notas pelo texto corrido do PDF (o extrator lê pelo layout) não acha código fora do catálogo, e a nota e a
  página que o registro cita trazem mesmo o código;
- todo código que `docs/DECISOES.md` e as recusas do motor citam está no catálogo;
- pela rota, com o autorizador falso devolvendo cada código novo: documento `rejeitado` e nova tentativa aceita.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import pytest
from app.contrato_v2.contingencia import estado_da_linha
from app.core import rejeicoes, resiliencia
from app.db.models.contingencia import STATUS_REJEITADA, DocumentoContingencia
from app.exportacao.processamento import _arquivo_emitido
from pypdf import PdfReader
from scripts import extrair_rejeicoes as extrator

from tests.contrato_v2_transportes_comum import emitir, preparar
from tests.test_contrato_v2_tags_rotas import novo

RAIZ = Path(__file__).resolve().parent.parent
NOTAS = {"cte": extrator.NOTAS_CTE, "mdfe": extrator.NOTAS_MDFE}
#: Código e efeito no texto corrido: "Obrig. 930 Rej.", "524. Rej.", "526 Rej;".
CODIGO = re.compile(r"(?<![0-9.])([0-9]{3,4})[.,;]?\s+Rej\b")
#: No Anexo I do CT-e, H029 a H031 trazem as colunas trocadas: "Rej. 891 Obrig.", "Rej. 892 Obrig,".
CODIGO_TROCADO = re.compile(r"\bRej[.,;]?\s+([0-9]{3,4})\s+Obrig\b")
_MOC = "sources/oficiais/insumos-2026-12-03"
#: Fonte -> (PDF com as regras da autorização, quantos códigos diferentes ele traz). O CT-e OS está no Anexo I do CT-e; o Anexo
#: I do BP-e é só leiaute, e as regras dele estão na Visão Geral.
MANUAIS = {
    "cte": (f"{_MOC}/cte/manuais/CTe-Anexo-I-Leiaute-RV.pdf", 269),
    "mdfe": (f"{_MOC}/mdfe/manuais/MDFe-Anexo-I-Leiaute-RV.pdf", 125),
    "bpe": (f"{_MOC}/bpe/manuais/MOC-BPe-VisaoGeral-v1.00b.pdf", 167),
}
REGISTROS = {
    (r["fonte"], r["codigo"]): r
    for r in json.loads(extrator.SAIDA.read_text(encoding="utf-8"))["rejeicoes"]
}
#: Código da rejeição nas recusas do motor: no texto, no argumento nomeado ou depois do identificador da regra.
RECUSA = re.compile(
    r'(?:rejeição |(?:regra|rejeicao|duplicada|invalida)="|"F[0-9]+[a-z]?",\s+")([0-9]{3,4})\b'
)
#: Fonte do catálogo de cada pacote que recusa.
PACOTES = {"cte": ("app/cte", "app/cteos", "app/ctesimp"), "mdfe": ("app/mdfe",)}
#: Módulos dos eventos: as regras deles estão na Visão Geral dos MOC, e só as da recepção entram no catálogo.
DE_EVENTO = ("evento", "cancelamento")


@lru_cache
def _paginas(arquivo: str) -> tuple[str, ...]:
    return tuple(p.extract_text() or "" for p in PdfReader(str(RAIZ / arquivo)).pages)


@pytest.mark.parametrize(
    ("fonte", "nota", "arquivo"), [(f, n, a) for f, notas in NOTAS.items() for n, a in notas]
)
def test_todo_codigo_da_nota_esta_no_catalogo_com_a_nota_e_a_pagina(fonte, nota, arquivo) -> None:
    achados = {
        (codigo, pagina)
        for pagina, texto in enumerate(_paginas(arquivo), start=1)
        for codigo in CODIGO.findall(texto)
    }
    assert achados
    sem_registro = {
        (codigo, pagina)
        for codigo, pagina in achados
        if f"{nota}, p. {pagina}" not in REGISTROS.get((fonte, codigo), {}).get("notas", ())
    }
    assert sem_registro == set()


@pytest.mark.parametrize("fonte", MANUAIS)
def test_todo_codigo_do_manual_esta_no_catalogo_e_a_contagem_confere(fonte) -> None:
    """Leitura independente do extrator (texto corrido, e não layout): código que ele perder quebra aqui."""
    arquivo, quantos = MANUAIS[fonte]
    texto = "\n".join(_paginas(arquivo))
    no_pdf = {*CODIGO.findall(texto), *CODIGO_TROCADO.findall(texto)}
    no_catalogo = {c for f, c in REGISTROS if f == fonte}
    assert no_pdf - no_catalogo == set()
    assert len(no_pdf) == quantos
    if fonte != "bpe":
        # E o contrário: registro sem nota nem Visão Geral veio do Anexo.
        assert {c for c in no_catalogo if "notas" not in REGISTROS[(fonte, c)]} <= no_pdf


@pytest.mark.parametrize("fonte", ["cte", "mdfe"])
def test_todo_codigo_das_regras_gerais_da_recepcao_esta_no_catalogo(fonte) -> None:
    """MOC, Visão Geral, §4.1, e o consumo indevido do §8."""
    _, arquivo, (primeira, ultima), consumo = next(f for f in extrator.FONTES if f["id"] == fonte)[
        "geral"
    ]
    paginas = _paginas(arquivo)
    recepcao = {c for t in paginas[primeira - 1 : ultima] for c in CODIGO.findall(t)}
    assert len(recepcao) == {"cte": 41, "mdfe": 38}[fonte]
    assert "678" in paginas[consumo - 1]
    assert {c for c in recepcao | {"678"} if (fonte, c) not in REGISTROS} == set()


def test_a_nota_e_a_pagina_citadas_trazem_o_codigo() -> None:
    arquivos = {nota: arquivo for notas in NOTAS.values() for nota, arquivo in notas}
    arquivos |= {f["geral"][0]: f["geral"][1] for f in extrator.FONTES if "geral" in f}
    citadas = 0
    for (_, codigo), registro in REGISTROS.items():
        for citacao in registro.get("notas", ()):
            nota, pagina = citacao.rsplit(", p. ", 1)
            assert re.search(rf"\b{codigo}\b", _paginas(arquivos[nota])[int(pagina) - 1]), citacao
            citadas += 1
    assert citadas > 300


def test_todo_codigo_citado_nas_decisoes_e_nas_recusas_do_motor_esta_no_catalogo() -> None:
    decisoes = (RAIZ / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    citados: dict[str, set[str]] = {}
    for fonte, titulo in (("cte", "CT-e e CT-e OS"), ("mdfe", "MDF-e")):
        (lista,) = re.findall(rf"(?m)^- Rejeições das notas, {titulo}: ([0-9, ]+)\.$", decisoes)
        do_motor = {
            codigo
            for pacote in PACOTES[fonte]
            for arquivo in (RAIZ / pacote).glob("*.py")
            if not arquivo.stem.startswith(DE_EVENTO)
            for codigo in RECUSA.findall(arquivo.read_text(encoding="utf-8"))
        }
        assert len(do_motor) > 30
        citados[fonte] = set(lista.split(", ")) | do_motor
        assert {c for c in lista.split(", ") if not REGISTROS[(fonte, c)].get("notas")} == set()
    assert {
        (f, c) for f, codigos in citados.items() for c in codigos if (f, c) not in REGISTROS
    } == set()


def test_todo_codigo_citado_nos_eventos_esta_no_catalogo_ou_na_visao_geral_do_moc() -> None:
    """As regras de evento e de cancelamento ficam fora do catálogo; a fonte delas é a Visão Geral. O cancelamento do CT-e cita
    também a regra do MDF-e que o carrega (609)."""
    da_visao_geral = {
        codigo
        for fonte in extrator.FONTES
        if fonte["id"] in PACOTES
        for pagina in _paginas(fonte["geral"][1])
        for codigo in CODIGO.findall(pagina)
    }
    citados = {
        (fonte, codigo)
        for fonte, pacotes in PACOTES.items()
        for pacote in pacotes
        for arquivo in (RAIZ / pacote).glob("*.py")
        if arquivo.stem.startswith(DE_EVENTO)
        for codigo in RECUSA.findall(arquivo.read_text(encoding="utf-8"))
    }
    assert {("cte", "528"), ("cte", "609"), ("cte", "862")} <= citados
    assert {
        (f, c) for f, c in citados if (f, c) not in REGISTROS and c not in da_visao_geral
    } == set()


def test_leitura_da_nota_com_codigo_centrado_pontuacao_trocada_e_paragrafo_colado() -> None:
    texto = "\n".join(
        (
            "        Se Tipo do CTe= 1:                                    Rejeição: Mensagem que",
            " G01a   continua aqui               Obrig.    711    Rej.     começa antes",
            "        e acaba",
            "",
            " F02    Sem prefixo                 Obrig;    1234.  Rej;     Serviço parado (curto",
            "        e com ponto                                           prazo)",
            "  Um   parágrafo   justificado   colado   na   tabela   não   entra   na   mensagem",
            "",
            " 003    Outra                       Futura    310    Rej.     Rejeição: Primeira",
            "                                                              [chCTe: 9]",
            "        E mais uma                                            Rejeição: Segunda",
        )
    )
    um, dois, tres = extrator.extrair_regras_da_nota(texto, "NT X")
    assert (um["codigo"], um["regra"], um["mensagem"], um["condicao"]) == (
        "711",
        "G01a",
        "Mensagem que começa antes",
        "continua aqui e acaba",
    )
    assert (dois["codigo"], dois["regra"], dois["mensagem"]) == (
        "1234",
        "F02",
        "Serviço parado (curto prazo)",
    )
    assert dois["condicao"].startswith("Sem prefixo") and "parágrafo" not in dois["condicao"]
    assert (tres["regra"], tres["mensagem"]) == (None, "Primeira")
    assert {i["nota"] for i in (um, dois, tres)} == {"NT X, p. 1"}


def test_codigo_no_meio_da_celula_leva_a_regra_e_a_condicao_de_cima() -> None:
    texto = "\n".join(
        (
            " F96a   Se informado o vale                                    Rejeição: CNPJ inválido",
            "        pedágio                     Obrig.    732    Rej.",
            "        e o fornecedor",
            " F97    Regra seguinte, sem linha   Obrig.    733    Rej.     Rejeição: Outra",
            " F98    Regra de código embaixo",
        )
    )
    primeira, segunda = extrator.extrair_regras_da_nota(texto, "MOC")
    assert (primeira["regra"], primeira["condicao"]) == (
        "F96a",
        "Se informado o vale pedágio e o fornecedor",
    )
    assert (segunda["regra"], segunda["condicao"]) == ("F97", "Regra seguinte, sem linha")


def test_linha_irregular_do_anexo_tambem_entra() -> None:
    """Regras do Anexo I fora do leiaute regular, como a do código depois do efeito ("Rej. 891 Obrig.")."""
    por_codigo = {
        ("cte", "837"): "Data e hora da viagem deve ser informada para tipo de fretamento eventual",
        ("cte", "891"): "Chave de acesso do BP-e referenciado inválida",
        ("cte", "892"): "BP-e referenciado inexistente",
        ("cte", "893"): "BP-e referenciado com diferença de Chave de Acesso",
        ("mdfe", "732"): "CNPJ do fornecedor do vale pedágio inválido.",
    }
    for chave, mensagem in por_codigo.items():
        assert REGISTROS[chave]["mensagem"] == mensagem and "notas" not in REGISTROS[chave]
    assert not {c for f, c in REGISTROS if f in NOTAS and c.startswith("20") and len(c) == 4}


def test_a_nota_so_completa_o_que_o_anexo_nao_traz() -> None:
    def item(codigo: str, mensagem: str, regra: str | None = None, nota: str | None = None):
        base = {"codigo": codigo, "tipo": "rejeicao", "mensagem": mensagem, "regra": regra}
        return {**base, "condicao": f"condição {mensagem}", **({"nota": nota} if nota else {})}

    do_anexo, simples = extrator._reunir(
        [
            item("203", "do anexo", "G1"),
            item("203", "da nota", "G1a", "NT 1, p. 2"),
            item("909", "do Simples", None, "NT 1, p. 3"),
            item("909", "do PAA", "PAA01", "NT 2, p. 4"),
            item("909", "do PAA", "PAA01", "NT 2, p. 4"),
        ]
    )
    assert (do_anexo["mensagem"], do_anexo["variantes"]) == ("do anexo", [])
    assert [r["regra"] for r in do_anexo["regras"]] == ["G1"] and do_anexo["notas"] == [
        "NT 1, p. 2"
    ]
    # A causa é a da mensagem primária, mesmo quando só a outra regra tem identificador.
    assert (simples["mensagem"], simples["condicao"]) == ("do Simples", "condição do Simples")
    assert (simples["regra"], simples["regras"], simples["variantes"]) == (None, [], ["do PAA"])
    assert simples["notas"] == ["NT 1, p. 3", "NT 2, p. 4"]


# ------------------------------------------------------------------ pela rota

#: O número ficou com o autorizador, então a nova tentativa sai com outro (`CSTAT_NUMERO_OCUPADO`).
NUMERO_OCUPADO = {"205", "224"}


@pytest.fixture(autouse=True)
def _circuitos_limpos():
    resiliencia.registro_padrao.resetar()
    yield
    resiliencia.registro_padrao.resetar()


@pytest.fixture
async def sefaz(sessao_db, tenant_pronto, transporte_falso):
    return await preparar(sessao_db, transporte_falso)


def _novos(fonte: str) -> list[str]:
    """Os códigos que as notas trouxeram, e os do Anexo I que a leitura antiga perdia."""
    anexo = next(f["arquivo"] for f in extrator.FONTES if f["id"] == fonte)
    do_anexo = {
        i["codigo"] for i in extrator.extrair_regras(extrator._texto(RAIZ / anexo, layout=True))
    }
    return [c for f, c in REGISTROS if f == fonte and c not in do_anexo]


@pytest.mark.parametrize(
    ("modelo", "fonte", "parte"),
    [
        ("cte", "cte", 0),
        ("cteos", "cte", 1),
        ("cte-simplificado", "cte", 2),
        ("mdfe", "mdfe", None),
    ],
)
async def test_cada_codigo_das_notas_rejeita_e_libera_a_nova_tentativa(
    modelo, fonte, parte, cliente, tenant_pronto, sefaz
) -> None:
    """Cada documento substitui o anterior, rejeitado com o código de antes: um pedido prova as duas coisas."""
    novos = [c for c in _novos(fonte) if c not in rejeicoes.ESPERA_TRANSPORTE[fonte]]
    assert len(novos) >= (60 if fonte == "mdfe" else 200)
    # A tabela do CT-e é uma só: cada modelo leva um terço dela.
    codigos = novos if parte is None else novos[parte::3]
    anterior, numero = None, None
    for codigo in codigos:
        sefaz.cstat = codigo
        corpo = novo(modelo)
        if anterior is not None:
            corpo["substitui_referencia"] = anterior[0]
        resposta = await emitir(cliente, tenant_pronto, modelo, corpo)
        assert resposta.status_code == 201, (codigo, anterior, resposta.text)
        saida = resposta.json()
        assert saida["estado"] == "rejeitado", (codigo, saida)
        assert saida["rejeicao"]["cStat"] == codigo
        assert saida["rejeicao"]["orientacao"]["fonte"] == fonte
        if anterior is not None:
            assert (saida["numero"] == numero) is (anterior[1] not in NUMERO_OCUPADO), anterior
        anterior, numero = (corpo["referencia"], codigo), saida["numero"]
    assert sefaz.envios["documento"] == len(codigos)
    sefaz.cstat = "100"
    corpo = {**novo(modelo), "substitui_referencia": anterior[0]}
    autorizado = await emitir(cliente, tenant_pronto, modelo, corpo)
    assert autorizado.json()["estado"] == "autorizado", autorizado.text


@pytest.mark.parametrize(
    ("modelo", "codigo"),
    [
        (modelo, codigo)
        for modelo, fonte in (("cte", "cte"), ("cteos", "cte"), ("mdfe", "mdfe"))
        for codigo in sorted(rejeicoes.ESPERA_TRANSPORTE[fonte])
    ],
)
async def test_seguir_a_orientacao_da_espera_nao_da_conflito(
    modelo, codigo, cliente, tenant_pronto, sefaz
) -> None:
    """Serviço paralisado e consumo indevido não são veredito: a orientação manda reconsultar, e só depois reenviar."""
    cab = tenant_pronto["cabecalho"]
    sefaz.cstat = codigo
    corpo = novo(modelo)
    resposta = (await emitir(cliente, tenant_pronto, modelo, corpo)).json()
    assert resposta["estado"] == "situacao_incerta", resposta
    orientacao = resposta["rejeicao"]["orientacao"]
    assert (orientacao["classe"], orientacao["retentavel"]) == ("ESPERAR", True)
    do_catalogo = await cliente.get(
        f"/v1/rejeicoes/{'58' if modelo == 'mdfe' else '57'}/{codigo}", headers=cab
    )
    assert do_catalogo.json()["acao"] == orientacao["acao"]
    acao = orientacao["acao"]
    passo = re.search(r"`POST (/v2/\S+)`", acao)
    assert passo is not None and passo.start() < acao.index("substitui_referencia")

    sefaz.cstat = "100"
    nova = {**novo(modelo), "substitui_referencia": corpo["referencia"]}
    # Sem o passo indicado, a nova tentativa é o conflito que a orientação evita.
    assert (await emitir(cliente, tenant_pronto, modelo, nova)).status_code == 409
    caminho = passo[1].format(modelo=modelo, referencia=corpo["referencia"])
    reconsulta = await cliente.post(caminho, headers=cab)
    assert reconsulta.status_code == 200, reconsulta.text
    estado = reconsulta.json()["estado"]
    assert estado == "erro_envio" and f"`{estado}`" in acao
    reenviado = await emitir(cliente, tenant_pronto, modelo, nova)
    assert reenviado.status_code == 201, reenviado.text
    assert (reenviado.json()["estado"], reenviado.json()["numero"]) == ("autorizado", 1)


@pytest.mark.parametrize(
    ("modelo", "estado"),
    [("55", "denegado"), ("57", "rejeitado"), ("58", "rejeitado"), ("67", "rejeitado")],
)
def test_302_so_e_denegacao_onde_o_modelo_a_tem(modelo, estado) -> None:
    """No MDF-e, 302 é falta de informação de pagamento (NT MDF-e 2025.001, F55b)."""
    linha = DocumentoContingencia(
        modelo=modelo, autorizador="normal", status=STATUS_REJEITADA, ultimo_cstat="302"
    )
    assert estado_da_linha(linha) == estado


async def test_exportacao_do_mdfe_rejeitado_com_302_nao_diz_denegado(
    cliente, tenant_pronto, sefaz
) -> None:
    from app.db.models.invoice import FiscalDocument

    from tests.contrato_v2_transportes_comum import linha

    sefaz.cstat = "302"
    assert (await emitir(cliente, tenant_pronto, "mdfe", novo("mdfe"))).status_code == 201
    arquivo = _arquivo_emitido(await linha(FiscalDocument), False)
    assert arquivo is not None and (arquivo.situacao, arquivo.cstat) == ("rejeitado", "302")


async def test_a_rota_do_catalogo_diz_a_nota_e_a_pagina(cliente, tenant_pronto) -> None:
    cab = tenant_pronto["cabecalho"]
    corpo = (await cliente.get("/v1/rejeicoes/57/933", headers=cab)).json()
    assert corpo["mensagem"] == "Chave de acesso do CTe complementado muito antiga"
    assert corpo["notas"] == ["NT CT-e 2024.001 v1.04, p. 6", "NT CT-e 2025.001 v1.14b, p. 20"]
    assert (await cliente.get("/v1/rejeicoes/55/204", headers=cab)).json()["notas"] == []
