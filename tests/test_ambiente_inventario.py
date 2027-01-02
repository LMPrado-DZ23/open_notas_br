"""Inventário: ambiente fiscal ↔ `tpAmb` só pela fonte única (`app/core/ambiente.py`).

Os defeitos que este lote fechou tinham a mesma forma: um mapeamento local (`"1" if ambiente == PRODUCAO else
"2"`, `PRODUCAO if x == "1" else HOMOLOGACAO`, um dicionário nome→código) ou um `"2"` escrito à mão num fluxo que
aceita os dois ambientes (`tp_amb="2"`, `ambiente: str = "2"`, `WebserviceSefaz.ambiente == "2"`). Este teste varre
`app/` pela AST e falha quando aparece um novo. Exceção só nomeada, uma a uma, com motivo — e uma exceção que não
casa mais com nada também falha, para a lista não envelhecer em silêncio.

O que conta como achado (fora de `app/core/ambiente.py`):

- **mapeamento**: expressão condicional que escolhe entre valores de ambiente (`"1"`/`"2"`, `"producao"`/
  `"homologacao"`, `AmbienteFiscal.*`) a partir de um ambiente; dicionário que liga nome a código;
- **literal**: argumento nomeado, parâmetro com padrão, atribuição ou comparação de `ambiente`/`tp_amb`/`tpAmb`
  com `"1"`/`"2"`; padrão `"homologacao"`/`AmbienteFiscal.HOMOLOGACAO` em parâmetro de ambiente; `<tpAmb>1|2<`
  escrito dentro de texto.
"""

from __future__ import annotations

import ast
import pathlib
import re

RAIZ = pathlib.Path(__file__).resolve().parent.parent
FONTE_UNICA = "app/core/ambiente.py"

NOMES_DE_AMBIENTE = {
    "ambiente",
    "tp_amb",
    "tpAmb",
    "tp_amb_esperado",
    "tp_amb_evento",
    "tp_amb_csc",
    "codigo_ambiente",
}
CODIGOS = {"1", "2"}
NOMES = {"producao", "homologacao"}
TPAMB_EM_TEXTO = re.compile(r"<tpAmb>[12]<")
FUNCOES_DA_FONTE = {"tp_amb", "ambiente_fiscal", "ambiente_do_contrato_v2"}

