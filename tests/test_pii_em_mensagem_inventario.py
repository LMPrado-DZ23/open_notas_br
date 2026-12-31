"""Inventário: CPF, documento e dado de pessoa não entram em mensagem de erro, detalhe, motivo nem log.

CPF é dado pessoal (LGPD) e CPF com pontuação tem 14 posições, como um CNPJ: a mensagem "CNPJ inválido: {valor}" também o
devolve. A mensagem diz o campo e a regra (e, se ajudar, o tamanho que veio), nunca o valor. CNPJ de empresa pode
aparecer; documento que pode ser CPF ou CNPJ, não.

O teste varre `app/` e `src/notasbr/` pela árvore sintática (comentário e docstring não contam) e **falha** quando uma
expressão que fala de CPF, documento, e-mail, telefone ou pessoa (`tomador`, `pagador`, `contratante`, `condutor`...)
é interpolada em:

- `raise X(...)`;
- argumento `detalhe=`, `detail=`, `motivo=`, `mensagem=`, `message=` ou `descricao=`;
- chamada de `logger`/`log` (texto, argumentos e valores de `extra`);
- `ctx.erro(...)`, `ctx.aviso(...)` e `ctx.info(...)` das regras do auditor.

`len(x)` e `cnpj_recebido(x)` não contam: o tamanho não identifica ninguém, e o CNPJ bem formado pode aparecer.
Campo de CNPJ (`cnpj`, `interessado`, `autor`) entra na regra: um CPF digitado nele, com ou sem pontuação (14 posições),
voltaria na mensagem de formato. As exceções são o que o nome engana: `documento` que é o tipo do
documento fiscal (`nfe`, `cte`, `mdfe`), nunca o número de uma pessoa.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
PASTAS = ("app", "src/notasbr")

_TIPO_DOC = "`documento` é o tipo do documento fiscal (nfe, cte, mdfe...) ou a tag dele, não o número de uma pessoa"
_CNPJ_DO_CERTIFICADO = (
    "CNPJ do certificado do tenant (dado da empresa, gravado no cofre), não valor digitado"
)
_CNPJ_DA_CHAVE = (
    "CNPJ do emitente de CT-e/MDF-e vindo da chave de acesso: emitente desses modelos é sempre CNPJ"
)
_CNPJ_JA_VALIDADO = "CNPJ já aceito (normalizado e com dígito verificador) antes de chegar aqui"
_GUARDADO = (
    "CNPJ do emitente só vai ao relatório quando não é CPF (`e_cpf` troca por `(CPF omitido)`)"
)
_CNPJ_DO_XML = "CNPJ lido do campo `CNPJ` do XML autorizado (empresa); o CPF do mesmo papel nunca entra no texto"
_REGRA = (
    "número da regra do MOC ou papel no leiaute (remetente, tomador...), não o documento da pessoa"
)
_STATUS = "status e protocolo gravados da própria nota (`documento` é a linha FiscalDocument), não dado de pessoa"

_CONSTANTE = "constante com o texto fixo da regra (forma do CNPJ, fonte normativa, padrão do XSD), sem o valor recebido"
_RAIZ_DA_EMPRESA = "CNPJ-base (8 posições) do certificado ou do emitente CNPJ: dado da empresa; o caso CPF sai antes, sem o número"
_ID_INTERNO = "UUID da linha FiscalDocument, não dado de pessoa"
_SO_COM_LETRA = "só levanta para CNPJ com letra (alfanumérico), que nunca é CPF"

#: (arquivo, trecho da expressão) -> motivo. Não acrescente aqui CPF, e-mail, telefone ou documento de pessoa.
EXCECOES: dict[tuple[str, str], str] = {
    ("app/api/v1/cadastro.py", "documento"): _TIPO_DOC,
    ("app/api/v1/transportes_consulta.py", "documento.upper()"): _TIPO_DOC,
    ("app/api/v1/transportes_consulta.py", "documento"): _TIPO_DOC,
    ("app/api/v1/transportes_status.py", "documento.upper()"): _TIPO_DOC,
    ("app/api/v1/transportes_status.py", "documento"): _TIPO_DOC,
    ("app/cadastro/credenciamento.py", "documento"): _TIPO_DOC,
    ("app/cte/cancelamento.py", "documento.chave"): _CNPJ_DA_CHAVE,
    ("app/cte/evento_registro.py", "documento.codigo_status or 'nenhum'"): _STATUS,
    ("app/cte/evento_registro.py", "documento.protocolo or 'nenhum'"): _STATUS,
    ("app/mdfe/evento_servico.py", "documento.codigo_status or 'nenhum'"): _STATUS,
    ("app/danfe/base.py", "documento"): _TIPO_DOC,
    ("app/fiscal/retencao.py", "documento"): _TIPO_DOC,
    (
        "app/mdfe/gerador.py",
        "', '.join(sem_documento)",
    ): "municípios de descarga sem documento fiscal (índices)",
    ("app/nfse/adapter.py", "documento"): _TIPO_DOC,
    ("app/nfse/dps.py", "MAX_DOCUMENTOS_AJUSTE_BC"): "constante numérica do leiaute",
    ("app/nfse/dps.py", "doc.tp_ajuste"): "tipo de ajuste da base de cálculo (`doc` é docAjusteBC)",
    (
        "app/nfse/dps.py",
        "doc.dfe_nacional.tipo_chave",
    ): "tipo de chave de DF-e (`doc` é docAjusteBC)",
    (
        "app/nfse/dps.py",
        "doc.doc_fiscal_outro.c_mun",
    ): "código IBGE do município do documento fiscal (`doc` é docAjusteBC)",
    (
        "app/nfse/servico.py",
        "', '.join((c.cnpj_prestador or 'titular do certificado' for c in configs))",
    ): "CNPJ dos prestadores na configuração do próprio tenant, conferido como CNPJ ao gravar",
    ("app/recebidos/distribuicao.py", "MAX_DOCUMENTOS_POR_LOTE"): "constante numérica do lote",
    ("app/recebidos/leitura_cte.py", "documento"): _TIPO_DOC,
    ("app/api/v1/nfe_emissao.py", "cnpj_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    ("app/api/v1/transportes.py", "cnpj_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    (
        "app/api/v2/recebidos.py",
        "linha.cnpj",
    ): "CNPJ do interessado que recebeu a nota, gravado na distribuição (linha do banco)",
    ("app/certificates/service.py", "r.cnpj or chr(63)"): _CNPJ_DO_CERTIFICADO,
    ("app/cnpj/service.py", "cnpj"): _CNPJ_JA_VALIDADO,
    ("app/cte/evento_registro.py", "do_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    ("app/cte/evento_registro.py", "cnpj_emitente"): _CNPJ_DA_CHAVE,
    ("app/mdfe/evento_servico.py", "do_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    ("app/mdfe/evento_servico.py", "cnpj_emitente"): _CNPJ_DA_CHAVE,
    (
        "app/nfe/eventos_rtc.py",
        "autor",
    ): "`autor` é o código tpAutor (1 ou 2) do evento, não uma pessoa",
    ("app/api/v1/nfce.py", "documento.codigo_status or 'SEM_CONF'"): _STATUS,
    ("app/api/v1/nfce.py", "documento.chave"): _STATUS,
    (
        "app/cte/evento_tomador.py",
        "'pessoa física (CPF)' if cpf else 'desconhecido neste XML'",
    ): "diz que o tomador é pessoa física; o CPF não entra",
    ("app/cte/evento_tomador.py", "do_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    ("app/cte/evento_tomador.py", "cnpj_tomador"): _CNPJ_DO_XML,
    ("app/cte/gerador.py", "regra_cnpj"): _REGRA,
    ("app/cte/gerador.py", "regra_cpf"): _REGRA,
    (
        "app/ctesimp/gerador.py",
        "documento.chave",
    ): "chave de acesso da NF-e transportada (identificador do documento, não de pessoa)",
    ("app/mdfe/evento_contratante.py", "do_certificado or 'sem CNPJ'"): _CNPJ_DO_CERTIFICADO,
    ("app/mdfe/evento_contratante.py", "', '.join(contratantes) or 'nenhum'"): _CNPJ_DO_XML,
    # Junção com o CNPJ alfanumérico, a reforma e os documentos novos (BP-e, DC-e, NF3e, NFAg/NFGás, Integra Contador).
    ("app/api/v1/bpe.py", "documento.chave"): (
        "chave de acesso do próprio BP-e: o emitente do BP-e é sempre CNPJ (a transportadora)"
    ),
    ("app/api/v1/bpe.py", "cstat_da_prova(documento) or 'nenhum'"): _STATUS,
    ("app/api/v1/bpe_variantes.py", "cstat_da_prova(documento) or 'nenhum'"): _STATUS,
    ("app/api/v1/dce.py", "documento.codigo_status or 'nenhum'"): _STATUS,
    ("app/api/v1/transportes_consulta.py", "alvo.documento.upper()"): _TIPO_DOC,
    ("app/api/v2/recebidos.py", "motor.documento"): _TIPO_DOC,
    ("app/api/v2/recebidos.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/bpe/servico.py", "raiz_cnpj(do_certificado) or 'ausente'"): _RAIZ_DA_EMPRESA,
    ("app/bpe/servico.py", "raiz_cnpj(cnpj)"): _RAIZ_DA_EMPRESA,
    ("app/cte/evento.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/dce/servico.py", "raiz_cnpj(do_certificado) or 'ausente'"): _RAIZ_DA_EMPRESA,
    ("app/dce/servico.py", "raiz_cnpj(cnpj)"): _RAIZ_DA_EMPRESA,
    ("app/dce/servico.py", "str(documento.id)"): _ID_INTERNO,
    ("app/dce/xsd.py", "_caminho(documento, erro.path)"): (
        "caminho do elemento no XML (`documento` é a árvore lxml), não o valor dele"
    ),
    ("app/dfe_servicos/servico.py", "raiz_cnpj(do_certificado) or 'ausente'"): _RAIZ_DA_EMPRESA,
    ("app/dfe_servicos/servico.py", "raiz_cnpj(cnpj)"): _RAIZ_DA_EMPRESA,
    ("app/nf3e/servico.py", "raiz_cnpj(certificado.cnpj) or 'ausente'"): _RAIZ_DA_EMPRESA,
    ("app/nf3e/servico.py", "raiz_cnpj(cnpj_emitente)"): _RAIZ_DA_EMPRESA,
    ("app/nf3e/servico.py", "str(documento.id)"): _ID_INTERNO,
    ("app/nfe/base.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/nfe/epec.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/nfe/identidade.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/nfe/identidade.py", "FONTE_CERTIFICADO_CPF"): _CONSTANTE,
    ("app/nfe/identidade.py", "raiz_cnpj(do_titular) or 'ausente'"): _RAIZ_DA_EMPRESA,
    ("app/nfe/identidade.py", "raiz_cnpj(emitente.documento)"): _RAIZ_DA_EMPRESA,
    ("app/nfe/inutilizacao.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/nfe/reconciliacao.py", "str(documento.id)"): _ID_INTERNO,
    ("app/nfe/reconciliacao.py", "documento.tipo_documento"): _TIPO_DOC,
    ("app/nfse/schemas.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("app/tenants/schemas.py", "MENSAGEM_CNPJ_INVALIDO"): _CONSTANTE,
    ("src/notasbr/cadastros.py", "normalizar_cnpj(valor)"): _SO_COM_LETRA,
    ("src/notasbr/cadastros.py", "documento"): _TIPO_DOC,
    ("src/notasbr/cadastros.py", "PADRAO_CNPJ_NUMERICO"): _CONSTANTE,
    ("src/notasbr/regras/chave_regras.py", "documento if not e_cpf else _OMITIDO"): _GUARDADO,
    (
        "src/notasbr/regras/chave_regras.py",
        "ctx.chave_parseada.cnpj if not e_cpf else _OMITIDO",
    ): _GUARDADO,
}

_PESSOA = re.compile(
    r"cpf|\bdocumento\b|documento_|_documento|\bdoc\b|e_?mail|telefone|\bfone\b|pagador|contratante|"
    r"identificacao|condutor|proprietario|\bpessoa\b|tomador|intermediario|cnpj|interessado|\bautor\b",
    re.IGNORECASE,
)
_LOGGERS = frozenset({"logger", "log", "logging", "_logger"})
_CAMPOS = frozenset({"detalhe", "detail", "motivo", "mensagem", "message", "descricao"})
_REGISTRO_DO_AUDITOR = frozenset({"erro", "aviso", "info"})


_SEGURAS = frozenset({"len", "cnpj_recebido"})


def _e_len(no: ast.AST) -> bool:
    """`len(x)` e `cnpj_recebido(x)` (CNPJ bem formado ou só o tamanho) não identificam ninguém."""
    return isinstance(no, ast.Call) and isinstance(no.func, ast.Name) and no.func.id in _SEGURAS


def _interpoladas(no: ast.AST) -> list[ast.expr]:
    """Expressões que entram no texto: `{x}` de f-string, `% x` e `.format(x)`."""
    achadas: list[ast.expr] = []
    for filho in ast.walk(no):
        if isinstance(filho, ast.FormattedValue):
            achadas.append(filho.value)
        elif (
            isinstance(filho, ast.BinOp)
            and isinstance(filho.op, ast.Mod)
            and isinstance(filho.left, ast.Constant)
        ):
            direita = filho.right
            achadas += list(direita.elts) if isinstance(direita, ast.Tuple) else [direita]
        elif (
            isinstance(filho, ast.Call)
            and isinstance(filho.func, ast.Attribute)
            and filho.func.attr == "format"
            and isinstance(filho.func.value, ast.Constant | ast.JoinedStr)
        ):
            achadas += [*filho.args, *(k.value for k in filho.keywords)]
    return achadas


def _e_log(no: ast.Call) -> bool:
    return (
        isinstance(no.func, ast.Attribute)
        and isinstance(no.func.value, ast.Name)
        and no.func.value.id in _LOGGERS
    )


def _e_registro_do_auditor(no: ast.Call) -> bool:
    return (
        isinstance(no.func, ast.Attribute)
        and no.func.attr in _REGISTRO_DO_AUDITOR
        and isinstance(no.func.value, ast.Name)
        and no.func.value.id == "ctx"
    )


def achados(texto: str, relativo: str) -> list[tuple[str, str, int]]:
    """`(arquivo, expressão, linha)` de cada dado de pessoa interpolado em mensagem. O teste testa o detector."""
    arvore = ast.parse(texto)
    saida: dict[tuple[int, int, str], tuple[str, str, int]] = {}

    def olhar(expressoes: list[ast.expr]) -> None:
        for e in expressoes:
            if _e_len(e):
                continue
            trecho = ast.unparse(e)
            if _PESSOA.search(trecho):
                saida[(e.lineno, e.col_offset, trecho)] = (relativo, trecho, e.lineno)

    for no in ast.walk(arvore):
        if isinstance(no, ast.Raise) and no.exc is not None:
            olhar(_interpoladas(no.exc))
        elif isinstance(no, ast.Call):
            for k in no.keywords:
                if k.arg in _CAMPOS:
                    olhar(_interpoladas(k.value))
            if _e_log(no):
                olhar(_interpoladas(no))
                olhar([*no.args[1:]])
                for k in no.keywords:
                    if k.arg == "extra" and isinstance(k.value, ast.Dict):
                        olhar([v for v in k.value.values if not _e_len(v)])
            if _e_registro_do_auditor(no):
                olhar(_interpoladas(no))
                olhar([k.value for k in no.keywords])
    return sorted(saida.values(), key=lambda a: a[2])


def _todos() -> list[tuple[str, str, int]]:
    todos: list[tuple[str, str, int]] = []
    for pasta in PASTAS:
        for arquivo in sorted(RAIZ.joinpath(pasta).rglob("*.py")):
            relativo = arquivo.relative_to(RAIZ).as_posix()
            todos += achados(arquivo.read_text(encoding="utf-8"), relativo)
    return todos


def test_nenhum_dado_de_pessoa_em_mensagem_de_erro_nem_em_log() -> None:
    novos = [
        f"{arquivo}:{linha}: {trecho[:70]!r}"
        for arquivo, trecho, linha in _todos()
        if (arquivo, trecho) not in EXCECOES
    ]
    assert not novos, (
        "a mensagem diz o campo e a regra, nunca o valor (CPF com pontuação tem 14 posições):\n"
        + "\n".join(novos)
    )


def test_excecoes_ainda_acontecem() -> None:
    """Exceção que não acontece mais é exceção morta: sai da lista, para não cobrir uma regra nova no lugar."""
    existentes = {(a, t) for a, t, _ in _todos()}
    assert not sorted(set(EXCECOES) - existentes)


class TestDetector:
    """O inventário só protege se acusar cada forma em que o CPF já voltou ao cliente."""

    def _um(self, codigo: str) -> list[str]:
        return [t for _, t, _ in achados(codigo, "x.py")]

    def test_acusa_fstring_em_raise(self) -> None:
        assert self._um('raise ErroX(f"CPF inválido: {cpf}")\n') == ["cpf"]
        assert self._um('raise ErroX(f"inválido: {pessoa.documento!r}")\n') == ["pessoa.documento"]

    def test_acusa_percent_e_format(self) -> None:
        assert self._um('raise ErroX("CPF %s" % cpf)\n') == ["cpf"]
        assert self._um('raise ErroX("CPF {}".format(dest_cpf))\n') == ["dest_cpf"]
        assert self._um('raise ErroX("CPF %s %s" % (a, cpf_do_condutor))\n') == ["cpf_do_condutor"]

    def test_acusa_detalhe_motivo_e_mensagem_fora_de_raise(self) -> None:
        assert self._um('ErroDeCliente(detalhe=f"x {documento}")\n') == ["documento"]
        assert self._um('rejeitar(motivo=f"x {tomador}")\n') == ["tomador"]

    def test_acusa_log_inclusive_argumento_e_extra(self) -> None:
        assert self._um('logger.warning("falhou %s", cpf)\n') == ["cpf"]
        assert self._um('logger.info("x", extra={"cpf": cpf})\n') == ["cpf"]
        assert self._um('logger.error(f"x {email}")\n') == ["email"]
        assert self._um('logger.error(f"x {telefone}")\n') == ["telefone"]

    def test_acusa_registro_do_auditor(self) -> None:
        assert self._um('ctx.erro("C-1", f"emitente {documento}", no_xml=documento)\n') == [
            "documento",
            "documento",
        ]

    def test_tamanho_nao_conta(self) -> None:
        assert self._um('raise ErroX(f"CPF com {len(cpf)} posições")\n') == []
        assert self._um('logger.info("x", extra={"n": len(documento)})\n') == []

    def test_o_que_nao_e_mensagem_nao_conta(self) -> None:
        assert self._um('x = f"{cpf}"\nprint(f"{cpf}")\n') == []
        assert self._um('raise ErroX("CPF inválido")\n') == []
        assert self._um('raise ErroX(f"chave {chave}")\n') == []
        assert self._um('def f():\n    """usa {cpf}"""\n    # {cpf}\n') == []

    def test_campo_de_cnpj_entra_na_regra_e_cnpj_recebido_nao(self) -> None:
        assert self._um('raise ErroX(f"CNPJ inválido: {cnpj!r}")\n') == ["cnpj"]
        assert self._um('raise ErroX(f"CNPJ de {interessado}")\n') == ["interessado"]
        assert self._um('raise ErroX(f"autor {autor}")\n') == ["autor"]
        assert self._um('raise ErroX(f"CNPJ inválido {cnpj_recebido(cnpj)}")\n') == []
        assert self._um('raise ErroX(f"sem endpoint na {autorizador}")\n') == []
