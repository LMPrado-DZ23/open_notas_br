"""XML sintético e determinístico dos testes golden de representação impressa.

Parte dos construtores de `tests/construir.py` (chave válida, CNPJ/CPF de exemplo público) e
acrescenta só o que o leiaute oficial prevê e os construtores não geram: telefone, transportadora,
veículo, cobrança, `infCpl`, tomador `toma3`, `veicTracao`/condutor do MDF-e e o suplemento com QR
Code.

Nenhum dado é real. CNPJ 11.222.333/0001-81 e CPF 111.444.777-35 são os exemplos didáticos públicos
já usados em `tests/construir.py`; nomes, placas e números são inventados. Nada aqui depende de
relógio, fuso ou aleatoriedade.
"""

from __future__ import annotations

import copy
from xml.etree import ElementTree as ET

from notasbr.chave import montar_chave
from notasbr.xml_util import local
from tests.construir import CNPJ_DESTINATARIO, CNPJ_EMITENTE, NS_CTE, mdfe, nfe, transformar

CPF_CONSUMIDOR = "11144477735"
CNPJ_TRANSPORTADORA = "11222333000181"
URL_CONSULTA_NFCE = "https://www.exemplo.fazenda.gov.br/nfce/consulta"
QR_MDFE = "https://www.exemplo.fazenda.gov.br/mdfe/qrcode?chMDFe=SINTETICO"


def _namespace(elemento: ET.Element) -> str:
    return elemento.tag.partition("}")[0] + "}" if elemento.tag.startswith("{") else ""


def _filho(pai: ET.Element, nome: str, texto: str | None = None) -> ET.Element:
    """Cria `nome` no mesmo namespace de `pai` (o XML dos construtores usa namespace default)."""
    novo = ET.SubElement(pai, f"{_namespace(pai)}{nome}")
    if texto is not None:
        novo.text = texto
    return novo


def _achar(raiz: ET.Element, *nomes: str) -> ET.Element:
    atual = raiz
    for nome in nomes:
        proximo = next((f for f in atual if local(f.tag) == nome), None)
        assert proximo is not None, f"fixture sem {'/'.join(nomes)}"
        atual = proximo
    return atual


def _definir(pai: ET.Element, nome: str, valor: str) -> None:
    """Troca o texto de `pai/nome`, criando o elemento quando não existe."""
    alvo = next((f for f in pai if local(f.tag) == nome), None)
    (alvo if alvo is not None else _filho(pai, nome)).text = valor


def _chave(modelo: str, numero: int, cnpj: str) -> str:
    return montar_chave(
        c_uf="35",
        aamm="2501",
        cnpj=cnpj,
        modelo=modelo,
        serie="1",
        numero=str(numero),
        tp_emis="1",
        c_nf=f"{numero:08d}",
    )


# ----------------------------------------------------------------------
# NF-e (DANFE A4)
# ----------------------------------------------------------------------
def com_itens(xml: bytes, total: int) -> bytes:
    """Repete o primeiro `det` até a NF-e ter `total` itens, numerados e com descrição própria."""

    def repetir(raiz: ET.Element) -> None:
        inf = _achar(raiz, "NFe", "infNFe")
        dets = [e for e in inf if local(e.tag) == "det"]
        for filho in dets:
            inf.remove(filho)
        posicao = list(inf).index(_achar(inf, "total"))
        for numero in range(1, total + 1):
            novo = copy.deepcopy(dets[0])
            novo.set("nItem", str(numero))
            _definir(_achar(novo, "prod"), "xProd", f"Produto {numero}")
            _definir(_achar(novo, "prod"), "cProd", str(numero))
            inf.insert(posicao + numero - 1, novo)

    return transformar(xml, repetir)


