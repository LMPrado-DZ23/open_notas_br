"""DACTE do CT-e Simplificado (modelo 57, `tpCTe` 5 e 6) a partir do `cteSimpProc` ou do `CTeSimp`.

**Fonte do leiaute.** A NT CT-e 2024.002 v1.05 não traz modelo próprio de DACTE para o simplificado: o único campo
de impressão que ela define é o `tpImp` ("Formato de impressão do DACTE", §3) e o `qrCodCTe` ("Texto com o QR-Code
impresso no DACTE"). Valem então as regras gerais do MOC CT-e 4.00, Anexo II, que são do DACTE de qualquer CT-e:

- item 2.1 e 2.3: todo campo sai do XML do CT-e ("Não poderão ser impressas informações que não constem do arquivo
  do CT-e"), exceto o protocolo de autorização, que é impresso;
- item 2.4: chave em onze blocos de quatro dígitos; item 2.6: identificação do emitente (nome, endereço completo,
  telefone); item 2.12: folhas adicionais com o cabeçalho e "FOLHA n/N"; item 2.18: QR Code do `qrCodCTe`; item
  2.20: aviso de homologação.

Os quadros são os do DACTE (`app.danfe.cte`) que existem no `TCTeSimp` — emitente, tipo e prestação, tomador (o
simplificado tem um tomador só e não tem remetente, expedidor, recebedor nem destinatário), carga, componentes e
totais, imposto, observações e modal — e um quadro **por entrega** (`det`), com municípios, valores, IBS/CBS e
documentos, porque é assim que o XML do simplificado as organiza. Medidas e posições exatas não existem para este
documento; o leiaute é o legível e estável do DACTE. Obrigatórios ausentes são listados no rodapé.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.danfe.base import ErroRepresentacao
from app.danfe.comum import (
    ALTURA_CODIGO_TRANSPORTE,
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    data_hora_completa,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    linhas_contingencia,
    protocolo_com_data,
    qr_para_imagem,
    titulo_contingencia_cte,
)
from app.danfe.cte import MODAIS, TIPOS_SERVICO, _campo_icms, _data, _documento, _procurar
from app.danfe.formatos import moeda, para_repetir
from app.danfe.pagina import ESCURO, ROTULO, Folhas, duas_passadas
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
    tomador_municipio_uf: str = ""
    tomador_telefone: str = ""

    produto: str = ""
    valor_carga: str = ""
    quantidades: str = ""

    entregas: list[EntregaDacte] = field(default_factory=list)

    valor_total: str = ""
    valor_liquido: str = ""
    valor_receber: str = ""
    valor_total_dfe: str = ""
    base_ibscbs: str = ""
    valor_ibs: str = ""
    valor_cbs: str = ""

    cst_icms: str = ""
    base_icms: str = ""
    aliquota_icms: str = ""
    valor_icms: str = ""
    reducao_bc_icms: str = ""

    rntrc: str = ""
    observacoes: str = ""
    tipo_emissao: str = ""
    dh_cont: str = ""
    justificativa_contingencia: str = ""
    uso_emissor: str = ""
    reservado_fisco: str = ""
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


def _textos(compl: list, nome_grupo: str) -> str:
    return "; ".join(
        _procurar(grupo, "xTexto") for grupo in compl if local(grupo.tag) == nome_grupo
    )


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
    quantidades = [
        f"{_procurar(q, 'qCarga')} ({_procurar(q, 'tpMed')}, unid. {_procurar(q, 'cUnid')})"
        for q in inf.iterfind("{*}infCarga/{*}infQ")
    ]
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
        emitente_cep=campo(f"{emit}/enderEmit/CEP"),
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
        tomador_municipio_uf=_juntar(
            campo(f"{toma}/enderToma/xMun"), campo(f"{toma}/enderToma/UF"), separador="/"
        ),
        tomador_telefone=campo(f"{toma}/fone"),
        produto=campo("infCte/infCarga/proPred"),
        valor_carga=moeda(campo("infCte/infCarga/vCarga")),
        quantidades="; ".join(quantidades),
        entregas=[_entrega(det) for det in inf.iterfind("{*}det")],
        valor_total=moeda(campo(f"{total}/vTPrest")),
        valor_liquido=moeda(campo(f"{total}/vTPrestLiq")),
        valor_receber=moeda(campo(f"{total}/vTRec")),
        valor_total_dfe=moeda(campo(f"{total}/vTotDFe")),
        base_ibscbs=moeda(campo(f"{total}/IBSCBSTot/vBCIBSCBS")),
        valor_ibs=moeda(campo(f"{total}/IBSCBSTot/gIBS/vIBS")),
        valor_cbs=moeda(campo(f"{total}/IBSCBSTot/gCBS/vCBS")),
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
        uso_emissor=_textos(compl, "ObsCont"),
        reservado_fisco=_textos(compl, "ObsFisco"),
        qr_code=campo("infCTeSupl/qrCodCTe"),
    )
    obrigatorios = {
        "chave": dados.chave,
        "numero": dados.numero,
        "emitente_nome": dados.emitente_nome,
        "tomador_nome": dados.tomador_nome,
        "valor_total": dados.valor_total,
        "protocolo": dados.protocolo,
    }
    dados.ausentes = [nome for nome, valor in obrigatorios.items() if not valor]
    return dados


def _cabecalho(f: Folhas, dados: DadosDacteSimp) -> float:
    """Cabeçalho repetido em cada folha (Anexo II, item 2.12)."""
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DACTE - CT-e SIMPLIFICADO")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(
        margem,
        y - 4 * mm,
        "Documento Auxiliar do Conhecimento de Transporte Eletrônico — o XML autorizado prevalece",
    )
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(
        f.largura - margem, y, f"CT-e {dados.numero}  Série {dados.serie}  Modelo {dados.modelo}"
    )
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(f.largura - margem, y - 4 * mm, f"Modal {dados.modal}   {dados.emissao}")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawRightString(f.largura - margem, y - 8 * mm, f"FOLHA {f.folha:02d}/{f.total:02d}")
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
        protocolo_com_data(dados.protocolo, dados.data_autorizacao, ausente="—"),
    )
    y -= 4 * mm
    if dados.chave:
        desenhar_codigo_da_chave(pdf, dados.chave, margem, y + 1.5 * mm, ALTURA_CODIGO_TRANSPORTE)
        y -= 16.5 * mm
    if f.folha > 1:
        pdf.setFont("Helvetica-Bold", 7)
        identificacao = [
            f"EMITENTE {dados.emitente_nome}",
            f"CNPJ {dados.emitente_documento}" if dados.emitente_documento else "",
            f"IE {dados.emitente_ie}" if dados.emitente_ie else "",
        ]
        pdf.drawString(margem, y, "   ".join(filter(None, identificacao))[:210])
        y -= 5 * mm
    return y


def _rodape(f: Folhas, dados: DadosDacteSimp) -> None:
    pdf = f.pdf
    pdf.setFont("Helvetica", 5.8)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado localmente por open_notas_br a partir do XML (NT CT-e 2024.002 e MOC CT-e 4.00, Anexo II, regras "
        "gerais); o XML autorizado prevalece.",
    )
    if dados.ausentes:
        pdf.drawString(
            f.margem, 2.5 * mm, f"Campos não encontrados no XML: {', '.join(dados.ausentes)}"
        )


def _quadros(f: Folhas, dados: DadosDacteSimp) -> None:
    f.bloco(
        "IDENTIFICAÇÃO DO EMITENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ/CPF", dados.emitente_documento),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("ENDEREÇO", dados.emitente_endereco),
            ("MUNICÍPIO/UF", dados.emitente_municipio_uf),
            ("CEP", dados.emitente_cep),
            ("TELEFONE", dados.emitente_telefone),
        ],
    )
    f.bloco(
        "TIPO DO CT-e, SERVIÇO E PRESTAÇÃO",
        [
            ("TIPO DO CT-e", dados.tipo_cte),
            ("TIPO DO SERVIÇO", dados.tipo_servico),
            ("CFOP - NATUREZA DA OPERAÇÃO", dados.cfop_natureza),
            ("UF DE INÍCIO DA PRESTAÇÃO", dados.uf_inicio),
            ("UF DE TÉRMINO DA PRESTAÇÃO", dados.uf_fim),
            ("CT-e SUBSTITUÍDO", dados.substituido),
        ],
    )
    if dados.dh_cont or dados.justificativa_contingencia:
        f.bloco(
            titulo_contingencia_cte(dados.tipo_emissao),
            linhas_contingencia(dados.dh_cont, dados.justificativa_contingencia),
        )
    f.bloco(
        "TOMADOR DO SERVIÇO",
        [
            ("PAPEL DO TOMADOR", dados.tomador_papel),
            ("TOMADOR", dados.tomador_nome),
            ("CNPJ/CPF", dados.tomador_documento),
            ("INSCRIÇÃO ESTADUAL", dados.tomador_ie),
            ("ENDEREÇO", dados.tomador_endereco),
            ("MUNICÍPIO/UF", dados.tomador_municipio_uf),
            ("FONE", dados.tomador_telefone),
        ],
    )
    f.bloco(
        "INFORMAÇÕES DA CARGA",
        [
            ("PRODUTO PREDOMINANTE", dados.produto),
            ("VALOR TOTAL DA CARGA", dados.valor_carga),
            ("QUANTIDADES", dados.quantidades),
        ],
    )
    for entrega in dados.entregas:
        f.bloco(
            f"ENTREGA {entrega.numero}",
            [
                ("INÍCIO DA PRESTAÇÃO", entrega.inicio),
                ("TÉRMINO DA PRESTAÇÃO", entrega.termino),
                *entrega.componentes,
                ("VALOR DA PRESTAÇÃO", entrega.valor),
                ("VALOR LÍQUIDO", entrega.valor_liquido),
                ("VALOR A RECEBER", entrega.valor_receber),
                ("IBS/CBS", entrega.ibscbs),
                *entrega.documentos,
            ],
        )
    f.bloco(
        "VALORES TOTAIS DA PRESTAÇÃO",
        [
            ("VALOR TOTAL DO SERVIÇO", dados.valor_total),
            ("VALOR LÍQUIDO TOTAL", dados.valor_liquido),
            ("VALOR TOTAL A RECEBER", dados.valor_receber),
            ("BASE DO IBS/CBS", dados.base_ibscbs),
            ("TOTAL DO IBS", dados.valor_ibs),
            ("TOTAL DA CBS", dados.valor_cbs),
            ("VALOR TOTAL DO DF-e", dados.valor_total_dfe),
        ],
    )
    f.bloco(
        "INFORMAÇÕES RELATIVAS AO IMPOSTO",
        [
            ("CLASSIFICAÇÃO TRIBUTÁRIA (CST)", dados.cst_icms),
            ("BASE DE CÁLCULO", dados.base_icms),
            ("ALÍQUOTA DO ICMS", dados.aliquota_icms),
            ("VALOR DO ICMS", dados.valor_icms),
            ("% RED. BC. CALC.", dados.reducao_bc_icms),
        ],
        recuo=48,
    )
    f.bloco("OBSERVAÇÕES GERAIS", [("OBSERVAÇÕES", dados.observacoes)])
    f.bloco("INFORMAÇÕES DO MODAL", [("MODAL", dados.modal), ("RNTRC DA EMPRESA", dados.rntrc)])
    f.bloco(
        "USO EXCLUSIVO DO EMISSOR DE CT-e / RESERVADO AO FISCO",
        [
            ("USO EXCLUSIVO DO EMISSOR", dados.uso_emissor),
            ("RESERVADO AO FISCO", dados.reservado_fisco),
        ],
    )
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE DE CONSULTA", qr)
    else:
        f.bloco(
            "QR CODE DE CONSULTA",
            [("QR CODE", "não presente no XML autorizado (infCTeSupl/qrCodCTe)")],
        )


def gerar_dacte_simplificado(dados: DadosDacteSimp) -> bytes:
    """Gera o DACTE do CT-e Simplificado em PDF (A4 paisagem), com quantas folhas forem necessárias."""

    repetidos = para_repetir(dados)

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DACTE CT-e Simplificado {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, repetidos),
            rodape=lambda f: _rodape(f, repetidos),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = [
    "DadosDacteSimp",
    "EntregaDacte",
    "documento_simplificado",
    "extrair_dacte_simplificado",
    "gerar_dacte_simplificado",
]
