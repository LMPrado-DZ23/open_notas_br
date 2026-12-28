"""DACTE OS — representação impressa do CT-e OS (modelo 67) a partir do XML autorizado.

Campos e quadros: MOC CT-e 4.00, Anexo II, item 4 ("Correlação dos campos do XML do CT-e OS x DACTE OS"), e,
para o que é comum ao DACTE, os itens 2.4 (chave em onze blocos), 2.12 (folhas adicionais com cabeçalho e
"FOLHA n/N"), 2.18 (QR Code do campo `qrCodCTe`) e 2.20 (texto de homologação). Os rótulos dos códigos
(`tpServ`, `tpCTe`, `respSeg`) são os da documentação do `cteTiposBasico_v4.00.xsd` (`TCTeOS`).

Mesma regra do DACTE: **todo campo sai do XML**; o que não estiver no XML imprime vazio, e os obrigatórios
ausentes são listados no rodapé. Aceita o `cteOSProc` (com protocolo) ou o `CTeOS` sozinho (sai com a marca de
documento sem protocolo). O Anexo II não prevê a partilha com a UF de término (`ICMSUFFim`) nem o IBS/CBS: os dois quadros
são os do DACTE, só quando o XML tem o grupo.

O que fica de fora, e por quê: as medidas e posições exatas dos quadros, que no anexo só existem como figura
(item 6.1); o conteúdo é o do item 4, em leiaute legível e estável, como no DACTE.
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
from app.danfe.cte import (
    MODAIS,
    _campo_icms,
    _data,
    _documento,
    _procurar,
    campos_ibs_cbs,
    campos_partilha_icms,
)
from app.danfe.formatos import moeda, para_repetir
from app.danfe.pagina import ESCURO, ROTULO, Folhas, duas_passadas
from notasbr.xml_util import local, parse_seguro

#: `ide/tpServ` do `TCTeOS` (documentação do XSD).
TIPOS_SERVICO_OS = {
    "6": "6-Transporte de Pessoas",
    "7": "7-Transporte de Valores",
    "8": "8-Excesso de Bagagem",
}
#: `ide/tpCTe` do `TCTeOS` (documentação do XSD: 0 normal, 1 complementar, 3 substituição).
TIPOS_CTE_OS = {"0": "0-Normal", "1": "1-Complementar", "3": "3-Substituição"}
#: `infCTeNorm/seg/respSeg` do `TCTeOS`.
RESPONSAVEIS_SEGURO = {"4": "4-Emitente do CT-e", "5": "5-Tomador de Serviço"}

_MODAL = "infCte/infCTeNorm/infModal/rodoOS"


@dataclass(slots=True)
class DadosDacteOS:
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

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_bairro: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    inicio: str = ""
    percurso: str = ""
    termino: str = ""

    tomador_nome: str = ""
    tomador_documento: str = ""
    tomador_ie: str = ""
    tomador_endereco: str = ""
    tomador_municipio_uf: str = ""
    tomador_telefone: str = ""

    descricao_servico: str = ""
    quantidade: str = ""
    valor_servico: str = ""
    valor_receber: str = ""
    componentes: list[tuple[str, str]] = field(default_factory=list)

    cst_icms: str = ""
    base_icms: str = ""
    aliquota_icms: str = ""
    valor_icms: str = ""
    reducao_bc_icms: str = ""
    partilha_icms: list[tuple[str, str]] = field(default_factory=list)
    ibs_cbs: list[tuple[str, str]] = field(default_factory=list)
    valor_total_dfe: str = ""

    observacoes: str = ""
    tipo_emissao: str = ""
    dh_cont: str = ""
    justificativa_contingencia: str = ""
    #: (responsável, seguradora, apólice) de cada `seg`.
    seguros: list[tuple[str, str, str]] = field(default_factory=list)

    taf: str = ""
    registro_estadual: str = ""
    placa: str = ""
    renavam: str = ""
    proprietario_documento: str = ""
    proprietario_taf: str = ""
    proprietario_registro_estadual: str = ""

    uso_emissor: str = ""
    reservado_fisco: str = ""
    qr_code: str = ""
    ausentes: list[str] = field(default_factory=list)


def _juntar(*partes: str, separador: str = ", ") -> str:
    return separador.join(parte for parte in partes if parte)


def _filho(pai, nome: str):
    return next((filho for filho in pai if local(filho.tag) == nome), None)


def _infcte(raiz):
    """O `infCte` do CT-e OS: a raiz é o `CTeOS` ou o `cteOSProc` que o contém."""
    documento = raiz if local(raiz.tag) == "CTeOS" else _filho(raiz, "CTeOS")
    inf = _filho(documento, "infCte") if documento is not None else None
    if inf is None:
        raise ErroRepresentacao("o XML não é de CT-e OS: esperado cteOSProc ou CTeOS com infCte")
    return documento, inf


def _textos(compl: list, nome_grupo: str) -> str:
    """`xTexto` de cada `ObsCont`/`ObsFisco` (filhos de `compl`), separados por ponto e vírgula."""
    return "; ".join(
        _procurar(grupo, "xTexto") for grupo in compl if local(grupo.tag) == nome_grupo
    )


def extrair_dacte_os(xml: bytes | str) -> DadosDacteOS:
    """Extrai os campos do DACTE OS (Anexo II, item 4) do `cteOSProc` ou do `CTeOS`."""
    raiz = parse_seguro(xml.encode("utf-8") if isinstance(xml, str) else xml)
    doc, inf = _infcte(raiz)
    identificador = inf.get("Id") or ""
    chave = identificador[3:] if identificador.startswith("CTe") else identificador

    def campo(*caminhos: str) -> str:
        return _procurar(doc, *caminhos)

    ide = "infCte/ide"
    emit = "infCte/emit"
    toma = "infCte/toma"
    percurso = [_procurar(e, "UFPer") for e in inf.iter() if local(e.tag) == "infPercurso"]
    icms = next((g for e in inf.iter() if local(e.tag) == "ICMS" for g in e), None)
    # `compl` é opcional no leiaute: ausente, os quadros de uso livre saem vazios.
    compl = list(inf.iterfind("{*}compl/*"))
    cfop, natureza = campo(f"{ide}/CFOP"), campo(f"{ide}/natOp")
    modal = campo(f"{ide}/modal")
    dados = DadosDacteOS(
        chave=chave,
        protocolo=_procurar(raiz, "protCTe/infProt/nProt"),
        status=_procurar(raiz, "protCTe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protCTe/infProt/dhRecbto")),
        numero=campo(f"{ide}/nCT"),
        serie=campo(f"{ide}/serie"),
        modelo=campo(f"{ide}/mod"),
        emissao=_data(campo(f"{ide}/dhEmi")),
        modal=MODAIS.get(modal, modal),
        tipo_cte=TIPOS_CTE_OS.get(campo(f"{ide}/tpCTe"), campo(f"{ide}/tpCTe")),
        tipo_servico=TIPOS_SERVICO_OS.get(campo(f"{ide}/tpServ"), campo(f"{ide}/tpServ")),
        cfop_natureza=_juntar(cfop, natureza, separador=" - "),
        natureza=natureza,
        ambiente=campo(f"{ide}/tpAmb"),
        emitente_nome=campo(f"{emit}/xNome", f"{emit}/xFant"),
        emitente_documento=_documento(campo(f"{emit}/CNPJ")),
        emitente_ie=campo(f"{emit}/IE"),
        emitente_endereco=_juntar(
            campo(f"{emit}/enderEmit/xLgr"),
            campo(f"{emit}/enderEmit/nro"),
            campo(f"{emit}/enderEmit/xCpl"),
        ),
        emitente_bairro=campo(f"{emit}/enderEmit/xBairro"),
        emitente_municipio_uf=_juntar(
            campo(f"{emit}/enderEmit/xMun"), campo(f"{emit}/enderEmit/UF"), separador="/"
        ),
        emitente_cep=campo(f"{emit}/enderEmit/CEP"),
        emitente_telefone=campo(f"{emit}/enderEmit/fone"),
        inicio=_juntar(campo(f"{ide}/UFIni"), campo(f"{ide}/xMunIni"), separador=" - "),
        percurso=", ".join(percurso),
        termino=_juntar(
            campo(f"{ide}/UFFim"),
            campo(f"{ide}/cMunFim"),
            campo(f"{ide}/xMunFim"),
            separador=" - ",
        ),
        tomador_nome=campo(f"{toma}/xNome", f"{toma}/xFant"),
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
        descricao_servico=campo("infCte/infCTeNorm/infServico/xDescServ"),
        quantidade=campo("infCte/infCTeNorm/infServico/infQ/qCarga"),
        valor_servico=moeda(campo("infCte/vPrest/vTPrest")),
        valor_receber=moeda(campo("infCte/vPrest/vRec")),
        cst_icms=_campo_icms(icms, "CST"),
        base_icms=moeda(_campo_icms(icms, "vBC", "vBCSTRet", "vBCOutraUF")),
        aliquota_icms=_campo_icms(icms, "pICMS", "pICMSSTRet", "pICMSOutraUF"),
        valor_icms=moeda(_campo_icms(icms, "vICMS", "vICMSSTRet", "vICMSOutraUF")),
        reducao_bc_icms=_campo_icms(icms, "pRedBC", "pRedBCOutraUF"),
        observacoes=campo("infCte/compl/xObs"),
        tipo_emissao=campo(f"{ide}/tpEmis"),
        dh_cont=campo(f"{ide}/dhCont"),
        justificativa_contingencia=campo(f"{ide}/xJust"),
        seguros=[
            (
                RESPONSAVEIS_SEGURO.get(_procurar(seg, "respSeg"), _procurar(seg, "respSeg")),
                _procurar(seg, "xSeg"),
                _procurar(seg, "nApol"),
            )
            for seg in inf.iterfind("{*}infCTeNorm/{*}seg")
        ],
        taf=campo(f"{_MODAL}/TAF"),
        registro_estadual=campo(f"{_MODAL}/NroRegEstadual"),
        placa=campo(f"{_MODAL}/veic/placa"),
        renavam=campo(f"{_MODAL}/veic/RENAVAM"),
        proprietario_documento=_documento(
            campo(f"{_MODAL}/veic/prop/CPF", f"{_MODAL}/veic/prop/CNPJ")
        ),
        proprietario_taf=campo(f"{_MODAL}/veic/prop/TAF"),
        proprietario_registro_estadual=campo(f"{_MODAL}/veic/prop/NroRegEstadual"),
        uso_emissor=_textos(compl, "ObsCont"),
        reservado_fisco=_textos(compl, "ObsFisco"),
        qr_code=campo("infCTeSupl/qrCodCTe"),
        # Só os `Comp` de `vPrest`: o `infGTVe` também tem `Comp`, com outro significado.
        componentes=[
            (_procurar(comp, "xNome"), moeda(_procurar(comp, "vComp")))
            for comp in inf.iterfind("{*}vPrest/{*}Comp")
        ],
    )
    imp = next(inf.iterfind("{*}imp"), None)
    if imp is not None:
        dados.partilha_icms = campos_partilha_icms(imp)
        dados.ibs_cbs = campos_ibs_cbs(imp)
        dados.valor_total_dfe = moeda(_procurar(imp, "vTotDFe"))
    obrigatorios = {
        "chave": dados.chave,
        "numero": dados.numero,
        "emitente_nome": dados.emitente_nome,
        "tomador_nome": dados.tomador_nome,
        "valor_servico": dados.valor_servico,
        "protocolo": dados.protocolo,
    }
    dados.ausentes = [nome for nome, valor in obrigatorios.items() if not valor]
    return dados


def _cabecalho(f: Folhas, dados: DadosDacteOS) -> float:
    """Cabeçalho repetido em cada folha (Anexo II, item 2.12)."""
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DACTE OS")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(
        margem,
        y - 4 * mm,
        "Documento Auxiliar do CT-e para Outros Serviços — o XML autorizado prevalece",
    )
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(
        f.largura - margem,
        y,
        f"CT-e OS {dados.numero}  Série {dados.serie}  Modelo {dados.modelo}",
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
        pdf.setFillColor(ESCURO)
        identificacao = [
            f"EMITENTE {dados.emitente_nome}",
            f"CNPJ {dados.emitente_documento}" if dados.emitente_documento else "",
            f"IE {dados.emitente_ie}" if dados.emitente_ie else "",
            f"NATUREZA DA OPERAÇÃO {dados.natureza}" if dados.natureza else "",
        ]
        pdf.drawString(margem, y, "   ".join(filter(None, identificacao))[:210])
        y -= 5 * mm
    return y


def _rodape(f: Folhas, dados: DadosDacteOS) -> None:
    pdf = f.pdf
    pdf.setFont("Helvetica", 5.8)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado localmente por open_notas_br a partir do XML (MOC CT-e 4.00, Anexo II, item 4); "
        "o XML autorizado prevalece.",
    )
    if dados.ausentes:
        pdf.drawString(
            f.margem, 2.5 * mm, f"Campos não encontrados no XML: {', '.join(dados.ausentes)}"
        )


def _quadros(f: Folhas, dados: DadosDacteOS) -> None:
    f.bloco(
        "IDENTIFICAÇÃO DO EMITENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ", dados.emitente_documento),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("ENDEREÇO", dados.emitente_endereco),
            ("BAIRRO", dados.emitente_bairro),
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
            ("INÍCIO DA PRESTAÇÃO", dados.inicio),
            ("PERCURSO DO VEÍCULO", dados.percurso),
            ("TÉRMINO DA PRESTAÇÃO", dados.termino),
        ],
    )
    if dados.dh_cont or dados.justificativa_contingencia:
        f.bloco(
            titulo_contingencia_cte(dados.tipo_emissao),
            linhas_contingencia(dados.dh_cont, dados.justificativa_contingencia),
        )
    f.bloco(
        "TOMADOR/USUÁRIO DO SERVIÇO",
        [
            ("TOMADOR", dados.tomador_nome),
            ("CNPJ/CPF", dados.tomador_documento),
            ("INSCRIÇÃO ESTADUAL", dados.tomador_ie),
            ("ENDEREÇO", dados.tomador_endereco),
            ("MUNICÍPIO/UF", dados.tomador_municipio_uf),
            ("FONE", dados.tomador_telefone),
        ],
    )
    f.bloco(
        "INFORMAÇÕES DA PRESTAÇÃO DO SERVIÇO",
        [
            ("DESCRIÇÃO DO SERVIÇO PRESTADO", dados.descricao_servico),
            ("QUANTIDADE", dados.quantidade),
        ],
    )
    f.bloco(
        "COMPONENTES DO VALOR DA PRESTAÇÃO DE SERVIÇO",
        [
            *((nome, valor) for nome, valor in dados.componentes),
            ("VALOR TOTAL DO SERVIÇO", dados.valor_servico),
            ("VALOR A RECEBER", dados.valor_receber),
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
    if dados.partilha_icms:
        f.bloco("PARTILHA DO ICMS COM A UF DE TÉRMINO", dados.partilha_icms, recuo=48)
    if dados.ibs_cbs:
        f.bloco(
            "IBS E CBS",
            [*dados.ibs_cbs, ("VALOR TOTAL DO DOCUMENTO", dados.valor_total_dfe)],
            recuo=48,
        )
    f.bloco("OBSERVAÇÕES GERAIS", [("OBSERVAÇÕES", dados.observacoes)])
    f.bloco(
        "SEGURO DA VIAGEM",
        [
            linha
            for responsavel, seguradora, apolice in dados.seguros or [("", "", "")]
            for linha in (
                ("RESPONSÁVEL", responsavel),
                ("NOME DA SEGURADORA", seguradora),
                ("NÚMERO DA APÓLICE", apolice),
            )
        ],
    )
    f.bloco(
        "INFORMAÇÕES ESPECÍFICAS DO MODAL RODOVIÁRIO",
        [
            ("TERMO DE AUTORIZAÇÃO DE FRETAMENTO - TAF", dados.taf),
            ("NÚMERO DO REGISTRO ESTADUAL", dados.registro_estadual),
            ("PLACA DO VEÍCULO", dados.placa),
            ("RENAVAM DO VEÍCULO", dados.renavam),
            ("CPF/CNPJ DO PROPRIETÁRIO", dados.proprietario_documento),
            ("TAF DO PROPRIETÁRIO", dados.proprietario_taf),
            ("REGISTRO ESTADUAL DO PROPRIETÁRIO", dados.proprietario_registro_estadual),
        ],
        recuo=58,
    )
    f.bloco(
        "USO EXCLUSIVO DO EMISSOR DE CT-e / RESERVADO AO FISCO",
        [
            ("USO EXCLUSIVO DO EMISSOR", dados.uso_emissor),
            ("RESERVADO AO FISCO", dados.reservado_fisco),
        ],
    )
    # QR Code do conteúdo exato de `infCTeSupl/qrCodCTe` (Anexo II, item 2.18).
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE DE CONSULTA", qr)
    else:
        f.bloco(
            "QR CODE DE CONSULTA",
            [("QR CODE", "não presente no XML autorizado (infCTeSupl/qrCodCTe)")],
        )


def gerar_dacte_os(dados: DadosDacteOS) -> bytes:
    """Gera o DACTE OS em PDF (A4 paisagem), com quantas folhas forem necessárias."""

    repetidos = para_repetir(dados)

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DACTE OS {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, repetidos),
            rodape=lambda f: _rodape(f, repetidos),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)


__all__ = ["DadosDacteOS", "extrair_dacte_os", "gerar_dacte_os"]