#: (arquivo, começo do trecho) → motivo. O trecho é o `ast.unparse` do nó achado; a exceção vale para os achados
#: do arquivo que começam com o texto dado. Toda entrada aqui é decisão, não esquecimento.
EXCECOES: dict[tuple[str, str], str] = {
    (
        "app/api/v1/dce.py",
        "ambiente: Literal['homologacao', 'producao'] = Field(default='homologacao'",
    ): "padrão público da emissão v1 da DC-e; produção exige pedido explícito, tenant habilitado e escopo",
    (
        "app/api/v1/dce.py",
        "ambiente: Literal['homologacao', 'producao'] = Query(default='homologacao')",
    ): "padrão público do status da DC-e (só leitura do autorizador); produção exige o parâmetro explícito",
    # Contrato público (OpenAPI): o padrão é visível ao cliente, e mudá-lo quebraria quem não manda o campo. O
    # pedido explícito vale; produção nunca sai sem ser pedida.
    (
        "app/api/v1/nfe_emissao.py",
        "ambiente: Literal['1', '2'] = '2'",
    ): "padrão público de GET /v1/nfe/status",
    (
        "app/api/v1/nfe_dfe.py",
        "ambiente: str = Field(default='2'",
    ): "padrão público da distribuição DF-e",
    (
        "app/api/v1/nfe_eventos_rtc.py",
        "ambiente: Literal['1', '2'] = '2'",
    ): "padrão público do evento RTC",
    ("app/api/v1/nfe_manifestacao.py", "ambiente: Literal['1', '2'] = '2'"): (
        "padrão público da manifestação do destinatário"
    ),
    (
        "app/api/v1/bpe.py",
        "ambiente: Literal['homologacao', 'producao'] = Field(default='homologacao'",
    ): "padrão público da emissão v1 do BP-e; produção exige pedido explícito, tenant habilitado e escopo",
    (
        "app/api/v1/bpe_variantes.py",
        "ambiente: Literal['homologacao', 'producao'] = Field(default='homologacao'",
    ): "padrão público da emissão v1 do BP-e TM e do TA; produção exige pedido explícito, tenant habilitado e escopo",
    (
        "app/api/v1/bpe.py",
        "ambiente: Literal['homologacao', 'producao'] = Query(default='homologacao'",
    ): "padrão público do status do serviço v1 do BP-e (só consulta, nada é emitido)",
    (
        "app/dfe_servicos/v1.py",
        "ambiente: Literal['homologacao', 'producao'] = Field(default='homologacao'",
    ): (
        "padrão público da emissão v1 da NFCom, da NFAg e da NFGás; produção exige pedido explícito, tenant "
        "habilitado e escopo"
    ),
    (
        "app/api/v1/nfag.py",
        "ambiente: Literal['homologacao', 'producao'] = Query(default='homologacao')",
    ): ("padrão público do status do serviço da NFAg; só leitura, sem emissão"),
    (
        "app/api/v2/nfag.py",
        "ambiente: Literal['simulacao', 'homologacao', 'producao'] = Query(default='homologacao')",
    ): "padrão público do status do serviço da NFAg no /v2; só leitura, produção passa pela trava do ambiente",
    (
        "app/api/v2/nfcom.py",
        "ambiente: Literal['simulacao', 'homologacao', 'producao'] = Query(default='homologacao')",
    ): "padrão público do status do serviço da NFCom no /v2; só leitura, produção passa pela trava do ambiente",
    (
        "app/api/v1/nfgas.py",
        "ambiente: Literal['homologacao', 'producao'] = Query(default='homologacao')",
    ): ("padrão público do status do serviço da NFGás; só leitura, sem emissão"),
    (
        "app/api/v2/nfgas.py",
        "ambiente: Literal['simulacao', 'homologacao', 'producao'] = Query(default='homologacao')",
    ): "padrão público do status do serviço da NFGás no /v2; só leitura, produção passa pela trava do ambiente",
    ("app/api/v1/nfe_inutilizacao.py", "ambiente: str = Field(default='homologacao'"): (
        "padrão público da inutilização v1; produção exige pedido explícito (A6)"
    ),
    ("app/api/v1/transportes_mdfe_dfe.py", "ambiente: Literal['1', '2'] = Field(default='2'"): (
        "padrão público da distribuição DF-e do MDF-e"
    ),
    ("app/api/v2/recebidos.py", "ambiente: AmbienteV2 = 'homologacao'"): (
        "padrão público da sincronização de recebidos (/v2/recebidos); produção exige pedido explícito "
        "e passa pela trava do envelope de emissão"
    ),
    (
        "app/api/v1/nf3e.py",
        "ambiente: Literal['homologacao', 'producao'] = Field(default='homologacao'",
    ): (
        "padrão público da emissão da NF3e v1; produção exige pedido explícito, o modelo habilitado e o "
        "escopo `producao`"
    ),
    ("app/api/v1/transportes_consulta.py", "ambiente: Annotated[Literal['1', '2']"): (
        "padrão público da consulta de CT-e/MDF-e"
    ),
    ("app/api/v1/transportes_mdfe_nao_encerrados.py", "ambiente: Annotated[Literal['1', '2']"): (
        "padrão público da consulta de MDF-e não encerrados"
    ),
    ("app/api/v1/transportes_status.py", "ambiente: Annotated[Literal['1', '2']"): (
        "padrão público do status de CT-e/MDF-e"
    ),
    ("app/api/v1/transportes_cteos.py", "ambiente: str = Field(default='homologacao'"): (
        "padrão público da emissão de CT-e OS; produção exige pedido explícito (A6)"
    ),
    ("app/api/v1/transportes_ctesimp.py", "ambiente: str = Field(default='homologacao'"): (
        "padrão público da emissão do CT-e Simplificado; produção exige pedido explícito (A6)"
    ),
    ("app/api/v1/transportes_transmissao.py", "ambiente: str = Field(default='homologacao'"): (
        "padrão público da emissão de CT-e e de MDF-e; produção exige pedido explícito (A6)"
    ),
    (
        "app/api/v2/operacoes.py",
        "ambiente: Literal['simulacao', 'homologacao', 'producao'] = 'homologacao'",
    ): ("padrão público do status-servico v2 (domínio do contrato v2)"),
    (
        "app/api/v2/documentos.py",
        "ambiente: Literal['simulacao', 'homologacao', 'producao'] = Query(default='homologacao')",
    ): "padrão público de GET /v2/capacidades (só leitura); a resposta diz o ambiente em `filtros`",
    ("app/nfe/pedido.py", "ambiente: str = Field(default='2'"): (
        "padrão público do pedido de NF-e/NFC-e v1; valor fora de 1/2 é 422 (`_ambiente_do_pedido`)"
    ),
    ("app/assessment/schemas.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "padrão público do pedido de apuração"
    ),
    ("app/nfse/schemas.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "padrão público do pedido de NFS-e"
    ),
    ("app/tenants/schemas.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "padrão público da configuração fiscal do tenant"
    ),
    ("app/integrations/base.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "padrão público do evento de parceiro; produção exige pedido explícito, modelo habilitado e escopo"
    ),
    ("app/nfse/factory.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "só alimenta o dublê sem rede; o transporte real sai da configuração do tenant"
    ),
    # Persistência: padrão de coluna. O código que grava informa o ambiente; tirar o padrão exige migração do
    # `server_default` e fica para um lote próprio.
    ("app/db/models/invoice.py", "ambiente: Mapped[str] = mapped_column(String(1)"): (
        "coluna de NfeEvento/NfeEventoRTC; os serviços gravam o ambiente do pedido"
    ),
    ("app/db/models/invoice.py", "ambiente: Mapped[AmbienteFiscal] = mapped_column("): (
        "colunas de Invoice e FiscalDocument; as rotas gravam o ambiente do pedido ou do documento"
    ),
    ("app/db/models/nfce_regularizacao.py", "ambiente: Mapped[AmbienteFiscal] = mapped_column("): (
        "coluna da regularização de NFC-e"
    ),
    ("app/db/models/tenant.py", "ambiente: Mapped[AmbienteFiscal] = mapped_column("): (
        "coluna de TenantFiscalConfig"
    ),
    # Dublê sem rede: não há ambiente real, e a fábrica que o monta não conhece o tenant.
    ("app/nfse/adapter.py", "ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO"): (
        "SefinMockAdapter: dublê determinístico, nunca transmite"
    ),
    # Leitura, não escolha: compara o `tpAmb` que o autorizador devolveu para decidir um aviso.
    ("app/nfse/errors.py", "self.ambiente == '2'"): (
        "aviso de homologação na mensagem de erro da SEFIN: lê o `tpAmb` devolvido, não escolhe ambiente"
    ),
}


