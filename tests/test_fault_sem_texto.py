"""O texto do SOAP Fault não chega ao log pela cadeia de exceções.

O Fault da SEFAZ pode repetir o pedido (a chave carrega o CPF do emitente pessoa física; envelope e evento levam
destinatário, passageiro, remetente). Quem traduz o `ErroSefazDefinitivo` em `ErroDeCliente` tira o texto da exceção
original (`retirar_texto`) e corta a causa (`from None`): a exceção original continua no `__context__`, e
`formatar_excecao` mostra a mensagem das exceções do `app`. O texto, quando o contrato o devolve, vai só em `motivo`.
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

#: Tradução de Fault em erro sem `retirar_texto`, com o motivo. Só pedido sem dado de pessoa (status do serviço:
#: UF e ambiente) ou quem devolve o próprio `ErroSefazDefinitivo` (`raise`) para a rota que o traduz.
_STATUS = "consulta de status do serviço: o pedido leva só UF e ambiente, nada de pessoa"
_RELANCA = (
    "grava o desfecho e relança a mesma exceção; a rota que a recebe tira o texto antes de traduzir"
)
EXCECOES: dict[tuple[str, int], str] = {
    ("app/api/v1/bpe.py", 0): _STATUS,
    ("app/api/v1/dce.py", 0): _STATUS,
    ("app/api/v1/nfe_emissao.py", 0): _STATUS,
    ("app/api/v1/transportes_status.py", 0): _STATUS,
    ("app/contingencia/cte.py", 0): _STATUS,
    ("app/dfe_servicos/v1.py", 0): _STATUS,
    ("app/dfe_servicos/v2.py", 0): _STATUS,
    ("app/dce/servico.py", 0): _RELANCA,
    ("app/nf3e/servico.py", 0): _RELANCA,
}


def _tratadores() -> list[tuple[str, int, ast.ExceptHandler]]:
    """`(arquivo, ordem do tratador sem retirar_texto no arquivo, nó)` de cada `except ErroSefazDefinitivo`."""
    achados = []
    for arquivo in sorted(RAIZ.joinpath("app").rglob("*.py")):
        relativo = arquivo.relative_to(RAIZ).as_posix()
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        for no in ast.walk(arvore):
            if (
                isinstance(no, ast.ExceptHandler)
                and isinstance(no.type, ast.Name)
                and no.type.id == "ErroSefazDefinitivo"
            ):
                achados.append((relativo, no))
    achados.sort(key=lambda a: (a[0], a[1].lineno))
    ordem: dict[str, int] = {}
    saida = []
    for relativo, no in achados:
        if _retira(no):
            saida.append((relativo, -1, no))
            continue
        saida.append((relativo, ordem.get(relativo, 0), no))
        ordem[relativo] = ordem.get(relativo, 0) + 1
    return saida


def _retira(no: ast.ExceptHandler) -> bool:
    primeiro = no.body[0]
    chamada = primeiro.value if isinstance(primeiro, ast.Assign | ast.Expr) else None
    return (
        isinstance(chamada, ast.Call)
        and isinstance(chamada.func, ast.Attribute)
        and chamada.func.attr == "retirar_texto"
    )


def test_toda_traducao_de_fault_tira_o_texto_e_corta_a_causa() -> None:
    problemas = []
    for relativo, ordem, no in _tratadores():
        if ordem >= 0:
            if (relativo, ordem) not in EXCECOES:
                problemas.append(f"{relativo}:{no.lineno}: sem exc.retirar_texto() no começo")
            continue
        # `exc.codigo` (só o código do Fault) e a própria chamada de `retirar_texto` podem; o resto não.
        permitidos = {
            id(filho.value)
            for filho in ast.walk(no)
            if isinstance(filho, ast.Attribute)
            and isinstance(filho.value, ast.Name)
            and filho.attr in {"codigo", "retirar_texto"}
        }
        for filho in ast.walk(no):
            if isinstance(filho, ast.Raise) and filho.exc is not None:
                corta = isinstance(filho.cause, ast.Constant) and filho.cause.value is None
                if not corta:
                    problemas.append(f"{relativo}:{filho.lineno}: raise sem `from None`")
            if isinstance(filho, ast.Name) and filho.id == no.name and id(filho) not in permitidos:
                problemas.append(
                    f"{relativo}:{filho.lineno}: usa `{no.name}` depois de tirar o texto"
                )
            # O texto do Fault não entra na mensagem do erro (`detalhe`, que é o `str` do `ErroDeCliente`).
            if (
                isinstance(filho, ast.keyword)
                and filho.arg in {"detalhe", "detail"}
                and any(
                    isinstance(n, ast.Name) and n.id == "texto_do_fault"
                    for n in ast.walk(filho.value)
                )
            ):
                problemas.append(f"{relativo}:{filho.value.lineno}: texto do Fault no `detalhe`")
    assert problemas == []


def test_excecoes_ainda_acontecem() -> None:
    existentes = {(r, o) for r, o, _ in _tratadores() if o >= 0}
    assert sorted(set(EXCECOES) - existentes) == []
    assert len([1 for _, o, _ in _tratadores() if o < 0]) >= 36


def test_retirar_texto_devolve_o_texto_e_deixa_so_o_codigo() -> None:
    erro = ErroSefazDefinitivo(f"SOAP Fault soap:Sender: CPF {CPF}", codigo="soap:Sender")
    assert erro.retirar_texto() == f"SOAP Fault soap:Sender: CPF {CPF}"
    assert str(erro) == "SOAP Fault soap:Sender"
    sem_codigo = ErroSefazDefinitivo("SOAP Fault: texto")
    assert sem_codigo.retirar_texto() == "SOAP Fault: texto"
    assert str(sem_codigo) == "SOAP Fault sem código"


async def _erro_do_recibo() -> ErroDeCliente:
    with pytest.raises(ErroDeCliente) as levantado:
        await nfe_consulta._protegido(
            uf_circuito="GO",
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
