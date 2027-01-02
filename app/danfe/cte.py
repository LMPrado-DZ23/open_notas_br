"""DACTE — DACTE (representação impressa do CT-e) a partir do XML autorizado.

Blocos que o DACTE precisa para conferência:

1. Emitente (transportadora): nome, CNPJ, IE, endereço
2. Remetente, destinatário e tomador (podem ser três pessoas diferentes)
3. Carga e documento originário (chaves das NF-e transportadas)
4. Prestação do serviço (valores) e ICMS
5. Chave de acesso + protocolo

Leiaute exato (medidas, posições) é **[A VALIDAR]** contra o Manual de Orientação
do Contribuinte do CT-e. O que existe aqui é o conteúdo completo em layout
legível e estável.

Regra do produto: **todo campo sai do XML**. O que não estiver no XML imprime
vazio e é listado no rodapé.

Tomador do serviço: `toma4` traz os dados do próprio grupo; `toma3` aponta uma das pessoas do CT-e
(`toma` 0 remetente, 1 expedidor, 2 recebedor, 3 destinatário) e o manual manda pegar os campos da
pessoa referenciada. Os dois grupos ficam dentro de `ide`. Quando nenhum dos dois define o tomador,
o quadro fica vazio em vez de deduzir pelo destinatário — deduzir erra em CT-e de
redespacho.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from app.danfe.avisos_do_impresso import registrar_ausentes
from app.danfe.comum import (
    data_hora_completa,
)
from app.danfe.dacte_desenho import gerar_dacte as desenhar_dacte
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import moeda
from app.danfe.mdfe_modais import numero_do_xml
from notasbr.cadastros import formatar_documento
from notasbr.xml_util import local, parse_seguro, texto

if TYPE_CHECKING:
    from app.danfe.ctesimp import DadosDacteSimp


@dataclass(slots=True)
class DadosDacte:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    modal: str = ""
    tipo_cte: str = ""
    tipo_servico: str = ""
    natureza: str = ""
    ambiente: str = ""
    cfop: str = ""
    tipo_emissao: str = ""
    dh_cont: str = ""
    justificativa_contingencia: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    remetente_nome: str = ""
    remetente_documento: str = ""

    destinatario_nome: str = ""
    destinatario_documento: str = ""

    tomador_nome: str = ""
    tomador_documento: str = ""
    indicador_ie_tomador: str = ""

    origem: str = ""
    destino: str = ""
    valor_servico: str = ""
    valor_receber: str = ""
    base_icms: str = ""
    aliquota_icms: str = ""
    valor_icms: str = ""
    cst_icms: str = ""
    reducao_bc_icms: str = ""
    desoneracao_icms: str = ""
    valor_carga: str = ""
    valor_carga_averbacao: str = ""
    produto_predominante: str = ""
    outras_caracteristicas: str = ""
    rntrc: str = ""
    qr_code: str = ""
    valor_total_tributos: str = ""
    valor_total_dfe: str = ""
    informacoes_fisco: str = ""
    observacoes: str = ""
    chaves_nfe: list[str] = field(default_factory=list)
    outros_documentos: list[str] = field(default_factory=list)
    chaves_dce: list[str] = field(default_factory=list)
    documentos_anteriores: list[str] = field(default_factory=list)
    chaves_multimodal: list[str] = field(default_factory=list)
    componentes: list[tuple[str, str]] = field(default_factory=list)
    observacoes_contribuinte: list[str] = field(default_factory=list)
    partilha_icms: list[tuple[str, str]] = field(default_factory=list)
    #: Dados do modal não rodoviário (`infModal/aereo|aquav|ferrov|duto|multimodal`), rótulo e valor.
    modal_detalhes: list[tuple[str, str]] = field(default_factory=list)
    modal_titulo: str = ""
    ibs_cbs: list[tuple[str, str]] = field(default_factory=list)
    #: Os dados de cada pessoa do quadro do DACTE, por grupo (`rem`, `dest`, `exped`, `receb` e `toma`).
    partes: dict[str, dict[str, str]] = field(default_factory=dict)
    suframa: str = ""
    globalizado: bool = False
    inf_globalizado: str = ""
    #: `infQ`: (`tpMed`, `qCarga`, `cUnid`).
    medidas: list[tuple[str, str, str]] = field(default_factory=list)
    #: `infNF`: (série, número).
    notas_em_papel: list[tuple[str, str]] = field(default_factory=list)
    observacoes_fisco: list[str] = field(default_factory=list)
    fluxo_origem: str = ""
    fluxo_passagens: list[str] = field(default_factory=list)
    fluxo_destino: str = ""
    ausentes: list[str] = field(default_factory=list)


MODAIS = {
    "01": "01-Rodoviário",
    "02": "02-Aéreo",
    "03": "03-Aquaviário",
    "04": "04-Ferroviário",
    "05": "05-Dutoviário",
    "06": "06-Multimodal",
}


def _procurar(raiz, *caminhos: str) -> str:
    for caminho in caminhos:
        atual = raiz
        achou = True
        for parte in caminho.split("/"):
            proximo = None
            for filho in atual:
                if local(filho.tag) == parte:
                    proximo = filho
                    break
            if proximo is None:
                achou = False
                break
            atual = proximo
        if achou:
            valor = texto(atual)
            if valor:
                return valor
    return ""


def _documento(valor: str) -> str:
    return formatar_documento(valor)


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})", valor)
    if not achado:
        return valor
    ano, mes, dia, hora, minuto = achado.groups()
    return f"{dia}/{mes}/{ano} {hora}:{minuto}"


def _endereco(raiz, prefixo: str) -> tuple[str, str]:
    partes = []
    for campo in ("xLgr", "nro", "xCpl", "xBairro"):
        valor = _procurar(raiz, f"{prefixo}/{campo}")
        if valor:
            partes.append(valor)
    municipio = _procurar(raiz, f"{prefixo}/xMun")
    uf = _procurar(raiz, f"{prefixo}/UF")
    return ", ".join(partes), f"{municipio}/{uf}" if municipio or uf else ""


TIPOS_CTE = {
    "0": "0-Normal",
    "1": "1-Complemento de Valores",
    "2": "2-Anulação de Valores",
    "3": "3-Substituto",
}
#: `indIEToma`: 1 contribuinte ICMS, 2 contribuinte isento de inscrição, 9 não contribuinte.
INDICADOR_IE_TOMADOR = {
    "1": "1-Contribuinte ICMS",
    "2": "2-Contribuinte isento de inscrição",
    "9": "9-Não contribuinte",
}
#: `infOutros/tpDoc`.
TIPOS_OUTROS = {
    "00": "Declaração",
    "10": "Dutoviário",
    "59": "CF-e SAT",
    "65": "NFC-e",
    "99": "Outros",
}

TIPOS_SERVICO = {
    "0": "0-Normal",
    "1": "1-Subcontratação",
    "2": "2-Redespacho",
    "3": "3-Redespacho Intermediário",
    "4": "4-Serviço Vinculado a Multimodal",
}


def _campo_icms(grupo, *nomes: str) -> str:
    return _procurar(grupo, *nomes) if grupo is not None else ""


#: `ide/toma3/toma` indica quem é o tomador entre as pessoas do próprio CT-e. O manual (Anexo II,
#: cap. 3) manda, nesse caso, "pegar estes campos da pessoa referenciada".
PESSOA_DO_TOMADOR = {"0": "rem", "1": "exped", "2": "receb", "3": "dest"}
#: Grupo do endereço de cada pessoa.
ENDERECO_DA_PESSOA = {
    "rem": "enderReme",
    "exped": "enderExped",
    "receb": "enderReceb",
    "dest": "enderDest",
    "toma4": "enderToma",
}


def _grupo_do_tomador(raiz) -> str:
    """Caminho do grupo que traz os dados do tomador, ou vazio quando o XML não o define.

    `toma4` (tomador que não é nenhuma das pessoas do CT-e) e `toma3` ficam dentro de `ide`, não
    direto em `infCte`. Código de `toma3` desconhecido não é adivinhado.
    """
    if _procurar(raiz, "CTe/infCte/ide/toma4/xNome", "CTe/infCte/ide/toma4/CNPJ"):
        return "CTe/infCte/ide/toma4"
    pessoa = PESSOA_DO_TOMADOR.get(_procurar(raiz, "CTe/infCte/ide/toma3/toma"))
    return f"CTe/infCte/{pessoa}" if pessoa else ""


def _municipio_uf(raiz, sufixo: str) -> str:
    municipio = _procurar(raiz, f"CTe/infCte/ide/xMun{sufixo}")
    uf = _procurar(raiz, f"CTe/infCte/ide/UF{sufixo}")
    return "/".join(filter(None, (municipio, uf)))


def _filhos(raiz, caminho: str):
    """Elementos do último passo de `caminho` (todos os irmãos com esse nome)."""
    *pais, ultimo = caminho.split("/")
    atuais = [raiz]
    for parte in pais:
        atuais = [filho for atual in atuais for filho in atual if local(filho.tag) == parte]
    return [filho for atual in atuais for filho in atual if local(filho.tag) == ultimo]


def _rotulados(grupo, campos: tuple[tuple[str, str, bool], ...]) -> list[tuple[str, str]]:
    """(rótulo, valor) dos `campos` presentes em `grupo`; `True` no terceiro item formata como moeda."""
    linhas = []
    for rotulo, caminho, em_reais in campos:
        valor = _procurar(grupo, caminho)
        if valor:
            if em_reais:
                valor = moeda(valor)
            elif rotulo.startswith(("%", "ALÍQUOTA")):
                valor = numero_do_xml(valor)
            linhas.append((rotulo, valor))
    return linhas


def campos_partilha_icms(imp) -> list[tuple[str, str]]:
    """`ICMSUFFim`: partilha com a UF de término, do CT-e 57 e do CT-e OS."""
    partilha = next(iter(_filhos(imp, "ICMSUFFim")), None)
    if partilha is None:
        return []
    return _rotulados(
        partilha,
        (
            ("BASE NA UF DE TÉRMINO", "vBCUFFim", True),
            ("% FCP UF TÉRMINO", "pFCPUFFim", False),
            ("ALÍQUOTA INTERNA UF TÉRMINO", "pICMSUFFim", False),
            ("ALÍQUOTA INTERESTADUAL", "pICMSInter", False),
            ("VALOR DO FCP", "vFCPUFFim", True),
            ("ICMS PARA A UF DE TÉRMINO", "vICMSUFFim", True),
            ("ICMS PARA A UF DE INÍCIO", "vICMSUFIni", True),
        ),
    )


def campos_ibs_cbs(imp) -> list[tuple[str, str]]:
    """Quadro "IBS E CBS" do `imp/IBSCBS` (`TTribCTe`), igual no DACTE e no DACTE OS; vazio sem o grupo."""
    grupo = next(iter(_filhos(imp, "IBSCBS")), None)
    if grupo is None:
        return []
    return _rotulados(
        grupo,
        (
            ("CST IBS/CBS", "CST", False),
            ("CLASSIFICAÇÃO TRIBUTÁRIA", "cClassTrib", False),
            ("BASE DE CÁLCULO", "gIBSCBS/vBC", True),
            ("ALÍQUOTA IBS UF", "gIBSCBS/gIBSUF/pIBSUF", False),
            ("VALOR IBS UF", "gIBSCBS/gIBSUF/vIBSUF", True),
            ("ALÍQUOTA IBS MUNICÍPIO", "gIBSCBS/gIBSMun/pIBSMun", False),
            ("VALOR IBS MUNICÍPIO", "gIBSCBS/gIBSMun/vIBSMun", True),
            ("VALOR DO IBS", "gIBSCBS/vIBS", True),
            ("ALÍQUOTA CBS", "gIBSCBS/gCBS/pCBS", False),
            ("VALOR DA CBS", "gIBSCBS/gCBS/vCBS", True),
            ("ALÍQUOTA IBS SIMPLES NACIONAL", "gTribSN/gIBSSN/pIBSSN", False),
            ("VALOR IBS SIMPLES NACIONAL", "gTribSN/gIBSSN/vIBSSN", True),
            ("ALÍQUOTA CBS SIMPLES NACIONAL", "gTribSN/gCBSSN/pCBSSN", False),
            ("VALOR CBS SIMPLES NACIONAL", "gTribSN/gCBSSN/vCBSSN", True),
            ("ESTORNO DE CRÉDITO DO IBS", "gEstornoCred/vIBSEstCred", True),
            ("ESTORNO DE CRÉDITO DA CBS", "gEstornoCred/vCBSEstCred", True),
        ),
    )


TITULOS_DO_MODAL = {
    "aereo": "INFORMAÇÕES ESPECÍFICAS DO MODAL AÉREO",
    "aquav": "INFORMAÇÕES ESPECÍFICAS DO MODAL AQUAVIÁRIO",
    "ferrov": "INFORMAÇÕES ESPECÍFICAS DO MODAL FERROVIÁRIO",
    "duto": "INFORMAÇÕES ESPECÍFICAS DO MODAL DUTOVIÁRIO",
    "multimodal": "INFORMAÇÕES ESPECÍFICAS DO MODAL MULTIMODAL",
}
CLASSES_TARIFA = {"M": "M-Tarifa Mínima", "G": "G-Tarifa Geral", "E": "E-Tarifa Específica"}
TIPOS_TRAFEGO = {"0": "0-Próprio", "1": "1-Mútuo", "2": "2-Rodoferroviário", "3": "3-Rodoviário"}
DIRECOES = {"N": "N-Norte", "S": "S-Sul", "L": "L-Leste", "O": "O-Oeste"}
RESPONSAVEL_FATURAMENTO = {"1": "1-Ferrovia de origem", "2": "2-Ferrovia de destino"}


def _data_curta(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", valor)
    return f"{achado.group(3)}/{achado.group(2)}/{achado.group(1)}" if achado else valor


def _extrair_modal(inf, dados: DadosDacte | DadosDacteSimp) -> None:
    """Campos do grupo do modal não rodoviário, na ordem do leiaute (Anexo I, itens 3.2 a 3.6)."""
    inf_modal = next(iter((*_filhos(inf, "infCTeNorm/infModal"), *_filhos(inf, "infModal"))), None)
    if inf_modal is None:
        return
    grupo = next((filho for filho in inf_modal if local(filho.tag) in TITULOS_DO_MODAL), None)
    if grupo is None:
        return
    nome = local(grupo.tag)
    dados.modal_titulo = TITULOS_DO_MODAL[nome]

    def campo(rotulo: str, valor: str) -> None:
        if valor:
            dados.modal_detalhes.append((rotulo, valor))

    if nome == "aereo":
        campo("Nº OPERACIONAL DO CONHECIMENTO AÉREO", _procurar(grupo, "nOCA"))
        classe = _procurar(grupo, "tarifa/CL")
        campo("CLASSE DA TARIFA", CLASSES_TARIFA.get(classe, classe))
        campo("CÓDIGO DA TARIFA", _procurar(grupo, "tarifa/cTar"))
        campo("VALOR DA TARIFA", moeda(_procurar(grupo, "tarifa/vTar")))
        campo("NÚMERO DA MINUTA", _procurar(grupo, "nMinu"))
        retira = _procurar(inf, "ide/retira")
        campo("RETIRA", {"0": "SIM [X] NÃO [ ]", "1": "SIM [ ] NÃO [X]"}.get(retira, retira))
        campo("DADOS RELATIVOS À RETIRADA DA CARGA", _procurar(inf, "ide/xDetRetira"))
        campo("CARACTERÍSTICA ADICIONAL DO SERVIÇO", _procurar(inf, "compl/xCaracSer"))
        campo("DATA PREVISTA DA ENTREGA", _data_curta(_procurar(grupo, "dPrevAereo")))
        campo("DIMENSÃO", _procurar(grupo, "natCarga/xDime"))
        campo(
            "INFORMAÇÕES DE MANUSEIO",
            ", ".join((e.text or "").strip() for e in _filhos(grupo, "natCarga/cInfManu")),
        )
        campo(
            "ARTIGOS PERIGOSOS",
            "; ".join(
                f"ONU {_procurar(p, 'nONU')} volumes {_procurar(p, 'qTotEmb')} "
                f"qtd {numero_do_xml(_procurar(p, 'infTotAP/qTotProd'))} un {_procurar(p, 'infTotAP/uniAP')}"
                for p in _filhos(grupo, "peri")
            ),
        )
    elif nome == "aquav":
        campo("NAVIO", _procurar(grupo, "xNavio"))
        campo("IRIN", _procurar(grupo, "irin"))
        direcao = _procurar(grupo, "direc")
        campo("DIREÇÃO", DIRECOES.get(direcao, direcao))
        campo("VIAGEM", _procurar(grupo, "nViag"))
        campo("BALSAS", ", ".join(_procurar(e, "xBalsa") for e in _filhos(grupo, "balsa")))
        campo("VALOR DA PRESTAÇÃO (BC DO AFRMM)", moeda(_procurar(grupo, "vPrest")))
        campo("AFRMM", moeda(_procurar(grupo, "vAFRMM")))
        tipo = _procurar(grupo, "tpNav")
        campo("TIPO DE NAVEGAÇÃO", {"0": "0-Interior", "1": "1-Cabotagem"}.get(tipo, tipo))
        campo(
            "CONTAINERS",
            "; ".join(
                _procurar(c, "nCont")
                + (
                    " lacres " + ", ".join(_procurar(e, "nLacre") for e in _filhos(c, "lacre"))
                    if _filhos(c, "lacre")
                    else ""
                )
                for c in _filhos(grupo, "detCont")
            ),
        )
    elif nome == "ferrov":
        trafego = _procurar(grupo, "tpTraf")
        campo("TIPO DE TRÁFEGO", TIPOS_TRAFEGO.get(trafego, trafego))
        campo("FLUXO FERROVIÁRIO", _procurar(grupo, "fluxo"))
        resp = _procurar(grupo, "trafMut/respFat")
        campo("RESPONSÁVEL PELO FATURAMENTO", RESPONSAVEL_FATURAMENTO.get(resp, resp))
        emi = _procurar(grupo, "trafMut/ferrEmi")
        campo("FERROVIA EMITENTE", RESPONSAVEL_FATURAMENTO.get(emi, emi))
        campo("VALOR DO FRETE (TRÁFEGO MÚTUO)", moeda(_procurar(grupo, "trafMut/vFrete")))
        campo("CT-e DA FERROVIA DE ORIGEM", _procurar(grupo, "trafMut/chCTeFerroOrigem"))
        campo(
            "FERROVIAS ENVOLVIDAS",
            "; ".join(
                " ".join(
                    f"{rotulo}{valor}"
                    for rotulo, caminho in (
                        ("", "xNome"),
                        ("CNPJ ", "CNPJ"),
                        ("IE ", "IE"),
                        ("CÓD. INTERNO ", "cInt"),
                    )
                    if (valor := _procurar(e, caminho))
                )
                for e in _filhos(grupo, "trafMut/ferroEnv")
            ),
        )
    elif nome == "duto":
        campo("VALOR DA TARIFA", numero_do_xml(_procurar(grupo, "vTar")))
        campo("INÍCIO DA PRESTAÇÃO", _data_curta(_procurar(grupo, "dIni")))
        campo("FIM DA PRESTAÇÃO", _data_curta(_procurar(grupo, "dFim")))
        campo("REFERÊNCIA DO PAGAMENTO", _data_curta(_procurar(grupo, "dRefPgto")))
        campo("CLASSIFICAÇÃO DO DUTO", _procurar(grupo, "classDuto"))
        campo("TIPO DE CONTRATAÇÃO", _procurar(grupo, "tpContratacao"))
        campo("PONTO DE ENTRADA", _procurar(grupo, "codPontoEntrada"))
        campo("PONTO DE SAÍDA", _procurar(grupo, "codPontoSaida"))
        campo("CONTRATO", _procurar(grupo, "nContrato"))
    else:
        campo("CERTIFICADO DO OPERADOR DE TRANSPORTE MULTIMODAL (COTM)", _procurar(grupo, "COTM"))
        negociavel = _procurar(grupo, "indNegociavel")
        campo(
            "NEGOCIÁVEL", {"0": "0-Não negociável", "1": "1-Negociável"}.get(negociavel, negociavel)
        )
        campo("SEGURADORA", _procurar(grupo, "seg/infSeg/xSeg"))
        campo("CNPJ DA SEGURADORA", _procurar(grupo, "seg/infSeg/CNPJ"))
        campo("APÓLICE", _procurar(grupo, "seg/nApol"))
        campo("AVERBAÇÃO", _procurar(grupo, "seg/nAver"))


def _pessoa(raiz, caminho: str) -> dict[str, str]:
    """Os campos do quadro de uma pessoa do CT-e; `caminho` é o grupo dela."""
    nome_do_grupo = caminho.rsplit("/", 1)[-1]
    endereco = f"{caminho}/{ENDERECO_DA_PESSOA[nome_do_grupo]}"
    return {
        "nome": _procurar(raiz, f"{caminho}/xNome"),
        "documento": _documento(_procurar(raiz, f"{caminho}/CNPJ", f"{caminho}/CPF")),
        "ie": _procurar(raiz, f"{caminho}/IE"),
        "fone": _procurar(raiz, f"{caminho}/fone"),
        "endereco": _endereco(raiz, endereco)[0],
        "municipio": _procurar(raiz, f"{endereco}/xMun"),
        "uf": _procurar(raiz, f"{endereco}/UF"),
        "cep": formatar_cep(_procurar(raiz, f"{endereco}/CEP")),
        "pais": _procurar(raiz, f"{endereco}/xPais"),
    }


def _extrair_quadros_do_modelo(raiz, dados: DadosDacte, tomador: str) -> None:
    """Campos que só o modelo do Anexo II pede: pessoas, SUFRAMA, globalizado, carga, documentos, fluxo."""
    dados.partes = {p: _pessoa(raiz, f"CTe/infCte/{p}") for p in ("rem", "dest", "exped", "receb")}
    if tomador:
        dados.partes["toma"] = _pessoa(raiz, tomador)
    dados.suframa = _procurar(raiz, "CTe/infCte/dest/ISUF")
    dados.globalizado = _procurar(raiz, "CTe/infCte/ide/indGlobalizado") == "1"
    dados.inf_globalizado = _procurar(raiz, "CTe/infCte/infCTeNorm/infGlobalizado/xObs")
    dados.medidas = [
        (_procurar(q, "tpMed"), _procurar(q, "qCarga"), _procurar(q, "cUnid"))
        for q in _filhos(raiz, "CTe/infCte/infCTeNorm/infCarga/infQ")
    ]
    dados.notas_em_papel = [
        (_procurar(n, "serie"), _procurar(n, "nDoc"))
        for n in _filhos(raiz, "CTe/infCte/infCTeNorm/infDoc/infNF")
    ]
    dados.observacoes_fisco = [
        _procurar(o, "xTexto") for o in _filhos(raiz, "CTe/infCte/compl/ObsFisco")
    ]
    dados.fluxo_origem = _procurar(raiz, "CTe/infCte/compl/fluxo/xOrig")
    dados.fluxo_destino = _procurar(raiz, "CTe/infCte/compl/fluxo/xDest")
    dados.fluxo_passagens = [
        _procurar(p, "xPass") for p in _filhos(raiz, "CTe/infCte/compl/fluxo/pass")
    ]


def _extrair_complementos(raiz, dados: DadosDacte) -> None:
    """Campos do leiaute 4.00 e da reforma além do quadro básico: tomador, carga, documentos, partilha, IBS/CBS."""
    indicador = _procurar(raiz, "CTe/infCte/ide/indIEToma")
    dados.indicador_ie_tomador = INDICADOR_IE_TOMADOR.get(indicador, indicador)
    dados.valor_carga_averbacao = moeda(
        _procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/vCargaAverb")
    )
    dados.outras_caracteristicas = _procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/xOutCat")
    dados.rntrc = _procurar(raiz, "CTe/infCte/infCTeNorm/infModal/rodo/RNTRC")
    for inf in _filhos(raiz, "CTe/infCte"):
        _extrair_modal(inf, dados)
    for outro in _filhos(raiz, "CTe/infCte/infCTeNorm/infDoc/infOutros"):
        tipo = _procurar(outro, "tpDoc")
        partes = [
            TIPOS_OUTROS.get(tipo, tipo),
            _procurar(outro, "descOutros"),
            _procurar(outro, "nDoc"),
            moeda(_procurar(outro, "vDocFisc")),
        ]
        dados.outros_documentos.append(" ".join(filter(None, partes)))
    dados.chaves_dce = [
        _procurar(e, "chave") for e in _filhos(raiz, "CTe/infCte/infCTeNorm/infDoc/infDCe")
    ]
    for emissor in _filhos(raiz, "CTe/infCte/infCTeNorm/docAnt/emiDocAnt"):
        nome = _procurar(emissor, "xNome")
        for ident in _filhos(emissor, "idDocAnt"):
            for eletronico in _filhos(ident, "idDocAntEle"):
                dados.documentos_anteriores.append(f"{nome}: {_procurar(eletronico, 'chCTe')}")
            for papel in _filhos(ident, "idDocAntPap"):
                dados.documentos_anteriores.append(
                    f"{nome}: {_procurar(papel, 'tpDoc')} série {_procurar(papel, 'serie')} "
                    f"nº {_procurar(papel, 'nDoc')}"
                )
    dados.chaves_multimodal = [
        _procurar(e, "chCTeMultimodal")
        for e in _filhos(raiz, "CTe/infCte/infCTeNorm/infServVinc/infCTeMultimodal")
    ]
    imp = next(iter(_filhos(raiz, "CTe/infCte/imp")), None)
    if imp is None:
        return
    icms = next((g for e in imp if local(e.tag) == "ICMS" for g in e), None)
    deson = _campo_icms(icms, "vICMSDeson")
    if deson:
        dados.desoneracao_icms = f"{moeda(deson)} (cBenef {_campo_icms(icms, 'cBenef')})"
    dados.valor_total_tributos = moeda(_procurar(imp, "vTotTrib"))
    dados.valor_total_dfe = moeda(_procurar(imp, "vTotDFe"))
    dados.informacoes_fisco = _procurar(imp, "infAdFisco")
    dados.partilha_icms = campos_partilha_icms(imp)
    dados.ibs_cbs = campos_ibs_cbs(imp)


def extrair_dacte(xml: bytes | str) -> DadosDacte:
    """Extrai os campos do DACTE do XML autorizado do CT-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infCte":
            identificador = elemento.get("Id") or ""
            chave = identificador[3:] if identificador.startswith("CTe") else identificador
            break

    emitente_endereco, emitente_municipio_uf = _endereco(raiz, "CTe/infCte/emit/enderEmit")

    modal = _procurar(raiz, "CTe/infCte/ide/modal")
    tomador = _grupo_do_tomador(raiz)
    # O grupo do ICMS varia com a tributação (ICMS00, ICMS20, ICMS45, ICMS60, ICMS90,
    # ICMSOutraUF, ICMSSN); o capítulo 3 do Anexo II mapeia CST, base, alíquota, valor e % de
    # redução para as variantes de cada um.
    icms = next((g for e in raiz.iter() if local(e.tag) == "ICMS" for g in e), None)
    dados_dacte = DadosDacte(
        chave=chave,
        protocolo=_procurar(raiz, "protCTe/infProt/nProt"),
        status=_procurar(raiz, "protCTe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protCTe/infProt/dhRecbto")),
        numero=_procurar(raiz, "CTe/infCte/ide/nCT"),
        serie=_procurar(raiz, "CTe/infCte/ide/serie"),
        modelo=_procurar(raiz, "CTe/infCte/ide/mod"),
        emissao=_data(_procurar(raiz, "CTe/infCte/ide/dhEmi")),
        modal=MODAIS.get(modal, modal),
        tipo_cte=TIPOS_CTE.get(
            _procurar(raiz, "CTe/infCte/ide/tpCTe"), _procurar(raiz, "CTe/infCte/ide/tpCTe")
        ),
        tipo_servico=TIPOS_SERVICO.get(
            _procurar(raiz, "CTe/infCte/ide/tpServ"), _procurar(raiz, "CTe/infCte/ide/tpServ")
        ),
        natureza=_procurar(raiz, "CTe/infCte/ide/natOp"),
        ambiente=_procurar(raiz, "CTe/infCte/ide/tpAmb"),
        cfop=_procurar(raiz, "CTe/infCte/ide/CFOP"),
        tipo_emissao=_procurar(raiz, "CTe/infCte/ide/tpEmis"),
        dh_cont=_procurar(raiz, "CTe/infCte/ide/dhCont"),
        justificativa_contingencia=_procurar(raiz, "CTe/infCte/ide/xJust"),
        emitente_nome=_procurar(raiz, "CTe/infCte/emit/xNome"),
        emitente_documento=_documento(
            _procurar(raiz, "CTe/infCte/emit/CNPJ") or _procurar(raiz, "CTe/infCte/emit/CPF")
        ),
        emitente_ie=_procurar(raiz, "CTe/infCte/emit/IE"),
        emitente_endereco=emitente_endereco,
        emitente_municipio_uf=emitente_municipio_uf,
        emitente_cep=formatar_cep(_procurar(raiz, "CTe/infCte/emit/enderEmit/CEP")),
        emitente_telefone=_procurar(raiz, "CTe/infCte/emit/enderEmit/fone"),
        remetente_nome=_procurar(raiz, "CTe/infCte/rem/xNome"),
        remetente_documento=_documento(
            _procurar(raiz, "CTe/infCte/rem/CNPJ") or _procurar(raiz, "CTe/infCte/rem/CPF")
        ),
        destinatario_nome=_procurar(raiz, "CTe/infCte/dest/xNome"),
        destinatario_documento=_documento(
            _procurar(raiz, "CTe/infCte/dest/CNPJ") or _procurar(raiz, "CTe/infCte/dest/CPF")
        ),
        tomador_nome=_procurar(raiz, f"{tomador}/xNome") if tomador else "",
        tomador_documento=_documento(
            _procurar(raiz, f"{tomador}/CNPJ", f"{tomador}/CPF") if tomador else ""
        ),
        origem=_municipio_uf(raiz, "Ini"),
        destino=_municipio_uf(raiz, "Fim"),
        valor_servico=moeda(_procurar(raiz, "CTe/infCte/vPrest/vTPrest")),
        valor_receber=moeda(_procurar(raiz, "CTe/infCte/vPrest/vRec")),
        cst_icms=_campo_icms(icms, "CST"),
        base_icms=moeda(_campo_icms(icms, "vBC", "vBCSTRet", "vBCOutraUF")),
        aliquota_icms=_campo_icms(icms, "pICMS", "pICMSSTRet", "pICMSOutraUF"),
        valor_icms=moeda(_campo_icms(icms, "vICMS", "vICMSSTRet", "vICMSOutraUF")),
        reducao_bc_icms=_campo_icms(icms, "pRedBC", "pRedBCOutraUF"),
        qr_code=_procurar(raiz, "CTe/infCTeSupl/qrCodCTe", "infCTeSupl/qrCodCTe"),
        observacoes=_procurar(raiz, "CTe/infCte/compl/xObs"),
        valor_carga=moeda(_procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/vCarga")),
        produto_predominante=_procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/proPred"),
    )

    _extrair_complementos(raiz, dados_dacte)
    _extrair_quadros_do_modelo(raiz, dados_dacte, tomador)

    # Componentes do valor (frete peso, pedágio, etc.)
    for elemento in raiz.iter():
        if local(elemento.tag) != "Comp":
            continue
        nome = _procurar(elemento, "xNome")
        valor = moeda(_procurar(elemento, "vComp"))
        if nome:
            dados_dacte.componentes.append((nome, valor))

    for observacao in _filhos(raiz, "CTe/infCte/compl/ObsCont"):
        dados_dacte.observacoes_contribuinte.append(_procurar(observacao, "xTexto"))

    # Chaves das NF-e transportadas
    for elemento in raiz.iter():
        if local(elemento.tag) != "infNFe":
            continue
        chave_nfe = _procurar(elemento, "chave")
        if chave_nfe:
            dados_dacte.chaves_nfe.append(chave_nfe)

    obrigatorios = {
        "chave": dados_dacte.chave,
        "numero": dados_dacte.numero,
        "emitente_nome": dados_dacte.emitente_nome,
        "destinatario_nome": dados_dacte.destinatario_nome,
        "valor_servico": dados_dacte.valor_servico,
        "protocolo": dados_dacte.protocolo,
        "qr_code": dados_dacte.qr_code,
    }
    dados_dacte.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return dados_dacte


def gerar_dacte(dados: DadosDacte) -> bytes:
    """Gera o DACTE em PDF no modelo do Anexo II (A4 retrato)."""
    registrar_ausentes(dados.ausentes)
    return desenhar_dacte(dados)
