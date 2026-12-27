"""DANFE A4 a partir do XML autorizado da NF-e.

Cobre os blocos que a representação impressa precisa para conferência:

1. Emitente (identificação, endereço, IE, IE do substituto tributário, telefone)
2. Destinatário/remetente
3. Fatura/duplicatas (quando a NF-e tem `cobr`)
4. Cálculo do imposto
5. Transportador, veículo e volumes
6. Dados dos produtos/serviços (itens), com as colunas que o MOC 7.0 Anexo II item 3.1.7 não
   deixa suprimir: código, descrição, NCM, CST/CSOSN, CFOP, unidade, quantidade, valor unitário,
   valor total, base de cálculo, valor e alíquota do ICMS
7. Cálculo do ISSQN (quando a NF-e tem `ISSQNtot`)
8. Dados adicionais (`infAdFisco` e `infCpl`)
9. "Total do IBS/CBS/IS" logo depois do cálculo do imposto, quando a NF-e tem `IBSCBSTot` ou `ISTot` (NT 2026.010
   v1.10, item 4.1: CBS, IBS UF, IBS Município, IS, IBS/CBS monofásicos e por retenção)

"VALOR TOTAL DA NOTA" é o `vNFTot` quando informado e o `vNF` quando não (NT 2026.010 v1.10, item 4.11: enquanto o
`vNFTot` for facultativo, o total exibido coincide com ele quando informado). O resto da NT 2026.010 (campos do
emitente, colunas de IBS/CBS/IS por item com as regras de monofásico e Ad Rem dos itens 4.4 e 4.5, quadros
facultativos, QR Code no modelo 55, e os valores comerciais transitórios dos itens 4.8 a 4.10, que não estão no XML)
**não** está implementado: pendência nomeada em `docs/REFERENCIAS.md`.

Paginação (Anexo II itens 3.5 e 3.10.2): o que não cabe numa folha continua na seguinte, com o
cabeçalho repetido, "FOLHA n/N" e o cabeçalho do quadro de produtos; nenhum item é cortado.

Não implementa: modais específicos (combustível, medicamento, veículos), código
de barras do protocolo em Code128 do padrão oficial. O leiaute exato (medidas, posições, fontes) é **[A VALIDAR]** contra o
Manual de Orientação do Contribuinte vigente — o que existe aqui é o conteúdo
completo em layout legível e estável, não uma réplica homologada.

Regra do produto: **todo campo sai do XML**. O que não estiver no XML imprime
vazio e é listado no rodapé, para ninguém supor valor.
"""

from __future__ import annotations

import re
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

from app.core.ufs import UfDesconhecida, codigo_de
from app.danfe.comum import (
    ALTURA_CODIGO,
    ROTULO_DADOS_DA_NFE,
    ROTULO_PROTOCOLO_EPEC,
    TIPO_EMISSAO_FSDA,
    ZONA_AVISO_PAISAGEM,
    avisos_sem_valor_fiscal,
    chave_em_blocos,
    contingencia_atual,
    data_hora_completa,
    desenhar_avisos,
    desenhar_codigo_da_chave,
    epec_registrado,
    fsda_em_contingencia,
    protocolo_com_data,
)
from app.danfe.pagina import CINZA, ESCURO, LINHA, ROTULO, Folhas, duas_passadas
from notasbr.cadastros import formatar_documento
from notasbr.chave import dv_modulo11
from notasbr.xml_util import local, parse_seguro, texto


@dataclass(slots=True)
class ItemNfe:
    codigo: str = ""
    descricao: str = ""
    ncm: str = ""
    cfop: str = ""
    unidade: str = ""
    quantidade: str = ""
    valor_unitario: str = ""
    valor_total: str = ""
    cst: str = ""
    base_icms: str = ""
    valor_icms: str = ""
    aliquota_icms: str = ""
    informacoes_adicionais: str = ""