def nfe_danfe(*, tp_amb: str = "1", com_protocolo: bool = True, itens: int = 2) -> bytes:
    """NF-e modelo 55 completa para o DANFE A4.

    Traz emitente com telefone, IE de ST e IM, destinatário, `itens` itens (o primeiro com
    `infAdProd`), fatura com duplicatas, transportadora com veículo, volume, `ISSQNtot`,
    `infAdFisco` e `infCpl`.
    """

    def enriquecer(raiz: ET.Element) -> None:
        inf = _achar(raiz, "NFe", "infNFe")
        emit = _achar(inf, "emit")
        _filho(_achar(emit, "enderEmit"), "fone", "1133334444")
        _filho(emit, "IEST", "444444444444")
        _filho(emit, "IM", "55555")
        _filho(_achar(inf, "dest", "enderDest"), "fone", "2144445555")
        _filho(_achar(inf, "det"), "infAdProd", "Garantia de 12 meses, lote 77")
        issqn = _filho(_achar(inf, "total"), "ISSQNtot")
        _filho(issqn, "vServ", "300.00")
        _filho(issqn, "vBC", "300.00")
        _filho(issqn, "vISS", "15.00")
        transp = _achar(inf, "transp")
        _definir(transp, "modFrete", "1")
        # No leiaute 4.00 a transportadora traz `xEnder`, `xMun` e `UF` direto em `transporta`
        # (X03-X10); não existe grupo `enderTransporta`.
        transporta = _filho(transp, "transporta")
        _filho(transporta, "CNPJ", CNPJ_TRANSPORTADORA)
        _filho(transporta, "xNome", "Transportes Exemplo LTDA")
        _filho(transporta, "IE", "333333333333")
        _filho(transporta, "xEnder", "Rodovia Exemplo km 10")
        _filho(transporta, "xMun", "Campinas")
        _filho(transporta, "UF", "SP")
        veiculo = _filho(transp, "veicTransp")
        _filho(veiculo, "placa", "ABC1D23")
        _filho(veiculo, "UF", "SP")
        _filho(veiculo, "RNTC", "12345678")
        _filho(_achar(transp, "vol"), "nVol", "A-1")
        cobranca = _filho(inf, "cobr")
        fatura = _filho(cobranca, "fat")
        _filho(fatura, "nFat", "001")
        _filho(fatura, "vOrig", "2000.00")
        _filho(fatura, "vDesc", "0.00")
        _filho(fatura, "vLiq", "2000.00")
        for numero, vencimento in (("001", "2025-02-15"), ("002", "2025-03-15")):
            duplicata = _filho(cobranca, "dup")
            _filho(duplicata, "nDup", numero)
            _filho(duplicata, "dVenc", vencimento)
            _filho(duplicata, "vDup", "1000.00")
        info = _filho(inf, "infAdic")
        _filho(info, "infAdFisco", "Mercadoria sujeita a regime especial")
        _filho(info, "infCpl", "Pedido 4567 - entregar no periodo da manha")

    xml = transformar(
        nfe(
            dois_itens=True,
            tp_amb=tp_amb,
            com_protocolo=com_protocolo,
            volumes=[
                {
                    "qVol": "2",
                    "esp": "Caixa",
                    "marca": "EXEMPLO",
                    "pesoL": "10.500",
                    "pesoB": "11.250",
                }
            ],
        ),
        enriquecer,
    )
    return com_itens(xml, itens)


