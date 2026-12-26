"""Inventário: todo chamador do gerador do CT-e 57 informa o ambiente.

`DadosCTe.ambiente` e `CTeIn.para_dominio(ambiente=...)` são obrigatórios. O tipo já recusa a omissão em tempo de
execução; este teste varre o repositório (app, src, scripts, tests, examples, ops) para que um chamador novo sem o
ambiente apareça aqui, e não num `TypeError` em produção.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib

import pytest
from app.cte.gerador import DadosCTe
from app.cte.schemas import CTeIn

RAIZ = pathlib.Path(__file__).resolve().parent.parent
PASTAS = ("app", "src", "scripts", "tests", "examples", "ops")

#: `para_dominio()` sem argumento só é legítimo nos submodelos (parte, endereço, tomador...), que não têm
#: ambiente. Cada entrada é (arquivo, receptor); um chamador novo sem ambiente tem de ser revisto aqui.
SUBMODELOS_SEM_AMBIENTE = {
    ("app/cte/schemas.py", "self.emitente"),
    # Pagamento do evento 110116 do MDF-e (`infPag`): submodelo sem ambiente.
    ("app/api/v1/transportes_eventos_mdfe.py", "item"),
    ("app/api/v1/transportes_eventos_mdfe.py", "self.pagamento"),
    # Submodelos do pedido do CT-e Simplificado (entregas, documentos, pessoas, carga e impostos).
    ("app/ctesimp/schemas.py", "self.inicio"),
    ("app/ctesimp/schemas.py", "self.fim"),
    ("app/ctesimp/schemas.py", "self.emitente"),
    ("app/ctesimp/schemas.py", "self.tomador"),
    ("app/ctesimp/schemas.py", "self.carga"),
    ("app/ctesimp/schemas.py", "self.icms"),
    ("app/ctesimp/schemas.py", "self.ibscbs"),
    ("app/ctesimp/schemas.py", "self.icms_uf_fim"),
    ("app/ctesimp/schemas.py", "self.substituicao"),
    ("app/ctesimp/schemas.py", "c"),
    ("app/ctesimp/schemas.py", "d"),
    ("app/ctesimp/schemas.py", "e"),
    ("app/ctesimp/schemas.py", "o"),
    # Submodelos do pedido completo do CT-e 57 (pessoas, carga, documentos, ICMS e IBS/CBS).
    ("app/cte/schemas.py", "self.endereco"),
    ("app/cte/schemas.py", "self.inicio"),
    ("app/cte/schemas.py", "self.fim"),
    ("app/cte/schemas.py", "self.icms"),
    ("app/cte/schemas.py", "self.icms_uf_fim"),
    ("app/cte/schemas.py", "self.ibscbs"),
    ("app/cte/schemas.py", "self.carga"),
    ("app/cte/schemas.py", "self.valores"),
    ("app/cte/schemas.py", "self.ibs_uf"),
    ("app/cte/schemas.py", "self.ibs_mun"),
    ("app/cte/schemas.py", "self.cbs"),
    ("app/cte/schemas.py", "self.tributacao_regular"),
    ("app/cte/schemas.py", "self.simples_nacional"),
    ("app/cte/schemas.py", "self.estorno_credito"),
    ("app/cte/schemas.py", "modelo"),
    ("app/cte/schemas.py", "c"),
    ("app/cte/schemas.py", "d"),
    ("app/cte/schemas.py", "o"),
    ("app/cte/schemas.py", "p"),
    ("app/cte/schemas.py", "q"),
    ("app/cte/schemas.py", "self.substituicao"),
    ("app/cte/pedido_comum.py", "desoneracao"),
    ("app/cteos/schemas.py", "self.endereco"),
    ("app/cteos/schemas.py", "self.veiculo"),
    ("app/cteos/schemas.py", "self.fretamento"),
    ("app/cteos/schemas.py", "self.emitente"),
    ("app/cteos/schemas.py", "self.tomador"),
    ("app/cteos/schemas.py", "self.inicio"),
    ("app/cteos/schemas.py", "self.fim"),
    ("app/cteos/schemas.py", "componente"),
    ("app/cteos/schemas.py", "self.icms"),
    ("app/cteos/schemas.py", "self.icms_uf_fim"),
    # Entregas do simplificado, só para somar o IBSCBSTot: o documento com o ambiente é montado depois, na rota.
    ("app/contrato_v2/tags_ctesimp.py", "e"),
    ("app/cteos/schemas.py", "self.tributos_federais"),
    ("app/cteos/schemas.py", "self.ibscbs"),
    ("app/cteos/schemas.py", "self.modal"),
    ("app/cteos/schemas.py", "documento"),
    # Seguro, cobrança e GTV-e relacionada do CT-e OS.
    ("app/cteos/schemas.py", "seguro"),
    ("app/cteos/schemas.py", "self.cobranca"),
    ("app/cteos/schemas.py", "self.fatura"),
    ("app/cteos/schemas.py", "d"),
    ("app/cteos/schemas.py", "gtve"),
    ("app/cteos/schemas.py", "c"),
    ("app/mdfe/schemas.py", "self.emitente"),
    ("app/mdfe/schemas.py", "m"),
    # Conferência do IBS/CBS antes do certificado: só o grupo; o ambiente vai à parte, por nome.
    ("app/cte/ibscbs_pedido.py", "grupo"),
    # Grupo H do CT-e OS antes do certificado: só endereços e locais; o ambiente vai à parte, por nome.
    ("app/api/v1/transportes_cteos.py", "pedido.emitente.endereco"),
    ("app/api/v1/transportes_cteos.py", "tomador.endereco"),
    ("app/api/v1/transportes_cteos.py", "pedido.inicio"),
    ("app/api/v1/transportes_cteos.py", "pedido.fim"),
    ("app/mdfe/schemas.py", "d"),
    # Modal rodoviário do MDF-e: submodelos sem ambiente (o `tpAmb` é do `ide`, não do modal).
    ("app/mdfe/schemas.py", "self.modal_rodoviario"),
    ("app/mdfe/schemas.py", "self.veiculo_tracao"),
    ("app/mdfe/schemas.py", "self.antt"),
    ("app/mdfe/schemas.py", "self.proprietario"),
    ("app/mdfe/schemas.py", "self.contrato"),
    ("app/mdfe/schemas.py", "self.vale_pedagio"),
    ("app/mdfe/schemas.py", "c"),
    ("app/mdfe/schemas.py", "p"),
    ("app/mdfe/schemas.py", "r"),
    # Grupos do documento MDF-e (seguro, produto predominante, lotação): sem ambiente, como o modal.
    ("app/mdfe/schemas.py", "seguro"),
    ("app/mdfe/schemas.py", "self.carregamento"),
    ("app/mdfe/schemas.py", "self.descarregamento"),
    ("app/mdfe/schemas.py", "self.lotacao"),
    ("app/mdfe/schemas.py", "self.produto_predominante"),
    ("tests/test_mdfe_documento.py", "LocalLotacaoIn(latitude=latitude, longitude=longitude)"),
    ("tests/test_mdfe_rodoviario.py", "d"),
    ("tests/test_mdfe_rodoviario.py", "prestador_in.produto_predominante"),
    ("tests/test_mdfe_rodoviario.py", "s"),
    ("tests/test_mdfe_gerador.py", "ModalRodoviarioIn(**modal_minimo())"),
    ("tests/test_mdfe_rodoviario.py", "ModalRodoviarioIn(**modal)"),
    ("tests/test_cteos_schemas.py", "tomador"),
    ("tests/test_rtc_documentos_cte_rotas.py", "IbsCbsIn(**corpo)"),
    (
        "tests/test_cte_conteudo.py",
        "CTeIn(**pedido(ibscbs=ibscbs_2026(), valor_total_dfe='100.00')).ibscbs",
    ),
    ("tests/test_cte_conteudo.py", "CTeIn(**pedido(ibscbs=ibscbs_2026())).ibscbs"),
    # A prova negativa deste arquivo: omitir o ambiente tem de falhar.
    ("tests/test_cte_ambiente_inventario.py", "CTeIn(**cte())"),
}


def _arquivos() -> list[pathlib.Path]:
    return [
        arquivo
        for pasta in PASTAS
        if (RAIZ / pasta).is_dir()
        for arquivo in sorted((RAIZ / pasta).rglob("*.py"))
    ]


def _chamadas(nome: str) -> list[tuple[str, ast.Call]]:
    encontradas = []
    for arquivo in _arquivos():
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        relativo = arquivo.relative_to(RAIZ).as_posix()
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            funcao = no.func
            chamado = (
                funcao.attr if isinstance(funcao, ast.Attribute) else getattr(funcao, "id", None)
            )
            if chamado == nome:
                encontradas.append((relativo, no))
    return encontradas


def _informa_ambiente(chamada: ast.Call) -> bool:
    return any(palavra.arg in {"ambiente", None} for palavra in chamada.keywords)


def test_ambiente_e_obrigatorio_no_tipo() -> None:
    campo = {f.name: f for f in dataclasses.fields(DadosCTe)}["ambiente"]
    assert campo.default is dataclasses.MISSING
    assert campo.default_factory is dataclasses.MISSING
    parametro = inspect.signature(CTeIn.para_dominio).parameters["ambiente"]
    assert parametro.default is inspect.Parameter.empty
    assert parametro.kind is inspect.Parameter.KEYWORD_ONLY


def test_todo_dadoscte_do_repositorio_informa_o_ambiente() -> None:
    chamadas = _chamadas("DadosCTe")
    assert chamadas, "a varredura não achou nenhuma construção de DadosCTe: o inventário quebrou"
    sem_ambiente = [
        f"{arquivo}:{chamada.lineno}"
        for arquivo, chamada in chamadas
        if not _informa_ambiente(chamada)
    ]
    assert sem_ambiente == []


def test_todo_para_dominio_sem_ambiente_e_de_submodelo() -> None:
    chamadas = _chamadas("para_dominio")
    assert chamadas, "a varredura não achou nenhum para_dominio: o inventário quebrou"
    novos = sorted(
        f"{arquivo}:{chamada.lineno} {ast.unparse(chamada.func.value)}"  # type: ignore[attr-defined]
        for arquivo, chamada in chamadas
        if not chamada.args
        and not _informa_ambiente(chamada)
        and (arquivo, ast.unparse(chamada.func.value)) not in SUBMODELOS_SEM_AMBIENTE  # type: ignore[attr-defined]
    )
    assert novos == [], "para_dominio sem ambiente fora dos submodelos conhecidos"


def test_omitir_o_ambiente_falha_alto() -> None:
    from tests.test_transporte_schemas import cte

    with pytest.raises(TypeError, match="ambiente"):
        CTeIn(**cte()).para_dominio()  # type: ignore[call-arg]