@dataclass(slots=True)
class DadosDanfeA4:
    chave: str = ""
    protocolo: str = ""
    status: str = ""
    data_autorizacao: str = ""
    numero: str = ""
    serie: str = ""
    modelo: str = ""
    emissao: str = ""
    saida: str = ""
    operacao: str = ""
    natureza: str = ""
    tipo_emissao: str = ""
    #: "Dados da NF-e" (36 posições), só na FS-DA ainda sem autorização (Anexo II §3.9.2).
    dados_da_nfe: str = ""
    ambiente: str = ""

    emitente_nome: str = ""
    emitente_documento: str = ""
    emitente_ie: str = ""
    emitente_ie_st: str = ""
    emitente_endereco: str = ""
    emitente_municipio_uf: str = ""
    emitente_cep: str = ""
    emitente_telefone: str = ""

    destinatario_nome: str = ""
    destinatario_documento: str = ""
    destinatario_ie: str = ""
    destinatario_endereco: str = ""
    destinatario_municipio_uf: str = ""
    destinatario_cep: str = ""
    destinatario_telefone: str = ""

    base_icms: str = ""
    valor_icms: str = ""
    base_icms_st: str = ""
    valor_icms_st: str = ""
    valor_produtos: str = ""
    valor_frete: str = ""
    valor_seguro: str = ""
    valor_desconto: str = ""
    valor_outras: str = ""
    valor_ipi: str = ""
    valor_total: str = ""

    #: NT 2026.010 v1.10, item 4.1 ("Total do IBS/CBS/IS"): rótulo impresso → valor.
    totais_rtc: list[tuple[str, str]] = field(default_factory=list)

    transportador_nome: str = ""
    transportador_documento: str = ""
    transportador_ie: str = ""
    transportador_endereco: str = ""
    transportador_municipio_uf: str = ""
    modalidade_frete: str = ""
    veiculo_antt: str = ""
    veiculo_placa: str = ""
    veiculo_uf: str = ""
    volumes: list[dict[str, str]] = field(default_factory=list)

    fatura: str = ""
    duplicatas: list[str] = field(default_factory=list)

    issqn_inscricao_municipal: str = ""
    issqn_valor_servicos: str = ""
    issqn_base: str = ""
    issqn_valor: str = ""

    informacoes_adicionais: str = ""
    itens: list[ItemNfe] = field(default_factory=list)
    ausentes: list[str] = field(default_factory=list)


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


def _data(valor: str) -> str:
    achado = re.match(r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})", valor)
    if not achado:
        return valor
    ano, mes, dia, hora, minuto = achado.groups()
    return f"{dia}/{mes}/{ano} {hora}:{minuto}"


def _documento(valor: str) -> str:
    return formatar_documento(valor)


def _endereco(raiz, prefixo: str) -> tuple[str, str, str]:
    partes = []
    for campo in ("xLgr", "nro", "xCpl", "xBairro"):
        valor = _procurar(raiz, f"{prefixo}/{campo}")
        if valor:
            partes.append(valor)
    municipio = _procurar(raiz, f"{prefixo}/xMun")
    uf = _procurar(raiz, f"{prefixo}/UF")
    municipio_uf = f"{municipio}/{uf}" if municipio or uf else ""
    cep = _procurar(raiz, f"{prefixo}/CEP")
    if len(re.sub(r"[^0-9]", "", cep)) == 8:
        digitos = re.sub(r"[^0-9]", "", cep)
        cep = f"{digitos[:5]}-{digitos[5:]}"
    return ", ".join(partes), municipio_uf, cep


def _preencher_icms(item: ItemNfe, det) -> None:
    """CST/CSOSN, base, valor e alíquota do ICMS do item (N11 a N17), de qualquer `ICMSxx`.

    A origem (`orig`) vem antes do CST na coluna, como no leiaute do DANFE (item 3.1.7 do Anexo II).
    """
    grupo = next(
        (g for e in det.iter() if local(e.tag) == "ICMS" for g in e),
        None,
    )
    if grupo is None:
        return
    situacao = _procurar(grupo, "CST") or _procurar(grupo, "CSOSN")
    item.cst = f"{_procurar(grupo, 'orig')}{situacao}"
    item.base_icms = _moeda(_procurar(grupo, "vBC"))
    item.valor_icms = _moeda(_procurar(grupo, "vICMS"))
    item.aliquota_icms = _moeda(_procurar(grupo, "pICMS"))


#: NT 2026.010 v1.10, item 4.1: campo impresso e tag do total, na ordem da tabela da NT.
TOTAIS_RTC = (
    ("VALOR DA CBS", "IBSCBSTot/gCBS/vCBS"),
    ("VALOR DO IBS UF", "IBSCBSTot/gIBS/gIBSUF/vIBSUF"),
    ("VALOR DO IBS MUNICÍPIO", "IBSCBSTot/gIBS/gIBSMun/vIBSMun"),
    ("VALOR DO IMPOSTO SELETIVO", "ISTot/vIS"),
    ("VALOR DO IBS MONOFÁSICO", "IBSCBSTot/gMono/vIBSMono"),
    ("VALOR DA CBS MONOFÁSICA", "IBSCBSTot/gMono/vCBSMono"),
    ("VALOR DO IBS MONOFÁSICO POR RETENÇÃO", "IBSCBSTot/gMono/vIBSMonoReten"),
    ("VALOR DA CBS MONOFÁSICA POR RETENÇÃO", "IBSCBSTot/gMono/vCBSMonoReten"),
)


def _totais_rtc(raiz) -> list[tuple[str, str]]:
    """Bloco "Total do IBS/CBS/IS" (NT 2026.010 v1.10, 4.1): só os totais que existem no XML."""
    return [
        (rotulo, _moeda(valor))
        for rotulo, tag in TOTAIS_RTC
        if (valor := _procurar(raiz, f"NFe/infNFe/total/{tag}"))
    ]


