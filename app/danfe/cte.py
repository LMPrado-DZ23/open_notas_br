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
imprimimos "não informado" em vez de deduzir pelo destinatário — deduzir erra em CT-e de
redespacho.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from reportlab.graphics.barcode import code128
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.comum import (
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    data_hora_completa,
    desenhar_avisos,
    linhas_contingencia,
    protocolo_com_data,
    qr_para_imagem,
    titulo_contingencia_cte,
)
from app.danfe.pagina import ESCURO, ROTULO, Folhas, duas_passadas
from notasbr.xml_util import local, parse_seguro, texto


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
    remetente_endereco: str = ""
    remetente_municipio_uf: str = ""

    destinatario_nome: str = ""
    destinatario_documento: str = ""
    destinatario_endereco: str = ""
    destinatario_municipio_uf: str = ""

    expedidor_nome: str = ""
    expedidor_documento: str = ""
    expedidor_endereco: str = ""

    recebedor_nome: str = ""
    recebedor_documento: str = ""
    recebedor_endereco: str = ""

    tomador_nome: str = ""
    tomador_documento: str = ""
    tomador_ie: str = ""
    tomador_endereco: str = ""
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
    quantidades: list[str] = field(default_factory=list)
    componentes: list[tuple[str, str]] = field(default_factory=list)
    observacoes_contribuinte: list[str] = field(default_factory=list)
    partilha_icms: list[tuple[str, str]] = field(default_factory=list)
    #: Dados do modal não rodoviário (`infModal/aereo|aquav|ferrov|duto|multimodal`), rótulo e valor.
    modal_detalhes: list[tuple[str, str]] = field(default_factory=list)
    modal_titulo: str = ""
    ibs_cbs: list[tuple[str, str]] = field(default_factory=list)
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


def _moeda(valor: str) -> str:
    if not valor:
        return ""
    try:
        return f"{Decimal(valor):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (InvalidOperation, ValueError):
        return valor


def _documento(valor: str) -> str:
    digitos = re.sub(r"\D", "", valor)
    if len(digitos) == 14:
        return f"{digitos[:2]}.{digitos[2:5]}.{digitos[5:8]}/{digitos[8:12]}-{digitos[12:]}"
    if len(digitos) == 11:
        return f"{digitos[:3]}.{digitos[3:6]}.{digitos[6:9]}-{digitos[9:]}"
    return valor


def _data(valor: str) -> str:
    achado = re.match(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})", valor)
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

#: `infQ/cUnid` (documentação do XSD: "00-M3;01-KG;02-TON;03-UNIDADE;04-LITROS;05-MMBTU").
UNIDADES_CARGA = {
    "00": "M3",
    "01": "KG",
    "02": "TON",
    "03": "UNIDADE",
    "04": "LITROS",
    "05": "MMBTU",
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
    for rotulo, caminho, moeda in campos:
        valor = _procurar(grupo, caminho)
        if valor:
            linhas.append((rotulo, _moeda(valor) if moeda else valor))
    return linhas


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
    "aereo": "DADOS DO MODAL AÉREO",
    "aquav": "DADOS DO MODAL AQUAVIÁRIO",
    "ferrov": "DADOS DO MODAL FERROVIÁRIO",
    "duto": "DADOS DO MODAL DUTOVIÁRIO",
    "multimodal": "DADOS DO MULTIMODAL",
}
CLASSES_TARIFA = {"M": "M-Tarifa Mínima", "G": "G-Tarifa Geral", "E": "E-Tarifa Específica"}
TIPOS_TRAFEGO = {"0": "0-Próprio", "1": "1-Mútuo", "2": "2-Rodoferroviário", "3": "3-Rodoviário"}
DIRECOES = {"N": "N-Norte", "S": "S-Sul", "L": "L-Leste", "O": "O-Oeste"}
RESPONSAVEL_FATURAMENTO = {"1": "1-Ferrovia de origem", "2": "2-Ferrovia de destino"}


