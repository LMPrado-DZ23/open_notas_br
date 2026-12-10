"""XML sintético e determinístico dos testes golden de representação impressa.

Parte dos construtores de `tests/construir.py` (chave válida, CNPJ/CPF de exemplo público) e
acrescenta só o que o leiaute oficial prevê e os construtores não geram: telefone, transportadora,
`infCpl`, tomador `toma3`, `veicTracao`/condutor do MDF-e e o suplemento com QR Code.

Nenhum dado é real. CNPJ 11.222.333/0001-81 e CPF 111.444.777-35 são os exemplos didáticos públicos
já usados em `tests/construir.py`; nomes, placas e números são inventados. Nada aqui depende de
relógio, fuso ou aleatoriedade.
"""

from __future__ import annotations

from xml.etree import ElementTree as ET

from notasbr.chave import montar_chave
from notasbr.xml_util import local
from tests.construir import CNPJ_DESTINATARIO, CNPJ_EMITENTE, cte, mdfe, nfe, transformar

CPF_CONSUMIDOR = "11144477735"
CNPJ_TRANSPORTADORA = "11222333000181"
URL_CONSULTA_NFCE = "https://www.exemplo.fazenda.gov.br/nfce/consulta"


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


# ----------------------------------------------------------------------
# NF-e (DANFE A4)
# ----------------------------------------------------------------------
def nfe_danfe(*, tp_amb: str = "1", com_protocolo: bool = True) -> bytes:
    """NF-e modelo 55 com emitente, destinatário, dois itens, transportadora, volume e `infCpl`."""

    def enriquecer(raiz: ET.Element) -> None:
        inf = _achar(raiz, "NFe", "infNFe")
        _filho(_achar(inf, "emit", "enderEmit"), "fone", "1133334444")
        _filho(_achar(inf, "dest", "enderDest"), "fone", "2144445555")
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
        info = _filho(inf, "infAdic")
        _filho(info, "infCpl", "Pedido 4567 - entregar no periodo da manha")

    return transformar(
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


# ----------------------------------------------------------------------
# NFC-e (DANFE NFC-e / cupom)
# ----------------------------------------------------------------------
def nfce_cupom(*, tp_amb: str = "1", com_protocolo: bool = True) -> bytes:
    """NFC-e modelo 65 com dois itens, consumidor identificado por CPF e QR Code no suplemento."""

    def enriquecer(raiz: ET.Element) -> None:
        nfe_elem = _achar(raiz, "NFe")
        inf = _achar(nfe_elem, "infNFe")
        chave = (inf.get("Id") or "")[3:]
        dest = _achar(inf, "dest")
        for filho in list(dest):
            dest.remove(filho)
        _filho(dest, "CPF", CPF_CONSUMIDOR)
        suplemento = _filho(nfe_elem, "infNFeSupl")
        _filho(
            suplemento, "qrCode", f"{URL_CONSULTA_NFCE}/qrcode?p={chave}|2|{tp_amb}|1|HASHSINTETICO"
        )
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


def cte_dacte(
    *,
    tp_amb: str = "1",
    com_protocolo: bool = True,
    toma3: str | None = "3",
    toma4: bool = False,
    chaves_nfe: int = 1,
) -> bytes:
    """CT-e com tomador. `toma3` é o código `toma` (0 rem, 1 exped, 2 receb, 3 dest).

    `chaves_nfe` acima de 1 acrescenta NF-e transportadas, de chaves válidas e distintas.
    """

    def enriquecer(raiz: ET.Element) -> None:
        inf = _achar(raiz, "CTe", "infCte")
        ide = _achar(inf, "ide")
        _definir(ide, "tpAmb", tp_amb)
        _filho(_achar(inf, "emit", "enderEmit"), "fone", "1155556666")
        if toma4:
            tomador = _filho(ide, "toma4")
            _filho(tomador, "toma", "4")
            _filho(tomador, "CNPJ", "11222333000181")
            _filho(tomador, "xNome", "Tomador Quatro Exemplo")
        elif toma3 is not None:
            _filho(_filho(ide, "toma3"), "toma", toma3)
        documentos = _achar(inf, "infCTeNorm", "infDoc")
        for numero in range(1000, 1000 + chaves_nfe - 1):
            _filho(_filho(documentos, "infNFe"), "chave", _chave("55", numero, CNPJ_DESTINATARIO))
        suplemento = _filho(_achar(raiz, "CTe"), "infCTeSupl")
        _filho(
            suplemento, "qrCodCTe", "https://www.exemplo.fazenda.gov.br/cte/qrcode?chCTe=SINTETICO"
        )

    return transformar(cte(com_protocolo=com_protocolo), enriquecer)


# ----------------------------------------------------------------------
# MDF-e (DAMDFE)
# ----------------------------------------------------------------------
def mdfe_damdfe(*, tp_amb: str = "1", com_protocolo: bool = True, chaves_cte: int = 1) -> bytes:
    """MDF-e rodoviário no leiaute 3.00b: `infANTT/RNTRC` e `veicTracao` com condutor.

    `chaves_cte` acima de 1 vincula mais CT-e, de chaves válidas e distintas.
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
        _filho(_filho(rodo, "infANTT"), "RNTRC", "12345678")
        veiculo = _filho(rodo, "veicTracao")
        _filho(veiculo, "placa", legado["placa"])
        _filho(veiculo, "tara", legado["tara"])
        _filho(veiculo, "capKG", legado["capKG"])
        _filho(veiculo, "capM3", legado["capM3"])
        condutor = _filho(veiculo, "condutor")
        _filho(condutor, "xNome", "Condutor Exemplo")
        _filho(condutor, "CPF", CPF_CONSUMIDOR)
        suplemento = _filho(_achar(raiz, "MDFe"), "infMDFeSupl")
        _filho(
            suplemento,
            "qrCodMDFe",
            "https://www.exemplo.fazenda.gov.br/mdfe/qrcode?chMDFe=SINTETICO",
        )

    chaves = None
    if chaves_cte > 1:
        chaves = (
            _chave("57", 456, CNPJ_EMITENTE),
            *(_chave("57", numero, CNPJ_EMITENTE) for numero in range(2000, 2000 + chaves_cte - 1)),
        )
    return transformar(mdfe(com_protocolo=com_protocolo, chaves_cte=chaves), enriquecer)