# ----------------------------------------------------------------------
# NFC-e (DANFE NFC-e / cupom)
# ----------------------------------------------------------------------
def nfce_cupom(
    *,
    tp_amb: str = "1",
    com_protocolo: bool = True,
    consumidor: str | None = "cpf",
    tp_emis: str = "1",
    com_qr: bool = True,
    com_url: bool = True,
    extras: bool = False,
) -> bytes:
    """NFC-e modelo 65 com dois itens e o suplemento (`qrCode` e `urlChave`) que o emissor grava.

    `consumidor` é `cpf`, `cnpj`, `estrangeiro` ou `None` (não identificado). Com `extras`, entram
    frete, desconto, segundo pagamento, troco, `infAdFisco`, nome e endereço do consumidor.
    """

    def enriquecer(raiz: ET.Element) -> None:
        nfe_elem = _achar(raiz, "NFe")
        inf = _achar(nfe_elem, "infNFe")
        chave = (inf.get("Id") or "")[3:]
        dest = _achar(inf, "dest")
        for filho in list(dest):
            dest.remove(filho)
        if consumidor == "cpf":
            _filho(dest, "CPF", CPF_CONSUMIDOR)
        elif consumidor == "cnpj":
            _filho(dest, "CNPJ", CNPJ_TRANSPORTADORA)
        elif consumidor == "estrangeiro":
            _filho(dest, "idEstrangeiro", "PASSAPORTE-123")
        _definir(_achar(inf, "ide"), "tpEmis", tp_emis)
        if extras:
            _filho(dest, "xNome", "Consumidor Exemplo")
            endereco = _filho(dest, "enderDest")
            _filho(endereco, "xLgr", "Rua Entrega")
            _filho(endereco, "nro", "9")
            _filho(endereco, "xBairro", "Centro")
            _filho(endereco, "xMun", "Sao Paulo")
            _filho(endereco, "UF", "SP")
            totais = _achar(inf, "total", "ICMSTot")
            _definir(totais, "vFrete", "2.00")
            _definir(totais, "vDesc", "1.00")
            pagamento = _achar(inf, "pag")
            segundo = _filho(pagamento, "detPag")
            _filho(segundo, "tPag", "17")
            _filho(segundo, "vPag", "50.00")
            _filho(pagamento, "vTroco", "0.20")
            _filho(_filho(inf, "infAdic"), "infAdFisco", "Mensagem fiscal da UF")
        if com_qr or com_url:
            suplemento = _filho(nfe_elem, "infNFeSupl")
            if com_qr:
                _filho(
                    suplemento,
                    "qrCode",
                    f"{URL_CONSULTA_NFCE}/qrcode?p={chave}|2|{tp_amb}|1|HASHSINTETICO",
                )
            if com_url:
                _filho(suplemento, "urlChave", URL_CONSULTA_NFCE)

    return transformar(
        nfe(
            modelo="65",
            valor_item="38.90",
            dois_itens=True,
            tp_amb=tp_amb,
            com_protocolo=com_protocolo,
        ),
        enriquecer,
    )


# ----------------------------------------------------------------------
# CT-e (DACTE)
# ----------------------------------------------------------------------
#: Grupos do ICMS por variante, no formato do pedido (`IcmsIn`): conta conferida pela regra 675.
ICMS_CTE: dict[str, dict[str, str]] = {
    "ICMS00": {"grupo": "ICMS00", "base": "1500.00", "aliquota": "12.00", "valor": "180.00"},
    "ICMS20": {
        "grupo": "ICMS20",
        "reducao_base": "10.00",
        "base": "1350.00",
        "aliquota": "12.00",
        "valor": "162.00",
    },
    "ICMS45": {"grupo": "ICMS45", "cst": "40"},
    "ICMS60": {
        "grupo": "ICMS60",
        "base_st_retido": "1500.00",
        "valor_st_retido": "180.00",
        "aliquota_st_retido": "12.00",
    },
    "ICMSOutraUF": {
        "grupo": "ICMSOutraUF",
        "reducao_base": "5.00",
        "base": "1425.00",
        "aliquota": "7.00",
        "valor": "99.75",
    },
    "ICMSSN": {"grupo": "ICMSSN"},
}
PROTOCOLO_CTE = "135250000000002"
#: Tomador `toma4` do caso: CNPJ válido que não é de nenhuma outra pessoa do CT-e (regra 799).
CNPJ_TOMADOR = "33444555000181"


def _endereco_cte(municipio_ibge: str, municipio: str, uf: str, **extra: str) -> dict[str, str]:
    return {
        "logradouro": "Rua Exemplo",
        "numero": "100",
        "bairro": "Centro",
        "municipio_ibge": municipio_ibge,
        "municipio": municipio,
        "uf": uf,
        **extra,
    }


SAO_PAULO = ("3550308", "Sao Paulo", "SP")
RIO = ("3304557", "Rio de Janeiro", "RJ")


def _pessoa_cte(nome: str, local: tuple[str, str, str], **extra: str) -> dict[str, object]:
    return {"nome": nome, "cnpj": CNPJ_DESTINATARIO, "endereco": _endereco_cte(*local), **extra}


