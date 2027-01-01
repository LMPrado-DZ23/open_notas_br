"""DACTE do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6): extração do `cteSimpProc` ou do `CTeSimp`.

O desenho, e a fonte dele, estão em `app.danfe.dacte_simp_desenho`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.danfe.avisos_do_impresso import registrar_ausentes
from app.danfe.base import ErroRepresentacao
from app.danfe.comum import data_hora_completa
from app.danfe.cte import (
    MODAIS,
    TIPOS_SERVICO,
    _campo_icms,
    _data,
    _documento,
    _extrair_modal,
    _procurar,
    campos_partilha_icms,
)
from app.danfe.dacte_simp_desenho import MEDIDAS, desenhar_dacte_simplificado
from app.danfe.formatos import cep as formatar_cep
from app.danfe.formatos import moeda
from notasbr.xml_util import local, parse_seguro

#: `ide/tpCTe` do `TFinCTeSimp`.
TIPOS_CTE_SIMP = {"5": "5-Simplificado", "6": "6-Substituição do Simplificado"}
#: `toma/toma` (documentação do `TCTeSimp`).
PAPEIS_TOMADOR = {
    "0": "0-Remetente",
    "1": "1-Expedidor",
    "2": "2-Recebedor",
    "3": "3-Destinatário",
    "4": "4-Outros",
}
#: `infDocAnt/tpPrest`.
TIPOS_PRESTACAO = {"1": "1-Total", "2": "2-Parcial"}


@dataclass(slots=True)
class EntregaDacte:
    numero: str
    inicio: str
    termino: str
    valor: str
    valor_liquido: str
    valor_receber: str
    componentes: list[tuple[str, str]]
    ibscbs: str
    documentos: list[tuple[str, str]]


@dataclass(slots=True)
class DadosDacteSimp:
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
    cfop_natureza: str = ""
    natureza: str = ""
    ambiente: str = ""
    uf_inicio: str = ""
    uf_fim: str = ""
    substituido: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    tomador_papel: str = ""
    tomador_nome: str = ""
    tomador_documento: str = ""
    tomador_ie: str = ""
    tomador_endereco: str = ""
    tomador_municipio: str = ""
    tomador_uf: str = ""
    tomador_cep: str = ""
    tomador_pais: str = ""
    tomador_telefone: str = ""

    produto_predominante: str = ""
    outras_caracteristicas: str = ""
    valor_carga: str = ""
    valor_carga_averbacao: str = ""
    #: (nome do `tpMed`, qCarga, cUnid) de cada `infQ`.
    medidas: list[tuple[str, str, str]] = field(default_factory=list)
    fluxo_origem: str = ""
    fluxo_passagens: list[str] = field(default_factory=list)
    fluxo_destino: str = ""
    informacoes_fisco: str = ""
    #: O simplificado não tem CT-e globalizado.
    inf_globalizado: str = ""

    entregas: list[EntregaDacte] = field(default_factory=list)

    valor_total: str = ""
    valor_liquido: str = ""
    valor_receber: str = ""
    valor_total_dfe: str = ""
    ibs_cbs: list[tuple[str, str]] = field(default_factory=list)

    cst_icms: str = ""
    base_icms: str = ""
    aliquota_icms: str = ""
    valor_icms: str = ""
    reducao_bc_icms: str = ""
    desoneracao_icms: str = ""
    valor_total_tributos: str = ""
    partilha_icms: list[tuple[str, str]] = field(default_factory=list)

    rntrc: str = ""
    modal_titulo: str = ""
    modal_detalhes: list[tuple[str, str]] = field(default_factory=list)
    observacoes: str = ""
    tipo_emissao: str = ""
    dh_cont: str = ""
    justificativa_contingencia: str = ""
    observacoes_contribuinte: list[str] = field(default_factory=list)
    observacoes_fisco: list[str] = field(default_factory=list)
    qr_code: str = ""
    ausentes: list[str] = field(default_factory=list)


def _juntar(*partes: str, separador: str = ", ") -> str:
    return separador.join(parte for parte in partes if parte)


def _filho(pai, nome: str):
    return next((filho for filho in pai if local(filho.tag) == nome), None)


def documento_simplificado(raiz) -> bool:
    """O XML é de CT-e Simplificado (`cteSimpProc` ou `CTeSimp`)?"""
    return local(raiz.tag) in ("cteSimpProc", "CTeSimp")


def _infcte(raiz):
    documento = raiz if local(raiz.tag) == "CTeSimp" else _filho(raiz, "CTeSimp")
    inf = _filho(documento, "infCte") if documento is not None else None
    if inf is None:
        raise ErroRepresentacao(
            "o XML não é de CT-e Simplificado: esperado cteSimpProc ou CTeSimp com infCte"
        )
    return documento, inf


def _entrega(det) -> EntregaDacte:
    documentos: list[tuple[str, str]] = []
    for grupo in det:
        if local(grupo.tag) == "infNFe":
            documentos.append(("NF-e", _procurar(grupo, "chNFe")))
        elif local(grupo.tag) == "infDocAnt":
            parciais = [
                _procurar(n, "chNFe") for n in grupo if local(n.tag) == "infNFeTranspParcial"
            ]
            prestacao = TIPOS_PRESTACAO.get(
                _procurar(grupo, "tpPrest"), _procurar(grupo, "tpPrest")
            )
            documentos.append(
                (
                    "CT-e ANTERIOR",
                    _juntar(
                        _procurar(grupo, "chCTe"),
                        f"prestação {prestacao}",
                        *parciais,
                        separador=" | ",
                    ),
                )
            )
    return EntregaDacte(
        numero=det.get("nItem") or "",
        inicio=_juntar(_procurar(det, "cMunIni"), _procurar(det, "xMunIni"), separador=" - "),
        termino=_juntar(_procurar(det, "cMunFim"), _procurar(det, "xMunFim"), separador=" - "),
        valor=moeda(_procurar(det, "vPrest")),
        valor_liquido=moeda(_procurar(det, "vPrestLiq")),
        valor_receber=moeda(_procurar(det, "vRec")),
        componentes=[
            (_procurar(comp, "xNome"), moeda(_procurar(comp, "vComp")))
            for comp in det
            if local(comp.tag) == "Comp"
        ],
        ibscbs=_juntar(
            f"CST {cst}" if (cst := _procurar(det, "IBSCBS/CST")) else "",
            f"cClassTrib {_procurar(det, 'IBSCBS/cClassTrib')}" if cst else "",
            f"BC {moeda(_procurar(det, 'IBSCBS/gIBSCBS/vBC'))}"
            if _procurar(det, "IBSCBS/gIBSCBS/vBC")
            else "",
            f"IBS {moeda(_procurar(det, 'IBSCBS/gIBSCBS/vIBS'))}"
            if _procurar(det, "IBSCBS/gIBSCBS/vIBS")
            else "",
            f"CBS {moeda(v)}" if (v := _procurar(det, "IBSCBS/gIBSCBS/gCBS/vCBS")) else "",
        ),
        documentos=documentos,
    )


def _textos(compl: list, nome_grupo: str) -> list[str]:
    return [_procurar(grupo, "xTexto") for grupo in compl if local(grupo.tag) == nome_grupo]


def extrair_dacte_simplificado(xml: bytes | str) -> DadosDacteSimp:
    """Extrai os campos do DACTE do `cteSimpProc` ou do `CTeSimp`."""
    raiz = parse_seguro(xml.encode("utf-8") if isinstance(xml, str) else xml)
    doc, inf = _infcte(raiz)
    identificador = inf.get("Id") or ""
    chave = identificador[3:] if identificador.startswith("CTe") else identificador

    def campo(*caminhos: str) -> str:
        return _procurar(doc, *caminhos)

    ide, emit, toma = "infCte/ide", "infCte/emit", "infCte/toma"
    icms = next((g for e in inf.iter() if local(e.tag) == "ICMS" for g in e), None)
    compl = list(inf.iterfind("{*}compl/*"))
    cfop, natureza = campo(f"{ide}/CFOP"), campo(f"{ide}/natOp")
    modal = campo(f"{ide}/modal")
    total = "infCte/total"
    dados = DadosDacteSimp(
        chave=chave,
        protocolo=_procurar(raiz, "protCTe/infProt/nProt"),
        status=_procurar(raiz, "protCTe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protCTe/infProt/dhRecbto")),
        numero=campo(f"{ide}/nCT"),
        serie=campo(f"{ide}/serie"),
        modelo=campo(f"{ide}/mod"),
        emissao=_data(campo(f"{ide}/dhEmi")),
        modal=MODAIS.get(modal, modal),
        tipo_cte=TIPOS_CTE_SIMP.get(campo(f"{ide}/tpCTe"), campo(f"{ide}/tpCTe")),
        tipo_servico=TIPOS_SERVICO.get(campo(f"{ide}/tpServ"), campo(f"{ide}/tpServ")),
        cfop_natureza=_juntar(cfop, natureza, separador=" - "),
        natureza=natureza,
        ambiente=campo(f"{ide}/tpAmb"),
        uf_inicio=campo(f"{ide}/UFIni"),
        uf_fim=campo(f"{ide}/UFFim"),
        substituido=campo("infCte/infCteSub/chCte"),
        emitente_nome=campo(f"{emit}/xNome", f"{emit}/xFant"),
        emitente_documento=_documento(campo(f"{emit}/CNPJ", f"{emit}/CPF")),
        emitente_ie=campo(f"{emit}/IE"),
        emitente_endereco=_juntar(
            campo(f"{emit}/enderEmit/xLgr"),
            campo(f"{emit}/enderEmit/nro"),
            campo(f"{emit}/enderEmit/xCpl"),
            campo(f"{emit}/enderEmit/xBairro"),
        ),
        emitente_municipio_uf=_juntar(
            campo(f"{emit}/enderEmit/xMun"), campo(f"{emit}/enderEmit/UF"), separador="/"
        ),
        emitente_cep=formatar_cep(campo(f"{emit}/enderEmit/CEP")),
        emitente_telefone=campo(f"{emit}/enderEmit/fone"),
        tomador_papel=PAPEIS_TOMADOR.get(campo(f"{toma}/toma"), campo(f"{toma}/toma")),
        tomador_nome=campo(f"{toma}/xNome"),
        tomador_documento=_documento(campo(f"{toma}/CNPJ", f"{toma}/CPF")),
        tomador_ie=campo(f"{toma}/IE"),
        tomador_endereco=_juntar(
            campo(f"{toma}/enderToma/xLgr"),
            campo(f"{toma}/enderToma/nro"),
            campo(f"{toma}/enderToma/xCpl"),
            campo(f"{toma}/enderToma/xBairro"),
        ),
        tomador_municipio=campo(f"{toma}/enderToma/xMun"),
        tomador_uf=campo(f"{toma}/enderToma/UF"),
        tomador_cep=formatar_cep(campo(f"{toma}/enderToma/CEP")),
        tomador_pais=campo(f"{toma}/enderToma/xPais"),
        tomador_telefone=campo(f"{toma}/fone"),
        produto_predominante=campo("infCte/infCarga/proPred"),
        outras_caracteristicas=campo("infCte/infCarga/xOutCat"),
        valor_carga_averbacao=moeda(campo("infCte/infCarga/vCargaAverb")),
        fluxo_origem=campo("infCte/compl/fluxo/xOrig"),
        fluxo_destino=campo("infCte/compl/fluxo/xDest"),
        fluxo_passagens=[_procurar(p, "xPass") for p in inf.iterfind("{*}compl/{*}fluxo/{*}pass")],
        informacoes_fisco=campo("infCte/imp/infAdFisco"),
        observacoes_contribuinte=_textos(compl, "ObsCont"),
        observacoes_fisco=_textos(compl, "ObsFisco"),
        valor_carga=moeda(campo("infCte/infCarga/vCarga")),
        medidas=[
            (
                MEDIDAS.get(_procurar(q, "tpMed"), _procurar(q, "tpMed")),
                _procurar(q, "qCarga"),
                _procurar(q, "cUnid"),
            )
            for q in inf.iterfind("{*}infCarga/{*}infQ")
        ],
        entregas=[_entrega(det) for det in inf.iterfind("{*}det")],
        valor_total=moeda(campo(f"{total}/vTPrest")),
        valor_liquido=moeda(campo(f"{total}/vTPrestLiq")),
        valor_receber=moeda(campo(f"{total}/vTRec")),
        valor_total_dfe=moeda(campo(f"{total}/vTotDFe")),
        ibs_cbs=[
            (rotulo, moeda(valor))
            for rotulo, caminho in (
                ("BASE DO IBS/CBS", "vBCIBSCBS"),
                ("TOTAL DO IBS", "gIBS/vIBS"),
                ("TOTAL DA CBS", "gCBS/vCBS"),
            )
            if (valor := campo(f"{total}/IBSCBSTot/{caminho}"))
        ],
        cst_icms=_campo_icms(icms, "CST"),
        base_icms=moeda(_campo_icms(icms, "vBC", "vBCSTRet", "vBCOutraUF")),
        aliquota_icms=_campo_icms(icms, "pICMS", "pICMSSTRet", "pICMSOutraUF"),
        valor_icms=moeda(_campo_icms(icms, "vICMS", "vICMSSTRet", "vICMSOutraUF")),
        reducao_bc_icms=_campo_icms(icms, "pRedBC", "pRedBCOutraUF"),
        rntrc=campo("infCte/infModal/rodo/RNTRC"),
        observacoes=campo("infCte/compl/xObs"),
        tipo_emissao=campo(f"{ide}/tpEmis"),
        dh_cont=campo(f"{ide}/dhCont"),
        justificativa_contingencia=campo(f"{ide}/xJust"),
        qr_code=campo("infCTeSupl/qrCodCTe"),
    )
    imp = next(
        inf.iterfind("{*}imp"), ()
    )  # sem o grupo (XML fora do XSD), os campos saem em branco
    dados.partilha_icms = campos_partilha_icms(imp)
    dados.valor_total_tributos = moeda(_procurar(imp, "vTotTrib"))
    deson = _campo_icms(icms, "vICMSDeson")
    if deson:
        dados.desoneracao_icms = f"{moeda(deson)} (cBenef {_campo_icms(icms, 'cBenef')})"
    _extrair_modal(inf, dados)
    obrigatorios = {
        "chave": dados.chave,
        "numero": dados.numero,
        "emitente_nome": dados.emitente_nome,
        "tomador_nome": dados.tomador_nome,
        "valor_total": dados.valor_total,
        "protocolo": dados.protocolo,
        "qr_code": dados.qr_code,
    }
    dados.ausentes = [nome for nome, valor in obrigatorios.items() if not valor]
    return dados


def gerar_dacte_simplificado(dados: DadosDacteSimp) -> bytes:
    """Gera o DACTE do CT-e Simplificado em PDF (A4 retrato), com quantas folhas forem necessárias."""
    registrar_ausentes(dados.ausentes)
    return desenhar_dacte_simplificado(dados)


__all__ = [
    "DadosDacteSimp",
    "EntregaDacte",
    "documento_simplificado",
    "extrair_dacte_simplificado",
    "gerar_dacte_simplificado",
]
