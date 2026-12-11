"""Inventário: nenhuma rota volta a falar com o autorizador sem certificado de cliente nem `action`.

O defeito fechado neste lote era invisível à suíte: a dependência devolvia `TransporteHTTP()` cru e todo teste de
rota a sobrescrevia com dublê. Este módulo não depende de dublê — enumera o que existe e falha se:

1. alguma rota depende de transporte por uma função que **não** está no inventário conhecido (rota nova com
   dependência própria precisa entrar aqui e passar pelo ponto único);
2. alguma dependência de transporte, chamada de verdade para um tenant sem certificado, **não** recusa com
   `CERTIFICADO_AUSENTE` (isto é, voltou a devolver transporte sem certificado);
3. algum `TransporteHTTP(...)` em `app/` é construído sem `ssl_context=`;
4. alguma chamada ao autorizador (`.chamar(..., xml_fiscal=...)`) em `app/` sai sem `servico=` (a entrada do
   registro `app.core.servicos_soap`) ou com parâmetro de envelope solto (`ns_servico`, `elemento_dados`...);
5. algum namespace de WSDL ou nome de elemento de dados aparece como literal fora do registro;
6. algum serviço do registro fica sem fonte declarada (ou, não sendo oficial, sem pendência).
"""

from __future__ import annotations

import ast
import inspect
import re
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.api.deps import tenant_atual, tenant_autenticado
from app.api.v1 import (
    nfe_dfe,
    nfe_emissao,
    nfe_eventos_rtc,
    nfe_manifestacao,
    transportes_consulta,
    transportes_mdfe_dfe,
    transportes_mdfe_nao_encerrados,
)
from app.core.catalogo_erros import CodigoErro, ErroDeCliente
from app.core.config import get_settings
from app.db.models.certificado_uso import CertificadoUso
from app.db.models.tenant import Tenant
from app.nfe.transporte import TransporteSOAP
from app.nfe.transporte_tenant import TransporteDoTenant
from app.rbac.deps import sujeito_atual
from fastapi.routing import APIRoute
from sqlalchemy import select

RAIZ_APP = Path(__file__).resolve().parents[1] / "app"

#: Dependências que montam transporte para o autorizador. Todas passam por `transporte_do_tenant`.
CONHECIDAS = {
    nfe_emissao.obter_transporte,
    nfe_dfe.obter_transporte,
    nfe_eventos_rtc.obter_transporte,
    nfe_manifestacao.obter_transporte,
    transportes_consulta.obter_transporte_consulta,
    transportes_mdfe_nao_encerrados.obter_transporte,
    transportes_mdfe_dfe.obter_transporte,
}

#: Únicos lugares de `app/` que constroem `TransporteHTTP` — e ambos com `ssl_context=`.
CONSTRUTORES_PERMITIDOS = {"nfe/transporte_tenant.py", "api/v1/transportes_status.py"}


def _rotas(rotas):
    for rota in rotas:
        if isinstance(rota, APIRoute):
            yield rota
        elif hasattr(rota, "original_router"):
            yield from _rotas(rota.original_router.routes)
        elif hasattr(rota, "routes"):
            yield from _rotas(rota.routes)


def _dependencias(dependant):
    for sub in dependant.dependencies:
        yield sub.call
        yield from _dependencias(sub)


def _devolve_transporte(funcao) -> bool:
    try:
        retorno = typing.get_type_hints(funcao).get("return")
    except (NameError, TypeError):
        return False
    return retorno is TransporteSOAP


def _rotas_do_app():
    from app.main import criar_app

    return list(_rotas(criar_app().routes))


def _dependencias_de_transporte() -> dict[object, list[str]]:
    achadas: dict[object, list[str]] = {}
    for rota in _rotas_do_app():
        for funcao in _dependencias(rota.dependant):
            if callable(funcao) and _devolve_transporte(funcao):
                achadas.setdefault(funcao, []).append(f"{sorted(rota.methods)} {rota.path}")
    return achadas


def test_toda_dependencia_de_transporte_esta_no_inventario() -> None:
    achadas = _dependencias_de_transporte()
    desconhecidas = {
        f"{funcao.__module__}.{funcao.__qualname__}": rotas
        for funcao, rotas in achadas.items()
        if funcao not in CONHECIDAS
    }
    assert not desconhecidas, (
        "rota com dependência de transporte fora do inventário — monte o transporte por "
        f"`transporte_do_tenant` e inclua aqui: {desconhecidas}"
    )
    # O inventário não pode envelhecer em silêncio: cada conhecida ainda é usada por alguma rota.
    assert set(achadas) == CONHECIDAS


