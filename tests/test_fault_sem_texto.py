"""O texto do SOAP Fault não sai da camada de transporte: só o código vai à resposta, ao banco e ao log.

O Fault da SEFAZ pode repetir o pedido (a chave carrega o CPF do emitente pessoa física; envelope e evento levam
destinatário, passageiro, remetente). Política única (`docs/DECISOES.md`, 18/12): o `ErroSefazDefinitivo` já nasce
com a mensagem `SOAP Fault <código>`, sem o texto, e é isso que vai a `motivo`, `detalhe`, `xMotivo`, à anotação da
tentativa e ao log. O texto do Fault não é lido em lugar nenhum do `app` (só `extrair_falha` o separa).
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest
from app.api.v1 import nfe_consulta
from app.core import servicos_soap
from app.core.catalogo_erros import ErroDeCliente
from app.core.logging import FormatadorJSON
from app.db.models.enums import AmbienteFiscal
from app.nfe.transporte import ClienteSefaz, ErroSefazDefinitivo

from tests.test_nfe_transporte import TransporteFalso

RAIZ = Path(__file__).resolve().parent.parent
CPF = "11144477735"
FAULT_COM_CPF = (
    b'<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
    b"<soap12:Body><soap12:Fault><soap12:Code><soap12:Value>soap:Sender"
    b"</soap12:Value></soap12:Code><soap12:Reason><soap12:Text>CPF "
    + CPF.encode()
    + b" sem cadastro"
    b"</soap12:Text></soap12:Reason></soap12:Fault></soap12:Body></soap12:Envelope>"
)


def elos(erro: BaseException) -> list[BaseException]:
    """A exceção e todas as da cadeia (`__cause__` e `__context__`, recursivo, sem repetir)."""
    vistos: list[BaseException] = []
    pendentes = [erro]
    while pendentes:
        atual = pendentes.pop()
        if any(atual is v for v in vistos):
            continue
        vistos.append(atual)
        pendentes += [e for e in (atual.__cause__, atual.__context__) if e is not None]
    return vistos


def sem_o_cpf_na_cadeia(erro: BaseException) -> None:
    """Nenhum elo da cadeia leva o CPF ou o texto do Fault: mensagem, argumentos e atributos."""
    for elo in elos(erro):
        texto = f"{elo!s} {elo.args!r} {vars(elo)!r}"
        assert CPF not in texto and "sem cadastro" not in texto, type(elo).__name__


def _arvores() -> list[tuple[str, ast.Module]]:
    return [
        (arquivo.relative_to(RAIZ).as_posix(), ast.parse(arquivo.read_text(encoding="utf-8")))
        for arquivo in sorted(RAIZ.joinpath("app").rglob("*.py"))
    ]


def test_o_texto_do_fault_so_e_separado_em_extrair_falha() -> None:
    """O texto do Fault (`reason`, `faultstring`, `Text`) só é lido em `app/nfe/soap.py`, que o separa do código e
    ninguém mais consulta; o driver ABRASF da NFS-e municipal lê só o código (`faultcode`, `Code/Value`)."""
    leitores = sorted(
        {
            relativo
            for relativo, arvore in _arvores()
            for no in ast.walk(arvore)
            if isinstance(no, ast.Constant)
            and no.value in {"reason", "faultstring", "Text"}
            and not isinstance(no, ast.Expr)
        }
    )
    assert leitores == ["app/nfe/soap.py"]


def test_toda_traducao_de_fault_usa_so_a_mensagem_ou_o_codigo() -> None:
    """Em todo `except ErroSefazDefinitivo as exc`, a exceção só entra como `str(exc)`, `{exc}`, `exc.codigo`, causa
    ou argumento de quem a traduz: o que ela leva é só o código do Fault."""
    problemas = []
    tratadores = 0
    for relativo, arvore in _arvores():
        for no in ast.walk(arvore):
            if not (
                isinstance(no, ast.ExceptHandler)
                and isinstance(no.type, ast.Name)
                and no.type.id == "ErroSefazDefinitivo"
                and no.name
            ):
                continue
            tratadores += 1
            for filho in ast.walk(no):
                if (
                    isinstance(filho, ast.Attribute)
                    and isinstance(filho.value, ast.Name)
                    and filho.value.id == no.name
                    and filho.attr != "codigo"
                ):
                    problemas.append(f"{relativo}:{filho.lineno}: {no.name}.{filho.attr}")
    assert problemas == []
    assert tratadores >= 40


@pytest.mark.parametrize("versao", ["1.2", "1.1"])
async def test_a_excecao_nasce_so_com_o_codigo(versao: str) -> None:
    fault = FAULT_COM_CPF
    if versao == "1.1":
        fault = (
            b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
            b"<faultcode>s:Client</faultcode><faultstring>CPF " + CPF.encode() + b" sem cadastro"
            b"</faultstring></s:Fault></s:Body></s:Envelope>"
        )
    with pytest.raises(ErroSefazDefinitivo) as erro:
        await ClienteSefaz(TransporteFalso(fault)).chamar(
            url="https://homologacao.sefaz.invalida/nfe/ret",
            xml_fiscal=b"<consReciNFe/>",
            servico=servicos_soap.NFE_RET_AUTORIZACAO,
        )
    codigo = "soap:Sender" if versao == "1.2" else "s:Client"
    # Levantada fora de qualquer `except`: nada na cadeia, nem a resposta bruta nem uma exceção de leitura.
    assert erro.value.__cause__ is None and erro.value.__context__ is None
    sem_o_cpf_na_cadeia(erro.value)
    assert (str(erro.value), erro.value.codigo, erro.value.args) == (
        f"SOAP Fault {codigo}",
        codigo,
        (f"SOAP Fault {codigo}",),
    )


def test_fault_sem_codigo() -> None:
    assert str(ErroSefazDefinitivo("SOAP Fault sem código")) == "SOAP Fault sem código"


async def _erro_do_recibo() -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as levantado:
        await nfe_consulta._protegido(
            uf_circuito="GO",
            ambiente=AmbienteFiscal.HOMOLOGACAO,
            modelo="55",
            transporte=TransporteFalso(FAULT_COM_CPF),
            chamada=lambda: ClienteSefaz(TransporteFalso(FAULT_COM_CPF)).chamar(
                url="https://homologacao.sefaz.invalida/nfe/ret",
                xml_fiscal=b"<consReciNFe/>",
                servico=servicos_soap.NFE_RET_AUTORIZACAO,
            ),
        )
    return levantado.value


async def test_erro_da_consulta_de_recibo_nao_carrega_o_texto_na_cadeia() -> None:
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    erro = await _erro_do_recibo()
    assert erro.__cause__ is None
    assert erro.__suppress_context__ is True
    assert CPF not in str(erro.__context__) and "sem cadastro" not in str(erro.__context__)
    assert CPF not in str(erro)
    sem_o_cpf_na_cadeia(erro)
    assert erro.extras["motivo"] == "SOAP Fault soap:Sender"


async def test_log_com_exc_info_pelo_formatador_do_projeto_nao_tem_o_cpf() -> None:
    from app.core.resiliencia import registro_padrao

    registro_padrao.resetar()
    erro = await _erro_do_recibo()
    registro = logging.LogRecord(
        "app.teste",
        logging.ERROR,
        __file__,
        1,
        "falhou",
        None,
        (type(erro), erro, erro.__traceback__),
    )
    linha = FormatadorJSON().format(registro)
    assert "ErroDeCliente" in linha
    assert CPF not in linha and "sem cadastro" not in linha