def cte_dacte(
    *,
    tp_amb: str = "1",
    com_protocolo: bool = True,
    toma3: str | None = "3",
    toma4: bool = False,
    chaves_nfe: int = 1,
    icms: str | None = "ICMS00",
    com_exped_receb: bool = True,
    pedido_extra: dict[str, object] | None = None,
) -> bytes:
    """`cteProc` montado pelo **gerador de produção** (`app.cte.gerador.gerar`), sem assinatura.

    CT-e normal rodoviário SP -> RJ (CFOP 6353), tomador destinatário contribuinte, frete de R$ 1.500,00 com
    ICMS00 a 12%, carga de R$ 10.000,00 e `chaves_nfe` NF-e transportadas. `toma3` é o papel do tomador (0 rem,
    1 exped, 2 receb, 3 dest) e `toma4` usa um tomador terceiro; `icms` escolhe o grupo (`ICMS_CTE`).

    Variantes que o gerador recusa por regra e o DACTE precisa ler mesmo assim, porque o XML pode ser de terceiro
    (recebidos): `toma3` `None` ou `"9"` (sem tomador definido) e `icms=None` (sem o grupo `ICMS`) são aplicadas
    no XML depois de gerado.
    """
    from app.cte.gerador import gerar
    from app.cte.schemas import CTeIn
    from lxml import etree

    chave = _chave("57", 456, CNPJ_EMITENTE)
    papel = "4" if toma4 else (toma3 if toma3 in ("0", "1", "2", "3") else "3")
    extra: dict[str, object] = {}
    if com_exped_receb or papel in ("1", "2"):
        extra["expedidor"] = _pessoa_cte("Expedidor Exemplo", SAO_PAULO, fone="1133334444")
        extra["recebedor"] = _pessoa_cte("Recebedor Exemplo", RIO)
    if toma4:
        extra["tomador"] = {
            "nome": "Tomador Quatro Exemplo",
            "cnpj": CNPJ_TOMADOR,
            "endereco": _endereco_cte(*SAO_PAULO),
        }
    pedido = {
        "numero": 456,
        "serie": 1,
        "chave": chave,
        "tipo_cte": "0",
        "cfop": "6353",
        "natureza_operacao": "Prestacao de servico de transporte",
        "data_emissao": "2025-01-20T09:00:00-03:00",
        "modal": "01",
        "tipo_servico": "0",
        "inicio": dict(zip(("municipio_ibge", "municipio", "uf"), SAO_PAULO, strict=True)),
        "fim": dict(zip(("municipio_ibge", "municipio", "uf"), RIO, strict=True)),
        "retira": "1",
        "ind_ie_tomador": "9",
        "papel_tomador": papel,
        "emitente": {
            "cnpj": CNPJ_EMITENTE,
            "ie": "111111111111",
            "nome": "Transportadora Exemplo LTDA",
            "crt": "3",
            "endereco": _endereco_cte(*SAO_PAULO, cep="01001000"),
            "fone": "1155556666",
        },
        "remetente": _pessoa_cte("Remetente Exemplo", SAO_PAULO, ie="111111111111"),
        "destinatario": _pessoa_cte("Destinatario Exemplo", RIO),
        "valor_total": "1500.00",
        "valor_receber": "1500.00",
        "componentes": [{"nome": "Frete peso", "valor": "1500.00"}],
        "icms": ICMS_CTE[icms or "ICMS00"],
        "carga": {
            "valor": "10000.00",
            "produto_predominante": "Mercadoria",
            "quantidades": [
                {"unidade": "01", "tipo_medida": "PESO BRUTO", "quantidade": "1250.5000"},
                {"unidade": "03", "tipo_medida": "VOLUMES", "quantidade": "12"},
            ],
        },
        "rntrc": "12345678",
        "chaves_documentos": [
            _chave("55", 999 + indice, CNPJ_DESTINATARIO) for indice in range(chaves_nfe)
        ],
        "observacoes": "Entrega no horario comercial",
        **extra,
        **(pedido_extra or {}),
    }
    documento = gerar(CTeIn(**pedido).para_dominio(ambiente=tp_amb))

    def ns(caminho: str) -> str:
        return "/".join(f"{{{NS_CTE}}}{parte}" for parte in caminho.split("/"))

    ide = documento.find(ns("infCte/ide"))
    if not toma4 and toma3 not in ("0", "1", "2", "3"):
        grupo = ide.find(ns("toma3"))
        if toma3 is None:
            ide.remove(grupo)
        else:
            grupo.find(ns("toma")).text = toma3
    if icms is None:
        imposto = documento.find(ns("infCte/imp"))
        imposto.remove(imposto.find(ns("ICMS")))

    # Sem protocolo, o documento vai dentro do `cteProc` sem `protCTe`, como a rota de contingência o guarda.
    proc = etree.Element(f"{{{NS_CTE}}}cteProc", nsmap={None: NS_CTE}, versao="4.00")
    proc.append(documento)
    if not com_protocolo:
        return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(proc)
    proc.append(
        etree.fromstring(
            f'<protCTe xmlns="{NS_CTE}" versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb>'
            f"<verAplic>SVRS-TESTE</verAplic><chCTe>{chave}</chCTe>"
            "<dhRecbto>2025-01-20T09:05:00-03:00</dhRecbto>"
            f"<nProt>{PROTOCOLO_CTE}</nProt><digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal>"
            "<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
        )
    )
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(proc)


