"""DANFE Simplificado — modelo etiqueta, a partir do XML autorizado da NF-e.

Fontes (MOC 7.0 Anexo II, itens 3.7 e 3.11.3): Times (equivalente à Times New Roman), no mínimo
6 pt, títulos dos campos em negrito e caixa alta.

Layout pedido nas imagens de referência: título, chave em código de barras com o
número em texto, protocolo, emitente com CNPJ/UF/IE, série/número/emissão,
operação 0-ENTRADA ou 1-SAÍDA, destinatário e valor total.

Duas regras que o código respeita:

1. **A chave é o identificador do código de barras**, não o número da nota. É o
   que permite conferência por qualquer leitor.
2. **O XML autorizado prevalece sobre o PDF.** Tudo aqui é lido do XML; nada é
   recalculado.

O leiaute exato (medidas, fontes) é [A VALIDAR] contra o manual vigente. Campos e
ordem seguem as imagens fornecidas pelo solicitante.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm

from app.danfe.base import ErroRepresentacao, TipoRepresentacao
from app.danfe.comum import (
    ALTURA_CODIGO,
    TIPO_EMISSAO_EPEC,
    TIPO_EMISSAO_FSDA,
    avisos_sem_valor_fiscal,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    frase_dos_tributos,
    protocolo_com_data,
)
from app.danfe.deterministico import novo_canvas
from app.danfe.formatos import esferas_do_inf_cpl, exigir_documento, moeda, quebrar
from notasbr.cadastros import formatar_documento
from notasbr.chave import ChaveAcesso, chave_valida
from notasbr.xml_util import local, parse_seguro, texto

LARGURA, ALTURA = A4
MARGEM = 12 * mm
ESCURO = colors.HexColor("#111111")
CINZA = colors.HexColor("#f0f0f0")
LINHA = colors.HexColor("#888888")


@dataclass(slots=True)
class DadosNfe:
    """Campos que o DANFE Simplificado imprime."""

    chave: str = ""
    protocolo: str = ""
    tipo_emissao: str = ""
    status: str = ""
    ambiente: str = ""
    emitente_nome: str = ""
    emitente_cnpj: str = ""
    #: "CNPJ" ou "CPF": o emitente produtor rural pessoa física (NT 2018.001 v1.10) não é CNPJ.
    emitente_rotulo: str = "CNPJ"
    emitente_uf: str = ""
    emitente_ie: str = ""
    serie: str = ""
    numero: str = ""
    emissao: str = ""
    operacao: str = ""
    destinatario_nome: str = ""
    destinatario_documento: str = ""
    destinatario_ie: str = ""
    destinatario_endereco: str = ""
    destinatario_uf: str = ""
    valor_total: str = ""
    #: `ICMSTot/vTotTrib` da venda a consumidor final (Lei 12.741/2012); vazio sem ele.
    valor_tributos: str = ""
    #: Federal, estadual e municipal do `infCpl`, quando a venda os trouxe (Decreto 8.264/2014, art. 2º).
    esferas: tuple[str, ...] = ()
    ausentes: list[str] | None = None


def _procurar(raiz, *caminhos: str) -> str | None:
    """Primeiro valor encontrado entre caminhos de nomes locais."""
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
    return None


def _formatar_documento(valor: str) -> str:
    return formatar_documento(valor)


def _formatar_data(valor: str) -> str:
    """ISO (AAAA-MM-DD...) para DD/MM/AAAA."""
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})", valor)
    if not achado:
        return valor
    ano, mes, dia = achado.groups()
    return f"{dia}/{mes}/{ano}"


def extrair_nfe(xml: bytes | str) -> DadosNfe:
    """Extrai os campos do DANFE Simplificado do XML da NF-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    # A chave vem do atributo Id de infNFe (prefixo "NFe" removido), não de
    # caminho de elemento: atributo não é navegável por nome local.
    identificador = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFe":
            identificador = elemento.get("Id") or ""
            break
    chave = identificador[3:] if identificador.startswith("NFe") else identificador

    dados_nfe = DadosNfe(
        chave=chave,
        protocolo=_procurar(raiz, "protNFe/infProt/nProt") or "",
        tipo_emissao=_procurar(raiz, "NFe/infNFe/ide/tpEmis") or "",
        status=_procurar(raiz, "protNFe/infProt/cStat") or "",
        ambiente=_procurar(raiz, "NFe/infNFe/ide/tpAmb") or "",
        emitente_nome=_procurar(raiz, "NFe/infNFe/emit/xNome") or "",
        emitente_cnpj=_formatar_documento(
            _procurar(raiz, "NFe/infNFe/emit/CNPJ") or _procurar(raiz, "NFe/infNFe/emit/CPF") or ""
        ),
        emitente_rotulo="CPF" if _procurar(raiz, "NFe/infNFe/emit/CPF") else "CNPJ",
        emitente_uf=_procurar(raiz, "NFe/infNFe/emit/enderEmit/UF") or "",
        emitente_ie=_procurar(raiz, "NFe/infNFe/emit/IE") or "",
        serie=_procurar(raiz, "NFe/infNFe/ide/serie") or "",
        numero=_procurar(raiz, "NFe/infNFe/ide/nNF") or "",
        emissao=_formatar_data(_procurar(raiz, "NFe/infNFe/ide/dhEmi") or ""),
        operacao="1-SAÍDA"
        if (_procurar(raiz, "NFe/infNFe/ide/tpNF") or "1") == "1"
        else "0-ENTRADA",
        destinatario_nome=_procurar(raiz, "NFe/infNFe/dest/xNome") or "",
        destinatario_documento=_formatar_documento(
            _procurar(raiz, "NFe/infNFe/dest/CNPJ") or _procurar(raiz, "NFe/infNFe/dest/CPF") or ""
        ),
        destinatario_ie=_procurar(raiz, "NFe/infNFe/dest/IE") or "",
        destinatario_endereco=_montar_endereco(raiz),
        destinatario_uf=_procurar(raiz, "NFe/infNFe/dest/enderDest/UF") or "",
        valor_total=moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vNF") or ""),
        ausentes=[],
    )
    tributos = _procurar(raiz, "NFe/infNFe/total/ICMSTot/vTotTrib")
    if tributos and _procurar(raiz, "NFe/infNFe/ide/indFinal") == "1":
        dados_nfe.valor_tributos = moeda(tributos)
        dados_nfe.esferas = esferas_do_inf_cpl(_procurar(raiz, "NFe/infNFe/infAdic/infCpl") or "")

    obrigatorios = {
        "chave": dados_nfe.chave,
        "emitente_nome": dados_nfe.emitente_nome,
        "numero": dados_nfe.numero,
        "destinatario_nome": dados_nfe.destinatario_nome,
        "valor_total": dados_nfe.valor_total,
        "protocolo": dados_nfe.protocolo,
    }
    dados_nfe.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return dados_nfe


