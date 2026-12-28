"""Notas de exemplo do DANFE A4: cada caso é um XML inventado que exercita uma parte do modelo ou um limite do leiaute.

Os tamanhos do caso `maximos` são os do XSD da NF-e 4.00 (`sources/`): 60 posições em nome, logradouro, número,
complemento, bairro, município e código; 120 na descrição; 500 em `infAdProd`; 13 inteiros e 2 casas nos valores; 11
inteiros com 4 e 10 casas na quantidade e no valor unitário.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from io import BytesIO
from typing import Any
from xml.etree import ElementTree as ET

from app.danfe import gerar
from app.danfe.comum import InfoContingencia
from app.danfe.marca_dagua import SituacaoImpressa
from PIL import Image, ImageDraw

from notasbr.chave import dv_modulo11
from tests.construir import sem_campo, transformar
from tests.golden_documentos import _achar, _definir, _filho, com_itens, nfe_danfe

#: Texto com as letras mais largas da Times, para os campos cheios.
LARGO = "COMÉRCIO MWÃQ EXEMPLO "
NOME = "CASA RAMOS ELÉTRICA LTDA (EXEMPLO)"


def cheio(tamanho: int) -> str:
    return (LARGO * (tamanho // len(LARGO) + 1))[:tamanho].strip().ljust(tamanho, "X")


def _endereco(no: ET.Element, *valores: str) -> None:
    for campo, valor in zip(("xLgr", "nro", "xCpl", "xBairro", "xMun"), valores, strict=True):
        _definir(no, campo, valor)


def _identificar(raiz: ET.Element) -> None:
    inf = _achar(raiz, "NFe", "infNFe")
    _definir(_achar(inf, "ide"), "natOp", "VENDA DE MERCADORIA")
    _definir(_achar(inf, "ide"), "dhSaiEnt", "2025-01-15T14:05:00-03:00")
    emit = _achar(inf, "emit")
    _definir(emit, "xNome", NOME)
    _endereco(
        _achar(emit, "enderEmit"), "Rua de Exemplo", "100", "Loja 2", "Centro", "Ribeirao Preto"
    )
    dest = _achar(inf, "dest")
    _definir(dest, "xNome", "CONSTRUTORA EXEMPLO LTDA")
    _endereco(
        _achar(dest, "enderDest"),
        "Avenida de Exemplo",
        "200",
        "Sala 4",
        "Jardim Exemplo",
        "Campinas",
    )


def _itens(raiz: ET.Element) -> None:
    descricoes = (
        "LÂMPADA LED BULBO 9W BRANCA E27 BIVOLT",
        "TOMADA DUPLA 10A 250V COM PLACA 4X2",
        "FIO FLEXÍVEL 2,5 MM², ROLO DE 50 METROS, AZUL, ANTICHAMA 750V",
    )
    inf = _achar(raiz, "NFe", "infNFe")
    for indice, det in enumerate(e for e in inf if e.tag.endswith("}det")):
        _definir(_achar(det, "prod"), "cProd", f"{indice + 1:04d}")
        _definir(_achar(det, "prod"), "xProd", descricoes[indice % len(descricoes)])
    # Cada item é de 1.000,00, com ICMS de 18%.
    quantos = indice + 1
    icms = _achar(inf, "total", "ICMSTot")
    for campo in ("vBC", "vProd", "vNF"):
        _definir(icms, campo, f"{1000 * quantos}.00")
    _definir(icms, "vICMS", f"{180 * quantos}.00")
    _definir(_achar(inf, "pag", "detPag"), "vPag", f"{1000 * quantos}.00")
    fatura = _achar(inf, "cobr", "fat")
    for campo in ("vOrig", "vLiq"):
        _definir(fatura, campo, f"{1000 * quantos}.00")
    for duplicata in (e for e in _achar(inf, "cobr") if e.tag.endswith("}dup")):
        _definir(duplicata, "vDup", f"{500 * quantos}.00")


def nota(itens: int = 1, *mudancas: Callable[[ET.Element], Any], **opcoes: Any) -> bytes:
    xml = transformar(nfe_danfe(itens=itens, **opcoes), _identificar)
    xml = transformar(xml, _itens)
    for mudanca in mudancas:
        xml = transformar(xml, mudanca)
    return xml


def _local(inf: ET.Element, grupo: str, antes: str, nome: str) -> None:
    novo = _filho(inf, grupo)
    inf.remove(novo)
    inf.insert(list(inf).index(_achar(inf, antes)), novo)
    for campo, valor in (
        ("CNPJ", "11222333000181"),
        ("xNome", nome),
        ("xLgr", "Rodovia de Exemplo"),
        ("nro", "KM 12"),
        ("xBairro", "Distrito Industrial"),
        ("cMun", "5201108"),
        ("xMun", "Anapolis"),
        ("UF", "GO"),
        ("CEP", "75000000"),
        ("fone", "6200000000"),
        ("IE", "000000000"),
    ):
        _filho(novo, campo, valor)


def _retirada_e_entrega(raiz: ET.Element) -> None:
    inf = _achar(raiz, "NFe", "infNFe")
    _local(inf, "retirada", "det", "DEPOSITO DE RETIRADA EXEMPLO")
    _local(inf, "entrega", "det", "OBRA DE ENTREGA EXEMPLO")


def _todos_os_quadros(raiz: ET.Element) -> None:
    _retirada_e_entrega(raiz)
    inf = _achar(raiz, "NFe", "infNFe")
    total = _achar(inf, "total")
    icms = _achar(total, "ICMSTot")
    for campo, valor in (
        ("vBCST", "2300.00"),
        ("vST", "54.00"),
        ("vFrete", "80.00"),
        ("vSeg", "12.50"),
        ("vDesc", "10.00"),
        ("vOutro", "7.25"),
        ("vIPI", "100.00"),
        ("vICMSDeson", "3.10"),
        ("vNF", "3243.75"),
    ):
        _definir(icms, campo, valor)
    rtc = _filho(total, "IBSCBSTot")
    ibs = _filho(rtc, "gIBS")
    _filho(_filho(ibs, "gIBSUF"), "vIBSUF", "1.50")
    _filho(_filho(ibs, "gIBSMun"), "vIBSMun", "0.50")
    _filho(_filho(rtc, "gCBS"), "vCBS", "18.00")
    mono = _filho(rtc, "gMono")
    for campo in ("vIBSMono", "vCBSMono", "vIBSMonoReten", "vCBSMonoReten"):
        _filho(mono, campo, "4.20")
    _filho(_filho(total, "ISTot"), "vIS", "2.00")
    det = _achar(inf, "det")
    _definir(_achar(det, "prod"), "uTrib", "KG")
    _definir(_achar(det, "prod"), "qTrib", "250.0000")
    _definir(_achar(det, "prod"), "vUnTrib", "4.0000000000")
    ipi = _filho(_filho(_achar(det, "imposto"), "IPI"), "IPITrib")
    _filho(ipi, "CST", "50")
    _filho(ipi, "vBC", "1000.00")
    _filho(ipi, "pIPI", "10.00")
    _filho(ipi, "vIPI", "100.00")


def _maximos(raiz: ET.Element) -> None:
    inf = _achar(raiz, "NFe", "infNFe")
    ide = _achar(inf, "ide")
    _definir(ide, "natOp", cheio(60))
    _definir(ide, "nNF", "999999999")
    _definir(ide, "serie", "969")
    emit, dest = _achar(inf, "emit"), _achar(inf, "dest")
    for pessoa, endereco in (
        (emit, _achar(emit, "enderEmit")),
        (dest, _achar(dest, "enderDest")),
    ):
        _definir(pessoa, "xNome", cheio(60))
        _endereco(endereco, *[cheio(60)] * 5)
        _definir(endereco, "fone", "99999999999999")
        _definir(pessoa, "IE", "99999999999999")
    transp = _achar(inf, "transp")
    transporta = _achar(transp, "transporta")
    for campo in ("xNome", "xEnder", "xMun"):
        _definir(transporta, campo, cheio(60))
    _definir(transporta, "IE", "99999999999999")
    _definir(_achar(transp, "veicTransp"), "RNTC", "9" * 20)
    volume = _achar(transp, "vol")
    for campo in ("esp", "marca", "nVol"):
        _definir(volume, campo, cheio(60))
    _definir(volume, "qVol", "9" * 15)
    _definir(volume, "pesoL", "999999999999.999")
    _definir(volume, "pesoB", "999999999999.999")
    for campo in _achar(inf, "total", "ICMSTot"):
        campo.text = "9999999999999.99"
    for campo in _achar(inf, "total", "ISSQNtot"):
        campo.text = "9999999999999.99"
    for det in (e for e in inf if e.tag.endswith("}det")):
        prod = _achar(det, "prod")
        _definir(prod, "cProd", "MW" * 30)
        _definir(prod, "xProd", cheio(120))
        _definir(prod, "uCom", "UNIDAD")
        _definir(prod, "qCom", "99999999999.9999")
        _definir(prod, "vUnCom", "99999999999.9999999999")
        _definir(prod, "vProd", "9999999999999.99")
        icms = _achar(det, "imposto", "ICMS", "ICMS00")
        _definir(icms, "vBC", "9999999999999.99")
        _definir(icms, "vICMS", "9999999999999.99")
        _definir(icms, "pICMS", "100.0000")
        _definir(det, "infAdProd", cheio(500))
    cobranca = _achar(inf, "cobr")
    for numero in range(3, 121):
        duplicata = _filho(cobranca, "dup")
        _filho(duplicata, "nDup", f"{numero:03d}")
        _filho(duplicata, "dVenc", "2026-12-15")
        _filho(duplicata, "vDup", "9999999999999.99")
    _definir(_achar(inf, "infAdic"), "infCpl", cheio(5000))


def _cinco_volumes(raiz: ET.Element) -> None:
    transporte = _achar(raiz, "NFe", "infNFe", "transp")
    volume = _achar(transporte, "vol")
    posicao = list(transporte).index(volume)
    for _ in range(4):
        transporte.insert(posicao, copy.deepcopy(volume))


def _tp_emis(tipo: str) -> Callable[[ET.Element], None]:
    def mudar(raiz: ET.Element) -> None:
        inf = _achar(raiz, "NFe", "infNFe")
        chave = (inf.get("Id") or "")[3:]
        ide = _achar(inf, "ide")
        _definir(ide, "tpEmis", tipo)
        _filho(ide, "dhCont", "2025-01-15T09:00:00-03:00")
        _filho(ide, "xJust", "Falha de comunicação com a SEFAZ autorizadora (exemplo)")
        # A chave traz o tipo de emissão (posição 35) e é refeita com o dígito dela.
        nova = chave[:34] + tipo + chave[35:43]
        inf.set("Id", f"NFe{nova}{dv_modulo11(nova)}")

    return mudar


def _simples_nacional(raiz: ET.Element) -> None:
    inf = _achar(raiz, "NFe", "infNFe")
    for det in (e for e in inf if e.tag.endswith("}det")):
        icms = _achar(det, "imposto", "ICMS")
        icms.remove(_achar(icms, "ICMS00"))
        grupo = _filho(icms, "ICMSSN102")
        _filho(grupo, "orig", "0")
        _filho(grupo, "CSOSN", "102")
    transp = _achar(inf, "transp")
    for filho in list(transp):
        transp.remove(filho)
    _filho(transp, "modFrete", "9")
    inf.remove(_achar(inf, "cobr"))
    for campo in ("vBC", "vICMS"):
        _definir(_achar(inf, "total", "ICMSTot"), campo, "0.00")
    _definir(
        _achar(inf, "infAdic"),
        "infCpl",
        "Documento emitido por ME ou EPP optante pelo Simples Nacional. Não gera direito a crédito fiscal de IPI.",
    )


def simples(itens: int = 3, **opcoes: Any) -> bytes:
    """A venda de balcão: Simples Nacional, sem transporte nem cobrança, paga à vista, sem serviço."""
    xml = nota(itens, _simples_nacional, **opcoes)
    xml = sem_campo(xml, "NFe/infNFe/total/ISSQNtot")
    return sem_campo(sem_campo(xml, "NFe/infNFe/emit/IM"), "NFe/infNFe/infAdic/infAdFisco")


#: Seis palavras das letras mais largas: 59 posições, sem onde encurtar.
PALAVRAS_LARGAS = " ".join(["W" * 9] * 6)


def _endereco_longo(raiz: ET.Element) -> None:
    emitente = _achar(raiz, "NFe", "infNFe", "emit", "enderEmit")
    for campo in ("xLgr", "nro", "xBairro", "xMun"):
        _definir(emitente, campo, PALAVRAS_LARGAS)


def _reboque_e_exterior(raiz: ET.Element) -> None:
    inf = _achar(raiz, "NFe", "infNFe")
    for placa, uf in (("REB1A23", "MG"), ("REB4B56", "")):
        reboque = _filho(_achar(inf, "transp"), "reboque")
        _filho(reboque, "placa", placa)
        if uf:
            _filho(reboque, "UF", uf)
    endereco = _achar(inf, "dest", "enderDest")
    _definir(endereco, "cPais", "2496")
    _definir(endereco, "xPais", "Estados Unidos")


def logo_de_exemplo(formato: str = "PNG", tamanho: tuple[int, int] = (400, 300)) -> bytes:
    imagem = Image.new("RGB", tamanho, "#1d4f91")
    desenho = ImageDraw.Draw(imagem)
    lado = min(tamanho)
    desenho.ellipse((lado // 8, lado // 8, lado * 7 // 8, lado * 7 // 8), fill="#f2b705")
    buffer = BytesIO()
    imagem.save(buffer, formato)
    return buffer.getvalue()


EPEC = InfoContingencia(epec_protocolo="891250000000001", epec_data="15/01/2025 09:10:00")

#: Nome do caso → XML e opções da geração.
CASOS: dict[str, tuple[Callable[[], bytes], dict[str, Any]]] = {
    "um-item": (lambda: simples(1), {}),
    "tres-itens": (simples, {}),
    "60-itens": (lambda: nota(60), {}),
    "retirada-e-entrega": (lambda: nota(2, _retirada_e_entrega), {}),
    "maximos-do-xsd": (lambda: nota(4, _maximos), {}),
    "todos-os-quadros": (lambda: nota(3, _todos_os_quadros), {}),
    "todos-os-quadros-e-maximos": (lambda: nota(4, _todos_os_quadros, _maximos), {}),
    # O alto da folha no limite: todos os quadros cheios, logotipo e dois avisos.
    "folha-no-limite": (
        lambda: nota(
            4,
            _todos_os_quadros,
            _maximos,
            _cinco_volumes,
            _tp_emis("5"),
            com_protocolo=False,
            tp_amb="2",
        ),
        {"logo": logo_de_exemplo()},
    ),
    "contingencia-epec": (
        lambda: nota(2, _tp_emis("4"), com_protocolo=False),
        {"contingencia": EPEC},
    ),
    "contingencia-fsda": (lambda: nota(2, _tp_emis("5"), com_protocolo=False), {}),
    "contingencia-svc": (lambda: nota(2, _tp_emis("6")), {}),
    "homologacao": (lambda: nota(2, tp_amb="2"), {}),
    "sem-protocolo": (lambda: nota(2, com_protocolo=False), {}),
    "cancelada": (lambda: nota(2), {"situacao": SituacaoImpressa.CANCELADA}),
    "sem-cep": (
        lambda: sem_campo(
            sem_campo(nota(2), "NFe/infNFe/emit/enderEmit/CEP"), "NFe/infNFe/dest/enderDest/CEP"
        ),
        {},
    ),
    "com-logo": (simples, {"logo": logo_de_exemplo()}),
    "simulacao": (lambda: simples(tp_amb="2"), {"simulacao": True}),
    "simulacao-60-itens": (lambda: nota(60, tp_amb="2"), {"simulacao": True}),
    "endereco-longo": (lambda: nota(2, _endereco_longo), {"logo": logo_de_exemplo()}),
    "reboque-e-exterior": (lambda: nota(2, _todos_os_quadros, _reboque_e_exterior), {}),
    "simulacao-cancelada": (
        lambda: simples(tp_amb="2"),
        {"simulacao": True, "situacao": SituacaoImpressa.CANCELADA},
    ),
}


def pdf_do_caso(nome: str) -> bytes:
    xml, opcoes = CASOS[nome]
    return gerar("nfe", xml(), formato="danfe", **opcoes)


__all__ = ["CASOS", "cheio", "com_itens", "logo_de_exemplo", "nota", "pdf_do_caso", "simples"]