def _fatura(raiz) -> str:
    """Fatura da cobrança (`cobr/fat`): número, valor original, desconto e valor líquido."""
    partes = []
    for rotulo, campo in (
        ("Nº", "nFat"),
        ("valor original", "vOrig"),
        ("desconto", "vDesc"),
        ("valor líquido", "vLiq"),
    ):
        valor = _procurar(raiz, f"NFe/infNFe/cobr/fat/{campo}")
        if valor:
            partes.append(f"{rotulo} {valor if campo == 'nFat' else _moeda(valor)}")
    return "; ".join(partes)


def _duplicatas(raiz) -> list[str]:
    """Duplicatas (`cobr/dup`): número, vencimento e valor, na ordem do XML."""
    duplicatas = []
    for elemento in raiz.iter():
        if local(elemento.tag) != "dup":
            continue
        vencimento = _procurar(elemento, "dVenc")
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", vencimento):
            vencimento = f"{vencimento[8:]}/{vencimento[5:7]}/{vencimento[:4]}"
        duplicatas.append(
            " ".join(
                filter(
                    None,
                    [
                        _procurar(elemento, "nDup"),
                        vencimento,
                        _moeda(_procurar(elemento, "vDup")),
                    ],
                )
            )
        )
    return duplicatas


#: Nome da modalidade de contingência por `tpEmis` (MOC 7.0 Anexo III §2.1).
MODALIDADES_CONTINGENCIA = {"4": "EPEC", "5": "FS-DA", "6": "SVC-AN", "7": "SVC-RS"}


def _dados_da_nfe(raiz) -> str:
    """Código de Barras Adicional "Dados da NF-e" do DANFE em FS-DA: 36 posições (MOC 7.0 Anexo II §3.9.2)."""
    inf = "NFe/infNFe"
    uf = _procurar(raiz, f"{inf}/dest/enderDest/UF")
    exterior = uf in ("", "EX")
    documento = _procurar(raiz, f"{inf}/dest/CNPJ") or _procurar(raiz, f"{inf}/dest/CPF")
    total = f"{inf}/total/ICMSTot"

    def valor(tag: str) -> Decimal:
        return Decimal(_procurar(raiz, f"{total}/{tag}") or "0")

    dados = "".join(
        (
            "99" if exterior else codigo_de(uf),
            TIPO_EMISSAO_FSDA,
            ("" if exterior else documento).zfill(14),
            f"{int(valor('vNF') * 100):014d}",
            "1" if valor("vICMS") > 0 else "2",
            "1" if valor("vST") > 0 else "2",
            _procurar(raiz, f"{inf}/ide/dhEmi")[8:10],
        )
    )
    return dados + dv_modulo11(dados)


def _contingencia(raiz) -> str:
    """`dhCont` e `xJust` impressos no DANFE: "também devem ser impressos no DANFE" (Anexo III §2.1.3.5) e, no
    EPEC, "o motivo e a hora da entrada em contingência" (MOC 7.0 §3.3.4)."""
    inicio = _procurar(raiz, "NFe/infNFe/ide/dhCont")
    if not inicio:
        return ""
    tipo = _procurar(raiz, "NFe/infNFe/ide/tpEmis")
    nome = MODALIDADES_CONTINGENCIA.get(tipo, f"tpEmis {tipo}")
    motivo = _procurar(raiz, "NFe/infNFe/ide/xJust")
    return f"Emitida em contingência {nome} desde {data_hora_completa(inicio)}. Motivo: {motivo}."


def _informacoes_complementares(raiz) -> str:
    """`infAdFisco` e `infCpl` (item 3.1.8) e o ICMS desonerado, que o item 3.10.5 manda copiar."""
    partes = [
        _contingencia(raiz),
        _procurar(raiz, "NFe/infNFe/infAdic/infAdFisco"),
        _procurar(raiz, "NFe/infNFe/infAdic/infCpl"),
    ]
    desonerado = _procurar(raiz, "NFe/infNFe/total/ICMSTot/vICMSDeson")
    try:
        if Decimal(desonerado) > 0:
            partes.append(f"Valor do ICMS desonerado: {_moeda(desonerado)}")
    except InvalidOperation:
        pass
    return " ".join(filter(None, partes))


MODALIDADES_FRETE = {
    "0": "0-Contratação do Frete por conta do Remetente (CIF)",
    "1": "1-Contratação do Frete por conta do Destinatário (FOB)",
    "2": "2-Contratação do Frete por conta de Terceiros",
    "3": "3-Transporte Próprio por conta do Remetente",
    "4": "4-Transporte Próprio por conta do Destinatário",
    "9": "9-Sem Ocorrência de Transporte",
}