def _excecao(arquivo: str, trecho: str) -> tuple[str, str] | None:
    return next(
        (chave for chave in EXCECOES if chave[0] == arquivo and trecho.startswith(chave[1])), None
    )


def _arquivos() -> list[pathlib.Path]:
    return sorted((RAIZ / "app").rglob("*.py"))


def _nome(no: ast.AST) -> str | None:
    if isinstance(no, ast.Name):
        return no.id
    if isinstance(no, ast.Attribute):
        return no.attr
    return None


def _constante(no: ast.AST | None, valores: set[str]) -> bool:
    return isinstance(no, ast.Constant) and no.value in valores


def _enum_ambiente(no: ast.AST | None) -> bool:
    return (
        isinstance(no, ast.Attribute)
        and _nome(no.value) == "AmbienteFiscal"
        and no.attr in {"PRODUCAO", "HOMOLOGACAO"}
    )


def _valor_de_ambiente(no: ast.AST | None) -> bool:
    return _constante(no, CODIGOS | NOMES) or _enum_ambiente(no)


def _padrao_de_ambiente(no: ast.AST | None) -> bool:
    """Padrão escrito à mão: código, nome ou enum — direto ou num `Field(default=...)`/`mapped_column(...)`."""
    if _valor_de_ambiente(no):
        return True
    if isinstance(no, ast.Call):
        if _nome(no.func) in FUNCOES_DA_FONTE:
            # Derivado da fonte única (`tp_amb(AmbienteFiscal.HOMOLOGACAO)`): é a forma aceita do ambiente fixo.
            return False
        candidatos = [k.value for k in no.keywords if k.arg == "default"] + list(no.args[:1])
        return any(_valor_de_ambiente(c) for c in candidatos)
    return False