def _montar_endereco(raiz) -> str:
    partes = []
    for campo, rotulo in (
        ("enderDest/xLgr", ""),
        ("enderDest/nro", ""),
        ("enderDest/xCpl", ""),
        ("enderDest/xBairro", ""),
        ("enderDest/xMun", ""),
    ):
        valor = _procurar(raiz, f"NFe/infNFe/dest/{campo}")
        if valor:
            partes.append(f"{rotulo}{valor}".strip())
    return ", ".join(partes)


def _chave_formatada(chave: str) -> str:
    return " ".join(chave[i : i + 4] for i in range(0, len(chave), 4))


def gerar_danfe_simplificado(dados: DadosNfe) -> bytes:
    """Gera o PDF no modelo etiqueta."""
    buffer = BytesIO()
    pdf = novo_canvas(buffer, pagesize=A4)
    pdf.setTitle(f"DANFE Simplificado {dados.chave}")
    pdf.setAuthor(dados.emitente_nome or "open_notas_br")
    pdf.setSubject("DANFE Simplificado — modelo etiqueta")

    largura_util = LARGURA - 2 * MARGEM
    y = ALTURA - MARGEM

    # Título
    pdf.setFont("Times-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawCentredString(LARGURA / 2, y, "DANFE SIMPLIFICADO - ETIQUETA")
    y -= 5 * mm
    pdf.setFont("Times-Roman", 6)
    pdf.drawCentredString(
        LARGURA / 2,
        y,
        "Documento auxiliar da NF-e — o XML autorizado prevalece sobre este impresso",
    )
    y -= 6 * mm
    # Homologação ou documento sem protocolo: marca de "sem valor fiscal" sob o título.
    y = desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal("nfe", dados.ambiente, dados.protocolo, status=dados.status),
        x_inicio=MARGEM,
        x_fim=LARGURA - MARGEM,
        y=y,
        tamanho_maximo=10,
        entrelinha=5 * mm,
        fonte="Times-Bold",
    )
    y -= 2 * mm

    # Chave de acesso
    pdf.setFont("Times-Bold", 7)
    pdf.drawString(MARGEM, y, "CHAVE DE ACESSO")
    y -= 4 * mm
    if dados.chave:
        pdf.setStrokeColor(LINHA)
        pdf.rect(MARGEM, y - 14.5 * mm, largura_util, 16.5 * mm, fill=0, stroke=1)
        desenhar_codigo_da_chave(pdf, dados.chave, MARGEM + 1 * mm, y + 1 * mm, ALTURA_CODIGO)
        pdf.setFont("Times-Roman", 7)
        pdf.drawCentredString(LARGURA / 2, y - 12.8 * mm, _chave_formatada(dados.chave))
    y -= 18 * mm

    # Protocolo
    pdf.setFont("Times-Bold", 7)
    pdf.drawString(MARGEM, y, "PROTOCOLO DE AUTORIZAÇÃO DE USO")
    pdf.setFont("Times-Roman", 8)
    pdf.drawString(MARGEM + 62 * mm, y, protocolo_com_data(dados.protocolo, "", ausente="—"))
    y -= 5 * mm

    def bloco(titulo: str, linhas: list[tuple[str, str]]) -> None:
        nonlocal y
        pdf.setFillColor(CINZA)
        pdf.rect(MARGEM, y - 4.6 * mm, largura_util, 5 * mm, fill=1, stroke=0)
        pdf.setFillColor(ESCURO)
        pdf.setFont("Times-Bold", 7.5)
        pdf.drawString(MARGEM + 1.5 * mm, y - 3.4 * mm, titulo)
        topo = y - 4.6 * mm
        y = topo - 3 * mm
        for rotulo, valor in linhas:
            partes = quebrar(valor, "Times-Bold", 7.5, largura_util - 36 * mm)
            for indice, parte in enumerate(partes):
                if indice == 0:
                    # item 3.11.3: títulos dos campos em negrito e caixa alta
                    pdf.setFont("Times-Bold", 6.5)
                    pdf.setFillColor(colors.HexColor("#555555"))
                    pdf.drawString(MARGEM + 1.5 * mm, y, rotulo)
                pdf.setFont("Times-Bold", 7.5)
                pdf.setFillColor(ESCURO)
                pdf.drawString(MARGEM + 34 * mm, y, parte)
                y -= 4 * mm
        base = y + 2.6 * mm
        pdf.setStrokeColor(LINHA)
        pdf.rect(MARGEM, base, largura_util, topo - base, fill=0, stroke=1)
        y = base - 2 * mm

    bloco(
        "EMITENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            (dados.emitente_rotulo, dados.emitente_cnpj),
            ("UF", dados.emitente_uf),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
        ],
    )

    bloco(
        "IDENTIFICAÇÃO",
        [
            ("SÉRIE", dados.serie),
            ("NÚMERO", dados.numero),
            ("EMISSÃO", dados.emissao),
            ("OPERAÇÃO", dados.operacao),
        ],
    )

    bloco(
        "DESTINATÁRIO",
        [
            ("NOME/RAZÃO SOCIAL", dados.destinatario_nome),
            ("CNPJ/CPF", dados.destinatario_documento),
            ("INSCRIÇÃO ESTADUAL", dados.destinatario_ie),
            ("ENDEREÇO", dados.destinatario_endereco),
            ("UF", dados.destinatario_uf),
        ],
    )

    y -= 2 * mm
    pdf.setFillColor(CINZA)
    pdf.rect(MARGEM, y - 7 * mm, largura_util, 9 * mm, fill=1, stroke=0)
    pdf.setFillColor(ESCURO)
    pdf.setFont("Times-Bold", 8)
    pdf.drawString(MARGEM + 1.5 * mm, y - 4 * mm, "VALOR TOTAL DA NOTA FISCAL")
    pdf.setFont("Times-Bold", 11)
    pdf.drawRightString(LARGURA - MARGEM - 2 * mm, y - 4.5 * mm, f"R$ {dados.valor_total}")
    y -= 12 * mm
    if dados.valor_tributos:
        pdf.setFont("Times-Roman", 7.5)
        pdf.drawString(MARGEM, y, frase_dos_tributos(dados.valor_tributos))
        if dados.esferas:
            federal, estadual, municipal = dados.esferas
            pdf.drawString(
                MARGEM,
                y - 3.5 * mm,
                f"Federal: R$ {federal} - Estadual: R$ {estadual} - Municipal: R$ {municipal}",
            )

    pdf.setFont("Times-Roman", 6)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        MARGEM,
        MARGEM + 6 * mm,
        "Gerado localmente por open_notas_br. Leiaute conforme imagens de referência do "
        "solicitante; medidas [A VALIDAR] no manual vigente.",
    )
    if dados.ausentes:
        pdf.drawString(
            MARGEM,
            MARGEM + 3 * mm,
            f"Campos não encontrados no XML: {', '.join(dados.ausentes[:6])}",
        )

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