def extrair_danfe_a4(xml: bytes | str) -> DadosDanfeA4:
    """Extrai os campos do DANFE A4 do XML autorizado."""
    dados = xml.encode("utf-8") if isinstance(xml, str) else xml
    raiz = parse_seguro(dados)

    chave = ""
    for elemento in raiz.iter():
        if local(elemento.tag) == "infNFe":
            identificador = elemento.get("Id") or ""
            chave = identificador[3:] if identificador.startswith("NFe") else identificador
            break

    emitente_endereco, emitente_municipio_uf, emitente_cep = _endereco(
        raiz, "NFe/infNFe/emit/enderEmit"
    )
    destinatario_endereco, destinatario_municipio_uf, destinatario_cep = _endereco(
        raiz, "NFe/infNFe/dest/enderDest"
    )
    # No leiaute 4.00 a transportadora traz `xEnder`, `xMun` e `UF` direto em `transporta`
    # (X03-X10); não existe grupo `enderTransporta`.
    transportador_endereco = _procurar(raiz, "NFe/infNFe/transp/transporta/xEnder")
    transportador_municipio = _procurar(raiz, "NFe/infNFe/transp/transporta/xMun")
    transportador_uf = _procurar(raiz, "NFe/infNFe/transp/transporta/UF")
    transportador_municipio_uf = (
        f"{transportador_municipio}/{transportador_uf}"
        if transportador_municipio or transportador_uf
        else ""
    )

    modalidade = _procurar(raiz, "NFe/infNFe/transp/modFrete")

    nota = DadosDanfeA4(
        chave=chave,
        protocolo=_procurar(raiz, "protNFe/infProt/nProt"),
        status=_procurar(raiz, "protNFe/infProt/cStat"),
        data_autorizacao=data_hora_completa(_procurar(raiz, "protNFe/infProt/dhRecbto")),
        numero=_procurar(raiz, "NFe/infNFe/ide/nNF"),
        serie=_procurar(raiz, "NFe/infNFe/ide/serie"),
        modelo=_procurar(raiz, "NFe/infNFe/ide/mod"),
        emissao=_data(_procurar(raiz, "NFe/infNFe/ide/dhEmi")),
        saida=_data(_procurar(raiz, "NFe/infNFe/ide/dhSaiEnt")),
        operacao="1-SAÍDA"
        if (_procurar(raiz, "NFe/infNFe/ide/tpNF") or "1") == "1"
        else "0-ENTRADA",
        natureza=_procurar(raiz, "NFe/infNFe/ide/natOp"),
        tipo_emissao=_procurar(raiz, "NFe/infNFe/ide/tpEmis"),
        ambiente=_procurar(raiz, "NFe/infNFe/ide/tpAmb"),
        emitente_nome=_procurar(raiz, "NFe/infNFe/emit/xNome"),
        emitente_documento=_documento(
            _procurar(raiz, "NFe/infNFe/emit/CNPJ") or _procurar(raiz, "NFe/infNFe/emit/CPF")
        ),
        emitente_ie=_procurar(raiz, "NFe/infNFe/emit/IE"),
        emitente_ie_st=_procurar(raiz, "NFe/infNFe/emit/IEST"),
        emitente_endereco=emitente_endereco,
        emitente_municipio_uf=emitente_municipio_uf,
        emitente_cep=emitente_cep,
        emitente_telefone=_procurar(raiz, "NFe/infNFe/emit/enderEmit/fone"),
        destinatario_nome=_procurar(raiz, "NFe/infNFe/dest/xNome"),
        destinatario_documento=_documento(
            _procurar(raiz, "NFe/infNFe/dest/CNPJ") or _procurar(raiz, "NFe/infNFe/dest/CPF")
        ),
        destinatario_ie=_procurar(raiz, "NFe/infNFe/dest/IE"),
        destinatario_endereco=destinatario_endereco,
        destinatario_municipio_uf=destinatario_municipio_uf,
        destinatario_cep=destinatario_cep,
        destinatario_telefone=_procurar(raiz, "NFe/infNFe/dest/enderDest/fone"),
        base_icms=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vBC")),
        valor_icms=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vICMS")),
        base_icms_st=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vBCST")),
        valor_icms_st=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vST")),
        valor_produtos=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vProd")),
        valor_frete=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vFrete")),
        valor_seguro=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vSeg")),
        valor_desconto=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vDesc")),
        valor_outras=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vOutro")),
        valor_ipi=_moeda(_procurar(raiz, "NFe/infNFe/total/ICMSTot/vIPI")),
        valor_total=_moeda(
            _procurar(raiz, "NFe/infNFe/total/vNFTot", "NFe/infNFe/total/ICMSTot/vNF")
        ),
        totais_rtc=_totais_rtc(raiz),
        transportador_nome=_procurar(raiz, "NFe/infNFe/transp/transporta/xNome"),
        transportador_documento=_documento(
            _procurar(raiz, "NFe/infNFe/transp/transporta/CNPJ")
            or _procurar(raiz, "NFe/infNFe/transp/transporta/CPF")
        ),
        transportador_ie=_procurar(raiz, "NFe/infNFe/transp/transporta/IE"),
        transportador_endereco=transportador_endereco,
        transportador_municipio_uf=transportador_municipio_uf,
        modalidade_frete=MODALIDADES_FRETE.get(modalidade, modalidade),
        veiculo_antt=_procurar(raiz, "NFe/infNFe/transp/veicTransp/RNTC"),
        veiculo_placa=_procurar(raiz, "NFe/infNFe/transp/veicTransp/placa"),
        veiculo_uf=_procurar(raiz, "NFe/infNFe/transp/veicTransp/UF"),
        fatura=_fatura(raiz),
        issqn_inscricao_municipal=_procurar(raiz, "NFe/infNFe/emit/IM"),
        issqn_valor_servicos=_moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vServ")),
        issqn_base=_moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vBC")),
        issqn_valor=_moeda(_procurar(raiz, "NFe/infNFe/total/ISSQNtot/vISS")),
        informacoes_adicionais=_informacoes_complementares(raiz),
    )
    nota.duplicatas = _duplicatas(raiz)

    # Itens
    for det in raiz.iter():
        if local(det.tag) != "det":
            continue
        item = ItemNfe(
            codigo=_procurar(det, "prod/cProd"),
            descricao=_procurar(det, "prod/xProd"),
            ncm=_procurar(det, "prod/NCM"),
            cfop=_procurar(det, "prod/CFOP"),
            unidade=_procurar(det, "prod/uCom"),
            quantidade=_procurar(det, "prod/qCom"),
            valor_unitario=_moeda(_procurar(det, "prod/vUnCom")),
            valor_total=_moeda(_procurar(det, "prod/vProd")),
            informacoes_adicionais=_procurar(det, "infAdProd"),
        )
        _preencher_icms(item, det)
        nota.itens.append(item)

    # Volumes
    for vol in raiz.iter():
        if local(vol.tag) != "vol":
            continue
        nota.volumes.append(
            {
                "quantidade": _procurar(vol, "qVol"),
                "especie": _procurar(vol, "esp"),
                "marca": _procurar(vol, "marca"),
                "peso_liquido": _procurar(vol, "pesoL"),
                "peso_bruto": _procurar(vol, "pesoB"),
                "numeracao": _procurar(vol, "nVol"),
            }
        )

    if fsda_em_contingencia("nfe", nota.tipo_emissao, nota.protocolo):
        # XML fora do leiaute (UF ou valor ilegível): o campo fica vazio e entra nos ausentes, como os outros.
        with suppress(UfDesconhecida, InvalidOperation):
            nota.dados_da_nfe = _dados_da_nfe(raiz)
    obrigatorios = {
        "chave": nota.chave,
        "numero": nota.numero,
        "emitente_nome": nota.emitente_nome,
        "destinatario_nome": nota.destinatario_nome,
        "valor_total": nota.valor_total,
        # Com EPEC registrado, o campo 2 traz o protocolo do EPEC (Anexo II §3.9.3): não falta nada.
        "protocolo": nota.protocolo
        or ("EPEC" if epec_registrado("nfe", nota.tipo_emissao, nota.protocolo) else "")
        or nota.dados_da_nfe,
    }
    nota.ausentes = [campo for campo, valor in obrigatorios.items() if not valor]
    return nota