# ----------------------------------------------------------------------
# CT-e OS (DACTE OS)
# ----------------------------------------------------------------------
PROTOCOLO_CTE_OS = "152260000000001"


def cteos_dacte_os(*, tp_amb: str = "1", com_protocolo: bool = True) -> bytes:
    """`cteOSProc` montado pelo **gerador de produção** (`app.cteos.gerador.gerar`), sem assinatura.

    O gerador dá o documento do caso de teste do CT-e OS (fretamento GO -> DF) com percurso, veículo,
    telefones e observação; aqui entra só o que o gerador ainda não monta e o Anexo II, item 4, imprime:
    `ObsCont`/`ObsFisco` (uso livre), `seg` (seguro da viagem) e `veic/prop` (proprietário), cada um na posição
    do XSD. Sem protocolo, devolve o `CTeOS` sozinho.
    """
    from dataclasses import replace
    from datetime import timedelta

    from app.cteos.gerador import Fretamento, ModalRodoviarioOS, Veiculo, gerar
    from lxml import etree

    from tests.cteos_comum import CHAVE, EMISSAO, NS, dados

    base = dados()
    documento = gerar(
        dados(
            ambiente=tp_amb,
            percurso=("GO",),
            observacoes="Fretamento eventual com parada em Anapolis",
            emitente=replace(base.emitente, fone="6233334444"),
            tomador=replace(base.tomador, fone="6155556666"),
            modal=ModalRodoviarioOS(
                taf="123456789012",
                veiculo=Veiculo(placa="ABC1D23", renavam="12345678901", uf="GO"),
                fretamento=Fretamento(tipo="1", dh_viagem=EMISSAO + timedelta(hours=20)),
            ),
        )
    )

    def sub(pai, nome: str, texto: str | None = None):
        novo = etree.SubElement(pai, f"{{{NS}}}{nome}")
        novo.text = texto
        return novo

    inf = documento.find(f"{{{NS}}}infCte")
    compl = inf.find(f"{{{NS}}}compl")
    for grupo, campo, texto in (
        ("ObsCont", "xCampo", "PEDIDO"),
        ("ObsFisco", "xCampo", "REGIME"),
    ):
        obs = sub(compl, grupo)
        obs.set(campo, texto)
        sub(obs, "xTexto", f"{grupo} exemplo")
    norm = inf.find(f"{{{NS}}}infCTeNorm")
    seguro = etree.Element(f"{{{NS}}}seg")
    for nome, texto in (("respSeg", "4"), ("xSeg", "Seguradora Exemplo"), ("nApol", "998877")):
        sub(seguro, nome, texto)
    norm.insert(list(norm).index(norm.find(f"{{{NS}}}infModal")), seguro)
    veic = norm.find(f"{{{NS}}}infModal/{{{NS}}}rodoOS/{{{NS}}}veic")
    prop = etree.Element(f"{{{NS}}}prop")
    for nome, texto in (
        ("CNPJ", "11444777000161"),
        ("TAF", "210987654321"),
        ("xNome", "Locadora Exemplo"),
        ("IE", "ISENTO"),
        ("UF", "GO"),
        ("tpProp", "0"),
    ):
        sub(prop, nome, texto)
    veic.insert(list(veic).index(veic.find(f"{{{NS}}}UF")), prop)

    if not com_protocolo:
        return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(documento)
    proc = etree.Element(f"{{{NS}}}cteOSProc", nsmap={None: NS}, versao="4.00")
    proc.append(documento)
    proc.append(
        etree.fromstring(
            f'<protCTe xmlns="{NS}" versao="4.00"><infProt><tpAmb>{tp_amb}</tpAmb>'
            f"<verAplic>SVRS-TESTE</verAplic><chCTe>{CHAVE}</chCTe>"
            "<dhRecbto>2026-11-26T12:00:05-03:00</dhRecbto>"
            f"<nProt>{PROTOCOLO_CTE_OS}</nProt><digVal>YWJjZGVmZ2hpamtsbW5vcHFyc3Q=</digVal>"
            "<cStat>100</cStat><xMotivo>Autorizado o uso do CT-e</xMotivo></infProt></protCTe>"
        )
    )
    return b'<?xml version="1.0" encoding="UTF-8"?>' + etree.tostring(proc)


