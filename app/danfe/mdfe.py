"""DAMDFE — representação impressa do MDF-e, a partir do XML autorizado.

Fonte do leiaute: MOC MDF-e 3.00b, Anexo II (`sources/oficiais/insumos-2026-12-03/mdfe/manuais/`
`MDFe-Anexo-II-Especif-DAMDFE.pdf` e `MOC-MDFe-Anexo-II-DAMDFE-v3.00b.docx`), figura 2.7.1 (modal rodoviário,
emissão normal). Os caminhos do XML são os do `mdfe_v3.00.xsd` e do `mdfeModalRodoviario_v3.00.xsd`
(`src/notasbr/schemas/mdfe-3.00/`).

Campos da figura 2.7.1, e de onde cada um sai:

1. Emitente: `emit/xNome`, endereço (`enderEmit`), município/UF, CEP, CNPJ, IE e RNTRC (`rodo/infANTT/RNTRC`)
2. Modelo, série, número, FL n/N, data e hora de emissão, UF de carregamento e de descarregamento (`ide`)
3. Qtd. CT-e, Qtd. NF-e e peso total (`tot`)
4. Protocolo de autorização, chave de acesso com código de barras CODE-128C e consulta (QR Code de
   `infMDFeSupl/qrCodMDFe`, item 2.3)
5. Veículo: placa e RNTRC de cada veículo — tração e reboques; o RNTRC é o do proprietário (`prop/RNTRC`) quando o
   veículo é de terceiro, senão o do emitente
6. Condutor: CPF e nome
7. Vale-pedágio: responsável (`disp/CNPJPg` ou `CPFPg`), fornecedor (`CNPJForn`) e número do comprovante (`nCompra`)
8. Observações (`infAdic/infCpl`)

O item 2.1 permite campos além do padrão, abaixo dele: o motor imprime também modal, tipo de transportador
(`ide/tpTransp`), percurso, tara e capacidades, e as chaves dos documentos vinculados. **Seguro (`seg`) e produto
predominante (`prodPred`) não aparecem na figura 2.7.1 e não são impressos** — o anexo não os prevê.

O que falta no XML é impresso como ausente, nunca suposto.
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
    TEXTO_MDFE_CONTINGENCIA,
    VERMELHO,
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    data_hora_completa,
    desenhar_avisos,
    mdfe_em_contingencia,
    protocolo_com_data,
    qr_para_imagem,
)
from app.danfe.pagina import ESCURO, ROTULO, Folhas, duas_passadas
from notasbr.xml_util import local, parse_seguro, texto


@dataclass(slots=True)
class DadosDamdfe:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    ambiente: str = ""
    tipo_emissao: str = ""
    tipo_transportador: str = ""
    modal: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""

    uf_inicio: str = ""
    uf_fim: str = ""
    municipios_carregamento: list[str] = field(default_factory=list)
    municipios_descarga: list[str] = field(default_factory=list)
    ufs_percurso: list[str] = field(default_factory=list)

    rntrc: str = ""
    placa: str = ""
    rntrc_tracao: str = ""
    #: (placa, RNTRC) de cada reboque, na ordem do XML.
    reboques: list[tuple[str, str]] = field(default_factory=list)
    #: (responsável, fornecedor, número do comprovante) de cada dispositivo de vale-pedágio.
    vale_pedagio: list[tuple[str, str, str]] = field(default_factory=list)
    tara: str = ""
    capacidade_kg: str = ""
    capacidade_m3: str = ""
    condutores: list[tuple[str, str]] = field(default_factory=list)

    chaves_cte: list[str] = field(default_factory=list)
    chaves_nfe: list[str] = field(default_factory=list)
    qr_code: str = ""
    quantidade_cte: str = ""
    quantidade_nfe: str = ""
    valor_carga: str = ""
    unidade_carga: str = ""
    quantidade_carga: str = ""

    informacoes_adicionais: str = ""
    ausentes: list[str] = field(default_factory=list)


MODAIS = {
    "1": "1-Rodoviário",
    "2": "2-Aéreo",
    "3": "3-Aquaviário",
    "4": "4-Ferroviário",
}

UNIDADES_CARGA = {"01": "KG", "02": "TON"}

#: `tpTransp` (`TTransp`): 1 ETC, 2 TAC, 3 CTC.
TRANSPORTADORES = {"1": "1-ETC", "2": "2-TAC", "3": "3-CTC"}

VEICULO = "MDFe/infMDFe/infModal/rodo/veicTracao"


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
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})", valor)
    if not achado:
        return valor
    ano, mes, dia, hora, minuto = achado.groups()
    return f"{dia}/{mes}/{ano} {hora}:{minuto}"


def extrair_damdfe(xml: bytes | str) -> DadosDamdfe:
    """Extrai os campos do DAMDFE do XML autorizado do MDF-e."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infMDFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[4:] if identificador.startswith("MDFe") else identificador
            break

    # O leiaute 3.00 chama a modalidade de `ide/modal` (`TModalMD`); `modTransp` é do CT-e e nunca vem no MDF-e.
    modal = _procurar(raiz, "MDFe/infMDFe/ide/modal")
    transportador = _procurar(raiz, "MDFe/infMDFe/ide/tpTransp")
    rntrc_emitente = _procurar(raiz, "MDFe/infMDFe/infModal/rodo/infANTT/RNTRC")
    unidade = _procurar(raiz, "MDFe/infMDFe/tot/cUnid")

    dados_mdfe = DadosDamdfe(
        chave=chave,
        protocolo=_procurar(raiz, "protMDFe/infProt/nProt"),
        status=_procurar(raiz, "protMDFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protMDFe/infProt/dhRecbto")),
        numero=_procurar(raiz, "MDFe/infMDFe/ide/nMDF"),
        serie=_procurar(raiz, "MDFe/infMDFe/ide/serie"),
        modelo=_procurar(raiz, "MDFe/infMDFe/ide/mod"),
        emissao=_data(_procurar(raiz, "MDFe/infMDFe/ide/dhEmi")),
        ambiente=_procurar(raiz, "MDFe/infMDFe/ide/tpAmb"),
        tipo_emissao=_procurar(raiz, "MDFe/infMDFe/ide/tpEmis"),
        tipo_transportador=TRANSPORTADORES.get(transportador, transportador),
        modal=MODAIS.get(modal, modal),
        emitente_nome=_procurar(raiz, "MDFe/infMDFe/emit/xNome"),
        emitente_documento=_documento(
            _procurar(raiz, "MDFe/infMDFe/emit/CNPJ") or _procurar(raiz, "MDFe/infMDFe/emit/CPF")
        ),
        emitente_ie=_procurar(raiz, "MDFe/infMDFe/emit/IE"),
        emitente_endereco=", ".join(
            filter(
                None,
                [
                    _procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xLgr"),
                    _procurar(raiz, "MDFe/infMDFe/emit/enderEmit/nro"),
                    _procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xBairro"),
                ],
            )
        ),
        emitente_municipio_uf=" / ".join(
            filter(
                None,
                [
                    _procurar(raiz, "MDFe/infMDFe/emit/enderEmit/xMun"),
                    _procurar(raiz, "MDFe/infMDFe/emit/enderEmit/UF"),
                ],
            )
        ),
        emitente_cep=_procurar(raiz, "MDFe/infMDFe/emit/enderEmit/CEP"),
        uf_inicio=_procurar(raiz, "MDFe/infMDFe/ide/UFIni"),
        uf_fim=_procurar(raiz, "MDFe/infMDFe/ide/UFFim"),
        # No leiaute 3.00b o veículo de tração fica em `rodo/veicTracao`; o caminho antigo, direto
        # em `rodo`, é mantido porque o construtor de teste legado e emissores antigos o usam.
        rntrc=rntrc_emitente,
        rntrc_tracao=_procurar(raiz, f"{VEICULO}/prop/RNTRC") or rntrc_emitente,
        qr_code=_procurar(raiz, "MDFe/infMDFeSupl/qrCodMDFe", "infMDFeSupl/qrCodMDFe"),
        placa=_procurar(raiz, f"{VEICULO}/placa", "MDFe/infMDFe/infModal/rodo/placa"),
        tara=_procurar(raiz, f"{VEICULO}/tara", "MDFe/infMDFe/infModal/rodo/tara"),
        capacidade_kg=_procurar(raiz, f"{VEICULO}/capKG", "MDFe/infMDFe/infModal/rodo/capKG"),
        capacidade_m3=_procurar(raiz, f"{VEICULO}/capM3", "MDFe/infMDFe/infModal/rodo/capM3"),
        quantidade_cte=_procurar(raiz, "MDFe/infMDFe/tot/qCTe"),
        quantidade_nfe=_procurar(raiz, "MDFe/infMDFe/tot/qNFe"),
        valor_carga=_moeda(_procurar(raiz, "MDFe/infMDFe/tot/vCarga")),
        unidade_carga=UNIDADES_CARGA.get(unidade, unidade),
        quantidade_carga=_procurar(raiz, "MDFe/infMDFe/tot/qCarga"),
        informacoes_adicionais=_procurar(raiz, "MDFe/infMDFe/infAdic/infCpl"),
    )

    # Municípios de carregamento e descarga, UFs de percurso e chaves de CT-e.
    # A ordem do documento é preservada: é a ordem de conferência da rota.
    for elemento in raiz.iter():
        tag = local(elemento.tag)
        if tag == "infMunCarrega":
            nome = _procurar(elemento, "xMunCarrega")
            if nome:
                dados_mdfe.municipios_carregamento.append(nome)
        elif tag == "infMunDescarga":
            nome = _procurar(elemento, "xMunDescarga")
            if nome:
                dados_mdfe.municipios_descarga.append(nome)
        elif tag == "infPercurso":
            # `infPercurso/UFPer` (mdfeTiposBasico_v3.00.xsd).
            uf = _procurar(elemento, "UFPer")
            if uf:
                dados_mdfe.ufs_percurso.append(uf)
        elif tag == "infCTe":
            chave_cte = _procurar(elemento, "chCTe")
            if chave_cte:
                dados_mdfe.chaves_cte.append(chave_cte)
        elif tag == "infNFe":
            chave_nfe = _procurar(elemento, "chNFe")
            if chave_nfe:
                dados_mdfe.chaves_nfe.append(chave_nfe)
        elif tag == "veicReboque":
            placa_reboque = _procurar(elemento, "placa")
            if placa_reboque:
                dados_mdfe.reboques.append(
                    (placa_reboque, _procurar(elemento, "prop/RNTRC") or rntrc_emitente)
                )
        elif tag == "disp":
            fornecedor = _procurar(elemento, "CNPJForn")
            if fornecedor:
                responsavel = _procurar(elemento, "CNPJPg") or _procurar(elemento, "CPFPg")
                dados_mdfe.vale_pedagio.append(
                    (
                        _documento(responsavel),
                        _documento(fornecedor),
                        _procurar(elemento, "nCompra"),
                    )
                )
        elif tag == "condutor":
            nome_condutor = _procurar(elemento, "xNome")
            if nome_condutor:
                dados_mdfe.condutores.append(
                    (nome_condutor, _documento(_procurar(elemento, "CPF")))
                )

    obrigatorios = {
        "chave": dados_mdfe.chave,
        "numero": dados_mdfe.numero,
        "emitente_nome": dados_mdfe.emitente_nome,
        "uf_inicio": dados_mdfe.uf_inicio,
        "valor_carga": dados_mdfe.valor_carga,
        "protocolo": dados_mdfe.protocolo,
    }
    dados_mdfe.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return dados_mdfe