#: MOC 7.0 Anexo II, item 3.7: "Todos os caracteres deverão estar impressos na fonte Times New
#: Roman ou na fonte Courier New". `Times-Roman` e `Times-Bold` são as fontes-base do PDF (não
#: precisam de arquivo de fonte) equivalentes à Times New Roman.
NORMAL = "Times-Roman"
NEGRITO = "Times-Bold"

TEXTO_AUTENTICIDADE = (
    "Consulta de autenticidade no portal nacional da NF-e www.nfe.fazenda.gov.br/portal "
    "ou no site da Sefaz Autorizadora"
)
#: Campo 1 do DANFE com EPEC (MOC 7.0 Anexo II §3.9.3).
TEXTO_AUTENTICIDADE_EPEC = (
    "Consulta de autenticidade no portal da NF-e www.nfe.fazenda.gov.br/portal"
)

#: (rótulo, largura em mm, campo). Ordem e conjunto do item 3.1.7 do Anexo II; as colunas opcionais
#: (desconto, ICMS ST, IPI) o manual deixa suprimir. Somam 277 mm dos 281 mm úteis da folha.
COLUNAS = [
    ("CÓDIGO", 22, "codigo"),
    ("DESCRIÇÃO", 96, "descricao"),
    ("NCM", 16, "ncm"),
    ("CST/CSOSN", 17, "cst"),
    ("CFOP", 11, "cfop"),
    ("UN", 9, "unidade"),
    ("QTD", 16, "quantidade"),
    ("V. UNIT", 18, "valor_unitario"),
    ("V. TOTAL", 20, "valor_total"),
    ("B.CÁLC. ICMS", 20, "base_icms"),
    ("VALOR ICMS", 18, "valor_icms"),
    ("ALÍQ. ICMS", 14, "aliquota_icms"),
]
ALTURA_ITEM = 3.4 * mm
#: Campos lado a lado nos quadros: com um por linha, a nota de um item passava de uma folha.
COLUNAS_DO_QUADRO = 3