def _data_curta(valor: str) -> str:
    achado = re.match(r"(\d{4})-(\d{2})-(\d{2})", valor)
    return f"{achado.group(3)}/{achado.group(2)}/{achado.group(1)}" if achado else valor


def _extrair_modal(raiz, dados: DadosDacte) -> None:
    """Campos do grupo do modal não rodoviário, na ordem do leiaute (Anexo I, itens 3.2 a 3.6)."""
    inf_modal = next(iter(_filhos(raiz, "CTe/infCte/infCTeNorm/infModal")), None)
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
        campo("MINUTA", _procurar(grupo, "nMinu"))
        campo("Nº OPERACIONAL DO CONHECIMENTO AÉREO", _procurar(grupo, "nOCA"))
        campo("DATA PREVISTA DA ENTREGA", _data_curta(_procurar(grupo, "dPrevAereo")))
        campo("DIMENSÃO", _procurar(grupo, "natCarga/xDime"))
        campo(
            "INFORMAÇÕES DE MANUSEIO",
            ", ".join((e.text or "").strip() for e in _filhos(grupo, "natCarga/cInfManu")),
        )
        classe = _procurar(grupo, "tarifa/CL")
        campo("CLASSE DA TARIFA", CLASSES_TARIFA.get(classe, classe))
        campo("CÓDIGO DA TARIFA", _procurar(grupo, "tarifa/cTar"))
        campo("VALOR DA TARIFA", _moeda(_procurar(grupo, "tarifa/vTar")))
        campo(
            "ARTIGOS PERIGOSOS",
            "; ".join(
                f"ONU {_procurar(p, 'nONU')} volumes {_procurar(p, 'qTotEmb')} "
                f"qtd {_procurar(p, 'infTotAP/qTotProd')} un {_procurar(p, 'infTotAP/uniAP')}"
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
        campo("VALOR DA PRESTAÇÃO (BC DO AFRMM)", _moeda(_procurar(grupo, "vPrest")))
        campo("AFRMM", _moeda(_procurar(grupo, "vAFRMM")))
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
        campo("VALOR DO FRETE (TRÁFEGO MÚTUO)", _moeda(_procurar(grupo, "trafMut/vFrete")))
        campo("CT-e DA FERROVIA DE ORIGEM", _procurar(grupo, "trafMut/chCTeFerroOrigem"))
        campo(
            "FERROVIAS ENVOLVIDAS",
            "; ".join(
                f"{_procurar(e, 'xNome')} CNPJ {_procurar(e, 'CNPJ')}"
                for e in _filhos(grupo, "trafMut/ferroEnv")
            ),
        )
    elif nome == "duto":
        campo("VALOR DA TARIFA", _moeda(_procurar(grupo, "vTar")))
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


def _extrair_complementos(raiz, dados: DadosDacte, tomador: str) -> None:
    """Campos do leiaute 4.00 e da reforma além do quadro básico: tomador, carga, documentos, partilha, IBS/CBS."""
    if tomador:
        pessoa = tomador.rsplit("/", 1)[-1]
        dados.tomador_ie = _procurar(raiz, f"{tomador}/IE")
        dados.tomador_endereco = " ".join(
            filter(None, _endereco(raiz, f"{tomador}/{ENDERECO_DA_PESSOA[pessoa]}"))
        )
    indicador = _procurar(raiz, "CTe/infCte/ide/indIEToma")
    dados.indicador_ie_tomador = INDICADOR_IE_TOMADOR.get(indicador, indicador)
    dados.valor_carga_averbacao = _moeda(
        _procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/vCargaAverb")
    )
    dados.outras_caracteristicas = _procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/xOutCat")
    dados.rntrc = _procurar(raiz, "CTe/infCte/infCTeNorm/infModal/rodo/RNTRC")
    _extrair_modal(raiz, dados)
    for quantidade in _filhos(raiz, "CTe/infCte/infCTeNorm/infCarga/infQ"):
        unidade = _procurar(quantidade, "cUnid")
        dados.quantidades.append(
            f"{_procurar(quantidade, 'tpMed')}: {_procurar(quantidade, 'qCarga')} "
            f"{UNIDADES_CARGA.get(unidade, unidade)}"
        )
    for outro in _filhos(raiz, "CTe/infCte/infCTeNorm/infDoc/infOutros"):
        tipo = _procurar(outro, "tpDoc")
        partes = [
            TIPOS_OUTROS.get(tipo, tipo),
            _procurar(outro, "descOutros"),
            _procurar(outro, "nDoc"),
            _moeda(_procurar(outro, "vDocFisc")),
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
        dados.desoneracao_icms = f"{_moeda(deson)} (cBenef {_campo_icms(icms, 'cBenef')})"
    dados.valor_total_tributos = _moeda(_procurar(imp, "vTotTrib"))
    dados.valor_total_dfe = _moeda(_procurar(imp, "vTotDFe"))
    dados.informacoes_fisco = _procurar(imp, "infAdFisco")
    partilha = next(iter(_filhos(imp, "ICMSUFFim")), None)
    if partilha is not None:
        dados.partilha_icms = _rotulados(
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
    remetente_endereco, remetente_municipio_uf = _endereco(raiz, "CTe/infCte/rem/enderReme")
    destinatario_endereco, destinatario_municipio_uf = _endereco(raiz, "CTe/infCte/dest/enderDest")

    modal = _procurar(raiz, "CTe/infCte/ide/modal")
    tomador = _grupo_do_tomador(raiz)
    # O grupo do ICMS varia com a tributação (ICMS00, ICMS20, ICMS45, ICMS60, ICMS90,
    # ICMSOutraUF, ICMSSN); o capítulo 3 do Anexo II mapeia CST, base, alíquota, valor e % de
    # redução para as variantes de cada um.
    icms = next((g for e in raiz.iter() if local(e.tag) == "ICMS" for g in e), None)
    expedidor_endereco, _ = _endereco(raiz, "CTe/infCte/exped/enderExped")
    recebedor_endereco, _ = _endereco(raiz, "CTe/infCte/receb/enderReceb")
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
        emitente_cep=_procurar(raiz, "CTe/infCte/emit/enderEmit/CEP"),
        emitente_telefone=_procurar(raiz, "CTe/infCte/emit/enderEmit/fone"),
        remetente_nome=_procurar(raiz, "CTe/infCte/rem/xNome"),
        remetente_documento=_documento(
            _procurar(raiz, "CTe/infCte/rem/CNPJ") or _procurar(raiz, "CTe/infCte/rem/CPF")
        ),
        remetente_endereco=remetente_endereco,
        remetente_municipio_uf=remetente_municipio_uf,
        destinatario_nome=_procurar(raiz, "CTe/infCte/dest/xNome"),
        destinatario_documento=_documento(
            _procurar(raiz, "CTe/infCte/dest/CNPJ") or _procurar(raiz, "CTe/infCte/dest/CPF")
        ),
        destinatario_endereco=destinatario_endereco,
        destinatario_municipio_uf=destinatario_municipio_uf,
        expedidor_nome=_procurar(raiz, "CTe/infCte/exped/xNome"),
        expedidor_documento=_documento(
            _procurar(raiz, "CTe/infCte/exped/CNPJ") or _procurar(raiz, "CTe/infCte/exped/CPF")
        ),
        expedidor_endereco=expedidor_endereco,
        recebedor_nome=_procurar(raiz, "CTe/infCte/receb/xNome"),
        recebedor_documento=_documento(
            _procurar(raiz, "CTe/infCte/receb/CNPJ") or _procurar(raiz, "CTe/infCte/receb/CPF")
        ),
        recebedor_endereco=recebedor_endereco,
        tomador_nome=_procurar(raiz, f"{tomador}/xNome") if tomador else "",
        tomador_documento=_documento(
            _procurar(raiz, f"{tomador}/CNPJ", f"{tomador}/CPF") if tomador else ""
        ),
        origem=_municipio_uf(raiz, "Ini"),
        destino=_municipio_uf(raiz, "Fim"),
        valor_servico=_moeda(_procurar(raiz, "CTe/infCte/vPrest/vTPrest")),
        valor_receber=_moeda(_procurar(raiz, "CTe/infCte/vPrest/vRec")),
        cst_icms=_campo_icms(icms, "CST"),
        base_icms=_moeda(_campo_icms(icms, "vBC", "vBCSTRet", "vBCOutraUF")),
        aliquota_icms=_campo_icms(icms, "pICMS", "pICMSSTRet", "pICMSOutraUF"),
        valor_icms=_moeda(_campo_icms(icms, "vICMS", "vICMSSTRet", "vICMSOutraUF")),
        reducao_bc_icms=_campo_icms(icms, "pRedBC", "pRedBCOutraUF"),
        qr_code=_procurar(raiz, "CTe/infCTeSupl/qrCodCTe", "infCTeSupl/qrCodCTe"),
        observacoes=_procurar(raiz, "CTe/infCte/compl/xObs"),
        valor_carga=_moeda(_procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/vCarga")),
        produto_predominante=_procurar(raiz, "CTe/infCte/infCTeNorm/infCarga/proPred"),
    )

    _extrair_complementos(raiz, dados_dacte, tomador)

    # Componentes do valor (frete peso, pedágio, etc.)
    for elemento in raiz.iter():
        if local(elemento.tag) != "Comp":
            continue
        nome = _procurar(elemento, "xNome")
        valor = _moeda(_procurar(elemento, "vComp"))
        if nome:
            dados_dacte.componentes.append((nome, valor))

    for observacao in _filhos(raiz, "CTe/infCte/compl/ObsCont"):
        dados_dacte.observacoes_contribuinte.append(
            f"{observacao.get('xCampo') or ''}: {_procurar(observacao, 'xTexto')}"
        )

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
    }
    dados_dacte.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return dados_dacte


def _cabecalho(f: Folhas, dados: DadosDacte) -> float:
    """Cabeçalho repetido em cada folha (Anexo II, item 2.12)."""
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DACTE")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(
        margem,
        y - 4 * mm,
        "Documento Auxiliar do Conhecimento de Transporte Eletrônico — "
        "o XML autorizado prevalece sobre este impresso",
    )
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(
        f.largura - margem, y, f"CT-e {dados.numero}  Série {dados.serie}  Modelo {dados.modelo}"
    )
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(f.largura - margem, y - 4 * mm, f"Modal {dados.modal}   {dados.emissao}")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawRightString(f.largura - margem, y - 8 * mm, f"FOLHA {f.folha:02d}/{f.total:02d}")
    # Homologação, documento sem protocolo ou com uso não autorizado: marca de "sem valor fiscal".
    desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal(
            "cte",
            dados.ambiente,
            dados.protocolo,
            tipo_emissao=dados.tipo_emissao,
            status=dados.status,
        ),
        x_inicio=ZONA_AVISO_PAISAGEM[0],
        x_fim=ZONA_AVISO_PAISAGEM[1],
        y=y,
        tamanho_maximo=8,
    )
    y -= 10 * mm

    pdf.setFont("Helvetica", 6.2)
    pdf.setFillColor(ROTULO)
    pdf.drawString(margem, y, "CHAVE DE ACESSO")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem + 26 * mm, y, chave_em_blocos(dados.chave) or "—")
    pdf.setFont("Helvetica", 6.2)
    pdf.setFillColor(ROTULO)
    pdf.drawString(margem + 150 * mm, y, "PROTOCOLO")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.setFillColor(ESCURO)
    pdf.drawString(
        margem + 170 * mm,
        y,
        protocolo_com_data(dados.protocolo, dados.data_autorizacao) or "—",
    )
    y -= 4 * mm
    if dados.chave:
        barra = code128.Code128(dados.chave, barHeight=7 * mm, barWidth=0.4)
        barra.drawOn(pdf, margem, y - 7 * mm)
        y -= 9 * mm
    if f.folha > 1:
        # Folhas adicionais repetem emitente, inscrição, CNPJ e natureza da operação.
        pdf.setFont("Helvetica-Bold", 7)
        pdf.setFillColor(ESCURO)
        identificacao = [
            f"EMITENTE {dados.emitente_nome}",
            f"CNPJ/CPF {dados.emitente_documento}" if dados.emitente_documento else "",
            f"IE {dados.emitente_ie}" if dados.emitente_ie else "",
            f"NATUREZA DA OPERAÇÃO {dados.natureza}" if dados.natureza else "",
        ]
        pdf.drawString(margem, y, "   ".join(filter(None, identificacao))[:210])
        y -= 5 * mm
    return y