def _cabecalho(f: Folhas, dados: DadosDamdfe) -> float:
    """Cabeçalho repetido em cada folha, com "FL n/N" (figura 2.7.1 do Anexo II)."""
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    pdf.setFont("Helvetica-Bold", 12)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DAMDFE")
    pdf.setFont("Helvetica", 6.6)
    pdf.drawString(
        margem,
        y - 4 * mm,
        "Documento Auxiliar do Manifesto Eletrônico de Documentos Fiscais — "
        "o XML autorizado prevalece sobre este impresso",
    )
    pdf.setFont("Helvetica-Bold", 8)
    pdf.drawRightString(
        f.largura - margem, y, f"MDF-e {dados.numero}  Série {dados.serie}  Modelo {dados.modelo}"
    )
    pdf.setFont("Helvetica", 7)
    pdf.drawRightString(f.largura - margem, y - 4 * mm, f"{dados.modal}   {dados.emissao}")
    pdf.setFont("Helvetica-Bold", 7)
    pdf.drawRightString(f.largura - margem, y - 8 * mm, f"FL {f.folha}/{f.total}")
    # Homologação, documento sem protocolo ou com uso não autorizado: marca de "sem valor fiscal".
    desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal(
            "mdfe",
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
    # Off-line sem protocolo: "EMISSÃO EM CONTINGÊNCIA" "no local destinado a impressão do Protocolo de
    # Autorização" (MOC MDF-e 3.00b Anexo II §2.4).
    if mdfe_em_contingencia("mdfe", dados.tipo_emissao, dados.protocolo):
        pdf.setFillColor(VERMELHO)
        pdf.drawString(margem + 170 * mm, y, TEXTO_MDFE_CONTINGENCIA)
        pdf.setFillColor(ESCURO)
    else:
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
        pdf.setFont("Helvetica-Bold", 7)
        pdf.setFillColor(ESCURO)
        identificacao = [
            f"EMITENTE {dados.emitente_nome}",
            f"CNPJ/CPF {dados.emitente_documento}" if dados.emitente_documento else "",
            f"IE {dados.emitente_ie}" if dados.emitente_ie else "",
        ]
        pdf.drawString(margem, y, "   ".join(filter(None, identificacao))[:210])
        y -= 5 * mm
    return y


def _rodape(f: Folhas, dados: DadosDamdfe) -> None:
    pdf = f.pdf
    pdf.setFont("Helvetica", 5.8)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado localmente por open_notas_br a partir do XML (MOC MDF-e 3.00b, Anexo II, fig. 2.7.1); "
        "o XML autorizado prevalece.",
    )
    if dados.ausentes:
        pdf.drawString(
            f.margem,
            2.5 * mm,
            f"Campos não encontrados no XML: {', '.join(dados.ausentes)}",
        )


