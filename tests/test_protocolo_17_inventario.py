"""Nenhum lugar do motor fixa 15 posições no protocolo da NF-e e da NFC-e (NT 2025.002-RTC v1.62, §5.1: 15 ou 17).

Acha o limite pela forma (regex `{15}` ou `{1,15}`, `len()` contra 15 ou 16, `max_length=15`, `String(15)`, `[:15]`, ou uma
constante que vale 15), e não por lista de arquivos: um limite novo falha aqui até ser corrigido ou justificado, também na
função que já tem um. A lista diz o que cada um mede. Não vê o tamanho guardado em variável nem `range`.
"""

from __future__ import annotations

import ast
import json
import re
from collections import Counter
from collections.abc import Set
from pathlib import Path

import pytest
from app.db.base import Base
from app.nfe.evento import PADRAO_PROTOCOLO
from lxml import etree

SCHEMAS = Path("src/notasbr/schemas")
XS = "{http://www.w3.org/2001/XMLSchema}"

#: O que o limite mede, e onde. Nenhum é protocolo da NF-e ou da NFC-e.
JUSTIFICADOS: dict[str, set[str]] = {
    "`TProt` de 15 do CT-e, do MDF-e e do BP-e, conferido no XSD de cada um no fim deste arquivo": {
        "app/api/v1/transportes_eventos.py ProtocoloEvento",
        "app/api/v2/bpe.py prova_completa",
        "app/bpe/autorizacao.py PROTOCOLO",
        "app/bpe/evento.py PROTOCOLO",
        "app/cte/eventos_prestacao.py _protocolo",
        "app/mdfe/evento.py PADRAO_PROTOCOLO",
        "app/db/models/documento_recebido.py EventoRecebido.protocolo_evento",
    },
    "protocolo de evento da NF-e no pedido de cancelamento dele: os pacotes desses eventos só aceitam 15": {
        "app/contrato_v2/evento_proprio.py DadosCancelamento.nProtEvento",
    },
    "o padrão de 15 ou 17, e o de 15 dos modelos fora da NF-e": {
        "app/contrato_v2/prova.py _PROTOCOLO_DA_NFE",
        "app/contrato_v2/prova.py prova_completa",
        "app/nfe/evento.py PADRAO_PROTOCOLO",
    },
    "`TNSU`": {
        "app/api/v1/transportes_mdfe_dfe.py ConsultaDistribuicaoIn.nsu",
        "app/api/v2/recebidos.py SincronizarRecebidosIn.nsu",
        "app/mcp/ferramentas.py _BASE",
        "app/api/v2/recebidos.py ConfigurarDistribuicaoIn.nsu_inicial",
        *(
            f"app/db/models/distribuicao_dfe.py DistribuicaoDfeControle.{campo}"
            for campo in (
                *("max_nsu", "nsu_informado", "nsu_negado_declarado", "nsu_negado_max"),
                *("nsu_negado_teto", "ultimo_nsu"),
            )
        ),
        "app/db/models/distribuicao_dfe.py DistribuicaoDfeDocumento.nsu",
        "app/db/models/documento_recebido.py DocumentoRecebido.nsu",
        "app/db/models/invoice.py DfeControle.max_nsu",
        "app/db/models/invoice.py DfeControle.ultimo_nsu",
        "app/db/models/invoice.py DfeDocumento.nsu",
        "app/mdfe/dfe.py nsu_15",
        "app/nfe/dfe.py _nsu",
        "app/nfe/dfe_repositorio.py guardar",
        "app/recebidos/distribuicao_cte.py nsu_15",
        "app/recebidos/repositorio.py decodificar_cursor",
    },
    "`TRec`, o número do recibo do lote": {
        "app/api/v1/nfce.py ConsultaReciboNfceIn.recibo",
        "app/api/v1/nfce.py ConsultaReciboNfceOut.recibo",
        "app/api/v1/nfe_recibo.py consultar_recibo",
        "app/db/models/invoice.py FiscalDocument.recibo",
        "app/db/models/nfce_consulta_recibo.py NfceConsultaRecibo.recibo",
        "app/nfe/consulta_recibo_nfce_offline.py _validar_recibo",
        "app/nfe/recibo.py montar_consReciNFe",
        "app/nfe/servico.py emitir.documento.recibo",
    },
    "`idLote`, escolhido por quem envia": {
        "app/nfe/lote.py montar_enviNFe",
        *(
            f"app/nfe/{modulo}.py montar_env_evento"
            for modulo in ("epec", "evento", "eventos_rtc", "manifestacao")
        ),
    },
    "mínimo de 15 caracteres da justificativa e da correção": {
        "app/api/v1/transportes_transmissao.py exigir_contingencia_so_no_offline",
        "app/api/v2/dce.py _justificativa",
        "app/bpe/evento.py _justificativa",
        "app/contrato_v2/contingencia.py EntradaEmContingencia._dados_so_na_contingencia",
        "app/cte/evento.py montar_cancelamento",
        "app/dfe_servicos/v1.py EmissaoV1._contingencia_so_no_offline",
        "app/dfe_servicos/v2.py _justificativa",
        "app/nfe/cancelamento_nfce_offline.py _validar_justificativa",
        "app/nfe/evento.py cancelamento",
        "app/nfe/evento.py carta_correcao",
        "app/nfe/inutilizacao.py montar_inutilizacao",
        "app/nfe/manifestacao.py montar_evento",
        "app/nfse/evento.py PedidoCancelamento.validar",
    },
    "tamanho da inscrição municipal (`emit/IM` e `dest/IM`)": {
        "app/contrato_v2/complementos.py InscricaoMunicipal",
    },
    "parte inteira de valor e de quantidade": {
        "app/contrato_v2/grupos.py VolIn.qVol",
        "app/contrato_v2/pedido.py FORMATO_DEC",
        "app/contrato_v2/prova.py _DECIMAL_NFSE",
        "app/contrato_v2/tipos.py Decimal_",
        "app/danfe/etiquetas.py _QVOL",
        "app/danfe/formatos.py _DECIMAL",
        "app/importacao/colunas.py _SIMPLES",
    },
    "inscrição municipal, nome, pedido e outros campos do leiaute de cada documento": {
        "app/api/v2/nf3e.py _conferir_dados",
        "app/bpe/pedido.py EmitenteBPeIn.IM",
        "app/bpe/pedido_tm.py ComponenteTMIn.xNome",
        "app/contrato_v2/nfse.py ComExtIn.nDUIMP",
        "app/contrato_v2/nfse.py EmitenteNfseIn.IM",
        "app/contrato_v2/nfse.py PessoaNfseIn.IM",
        "app/contrato_v2/pedido.py ItemV2In.xPed",
        "app/contrato_v2/regras_rtc.py ndpi_valido",
        "app/cte/eventos_prestacao.py montar_desacordo",
        "app/cte/eventos_prestacao.py montar_registro_multimodal",
        "app/cte/pedido_comum.py ComponenteIn.nome",
        "app/cte/schemas.py CTeIn.caracteristica_transporte",
        "app/cteos/schemas.py ComponenteGTVeIn.nome",
        "app/ctesimp/schemas.py CTeSimplificadoIn.caracteristica_transporte",
        "app/dfe_servicos/leiaute.py DestIn.IM",
        "app/dfe_servicos/leiaute.py DestIn.cNIS",
        "app/integra_contador/contratos.py ConsultarDefis.idDefis",
        "app/nf3e/pedido.py AcessanteNF3eIn.idAcesso",
        "app/nfag/pedido.py MedidaNFAgIn.nUnidConsumo",
        "app/nfcom/pedido.py DestNFComIn.IM",
        "app/nfgas/pedido.py InstalacaoIn.idInstalacao",
        "app/nfse/dps.py _validar_substituicao",
    },
    "prefixo da chave de API": {
        "app/consumidores/service.py autenticar",
        "app/tenants/service.py autenticar",
    },
}