def _cabecalho(f: Folhas, dados: DadosDanfeA4) -> float:
    """Cabeçalho repetido em cada folha (item 3.5) com os corpos mínimos do item 3.7.4."""
    pdf, margem = f.pdf, f.margem
    y = f.altura - margem
    direita = f.largura - margem
    pdf.setFont(NEGRITO, 12)  # "DANFE": negrito, no mínimo 12 pt
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem, y, "DANFE")
    pdf.setFont(NEGRITO, 8)  # identificação do documento: no mínimo 8 pt
    pdf.drawString(margem, y - 4.5 * mm, "DOCUMENTO AUXILIAR DA NOTA FISCAL ELETRÔNICA")
    pdf.setFont(NORMAL, 8)
    pdf.drawString(margem, y - 8.5 * mm, "O XML autorizado prevalece sobre este impresso")
    # Número, série, operação e folha: negrito, no mínimo 10 pt.
    pdf.setFont(NEGRITO, 10)
    pdf.drawRightString(
        direita, y, f"NF-e {dados.numero}  Série {dados.serie}  Modelo {dados.modelo}"
    )
    pdf.drawRightString(direita, y - 4.5 * mm, f"Operação {dados.operacao}")
    pdf.drawRightString(direita, y - 9 * mm, f"FOLHA {f.folha:02d}/{f.total:02d}")
    pdf.setFont(NORMAL, 8)
    pdf.drawRightString(direita, y - 13 * mm, f"Emissão {dados.emissao}")
    # Homologação, documento sem protocolo ou com uso não autorizado: marca de "sem valor fiscal".
    desenhar_avisos(
        pdf,
        avisos_sem_valor_fiscal(
            "nfe",
            dados.ambiente,
            dados.protocolo,
            tipo_emissao=dados.tipo_emissao,
            status=dados.status,
        ),
        x_inicio=ZONA_AVISO_PAISAGEM[0],
        x_fim=ZONA_AVISO_PAISAGEM[1],
        y=y,
        tamanho_maximo=10,
        fonte=NEGRITO,
    )
    y -= 17 * mm

    pdf.setFont(NORMAL, 6)
    pdf.setFillColor(ROTULO)
    pdf.drawString(margem, y, "CHAVE DE ACESSO")
    pdf.setFont(NEGRITO, 10)  # chave: negrito (item 3.7.5)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem + 22 * mm, y, chave_em_blocos(dados.chave) or "—")
    pdf.setFont(NORMAL, 6)
    pdf.setFillColor(ROTULO)
    com_epec = epec_registrado("nfe", dados.tipo_emissao, dados.protocolo)
    if com_epec:
        # Campo 2 do DANFE com EPEC: número, data e hora do protocolo do evento (Anexo II §3.9.3).
        info = contingencia_atual()
        rotulo, protocolo = (
            ROTULO_PROTOCOLO_EPEC,
            protocolo_com_data(info.epec_protocolo, info.epec_data),
        )
    elif dados.dados_da_nfe:
        # Campos 1 e 2 do DANFE em FS-DA: o segundo código de barras e os mesmos 36 dígitos em blocos (Anexo II §3.9.2).
        rotulo, protocolo = ROTULO_DADOS_DA_NFE, chave_em_blocos(dados.dados_da_nfe)
        desenhar_codigo_da_chave(
            pdf, dados.dados_da_nfe, margem + 150 * mm, y - 5.5 * mm, ALTURA_CODIGO
        )
    else:
        rotulo = "PROTOCOLO DE AUTORIZAÇÃO DE USO"
        protocolo = protocolo_com_data(dados.protocolo, dados.data_autorizacao)
    pdf.drawString(margem + 150 * mm, y, rotulo)
    pdf.setFont(NEGRITO, 10)
    pdf.setFillColor(ESCURO)
    pdf.drawString(margem + 150 * mm, y - 4 * mm, protocolo or "—")
    y -= 4 * mm
    if dados.chave:
        desenhar_codigo_da_chave(pdf, dados.chave, margem, y + 1.5 * mm, ALTURA_CODIGO)
        y -= 10.5 * mm
    pdf.setFont(NORMAL, 10)
    pdf.setFillColor(ESCURO)
    if not dados.dados_da_nfe:
        pdf.drawString(
            margem, y - 1.5 * mm, TEXTO_AUTENTICIDADE_EPEC if com_epec else TEXTO_AUTENTICIDADE
        )
    y -= 6 * mm

    if f.folha > 1:
        # Folhas adicionais repetem emitente, natureza da operação e inscrições (item 3.5).
        pdf.setFont(NEGRITO, 12)
        pdf.drawString(margem, y, dados.emitente_nome)
        y -= 5 * mm
        pdf.setFont(NEGRITO, 10)
        identificacao = [
            f"CNPJ/CPF {dados.emitente_documento}" if dados.emitente_documento else "",
            f"IE {dados.emitente_ie}" if dados.emitente_ie else "",
            f"IE ST {dados.emitente_ie_st}" if dados.emitente_ie_st else "",
            f"NATUREZA DA OPERAÇÃO {dados.natureza}" if dados.natureza else "",
        ]
        for parte in simpleSplit("   ".join(filter(None, identificacao)), NEGRITO, 10, f.util):
            pdf.drawString(margem, y, parte)
            y -= 4.5 * mm
        y -= 1 * mm
    return y