class DanfeSimplificado:
    """Representação `nfe/danfe_simplificado`."""

    tipo = TipoRepresentacao(documento="nfe", formato="danfe_simplificado")

    def gerar(self, xml: bytes) -> bytes:
        exigir_documento(parse_seguro(xml), "NFe/infNFe", "uma NF-e", modelo="55")
        dados = extrair_nfe(xml)
        if dados.tipo_emissao in (TIPO_EMISSAO_EPEC, TIPO_EMISSAO_FSDA) and not dados.protocolo:
            raise ErroRepresentacao(
                "o DANFE Simplificado não serve à emissão em contingência com EPEC nem à impressão em formulário de "
                "segurança (MOC 7.0 Anexo II §3.11): use o A4"
            )
        return gerar_danfe_simplificado(dados)


class DanfeA4:
    """Representação `nfe/danfe` — DANFE A4 retrato, no modelo do MOC 7.0 (Anexo II, Anexo III.02)."""

    tipo = TipoRepresentacao(documento="nfe", formato="danfe")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.a4 import extrair_danfe_a4
        from app.danfe.a4_desenho import gerar_danfe_a4

        exigir_documento(parse_seguro(xml), "NFe/infNFe", "uma NF-e", modelo="55")
        return gerar_danfe_a4(extrair_danfe_a4(xml))