def _rotulado(rotulo: str, valor: str) -> str:
    return f"{rotulo} {valor}" if valor else ""


def _junto(*partes: str) -> str:
    return "   ".join(parte for parte in partes if parte)


def _quadros(f: Folhas, dados: DadosDamdfe) -> None:
    f.bloco(
        "EMITENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ/CPF", dados.emitente_documento),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("RNTRC", dados.rntrc),
            ("ENDEREÇO", dados.emitente_endereco),
            (
                "MUNICÍPIO/UF",
                _junto(dados.emitente_municipio_uf, _rotulado("CEP", dados.emitente_cep)),
            ),
        ],
    )
    f.bloco(
        "PERCURSO",
        [
            ("UF DE INÍCIO", dados.uf_inicio),
            ("UF DE FIM", dados.uf_fim),
            ("CARREGAMENTO", ", ".join(dados.municipios_carregamento) or "não informado"),
            ("DESCARGA", ", ".join(dados.municipios_descarga) or "não informado"),
            ("UFs DO PERCURSO", ", ".join(dados.ufs_percurso) or "não informado"),
        ],
    )
    f.bloco(
        "MODAL RODOVIÁRIO",
        [
            ("PLACA DO VEÍCULO", _junto(dados.placa, _rotulado("RNTRC", dados.rntrc_tracao))),
            *[
                ("REBOQUE", _junto(placa, _rotulado("RNTRC", rntrc)))
                for placa, rntrc in dados.reboques
            ],
            ("TARA (kg)", dados.tara),
            ("CAPACIDADE (kg)", dados.capacidade_kg),
            ("CAPACIDADE (m³)", dados.capacidade_m3),
            ("TIPO DO TRANSPORTADOR", dados.tipo_transportador),
            *[("CONDUTOR", " ".join(filter(None, [cpf, nome]))) for nome, cpf in dados.condutores],
            # Vale-pedágio (fig. 2.7.1): responsável / fornecedor / número do comprovante, um por dispositivo.
            *[
                ("VALE-PEDÁGIO", " / ".join(valor or "—" for valor in dispositivo))
                for dispositivo in dados.vale_pedagio
            ],
        ],
    )
    f.bloco(
        "DOCUMENTOS VINCULADOS E TOTAIS",
        [
            ("QUANTIDADE DE CT-e", dados.quantidade_cte),
            ("QUANTIDADE DE NF-e", dados.quantidade_nfe),
            ("VALOR DA CARGA", dados.valor_carga),
            ("PESO DA CARGA", f"{dados.quantidade_carga} {dados.unidade_carga}".strip()),
            ("CHAVES DOS CT-e", ", ".join(dados.chaves_cte) or "nenhuma chave no XML"),
            ("CHAVES DAS NF-e", ", ".join(dados.chaves_nfe)),
        ],
    )
    if dados.informacoes_adicionais:
        f.bloco(
            "INFORMAÇÕES COMPLEMENTARES",
            [("OBSERVAÇÕES", dados.informacoes_adicionais)],
        )
    # QR Code gerado do conteúdo exato de `infMDFeSupl/qrCodMDFe` (item 2.3 do Anexo II).
    qr = qr_para_imagem(dados.qr_code)
    if qr is not None:
        f.imagem("QR CODE DE CONSULTA", qr)
    else:
        f.bloco(
            "QR CODE DE CONSULTA",
            [("QR CODE", "não presente no XML autorizado (infMDFeSupl/qrCodMDFe)")],
        )


def gerar_damdfe(dados: DadosDamdfe) -> bytes:
    """Gera o DAMDFE em PDF (A4 paisagem), com quantas folhas forem necessárias."""

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DAMDFE {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, dados),
            rodape=lambda f: _rodape(f, dados),
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)