# ----------------------------------------------------------------------
# MDF-e (DAMDFE)
# ----------------------------------------------------------------------
def mdfe_damdfe(
    *,
    tp_amb: str = "1",
    com_protocolo: bool = True,
    chaves_cte: int = 1,
    chaves_nfe: int = 0,
    condutores: int = 1,
) -> bytes:
    """MDF-e rodoviário no leiaute 3.00b: `infANTT/RNTRC` e vale-pedágio, `veicTracao` com condutor e um
    reboque de terceiro (RNTRC do proprietário).

    `chaves_cte` acima de 1 vincula mais CT-e e `chaves_nfe` vincula NF-e, de chaves válidas e
    distintas; `condutores` é o número de condutores do veículo de tração.
    """

    def enriquecer(raiz: ET.Element) -> None:
        inf = _achar(raiz, "MDFe", "infMDFe")
        _definir(_achar(inf, "ide"), "tpAmb", tp_amb)
        rodo = _achar(inf, "infModal", "rodo")
        legado = {
            nome: _achar(rodo, nome).text or "" for nome in ("placa", "tara", "capKG", "capM3")
        }
        for nome in legado:
            rodo.remove(_achar(rodo, nome))
        antt = _filho(rodo, "infANTT")
        _filho(antt, "RNTRC", "12345678")
        # Vale-pedágio (MOC Anexo II, fig. 2.7.1): responsável, fornecedor e número do comprovante.
        dispositivo = _filho(_filho(antt, "valePed"), "disp")
        _filho(dispositivo, "CNPJForn", "22333444000181")
        _filho(dispositivo, "CNPJPg", "11444777000161")
        _filho(dispositivo, "nCompra", "998877")
        _filho(dispositivo, "vValePed", "45.90")
        veiculo = _filho(rodo, "veicTracao")
        _filho(veiculo, "placa", legado["placa"])
        _filho(veiculo, "tara", legado["tara"])
        _filho(veiculo, "capKG", legado["capKG"])
        _filho(veiculo, "capM3", legado["capM3"])
        for numero in range(condutores):
            condutor = _filho(veiculo, "condutor")
            nome_condutor = "Condutor Exemplo" if numero == 0 else f"Condutor {numero + 1}"
            _filho(condutor, "xNome", nome_condutor)
            _filho(condutor, "CPF", CPF_CONSUMIDOR)
        # Reboque de terceiro: o RNTRC impresso é o do proprietário (fig. 2.7.1, Veículo: placa e RNTRC).
        reboque = _filho(rodo, "veicReboque")
        _filho(reboque, "placa", "DEF4G56")
        _filho(reboque, "tara", "7000")
        _filho(reboque, "capKG", "30000")
        proprietario = _filho(reboque, "prop")
        _filho(proprietario, "CPF", "11122233396")
        _filho(proprietario, "RNTRC", "87654321")
        _filho(proprietario, "xNome", "Proprietario do Reboque")
        _filho(proprietario, "tpProp", "1")
        _filho(reboque, "tpCar", "02")
        municipio = _achar(inf, "infDoc", "infMunDescarga")
        for numero in range(chaves_nfe):
            chave_nfe = _chave("55", 3000 + numero, CNPJ_DESTINATARIO)
            _filho(_filho(municipio, "infNFe"), "chNFe", chave_nfe)
        suplemento = _filho(_achar(raiz, "MDFe"), "infMDFeSupl")
        _filho(suplemento, "qrCodMDFe", QR_MDFE)

    chaves = None
    if chaves_cte > 1:
        chaves = (
            _chave("57", 456, CNPJ_EMITENTE),
            *(_chave("57", numero, CNPJ_EMITENTE) for numero in range(2000, 2000 + chaves_cte - 1)),
        )
    return transformar(mdfe(com_protocolo=com_protocolo, chaves_cte=chaves), enriquecer)