def _constantes_de_15(fonte: str) -> set[str]:
    """Nomes que valem 15 em qualquer módulo (`TAMANHO = 15`)."""
    return {
        ast.unparse(alvo)
        for no in ast.walk(ast.parse(fonte))
        if isinstance(no, ast.Assign | ast.AnnAssign)
        and isinstance(no.value, ast.Constant)
        and _constante(no.value, frozenset(), 15)
        for alvo in (no.targets if isinstance(no, ast.Assign) else [no.target])
    }


def _constante(no: ast.AST | None, nomes: Set[str], *valores: int) -> bool:
    if isinstance(no, ast.Set | ast.Tuple | ast.List):
        return any(_constante(e, nomes, *valores) for e in no.elts)
    if isinstance(no, ast.Name | ast.Attribute):
        return ast.unparse(no).rsplit(".", 1)[-1] in nomes
    return isinstance(no, ast.Constant) and type(no.value) is int and no.value in valores


def _fixa_15(no: ast.AST, nomes: Set[str]) -> bool:
    if isinstance(no, ast.Constant):
        return isinstance(no.value, str) and re.search(r"\{(\d*,)?15\}", no.value) is not None
    if isinstance(no, ast.Compare):
        lados = [no.left, *no.comparators]
        tamanho = any(isinstance(x, ast.Call) and ast.unparse(x.func) == "len" for x in lados)
        return tamanho and any(_constante(x, nomes, 15, 16) for x in lados)
    if isinstance(no, ast.Call):
        tamanhos = [k.value for k in no.keywords if k.arg in {"max_length", "length"}]
        if ast.unparse(no.func).rsplit(".", 1)[-1] in {"String", "VARCHAR"}:
            tamanhos += no.args
        return any(_constante(t, nomes, 15) for t in tamanhos)
    return isinstance(no, ast.Slice) and _constante(no.upper, nomes, 15)