def _menciona_ambiente(no: ast.AST) -> bool:
    texto = ast.unparse(no)
    return "amb" in texto or "AmbienteFiscal" in texto or "producao" in texto


def _docstrings(arvore: ast.AST) -> set[int]:
    ids = set()
    for no in ast.walk(arvore):
        if isinstance(no, ast.Expr) and isinstance(no.value, ast.Constant):
            ids.add(id(no.value))
    return ids


def _achados_do_arquivo(arvore: ast.AST) -> list[tuple[int, str]]:
    """(linha, trecho) de cada achado; o trecho é o `ast.unparse` do nó."""
    nos: list[ast.AST] = []
    achados: list[tuple[int, str]] = []
    docstrings = _docstrings(arvore)
    for no in ast.walk(arvore):
        if isinstance(no, ast.IfExp):
            ramos = (no.body, no.orelse)
            if all(_valor_de_ambiente(r) for r in ramos) and (
                any(_constante(r, NOMES) or _enum_ambiente(r) for r in ramos)
                or _menciona_ambiente(no.test)
            ):
                nos.append(no)
        elif isinstance(no, ast.Dict):
            for chave, valor in zip(no.keys, no.values, strict=True):
                nome_para_codigo = (
                    _constante(chave, NOMES) or _enum_ambiente(chave)
                ) and _constante(valor, CODIGOS)
                codigo_para_nome = _constante(chave, CODIGOS) and (
                    _constante(valor, NOMES) or _enum_ambiente(valor)
                )
                if nome_para_codigo or codigo_para_nome:
                    nos.append(no)
                    break
        elif isinstance(no, ast.Call):
            nos.extend(
                k
                for k in no.keywords
                if k.arg in NOMES_DE_AMBIENTE and _constante(k.value, CODIGOS)
            )
        elif isinstance(no, ast.arguments):
            posicionais = no.posonlyargs + no.args
            pares = list(
                zip(posicionais[len(posicionais) - len(no.defaults) :], no.defaults, strict=True)
            )
            pares += [
                (a, d) for a, d in zip(no.kwonlyargs, no.kw_defaults, strict=True) if d is not None
            ]
            for argumento, padrao in pares:
                if argumento.arg in NOMES_DE_AMBIENTE and _padrao_de_ambiente(padrao):
                    anotacao = (
                        f": {ast.unparse(argumento.annotation)}" if argumento.annotation else ""
                    )
                    achados.append(
                        (padrao.lineno, f"{argumento.arg}{anotacao} = {ast.unparse(padrao)}")
                    )
        elif isinstance(no, ast.AnnAssign):
            alvo = _nome(no.target) or ""
            if (
                alvo in NOMES_DE_AMBIENTE or alvo.upper().startswith("TP_AMB")
            ) and _padrao_de_ambiente(no.value):
                nos.append(no)
        elif isinstance(no, ast.Assign):
            # Variável local com o enum (`ambiente = AmbienteFiscal.HOMOLOGACAO`) não é tpAmb literal: é o ambiente
            # fixo de rota que só gera, e o `tpAmb` dela sai de `tp_amb(ambiente)`.
            alvos = [_nome(a) or "" for a in no.targets]
            if (
                any(
                    a in NOMES_DE_AMBIENTE or a.upper().startswith(("TP_AMB", "AMBIENTE"))
                    for a in alvos
                )
                and _padrao_de_ambiente(no.value)
                and not _enum_ambiente(no.value)
            ):
                nos.append(no)
        elif isinstance(no, ast.Compare):
            lados = [no.left, *no.comparators]
            if any(_nome(lado) in NOMES_DE_AMBIENTE for lado in lados) and any(
                _constante(lado, CODIGOS) for lado in lados
            ):
                nos.append(no)
        elif (
            isinstance(no, ast.Constant)
            and isinstance(no.value, str)
            and id(no) not in docstrings
            and TPAMB_EM_TEXTO.search(no.value)
        ):
            nos.append(no)
    achados += [(getattr(no, "lineno", 0), ast.unparse(no)) for no in nos]
    return achados