def _rodape(f: Folhas, dados: DadosDanfeA4) -> None:
    pdf = f.pdf
    pdf.setFont(NORMAL, 6)
    pdf.setFillColor(colors.HexColor("#666666"))
    pdf.drawString(
        f.margem,
        5 * mm,
        "Gerado localmente por open_notas_br. Leiaute [A VALIDAR] contra o MOC vigente; "
        "o XML autorizado prevalece.",
    )
    if dados.ausentes:
        pdf.drawString(
            f.margem,
            2.5 * mm,
            f"Campos não encontrados no XML: {', '.join(dados.ausentes)}",
        )


def _volume(volume: dict[str, str]) -> str:
    return " ".join(
        filter(
            None,
            [
                f"{volume.get('quantidade') or ''} {volume.get('especie') or ''}".strip(),
                f"marca {volume['marca']}" if volume.get("marca") else "",
                f"numeração {volume['numeracao']}" if volume.get("numeracao") else "",
                f"peso líq. {volume['peso_liquido']} kg" if volume.get("peso_liquido") else "",
                f"peso bruto {volume['peso_bruto']} kg" if volume.get("peso_bruto") else "",
            ],
        )
    )


def _cabecalho_tabela(f: Folhas) -> None:
    f.pdf.setFillColor(CINZA)
    f.pdf.rect(f.margem, f.y - 4.4 * mm, f.util, 4.8 * mm, fill=1, stroke=0)
    f.pdf.setFillColor(ESCURO)
    f.pdf.setFont(NEGRITO, 6.5)
    x = f.margem + 1.5 * mm
    for rotulo, largura, _ in COLUNAS:
        f.pdf.drawString(x, f.y - 3.2 * mm, rotulo)
        x += largura * mm
    f.y -= 6.9 * mm


def _tabela_itens(f: Folhas, itens: list[ItemNfe]) -> None:
    """Quadro de produtos: quebra o texto das células e continua em nova folha, com o cabeçalho."""
    f.garantir(6.9 * mm + 2 * ALTURA_ITEM)
    _cabecalho_tabela(f)
    f.pdf.setFont(NORMAL, 6.8)
    for item in itens:
        celulas = []
        for _, largura, campo in COLUNAS:
            partes = simpleSplit(str(getattr(item, campo)), NORMAL, 6.8, (largura - 1.5) * mm)
            if campo == "descricao":
                partes += simpleSplit(
                    item.informacoes_adicionais, NORMAL, 6.8, (largura - 1.5) * mm
                )
            celulas.append(partes or [""])
        altura = max(len(partes) for partes in celulas) * ALTURA_ITEM + 1 * mm
        if f.y - altura < f.limite_inferior:
            f.nova_folha()
            _cabecalho_tabela(f)
        f.pdf.setFillColor(ESCURO)
        f.pdf.setFont(NORMAL, 6.8)
        x = f.margem + 1.5 * mm
        for (_, largura, _campo), partes in zip(COLUNAS, celulas, strict=True):
            for linha, parte in enumerate(partes):
                f.pdf.drawString(x, f.y - linha * ALTURA_ITEM, parte)
            x += largura * mm
        f.y -= altura
        f.pdf.setStrokeColor(LINHA)
        f.pdf.setDash(0.6, 1.2)
        f.pdf.line(f.margem, f.y + 2.2 * mm, f.margem + f.util, f.y + 2.2 * mm)
        f.pdf.setDash()