def limites_de_15(fonte: str, nomes: Set[str] = frozenset()) -> set[str]:
    """Quem fixa 15 posições: `Classe.campo`, `funcao` ou `CONSTANTE`, com ` x2` se forem dois. Docstring não conta."""
    achados: Counter[str] = Counter()

    def descer(no: ast.AST, dono: tuple[str, ...]) -> None:
        if isinstance(no, ast.Expr) and isinstance(no.value, ast.Constant):
            return
        if isinstance(no, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            dono = (*dono, no.name)
        elif isinstance(no, ast.Assign):
            dono = (*dono, ast.unparse(no.targets[0]))
        elif isinstance(no, ast.AnnAssign):
            dono = (*dono, ast.unparse(no.target))
        if _fixa_15(no, nomes):
            achados[".".join(dono)] += 1
        for filho in ast.iter_child_nodes(no):
            descer(filho, dono)

    descer(ast.parse(fonte), ())
    return {dono if vezes == 1 else f"{dono} x{vezes}" for dono, vezes in achados.items()}


@pytest.mark.parametrize(
    "fonte",
    [
        'PROTOCOLO = re.compile(r"[0-9]{15}")',
        'PROTOCOLO = re.compile(r"[0-9]{1,15}")',
        "PROTOCOLO = len(p) in {15}",
        "PROTOCOLO: Mapped[str] = mapped_column(sa.String(length=15))",
        "PROTOCOLO: Mapped[str] = mapped_column(VARCHAR(15))",
        "PROTOCOLO = len(p) == 15",
        "PROTOCOLO = not 1 <= len(p) <= 15",
        "PROTOCOLO = len(p) < 16",
        "PROTOCOLO: str = Field(max_length=15)",
        "PROTOCOLO: Mapped[str] = mapped_column(sa.String(15))",
        "PROTOCOLO = p[:15]",
    ],
)
def test_o_inventario_acha_cada_forma_do_limite(fonte) -> None:
    assert limites_de_15(fonte) == {"PROTOCOLO"}
    assert limites_de_15(fonte.replace("15", "18").replace("16", "19")) == set()


def test_o_inventario_segue_a_constante_nomeada() -> None:
    nomes = _constantes_de_15("TAMANHO: Final = 15\nOUTRO = 18\n")
    assert nomes == {"TAMANHO"}
    for uso in ("len(p) == TAMANHO", "len(p) <= leiaute.TAMANHO", "p[:TAMANHO]"):
        assert limites_de_15(f"PROTOCOLO = {uso}", nomes) == {"PROTOCOLO"}
        assert limites_de_15(f"PROTOCOLO = {uso}".replace("TAMANHO", "OUTRO"), nomes) == set()


def test_um_limite_novo_na_mesma_funcao_nao_se_esconde_no_justificado() -> None:
    funcao = "def prova(p, q):\n    return len(p) == 15"
    assert limites_de_15(funcao) == {"prova"}
    assert limites_de_15(f"{funcao} and len(q) == 15") == {"prova x2"}


def test_todo_limite_de_15_posicoes_e_justificado() -> None:
    fontes = {
        arquivo.as_posix(): arquivo.read_text(encoding="utf-8")
        for raiz in ("app", "src/notasbr")
        for arquivo in Path(raiz).rglob("*.py")
    }
    nomes = set().union(*map(_constantes_de_15, fontes.values()))
    achados = {
        f"{arquivo} {dono}"
        for arquivo, fonte in fontes.items()
        for dono in limites_de_15(fonte, nomes)
    }
    declarados = set().union(*JUSTIFICADOS.values())
    assert achados - declarados == set(), "protocolo da NF-e e da NFC-e tem 15 ou 17 posições"
    assert declarados - achados == set(), "justificativa sem uso"


def test_colunas_de_protocolo_da_nota_e_dos_eventos_guardam_17() -> None:
    curtas = {
        f"{tabela.name}.{coluna.name}"
        for tabela in Base.metadata.tables.values()
        for coluna in tabela.columns
        if "protocolo" in coluna.name and (getattr(coluna.type, "length", None) or 99) < 17
    }
    # Só os eventos do CT-e recebido (610110 e 610111), com o `TProt` do CT-e.
    assert curtas == {"eventos_recebido.protocolo_evento"}


def test_contrato_publico_nao_limita_o_protocolo_da_nota() -> None:
    esquemas = json.loads(Path("openapi.json").read_text(encoding="utf-8"))["components"]["schemas"]
    limitados = {
        f"{nome}.{campo}"
        for nome, esquema in esquemas.items()
        for campo, tipo in esquema.get("properties", {}).items()
        if re.search("protocolo|nProt", campo)
        and re.search(r'\{1[56]\}|"maxLength": 1[56]\b', json.dumps(tipo))
    }
    # Três do CT-e (15), a vinculação da NFCom, da NFAg e da NFGás (16) e o protocolo de evento da NF-e, que o XSD do
    # cancelamento dele só aceita com 15.
    assert limitados == {
        "CancelamentoComprovanteIn.protocolo_comprovante",
        "CancelamentoDesacordoIn.protocolo_desacordo",
        "CancelamentoInsucessoIn.protocolo_insucesso",
        "CancelamentoVinculacaoIn.protocolo_vinculacao",
        *(
            f"DadosCancelamento{evento}In.nProtEvento"
            for evento in (
                *("Comprovante", "Conciliacao", "Insucesso", "Prorrogacao", "SegundaProrrogacao"),
            )
        ),
    }


def _tprot(arquivo: Path) -> str | None:
    arvore = etree.parse(str(arquivo), etree.XMLParser(resolve_entities=False, no_network=True))
    tipo = arvore.find(f".//{XS}simpleType[@name='TProt']")
    return None if tipo is None else tipo.find(f".//{XS}pattern").get("value")


def test_tprot_de_cada_pacote_oficial() -> None:
    """Pacote novo que passe a aceitar 17 (ou deixe de aceitar) tem de ser olhado aqui e no código que o usa."""
    das_notas = {
        f"{arquivo.parent.name}/{arquivo.name}": _tprot(arquivo)
        for arquivo in SCHEMAS.glob("nfe-*/tipos*.xsd")
        if _tprot(arquivo)
    }
    so_15 = "[0-9]{15}"
    assert das_notas == {
        "nfe-4.00/tiposBasico_v4.00.xsd": PADRAO_PROTOCOLO,
        "nfe-evento-1.00/tiposBasico_v1.03.xsd": PADRAO_PROTOCOLO,
        "nfe-evento-1.00/tiposBasico_v4.00.xsd": PADRAO_PROTOCOLO,
        "nfe-eventos-rtc-1.00/tiposBasico_v1.03.xsd": PADRAO_PROTOCOLO,
        # Cancelamento por substituição: `nProt` da nota no pedido. 422 quando a nota tem 17.
        "nfe-cancsubst-1.00/tiposBasico_v1.03.xsd": so_15,
        # Eventos do Ambiente Nacional e da prorrogação do ICMS: o `nProt` neles é o do evento a cancelar.
        **{
            f"nfe-{pacote}-1.00/tiposBasico_v1.03.xsd": so_15
            for pacote in ("ator", "econf", "entrega", "insucesso", "prorrogacao")
        },
        # Serviços do Ambiente Nacional, só NF-e: resumo da distribuição, manifestação e EPEC.
        "nfe-distdfe-1.01/tiposDistDFe_v1.01.xsd": so_15,
        "nfe-manifestacao-1.00/tiposBasico_v1.03.xsd": so_15,
        "nfe-epec-1.00/tiposBasico_v1.03.xsd": so_15,
        # EPEC da NFC-e: o motor não valida o retorno por este schema, e a coluna guarda 20.
        "nfe-epec-nfce-0.01/tiposBasico_v3.10.xsd": so_15,
    }
    for pasta in ("cte-4.00", "mdfe-3.00", "bpe-1.00"):
        padroes = {_tprot(arquivo) for arquivo in (SCHEMAS / pasta).glob("tipos*.xsd")} - {None}
        assert padroes == {so_15}, pasta