def _rodape(f: Folhas, dados: DadosDacte) -> None:
    pdf = f.pdf
    pdf.setFont("Helvetica", 5.8)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado localmente por open_notas_br. Leiaute [A VALIDAR] contra o MOC do CT-e; "
        "o XML autorizado prevalece.",
    )
    if dados.ausentes:
        pdf.drawString(
            f.margem,
            2.5 * mm,
            f"Campos não encontrados no XML: {', '.join(dados.ausentes)}",
        )


def _quadros(f: Folhas, dados: DadosDacte) -> None:
    f.bloco(
        "EMITENTE (TRANSPORTADORA)",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ/CPF", dados.emitente_documento),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("ENDEREÇO", dados.emitente_endereco),
            ("MUNICÍPIO/UF", f"{dados.emitente_municipio_uf}  CEP {dados.emitente_cep}".strip()),
            ("TELEFONE", dados.emitente_telefone),
        ],
    )
    f.bloco(
        "TIPO DO CT-e E DO SERVIÇO",
        [("TIPO DO CT-e", dados.tipo_cte), ("TIPO DO SERVIÇO", dados.tipo_servico)],
    )
    if dados.dh_cont or dados.justificativa_contingencia:
        f.bloco(
            titulo_contingencia_cte(dados.tipo_emissao),
            linhas_contingencia(dados.dh_cont, dados.justificativa_contingencia),
        )
    f.bloco(
        "REMETENTE / EXPEDIDOR / RECEBEDOR / DESTINATÁRIO / TOMADOR",
        [
            ("REMETENTE", dados.remetente_nome),
            ("CNPJ/CPF", dados.remetente_documento),
            ("ENDEREÇO", dados.remetente_endereco),
            ("EXPEDIDOR", dados.expedidor_nome),
            ("CNPJ/CPF", dados.expedidor_documento),
            ("ENDEREÇO", dados.expedidor_endereco),
            ("RECEBEDOR", dados.recebedor_nome),
            ("CNPJ/CPF", dados.recebedor_documento),
            ("ENDEREÇO", dados.recebedor_endereco),
            ("DESTINATÁRIO", dados.destinatario_nome),
            ("CNPJ/CPF", dados.destinatario_documento),
            (
                "ENDEREÇO",
                f"{dados.destinatario_endereco} {dados.destinatario_municipio_uf}".strip(),
            ),
            (
                "TOMADOR DO SERVIÇO",
                dados.tomador_nome or "não informado no CT-e (o grupo toma é opcional)",
            ),
            ("CNPJ/CPF", dados.tomador_documento),
            ("INSCRIÇÃO ESTADUAL", dados.tomador_ie),
            ("ENDEREÇO", dados.tomador_endereco),
            ("INDICADOR DE IE DO TOMADOR", dados.indicador_ie_tomador),
        ],
    )
    documentos = [
        (
            "CHAVES DAS NF-e",
            ", ".join(dados.chaves_nfe) or "nenhuma chave informada no XML",
        )
    ]
    for rotulo, lista in (
        ("OUTROS DOCUMENTOS", dados.outros_documentos),
        ("CHAVES DAS DC-e", dados.chaves_dce),
        ("DOCUMENTOS ANTERIORES", dados.documentos_anteriores),
        ("CT-e MULTIMODAL VINCULADO", dados.chaves_multimodal),
    ):
        if lista:
            documentos.append((rotulo, "; ".join(lista)))
    f.bloco(
        "CARGA E DOCUMENTO ORIGINÁRIO",
        [
            ("VALOR DA CARGA", dados.valor_carga),
            ("PRODUTO PREDOMINANTE", dados.produto_predominante),
            ("OUTRAS CARACTERÍSTICAS", dados.outras_caracteristicas),
            ("QUANTIDADES", "; ".join(dados.quantidades)),
            ("VALOR PARA AVERBAÇÃO", dados.valor_carga_averbacao),
            ("RNTRC", dados.rntrc),
            ("ORIGEM", dados.origem),
            ("DESTINO", dados.destino),
            *documentos,
        ],
    )
    if dados.modal_detalhes:
        f.bloco(dados.modal_titulo, dados.modal_detalhes)
    f.bloco(
        "PRESTAÇÃO DO SERVIÇO",
        [
            ("VALOR DO SERVIÇO", dados.valor_servico),
            ("VALOR A RECEBER", dados.valor_receber),
            ("NATUREZA DA OPERAÇÃO", dados.natureza),
            ("CFOP", dados.cfop),
            (
                "COMPONENTES DO VALOR",
                "; ".join(f"{nome}: {valor}" for nome, valor in dados.componentes),
            ),
        ],
    )
    f.bloco(
        "ICMS",
        [
            ("CLASSIFICAÇÃO TRIBUTÁRIA (CST)", dados.cst_icms),
            ("BASE DE CÁLCULO", dados.base_icms),
            ("ALÍQUOTA", dados.aliquota_icms),
            ("VALOR DO ICMS", dados.valor_icms),
            ("% RED. BC. CALC.", dados.reducao_bc_icms),
            ("ICMS DESONERADO", dados.desoneracao_icms),
            ("VALOR TOTAL DOS TRIBUTOS", dados.valor_total_tributos),
        ],
        recuo=48,
    )
    if dados.partilha_icms:
        f.bloco("PARTILHA DO ICMS COM A UF DE TÉRMINO", dados.partilha_icms, recuo=48)
    if dados.ibs_cbs:
        f.bloco(
            "IBS E CBS",
            [*dados.ibs_cbs, ("VALOR TOTAL DO DOCUMENTO", dados.valor_total_dfe)],
            recuo=48,
        )
    observacoes = [
        ("OBSERVAÇÕES", dados.observacoes),
        *(("USO DO CONTRIBUINTE", texto) for texto in dados.observacoes_contribuinte),
        ("INFORMAÇÕES AO FISCO", dados.informacoes_fisco),
    ]
    if any(valor for _rotulo, valor in observacoes):
        f.bloco("OBSERVAÇÕES", observacoes)
    # QR Code gerado do conteúdo exato de `infCTeSupl/qrCodCTe` (item 2.19.1, campo 3).
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE DE CONSULTA", qr)
    else:
        f.bloco(
            "QR CODE DE CONSULTA",
            [("QR CODE", "não presente no XML autorizado (infCTeSupl/qrCodCTe)")],
        )


def gerar_dacte(dados: DadosDacte) -> bytes:
    """Gera o DACTE em PDF (A4 paisagem), com quantas folhas forem necessárias."""

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DACTE {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, dados),
            rodape=lambda f: _rodape(f, dados),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)