def _quadros(f: Folhas, dados: DadosDanfeA4) -> None:
    f.bloco(
        "EMITENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.emitente_nome),
            ("CNPJ/CPF", dados.emitente_documento),
            ("INSCRIÇÃO ESTADUAL", dados.emitente_ie),
            ("INSCRIÇÃO ESTADUAL ST", dados.emitente_ie_st),
            ("ENDEREÇO", dados.emitente_endereco),
            ("MUNICÍPIO/UF", f"{dados.emitente_municipio_uf}  CEP {dados.emitente_cep}".strip()),
            ("TELEFONE", dados.emitente_telefone),
        ],
        colunas=COLUNAS_DO_QUADRO,
        tamanho_do_primeiro=12,  # item 3.7.6: razão social, no mínimo 12 pt; demais dados, 8 pt
    )
    f.bloco(
        "DESTINATÁRIO / REMETENTE",
        [
            ("NOME/RAZÃO SOCIAL", dados.destinatario_nome),
            ("CNPJ/CPF", dados.destinatario_documento),
            ("INSCRIÇÃO ESTADUAL", dados.destinatario_ie),
            ("ENDEREÇO", dados.destinatario_endereco),
            (
                "MUNICÍPIO/UF",
                f"{dados.destinatario_municipio_uf}  CEP {dados.destinatario_cep}".strip(),
            ),
            ("TELEFONE", dados.destinatario_telefone),
            ("DATA/HORA DA SAÍDA", dados.saida),
            ("NATUREZA DA OPERAÇÃO", dados.natureza),
        ],
        colunas=COLUNAS_DO_QUADRO,
    )
    if dados.fatura or dados.duplicatas:
        f.bloco(
            "FATURA / DUPLICATAS",
            [("FATURA", dados.fatura), ("DUPLICATAS", "; ".join(dados.duplicatas))],
        )
    f.bloco(
        "CÁLCULO DO IMPOSTO",
        [
            ("BASE ICMS", dados.base_icms),
            ("VALOR ICMS", dados.valor_icms),
            ("BASE ICMS ST", dados.base_icms_st),
            ("VALOR ICMS ST", dados.valor_icms_st),
            ("VALOR PRODUTOS", dados.valor_produtos),
            ("VALOR FRETE", dados.valor_frete),
            ("VALOR SEGURO", dados.valor_seguro),
            ("DESCONTO", dados.valor_desconto),
            ("OUTRAS DESPESAS", dados.valor_outras),
            ("VALOR IPI", dados.valor_ipi),
            ("VALOR TOTAL DA NOTA", dados.valor_total),
        ],
        colunas=4,
    )
    if dados.totais_rtc:
        f.bloco("TOTAL DO IBS/CBS/IS", dados.totais_rtc, colunas=COLUNAS_DO_QUADRO)
    f.bloco(
        "TRANSPORTADOR / VOLUMES TRANSPORTADOS",
        [
            ("NOME/RAZÃO SOCIAL", dados.transportador_nome),
            ("CNPJ/CPF", dados.transportador_documento),
            ("INSCRIÇÃO ESTADUAL", dados.transportador_ie),
            ("ENDEREÇO", dados.transportador_endereco),
            ("MUNICÍPIO/UF", dados.transportador_municipio_uf),
            ("MODALIDADE DO FRETE", dados.modalidade_frete),
            ("CÓDIGO ANTT", dados.veiculo_antt),
            ("PLACA DO VEÍCULO", " ".join(filter(None, [dados.veiculo_placa, dados.veiculo_uf]))),
            ("VOLUMES", "; ".join(_volume(volume) for volume in dados.volumes)),
        ],
        colunas=COLUNAS_DO_QUADRO,
    )
    _tabela_itens(f, dados.itens)
    if (
        dados.issqn_inscricao_municipal
        or dados.issqn_valor_servicos
        or dados.issqn_base
        or dados.issqn_valor
    ):
        f.bloco(
            "CÁLCULO DO ISSQN",
            [
                ("INSCRIÇÃO MUNICIPAL", dados.issqn_inscricao_municipal),
                ("VALOR TOTAL DOS SERVIÇOS", dados.issqn_valor_servicos),
                ("BASE DE CÁLCULO DO ISSQN", dados.issqn_base),
                ("VALOR DO ISSQN", dados.issqn_valor),
            ],
            colunas=COLUNAS_DO_QUADRO,
        )
    if dados.informacoes_adicionais:
        f.bloco(
            "DADOS ADICIONAIS",
            [("INFORMAÇÕES COMPLEMENTARES", dados.informacoes_adicionais)],
            recuo=42,
        )


def gerar_danfe_a4(dados: DadosDanfeA4) -> bytes:
    """Gera o DANFE A4 (paisagem) em PDF, com quantas folhas forem necessárias."""

    def desenhar(pdf: canvas.Canvas, total: int) -> int:
        pdf.setTitle(f"DANFE {dados.chave}")
        folhas = Folhas(
            pdf,
            total=total,
            cabecalho=lambda f: _cabecalho(f, dados),
            rodape=lambda f: _rodape(f, dados),
            fonte=NORMAL,
            fonte_negrito=NEGRITO,
            tamanho_valor=10,  # item 3.7.9: demais campos, no mínimo 10 pt
        )
        _quadros(folhas, dados)
        return folhas.fechar()

    return duas_passadas(desenhar)
