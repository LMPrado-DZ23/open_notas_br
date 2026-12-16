"""Regras comuns de transmissão (`app.core.transmissao`): nome público, um só dono, produção desligada.

1. **Escopo de transmissão público**: `exigir_escopo_de_transmissao` mora em `app.core.transmissao` e todo
   chamador importa de lá. O nome privado antigo (`_exigir_escopo_de_transmissao`, de `nfe_emissao`) não pode
   voltar — nem definido, nem importado, nem acessado como atributo de outro módulo.
2. **Produção por tenant, documento e ambiente**: `exigir_producao_habilitada` não faz nada em homologação e,
   em produção, exige o modelo em `tenant.producao_modelos` **e** o escopo `producao` na chave.
3. **Consulta de produção**: `exigir_escopo_de_consulta` não faz nada em homologação e, em produção, exige escopo
   declarado com `emissao` (o A1 do tenant fala com o autorizador de produção), sem pedir a habilitação do modelo.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.core import transmissao
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.db.models.enums import AmbienteFiscal

RAIZ = Path(__file__).resolve().parents[1]
DONO = "app/core/transmissao.py"
NOME = "exigir_escopo_de_transmissao"


def _modulos() -> list[tuple[str, ast.Module]]:
    return [
        (c.relative_to(RAIZ).as_posix(), ast.parse(c.read_text(encoding="utf-8")))
        for c in sorted((RAIZ / "app").rglob("*.py"))
    ]


def _violacoes(arquivo: str, arvore: ast.Module) -> list[str]:
    """Definição fora do dono, import de outro lugar, ou o nome privado antigo em qualquer forma."""
    achados: list[str] = []
    for no in ast.walk(arvore):
        if isinstance(no, ast.FunctionDef) and no.name.lstrip("_") == NOME and arquivo != DONO:
            achados.append(f"{arquivo}:{no.lineno}: define {no.name} fora de {DONO}")
        elif isinstance(no, ast.ImportFrom):
            for apelido in no.names:
                if apelido.name.lstrip("_") == NOME and no.module != "app.core.transmissao":
                    achados.append(f"{arquivo}:{no.lineno}: importa {apelido.name} de {no.module}")
                elif apelido.name == f"_{NOME}":
                    achados.append(f"{arquivo}:{no.lineno}: importa o nome privado {apelido.name}")
        elif isinstance(no, ast.Attribute) and no.attr == f"_{NOME}":
            achados.append(f"{arquivo}:{no.lineno}: acessa o nome privado .{no.attr}")
    return achados


def test_regra_de_escopo_tem_nome_publico_e_um_so_dono() -> None:
    achados = [v for arquivo, arvore in _modulos() for v in _violacoes(arquivo, arvore)]
    assert not achados, "\n".join(achados)


def test_rotas_que_transmitem_usam_a_regra_publica() -> None:
    """Os chamadores de antes continuam chamando — mover não pode virar remover."""
    chamadores = {
        arquivo
        for arquivo, arvore in _modulos()
        for no in ast.walk(arvore)
        if isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id == NOME
    }
    assert {
        "app/api/v1/contingencia.py",
        "app/api/v1/nfce.py",
        "app/api/v1/nfe_consulta.py",
        "app/api/v1/nfe_emissao.py",
        "app/api/v1/nfe_eventos.py",
        "app/api/v1/nfe_inutilizacao.py",
        "app/api/v1/nfe_recibo.py",
        "app/api/v1/transportes_cteos.py",
        "app/api/v1/transportes_eventos.py",
        "app/api/v1/transportes_eventos_mdfe.py",
        "app/api/v1/transportes_transmissao.py",
        "app/api/v2/documentos.py",
        "app/api/v2/operacoes.py",
        # As rotas da NFCom, da NFAg e da NFGás delegam ao núcleo comum, que chama a regra.
        "app/dfe_servicos/v1.py",
        "app/dfe_servicos/v2.py",
    } <= chamadores


@pytest.mark.parametrize(
    "codigo",
    [
        "from app.api.v1.nfe_emissao import _exigir_escopo_de_transmissao\n",
        "from app.api.v1.nfe_emissao import exigir_escopo_de_transmissao\n",
        "from app.api.v1 import nfe_emissao\nnfe_emissao._exigir_escopo_de_transmissao(t)\n",
        "def _exigir_escopo_de_transmissao(t):\n    pass\n",
    ],
)
def test_varredura_pega_o_retorno_do_nome_privado(codigo: str) -> None:
    assert _violacoes("app/api/v1/qualquer.py", ast.parse(codigo))


def test_escopo_de_transmissao_recusa_chave_legada() -> None:
    with pytest.raises(ErroDeCliente) as erro:
        transmissao.exigir_escopo_de_transmissao(SimpleNamespace(api_key_escopos=None))  # type: ignore[arg-type]
    assert erro.value.codigo is CodigoErro.ESCOPO_INSUFICIENTE
    transmissao.exigir_escopo_de_transmissao(SimpleNamespace(api_key_escopos=["emissao"]))  # type: ignore[arg-type]


def _tenant(modelos: list[str] | None, escopos: list[str] | None) -> SimpleNamespace:
    return SimpleNamespace(producao_modelos=modelos, api_key_escopos=escopos)


@pytest.mark.parametrize(
    ("modelos", "escopos"),
    [(None, None), ([], ["emissao"]), (["nfe"], ["emissao", "producao"])],
)
def test_homologacao_nao_depende_de_habilitacao(modelos, escopos) -> None:
    transmissao.exigir_producao_habilitada(
        _tenant(modelos, escopos),  # type: ignore[arg-type]
        modelo=transmissao.MODELO_NFSE_NACIONAL,
        ambiente=AmbienteFiscal.HOMOLOGACAO,
    )


@pytest.mark.parametrize(
    "modelo", [transmissao.MODELO_NFSE_NACIONAL, transmissao.MODELO_NFSE_MUNICIPAL]
)
@pytest.mark.parametrize("modelos", [None, [], ["nfe", "nfce"]])
def test_producao_desligada_por_padrao(modelo, modelos) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        transmissao.exigir_producao_habilitada(
            _tenant(modelos, ["emissao", "producao"]),  # type: ignore[arg-type]
            modelo=modelo,
            ambiente=AmbienteFiscal.PRODUCAO,
        )
    assert erro.value.codigo is CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO


def test_habilitacao_e_por_documento() -> None:
    """Habilitar a NFS-e nacional não habilita a municipal."""
    tenant = _tenant([transmissao.MODELO_NFSE_NACIONAL], ["emissao", "producao"])
    transmissao.exigir_producao_habilitada(
        tenant,  # type: ignore[arg-type]
        modelo=transmissao.MODELO_NFSE_NACIONAL,
        ambiente=AmbienteFiscal.PRODUCAO,
    )
    with pytest.raises(ErroDeCliente):
        transmissao.exigir_producao_habilitada(
            tenant,  # type: ignore[arg-type]
            modelo=transmissao.MODELO_NFSE_MUNICIPAL,
            ambiente=AmbienteFiscal.PRODUCAO,
        )


@pytest.mark.parametrize("escopos", [None, ["emissao"]])
def test_producao_exige_escopo_producao_na_chave(escopos) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        transmissao.exigir_producao_habilitada(
            _tenant([transmissao.MODELO_NFSE_NACIONAL], escopos),  # type: ignore[arg-type]
            modelo=transmissao.MODELO_NFSE_NACIONAL,
            ambiente=AmbienteFiscal.PRODUCAO,
        )
    assert erro.value.codigo is CodigoErro.ESCOPO_INSUFICIENTE


@pytest.mark.parametrize("ambiente", ["producao", "PRODUCAO", "desconhecido", "", None])
def test_producao_falha_fechada_para_valor_que_nao_e_homologacao(ambiente) -> None:
    """`AmbienteFiscal` é StrEnum: "producao" cru (JSON, coluna, chamador novo) não pode abrir a trava, e
    valor desconhecido também passa pelas conferências — só a homologação sai cedo."""
    with pytest.raises(ErroDeCliente) as erro:
        transmissao.exigir_producao_habilitada(
            _tenant(None, ["emissao", "producao"]),  # type: ignore[arg-type]
            modelo=transmissao.MODELO_NFSE_NACIONAL,
            ambiente=ambiente,  # type: ignore[arg-type]
        )
    assert erro.value.codigo is CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO


def test_homologacao_como_string_crua_continua_liberada() -> None:
    transmissao.exigir_producao_habilitada(
        _tenant(None, None),  # type: ignore[arg-type]
        modelo=transmissao.MODELO_NFSE_NACIONAL,
        ambiente="homologacao",
    )


@pytest.mark.parametrize("escopos", [None, ["leitura"], ["leitura", "eventos"]])
def test_consulta_de_producao_exige_escopo_de_emissao(escopos) -> None:
    with pytest.raises(ErroDeCliente) as erro:
        transmissao.exigir_escopo_de_consulta(
            _tenant(None, escopos),  # type: ignore[arg-type]
            ambiente="producao",
        )
    assert erro.value.codigo is CodigoErro.ESCOPO_INSUFICIENTE


def test_consulta_de_homologacao_e_com_escopo_de_emissao_passam() -> None:
    """Sem habilitação do modelo: consultar não emite. Só a homologação sai cedo (falha fechada)."""
    transmissao.exigir_escopo_de_consulta(
        _tenant(None, None),  # type: ignore[arg-type]
        ambiente=AmbienteFiscal.HOMOLOGACAO,
    )
    transmissao.exigir_escopo_de_consulta(
        _tenant(None, ["leitura", "emissao"]),  # type: ignore[arg-type]
        ambiente=AmbienteFiscal.PRODUCAO,
    )