def test_rota_autentica_antes_de_pedir_o_transporte() -> None:
    """A dependência de transporte lê o tenant que a rota já autenticou: a autenticação vem antes, sempre."""
    autenticacao = {tenant_atual, sujeito_atual}
    fora_de_ordem: list[str] = []
    for rota in _rotas_do_app():
        ordem = list(_dependencias(rota.dependant))
        transportes = [i for i, funcao in enumerate(ordem) if funcao in CONHECIDAS]
        if not transportes:
            continue
        autenticacoes = [i for i, funcao in enumerate(ordem) if funcao in autenticacao]
        if not autenticacoes or autenticacoes[0] > transportes[0]:
            fora_de_ordem.append(f"{sorted(rota.methods)} {rota.path}")
    assert not fora_de_ordem, fora_de_ordem


def test_tenant_autenticado_falha_fechado_sem_autenticacao() -> None:

    with pytest.raises(RuntimeError, match="antes da autenticação"):
        tenant_autenticado(SimpleNamespace(state=SimpleNamespace()))  # type: ignore[arg-type]


async def test_toda_dependencia_de_transporte_exige_certificado(sessao_db) -> None:
    """Chamada de verdade, sem dublê: a dependência devolve o transporte preguiçoso do tenant, que não toca o
    cofre ao ser criado e, na primeira chamada de rede, recusa com `CERTIFICADO_AUSENTE` — nunca um transporte
    cru. A URL aponta para uma porta que ninguém escuta: se algo conectasse, o erro seria de transporte."""
    tenant = Tenant(
        slug="inventario-transporte",
        nome="Inventário",
        api_key_hash="hash-inventario",
        api_key_prefix="inv",
    )
    sessao_db.add(tenant)
    await sessao_db.commit()

    valores = {
        "tenant": tenant,
        "db": sessao_db,
        "sessao": sessao_db,
        "conf": get_settings(),
        "documento": "cte",
        "ambiente": "2",
    }
    for funcao in _dependencias_de_transporte():
        parametros = inspect.signature(funcao).parameters
        faltando = set(parametros) - set(valores)
        assert not faltando, f"{funcao.__qualname__}: parâmetro novo sem valor de teste {faltando}"
        transporte = await funcao(**{nome: valores[nome] for nome in parametros})
        assert isinstance(transporte, TransporteDoTenant), funcao.__module__
        with pytest.raises(ErroDeCliente) as erro:
            await transporte.enviar(url="https://127.0.0.1:9/ws", corpo=b"<x/>", timeout_s=1)
        assert erro.value.codigo == CodigoErro.CERTIFICADO_AUSENTE, funcao.__module__
    usos = (await sessao_db.scalars(select(CertificadoUso))).all()
    assert usos == []


def _arvores():
    for arquivo in sorted(RAIZ_APP.rglob("*.py")):
        yield (
            arquivo.relative_to(RAIZ_APP).as_posix(),
            ast.parse(arquivo.read_text(encoding="utf-8")),
        )


def _palavras(chamada: ast.Call) -> set[str]:
    return {palavra.arg for palavra in chamada.keywords if palavra.arg}


def test_transporte_http_so_e_construido_com_ssl_context() -> None:
    construcoes: dict[str, list[int]] = {}
    sem_certificado: list[str] = []
    for relativo, arvore in _arvores():
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.Call)
                and isinstance(no.func, ast.Name)
                and no.func.id == "TransporteHTTP"
            ):
                construcoes.setdefault(relativo, []).append(no.lineno)
                if "ssl_context" not in _palavras(no):
                    sem_certificado.append(f"{relativo}:{no.lineno}")
    assert not sem_certificado, f"TransporteHTTP sem certificado de cliente: {sem_certificado}"
    assert set(construcoes) == CONSTRUTORES_PERMITIDOS, construcoes