class EtiquetasVolume:
    """Representação `nfe/etiquetas` — uma etiqueta por volume."""

    tipo = TipoRepresentacao(documento="nfe", formato="etiquetas")

    def __init__(
        self,
        quantidade_volumes: int | None = None,
        *,
        volume_inicial: int = 1,
        quantidade: int | None = None,
    ) -> None:
        self.quantidade_volumes = quantidade_volumes
        self.volume_inicial = volume_inicial
        self.quantidade = quantidade

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.etiquetas import extrair_etiquetas, gerar_etiquetas

        exigir_documento(parse_seguro(xml), "NFe/infNFe", "uma NF-e", modelo="55")
        return gerar_etiquetas(
            extrair_etiquetas(
                xml,
                quantidade_volumes=self.quantidade_volumes,
                volume_inicial=self.volume_inicial,
                quantidade=self.quantidade,
            )
        )


class CupomNfce:
    """Representação `nfce/cupom` — DANFE NFC-e em bobina de 80 mm ou 58 mm (`app.danfe.nfce_desenho.com_largura`)."""

    tipo = TipoRepresentacao(documento="nfce", formato="cupom")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.nfce import extrair_cupom
        from app.danfe.nfce_desenho import gerar_cupom, largura_atual

        exigir_documento(parse_seguro(xml), "NFe/infNFe", "uma NFC-e", modelo="65")
        return gerar_cupom(extrair_cupom(xml), largura_mm=largura_atual())


class Dacte:
    """Representação `cte/dacte` — DACTE em A4 retrato, do CT-e e do CT-e Simplificado (mesmo modelo 57).

    O simplificado (`cteSimpProc`/`CTeSimp`, NT CT-e 2024.002) tem outra estrutura (entregas em `det`, um tomador
    só): a raiz do XML escolhe o extrator, e quem pede `dacte` recebe o do documento que mandou.
    """

    tipo = TipoRepresentacao(documento="cte", formato="dacte")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.cte import extrair_dacte, gerar_dacte
        from app.danfe.ctesimp import (
            documento_simplificado,
            extrair_dacte_simplificado,
            gerar_dacte_simplificado,
        )

        raiz = parse_seguro(xml)
        if documento_simplificado(raiz):
            return gerar_dacte_simplificado(extrair_dacte_simplificado(xml))
        exigir_documento(raiz, "CTe/infCte", "um CT-e")
        return gerar_dacte(extrair_dacte(xml))