def _achados() -> list[tuple[str, int, str]]:
    resultado = []
    for arquivo in _arquivos():
        relativo = arquivo.relative_to(RAIZ).as_posix()
        if relativo == FONTE_UNICA:
            continue
        arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
        resultado += [(relativo, linha, trecho) for linha, trecho in _achados_do_arquivo(arvore)]
    return resultado


def test_ambiente_so_pela_fonte_unica() -> None:
    novos = sorted(
        f"{arquivo}:{linha}: {trecho}"
        for arquivo, linha, trecho in _achados()
        if _excecao(arquivo, trecho) is None
    )
    assert novos == [], (
        "mapeamento local ou tpAmb literal fora de app/core/ambiente.py — use tp_amb/ambiente_fiscal/"
        "ambiente_do_contrato_v2, ou nomeie a exceção com motivo em EXCECOES"
    )


def test_toda_excecao_ainda_existe() -> None:
    """Exceção que não casa com nada envelheceu: tire-a da lista."""
    usadas = {_excecao(arquivo, trecho) for arquivo, _, trecho in _achados()}
    assert sorted(set(EXCECOES) - usadas) == []


def test_toda_excecao_tem_motivo() -> None:
    assert all(motivo.strip() for motivo in EXCECOES.values())


# ------------------------------------------------------------------ o detector pega o que deve (prova negativa)
CASOS_PROIBIDOS = [
    'x = "1" if ambiente == AmbienteFiscal.PRODUCAO else "2"',
    'x = AmbienteFiscal.PRODUCAO if codigo == "1" else AmbienteFiscal.HOMOLOGACAO',
    'x = "producao" if documento.ambiente == "1" else "homologacao"',
    'TP_AMB = {"producao": "1", "homologacao": "2"}',
    'montar(chave=c, tp_amb="2")',
    'def f(*, ambiente: str = "2"): ...',
    "def f(ambiente: AmbienteFiscal = AmbienteFiscal.HOMOLOGACAO): ...",
    'def f(*, ambiente: str = "homologacao"): ...',
    'TP_AMB_HOMOLOGACAO = "2"',
    'consulta.where(WebserviceSefaz.ambiente == "2")',
    "class A:\n    tp_amb: str = '2'",
    'x = f"<retConsStatServ><tpAmb>2</tpAmb>"',
]

CASOS_PERMITIDOS = [
    "x = tp_amb(ambiente)",
    'tp_insc = "1" if len(doc) == 11 else "2"',
    'id_dest = "1" if uf == emitente.uf else "2"',
    'def f():\n    """Exemplo: <tpAmb>2</tpAmb> em documentação."""',
    "def f(*, ambiente: str): ...",
    'fin = ide["finNFe"] == "1"',
    "TP_AMB = tp_amb(AmbienteFiscal.HOMOLOGACAO)",
    "ambiente = AmbienteFiscal.HOMOLOGACAO",
]


def _achados_do_trecho(codigo: str) -> list[tuple[int, str]]:
    return _achados_do_arquivo(ast.parse(codigo))


def test_detector_pega_os_casos_proibidos() -> None:
    nao_pegos = [codigo for codigo in CASOS_PROIBIDOS if not _achados_do_trecho(codigo)]
    assert nao_pegos == []


def test_detector_nao_pega_os_casos_permitidos() -> None:
    falsos = [codigo for codigo in CASOS_PERMITIDOS if _achados_do_trecho(codigo)]
    assert falsos == []