def test_toda_chamada_ao_autorizador_leva_a_entrada_do_registro() -> None:
    """`.chamar(..., xml_fiscal=...)` em `app/` informa `servico=` — a entrada de `app.core.servicos_soap`, de onde
    saem envelope, action, versão SOAP e formato do retorno — e nenhum dos parâmetros soltos de antes."""
    chamadas = 0
    sem_servico: list[str] = []
    soltos: list[str] = []
    for relativo, arvore in _arvores():
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.Call)
                and isinstance(no.func, ast.Attribute)
                and no.func.attr == "chamar"
                and "xml_fiscal" in _palavras(no)
            ):
                chamadas += 1
                if "servico" not in _palavras(no):
                    sem_servico.append(f"{relativo}:{no.lineno}")
                if _palavras(no) & PARAMETROS_SOLTOS:
                    soltos.append(f"{relativo}:{no.lineno}")
    assert not sem_servico, f"chamada ao autorizador sem servico= do registro: {sem_servico}"
    assert not soltos, f"chamada ao autorizador com envelope fora do registro: {soltos}"
    # Piso: se o detector parar de achar as chamadas (refatoração), o teste não pode passar vazio.
    assert chamadas >= 22


def test_nenhum_envio_direto_ao_autorizador_sem_action() -> None:
    """Quem não passa por `ClienteSefaz.chamar` usa `enviar_ao_servico(..., soap_action=, soap_versao=)`.

    `transporte.enviar(url=..., corpo=..., timeout_s=...)` direto em `app/` (fora de `app/nfe/transporte.py`)
    sairia com a action padrão do transporte, que é vazia: reprovado. O `enviar` do transporte de NFS-e
    (`encoding=`, sem `timeout_s=`) é outro contrato e não entra na regra.
    """
    diretos: list[str] = []
    sem_acao: list[str] = []
    for relativo, arvore in _arvores():
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            palavras = _palavras(no)
            if (
                relativo != "nfe/transporte.py"
                and isinstance(no.func, ast.Attribute)
                and no.func.attr == "enviar"
                and {"corpo", "timeout_s"} <= palavras
            ):
                diretos.append(f"{relativo}:{no.lineno}")
            nome = getattr(no.func, "id", None) or getattr(no.func, "attr", None)
            if nome == "enviar_ao_servico" and not {"soap_action", "soap_versao"} <= palavras:
                sem_acao.append(f"{relativo}:{no.lineno}")
    assert not diretos, f"envio direto sem action — use enviar_ao_servico: {diretos}"
    assert not sem_acao, f"enviar_ao_servico sem soap_action/soap_versao: {sem_acao}"


def test_as_tres_recepcoes_compactadas_levam_a_entrada_do_registro() -> None:
    """CT-e 57, CT-e OS 67 e MDF-e 58 vão por `recepcao_compactada.enviar`, que envelopa pelo registro: cada chamada
    informa a entrada do módulo do serviço (`servico=SERVICO`), nunca namespace, elemento ou action soltos."""
    chamadores: dict[str, set[str]] = {}
    for relativo, arvore in _arvores():
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.Call)
                and isinstance(no.func, ast.Attribute)
                and no.func.attr == "enviar"
                and isinstance(no.func.value, ast.Name)
                and no.func.value.id == "recepcao_compactada"
            ):
                chamadores[relativo] = _palavras(no)
    assert set(chamadores) == {
        "cte/transmissao.py",
        "cteos/transmissao.py",
        "mdfe/transmissao.py",
    }
    for relativo, palavras in chamadores.items():
        assert "servico" in palavras, relativo
        assert not palavras & PARAMETROS_SOLTOS, relativo


# --------------------------------------------------------------------------------------------------
# Envelope: só o registro escreve namespace de WSDL, elemento de dados e action
# --------------------------------------------------------------------------------------------------
#: Parâmetros com que o envelope era montado antes do registro (`ns_servico=None` mandava o elemento de dados para o
#: namespace fiscal; `elemento_dados="envEvento"` trocava o `nfeDadosMsg` dos eventos).
PARAMETROS_SOLTOS = {
    "ns_servico",
    "elemento_dados",
    "elemento_servico",
    "soap_action",
    "soap_versao",
}
#: Funções que montam ou enviam envelope de autorizador.
_ENVELOPADORES = {"chamar", "envelopar", "desenvelopar"}
_LITERAL_DE_ENVELOPE = re.compile(
    r"^(http://www\.portalfiscal\.inf\.br/(nfe|cte|mdfe)/wsdl/.*|(nfe|cte|mdfe)(DadosMsg|DadosMsgZip|ResultMsg))$"
)
#: Literal fora do registro que este lote não pode tocar, com o motivo. Cada um é conferido em execução.
LITERAIS_TOLERADOS = {
    # `/v2` é outra frente: ainda passa o namespace a `evento_servico.registrar`, que o compara com o registro e
    # recusa se divergir (`tests/test_servicos_soap_chamadores.py`). O envelope não usa esse valor.
    ("api/v2/documentos.py", "http://www.portalfiscal.inf.br/nfe/wsdl/NFeRecepcaoEvento4"),
}
_FORA_DO_ESCOPO = ("nfse/",)  # NFS-e (REST e ABRASF) tem envelope próprio, fora deste registro.