class DacteOS:
    """Representação `cteos/dacte_os` — DACTE OS (CT-e OS, modelo 67) em A4 retrato."""

    tipo = TipoRepresentacao(documento="cteos", formato="dacte_os")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.cteos import extrair_dacte_os, gerar_dacte_os

        return gerar_dacte_os(extrair_dacte_os(xml))


class Dabpe:
    """Representação `bpe/dabpe` — DABPE (MOC BP-e 1.00b, Anexo II) em bobina de 80 mm."""

    tipo = TipoRepresentacao(documento="bpe", formato="dabpe")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.bpe import extrair_dabpe, gerar_dabpe

        return gerar_dabpe(extrair_dabpe(xml))


class DanfeCom:
    """Representação `nfcom/danfecom` — DANFE-COM (MOC NFCom, Anexo II v1.00)."""

    tipo = TipoRepresentacao(documento="nfcom", formato="danfecom")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.nfcom import extrair_danfecom, gerar_danfecom

        return gerar_danfecom(extrair_danfecom(xml))


class Danfag:
    """Representação `nfag/danfag` — DANFAG (MOC NFAg, Anexo II v1.02)."""

    tipo = TipoRepresentacao(documento="nfag", formato="danfag")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.nfag import extrair_danfag, gerar_danfag

        return gerar_danfag(extrair_danfag(xml))


class Danfgas:
    """Representação `nfgas/danfgas` — DANFGas (MOC NFGas, Anexo II v1.00a)."""

    tipo = TipoRepresentacao(documento="nfgas", formato="danfgas")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.nfgas import extrair_danfgas, gerar_danfgas

        return gerar_danfgas(extrair_danfgas(xml))


class Dace:
    """Representação `dce/dace` — DACE completa (Manual DC-e, Anexo II §2.5.1)."""

    tipo = TipoRepresentacao(documento="dce", formato="dace")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.dce import extrair_dace, gerar_dace

        return gerar_dace(extrair_dace(xml))


class DaceResumida:
    """Representação `dce/dace_resumida` — DACE sem os itens (Manual DC-e, Anexo II §2.5.2)."""

    tipo = TipoRepresentacao(documento="dce", formato="dace_resumida")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.dce import extrair_dace, gerar_dace

        return gerar_dace(extrair_dace(xml), resumida=True)


class Damdfe:
    """Representação `mdfe/damdfe` — DAMDFE em A4 retrato."""

    tipo = TipoRepresentacao(documento="mdfe", formato="damdfe")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfe.mdfe import extrair_damdfe, gerar_damdfe

        exigir_documento(parse_seguro(xml), "MDFe/infMDFe", "um MDF-e")
        return gerar_damdfe(extrair_damdfe(xml))


class Danfse:
    """Representação `nfse/danfse`, delegando ao gerador do módulo DANFSe."""

    tipo = TipoRepresentacao(documento="nfse", formato="danfse")

    def gerar(self, xml: bytes) -> bytes:
        from app.danfse.parser import parse_danfse
        from app.danfse.render import gerar_danfse

        exigir_documento(parse_seguro(xml), "NFSe/infNFSe", "uma NFS-e")
        return gerar_danfse(parse_danfse(xml))


def registrar_todas() -> None:
    """Registra as representações disponíveis neste pacote."""
    from app.danfe.base import registrar

    registrar(DanfeSimplificado())
    registrar(DanfeA4())
    registrar(EtiquetasVolume())
    registrar(CupomNfce())
    registrar(Dacte())
    registrar(DacteOS())
    registrar(Damdfe())
    registrar(Danfse())
    registrar(Dabpe())
    registrar(DanfeCom())
    registrar(Danfag())
    registrar(Danfgas())
    registrar(Dace())
    registrar(DaceResumida())


__all__ = [
    "ChaveAcesso",
    "DadosNfe",
    "DanfeSimplificado",
    "Danfse",
    "chave_valida",
    "extrair_nfe",
    "gerar_danfe_simplificado",
    "registrar_todas",
]