def _arvores_do_autorizador():
    for relativo, arvore in _arvores():
        if relativo == "core/servicos_soap.py" or relativo.startswith(_FORA_DO_ESCOPO):
            continue
        yield relativo, arvore


def test_nenhum_parametro_solto_de_envelope_em_app() -> None:
    achados: list[str] = []
    for relativo, arvore in _arvores_do_autorizador():
        for no in ast.walk(arvore):
            if not isinstance(no, ast.Call):
                continue
            nome = getattr(no.func, "id", None) or getattr(no.func, "attr", None)
            if nome in _ENVELOPADORES and _palavras(no) & PARAMETROS_SOLTOS:
                achados.append(f"{relativo}:{no.lineno}")
            if nome in {"chamar", "envelopar", "desenvelopar"} and any(
                isinstance(palavra.value, ast.Constant) and palavra.value.value is None
                for palavra in no.keywords
                if palavra.arg == "servico"
            ):
                achados.append(f"{relativo}:{no.lineno} (servico=None)")
    assert not achados, f"envelope montado fora do registro: {achados}"


def test_nenhum_literal_de_envelope_fora_do_registro() -> None:
    """Namespace de WSDL e nome de elemento de dados/retorno só existem em `app/core/servicos_soap.py`."""
    achados: set[tuple[str, str]] = set()
    for relativo, arvore in _arvores_do_autorizador():
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.Constant)
                and isinstance(no.value, str)
                and _LITERAL_DE_ENVELOPE.match(no.value)
            ):
                achados.add((relativo, no.value))
    assert achados - LITERAIS_TOLERADOS == set(), f"literal de envelope fora do registro: {achados}"
    # A tolerância não envelhece em silêncio: se o literal sumir, a exceção sai daqui.
    assert achados == LITERAIS_TOLERADOS


def test_servico_dos_modulos_vem_do_registro() -> None:
    """`SERVICO = ...` nos módulos de documento aponta para uma entrada do registro, nunca para um valor montado."""
    from app.core import servicos_soap

    nomes = {nome for nome, valor in vars(servicos_soap).items() if valor in servicos_soap.SERVICOS}
    usados: set[str] = set()
    errados: list[str] = []
    for relativo, arvore in _arvores_do_autorizador():
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.Attribute)
                and isinstance(no.value, ast.Name)
                and no.value.id == "servicos_soap"
                and no.attr.isupper()
            ):
                usados.add(no.attr)
            if (
                isinstance(no, ast.Assign)
                and any(isinstance(alvo, ast.Name) and alvo.id == "SERVICO" for alvo in no.targets)
                and not (
                    isinstance(no.value, ast.Attribute)
                    and isinstance(no.value.value, ast.Name)
                    and no.value.value.id == "servicos_soap"
                    and no.value.attr in nomes
                )
            ):
                errados.append(f"{relativo}:{no.lineno}")
    assert not errados, f"SERVICO fora do registro: {errados}"
    assert usados <= nomes, usados - nomes
    # Nenhuma entrada órfã: todo serviço registrado é chamado por algum módulo de `app/`.
    assert nomes <= usados, f"entrada do registro sem chamador: {nomes - usados}"


def test_todo_servico_do_registro_tem_fonte_declarada() -> None:
    from app.core.servicos_soap import SERVICOS, Procedencia

    sem_fonte: list[str] = []
    for servico in SERVICOS:
        for fonte in (*servico.fontes, *(variacao.fonte for variacao in servico.variacoes)):
            if not fonte.referencia.strip() or fonte.procedencia not in set(Procedencia):
                sem_fonte.append(servico.nome)
            if fonte.procedencia is not Procedencia.OFICIAL and not fonte.pendencia:
                sem_fonte.append(f"{servico.nome} (sem pendência)")
    assert not sem_fonte, sem_fonte
